import csv
import uuid
import calendar
from io import BytesIO
from datetime import timedelta
from urllib.parse import urlencode
from decimal import Decimal
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.core.cache import cache
from django.core.exceptions import ValidationError, PermissionDenied
from django.db import transaction
from django.db.models import Q, BooleanField, Case, Value, When
from django.http import HttpResponse, Http404, FileResponse, JsonResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.cache import never_cache
from qrcode import QRCode
from qrcode.image.svg import SvgPathImage
from .models import Institute, Membership, Subscription, Person, Batch, Enrollment, ClassSession, Attendance, AttendanceDisplayPreference, Invoice, Payment, AuditEvent, WhatsAppConnection
from .forms import InstituteForm, SignupForm, PersonForm, BatchForm, EnrollmentForm, SessionForm, InvoiceForm, PaymentForm, MemberForm, PlanForm, AttendanceFilter, AttendanceHistoryFilter, AttendanceDisplayForm, PublicFeeSearchForm, PublicFeeVerifyForm, WhatsAppConnectionForm, WhatsAppConsentForm, AnnouncementDraftForm
from .access import tenant_view
from .services import save_record, sync_person_batches, sync_batch_students, record_payment, lock_writable, audit
from .gateways import SandboxGateway
from .whatsapp import click_to_chat

class ThrottledLoginView(LoginView):
    template_name = 'registration/login.html'
    def post(self, request, *args, **kwargs):
        self.throttle_key = f'login:{request.META.get("REMOTE_ADDR", "unknown")}'
        if cache.get(self.throttle_key, 0) >= 10:
            return HttpResponse('Too many sign-in attempts. Try again in 15 minutes.', status=429)
        return super().post(request, *args, **kwargs)
    def form_invalid(self, form):
        cache.set(self.throttle_key, cache.get(self.throttle_key, 0) + 1, 900)
        return super().form_invalid(form)
    def form_valid(self, form):
        cache.delete(self.throttle_key)
        return super().form_valid(form)

def health(request): return HttpResponse('ok', content_type='text/plain')

@login_required
def home(request):
    memberships = Membership.objects.filter(user=request.user).select_related('institute')
    return render(request, 'core/home.html', {'memberships': memberships, 'title': 'Your workspace'})

