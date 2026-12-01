import csv
import os
import uuid
import calendar
import secrets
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
from django.db import transaction, connection
from django.db.models import Q, BooleanField, Case, Value, When
from django.http import HttpResponse, Http404, FileResponse, JsonResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from qrcode import QRCode
from qrcode.image.svg import SvgPathImage
from .models import Institute, Membership, Subscription, Person, Batch, Enrollment, ClassSession, Attendance, AttendanceDisplayPreference, Invoice, Payment, AuditEvent, WhatsAppConnection, BillingSchedule, BillingWaiver, PaymentGatewayConnection, OnlinePaymentAttempt, PlatformPage
from .forms import InstituteForm, SignupForm, PersonForm, BatchForm, EnrollmentForm, SessionForm, InvoiceForm, PaymentForm, BillingScheduleForm, BillingWaiverForm, GatewaySetupForm, OnlineAmountForm, MemberForm, PlanForm, AttendanceFilter, AttendanceHistoryFilter, AttendanceDisplayForm, PublicFeeSearchForm, PublicFeeVerifyForm, WhatsAppConnectionForm, WhatsAppConsentForm, AnnouncementDraftForm, PlatformProvisionForm, PlatformSubscriptionForm, PlatformPasswordResetForm, PlatformPageForm
from .access import tenant_view
from .services import save_record, sync_person_batches, sync_batch_students, delete_empty_batch, record_payment, confirm_payment, reject_payment, collect_split_payment, record_prebilling_waiver, generate_due_invoices, create_online_attempt, settle_online_attempt, close_inactive_online_attempt, cancel_online_attempt, provision_institute_for_owner, lock_writable, audit
from .online_gateway import encrypt_secret, verify_webhook, gateway_ready
from .gateways import SandboxGateway
from .whatsapp import click_to_chat

def _client_ip(request):
    if os.getenv('TRUST_PROXY') == '1':
        forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
        if forwarded:
            return forwarded.split(',')[0].strip() or 'unknown'
    return request.META.get('REMOTE_ADDR', 'unknown')

class ThrottledLoginView(LoginView):
    template_name = 'registration/login.html'
    def post(self, request, *args, **kwargs):
        self.throttle_key = f'login:{_client_ip(request)}'
        if cache.get(self.throttle_key, 0) >= 10:
            return HttpResponse('Too many sign-in attempts. Try again in 15 minutes.', status=429)
        return super().post(request, *args, **kwargs)
    def form_invalid(self, form):
        cache.set(self.throttle_key, cache.get(self.throttle_key, 0) + 1, 900)
        return super().form_invalid(form)
    def form_valid(self, form):
        cache.delete(self.throttle_key)
        return super().form_valid(form)

class PlatformLoginView(ThrottledLoginView):
    template_name = 'core/platform_login.html'
    def get_success_url(self):
        return reverse('platform')
    def form_valid(self, form):
        user = form.get_user()
        if not user.is_superuser:
            form.add_error(None, 'This sign-in is reserved for CentreDesk platform operators.')
            return self.form_invalid(form)
        return super().form_valid(form)

def health(request): return HttpResponse('ok', content_type='text/plain')