def signup(request):
    form = (InstituteForm if request.user.is_authenticated else SignupForm)(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            user = request.user if request.user.is_authenticated else form.save()
            tenant = Institute.objects.create(name=form.cleaned_data['institute_name'], slug=f'{slugify(form.cleaned_data["institute_name"])[:40] or "institute"}-{uuid.uuid4().hex[:8]}')
            Membership.objects.create(user=user, institute=tenant, role='owner')
            Subscription.objects.create(institute=tenant, valid_until=timezone.localdate() + timedelta(days=14))
            audit(tenant, user, 'institute registered', tenant)
        login(request, user)
        return redirect('dashboard', slug=tenant.slug)
    return render(request, 'core/form.html', {'form': form, 'title': 'Create your institute', 'subtitle': 'Start a 14-day trial. No payment details required.', 'submit_label': 'Create workspace'})

@tenant_view()
def dashboard(request):
    t = request.tenant
    people = Person.objects.filter(institute=t, active=True)
    today = timezone.localdate()
    attendance = Attendance.objects.filter(institute=t, date=today, person__active=True)
    marked = attendance.count()
    present = attendance.filter(status__in=['present', 'late']).count()
    invoices = list(Invoice.objects.filter(institute=t).select_related('student').prefetch_related('payments')) if 'finance' in request.permissions else []
    return render(request, 'core/dashboard.html', {
        'title': 'Overview', 'today': today, 'students': people.filter(kind='student').count(),
        'staff': people.exclude(kind='student').count(), 'batches_count': Batch.objects.filter(institute=t, active=True).count(),
        'marked': marked, 'present': present, 'unmarked': people.count() - marked,
        'attendance_percent': round(present * 100 / marked) if marked else 0,
        'outstanding': sum((i.balance for i in invoices), Decimal('0')),
        'collected': sum((i.paid for i in invoices), Decimal('0')),
        'overdue': [i for i in invoices if i.state == 'Overdue'][:5],
        'sessions': ClassSession.objects.filter(institute=t, ends_at__gte=timezone.now()).select_related('batch', 'batch__teacher')[:5],
        'recent_people': people.order_by('-id')[:5],
    })

@tenant_view()
def people(request):
    rows = Person.objects.filter(institute=request.tenant).prefetch_related('status_events', 'enrollments__batch', 'teaching_batches', 'additional_teaching_batches', 'staff_batches')
    q = request.GET.get('q', '').strip()
    kind = request.GET.get('kind', '')
    if q: rows = rows.filter(Q(name__icontains=q) | Q(code__icontains=q) | Q(email__icontains=q) | Q(school_roll_number__icontains=q))
    if kind in dict(Person.KINDS): rows = rows.filter(kind=kind)
    return render(request, 'core/people.html', {'title': 'People', 'rows': rows, 'q': q, 'kind': kind, 'kinds': Person.KINDS})

FORM_CONFIG = {
    'person': (Person, PersonForm, 'Person', 'people'),
    'batch': (Batch, BatchForm, 'Batch', 'batches'),
    'enrollment': (Enrollment, EnrollmentForm, 'Enrollment', 'batches'),
    'session': (ClassSession, SessionForm, 'Class session', 'schedule'),
    'invoice': (Invoice, InvoiceForm, 'Fee invoice', 'fees'),
}
@tenant_view()
def record_form(request, kind, pk=None):
    if kind not in FORM_CONFIG: raise Http404
    required = 'finance' if kind == 'invoice' else 'records'
    if required not in request.permissions: raise PermissionDenied
    if pk and kind not in ('person', 'batch', 'session'): raise Http404
    model, form_class, label, target = FORM_CONFIG[kind]
    instance = get_object_or_404(model, pk=pk, institute=request.tenant) if pk else None
    form = form_class(request.POST or None, request.FILES or None, instance=instance, tenant=request.tenant) if kind == 'person' else form_class(request.POST or None, instance=instance, tenant=request.tenant)
    if request.method == 'POST' and form.is_valid():
        try:
            with transaction.atomic():
                obj = save_record(form.save(commit=False), request.tenant, request.user, code_prefix=form.cleaned_data.get('code_prefix') if kind == 'person' and not pk else None)
                if kind == 'person': sync_person_batches(obj, list(form.cleaned_data['batches']), request.tenant, request.user)
                if kind == 'batch':
                    form.save_m2m()
                    sync_batch_students(obj, list(form.cleaned_data['students']), request.tenant, request.user)
        except ValidationError as e: form.add_error(None, '; '.join(e.messages))
        else:
            messages.success(request, f'{label} saved.')
            if kind == 'invoice': return redirect('invoice', slug=request.tenant.slug, pk=obj.pk)
            return redirect(target, slug=request.tenant.slug)
    return render(request, 'core/form.html', {'title': f'{"Edit" if pk else "Add"} {label.lower()}', 'form': form, 'subtitle': 'All dates and session times use India Standard Time (IST).', 'cancel_url': reverse(target, kwargs={'slug': request.tenant.slug}), 'multipart': kind == 'person', 'person_code': instance.code if kind == 'person' and instance else None, 'person_form': kind == 'person'})

@tenant_view()
def batches(request):
    today = timezone.localdate()
    marked = {a.person_id: a.status for a in Attendance.objects.filter(institute=request.tenant, date=today)}
    rows = []
    for batch in Batch.objects.filter(institute=request.tenant).select_related('teacher').prefetch_related('additional_teachers', 'staff_members', 'enrollments__student'):
        teachers = [batch.teacher, *batch.additional_teachers.all()]
        rows.append({'batch': batch, 'teachers': [{'person': teacher, 'status': marked.get(teacher.pk, 'not marked')} for teacher in teachers]})
    return render(request, 'core/batches.html', {'title': 'Batches', 'rows': rows})

@tenant_view()
def schedule(request):
    sessions = list(ClassSession.objects.filter(institute=request.tenant).select_related('batch', 'batch__teacher').prefetch_related('batch__additional_teachers'))
    dates = {timezone.localtime(s.starts_at).date() for s in sessions}
    marked = {(a.person_id, a.date): a.status for a in Attendance.objects.filter(institute=request.tenant, date__in=dates)}
    rows = []
    for session in sessions:
        day = timezone.localtime(session.starts_at).date()
        teachers = [session.batch.teacher, *session.batch.additional_teachers.all()]
        rows.append({'session': session, 'teachers': [{'person': teacher, 'status': marked.get((teacher.pk, day), 'not marked')} for teacher in teachers]})
    return render(request, 'core/schedule.html', {'title': 'Class schedule', 'rows': rows})

@require_POST
@tenant_view('records')
def remove_record(request, kind, pk):
    model = {'session': ClassSession, 'enrollment': Enrollment}.get(kind)
    if model is None: raise Http404
    obj = get_object_or_404(model, institute=request.tenant, pk=pk)
    try:
        with transaction.atomic():
            lock_writable(request.tenant)
            audit(request.tenant, request.user, 'removed', obj)
            obj.delete()
    except ValidationError as e: messages.error(request, '; '.join(e.messages))
    else: messages.success(request, 'Record removed.')
    return redirect('schedule' if kind == 'session' else 'batches', slug=request.tenant.slug)

@tenant_view('attendance')
def attendance(request):
    display = AttendanceDisplayPreference.objects.filter(institute=request.tenant, user=request.user).first() or AttendanceDisplayPreference(institute=request.tenant, user=request.user)
    data = request.POST if request.method == 'POST' else request.GET or {'date': timezone.localdate(), 'kind': 'student'}
    form = AttendanceFilter(data, tenant=request.tenant)
    rows = []
    day = timezone.localdate()
    if form.is_valid():
        day = form.cleaned_data['date']
        roster = Person.objects.filter(institute=request.tenant, active=True)
        if form.cleaned_data['kind']: roster = roster.filter(kind=form.cleaned_data['kind'])
        if form.cleaned_data['batch']:
            batch = form.cleaned_data['batch']
            roster = roster.filter(Q(kind='student', enrollments__batch=batch) | Q(kind='teacher', teaching_batches=batch) | Q(kind='teacher', additional_teaching_batches=batch) | Q(kind='staff', staff_batches=batch)).distinct()
        roster = list(roster.defer('photo_jpeg').annotate(has_photo=Case(When(photo_jpeg__isnull=False, then=Value(True)), default=Value(False), output_field=BooleanField())))
        saved = {a.person_id: a.status for a in Attendance.objects.filter(institute=request.tenant, date=day)}
        if request.method == 'POST':
            try:
                with transaction.atomic():
                    lock_writable(request.tenant)
                    if day > timezone.localdate(): raise ValidationError('Attendance cannot be recorded for a future date.')
                    allowed = {f'status_{p.pk}' for p in roster}
                    if any(k.startswith('status_') and k not in allowed for k in request.POST): raise ValidationError('Attendance contains a person outside this roster.')
                    changed = 0
                    for p in roster:
                        status = request.POST.get(f'status_{p.pk}', '')
                        if not status: continue
                        if status not in dict(Attendance.STATUSES): raise ValidationError('Invalid attendance status.')
                        if status == saved.get(p.pk): continue
                        obj, _ = Attendance.objects.update_or_create(institute=request.tenant, person=p, date=day, defaults={'status': status, 'recorded_by': request.user})
                        audit(request.tenant, request.user, 'attendance marked', obj)
                        saved[p.pk] = status
                        changed += 1
                messages.success(request, f'Saved attendance for {changed} people.')
            except ValidationError as e:
                form.add_error(None, '; '.join(e.messages))
                saved = {a.person_id: a.status for a in Attendance.objects.filter(institute=request.tenant, date=day)}
        rows = [{'person': p, 'status': saved.get(p.pk, ''), 'has_photo': p.has_photo} for p in roster]
    return render(request, 'core/attendance.html', {'title': 'Daily attendance', 'form': form, 'rows': rows, 'statuses': Attendance.STATUSES, 'day': day, 'display': display})

@require_POST
@tenant_view('attendance')
def attendance_display(request):
    action = request.POST.get('action')
    display = None
    if action == 'reset':
        AttendanceDisplayPreference.objects.filter(institute=request.tenant, user=request.user).delete()
        display = AttendanceDisplayPreference(institute=request.tenant, user=request.user)
        if request.headers.get('X-Requested-With') != 'XMLHttpRequest': messages.success(request, 'Attendance view reset to defaults.')
    elif action == 'save':
        form = AttendanceDisplayForm(request.POST)
        if form.is_valid():
            display, _ = AttendanceDisplayPreference.objects.update_or_create(institute=request.tenant, user=request.user, defaults=form.cleaned_data)
            if request.headers.get('X-Requested-With') != 'XMLHttpRequest': messages.success(request, 'Attendance view saved for this account.')
        else:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest': return JsonResponse({'error': 'Choose a valid attendance view and try again.'}, status=400)
            messages.error(request, 'Choose a valid attendance view and try again.')
    else:
        return HttpResponse(status=400)
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'layout': display.layout, 'columns': display.columns, 'show_photo': display.show_photo, 'show_code': display.show_code, 'show_kind': display.show_kind, 'show_school_roll': display.show_school_roll, 'show_guardian': display.show_guardian, 'show_phone': display.show_phone})
    roster_filter = AttendanceFilter({'date': request.POST.get('date'), 'kind': request.POST.get('kind', ''), 'batch': request.POST.get('batch', '')}, tenant=request.tenant)
    if roster_filter.is_valid():
        cleaned = roster_filter.cleaned_data
        query = urlencode({'date': cleaned['date'].isoformat(), 'kind': cleaned['kind'], 'batch': cleaned['batch'].pk if cleaned['batch'] else ''})
        return redirect(f"{reverse('attendance', kwargs={'slug': request.tenant.slug})}?{query}")
    return redirect('attendance', slug=request.tenant.slug)

@never_cache
@require_GET
@tenant_view('attendance')
def attendance_person_photo(request, pk):
    person = get_object_or_404(Person, pk=pk, institute=request.tenant)
    if not person.photo_jpeg: raise Http404
    response = FileResponse(BytesIO(person.photo_jpeg), content_type='image/jpeg')
    response['X-Content-Type-Options'] = 'nosniff'
    response['Referrer-Policy'] = 'no-referrer'
    return response

@tenant_view('attendance')
def attendance_history(request):
    form = AttendanceHistoryFilter(request.GET or {'day': timezone.localdate(), 'period': 'week'}, tenant=request.tenant)
    if not form.is_valid():
        return render(request, 'core/attendance_history.html', {'title': 'Attendance history', 'form': form})
    anchor = form.cleaned_data['day']
    period = form.cleaned_data['period']
    start = anchor - timedelta(days=anchor.weekday()) if period == 'week' else anchor.replace(day=1)
    length = 7 if period == 'week' else calendar.monthrange(start.year, start.month)[1]
    days = [start + timedelta(days=offset) for offset in range(length)]
    end = days[-1]
    kind = form.cleaned_data['kind']
    people = list(Person.objects.filter(institute=request.tenant).filter(kind=kind) if kind else Person.objects.filter(institute=request.tenant))
    people_ids = {person.pk for person in people}
    records = list(Attendance.objects.filter(institute=request.tenant, date__range=(start, end), person_id__in=people_ids))
    lookup = {(record.person_id, record.date): record.status for record in records}
    def counts(person_ids):
        relevant = [record for record in records if record.person_id in person_ids]
        result = {status: sum(record.status == status for record in relevant) for status, _ in Attendance.STATUSES}
        result['marked'] = len(relevant)
        result['rate'] = round(100 * (result['present'] + result['late']) / len(relevant)) if relevant else 0
        return result
    batches = []
    for batch in Batch.objects.filter(institute=request.tenant).select_related('teacher').prefetch_related('additional_teachers', 'staff_members', 'enrollments'):
        ids = {batch.teacher_id} | {person.pk for person in batch.additional_teachers.all()} | {person.pk for person in batch.staff_members.all()} | {row.student_id for row in batch.enrollments.all()}
        ids &= people_ids
        batches.append({'batch': batch, 'counts': counts(ids), 'people_count': len(ids)})
    selected = form.cleaned_data['batch']
    detail_ids = None
    if selected:
        detail_ids = {selected.teacher_id} | set(selected.additional_teachers.values_list('pk', flat=True)) | set(selected.staff_members.values_list('pk', flat=True)) | set(selected.enrollments.values_list('student_id', flat=True))
    detail = []
    for person in people:
        if detail_ids is not None and person.pk not in detail_ids: continue
        cells = [{'day': day, 'status': lookup.get((person.pk, day), '')} for day in days]
        detail.append({'person': person, 'cells': cells, 'marked': sum(bool(cell['status']) for cell in cells)})
    return render(request, 'core/attendance_history.html', {'title': 'Attendance history', 'form': form, 'start': start, 'end': end, 'days': days, 'overall': counts(people_ids), 'batches': batches, 'selected': selected, 'detail': detail, 'period': period})