@require_GET
def readiness(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchone()
    except Exception:
        return HttpResponse('unavailable', status=503, content_type='text/plain')
    return HttpResponse('ready', content_type='text/plain')

POLICY_CONTENT = {
    'terms': (
        'Terms and Conditions',
        [
            'CentreDesk provides multi-tenant institute management and fee-ledger software to educational centres.',
            'Each institute is responsible for the accuracy of student records, fee schedules, receipts, and tax compliance.',
            'Fees paid through a centre payment portal go directly to that centre’s configured payment gateway account.',
        ],
    ),
    'privacy': (
        'Privacy Policy',
        [
            'CentreDesk collects only the operational records entered by the institute (names, roll codes, guardian contacts, attendance, and fee ledger entries).',
            'Student photos and contact details are restricted to authenticated institute staff or phone-verified fee lookups.',
            'Payment card and UPI credentials are processed directly on Razorpay’s hosted checkout; CentreDesk does not store card or UPI PINs.',
        ],
    ),
    'shipping': (
        'Shipping and Delivery Policy',
        [
            'CentreDesk is a digital cloud software and fee-collection platform. No physical goods are shipped.',
            'Institute workspace access and digital payment receipts are delivered immediately online upon confirmation.',
        ],
    ),
    'refunds': (
        'Cancellation and Refunds Policy',
        [
            'Tuition and coaching fee refunds are governed by the respective institute’s policy. Contact the institute directly for fee disputes or adjustments.',
            'Approved online payment refunds are processed back to the original payment method within 5–7 business days.',
            'Software subscription cancellations take effect at the end of the current billing period.',
        ],
    ),
    'contact': (
        'Contact Us',
        [
            'For platform support, institute onboarding, or billing inquiries, contact the CentreDesk operator.',
        ],
    ),
}

def policy_page(request, page):
    if page not in POLICY_CONTENT:
        raise Http404
    default_title, default_paragraphs = POLICY_CONTENT[page]
    saved = PlatformPage.objects.filter(key=page).first()
    title = saved.title if saved else default_title
    paragraphs = saved.body.split('\n\n') if saved else default_paragraphs
    return render(request, 'core/policy.html', {
        'title': title,
        'page_key': page,
        'paragraphs': paragraphs,
        'support_email': saved.contact_email if saved else os.getenv('SUPPORT_EMAIL', 'support@centredesk.in'),
        'support_phone': saved.contact_phone if saved else os.getenv('SUPPORT_PHONE', '+91 90000 00000'),
        'business_address': saved.contact_address if saved else os.getenv('BUSINESS_ADDRESS', 'Hyderabad, Telangana, India'),
    })

@login_required(login_url='/platform/login/')
def platform_pages(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    edited = {item.key: item for item in PlatformPage.objects.select_related('updated_by')}
    rows = [{'key': key, 'title': title, 'saved': edited.get(key)} for key, (title, _) in POLICY_CONTENT.items()]
    return render(request, 'core/platform_pages.html', {'title': 'Public pages', 'rows': rows})

@login_required(login_url='/platform/login/')
def platform_page_edit(request, page):
    if not request.user.is_superuser:
        raise PermissionDenied
    if page not in POLICY_CONTENT:
        raise Http404
    default_title, default_paragraphs = POLICY_CONTENT[page]
    saved = PlatformPage.objects.filter(key=page).first()
    initial = {
        'title': saved.title if saved else default_title,
        'body': saved.body if saved else '\n\n'.join(default_paragraphs),
        'contact_email': saved.contact_email if saved else os.getenv('SUPPORT_EMAIL', 'support@centredesk.in'),
        'contact_phone': saved.contact_phone if saved else os.getenv('SUPPORT_PHONE', '+91 90000 00000'),
        'contact_address': saved.contact_address if saved else os.getenv('BUSINESS_ADDRESS', 'Hyderabad, Telangana, India'),
    }
    form = PlatformPageForm(request.POST or None, initial=initial, is_contact=page == 'contact')
    if request.method == 'POST' and form.is_valid():
        data = form.cleaned_data
        PlatformPage.objects.update_or_create(key=page, defaults={
            'title': data['title'], 'body': data['body'],
            'contact_email': data.get('contact_email', ''),
            'contact_phone': data.get('contact_phone', ''),
            'contact_address': data.get('contact_address', ''),
            'updated_by': request.user,
        })
        messages.success(request, f'{data["title"]} is now live on the public site.')
        return redirect('platform_page_edit', page=page)
    return render(request, 'core/platform_page_edit.html', {
        'title': f'Edit {default_title}', 'page_key': page, 'page_title': default_title,
        'form': form, 'saved': saved,
    })

@login_required
def home(request):
    memberships = Membership.objects.filter(user=request.user).select_related('institute')
    return render(request, 'core/home.html', {'memberships': memberships, 'title': 'Your workspace'})

@login_required(login_url='/platform/login/')
def platform(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    from django.contrib.auth import get_user_model
    User = get_user_model()
    provision_form = PlatformProvisionForm(request.POST if request.POST.get('action') == 'provision' else None)
    reset_form = PlatformPasswordResetForm(request.POST if request.POST.get('action') == 'reset_password' else None)
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'provision' and provision_form.is_valid():
            cd = provision_form.cleaned_data
            try:
                tenant, owner_user = provision_institute_for_owner(
                    institute_name=cd['institute_name'],
                    owner_username=cd['owner_username'],
                    owner_email=cd['owner_email'],
                    password=cd['password'],
                    code_prefix=cd['code_prefix'],
                    plan=cd['plan'],
                    days=cd['days'],
                    add_branch=cd['add_branch'],
                    custom_student_limit=cd.get('custom_student_limit'),
                    offered_note=cd.get('offered_note') or '',
                )
                messages.success(request, f'Provisioned {tenant.name} (/i/{tenant.slug}/) for {owner_user.username}. Share the new password through a secure channel.')
                return redirect('platform_institute_detail', pk=tenant.pk)
            except ValidationError as error:
                provision_form.add_error(None, '; '.join(error.messages))
        elif action == 'reset_password' and reset_form.is_valid():
            target = User.objects.filter(username=reset_form.cleaned_data['username'].strip()).first()
            if not target:
                reset_form.add_error('username', 'No user found with that username.')
            else:
                target.set_password(reset_form.cleaned_data['new_password'])
                target.save(update_fields=['password'])
                messages.success(request, f'Password updated for {target.username}. Share it through a secure channel.')
                return redirect('platform')
        elif action == 'extend_sub':
            inst = get_object_or_404(Institute, pk=request.POST.get('institute_id'))
            sub = inst.subscription
            plan = request.POST.get('plan', sub.plan)
            if plan in dict(Subscription.PLANS):
                sub.plan = plan
            sub.status = 'active'
            sub.sandbox = False
            sub.valid_until = max(sub.valid_until, timezone.localdate()) + timedelta(days=30)
            sub.save()
            audit(inst, request.user, 'subscription extended by operator', sub)
            messages.success(request, f'Extended {inst.name} ({sub.get_plan_display()}) through {sub.valid_until}.')
            return redirect('platform')
    institutes = list(Institute.objects.select_related('subscription').prefetch_related('membership_set__user').order_by('-created_at'))
    rows = []
    for inst in institutes:
        owners = [m.user.username for m in inst.membership_set.all() if m.role == 'owner']
        people = list(Person.objects.filter(institute=inst).only('kind', 'active', 'photo_jpeg'))
        active_students = sum(1 for p in people if p.kind == 'student' and p.active)
        photo_bytes = sum(len(p.photo_jpeg) for p in people if p.photo_jpeg)
        rows.append({
            'institute': inst,
            'owners': owners,
            'active_students': active_students,
            'total_people': len(people),
            'team_count': inst.membership_set.count(),
            'photo_kb': round(photo_bytes / 1024, 1),
        })
    return render(request, 'core/platform.html', {
        'title': 'Platform operator',
        'rows': rows,
        'provision_form': provision_form,
        'reset_form': reset_form,
        'plans': Subscription.PLANS,
    })

@login_required(login_url='/platform/login/')
def platform_institute_detail(request, pk):
    if not request.user.is_superuser:
        raise PermissionDenied
    from django.contrib.auth import get_user_model
    User = get_user_model()
    inst = get_object_or_404(Institute.objects.select_related('subscription'), pk=pk)
    sub = inst.subscription
    sub_form = PlatformSubscriptionForm(request.POST if request.POST.get('action') == 'save_subscription' else None, instance=sub)
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'save_subscription' and sub_form.is_valid():
            obj = sub_form.save(commit=False)
            obj.sandbox = False
            obj.save()
            audit(inst, request.user, 'subscription updated by operator', obj)
            messages.success(request, f'Subscription updated for {inst.name}.')
            return redirect('platform_institute_detail', pk=inst.pk)
        elif action == 'reset_member_password':
            target = get_object_or_404(User, pk=request.POST.get('user_id'), membership__institute=inst)
            new_pw = (request.POST.get('new_password') or '').strip()
            if len(new_pw) < 8:
                messages.error(request, 'Password must be at least 8 characters.')
            else:
                target.set_password(new_pw)
                target.save(update_fields=['password'])
                messages.success(request, f'Password updated for {target.username}. Share it through a secure channel.')
                return redirect('platform_institute_detail', pk=inst.pk)
    people = list(Person.objects.filter(institute=inst).only('kind', 'active', 'photo_jpeg', 'whatsapp_opt_in'))
    photo_bytes = sum(len(p.photo_jpeg) for p in people if p.photo_jpeg)
    photo_count = sum(1 for p in people if p.photo_jpeg)
    invoices = list(Invoice.objects.filter(institute=inst).prefetch_related('payments'))
    total_billed = sum((i.amount for i in invoices), Decimal('0'))
    total_collected = sum((i.paid for i in invoices), Decimal('0'))
    total_pending = sum((i.balance for i in invoices), Decimal('0'))
    memberships = list(Membership.objects.filter(institute=inst).select_related('user').order_by('role', 'user__username'))
    gateway = PaymentGatewayConnection.objects.filter(institute=inst, provider='razorpay').first()
    whatsapp = WhatsAppConnection.objects.filter(institute=inst).first()
    counts = {
        'active_students': sum(1 for p in people if p.kind == 'student' and p.active),
        'inactive_students': sum(1 for p in people if p.kind == 'student' and not p.active),
        'teachers': sum(1 for p in people if p.kind == 'teacher'),
        'staff': sum(1 for p in people if p.kind == 'staff'),
        'total_people': len(people),
        'batches_active': Batch.objects.filter(institute=inst, active=True).count(),
        'batches_inactive': Batch.objects.filter(institute=inst, active=False).count(),
        'sessions': ClassSession.objects.filter(institute=inst).count(),
        'attendance': Attendance.objects.filter(institute=inst).count(),
        'invoices': len(invoices),
        'payments_confirmed': Payment.objects.filter(institute=inst, status='confirmed').count(),
        'payments_pending': Payment.objects.filter(institute=inst, status='pending_confirmation').count(),
        'online_attempts': OnlinePaymentAttempt.objects.filter(institute=inst).count(),
        'audit_events': AuditEvent.objects.filter(institute=inst).count(),
        'whatsapp_opt_in': sum(1 for p in people if p.whatsapp_opt_in),
    }
    total_rows = sum(counts[k] for k in ('total_people', 'batches_active', 'batches_inactive', 'sessions', 'attendance', 'invoices', 'payments_confirmed', 'payments_pending', 'online_attempts', 'audit_events')) + len(memberships)
    return render(request, 'core/platform_institute.html', {
        'title': f'Platform · {inst.name}',
        'inst': inst,
        'sub': sub,
        'sub_form': sub_form,
        'counts': counts,
        'photo_count': photo_count,
        'photo_kb': round(photo_bytes / 1024, 1),
        'photo_mb': round(photo_bytes / (1024 * 1024), 2),
        'total_rows': total_rows,
        'total_billed': total_billed,
        'total_collected': total_collected,
        'total_pending': total_pending,
        'memberships': memberships,
        'gateway': gateway,
        'whatsapp': whatsapp,
        'recent_audits': AuditEvent.objects.filter(institute=inst).select_related('actor')[:30],
    })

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
    can_delete_batch = kind == 'batch' and instance and not instance.enrollments.exists() and not instance.sessions.exists()
    return render(request, 'core/form.html', {'title': f'{"Edit" if pk else "Add"} {label.lower()}', 'form': form, 'subtitle': 'All dates and session times use India Standard Time (IST).', 'cancel_url': reverse(target, kwargs={'slug': request.tenant.slug}), 'multipart': kind == 'person', 'person_code': instance.code if kind == 'person' and instance else None, 'person_form': kind == 'person', 'editing_batch': kind == 'batch' and instance, 'can_delete_batch': can_delete_batch})

@tenant_view()
def batches(request):
    today = timezone.localdate()
    marked = {a.person_id: a.status for a in Attendance.objects.filter(institute=request.tenant, date=today)}
    batch_list = list(Batch.objects.filter(institute=request.tenant).select_related('teacher').prefetch_related('additional_teachers', 'staff_members', 'enrollments__student'))
    fee_accounts = {}
    if 'finance' in request.permissions:
        student_ids = {e.student_id for batch in batch_list for e in batch.enrollments.all()}
        for item in Invoice.objects.filter(institute=request.tenant, student_id__in=student_ids).prefetch_related('payments'):
            account = fee_accounts.setdefault(item.student_id, {'paid': Decimal('0'), 'pending': Decimal('0'), 'periods_paid': 0, 'periods_pending': 0})
            account['paid'] += item.paid
            account['pending'] += item.balance
            account['periods_paid' if item.balance == 0 else 'periods_pending'] += 1
    rows = []
    for batch in batch_list:
        teachers = [batch.teacher, *batch.additional_teachers.all()]
        students = [{'person': e.student, 'account': fee_accounts.get(e.student_id, {'paid': Decimal('0'), 'pending': Decimal('0'), 'periods_paid': 0, 'periods_pending': 0})} for e in batch.enrollments.all()]
        rows.append({'batch': batch, 'teachers': [{'person': teacher, 'status': marked.get(teacher.pk, 'not marked')} for teacher in teachers], 'students': students})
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
    model = {'session': ClassSession, 'enrollment': Enrollment, 'batch': Batch}.get(kind)
    if model is None: raise Http404
    obj = get_object_or_404(model, institute=request.tenant, pk=pk)
    try:
        if kind == 'batch': delete_empty_batch(request.tenant, request.user, obj.pk)
        else:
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
    marked_count = sum(bool(row['status']) for row in rows)
    complete = bool(rows) and marked_count == len(rows)
    editing = request.GET.get('edit') == '1' or bool(form.errors)
    scope_query = urlencode({
        'date': day.isoformat(),
        'kind': form.cleaned_data['kind'] if form.is_valid() else '',
        'batch': form.cleaned_data['batch'].pk if form.is_valid() and form.cleaned_data['batch'] else '',
    })
    scope_url = f"{reverse('attendance', kwargs={'slug': request.tenant.slug})}?{scope_query}"
    counts = {status: sum(row['status'] == status for row in rows) for status, _ in Attendance.STATUSES}
    return render(request, 'core/attendance.html', {
        'title': 'Daily attendance', 'form': form, 'rows': rows, 'statuses': Attendance.STATUSES,
        'day': day, 'display': display, 'marked_count': marked_count,
        'unmarked_count': len(rows) - marked_count, 'complete': complete,
        'show_editor': not complete or editing, 'scope_url': scope_url, 'counts': counts,
    })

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
    all_invoices = list(Invoice.objects.filter(institute=request.tenant).select_related('student').prefetch_related('payments'))
    total_billed = sum((i.amount for i in all_invoices), Decimal('0'))
    total_collected = sum((i.paid for i in all_invoices), Decimal('0'))
    total_pending = sum((i.balance for i in all_invoices), Decimal('0'))
    overdue_invoices = [i for i in all_invoices if i.state == 'Overdue']
    overdue_amount = sum((i.balance for i in overdue_invoices), Decimal('0'))
    cash_collected = sum((p.amount for i in all_invoices for p in i.payments.all() if p.status == 'confirmed' and p.method == 'cash'), Decimal('0'))
    online_collected = sum((p.amount for i in all_invoices for p in i.payments.all() if p.status == 'confirmed' and p.method in ('gateway_test', 'sandbox')), Decimal('0'))
    other_collected = total_collected - cash_collected - online_collected

    student_totals = {}
    for inv in all_invoices:
        st = student_totals.setdefault(inv.student_id, {'billed': Decimal('0'), 'paid': Decimal('0'), 'pending': Decimal('0'), 'overdue': 0})
        st['billed'] += inv.amount
        st['paid'] += inv.paid
        st['pending'] += inv.balance
        if inv.state == 'Overdue':
            st['overdue'] += 1

    batch_overview = []
    for batch in Batch.objects.filter(institute=request.tenant).select_related('teacher').prefetch_related('enrollments__student'):
        s_ids = [e.student_id for e in batch.enrollments.all()]
        billed = sum((student_totals.get(sid, {}).get('billed', Decimal('0')) for sid in s_ids), Decimal('0'))
        collected = sum((student_totals.get(sid, {}).get('paid', Decimal('0')) for sid in s_ids), Decimal('0'))
        pending = sum((student_totals.get(sid, {}).get('pending', Decimal('0')) for sid in s_ids), Decimal('0'))
        pending_students = sum(1 for sid in s_ids if student_totals.get(sid, {}).get('pending', Decimal('0')) > 0)
        paid_students = sum(1 for sid in s_ids if student_totals.get(sid, {}).get('billed', Decimal('0')) > 0 and student_totals.get(sid, {}).get('pending', Decimal('0')) == 0)
        pct = round(collected * 100 / billed) if billed > 0 else 0
        batch_overview.append({
            'batch': batch,
            'enrolled_count': len(s_ids),
            'paid_students': paid_students,
            'pending_students': pending_students,
            'billed': billed,
            'collected': collected,
            'pending': pending,
            'collection_pct': pct,
        })

    pending_confirmations = list(Payment.objects.filter(institute=request.tenant, status='pending_confirmation').select_related('invoice__student', 'recorded_by').order_by('-created_at'))
    pending_conf_total = sum((p.amount for p in pending_confirmations), Decimal('0'))

    invoices = all_invoices
    state = request.GET.get('state', '')
    q = request.GET.get('q', '').strip().lower()
    if q: invoices = [i for i in invoices if q in i.student.name.lower() or q in i.number.lower() or q in i.student.code.lower()]
    if state: invoices = [i for i in invoices if i.state == state]
    student_query = request.GET.get('student', '').strip()
    students = []
    if student_query:
        students = list(Person.objects.filter(institute=request.tenant, kind='student').filter(Q(name__icontains=student_query) | Q(code__iexact=student_query) | Q(school_roll_number__iexact=student_query) | Q(guardian__icontains=student_query) | Q(father_name__icontains=student_query) | Q(phone__icontains=student_query)).prefetch_related('enrollments__batch').defer('photo_jpeg').annotate(has_photo=Case(When(photo_jpeg__isnull=False, then=Value(True)), default=Value(False), output_field=BooleanField())).order_by('name')[:30])
        for person in students:
            person.batch_names = [e.batch.name for e in person.enrollments.all()]
            st = student_totals.get(person.pk, {'billed': Decimal('0'), 'paid': Decimal('0'), 'pending': Decimal('0'), 'overdue': 0})
            person.fee_billed = st['billed']
            person.fee_paid = st['paid']
            person.fee_pending = st['pending']
            if st['billed'] == 0:
                person.fee_status = 'No bills'
            elif st['pending'] == 0:
                person.fee_status = 'Paid'
            elif st['overdue'] > 0:
                person.fee_status = 'Overdue'
            elif st['paid'] > 0:
                person.fee_status = 'Part paid'
            else:
                person.fee_status = 'Pending'
    return render(request, 'core/fees.html', {
        'title': 'Fees & payments',
        'rows': invoices, 'q': q, 'state': state,
        'states': ['Open', 'Part paid', 'Pending confirmation', 'Overdue', 'Paid'],
        'student_query': student_query, 'students': students,
        'total_billed': total_billed, 'total_collected': total_collected, 'total_pending': total_pending,
        'overdue_count': len(overdue_invoices), 'overdue_amount': overdue_amount,
        'cash_collected': cash_collected, 'online_collected': online_collected, 'other_collected': other_collected,
        'batch_overview': batch_overview,
        'pending_confirmations': pending_confirmations, 'pending_conf_total': pending_conf_total,
        'is_owner': request.membership.role == 'owner',
    })

@tenant_view('finance')
def batch_fees(request, pk):
    batch = get_object_or_404(Batch.objects.select_related('teacher'), pk=pk, institute=request.tenant)
    enrollments = list(Enrollment.objects.filter(institute=request.tenant, batch=batch).select_related('student').order_by('student__name'))
    student_ids = [e.student_id for e in enrollments]
    schedules = {s.student_id: s for s in BillingSchedule.objects.filter(institute=request.tenant, student_id__in=student_ids)}
    invoices = list(Invoice.objects.filter(institute=request.tenant, student_id__in=student_ids).select_related('student').prefetch_related('payments'))
    by_student = {}
    for inv in invoices:
        by_student.setdefault(inv.student_id, []).append(inv)
    student_rows = []
    batch_billed = Decimal('0')
    batch_collected = Decimal('0')
    batch_pending = Decimal('0')
    for e in enrollments:
        s = e.student
        s_invs = by_student.get(s.pk, [])
        billed = sum((i.amount for i in s_invs), Decimal('0'))
        paid = sum((i.paid for i in s_invs), Decimal('0'))
        pending = sum((i.balance for i in s_invs), Decimal('0'))
        pending_conf = sum((i.pending_confirmation_amount for i in s_invs), Decimal('0'))
        overdue_cnt = sum(1 for i in s_invs if i.state == 'Overdue')
        if not s_invs:
            status = 'No bills'
        elif pending == 0:
            status = 'Paid'
        elif pending_conf > 0 and pending == pending_conf:
            status = 'Pending confirmation'
        elif overdue_cnt > 0:
            status = 'Overdue'
        elif paid > 0:
            status = 'Part paid'
        else:
            status = 'Open'
        batch_billed += billed
        batch_collected += paid
        batch_pending += pending
        next_unpaid = next((i for i in reversed(s_invs) if i.available_balance > 0), None)
        student_rows.append({
            'student': s,
            'schedule': schedules.get(s.pk),
            'billed': billed, 'paid': paid, 'pending': pending,
            'pending_conf': pending_conf, 'status': status,
            'invoice_count': len(s_invs), 'next_unpaid': next_unpaid,
        })
    collection_pct = round(batch_collected * 100 / batch_billed) if batch_billed > 0 else 0
    return render(request, 'core/batch_fees.html', {
        'title': f'Fees · {batch.name}',
        'batch': batch,
        'student_rows': student_rows,
        'invoices': invoices,
        'batch_billed': batch_billed,
        'batch_collected': batch_collected,
        'batch_pending': batch_pending,
        'collection_pct': collection_pct,
    })

@require_POST
@tenant_view('finance')
def toggle_admin_confirmation(request):
    if request.membership.role != 'owner':
        raise PermissionDenied
    try:
        with transaction.atomic():
            lock_writable(request.tenant)
            request.tenant.require_admin_payment_confirmation = not request.tenant.require_admin_payment_confirmation
            request.tenant.save(update_fields=['require_admin_payment_confirmation'])
            audit(request.tenant, request.user, 'admin payment confirmation toggled', request.tenant)
        state_label = 'enabled' if request.tenant.require_admin_payment_confirmation else 'disabled'
        messages.success(request, f'Centre admin confirmation for staff offline collections is now {state_label}.')
    except ValidationError as error:
        messages.error(request, '; '.join(error.messages))
    return redirect('fees', slug=request.tenant.slug)

@require_POST
@tenant_view('finance')
def confirm_payment_view(request, pk):
    if request.membership.role != 'owner':
        raise PermissionDenied
    p = get_object_or_404(Payment, pk=pk, institute=request.tenant)
    try:
        confirm_payment(request.tenant, request.user, p.pk)
        messages.success(request, f'Payment {p.number} confirmed. Official receipt is ready.')
    except ValidationError as error:
        messages.error(request, '; '.join(error.messages))
    next_url = request.POST.get('next')
    if next_url == 'invoice':
        return redirect('invoice', slug=request.tenant.slug, pk=p.invoice_id)
    return redirect('fees', slug=request.tenant.slug)

@require_POST
@tenant_view('finance')
def reject_payment_view(request, pk):
    if request.membership.role != 'owner':
        raise PermissionDenied
    p = get_object_or_404(Payment, pk=pk, institute=request.tenant)
    try:
        reject_payment(request.tenant, request.user, p.pk)
        messages.info(request, f'Pending entry {p.number} rejected. Invoice balance released.')
    except ValidationError as error:
        messages.error(request, '; '.join(error.messages))
    next_url = request.POST.get('next')
    if next_url == 'invoice':
        return redirect('invoice', slug=request.tenant.slug, pk=p.invoice_id)
    return redirect('fees', slug=request.tenant.slug)

@tenant_view('finance')
def student_fees(request, pk):
    student = get_object_or_404(Person, pk=pk, institute=request.tenant, kind='student')
    schedule = BillingSchedule.objects.filter(institute=request.tenant, student=student).first()
    action = request.POST.get('action') if request.method == 'POST' else None
    form = BillingScheduleForm(request.POST if action == 'save_schedule' else None, instance=schedule, initial={'amount': student.standard_fee, 'starts_on': student.joined_on.replace(day=1)})
    waiver = BillingWaiver.objects.filter(institute=request.tenant, schedule=schedule).first() if schedule else None
    waiver_form = BillingWaiverForm(request.POST if action == 'record_waiver' else None, prefix='waiver', initial={'starts_on': student.joined_on, 'ends_on': schedule.starts_on - timedelta(days=1) if schedule else None})
    if request.method == 'POST':
        if action == 'save_schedule' and form.is_valid():
            try:
                with transaction.atomic():
                    lock_writable(request.tenant)
                    if schedule:
                        original = BillingSchedule.objects.select_for_update().get(pk=schedule.pk, institute=request.tenant)
                        if (original.invoices.exists() or waiver) and (form.cleaned_data['starts_on'] != original.starts_on or form.cleaned_data['interval_months'] != original.interval_months):
                            raise ValidationError('The first billing month and interval are locked after bills or a waiver are recorded. Adjust the fee amount for future periods.')
                    obj = form.save(commit=False)
                    obj.institute, obj.student = request.tenant, student
                    obj.full_clean()
                    obj.save()
                    audit(request.tenant, request.user, 'billing schedule saved', obj)
                messages.success(request, 'Billing schedule saved. Generate due periods when ready.')
                return redirect('student_fees', slug=request.tenant.slug, pk=student.pk)
            except ValidationError as error: form.add_error(None, '; '.join(error.messages))
        elif action == 'generate_due' and schedule:
            try:
                count = generate_due_invoices(request.tenant, request.user, schedule.pk)
                messages.success(request, f'Created {count} due fee period(s).')
                return redirect('student_fees', slug=request.tenant.slug, pk=student.pk)
            except ValidationError as error: messages.error(request, '; '.join(error.messages))
        elif action == 'record_waiver' and schedule and waiver_form.is_valid():
            try:
                record_prebilling_waiver(request.tenant, request.user, schedule.pk, waiver_form.cleaned_data['starts_on'], waiver_form.cleaned_data['ends_on'], waiver_form.cleaned_data['reason'])
                messages.success(request, 'The agreed tuition waiver was recorded. No scheduled invoice or payment was created for it.')
                return redirect('student_fees', slug=request.tenant.slug, pk=student.pk)
            except ValidationError as error: waiver_form.add_error(None, '; '.join(error.messages))
        elif action not in ('save_schedule', 'generate_due', 'record_waiver'):
            raise Http404
    invoices = list(Invoice.objects.filter(institute=request.tenant, student=student).prefetch_related('payments'))
    batches = list(Batch.objects.filter(institute=request.tenant, enrollments__student=student).distinct().order_by('name'))
    return render(request, 'core/student_fees.html', {'title': f'Fees for {student.name}', 'student': student, 'schedule': schedule, 'waiver': waiver, 'waiver_form': waiver_form, 'batches': batches, 'form': form, 'invoices': invoices, 'outstanding': sum((item.balance for item in invoices), Decimal('0')), 'paid': sum((item.paid for item in invoices), Decimal('0'))})

@never_cache
@require_GET
@tenant_view('finance')
def finance_student_photo(request, pk):
    student = get_object_or_404(Person, pk=pk, institute=request.tenant, kind='student')
    if not student.photo_jpeg: raise Http404
    response = FileResponse(BytesIO(student.photo_jpeg), content_type='image/jpeg')
    response['X-Content-Type-Options'] = 'nosniff'
    response['Referrer-Policy'] = 'no-referrer'
    return response

@tenant_view('finance')
def gateway_settings(request):
    if request.membership.role != 'owner': raise PermissionDenied
    connection = PaymentGatewayConnection.objects.filter(institute=request.tenant, provider='razorpay').first()
    form = GatewaySetupForm(request.POST or None, initial={'key_id': connection.key_id if connection else '', 'enabled': connection.enabled if connection else False})
    if request.method == 'POST' and form.is_valid():
        try:
            with transaction.atomic():
                lock_writable(request.tenant)
                if connection and OnlinePaymentAttempt.objects.filter(connection=connection, status__in=['creating', 'pending', 'reconcile']).exists():
                    raise ValidationError('Resolve pending online payments before changing gateway credentials.')
                connection = connection or PaymentGatewayConnection(institute=request.tenant, provider='razorpay')
                connection.key_id = form.cleaned_data['key_id']
                connection.encrypted_key_secret = encrypt_secret(form.cleaned_data['key_secret'])
                connection.encrypted_webhook_secret = encrypt_secret(form.cleaned_data['webhook_secret'])
                connection.enabled = form.cleaned_data['enabled']
                connection.test_mode = True
                connection.full_clean()
                connection.save()
                audit(request.tenant, request.user, 'gateway test settings saved', connection)
            messages.success(request, 'Razorpay test settings saved. Use its test dashboard and a public HTTPS webhook before trying checkout.')
            return redirect('gateway_settings', slug=request.tenant.slug)
        except ValidationError as error: form.add_error(None, '; '.join(error.messages))
    webhook_url = request.build_absolute_uri(reverse('razorpay_webhook', kwargs={'slug': request.tenant.slug, 'token': connection.webhook_token})) if connection else None
    return render(request, 'core/gateway_settings.html', {'title': 'Payment gateway setup', 'form': form, 'connection': connection, 'webhook_url': webhook_url, 'encryption_ready': bool(os.environ.get('GATEWAY_ENCRYPTION_KEY')), 'gateway_ready': gateway_ready(connection)})

@require_POST
@tenant_view('finance')
def start_office_online(request, pk):
    invoice = get_object_or_404(Invoice, pk=pk, institute=request.tenant)
    form = OnlineAmountForm(request.POST)
    if form.is_valid():
        try:
            attempt = create_online_attempt(request.tenant, request.user, invoice.pk, form.cleaned_data['amount'], 'office')
            return redirect('office_online_status', slug=request.tenant.slug, token=attempt.token)
        except ValidationError as error: messages.error(request, '; '.join(error.messages))
    else: messages.error(request, 'Enter an online amount from ₹1 up to the outstanding balance.')
    return redirect('invoice', slug=request.tenant.slug, pk=pk)

@never_cache
@tenant_view('finance')
def office_online_status(request, token):
    attempt = get_object_or_404(OnlinePaymentAttempt.objects.select_related('invoice__student', 'payment'), token=token, institute=request.tenant)
    return render(request, 'core/online_status.html', {'title': 'Online payment status', 'attempt': attempt, 'public': False})

@never_cache
@tenant_view('finance')
def office_online_qr(request, token):
    attempt = get_object_or_404(OnlinePaymentAttempt, token=token, institute=request.tenant, status='pending')
    qr = QRCode(box_size=8, border=4)
    qr.add_data(attempt.checkout_url)
    qr.make(fit=True)
    output = BytesIO()
    qr.make_image(image_factory=SvgPathImage).save(output)
    response = HttpResponse(output.getvalue(), content_type='image/svg+xml')
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'no-store'
    return response

@require_POST
@tenant_view('finance')
def verify_office_online(request, token):
    attempt = get_object_or_404(OnlinePaymentAttempt, token=token, institute=request.tenant, status__in=['pending', 'paid', 'reconcile'])
    if not attempt.provider_link_id:
        messages.warning(request, 'No Razorpay payment link was recorded for this attempt. Cancel it to unlock the invoice.')
        return redirect('office_online_status', slug=request.tenant.slug, token=token)
    try:
        payment = settle_online_attempt(attempt.connection, attempt, f'manual:{attempt.token.hex}')
        if payment: messages.success(request, 'Provider-confirmed test payment recorded.')
        else: messages.warning(request, 'Provider payment needs reconciliation; no receipt was created.')
    except ValidationError as error:
        try:
            if close_inactive_online_attempt(attempt.connection, attempt): messages.info(request, 'Provider link expired or was cancelled without payment. The invoice is available again.')
            else: messages.warning(request, '; '.join(error.messages))
        except ValidationError: messages.warning(request, 'The provider could not confirm this payment yet. Try again later.')
    return redirect('office_online_status', slug=request.tenant.slug, token=token)

@require_POST
@tenant_view('finance')
def cancel_office_online(request, token):
    attempt = get_object_or_404(OnlinePaymentAttempt, token=token, institute=request.tenant)
    try:
        payment = cancel_online_attempt(request.tenant, request.user, attempt.token)
        if payment:
            messages.success(request, 'The provider already captured this payment. Receipt recorded.')
            return redirect('receipt', slug=request.tenant.slug, pk=payment.pk)
        messages.info(request, 'Online payment request cancelled. The invoice is available again.')
        return redirect('invoice', slug=request.tenant.slug, pk=attempt.invoice_id)
    except ValidationError as error:
        messages.warning(request, '; '.join(error.messages))
        return redirect('office_online_status', slug=request.tenant.slug, token=token)

@require_POST
@never_cache
def start_public_online(request, slug, pk):
    institute = get_object_or_404(Institute, slug=slug)
    student = _public_student(institute, pk)
    if not _public_student_verified(request, institute, student): raise Http404
    key = f'public-gateway-start:{institute.pk}:{student.pk}:{_client_ip(request)}'
    if cache.get(key, 0) >= 5: return HttpResponse('Too many payment requests. Try again later.', status=429)
    try: invoice_id = int(request.POST.get('invoice_id', ''))
    except ValueError: raise Http404
    invoice = get_object_or_404(Invoice, pk=invoice_id, institute=institute, student=student)
    form = OnlineAmountForm(request.POST)
    if form.is_valid():
        try:
            cache.set(key, cache.get(key, 0) + 1, 3600)
            attempt = create_online_attempt(institute, None, invoice.pk, form.cleaned_data['amount'], 'public')
            return redirect('public_online_status', slug=slug, pk=student.pk, token=attempt.token)
        except ValidationError as error: messages.error(request, '; '.join(error.messages))
    else: messages.error(request, 'Enter an online amount from ₹1 up to the outstanding balance.')
    return redirect('public_fee_profile', slug=slug, pk=student.pk)

@never_cache
def public_online_status(request, slug, pk, token):
    institute = get_object_or_404(Institute, slug=slug)
    student = _public_student(institute, pk)
    if not _public_student_verified(request, institute, student): raise Http404
    attempt = get_object_or_404(OnlinePaymentAttempt.objects.select_related('invoice__student', 'payment'), token=token, institute=institute, invoice__student=student, source='public')
    return _private_portal_response(request, 'core/online_status.html', {'title': 'Online payment status', 'attempt': attempt, 'public': True, 'institute': institute})

@require_POST
@never_cache
def verify_public_online(request, slug, pk, token):
    institute = get_object_or_404(Institute, slug=slug)
    student = _public_student(institute, pk)
    if not _public_student_verified(request, institute, student): raise Http404
    attempt = get_object_or_404(OnlinePaymentAttempt, token=token, institute=institute, invoice__student=student, source='public', status__in=['pending', 'paid', 'reconcile'])
    key = f'public-gateway-check:{institute.pk}:{attempt.pk}:{_client_ip(request)}'
    if cache.get(key, 0) >= 5: return HttpResponse('Too many status checks. Try again later.', status=429)
    cache.set(key, cache.get(key, 0) + 1, 300)
    if not attempt.provider_link_id:
        messages.warning(request, 'This payment request could not be completed. Ask the centre to clear it.')
        return redirect('public_online_status', slug=slug, pk=student.pk, token=token)
    try:
        payment = settle_online_attempt(attempt.connection, attempt, f'manual:{attempt.token.hex}')
        if payment: messages.success(request, 'Provider-confirmed test payment recorded.')
        else: messages.warning(request, 'The centre needs to reconcile this payment.')
    except ValidationError as error:
        try:
            if close_inactive_online_attempt(attempt.connection, attempt): messages.info(request, 'Provider link expired or was cancelled without payment.')
            else: messages.warning(request, '; '.join(error.messages))
        except ValidationError: messages.warning(request, 'The provider could not confirm this payment yet. Try again later.')
    return redirect('public_online_status', slug=slug, pk=student.pk, token=token)

@csrf_exempt
@require_POST
def razorpay_webhook(request, slug, token):
    if not settings.SANDBOX_ENABLED: raise Http404
    connection = PaymentGatewayConnection.objects.filter(institute__slug=slug, provider='razorpay', webhook_token=token, enabled=True, test_mode=True).first()
    if not connection: raise Http404
    try:
        payload = verify_webhook(connection, request.body, request.headers.get('X-Razorpay-Signature', ''))
        event_id = request.headers.get('X-Razorpay-Event-Id', '')
        if not event_id or len(event_id) > 120: raise ValidationError('Missing event ID.')
        if payload.get('event') != 'payment_link.paid': return HttpResponse(status=200)
        link_id = payload.get('payload', {}).get('payment_link', {}).get('entity', {}).get('id', '')
        attempt = OnlinePaymentAttempt.objects.filter(institute=connection.institute, connection=connection, provider_link_id=link_id).first()
        if not attempt: raise ValidationError('Unknown payment link.')
        settle_online_attempt(connection, attempt, event_id)
    except (ValidationError, AttributeError, TypeError):
        return HttpResponse('Gateway event was not accepted.', status=400)
    return HttpResponse(status=200)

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
    form = PublicFeeSearchForm(request.POST or None)
    results = None
    error = None
    if request.method == 'POST':
        ip = _client_ip(request)
        search_key = f'public-fee-search:{institute.pk}:{ip}'
        search_attempts = cache.get(search_key, 0)
        if search_attempts >= 60:
            return HttpResponse('Too many lookups. Try again in 15 minutes.', status=429)
        cache.set(search_key, search_attempts + 1, 900)
        if form.is_valid():
            results = _public_student_matches(institute, form.cleaned_data['query'])
    return _private_portal_response(request, 'core/payment_portal.html', {'title': f'Fees · {institute.name}', 'institute': institute, 'form': form, 'results': results, 'error': error, 'whatsapp_contact_url': click_to_chat(connection.phone) if connection else None})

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
    return list(Person.objects.filter(institute=institute, kind='student', active=True).filter(Q(name__icontains=query) | Q(code__iexact=query) | Q(school_roll_number__iexact=query) | Q(guardian__icontains=query) | Q(father_name__icontains=query) | Q(pk__in=phone_ids)).defer('photo_jpeg').order_by('name', 'pk')[:10])

def _private_portal_response(request, template, context):
    response = render(request, template, context)
    response['X-Robots-Tag'] = 'noindex, nofollow'
    response['Referrer-Policy'] = 'same-origin'
    return response

def _public_student(institute, pk):
    return get_object_or_404(Person, pk=pk, institute=institute, kind='student', active=True)

def _public_verification_key(institute, student):
    return f'fee_verified_{institute.pk}_{student.pk}'

def _public_student_verified(request, institute, student):
    expires = request.session.get(_public_verification_key(institute, student), 0)
    return isinstance(expires, (int, float)) and expires > timezone.now().timestamp()

@never_cache
def public_fee_profile(request, slug, pk):
    institute = get_object_or_404(Institute, slug=slug)
    student = _public_student(institute, pk)
    if not _public_student_verified(request, institute, student):
        error = None
        if request.method == 'POST':
            throttle_key = f'public-fee-verify:{institute.pk}:{student.pk}:{_client_ip(request)}'
            attempts = cache.get(throttle_key, 0)
            if attempts >= 5:
                return HttpResponse('Too many attempts. Try again in 15 minutes.', status=429)
            cache.set(throttle_key, attempts + 1, 900)
            entered = _indian_phone(request.POST.get('phone', ''))
            registered = _indian_phone(student.phone)
            if entered and registered and secrets.compare_digest(entered, registered):
                request.session[_public_verification_key(institute, student)] = int(timezone.now().timestamp()) + 900
                cache.delete(throttle_key)
                return redirect('public_fee_profile', slug=slug, pk=student.pk)
            error = 'The phone number does not match this student. Ask the centre to check its records.'
        return _private_portal_response(request, 'core/public_fee_verify.html', {
            'title': 'Confirm registered phone', 'institute': institute, 'student': student, 'error': error,
        })
    invoices = list(Invoice.objects.filter(institute=institute, student=student).prefetch_related('payments'))
    outstanding = sum((item.balance for item in invoices), Decimal('0'))
    paid = sum((item.paid for item in invoices), Decimal('0'))
    connection = PaymentGatewayConnection.objects.filter(institute=institute, provider='razorpay', enabled=True).first()
    pending = {a.invoice_id: a for a in OnlinePaymentAttempt.objects.filter(institute=institute, invoice__student=student, status='pending', source='public')}
    for item in invoices: item.pending_public_attempt = pending.get(item.pk)
    return _private_portal_response(request, 'core/public_fee_profile.html', {'title': f'Fees for {student.name}', 'institute': institute, 'student': student, 'invoices': invoices, 'outstanding': outstanding, 'paid': paid, 'gateway_available': bool(settings.SANDBOX_ENABLED and gateway_ready(connection))})

@never_cache
def public_student_photo(request, slug, pk):
    institute = get_object_or_404(Institute, slug=slug)
    student = _public_student(institute, pk)
    if not _public_student_verified(request, institute, student): raise Http404
    if not student.photo_jpeg: raise Http404
    response = FileResponse(BytesIO(student.photo_jpeg), content_type='image/jpeg')
    response['X-Content-Type-Options'] = 'nosniff'
    response['X-Robots-Tag'] = 'noindex, nofollow'
    response['Referrer-Policy'] = 'no-referrer'
    return response

@tenant_view('finance')
def invoice(request, pk):
    obj = get_object_or_404(Invoice.objects.select_related('student').prefetch_related('payments__recorded_by', 'payments__confirmed_by'), pk=pk, institute=request.tenant)
    is_owner = request.membership.role == 'owner'
    require_admin_conf = request.tenant.require_admin_payment_confirmation and not is_owner
    form = PaymentForm(request.POST or None, initial={'amount': obj.available_balance, 'method': 'cash', 'idempotency_key': uuid.uuid4()})
    if request.method == 'POST' and form.is_valid():
        try:
            hold = bool(form.cleaned_data.get('hold_for_confirmation')) or require_admin_conf
            online_amt = form.cleaned_data.get('online_amount') or Decimal('0')
            p, attempt = collect_split_payment(
                request.tenant, request.user, obj.pk,
                form.cleaned_data['amount'], online_amt,
                form.cleaned_data['method'], form.cleaned_data['reference'],
                form.cleaned_data['idempotency_key'], require_confirmation=hold,
            )
        except ValidationError as e:
            form.add_error(None, '; '.join(e.messages))
        else:
            if attempt:
                msg = 'Offline portion recorded' + (' (pending admin confirmation)' if p and p.status == 'pending_confirmation' else '') + '; online checkout link created.' if p else 'Online checkout link created.'
                messages.success(request, msg)
                return redirect('office_online_status', slug=request.tenant.slug, token=attempt.token)
            if p.status == 'pending_confirmation':
                messages.info(request, 'Offline collection submitted for centre admin confirmation.')
            else:
                messages.success(request, 'Payment recorded. Receipt is ready.')
            return redirect('receipt', slug=request.tenant.slug, pk=p.pk)
    connection = PaymentGatewayConnection.objects.filter(institute=request.tenant, provider='razorpay', enabled=True).first()
    pending = OnlinePaymentAttempt.objects.filter(institute=request.tenant, invoice=obj, status__in=['creating', 'pending', 'reconcile']).first()
    pending_confirmations = [p for p in obj.payments.all() if p.status == 'pending_confirmation']
    return render(request, 'core/invoice.html', {
        'title': obj.number, 'invoice': obj, 'form': form,
        'sandbox_key': uuid.uuid4(),
        'gateway_available': bool(settings.SANDBOX_ENABLED and gateway_ready(connection)),
        'pending_online': pending,
        'pending_confirmations': pending_confirmations,
        'is_owner': is_owner,
        'require_admin_conf': require_admin_conf,
    })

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
    requested = request.GET.get('show') == '1'
    rows = AuditEvent.objects.filter(institute=request.tenant).select_related('actor')[:200] if requested else None
    return render(request, 'core/audit.html', {'title': 'Activity log', 'requested': requested, 'rows': rows})