@tenant_view('finance')
def fees(request):
    invoices = list(Invoice.objects.filter(institute=request.tenant).select_related('student').prefetch_related('payments'))
    state = request.GET.get('state', '')
    q = request.GET.get('q', '').strip().lower()
    if q: invoices = [i for i in invoices if q in i.student.name.lower() or q in i.number.lower()]
    if state: invoices = [i for i in invoices if i.state == state]
    return render(request, 'core/fees.html', {'title': 'Fees & payments', 'rows': invoices, 'q': q, 'state': state, 'states': ['Open', 'Part paid', 'Overdue', 'Paid']})

@tenant_view('finance')
def payment_share(request):
    url = request.build_absolute_uri(reverse('payment_portal', kwargs={'slug': request.tenant.slug}))
    return render(request, 'core/payment_share.html', {'title': 'Share payment link', 'portal_url': url})

@tenant_view('finance')
def payment_qr(request):
    url = request.build_absolute_uri(reverse('payment_portal', kwargs={'slug': request.tenant.slug}))
    qr = QRCode(box_size=8, border=4)
    qr.add_data(url)
    qr.make(fit=True)
    output = BytesIO()
    qr.make_image(image_factory=SvgPathImage).save(output)
    response = HttpResponse(output.getvalue(), content_type='image/svg+xml')
    response['Content-Disposition'] = 'inline; filename="centre-payment-qr.svg"'
    response['X-Content-Type-Options'] = 'nosniff'
    return response

@never_cache
def payment_portal(request, slug):
    institute = get_object_or_404(Institute, slug=slug)
    connection = WhatsAppConnection.objects.filter(institute=institute, enabled=True).first()
    form = PublicFeeSearchForm(request.POST or None) if request.POST.get('action') != 'verify' else PublicFeeSearchForm({'query': request.POST.get('query', '')})
    results = None
    error = None
    if request.method == 'POST':
        key = f'public-fees:{institute.pk}:{request.META.get("REMOTE_ADDR", "unknown")}'
        attempts = cache.get(key, 0)
        if attempts >= 10:
            return HttpResponse('Too many lookups. Try again in 15 minutes.', status=429)
        cache.set(key, attempts + 1, 900)
        if request.POST.get('action') == 'verify':
            verify = PublicFeeVerifyForm(request.POST)
            if verify.is_valid():
                student = Person.objects.filter(pk=verify.cleaned_data['student_id'], institute=institute, kind='student', active=True).only('id', 'phone').first()
                if student and _indian_phone(verify.cleaned_data['phone']) and _indian_phone(verify.cleaned_data['phone']) == _indian_phone(student.phone):
                    request.session['public_fee_access'] = {'institute_id': institute.pk, 'student_id': student.pk, 'until': int(timezone.now().timestamp()) + 900}
                    return redirect('public_fee_profile', slug=slug, pk=student.pk)
            error = 'The registered phone did not match this student. Check the details with the centre.'
        if form.is_valid():
            results = _public_student_matches(institute, form.cleaned_data['query'])
    return _private_portal_response(request, 'core/payment_portal.html', {'title': f'Fees · {institute.name}', 'institute': institute, 'form': form, 'results': results, 'error': error, 'searched_phone': form.cleaned_data['query'] if form.is_valid() and _indian_phone(form.cleaned_data['query']) else '', 'whatsapp_contact_url': click_to_chat(connection.phone) if connection else None})

def _indian_phone(value):
    digits = ''.join(c for c in value if c.isdigit())
    if len(digits) == 12 and digits.startswith('91'): return digits[2:]
    if len(digits) == 11 and digits.startswith('0'): return digits[1:]
    return digits if len(digits) == 10 else ''

def _public_student_matches(institute, query):
    query = query.strip()
    phone = _indian_phone(query)
    phone_ids = []
    if phone:
        for candidate in Person.objects.filter(institute=institute, kind='student', active=True).only('id', 'phone').iterator():
            if _indian_phone(candidate.phone) == phone:
                phone_ids.append(candidate.pk)
                if len(phone_ids) == 10: break
    return list(Person.objects.filter(institute=institute, kind='student', active=True).filter(Q(name__icontains=query) | Q(code__iexact=query) | Q(school_roll_number__iexact=query) | Q(pk__in=phone_ids)).defer('photo_jpeg').order_by('name', 'pk')[:10])

def _private_portal_response(request, template, context):
    response = render(request, template, context)
    response['X-Robots-Tag'] = 'noindex, nofollow'
    response['Referrer-Policy'] = 'no-referrer'
    return response

def _verified_public_student(request, institute, pk):
    access = request.session.get('public_fee_access', {})
    if access.get('institute_id') != institute.pk or access.get('student_id') != pk or access.get('until', 0) < int(timezone.now().timestamp()):
        raise Http404
    return get_object_or_404(Person, pk=pk, institute=institute, kind='student', active=True)

@never_cache
def public_fee_profile(request, slug, pk):
    institute = get_object_or_404(Institute, slug=slug)
    student = _verified_public_student(request, institute, pk)
    invoices = list(Invoice.objects.filter(institute=institute, student=student).prefetch_related('payments'))
    outstanding = sum((item.balance for item in invoices), Decimal('0'))
    paid = sum((item.paid for item in invoices), Decimal('0'))
    return _private_portal_response(request, 'core/public_fee_profile.html', {'title': f'Fees for {student.name}', 'institute': institute, 'student': student, 'invoices': invoices, 'outstanding': outstanding, 'paid': paid})

@never_cache
def public_student_photo(request, slug, pk):
    institute = get_object_or_404(Institute, slug=slug)
    student = _verified_public_student(request, institute, pk)
    if not student.photo_jpeg: raise Http404
    response = FileResponse(BytesIO(student.photo_jpeg), content_type='image/jpeg')
    response['X-Content-Type-Options'] = 'nosniff'
    response['X-Robots-Tag'] = 'noindex, nofollow'
    response['Referrer-Policy'] = 'no-referrer'
    return response

@tenant_view('finance')
def invoice(request, pk):
    obj = get_object_or_404(Invoice, pk=pk, institute=request.tenant)
    form = PaymentForm(request.POST or None, initial={'amount': obj.balance, 'idempotency_key': uuid.uuid4()})
    if request.method == 'POST' and form.is_valid():
        try:
            p = record_payment(request.tenant, request.user, obj.pk, form.cleaned_data['amount'], form.cleaned_data['method'], form.cleaned_data['reference'], form.cleaned_data['idempotency_key'])
        except ValidationError as e: form.add_error(None, '; '.join(e.messages))
        else:
            messages.success(request, 'Payment recorded. Receipt is ready.')
            return redirect('receipt', slug=request.tenant.slug, pk=p.pk)
    return render(request, 'core/invoice.html', {'title': obj.number, 'invoice': obj, 'form': form, 'sandbox_key': uuid.uuid4()})

@require_POST
@tenant_view('finance')
def sandbox_payment(request, pk):
    if not settings.SANDBOX_ENABLED: raise Http404
    obj = get_object_or_404(Invoice, pk=pk, institute=request.tenant)
    try:
        key = uuid.UUID(request.POST.get('key', ''))
        checkout = SandboxGateway().create_checkout(invoice=obj, key=str(key))
        # A retry uses the original amount even if the invoice is now fully settled.
        prior = Payment.objects.filter(institute=request.tenant, invoice=obj, idempotency_key=key, method='sandbox').first()
        p = record_payment(request.tenant, request.user, obj.pk, prior.amount if prior else checkout.amount, 'sandbox', checkout.provider_reference, key)
    except (ValueError, ValidationError) as e:
        messages.error(request, '; '.join(e.messages) if isinstance(e, ValidationError) else 'Invalid sandbox request.')
        return redirect('invoice', slug=request.tenant.slug, pk=pk)
    return redirect('receipt', slug=request.tenant.slug, pk=p.pk)

@tenant_view('finance')
def receipt(request, pk):
    p = get_object_or_404(Payment.objects.select_related('invoice__student', 'recorded_by'), institute=request.tenant, pk=pk)
    connection = WhatsAppConnection.objects.filter(institute=request.tenant, enabled=True).first()
    student = p.invoice.student
    whatsapp_link = None
    if connection and request.tenant.subscription.writable and student.whatsapp_opt_in and student.phone:
        body = f'{request.tenant.name} payment receipt {p.number}. INR {p.amount:.2f} received for {p.invoice.number}. Contact the centre for a copy of the receipt.'
        try: whatsapp_link = click_to_chat(student.phone, body)
        except ValidationError: pass
    return render(request, 'core/receipt.html', {'title': p.number, 'payment': p, 'whatsapp_link': whatsapp_link})

@tenant_view('messaging')
def whatsapp_center(request):
    connection = WhatsAppConnection.objects.filter(institute=request.tenant).first()
    connection_form = WhatsAppConnectionForm(instance=connection)
    consent_form = WhatsAppConsentForm(tenant=request.tenant)
    draft_form = AnnouncementDraftForm(tenant=request.tenant)
    draft_url = None
    draft_text = None
    if request.method == 'POST' and request.POST.get('action') == 'settings':
        if 'messaging_settings' not in request.permissions: raise PermissionDenied
        connection_form = WhatsAppConnectionForm(request.POST, instance=connection)
        if connection_form.is_valid():
            try:
                with transaction.atomic():
                    lock_writable(request.tenant)
                    obj = connection_form.save(commit=False)
                    obj.institute = request.tenant
                    obj.full_clean()
                    obj.save()
                    audit(request.tenant, request.user, 'WhatsApp settings updated', obj)
            except ValidationError as e: connection_form.add_error(None, '; '.join(e.messages))
            else:
                messages.success(request, 'Manual WhatsApp links are configured. No message was sent.')
                return redirect('whatsapp_center', slug=request.tenant.slug)
    elif request.method == 'POST' and request.POST.get('action') == 'consent':
        if 'messaging_settings' not in request.permissions: raise PermissionDenied
        consent_form = WhatsAppConsentForm(request.POST, tenant=request.tenant)
        if consent_form.is_valid():
            with transaction.atomic():
                lock_writable(request.tenant)
                person = consent_form.cleaned_data['person']
                person.whatsapp_opt_in = consent_form.cleaned_data['choice'] == 'grant'
                person.save(update_fields=['whatsapp_opt_in'])
                audit(request.tenant, request.user, 'WhatsApp permission updated', person)
            messages.success(request, 'WhatsApp permission updated. No message was sent.')
            return redirect('whatsapp_center', slug=request.tenant.slug)
    elif request.method == 'POST' and request.POST.get('action') == 'draft':
        draft_form = AnnouncementDraftForm(request.POST, tenant=request.tenant)
        if not request.tenant.subscription.writable:
            draft_form.add_error(None, 'This centre is read-only. Ask the owner to renew before preparing messages.')
        elif not connection or not connection.enabled:
            draft_form.add_error(None, 'Ask the owner to enable this centre’s WhatsApp number first.')
        elif draft_form.is_valid():
            person = draft_form.cleaned_data['person']
            draft_text = draft_form.cleaned_data['message'].strip()
            if draft_text:
                draft_url = click_to_chat(person.phone, draft_text)
            else: draft_form.add_error('message', 'Write a message before opening WhatsApp.')
    elif request.method == 'POST':
        raise Http404
    eligible_count = draft_form.fields['person'].queryset.count()
    return render(request, 'core/whatsapp.html', {'title': 'WhatsApp', 'connection': connection, 'connection_form': connection_form, 'consent_form': consent_form, 'draft_form': draft_form, 'draft_url': draft_url, 'draft_text': draft_text, 'eligible_count': eligible_count, 'can_draft': bool(connection and connection.enabled and eligible_count and request.tenant.subscription.writable)})

@tenant_view('finance')
def export_ledger(request):
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="fee-ledger.csv"'
    writer = csv.writer(response)
    writer.writerow(['Invoice', 'Student', 'Code', 'Due date', 'Amount INR', 'Paid INR', 'Balance INR', 'Status'])
    def safe(value):
        value = str(value)
        return "'" + value if value.lstrip().startswith(('=', '+', '-', '@', '\t', '\r')) else value
    for i in Invoice.objects.filter(institute=request.tenant).select_related('student').prefetch_related('payments'):
        writer.writerow([safe(x) for x in [i.number, i.student.name, i.student.code, i.due_date, i.amount, i.paid, i.balance, i.state]])
    return response

@tenant_view('team')
def team(request):
    form = MemberForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        try:
            with transaction.atomic():
                lock_writable(request.tenant)
                user = form.save()
                obj = Membership.objects.create(institute=request.tenant, user=user, role=form.cleaned_data['role'])
                audit(request.tenant, request.user, 'access granted', obj)
        except ValidationError as e: form.add_error(None, '; '.join(e.messages))
        else:
            messages.success(request, 'Team account created. Share its temporary password securely; the user can change it after signing in.')
            return redirect('team', slug=request.tenant.slug)
    return render(request, 'core/team.html', {'title': 'Team & access', 'rows': Membership.objects.filter(institute=request.tenant).select_related('user'), 'form': form})

@require_POST
@tenant_view('team')
def revoke_member(request, pk):
    obj = get_object_or_404(Membership, institute=request.tenant, pk=pk)
    if obj.role == 'owner' or obj.user_id == request.user.pk: raise PermissionDenied
    try:
        with transaction.atomic():
            lock_writable(request.tenant)
            audit(request.tenant, request.user, 'access revoked', obj)
            obj.delete()
    except ValidationError as e: messages.error(request, '; '.join(e.messages))
    return redirect('team', slug=request.tenant.slug)

@tenant_view('subscription')
def subscription(request):
    sub = request.tenant.subscription
    form = PlanForm(request.POST or None, initial={'plan': sub.plan})
    if request.method == 'POST':
        if not settings.SANDBOX_ENABLED: raise PermissionDenied
        if form.is_valid():
            with transaction.atomic():
                Institute.objects.select_for_update().get(pk=request.tenant.pk)
                sub.plan = form.cleaned_data['plan']
                if Person.objects.filter(institute=request.tenant, active=True, kind='student').count() > sub.student_limit:
                    form.add_error('plan', 'This plan cannot hold your current active students.')
                else:
                    sub.status = 'active'
                    sub.sandbox = True
                    sub.valid_until = timezone.localdate() + timedelta(days=30)
                    sub.save()
                    audit(request.tenant, request.user, 'sandbox plan changed', sub)
                    messages.success(request, 'Sandbox plan activated for 30 days. No money charged.')
                    return redirect('subscription', slug=request.tenant.slug)
    return render(request, 'core/subscription.html', {'title': 'Institute subscription', 'sub': sub, 'form': form})

@tenant_view('audit')
def audit_log(request):
    return render(request, 'core/audit.html', {'title': 'Activity log', 'rows': AuditEvent.objects.filter(institute=request.tenant).select_related('actor')[:200]})
