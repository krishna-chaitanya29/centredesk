import csv
import os
import re
import uuid
import calendar
import secrets
from io import BytesIO
from datetime import date as date_cls, timedelta
from urllib.parse import urlencode
from decimal import Decimal
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.core.cache import cache
from django.core.exceptions import ValidationError, PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction, connection
from django.db.models import Q, BooleanField, Case, Prefetch, Value, When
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
from .models import Institute, Membership, Subscription, Person, Batch, Enrollment, ClassSession, Attendance, AttendanceDisplayPreference, Invoice, Payment, AuditEvent, WhatsAppConnection, BillingSchedule, BillingWaiver, PaymentGatewayConnection, OnlinePaymentAttempt, PlatformPage, OfficialSiteConfig, PlatformAlert, Enquiry, AcademicYear, SubscriptionOrder, PlatformPlanConfig
from .spreadsheet import build_xlsx_bytes
from .forms import InstituteForm, SignupForm, PersonForm, TeacherForm, BatchForm, BatchQuickPersonForm, EnrollmentForm, SessionForm, InvoiceForm, PaymentForm, BillingScheduleForm, BillingWaiverForm, GatewaySetupForm, OnlineAmountForm, MemberForm, PlanForm, AttendanceFilter, AttendanceHistoryFilter, AttendanceDisplayForm, PublicFeeSearchForm, PublicFeeVerifyForm, WhatsAppConnectionForm, WhatsAppConsentForm, AnnouncementDraftForm, WhatsAppCampaignForm, InstituteSettingsForm, EnquiryForm, EnquiryUpdateForm, StudentImportForm, WeeklyScheduleForm, AcademicYearForm, SessionRolloverForm, SubscriptionCheckoutForm, PlatformProvisionForm, PlatformSubscriptionForm, PlatformPasswordResetForm, PlatformPageForm, OfficialSiteConfigForm, PlatformAlertForm, PlatformPlanConfigForm
from .access import tenant_view
from .services import add_months, setup_admission_billing, save_record, sync_person_batches, sync_batch_students, apply_batch_fee_to_student, delete_empty_batch, record_payment, confirm_payment, reject_payment, refund_payment, collect_split_payment, collect_selected_invoices, collect_student_payment, waive_invoice, record_prebilling_waiver, generate_due_invoices, generate_all_due_invoices, generate_weekly_sessions, import_students_csv, convert_enquiry_to_student, rollover_academic_year, submit_subscription_order, approve_subscription_order, create_online_attempt, settle_online_attempt, close_inactive_online_attempt, cancel_online_attempt, provision_institute_for_owner, lock_writable, audit
from .online_gateway import PROVIDER_SPECS, build_upi_uri, connection_usable_in_runtime, decrypt_config, encrypt_config, encrypt_secret, get_active_connection, is_connection_ready, verify_cashfree_webhook, verify_phonepe_webhook, verify_webhook, gateway_ready
from .gateways import SandboxGateway
from .whatsapp import click_to_chat, build_whatsapp_queue, send_official_whatsapp_message, PACING_PRESETS
from .storage import read_person_photo

def _person_has_photo_annotation():
    return Case(
        When(~Q(photo_object_key=''), then=Value(True)),
        When(photo_jpeg__isnull=False, then=Value(True)),
        default=Value(False),
        output_field=BooleanField(),
    )

def _serve_person_photo(person, *, public=False):
    data = read_person_photo(person)
    if not data:
        raise Http404
    response = FileResponse(BytesIO(data), content_type='image/jpeg')
    response['X-Content-Type-Options'] = 'nosniff'
    response['Referrer-Policy'] = 'no-referrer'
    if public:
        response['X-Robots-Tag'] = 'noindex, nofollow'
    return response

def _client_ip(request):
    if os.getenv('TRUST_PROXY') == '1':
        forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
        if forwarded:
            return forwarded.split(',')[0].strip() or 'unknown'
    return request.META.get('REMOTE_ADDR', 'unknown')

class ThrottledLoginView(LoginView):
    template_name = 'registration/login.html'
    extra_context = {'title': 'Sign in'}
    redirect_authenticated_user = True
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
    extra_context = {'title': 'Platform sign in'}
    redirect_authenticated_user = False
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
        'support_email': saved.contact_email if saved else os.getenv('SUPPORT_EMAIL', 'kc.koti85131@gmail.com'),
        'support_phone': saved.contact_phone if saved else os.getenv('SUPPORT_PHONE', '+91 8309291184'),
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
        'contact_email': saved.contact_email if saved else os.getenv('SUPPORT_EMAIL', 'kc.koti85131@gmail.com'),
        'contact_phone': saved.contact_phone if saved else os.getenv('SUPPORT_PHONE', '+91 8309291184'),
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

@login_required(login_url='/platform/login/')
def platform_site_edit(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    site = OfficialSiteConfig.objects.first() or OfficialSiteConfig()
    form = OfficialSiteConfigForm(request.POST or None, instance=site)
    if request.method == 'POST' and form.is_valid():
        obj = form.save(commit=False)
        obj.updated_by = request.user
        obj.save()
        messages.success(request, 'Official landing page settings saved and published live.')
        return redirect('platform_site_edit')
    return render(request, 'core/platform_site_edit.html', {'title': 'Official landing page', 'form': form, 'site': site})

@login_required(login_url='/platform/login/')
def platform_alerts(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    form = PlatformAlertForm(request.POST if (request.method == 'POST' and request.POST.get('action') == 'create') else None)
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'create' and form.is_valid():
            obj = form.save(commit=False)
            obj.created_by = request.user
            obj.save()
            form.save_m2m()
            messages.success(request, f'Alert "{obj.title}" published.')
            return redirect('platform_alerts')
        elif action == 'toggle':
            alert = get_object_or_404(PlatformAlert, pk=request.POST.get('alert_id'))
            alert.active = not alert.active
            alert.save(update_fields=['active'])
            messages.success(request, f'Alert "{alert.title}" {"activated" if alert.active else "paused"}.')
            return redirect('platform_alerts')
        elif action == 'delete':
            alert = get_object_or_404(PlatformAlert, pk=request.POST.get('alert_id'))
            alert.delete()
            messages.success(request, 'Alert deleted.')
            return redirect('platform_alerts')
    alerts = list(PlatformAlert.objects.prefetch_related('target_institutes').select_related('created_by'))
    active_alerts_count = sum(1 for a in alerts if a.active)
    paused_alerts_count = len(alerts) - active_alerts_count
    global_alerts_count = sum(1 for a in alerts if a.target_all)
    targeted_alerts_count = len(alerts) - global_alerts_count
    return render(request, 'core/platform_alerts.html', {
        'title': 'Broadcast alerts',
        'form': form,
        'alerts': alerts,
        'active_alerts_count': active_alerts_count,
        'paused_alerts_count': paused_alerts_count,
        'global_alerts_count': global_alerts_count,
        'targeted_alerts_count': targeted_alerts_count,
    })

@login_required(login_url='/platform/login/')
def platform_pricing(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    defaults = Subscription.PLAN_DETAILS
    for code, info in defaults.items():
        PlatformPlanConfig.objects.get_or_create(
            code=code,
            defaults={
                'label': info['label'],
                'monthly_price_inr': info['price_inr'],
                'annual_price_inr': info['price_inr'] * 10,
                'student_limit': info['students'],
                'summary': info['summary'],
                'is_featured': code == 'growth',
                'is_active': True,
            },
        )
    plans_qs = list(PlatformPlanConfig.objects.all().order_by('monthly_price_inr', 'pk'))
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'save_plan':
            code = request.POST.get('code')
            obj = get_object_or_404(PlatformPlanConfig, code=code)
            form = PlatformPlanConfigForm(request.POST, instance=obj, prefix=code)
            if form.is_valid():
                form.save()
                messages.success(request, f'Updated {obj.label} plan pricing and details.')
                return redirect('platform_pricing')
        elif action == 'approve_order':
            try:
                order = approve_subscription_order(request.user, request.POST.get('order_id'))
                messages.success(request, f'Activated {order.number} for {order.institute.name}.')
            except (ValidationError, SubscriptionOrder.DoesNotExist) as error:
                messages.error(request, '; '.join(error.messages) if isinstance(error, ValidationError) else 'Order not found.')
            return redirect('platform_pricing')
        elif action == 'cancel_order':
            order = get_object_or_404(SubscriptionOrder, pk=request.POST.get('order_id'))
            if order.status == 'pending_verification':
                order.status = 'cancelled'
                order.save(update_fields=['status'])
                messages.info(request, f'Cancelled {order.number}.')
            return redirect('platform_pricing')
    plan_forms = [(obj, PlatformPlanConfigForm(instance=obj, prefix=obj.code)) for obj in plans_qs]
    orders = list(SubscriptionOrder.objects.select_related('institute', 'created_by')[:50])
    pending_orders_count = sum(1 for o in orders if o.status == 'pending_verification')
    paid_orders_count = sum(1 for o in orders if o.status == 'paid')
    active_plans_count = sum(1 for p in plans_qs if p.is_active)
    return render(request, 'core/platform_pricing.html', {
        'title': 'Platform plans & pricing',
        'plan_forms': plan_forms,
        'orders': orders,
        'pending_orders_count': pending_orders_count,
        'paid_orders_count': paid_orders_count,
        'active_plans_count': active_plans_count,
    })

def robots_txt(request):
    lines = [
        'User-agent: *',
        'Allow: /',
        'Disallow: /i/',
        'Disallow: /platform/',
        'Disallow: /accounts/',
        'Disallow: /pay/',
        'Disallow: /signup/',
        'Disallow: /admin/',
    ]
    return HttpResponse('\n'.join(lines) + '\n', content_type='text/plain; charset=utf-8')


def home(request):
    if not request.user.is_authenticated:
        site = OfficialSiteConfig.get_solo()
        contact_email = (site.contact_email or os.getenv('SUPPORT_EMAIL', 'kc.koti85131@gmail.com')).strip()
        contact_phone = (site.contact_phone or os.getenv('SUPPORT_PHONE', '+91 8309291184')).strip()
        contact_phone_digits = re.sub(r'\D', '', contact_phone)
        return render(request, 'core/landing.html', {
            'title': 'Institute Operations, Attendance & Fees',
            'site': site,
            'plans': Subscription.get_plan_details(),
            'contact_email': contact_email,
            'contact_phone': contact_phone,
            'contact_phone_digits': contact_phone_digits,
        })
    memberships = list(Membership.objects.filter(user=request.user).select_related('institute'))
    if not request.user.is_superuser and len(memberships) == 1:
        return redirect('centre_home', slug=memberships[0].institute.slug)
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
        people = list(Person.objects.filter(institute=inst).only('kind', 'active', 'photo_object_key', 'photo_size_bytes', 'photo_jpeg'))
        active_students = sum(1 for p in people if p.kind == 'student' and p.active)
        photo_bytes = sum(p.photo_size_bytes or (len(p.photo_jpeg) if p.photo_jpeg else 0) for p in people)
        limit = inst.subscription.student_limit or 0
        rows.append({
            'institute': inst,
            'owners': owners,
            'active_students': active_students,
            'total_people': len(people),
            'team_count': inst.membership_set.count(),
            'photo_kb': round(photo_bytes / 1024, 1),
            'usage_pct': min(100, round(active_students * 100 / limit)) if limit > 0 else 0,
        })
    pending_orders_count = SubscriptionOrder.objects.filter(status='pending_verification').count()
    return render(request, 'core/platform.html', {
        'title': 'Platform operator',
        'rows': rows,
        'writable_count': sum(1 for r in rows if r['institute'].subscription.writable),
        'total_students': sum(r['active_students'] for r in rows),
        'total_people_all': sum(r['total_people'] for r in rows),
        'total_photo_mb': round(sum(r['photo_kb'] for r in rows) / 1024, 2),
        'pending_orders_count': pending_orders_count,
        'provision_form': provision_form,
        'reset_form': reset_form,
        'plans': Subscription.PLANS,
    })

@login_required(login_url='/platform/login/')
def platform_provision(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    provision_form = PlatformProvisionForm(request.POST or None)
    if request.method == 'POST' and provision_form.is_valid():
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
    return render(request, 'core/platform_provision.html', {
        'title': 'Provision institute',
        'form': provision_form,
    })

@login_required(login_url='/platform/login/')
def platform_access(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    from django.contrib.auth import get_user_model
    User = get_user_model()
    reset_form = PlatformPasswordResetForm(request.POST or None)
    if request.method == 'POST' and reset_form.is_valid():
        target = User.objects.filter(username=reset_form.cleaned_data['username'].strip()).first()
        if not target:
            reset_form.add_error('username', 'No user found with that username.')
        else:
            target.set_password(reset_form.cleaned_data['new_password'])
            target.save(update_fields=['password'])
            messages.success(request, f'Password updated for {target.username}. Share it through a secure channel.')
            return redirect('platform')
    return render(request, 'core/platform_access.html', {
        'title': 'Reset user password',
        'form': reset_form,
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
    people = list(Person.objects.filter(institute=inst).only('kind', 'active', 'photo_object_key', 'photo_size_bytes', 'photo_jpeg', 'whatsapp_opt_in'))
    photo_bytes = sum(p.photo_size_bytes or (len(p.photo_jpeg) if p.photo_jpeg else 0) for p in people)
    photo_count = sum(1 for p in people if p.has_photo)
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
    site = OfficialSiteConfig.get_solo()
    days = site.free_trial_days or 14
    if request.method == 'POST':
        signup_key = f'signup:{_client_ip(request)}'
        if cache.get(signup_key, 0) >= 5:
            return HttpResponse('Too many signup attempts. Please try again later.', status=429)
    form = (InstituteForm if request.user.is_authenticated else SignupForm)(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        cache.set(signup_key, cache.get(signup_key, 0) + 1, 3600)
        with transaction.atomic():
            user = request.user if request.user.is_authenticated else form.save()
            tenant = Institute.objects.create(
                name=form.cleaned_data['institute_name'],
                slug=f'{slugify(form.cleaned_data["institute_name"])[:40] or "institute"}-{uuid.uuid4().hex[:8]}',
                institute_type=form.cleaned_data.get('institute_type') or 'coaching',
                city=form.cleaned_data.get('city', ''),
                admin_name=form.cleaned_data.get('admin_name', ''),
                contact_phone=form.cleaned_data.get('contact_phone', ''),
                address=form.cleaned_data.get('address', ''),
            )
            Membership.objects.create(user=user, institute=tenant, role='owner')
            note = 'Auto-granted by system: First 3 months free' if days == 90 else f'Auto-granted by system: First {days} days free'
            Subscription.objects.create(
                institute=tenant,
                plan='starter',
                status='trial',
                valid_until=timezone.localdate() + timedelta(days=days),
                offered_note=note,
                sandbox=bool(settings.SANDBOX_ENABLED),
            )
            audit(tenant, user, 'institute registered', tenant)
        login(request, user)
        messages.success(request, f'Welcome to CentreDesk! Your {days}-day free workspace for {tenant.name} is ready.')
        return redirect('centre_home', slug=tenant.slug)
    subtitle = f'Create a new institute workspace under your signed-in account ({request.user.username}).' if request.user.is_authenticated else site.offer_subtitle
    return render(request, 'core/form.html', {'form': form, 'title': site.offer_title, 'subtitle': subtitle, 'submit_label': 'Create free workspace'})

@tenant_view()
def centre_root(request):
    return redirect('centre_home', slug=request.tenant.slug)

@tenant_view()
def centre_home(request):
    t = request.tenant
    people = Person.objects.filter(institute=t, active=True)
    today = timezone.localdate()
    attendance = Attendance.objects.filter(institute=t, date=today, person__active=True)
    marked = attendance.count()
    present = attendance.filter(status__in=['present', 'late']).count()
    students_count = people.filter(kind='student').count()
    teachers_count = people.filter(kind='teacher').count()
    batches_count = Batch.objects.filter(institute=t, active=True).count()
    sessions_count = ClassSession.objects.filter(institute=t, ends_at__gte=timezone.now()).count()
    has_gateway = PaymentGatewayConnection.objects.filter(institute=t, enabled=True).exists()
    onboarding_steps = [
        {'done': has_gateway, 'label': 'Connect UPI ID or payment gateway', 'url': reverse('gateway_settings', kwargs={'slug': t.slug}) if request.membership.role == 'owner' else reverse('institute_settings', kwargs={'slug': t.slug})},
        {'done': teachers_count > 0, 'label': 'Add teaching staff', 'url': reverse('add', kwargs={'slug': t.slug, 'kind': 'person'})},
        {'done': batches_count > 0, 'label': 'Create first batch', 'url': reverse('add', kwargs={'slug': t.slug, 'kind': 'batch'})},
        {'done': students_count > 0 and sessions_count > 0, 'label': 'Enroll students & schedule', 'url': reverse('add', kwargs={'slug': t.slug, 'kind': 'session'})},
    ]
    setup_done = sum(1 for step in onboarding_steps if step['done'])
    total_active = people.count()
    unmarked_today = max(0, total_active - marked)
    needs_attention = []
    if 'attendance' in request.permissions and unmarked_today > 0:
        needs_attention.append({'tone': 'warning', 'label': f'{unmarked_today} unmarked attendance today', 'cta': 'Mark attendance', 'url': reverse('attendance', kwargs={'slug': t.slug})})
    if 'finance' in request.permissions:
        overdue_cnt = sum(1 for inv in Invoice.objects.filter(institute=t, waived=False).prefetch_related('payments') if inv.state == 'Overdue')
        if overdue_cnt:
            needs_attention.append({'tone': 'error', 'label': f'{overdue_cnt} overdue fee invoice(s)', 'cta': 'View overdue', 'url': f"{reverse('fees', kwargs={'slug': t.slug})}?state=Overdue"})
    if 'records' in request.permissions:
        due_enq = Enquiry.objects.filter(institute=t, follow_up_date__lte=today).exclude(status__in=('converted', 'lost')).count()
        if due_enq:
            needs_attention.append({'tone': 'info', 'label': f'{due_enq} enquiry follow-up(s) due', 'cta': 'Open enquiries', 'url': f"{reverse('enquiries', kwargs={'slug': t.slug})}?follow_up=today"})
    return render(request, 'core/centre_home.html', {
        'title': 'Home',
        'full_page_app': True,
        'today': today,
        'students': students_count,
        'staff': people.exclude(kind='student').count(),
        'batches_count': batches_count,
        'sessions_count': sessions_count,
        'enquiries_open': Enquiry.objects.filter(institute=t, status__in=['new', 'contacted', 'follow_up']).count(),
        'attendance_percent': round(present * 100 / marked) if marked else 0,
        'marked': marked,
        'needs_attention': needs_attention,
        'onboarding_steps': onboarding_steps,
        'show_onboarding': request.membership.role == 'owner' and setup_done < len(onboarding_steps),
        'setup_done': setup_done,
    })

@tenant_view()
def dashboard(request):
    t = request.tenant
    today = timezone.localdate()
    has_finance = 'finance' in request.permissions
    has_records = 'records' in request.permissions

    range_key = request.GET.get('range', 'today').strip().lower()
    if range_key not in ('today', '7d', '30d', 'month', '3m', '1y', 'custom'):
        range_key = 'today'

    start_param = request.GET.get('start', '').strip()
    end_param = request.GET.get('end', '').strip()
    if range_key == 'today':
        start_date = today
        end_date = today
        range_label = 'Today'
    elif range_key == '7d':
        start_date = today - timedelta(days=6)
        end_date = today
        range_label = 'Last 7 days'
    elif range_key == 'month':
        start_date = today.replace(day=1)
        end_date = today
        range_label = today.strftime('%B %Y')
    elif range_key == '3m':
        start_date = add_months(today.replace(day=1), -2)
        end_date = today
        range_label = 'Last 3 months'
    elif range_key == '1y':
        start_date = add_months(today.replace(day=1), -11)
        end_date = today
        range_label = 'Last 12 months'
    elif range_key == 'custom':
        try:
            start_date = date_cls.fromisoformat(start_param)
            end_date = date_cls.fromisoformat(end_param)
            if start_date > end_date:
                start_date, end_date = end_date, start_date
            if (end_date - start_date).days > 730:
                start_date = end_date - timedelta(days=730)
            range_label = f"{start_date.strftime('%d %b %Y')} – {end_date.strftime('%d %b %Y')}"
        except ValueError:
            range_key = '30d'
            start_date = today - timedelta(days=29)
            end_date = today
            range_label = 'Last 30 days'
    else:
        start_date = today - timedelta(days=29)
        end_date = today
        range_label = 'Last 30 days'

    span_days = max(1, (end_date - start_date).days + 1)
    prev_end = start_date - timedelta(days=1)
    prev_start = prev_end - timedelta(days=span_days - 1)

    batches_list = list(Batch.objects.filter(institute=t, active=True).order_by('name'))
    batch_param = request.GET.get('batch', '').strip()
    selected_batch = None
    if batch_param.isdigit():
        selected_batch = next((b for b in batches_list if b.pk == int(batch_param)), None)

    active_people_qs = Person.objects.filter(institute=t, active=True)
    if selected_batch:
        batch_student_ids = list(Enrollment.objects.filter(institute=t, batch=selected_batch).values_list('student_id', flat=True))
        batch_staff_ids = [
            *([selected_batch.teacher_id] if selected_batch.teacher_id else []),
            *selected_batch.additional_teachers.values_list('pk', flat=True),
            *selected_batch.staff_members.values_list('pk', flat=True),
        ]
        scoped_person_ids = set(batch_student_ids) | set(batch_staff_ids)
        scoped_people = active_people_qs.filter(pk__in=scoped_person_ids)
    else:
        batch_student_ids = None
        scoped_person_ids = None
        scoped_people = active_people_qs

    students_count = scoped_people.filter(kind='student').count()
    staff_count = scoped_people.exclude(kind='student').count()
    new_admissions = scoped_people.filter(kind='student', joined_on__range=(start_date, end_date)).count()

    # Attendance analytics in window & prior period
    att_qs = Attendance.objects.filter(institute=t, date__range=(start_date, end_date), person__active=True).select_related('person')
    prev_att_qs = Attendance.objects.filter(institute=t, date__range=(prev_start, prev_end), person__active=True)
    if selected_batch:
        att_qs = att_qs.filter(Q(batch=selected_batch) | Q(person_id__in=scoped_person_ids))
        prev_att_qs = prev_att_qs.filter(Q(batch=selected_batch) | Q(person_id__in=scoped_person_ids))

    att_records = list(att_qs)
    marked = len(att_records)
    present = sum(1 for a in att_records if a.status in ('present', 'late'))
    absent_count = sum(1 for a in att_records if a.status == 'absent')
    late_count = sum(1 for a in att_records if a.status == 'late')
    excused_count = sum(1 for a in att_records if a.status == 'excused')
    attendance_percent = round(present * 100 / marked) if marked else 0

    stu_att = [a for a in att_records if a.person.kind == 'student']
    stf_att = [a for a in att_records if a.person.kind != 'student']
    student_att_pct = round(sum(1 for a in stu_att if a.status in ('present', 'late')) * 100 / len(stu_att)) if stu_att else 0
    staff_att_pct = round(sum(1 for a in stf_att if a.status in ('present', 'late')) * 100 / len(stf_att)) if stf_att else 0

    prev_att_total = prev_att_qs.count()
    prev_att_present = prev_att_qs.filter(status__in=('present', 'late')).count() if prev_att_total else 0
    prev_att_pct = round(prev_att_present * 100 / prev_att_total) if prev_att_total else None
    attendance_delta_pct = (attendance_percent - prev_att_pct) if (marked and prev_att_pct is not None) else None

    # Build time buckets (daily when <= 45 days, monthly otherwise)
    monthly_mode = span_days > 45
    buckets = []
    if monthly_mode:
        cur = start_date.replace(day=1)
        end_m = end_date.replace(day=1)
        while cur <= end_m:
            buckets.append(((cur.year, cur.month), cur.strftime('%b %y')))
            cur = add_months(cur, 1)
    else:
        cur = start_date
        while cur <= end_date:
            buckets.append((cur, cur.strftime('%d %b')))
            cur += timedelta(days=1)

    att_bucket_map = {k: {'s_tot': 0, 's_ok': 0, 't_tot': 0, 't_ok': 0, 'p': 0, 'a': 0, 'l': 0, 'e': 0} for k, _ in buckets}
    for a in att_records:
        bkey = (a.date.year, a.date.month) if monthly_mode else a.date
        slot = att_bucket_map.get(bkey)
        if not slot:
            continue
        is_ok = a.status in ('present', 'late')
        if a.person.kind == 'student':
            slot['s_tot'] += 1
            if is_ok:
                slot['s_ok'] += 1
        else:
            slot['t_tot'] += 1
            if is_ok:
                slot['t_ok'] += 1
        if a.status == 'present':
            slot['p'] += 1
        elif a.status == 'absent':
            slot['a'] += 1
        elif a.status == 'late':
            slot['l'] += 1
        elif a.status == 'excused':
            slot['e'] += 1

    att_series = [
        {
            'label': lbl,
            'student_pct': round(att_bucket_map[k]['s_ok'] * 100 / att_bucket_map[k]['s_tot']) if att_bucket_map[k]['s_tot'] else None,
            'staff_pct': round(att_bucket_map[k]['t_ok'] * 100 / att_bucket_map[k]['t_tot']) if att_bucket_map[k]['t_tot'] else None,
            'present': att_bucket_map[k]['p'],
            'absent': att_bucket_map[k]['a'],
            'late': att_bucket_map[k]['l'],
            'excused': att_bucket_map[k]['e'],
        }
        for k, lbl in buckets
    ]

    # Finance analytics (strictly gated behind 'finance' permission)
    collected = Decimal('0')
    collected_in_range = Decimal('0')
    billed_in_range = Decimal('0')
    outstanding = Decimal('0')
    overdue = []
    overdue_count = 0
    pending_confirmation_count = 0
    collected_delta_pct = None
    collection_rate = 0
    cash_in_range = Decimal('0')
    online_in_range = Decimal('0')
    other_in_range = Decimal('0')
    fee_series = []
    method_mix = []
    inv_list = []

    if has_finance:
        inv_qs = Invoice.objects.filter(institute=t).select_related('student').defer('student__photo_jpeg').prefetch_related('payments')
        pay_qs = Payment.objects.filter(institute=t, status='confirmed').select_related('invoice')
        if selected_batch:
            inv_qs = inv_qs.filter(Q(batch=selected_batch) | Q(student_id__in=batch_student_ids))
            pay_qs = pay_qs.filter(Q(invoice__batch=selected_batch) | Q(invoice__student_id__in=batch_student_ids))
        inv_list = list(inv_qs)
        collected = sum((i.paid for i in inv_list), Decimal('0'))
        outstanding = sum((i.balance for i in inv_list), Decimal('0'))
        overdue_all = [i for i in inv_list if i.state == 'Overdue']
        overdue_count = len(overdue_all)
        overdue = overdue_all[:5]
        pending_confirmation_count = Payment.objects.filter(institute=t, status='pending_confirmation').count()

        confirmed_pays = list(pay_qs.filter(created_at__date__range=(start_date, end_date)))
        prev_pays = list(pay_qs.filter(created_at__date__range=(prev_start, prev_end)))
        collected_in_range = sum((p.amount for p in confirmed_pays), Decimal('0'))
        prev_collected = sum((p.amount for p in prev_pays), Decimal('0'))
        if prev_collected > 0:
            collected_delta_pct = round((collected_in_range - prev_collected) * 100 / prev_collected)
        elif collected_in_range > 0:
            collected_delta_pct = 100

        cash_in_range = sum((p.amount for p in confirmed_pays if p.method == 'cash'), Decimal('0'))
        online_in_range = sum((p.amount for p in confirmed_pays if p.method in ('upi', 'gateway_test', 'gateway_live')), Decimal('0'))
        other_in_range = sum((p.amount for p in confirmed_pays if p.method in ('bank', 'cheque')), Decimal('0'))

        billed_invs = [i for i in inv_list if not i.waived and start_date <= i.due_date <= end_date]
        billed_in_range = sum((i.amount for i in billed_invs), Decimal('0'))
        collection_rate = min(100, round(collected_in_range * 100 / billed_in_range)) if billed_in_range > 0 else (100 if collected_in_range > 0 else 0)

        fee_bucket_map = {k: {'collected': Decimal('0'), 'billed': Decimal('0')} for k, _ in buckets}
        for p in confirmed_pays:
            p_dt = timezone.localtime(p.created_at).date()
            bkey = (p_dt.year, p_dt.month) if monthly_mode else p_dt
            if bkey in fee_bucket_map:
                fee_bucket_map[bkey]['collected'] += p.amount
        for i in billed_invs:
            bkey = (i.due_date.year, i.due_date.month) if monthly_mode else i.due_date
            if bkey in fee_bucket_map:
                fee_bucket_map[bkey]['billed'] += i.amount
        fee_series = [
            {'label': lbl, 'collected': float(fee_bucket_map[k]['collected']), 'billed': float(fee_bucket_map[k]['billed'])}
            for k, lbl in buckets
        ]
        method_mix = [
            {'label': 'Cash', 'value': float(cash_in_range), 'color': '#10b981'},
            {'label': 'UPI / Online', 'value': float(online_in_range), 'color': '#3b82f6'},
            {'label': 'Bank / Cheque', 'value': float(other_in_range), 'color': '#8b5cf6'},
        ]

    # Batch performance health (attendance % in period + fee collection % if finance)
    batch_health = []
    target_batches = [selected_batch] if selected_batch else batches_list[:8]
    if target_batches:
        enr_map = {}
        for sid, bid in Enrollment.objects.filter(institute=t, batch__in=target_batches).values_list('student_id', 'batch_id'):
            enr_map.setdefault(bid, set()).add(sid)
        inv_by_stu = {}
        if has_finance:
            for i in inv_list:
                inv_by_stu.setdefault(i.student_id, []).append(i)
        for b in target_batches:
            b_students = enr_map.get(b.pk, set())
            b_att = [a for a in att_records if a.batch_id == b.pk or a.person_id in b_students]
            b_att_pct = round(sum(1 for a in b_att if a.status in ('present', 'late')) * 100 / len(b_att)) if b_att else None
            b_billed = Decimal('0')
            b_coll = Decimal('0')
            if has_finance and b_students:
                for sid in b_students:
                    for i in inv_by_stu.get(sid, []):
                        if not i.waived:
                            b_billed += i.amount
                        b_coll += i.paid
            b_coll_pct = min(100, round(b_coll * 100 / b_billed)) if b_billed > 0 else None
            batch_health.append({
                'batch': b,
                'students': len(b_students),
                'att_pct': b_att_pct,
                'collected_fmt': _fmt_inr(b_coll),
                'billed_fmt': _fmt_inr(b_billed),
                'coll_pct': b_coll_pct,
            })

    # Enquiry funnel in selected period
    enquiry_total = 0
    enquiry_converted = 0
    enquiry_conversion_pct = 0
    enquiry_funnel = []
    if has_records:
        enq_qs = Enquiry.objects.filter(institute=t, created_at__date__range=(start_date, end_date))
        if selected_batch:
            enq_qs = enq_qs.filter(preferred_batch=selected_batch)
        enqs = list(enq_qs)
        enquiry_total = len(enqs)
        counts_by_st = {'new': 0, 'follow_up': 0, 'converted': 0, 'closed': 0}
        for e in enqs:
            counts_by_st[e.status] = counts_by_st.get(e.status, 0) + 1
        enquiry_converted = counts_by_st['converted']
        enquiry_conversion_pct = round(enquiry_converted * 100 / enquiry_total) if enquiry_total else 0
        enquiry_funnel = [
            {'label': 'New leads', 'count': counts_by_st['new'], 'tone': 'info'},
            {'label': 'Follow-up', 'count': counts_by_st['follow_up'], 'tone': 'warning'},
            {'label': 'Converted', 'count': counts_by_st['converted'], 'tone': 'success'},
            {'label': 'Closed', 'count': counts_by_st['closed'], 'tone': 'neutral'},
        ]

    sessions_qs = ClassSession.objects.filter(institute=t, ends_at__gte=timezone.now()).select_related('batch', 'batch__teacher').defer('batch__teacher__photo_jpeg')
    if selected_batch:
        sessions_qs = sessions_qs.filter(batch=selected_batch)

    analytics_payload = {
        'is_today': range_key == 'today',
        'att_percent': attendance_percent,
        'student_att_pct': student_att_pct,
        'staff_att_pct': staff_att_pct,
        'marked': marked,
        'present': present,
        'absent': absent_count,
        'late': late_count,
        'excused': excused_count,
        'has_finance': has_finance,
        'fee_series': fee_series,
        'method_mix': method_mix,
        'att_series': att_series,
    }

    return render(request, 'core/dashboard.html', {
        'title': 'Overview',
        'today': today,
        'is_today': range_key == 'today',
        'range_key': range_key,
        'range_label': range_label,
        'start_date': start_date,
        'end_date': end_date,
        'span_days': span_days,
        'batches_list': batches_list,
        'selected_batch': selected_batch,
        'students': students_count,
        'staff': staff_count,
        'batches_count': len(batches_list),
        'new_admissions': new_admissions,
        'marked': marked,
        'present': present,
        'absent_count': absent_count,
        'late_count': late_count,
        'excused_count': excused_count,
        'unmarked': max(0, scoped_people.count() - marked) if range_key == 'today' else 0,
        'attendance_percent': attendance_percent,
        'attendance_delta_pct': attendance_delta_pct,
        'student_att_pct': student_att_pct,
        'staff_att_pct': staff_att_pct,
        'outstanding': outstanding,
        'outstanding_display': _fmt_inr(outstanding),
        'collected': collected,
        'collected_in_range': collected_in_range,
        'collected_in_range_display': _fmt_inr(collected_in_range),
        'billed_in_range': billed_in_range,
        'billed_in_range_display': _fmt_inr(billed_in_range),
        'collection_rate': collection_rate,
        'collected_delta_pct': collected_delta_pct,
        'cash_in_range_display': _fmt_inr(cash_in_range),
        'online_in_range_display': _fmt_inr(online_in_range),
        'overdue': overdue,
        'overdue_count': overdue_count,
        'pending_confirmation_count': pending_confirmation_count,
        'batch_health': batch_health,
        'enquiry_total': enquiry_total,
        'enquiry_converted': enquiry_converted,
        'enquiry_conversion_pct': enquiry_conversion_pct,
        'enquiry_funnel': enquiry_funnel,
        'sessions': list(sessions_qs[:5]),
        'analytics_payload': analytics_payload,
    })

@tenant_view()
def people(request):
    q = request.GET.get('q', '').strip()
    kind = request.GET.get('kind', '')
    status = request.GET.get('status', '')
    show_all = request.GET.get('show') == '1'
    requested = True
    base_qs = Person.objects.filter(institute=request.tenant)
    total_people = base_qs.count()
    students_count = base_qs.filter(kind='student').count()
    staff_count = total_people - students_count
    rows = []
    page_obj = None
    if requested:
        qs = base_qs.defer('photo_jpeg').annotate(has_photo_flag=_person_has_photo_annotation()).prefetch_related('status_events', 'enrollments__batch', 'teaching_batches', 'additional_teaching_batches', 'staff_batches')
        if q:
            qs = qs.filter(
                Q(name__icontains=q) | Q(code__icontains=q) | Q(email__icontains=q)
                | Q(school_roll_number__icontains=q) | Q(phone__icontains=q)
                | Q(guardian__icontains=q) | Q(father_name__icontains=q)
            )
        if kind in dict(Person.KINDS):
            qs = qs.filter(kind=kind)
        if status == 'active':
            qs = qs.filter(active=True)
        elif status == 'inactive':
            qs = qs.filter(active=False)
        else:
            status = ''
        page_obj = Paginator(qs, 25).get_page(request.GET.get('page'))
        rows = page_obj.object_list
    else:
        status = ''
    return render(request, 'core/people.html', {'title': 'People', 'rows': rows, 'page_obj': page_obj, 'q': q, 'kind': kind, 'status': status, 'kinds': Person.KINDS, 'requested': requested, 'show_all': show_all, 'total_people': total_people, 'students_count': students_count, 'staff_count': staff_count})

@tenant_view()
def person_detail(request, pk):
    person = get_object_or_404(
        Person.objects.filter(institute=request.tenant).defer('photo_jpeg')
        .annotate(has_photo_flag=_person_has_photo_annotation())
        .prefetch_related('status_events', 'enrollments__batch', 'teaching_batches', 'additional_teaching_batches', 'staff_batches'),
        pk=pk,
    )
    att_qs = Attendance.objects.filter(institute=request.tenant, person=person)
    att_total = att_qs.count()
    att_present = att_qs.filter(status__in=['present', 'late']).count()
    att_absent = att_qs.filter(status='absent').count()
    att_percent = round(att_present * 100 / att_total) if att_total else 0
    recent_attendance = list(att_qs.select_related('batch').order_by('-date')[:10])
    invoices = []
    fee_billed = fee_paid = fee_pending = Decimal('0')
    has_billing_setup = False
    if person.kind == 'student' and 'finance' in request.permissions:
        invoices = list(Invoice.objects.filter(institute=request.tenant, student=person).prefetch_related('payments').order_by('-due_date', '-pk')[:10])
        fee_billed = sum((i.amount for i in invoices if not i.waived), Decimal('0'))
        fee_paid = sum((i.paid for i in invoices), Decimal('0'))
        fee_pending = sum((i.balance for i in invoices), Decimal('0'))
        has_billing_setup = bool(invoices) or BillingSchedule.objects.filter(institute=request.tenant, student=person).exists()
    wa_url = None
    if person.phone:
        try:
            wa_url = click_to_chat(person.phone, f'Hi {person.name}, update from {request.tenant.name}: ')
        except ValidationError:
            wa_url = None
    return render(request, 'core/person_detail.html', {
        'title': person.name,
        'person': person,
        'att_total': att_total,
        'att_present': att_present,
        'att_absent': att_absent,
        'att_percent': att_percent,
        'recent_attendance': recent_attendance,
        'invoices': invoices,
        'fee_billed': fee_billed,
        'fee_paid': fee_paid,
        'fee_pending': fee_pending,
        'has_billing_setup': has_billing_setup,
        'wa_url': wa_url,
        'back_url': reverse('people', kwargs={'slug': request.tenant.slug}),
        'back_label': 'Back to people',
    })

FORM_CONFIG = {
    'person': (Person, PersonForm, 'Person', 'people'),
    'teacher': (Person, TeacherForm, 'Teacher / staff', 'people'),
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
    if pk and kind not in ('person', 'teacher', 'batch', 'session'): raise Http404
    if kind == 'person' and not pk and request.method == 'GET' and request.GET.get('kind') in ('teacher', 'staff'):
        return redirect('add', slug=request.tenant.slug, kind='teacher')
    model, form_class, label, target = FORM_CONFIG[kind]
    instance = get_object_or_404(model, pk=pk, institute=request.tenant) if pk else None
    if kind == 'person' and instance and instance.kind in ('teacher', 'staff') and request.method == 'GET':
        return redirect('edit', slug=request.tenant.slug, kind='teacher', pk=instance.pk)
    if kind == 'teacher' and instance and instance.kind not in ('teacher', 'staff'):
        raise Http404
    is_person_like = kind in ('person', 'teacher')
    form = form_class(request.POST or None, request.FILES or None, instance=instance, tenant=request.tenant) if is_person_like else form_class(request.POST or None, instance=instance, tenant=request.tenant)
    if request.method == 'POST' and form.is_valid():
        try:
            with transaction.atomic():
                draft = form.save(commit=False)
                if kind == 'teacher' and draft.kind not in ('teacher', 'staff'):
                    draft.kind = 'teacher'
                obj = save_record(draft, request.tenant, request.user, code_prefix=form.cleaned_data.get('code_prefix') if is_person_like and not pk else None)
                if is_person_like:
                    batches_picked = list(form.cleaned_data['batches'])
                    sync_person_batches(obj, batches_picked, request.tenant, request.user)
                    if not pk and obj.kind == 'student':
                        adm_cycle = form.cleaned_data.get('admission_fee_cycle', '')
                        eff_fee = obj.standard_fee
                        if not eff_fee and batches_picked:
                            first_priced = next((b.default_fee for b in batches_picked if b.fee_cycle != 'none' and b.default_fee), None)
                            eff_fee = first_priced
                        if adm_cycle in ('1', '3') and eff_fee and eff_fee > 0:
                            setup_admission_billing(
                                request.tenant, request.user, obj, eff_fee, int(adm_cycle),
                                starts_on=form.cleaned_data.get('fee_start_month'),
                                due_day=form.cleaned_data.get('fee_due_day'),
                            )
                if kind == 'batch':
                    form.save_m2m()
                    sync_batch_students(obj, list(form.cleaned_data['students']), request.tenant, request.user)
        except ValidationError as e: form.add_error(None, '; '.join(e.messages))
        else:
            if not pk and is_person_like and obj.kind == 'student':
                messages.success(request, f'Admitted {obj.name} ({obj.code}). Confirm billing terms or collect payment below.')
                return redirect('person_detail', slug=request.tenant.slug, pk=obj.pk)
            if not pk and is_person_like and obj.kind in ('teacher', 'staff'):
                messages.success(request, f'Added {obj.get_kind_display().lower()} {obj.name} ({obj.code}).')
                return redirect('person_detail', slug=request.tenant.slug, pk=obj.pk)
            messages.success(request, f'{label} saved.')
            if kind == 'invoice': return redirect('invoice', slug=request.tenant.slug, pk=obj.pk)
            if kind == 'session': return redirect(f"{reverse('schedule', kwargs={'slug': request.tenant.slug})}?when=upcoming")
            return redirect(target, slug=request.tenant.slug)
    can_delete_batch = kind == 'batch' and instance and not instance.enrollments.exists() and not instance.sessions.exists()
    batch_fee_meta = {}
    if kind == 'person' and not pk:
        for b in Batch.objects.filter(institute=request.tenant, active=True):
            if b.fee_cycle != 'none' and b.default_fee:
                batch_fee_meta[str(b.pk)] = {
                    'name': b.name,
                    'fee': f'{b.default_fee:.0f}',
                    'cycle_label': b.get_fee_cycle_display(),
                    'cycle_val': str(b.fee_interval_months or 1),
                    'due_day': b.due_day or 1,
                }
    return render(request, 'core/form.html', {
        'title': f'{"Edit" if pk else "Add"} {label.lower()}',
        'form': form,
        'kind': kind,
        'editing_pk': pk,
        'subtitle': 'All dates and session times use India Standard Time (IST).',
        'cancel_url': reverse(target, kwargs={'slug': request.tenant.slug}),
        'multipart': is_person_like,
        'person_code': instance.code if is_person_like and instance else None,
        'person_form': kind == 'person',
        'batch_fee_meta': batch_fee_meta,
        'editing_batch': kind == 'batch' and instance,
        'can_delete_batch': can_delete_batch,
    })

@tenant_view()
def batches(request):
    from django.db.models import Count

    query = request.GET.get('q', '').strip()
    status_filter = request.GET.get('status', 'all')
    qs = (
        Batch.objects.filter(institute=request.tenant)
        .select_related('teacher', 'academic_year')
        .defer('teacher__photo_jpeg')
        .annotate(
            student_count=Count('enrollments', distinct=True),
            extra_teacher_count=Count('additional_teachers', distinct=True),
            staff_count=Count('staff_members', distinct=True),
        )
    )
    if query:
        qs = qs.filter(Q(name__icontains=query) | Q(course__icontains=query))
    if status_filter == 'active':
        qs = qs.filter(active=True)
    elif status_filter == 'inactive':
        qs = qs.filter(active=False)

    rows = []
    active_batches_count = 0
    total_enrolled = 0
    total_teachers = 0
    for batch in qs:
        teacher_count = batch.extra_teacher_count + (1 if batch.teacher_id else 0)
        if batch.active:
            active_batches_count += 1
        total_enrolled += batch.student_count
        total_teachers += teacher_count
        rows.append({
            'batch': batch,
            'student_count': batch.student_count,
            'teacher_count': teacher_count,
            'staff_count': batch.staff_count,
        })
    return render(request, 'core/batches.html', {
        'title': 'Batches',
        'rows': rows,
        'query': query,
        'status_filter': status_filter,
        'active_batches_count': active_batches_count,
        'total_enrolled': total_enrolled,
        'total_teachers': total_teachers,
    })

@tenant_view()
def batch_detail(request, batch_slug):
    qs = Batch.objects.select_related('teacher', 'academic_year').defer('teacher__photo_jpeg').filter(institute=request.tenant)
    batch = qs.filter(slug=batch_slug).first()
    if not batch and batch_slug.isdigit():
        legacy = qs.filter(pk=int(batch_slug)).first()
        if legacy and legacy.slug:
            return redirect('batch_detail', slug=request.tenant.slug, batch_slug=legacy.slug)
    if not batch:
        raise Http404

    quick_person_form = BatchQuickPersonForm(request.POST if request.method == 'POST' and request.POST.get('action') == 'quick_add_person' else None)
    keep_key = f'batch_fee_keep_{batch.pk}'
    if request.method == 'POST':
        if 'records' not in request.permissions:
            raise PermissionDenied
        action = request.POST.get('action', '')
        if action == 'quick_add_person' and quick_person_form.is_valid():
            cd = quick_person_form.cleaned_data
            try:
                with transaction.atomic():
                    person = Person(
                        institute=request.tenant,
                        kind=cd['kind'],
                        name=cd['name'].strip(),
                        phone=(cd.get('phone') or '').strip(),
                        guardian=(cd.get('guardian') or '').strip() if cd['kind'] == 'student' else '',
                    )
                    save_record(person, request.tenant, request.user, code_prefix=request.tenant.person_code_prefix)
                    if cd['kind'] == 'student':
                        enr = Enrollment(institute=request.tenant, batch=batch, student=person)
                        enr.full_clean()
                        enr.save()
                        audit(request.tenant, request.user, 'enrolled', enr)
                        apply_batch_fee_to_student(batch, person, request.tenant, request.user, force=False)
                    elif cd['kind'] == 'teacher':
                        if not batch.teacher_id:
                            batch.teacher = person
                            batch.save(update_fields=['teacher'])
                        else:
                            batch.additional_teachers.add(person)
                        audit(request.tenant, request.user, 'assigned teacher to batch', batch)
                    else:
                        batch.staff_members.add(person)
                        audit(request.tenant, request.user, 'assigned staff to batch', batch)
                messages.success(request, f'Added {person.name} ({person.code}) directly to {batch.name}.')
                target_tab = 'students' if cd['kind'] == 'student' else 'teachers'
                return redirect(f"{reverse('batch_detail', kwargs={'slug': request.tenant.slug, 'batch_slug': batch.slug})}?tab={target_tab}")
            except ValidationError as err:
                quick_person_form.add_error(None, '; '.join(err.messages))
        elif action == 'resolve_fee_conflict':
            student_obj = get_object_or_404(Person, pk=request.POST.get('student_id'), institute=request.tenant, kind='student')
            choice = request.POST.get('choice')
            if choice == 'apply_batch':
                try:
                    with transaction.atomic():
                        lock_writable(request.tenant)
                        apply_batch_fee_to_student(batch, student_obj, request.tenant, request.user, force=True)
                    messages.success(request, f'Updated {student_obj.name} to {batch.get_fee_cycle_display()} (₹{batch.default_fee}).')
                except ValidationError as err:
                    messages.error(request, '; '.join(err.messages))
            else:
                kept = set(request.session.get(keep_key, []))
                kept.add(student_obj.pk)
                request.session[keep_key] = list(kept)
                messages.info(request, f'Kept {student_obj.name}’s existing fee schedule.')
            return redirect('batch_detail', slug=request.tenant.slug, batch_slug=batch.slug)
        elif action == 'transfer_people':
            target_batch = get_object_or_404(Batch, pk=request.POST.get('target_batch_id'), institute=request.tenant, active=True)
            if target_batch.pk == batch.pk:
                messages.error(request, 'Choose a different destination batch.')
                return redirect(f"{reverse('batch_detail', kwargs={'slug': request.tenant.slug, 'batch_slug': batch.slug})}?tab=students")
            move_ids = [int(x) for x in request.POST.getlist('transfer_ids') if x.isdigit()]
            if not move_ids:
                messages.error(request, 'Select at least one person to transfer.')
                return redirect(f"{reverse('batch_detail', kwargs={'slug': request.tenant.slug, 'batch_slug': batch.slug})}?tab=students")
            moved = 0
            with transaction.atomic():
                lock_writable(request.tenant)
                for p in Person.objects.filter(institute=request.tenant, pk__in=move_ids):
                    if p.kind == 'student':
                        Enrollment.objects.filter(institute=request.tenant, batch=batch, student=p).delete()
                        enr, created = Enrollment.objects.get_or_create(institute=request.tenant, batch=target_batch, student=p)
                        if created:
                            audit(request.tenant, request.user, f'transferred student to {target_batch.name}', enr)
                        moved += 1
                    elif p.kind == 'teacher':
                        if batch.teacher_id == p.pk:
                            batch.teacher = None
                            batch.save(update_fields=['teacher'])
                        batch.additional_teachers.remove(p)
                        if not target_batch.teacher_id:
                            target_batch.teacher = p
                            target_batch.save(update_fields=['teacher'])
                        else:
                            target_batch.additional_teachers.add(p)
                        audit(request.tenant, request.user, f'transferred teacher to {target_batch.name}', target_batch)
                        moved += 1
                    else:
                        batch.staff_members.remove(p)
                        target_batch.staff_members.add(p)
                        audit(request.tenant, request.user, f'transferred staff to {target_batch.name}', target_batch)
                        moved += 1
            messages.success(request, f'Moved {moved} person(s) to {target_batch.name}.')
            return redirect('batch_detail', slug=request.tenant.slug, batch_slug=target_batch.slug)

    fee_conflicts = []
    if batch.fee_interval_months and batch.default_fee:
        kept_ids = set(request.session.get(keep_key, []))
        enrolled_schedules = BillingSchedule.objects.filter(
            institute=request.tenant,
            student__enrollments__batch=batch,
        ).select_related('student')
        for sched in enrolled_schedules:
            if sched.student_id in kept_ids:
                continue
            if sched.interval_months != batch.fee_interval_months or sched.amount != batch.default_fee:
                fee_conflicts.append({
                    'student': sched.student,
                    'student_cycle': sched.get_interval_months_display(),
                    'student_amount': sched.amount,
                })
    other_batches = list(Batch.objects.filter(institute=request.tenant, active=True).exclude(pk=batch.pk).order_by('name'))

    tab = request.GET.get('tab', '')
    if tab not in ('', 'students', 'teachers', 'fees'):
        tab = ''
    if tab == 'fees' and 'finance' not in request.permissions:
        tab = ''
    query = request.GET.get('q', '').strip()

    student_count = Enrollment.objects.filter(institute=request.tenant, batch=batch).count()
    extra_teacher_count = batch.additional_teachers.count()
    teacher_count = extra_teacher_count + (1 if batch.teacher_id else 0)
    staff_count = batch.staff_members.count()

    enrollments_page = None
    teacher_rows = []
    staff_rows = []
    fee_rows = []
    fee_page = None

    if tab == 'students':
        enr_qs = (
            Enrollment.objects.filter(institute=request.tenant, batch=batch)
            .select_related('student')
            .defer('student__photo_jpeg')
            .order_by('student__name', 'pk')
        )
        if query:
            enr_qs = enr_qs.filter(
                Q(student__name__icontains=query)
                | Q(student__code__iexact=query)
                | Q(student__phone__icontains=query)
            )
        enrollments_page = Paginator(enr_qs, 25).get_page(request.GET.get('page'))
    elif tab == 'teachers':
        today = timezone.localdate()
        extra_teachers = list(batch.additional_teachers.defer('photo_jpeg').order_by('name'))
        all_teachers = [t for t in (batch.teacher, *extra_teachers) if t]
        if query:
            q_lower = query.lower()
            all_teachers = [t for t in all_teachers if q_lower in t.name.lower() or q_lower in t.code.lower()]
        staff_qs = batch.staff_members.defer('photo_jpeg').order_by('name')
        if query:
            staff_qs = staff_qs.filter(Q(name__icontains=query) | Q(code__iexact=query))
        staff_rows = list(staff_qs)
        person_ids = [t.pk for t in all_teachers] + [s.pk for s in staff_rows]
        marked = (
            {a.person_id: a.status for a in Attendance.objects.filter(institute=request.tenant, date=today, person_id__in=person_ids)}
            if person_ids else {}
        )
        teacher_rows = [{'person': t, 'status': marked.get(t.pk, 'not marked'), 'is_lead': t.pk == batch.teacher_id} for t in all_teachers]
        staff_rows = [{'person': s, 'status': marked.get(s.pk, 'not marked')} for s in staff_rows]
    elif tab == 'fees':
        enr_qs = (
            Enrollment.objects.filter(institute=request.tenant, batch=batch)
            .select_related('student')
            .defer('student__photo_jpeg')
            .order_by('student__name', 'pk')
        )
        if query:
            enr_qs = enr_qs.filter(
                Q(student__name__icontains=query)
                | Q(student__code__iexact=query)
                | Q(student__phone__icontains=query)
            )
        fee_page = Paginator(enr_qs, 25).get_page(request.GET.get('page'))
        page_student_ids = [e.student_id for e in fee_page.object_list]
        fee_accounts = {}
        today_year = timezone.localdate().year
        if page_student_ids:
            for item in Invoice.objects.filter(institute=request.tenant, student_id__in=page_student_ids).prefetch_related('payments').order_by('due_date', 'pk'):
                account = fee_accounts.setdefault(item.student_id, {'paid': Decimal('0'), 'pending': Decimal('0'), 'periods_paid': 0, 'periods_pending': 0, 'overdue_count': 0, 'next_unpaid_id': None, 'months': []})
                account['paid'] += item.paid
                account['pending'] += item.balance
                if item.balance == 0:
                    account['periods_paid'] += 1
                else:
                    account['periods_pending'] += 1
                    for m_tag in _invoice_due_month_tags(item, today_year):
                        if m_tag not in account['months']:
                            account['months'].append(m_tag)
                    if account['next_unpaid_id'] is None:
                        account['next_unpaid_id'] = item.pk
                    if item.state == 'Overdue':
                        account['overdue_count'] += 1
        fee_rows = []
        for e in fee_page.object_list:
            acct = fee_accounts.get(e.student_id, {'paid': Decimal('0'), 'pending': Decimal('0'), 'periods_paid': 0, 'periods_pending': 0, 'overdue_count': 0, 'next_unpaid_id': None, 'months': []})
            acct['paid_display'] = _fmt_inr(acct['paid'])
            acct['pending_display'] = _fmt_inr(acct['pending'])
            acct['months_preview'] = acct['months'][:3]
            fee_rows.append({'person': e.student, 'account': acct})

    return render(request, 'core/batch_detail.html', {
        'title': batch.name,
        'batch': batch,
        'tab': tab,
        'query': query,
        'student_count': student_count,
        'teacher_count': teacher_count,
        'staff_count': staff_count,
        'enrollments_page': enrollments_page,
        'teacher_rows': teacher_rows,
        'staff_rows': staff_rows,
        'fee_rows': fee_rows,
        'fee_page': fee_page,
        'quick_person_form': quick_person_form,
        'fee_conflicts': fee_conflicts,
        'other_batches': other_batches,
    })

@tenant_view()
def batch_export(request, batch_slug):
    batch = get_object_or_404(Batch.objects.select_related('teacher'), institute=request.tenant, slug=batch_slug)
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{batch.slug}-report.csv"'
    response.write('\ufeff')
    writer = csv.writer(response)
    writer.writerow(['Batch Report', batch.name])
    writer.writerow(['Course', batch.course, 'Fee Schedule', batch.get_fee_cycle_display(), 'Default Fee (INR)', batch.default_fee or ''])
    writer.writerow(['Created On', batch.created_at.strftime('%Y-%m-%d %H:%M') if batch.created_at else '', 'Status', 'Active' if batch.active else 'Inactive'])
    writer.writerow([])
    writer.writerow(['Role', 'Code', 'Name', 'Phone', 'Guardian', 'Billing Cycle', 'Fee Amount (INR)', 'Paid (INR)', 'Pending (INR)'])
    enrollments = list(Enrollment.objects.filter(institute=request.tenant, batch=batch).select_related('student').defer('student__photo_jpeg').order_by('student__name'))
    student_ids = [e.student_id for e in enrollments]
    schedules = {s.student_id: s for s in BillingSchedule.objects.filter(institute=request.tenant, student_id__in=student_ids)}
    fee_map = {}
    if 'finance' in request.permissions and student_ids:
        for inv in Invoice.objects.filter(institute=request.tenant, student_id__in=student_ids).prefetch_related('payments'):
            entry = fee_map.setdefault(inv.student_id, {'paid': Decimal('0'), 'pending': Decimal('0')})
            entry['paid'] += inv.paid
            entry['pending'] += inv.balance
    for e in enrollments:
        st = e.student
        sched = schedules.get(st.pk)
        fm = fee_map.get(st.pk, {'paid': Decimal('0'), 'pending': Decimal('0')})
        writer.writerow([
            'Student', st.code, st.name, st.phone, st.guardian,
            sched.get_interval_months_display() if sched else '',
            f'{sched.amount:.2f}' if sched else '',
            f'{fm["paid"]:.2f}' if 'finance' in request.permissions else '',
            f'{fm["pending"]:.2f}' if 'finance' in request.permissions else '',
        ])
    teachers = [t for t in (batch.teacher, *batch.additional_teachers.defer('photo_jpeg').all()) if t]
    for t in teachers:
        writer.writerow(['Lead teacher' if t.pk == batch.teacher_id else 'Teacher', t.code, t.name, t.phone, '', '', '', '', ''])
    for s in batch.staff_members.defer('photo_jpeg').all():
        writer.writerow(['Staff', s.code, s.name, s.phone, '', '', '', '', ''])
    return response

@tenant_view()
def schedule(request):
    weekly_form = WeeklyScheduleForm(request.POST if request.method == 'POST' and request.POST.get('action') == 'weekly' else None, tenant=request.tenant, initial={'start_date': timezone.localdate()})
    if request.method == 'POST' and request.POST.get('action') == 'weekly':
        if 'records' not in request.permissions:
            raise PermissionDenied
        if weekly_form.is_valid():
            cd = weekly_form.cleaned_data
            try:
                created, skipped = generate_weekly_sessions(
                    request.tenant, request.user,
                    batch=cd['batch'], room=cd['room'],
                    weekdays=cd['weekdays'], start_time=cd['start_time'],
                    end_time=cd['end_time'], start_date=cd['start_date'], weeks=cd['weeks'],
                )
                msg = f'Created {created} recurring class session(s).'
                if skipped:
                    msg += f' Skipped {skipped} existing slot(s).'
                messages.success(request, msg)
                return redirect(f"{reverse('schedule', kwargs={'slug': request.tenant.slug})}?when=upcoming")
            except ValidationError as error:
                weekly_form.add_error(None, '; '.join(error.messages))
    base_qs = ClassSession.objects.filter(institute=request.tenant).select_related('batch', 'batch__teacher').prefetch_related('batch__additional_teachers')
    when = request.GET.get('when', 'upcoming')
    batch_id = request.GET.get('batch', '')
    show_all = request.GET.get('show') == '1'
    requested = True
    now = timezone.now()
    upcoming_count = base_qs.filter(ends_at__gte=now).count()
    past_count = base_qs.filter(ends_at__lt=now).count()
    rows = []
    page_obj = None
    if requested:
        qs = base_qs
        if when == 'past':
            qs = qs.filter(ends_at__lt=now)
        elif when == 'all':
            pass
        else:
            when = 'upcoming'
            qs = qs.filter(ends_at__gte=now)
        if batch_id.isdigit():
            qs = qs.filter(batch_id=int(batch_id))
        else:
            batch_id = ''
        page_obj = Paginator(qs, 25).get_page(request.GET.get('page'))
        sessions = list(page_obj.object_list)
        dates = {timezone.localtime(s.starts_at).date() for s in sessions}
        marked = {(a.person_id, a.date): a.status for a in Attendance.objects.filter(institute=request.tenant, date__in=dates)} if dates else {}
        for session in sessions:
            day = timezone.localtime(session.starts_at).date()
            teachers = [t for t in (session.batch.teacher, *session.batch.additional_teachers.all()) if t]
            rows.append({'session': session, 'teachers': [{'person': teacher, 'status': marked.get((teacher.pk, day), 'not marked')} for teacher in teachers]})
    elif batch_id and not batch_id.isdigit():
        batch_id = ''
    batches_list = Batch.objects.filter(institute=request.tenant).order_by('name')
    return render(request, 'core/schedule.html', {'title': 'Class schedule', 'rows': rows, 'page_obj': page_obj, 'requested': requested, 'when': when, 'batch_id': batch_id, 'batches_list': batches_list, 'upcoming_count': upcoming_count, 'past_count': past_count, 'weekly_form': weekly_form})

@tenant_view('records')
def schedule_recurring(request):
    weekly_form = WeeklyScheduleForm(request.POST or None, tenant=request.tenant, initial={'start_date': timezone.localdate()})
    if request.method == 'POST' and weekly_form.is_valid():
        cd = weekly_form.cleaned_data
        try:
            created, skipped = generate_weekly_sessions(
                request.tenant, request.user,
                batch=cd['batch'], room=cd['room'],
                weekdays=cd['weekdays'], start_time=cd['start_time'],
                end_time=cd['end_time'], start_date=cd['start_date'], weeks=cd['weeks'],
            )
            msg = f'Created {created} recurring class session(s).'
            if skipped:
                msg += f' Skipped {skipped} existing slot(s).'
            messages.success(request, msg)
            return redirect(f"{reverse('schedule', kwargs={'slug': request.tenant.slug})}?when=upcoming")
        except ValidationError as error:
            weekly_form.add_error(None, '; '.join(error.messages))
    return render(request, 'core/schedule_recurring.html', {
        'title': 'Recurring timetable',
        'form': weekly_form,
        'back_url': reverse('schedule', kwargs={'slug': request.tenant.slug}),
        'back_label': 'Back to schedule',
    })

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
    if request.method == 'POST':
        data = request.POST
    else:
        data = request.GET.copy()
        if not data.get('date'):
            data['date'] = timezone.localdate()
        if 'kind' not in data and not any(k in request.GET for k in ('batch', 'date', 'show')):
            data['kind'] = 'student'
        if 'batch' not in data and not any(k in request.GET for k in ('batch', 'kind', 'date', 'show')):
            first_batch = Batch.objects.filter(institute=request.tenant, active=True).order_by('name').values_list('pk', flat=True).first()
            if first_batch:
                data['batch'] = str(first_batch)
    form = AttendanceFilter(data, tenant=request.tenant)
    show_all = request.GET.get('show') == '1'
    total_active = Person.objects.filter(institute=request.tenant, active=True).count()
    requested = bool(request.method == 'POST' or show_all or data.get('batch') or request.GET.get('kind') or request.GET.get('date') or total_active)
    rows = []
    day = timezone.localdate()
    if form.is_valid():
        day = form.cleaned_data['date']
        if requested:
            roster = Person.objects.filter(institute=request.tenant, active=True)
            if form.cleaned_data['kind']: roster = roster.filter(kind=form.cleaned_data['kind'])
            if form.cleaned_data['batch']:
                batch = form.cleaned_data['batch']
                roster = roster.filter(Q(kind='student', enrollments__batch=batch) | Q(kind='teacher', teaching_batches=batch) | Q(kind='teacher', additional_teaching_batches=batch) | Q(kind='staff', staff_batches=batch)).distinct()
            roster = list(roster.defer('photo_jpeg').annotate(has_photo_flag=_person_has_photo_annotation()))
            saved = {a.person_id: a.status for a in Attendance.objects.filter(institute=request.tenant, date=day)}
            if request.method == 'POST':
                try:
                    with transaction.atomic():
                        lock_writable(request.tenant)
                        if day > timezone.localdate(): raise ValidationError('Attendance cannot be recorded for a future date.')
                        allowed = {f'status_{p.pk}' for p in roster}
                        if any(k.startswith('status_') and k not in allowed for k in request.POST): raise ValidationError('Attendance contains a person outside this roster.')
                        changed = 0
                        absent_saved = 0
                        for p in roster:
                            status = request.POST.get(f'status_{p.pk}', '')
                            if not status: continue
                            if status not in dict(Attendance.STATUSES): raise ValidationError('Invalid attendance status.')
                            if status == saved.get(p.pk): continue
                            obj, _ = Attendance.objects.update_or_create(institute=request.tenant, person=p, date=day, defaults={'status': status, 'recorded_by': request.user, 'batch': form.cleaned_data.get('batch')})
                            audit(request.tenant, request.user, 'attendance marked', obj)
                            saved[p.pk] = status
                            changed += 1
                            if status == 'absent':
                                absent_saved += 1
                    noun = 'person' if changed == 1 else 'people'
                    msg = f'Saved attendance for {changed} {noun}.'
                    if absent_saved:
                        msg += f' {absent_saved} marked Absent — you can notify parents from WhatsApp.'
                    messages.success(request, msg)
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
    today_batches = list(Batch.objects.filter(institute=request.tenant, active=True).order_by('name')[:8])
    return render(request, 'core/attendance.html', {
        'title': 'Daily attendance', 'form': form, 'rows': rows, 'statuses': Attendance.STATUSES,
        'day': day, 'display': display, 'marked_count': marked_count,
        'unmarked_count': len(rows) - marked_count, 'complete': complete,
        'show_editor': not complete or editing, 'scope_url': scope_url, 'counts': counts,
        'requested': requested, 'total_active': total_active, 'today_batches': today_batches,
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
    return _serve_person_photo(person)

@tenant_view('attendance')
def attendance_history(request):
    requested = bool(request.GET.get('show') == '1' or any(k in request.GET for k in ('day', 'period', 'kind', 'batch')))
    filter_data = request.GET.copy() if request.GET else {}
    if not filter_data.get('day'):
        filter_data['day'] = timezone.localdate()
    if not filter_data.get('period'):
        filter_data['period'] = 'week'
    form = AttendanceHistoryFilter(filter_data, tenant=request.tenant)
    if not requested or not form.is_valid():
        return render(request, 'core/attendance_history.html', {'title': 'Attendance history', 'form': form, 'requested': requested})
    anchor = form.cleaned_data['day']
    period = form.cleaned_data['period']
    start = anchor - timedelta(days=anchor.weekday()) if period == 'week' else anchor.replace(day=1)
    length = 7 if period == 'week' else calendar.monthrange(start.year, start.month)[1]
    days = [start + timedelta(days=offset) for offset in range(length)]
    end = days[-1]
    kind = form.cleaned_data['kind']
    people_qs = Person.objects.filter(institute=request.tenant, active=True)
    people = list(people_qs.filter(kind=kind) if kind else people_qs)
    people_ids = {person.pk for person in people}
    records = list(Attendance.objects.filter(institute=request.tenant, date__range=(start, end), person_id__in=people_ids))
    lookup = {(record.person_id, record.date): record.status for record in records}
    batches_qs = list(Batch.objects.filter(institute=request.tenant).select_related('teacher').prefetch_related('additional_teachers', 'staff_members', 'enrollments').order_by('pk'))
    legacy_primary_batch = {}
    batch_member_ids = {}
    for batch in batches_qs:
        ids = ({batch.teacher_id} if batch.teacher_id else set()) | {person.pk for person in batch.additional_teachers.all()} | {person.pk for person in batch.staff_members.all()} | {row.student_id for row in batch.enrollments.all()}
        ids &= people_ids
        batch_member_ids[batch.pk] = ids
        for pid in ids:
            legacy_primary_batch.setdefault(pid, batch.pk)
    def counts(person_ids, batch_id=None):
        if batch_id is not None:
            relevant = [record for record in records if record.batch_id == batch_id or (record.batch_id is None and legacy_primary_batch.get(record.person_id) == batch_id)]
        else:
            relevant = [record for record in records if record.person_id in person_ids]
        result = {status: sum(record.status == status for record in relevant) for status, _ in Attendance.STATUSES}
        result['marked'] = len(relevant)
        result['rate'] = round(100 * (result['present'] + result['late']) / len(relevant)) if relevant else 0
        return result
    batches = []
    for batch in batches_qs:
        ids = batch_member_ids[batch.pk]
        batches.append({'batch': batch, 'counts': counts(ids, batch_id=batch.pk), 'people_count': len(ids)})
    selected = form.cleaned_data['batch']
    detail_ids = None
    batch_lookup = {}
    if selected:
        detail_ids = batch_member_ids.get(selected.pk, set()).copy()
        for record in records:
            if record.batch_id == selected.pk or (record.batch_id is None and legacy_primary_batch.get(record.person_id) == selected.pk):
                batch_lookup[(record.person_id, record.date)] = record.status
        detail_ids |= {record.person_id for record in records if record.batch_id == selected.pk}
    detail = []
    for person in people:
        if detail_ids is not None and person.pk not in detail_ids: continue
        active_lookup = batch_lookup if selected else lookup
        cells = [{'day': day, 'status': active_lookup.get((person.pk, day), '')} for day in days]
        detail.append({'person': person, 'cells': cells, 'marked': sum(bool(cell['status']) for cell in cells)})
    student_detail = [row for row in detail if row['person'].kind == 'student']
    staff_detail = [row for row in detail if row['person'].kind != 'student']
    return render(request, 'core/attendance_history.html', {
        'title': 'Attendance history',
        'form': form,
        'requested': requested,
        'start': start,
        'end': end,
        'days': days,
        'overall': counts(people_ids),
        'batches': batches,
        'selected': selected,
        'detail': detail,
        'student_detail': student_detail,
        'staff_detail': staff_detail,
        'period': period,
    })

@tenant_view('finance')
def fees(request):
    return _fees_impl(request, 'core/fees.html', 'Fees & payments')

def _fmt_inr(val):
    """Format an INR integer amount with Indian thousands separators (e.g. 1,25,000)."""
    n = int(round(val or 0))
    neg = '-' if n < 0 else ''
    s = str(abs(n))
    if len(s) <= 3:
        return f'{neg}{s}'
    last3, rest = s[-3:], s[:-3]
    groups = []
    while len(rest) > 2:
        groups.append(rest[-2:])
        rest = rest[:-2]
    if rest:
        groups.append(rest)
    return f'{neg}{",".join(reversed(groups))},{last3}'

_MONTH_RE = re.compile(r'\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)(?:\s+(20\d{2}))?\b', re.IGNORECASE)

def _invoice_due_month_tags(inv, today_year):
    """Return short human-readable due month labels like ['Dec'] or ['Nov', 'Dec'] or ['Jan 2027']."""
    def _fmt_dt(dt):
        return dt.strftime('%b') if dt.year == today_year else dt.strftime('%b %Y')
    if inv.period_start and inv.period_end:
        if inv.period_start.year == inv.period_end.year and inv.period_start.month == inv.period_end.month:
            return [_fmt_dt(inv.period_start)]
        if inv.period_start.year == inv.period_end.year == today_year:
            return [f"{inv.period_start.strftime('%b')}–{inv.period_end.strftime('%b')}"]
        return [f"{inv.period_start.strftime('%b %Y')}–{inv.period_end.strftime('%b %Y')}"]
    m = _MONTH_RE.search(inv.description or '')
    if m:
        mon = m.group(1).title()
        yr = int(m.group(2)) if m.group(2) else None
        return [mon if (yr is None or yr == today_year) else f'{mon} {yr}']
    return [_fmt_dt(inv.due_date)]

def _fees_impl(request, template_name, page_title, *, back_url=None, back_label=None):
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'generate_due_all':
            try:
                created, checked = generate_all_due_invoices(request.tenant, request.user)
                if created:
                    messages.success(request, f'Generated {created} due invoice(s) across {checked} active billing schedule(s).')
                else:
                    messages.info(request, f'All {checked} active billing schedule(s) are already up to date.')
            except ValidationError as error:
                messages.error(request, '; '.join(error.messages))
            return redirect('fees', slug=request.tenant.slug)
        if action == 'quick_collect':
            inv_id = request.POST.get('invoice_id')
            method = request.POST.get('method', 'cash')
            reference = request.POST.get('reference', '').strip()
            idem_key = request.POST.get('idempotency_key') or str(uuid.uuid4())
            if method not in ('cash', 'upi', 'bank', 'cheque'):
                messages.error(request, 'Select a valid offline collection method.')
                return redirect('fees', slug=request.tenant.slug)
            try:
                amount_dec = Decimal(request.POST.get('amount', '0'))
                if amount_dec <= 0:
                    raise ValidationError('Enter an amount greater than ₹0.')
                inv = get_object_or_404(Invoice, pk=inv_id, institute=request.tenant)
                payment = record_payment(
                    request.tenant, request.user, inv.pk, amount_dec, method,
                    reference[:120], idem_key,
                    require_confirmation=request.tenant.require_admin_payment_confirmation,
                )
                if payment.status == 'confirmed':
                    messages.success(request, f'Collected ₹{payment.amount:.2f} from {inv.student.name} ({payment.number}).')
                else:
                    messages.info(request, f'Recorded ₹{payment.amount:.2f} for {inv.student.name} — awaiting owner confirmation.')
            except (InvalidOperation, ValueError):
                messages.error(request, 'Enter a valid payment amount.')
            except ValidationError as error:
                messages.error(request, '; '.join(error.messages))
            return redirect('fees', slug=request.tenant.slug)
        if action == 'collect_student':
            sid = request.POST.get('student_id')
            method = request.POST.get('method', 'cash')
            reference = request.POST.get('reference', '').strip()
            idem_key = request.POST.get('idempotency_key') or str(uuid.uuid4())
            if method not in ('cash', 'upi', 'bank', 'cheque'):
                messages.error(request, 'Select a valid offline collection method.')
                return redirect('fees', slug=request.tenant.slug)
            try:
                amount_dec = Decimal(request.POST.get('amount', '0'))
                is_owner = request.membership.role == 'owner'
                require_admin_conf = request.tenant.require_admin_payment_confirmation and not is_owner
                payments = collect_student_payment(
                    request.tenant, request.user, sid, amount_dec, method,
                    reference[:120], idem_key,
                    require_confirmation=require_admin_conf,
                )
                total = sum((p.amount for p in payments), Decimal('0'))
                student_obj = payments[0].invoice.student
                if payments[0].status == 'confirmed':
                    if len(payments) == 1:
                        messages.success(request, f'Collected ₹{total:.2f} from {student_obj.name}. Receipt is ready.')
                        return redirect('receipt', slug=request.tenant.slug, pk=payments[0].pk)
                    receipt_nums = ', '.join(p.number for p in payments)
                    messages.success(request, f'Collected ₹{total:.2f} from {student_obj.name} across {len(payments)} bills ({receipt_nums}).')
                else:
                    messages.info(request, f'Recorded ₹{total:.2f} for {student_obj.name} — awaiting owner confirmation.')
            except (InvalidOperation, ValueError):
                messages.error(request, 'Enter a valid payment amount.')
            except ValidationError as error:
                messages.error(request, '; '.join(error.messages))
            return redirect('fees', slug=request.tenant.slug)
        if action == 'waive_invoice':
            try:
                inv = waive_invoice(request.tenant, request.user, request.POST.get('invoice_id'), request.POST.get('reason', ''))
                messages.success(request, f'Waived {inv.number} for {inv.student.name}.')
            except ValidationError as error:
                messages.error(request, '; '.join(error.messages))
            return redirect('fees', slug=request.tenant.slug)
        raise Http404
    active_schedule_count = BillingSchedule.objects.filter(institute=request.tenant, active=True, student__active=True).count()
    all_invoices = list(Invoice.objects.filter(institute=request.tenant).select_related('student', 'waived_by').defer('student__photo_jpeg').prefetch_related('payments'))
    total_billed = sum((i.amount for i in all_invoices if not i.waived), Decimal('0'))
    total_collected = sum((i.paid for i in all_invoices), Decimal('0'))
    total_pending = sum((i.balance for i in all_invoices), Decimal('0'))
    overdue_invoices = [i for i in all_invoices if i.state == 'Overdue']
    overdue_amount = sum((i.balance for i in overdue_invoices), Decimal('0'))
    cash_collected = sum((p.amount for i in all_invoices for p in i.payments.all() if p.status == 'confirmed' and p.method == 'cash'), Decimal('0'))
    online_collected = sum((p.amount for i in all_invoices for p in i.payments.all() if p.status == 'confirmed' and p.method in ('gateway_test', 'sandbox')), Decimal('0'))
    other_collected = total_collected - cash_collected - online_collected

    student_totals = {}
    for inv in all_invoices:
        st = student_totals.setdefault(inv.student_id, {'billed': Decimal('0'), 'paid': Decimal('0'), 'pending': Decimal('0'), 'overdue': 0, 'next_unpaid_id': None, 'next_unpaid_number': ''})
        if not inv.waived:
            st['billed'] += inv.amount
        st['paid'] += inv.paid
        st['pending'] += inv.balance
        if inv.state == 'Overdue':
            st['overdue'] += 1
        if inv.available_balance > 0:
            st['next_unpaid_id'] = inv.pk
            st['next_unpaid_number'] = inv.number

    batch_overview = []
    batches_list = list(
        Batch.objects.filter(institute=request.tenant)
        .select_related('teacher').defer('teacher__photo_jpeg')
        .prefetch_related(Prefetch('enrollments', queryset=Enrollment.objects.select_related('student').defer('student__photo_jpeg')))
    )
    batch_student_ids = {}
    student_batch_names = {}
    for batch in batches_list:
        s_ids = [e.student_id for e in batch.enrollments.all()]
        for sid in s_ids:
            student_batch_names.setdefault(sid, []).append(batch.name)
        batch_student_ids[str(batch.pk)] = set(s_ids)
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

    all_due = [i for i in all_invoices if i.balance > 0]
    due_total_count = len(all_due)
    due_invoices = sorted(all_due, key=lambda i: (0 if i.state == 'Overdue' else 1, i.due_date, i.pk))[:25]
    portal_base = request.build_absolute_uri('/').rstrip('/')

    def _fee_wa_link(student_obj, amount_val, due_dt=None):
        if not student_obj.phone:
            return ''
        try:
            pay_url = f'{portal_base}/pay/{request.tenant.slug}/student/{student_obj.pk}/'
            due_str = f' (due {due_dt.strftime("%d %b %Y")})' if due_dt else ''
            msg = f'Hi {student_obj.name}, gentle fee reminder from {request.tenant.name}: ₹{amount_val:.2f} pending{due_str}. View & pay here: {pay_url}'
            return click_to_chat(student_obj.phone, msg)
        except ValidationError:
            return ''

    today = timezone.localdate()
    today_year = today.year
    student_pending_months = {}
    for inv in all_invoices:
        inv.batch_names = student_batch_names.get(inv.student_id, [])
        if inv.period_start and inv.period_end:
            if inv.period_start.year == inv.period_end.year and inv.period_start.month == inv.period_end.month:
                inv.period_label = inv.period_start.strftime('%b %Y')
            else:
                inv.period_label = f"{inv.period_start.strftime('%b %Y')}–{inv.period_end.strftime('%b %Y')}"
        else:
            inv.period_label = inv.description
        inv.due_month_tags = _invoice_due_month_tags(inv, today_year)
        inv.due_tone = 'danger' if inv.state == 'Overdue' else ('warning' if inv.due_date <= today and inv.balance > 0 else 'neutral')
        if inv.balance > 0:
            plist = student_pending_months.setdefault(inv.student_id, [])
            for tag in inv.due_month_tags:
                if tag not in plist:
                    plist.append(tag)

    for inv in due_invoices:
        inv.whatsapp_url = _fee_wa_link(inv.student, inv.balance, inv.due_date)

    # Group due bills by student so each student appears once with combined pending total
    student_due_map = {}
    for inv in sorted(all_due, key=lambda i: (i.due_date, i.pk)):
        entry = student_due_map.get(inv.student_id)
        if not entry:
            entry = {
                'student': inv.student,
                'pending_total': Decimal('0'),
                'available_total': Decimal('0'),
                'overdue_count': 0,
                'earliest_due': inv.due_date,
                'months': [],
                'batch_names': inv.batch_names,
                'next_unpaid_id': None,
                'next_unpaid_number': '',
                'bill_count': 0,
            }
            student_due_map[inv.student_id] = entry
        entry['pending_total'] += inv.balance
        entry['available_total'] += inv.available_balance
        entry['bill_count'] += 1
        if inv.state == 'Overdue':
            entry['overdue_count'] += 1
        for tag in inv.due_month_tags:
            if tag not in entry['months']:
                entry['months'].append(tag)
        if inv.available_balance > 0 and entry['next_unpaid_id'] is None:
            entry['next_unpaid_id'] = inv.pk
            entry['next_unpaid_number'] = inv.number
    student_due_queue = sorted(
        student_due_map.values(),
        key=lambda e: (0 if e['overdue_count'] else 1, e['earliest_due'], e['student'].name),
    )[:30]
    for entry in student_due_queue:
        entry['whatsapp_url'] = _fee_wa_link(entry['student'], entry['pending_total'], entry['earliest_due'])
        entry['pending_display'] = _fmt_inr(entry['pending_total'])
        entry['months_preview'] = entry['months'][:3]
        entry['extra_months'] = max(0, len(entry['months']) - 3)

    state = request.GET.get('state', '')
    batch_id = request.GET.get('batch', '')
    q = request.GET.get('q', '').strip().lower()
    show_ledger = True
    invoices = []
    ledger_page = None
    if show_ledger:
        invoices = all_invoices
        if q: invoices = [i for i in invoices if q in i.student.name.lower() or q in i.number.lower() or q in i.student.code.lower()]
        if state == 'Part paid':
            invoices = [i for i in invoices if not i.waived and i.paid > 0 and i.balance > 0]
        elif state:
            invoices = [i for i in invoices if i.state == state]
        if batch_id in batch_student_ids:
            allowed_students = batch_student_ids[batch_id]
            invoices = [i for i in invoices if i.student_id in allowed_students]
        else:
            batch_id = ''
        ledger_page = Paginator(invoices, 25).get_page(request.GET.get('page'))
        invoices = list(ledger_page.object_list)
    else:
        batch_id = ''
    student_query = request.GET.get('student', '').strip()
    students = []
    if student_query:
        students = list(Person.objects.filter(institute=request.tenant, kind='student').filter(Q(name__icontains=student_query) | Q(code__iexact=student_query) | Q(school_roll_number__iexact=student_query) | Q(guardian__icontains=student_query) | Q(father_name__icontains=student_query) | Q(phone__icontains=student_query)).prefetch_related('enrollments__batch').defer('photo_jpeg').annotate(has_photo_flag=_person_has_photo_annotation()).order_by('name')[:30])
        for person in students:
            person.batch_names = [e.batch.name for e in person.enrollments.all()]
            st = student_totals.get(person.pk, {'billed': Decimal('0'), 'paid': Decimal('0'), 'pending': Decimal('0'), 'overdue': 0, 'next_unpaid_id': None, 'next_unpaid_number': ''})
            person.fee_billed = st['billed']
            person.fee_paid = st['paid']
            person.fee_pending = st['pending']
            person.next_unpaid_id = st['next_unpaid_id']
            person.next_unpaid_number = st.get('next_unpaid_number', '')
            person.pending_months = student_pending_months.get(person.pk, [])[:3]
            person.whatsapp_url = _fee_wa_link(person, st['pending']) if st['pending'] > 0 else ''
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
    active_tab = request.GET.get('tab', '')
    if q or state or batch_id or request.GET.get('page'):
        active_tab = 'ledger'
    elif active_tab not in ('due', 'batches', 'ledger', 'controls'):
        active_tab = 'due' if due_total_count else 'batches'
    return render(request, template_name, {
        'title': page_title,
        'rows': invoices, 'q': q, 'state': state, 'batch_id': batch_id, 'batches_list': batches_list,
        'states': ['Open', 'Part paid', 'Pending confirmation', 'Overdue', 'Paid', 'Waived'],
        'student_query': student_query, 'students': students,
        'due_invoices': due_invoices, 'due_total_count': due_total_count, 'student_due_queue': student_due_queue, 'show_due': True,
        'active_tab': active_tab,
        'show_ledger': show_ledger, 'ledger_page': ledger_page, 'total_invoice_count': len(all_invoices),
        'total_billed': total_billed, 'total_collected': total_collected, 'total_pending': total_pending,
        'total_collected_display': _fmt_inr(total_collected), 'total_pending_display': _fmt_inr(total_pending),
        'overdue_count': len(overdue_invoices), 'overdue_amount': overdue_amount,
        'cash_collected': cash_collected, 'online_collected': online_collected, 'other_collected': other_collected,
        'batch_overview': batch_overview,
        'pending_confirmations': pending_confirmations, 'pending_conf_total': pending_conf_total,
        'active_schedule_count': active_schedule_count,
        'is_owner': request.membership.role == 'owner',
        'is_fees_hub': template_name == 'core/fees.html' and not (q or state or batch_id or student_query or request.GET.get('page') or request.GET.get('tab')),
        'back_url': back_url,
        'back_label': back_label,
    })

@tenant_view('finance')
def fees_collect(request):
    return _fees_impl(request, 'core/fees_collect.html', 'Collect payment', back_url=reverse('fees', kwargs={'slug': request.tenant.slug}), back_label='Back to fees')

@tenant_view('finance')
def fees_due(request):
    return _fees_impl(request, 'core/fees_due.html', 'Due & overdue queue', back_url=reverse('fees', kwargs={'slug': request.tenant.slug}), back_label='Back to fees')

@tenant_view('finance')
def fees_batches(request):
    return _fees_impl(request, 'core/fees_batches.html', 'Batch-wise fees', back_url=reverse('fees', kwargs={'slug': request.tenant.slug}), back_label='Back to fees')

@tenant_view('finance')
def fees_ledger(request):
    return _fees_impl(request, 'core/fees_ledger.html', 'All invoices', back_url=reverse('fees', kwargs={'slug': request.tenant.slug}), back_label='Back to fees')

@tenant_view('finance')
def fees_approvals(request):
    return _fees_impl(request, 'core/fees_approvals.html', 'Approvals', back_url=reverse('fees', kwargs={'slug': request.tenant.slug}), back_label='Back to fees')

@tenant_view('finance')
def fees_controls(request):
    return _fees_impl(request, 'core/fees_controls.html', 'Billing & fee controls', back_url=reverse('fees', kwargs={'slug': request.tenant.slug}), back_label='Back to fees')

@tenant_view('finance')
def batch_fees(request, pk):
    batch = get_object_or_404(Batch.objects.select_related('teacher'), pk=pk, institute=request.tenant)
    enrollments = list(Enrollment.objects.filter(institute=request.tenant, batch=batch).select_related('student').defer('student__photo_jpeg').order_by('student__name'))
    student_ids = [e.student_id for e in enrollments]
    schedules = {s.student_id: s for s in BillingSchedule.objects.filter(institute=request.tenant, student_id__in=student_ids)}
    invoices = list(Invoice.objects.filter(institute=request.tenant, student_id__in=student_ids).select_related('student').defer('student__photo_jpeg').prefetch_related('payments'))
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
        billed = sum((i.amount for i in s_invs if not i.waived), Decimal('0'))
        paid = sum((i.paid for i in s_invs), Decimal('0'))
        pending = sum((i.balance for i in s_invs), Decimal('0'))
        pending_conf = sum((i.pending_confirmation_amount for i in s_invs), Decimal('0'))
        overdue_cnt = sum(1 for i in s_invs if i.state == 'Overdue')
        if not s_invs:
            status = 'No bills'
        elif billed == 0 and pending == 0 and any(i.waived for i in s_invs):
            status = 'Waived'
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
        'back_url': reverse('batch_detail', kwargs={'slug': request.tenant.slug, 'batch_slug': batch.slug}),
        'back_label': 'Back to batch',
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

def _fee_reminder_url(request, student, amount, label='pending fees'):
    if not student.phone or amount <= 0:
        return None
    portal_url = request.build_absolute_uri(reverse('payment_portal', kwargs={'slug': request.tenant.slug}))
    msg = f'Hello, fee reminder from {request.tenant.name}: ₹{amount:.2f} for {student.name} ({student.code}) — {label}. Pay online: {portal_url}'
    try:
        return click_to_chat(student.phone, msg)
    except ValidationError:
        return None

@tenant_view('finance')
def student_fees(request, pk):
    return _student_fees_impl(request, pk, 'core/student_fees.html', is_plan_page=False)

@tenant_view('finance')
def student_fee_plan(request, pk):
    return _student_fees_impl(request, pk, 'core/student_fee_plan.html', is_plan_page=True)

def _student_fees_impl(request, pk, template_name, *, is_plan_page=False):
    student = get_object_or_404(Person, pk=pk, institute=request.tenant, kind='student')
    schedule = BillingSchedule.objects.filter(institute=request.tenant, student=student).first()
    action = request.POST.get('action') if request.method == 'POST' else None
    student_batches = list(Batch.objects.filter(institute=request.tenant, enrollments__student=student).distinct().order_by('name'))
    default_due_day = student_batches[0].due_day if student_batches else 1
    first_month = student.joined_on.replace(day=1)
    if default_due_day < student.joined_on.day:
        first_month = add_months(first_month, 1)
    form = BillingScheduleForm(request.POST if action == 'save_schedule' else None, instance=schedule, initial=None if schedule else {'amount': student.standard_fee, 'starts_on': first_month, 'due_day': default_due_day})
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
                    if not (request.POST.get('due_day') or '').strip() and not schedule:
                        obj.due_day = default_due_day
                    obj.full_clean()
                    obj.save()
                    audit(request.tenant, request.user, 'billing schedule saved', obj)
                    created_now = 0
                    if form.cleaned_data.get('generate_current_month') and obj.active:
                        created_now = generate_due_invoices(request.tenant, request.user, obj.pk)
                if created_now:
                    messages.success(request, f'Billing schedule saved and {created_now} due invoice(s) generated.')
                else:
                    messages.success(request, 'Billing schedule saved.')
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
        elif action == 'collect_unified':
            is_owner = request.membership.role == 'owner'
            require_admin_conf = request.tenant.require_admin_payment_confirmation and not is_owner
            hold = bool(request.POST.get('hold_for_confirmation')) or require_admin_conf
            selected_ids = request.POST.getlist('invoice_ids') or None
            try:
                payments = collect_student_payment(
                    request.tenant, request.user, student.pk,
                    request.POST.get('amount', '0'),
                    request.POST.get('method', 'cash'),
                    request.POST.get('reference', ''),
                    request.POST.get('idempotency_key', ''),
                    invoice_ids=selected_ids,
                    require_confirmation=hold,
                )
                total = sum((p.amount for p in payments), Decimal('0'))
                if payments and payments[0].status == 'pending_confirmation':
                    messages.info(request, f'Submitted ₹{total:.2f} for owner approval.')
                    return redirect('student_fees', slug=request.tenant.slug, pk=student.pk)
                if len(payments) == 1:
                    messages.success(request, f'Collected ₹{total:.2f}. Receipt is ready.')
                    return redirect('receipt', slug=request.tenant.slug, pk=payments[0].pk)
                receipt_nums = ', '.join(p.number for p in payments)
                messages.success(request, f'Collected ₹{total:.2f} across {len(payments)} bills ({receipt_nums}).')
                return redirect('student_fees', slug=request.tenant.slug, pk=student.pk)
            except ValidationError as error:
                messages.error(request, '; '.join(error.messages))
        elif action == 'collect_selected':
            is_owner = request.membership.role == 'owner'
            require_admin_conf = request.tenant.require_admin_payment_confirmation and not is_owner
            hold = bool(request.POST.get('hold_for_confirmation')) or require_admin_conf
            try:
                payments = collect_selected_invoices(
                    request.tenant, request.user, student.pk,
                    request.POST.getlist('invoice_ids'),
                    request.POST.get('method', 'cash'),
                    request.POST.get('reference', ''),
                    request.POST.get('idempotency_key', ''),
                    require_confirmation=hold,
                )
                total = sum((p.amount for p in payments), Decimal('0'))
                if payments and payments[0].status == 'pending_confirmation':
                    messages.info(request, f'Submitted ₹{total:.2f} across {len(payments)} bill(s) for admin confirmation.')
                else:
                    messages.success(request, f'Collected ₹{total:.2f} across {len(payments)} bill(s). Receipts are ready.')
                return redirect('student_fees', slug=request.tenant.slug, pk=student.pk)
            except ValidationError as error:
                messages.error(request, '; '.join(error.messages))
        elif action == 'waive_invoice':
            try:
                waive_invoice(request.tenant, request.user, request.POST.get('invoice_id'), request.POST.get('reason', ''))
                messages.success(request, 'Bill marked as waived.')
                return redirect('student_fees', slug=request.tenant.slug, pk=student.pk)
            except (ValidationError, Invoice.DoesNotExist, ValueError, TypeError) as error:
                msg = '; '.join(error.messages) if isinstance(error, ValidationError) else 'Choose a valid bill to waive.'
                messages.error(request, msg)
        elif action not in ('save_schedule', 'generate_due', 'record_waiver', 'collect_selected', 'collect_unified', 'waive_invoice'):
            raise Http404
    invoices = list(Invoice.objects.filter(institute=request.tenant, student=student).prefetch_related('payments'))
    batches = list(Batch.objects.filter(institute=request.tenant, enrollments__student=student).distinct().order_by('name'))
    outstanding = sum((item.balance for item in invoices), Decimal('0'))
    collectible_invoices = sorted([item for item in invoices if item.available_balance > 0], key=lambda i: (i.due_date, i.pk))
    available_total = sum((item.available_balance for item in collectible_invoices), Decimal('0'))
    is_owner = request.membership.role == 'owner'
    require_admin_conf = request.tenant.require_admin_payment_confirmation and not is_owner
    return render(request, template_name, {
        'title': f'Fee plan · {student.name}' if is_plan_page else f'Fees for {student.name}',
        'student': student, 'schedule': schedule, 'waiver': waiver,
        'waiver_form': waiver_form, 'batches': batches, 'form': form, 'invoices': invoices,
        'collectible_invoices': collectible_invoices,
        'offline_methods': [('cash', 'Cash'), ('upi', 'UPI · manually verified'), ('bank', 'Bank transfer'), ('cheque', 'Cheque · cleared')],
        'collect_key': uuid.uuid4(),
        'is_owner': is_owner, 'require_admin_conf': require_admin_conf,
        'outstanding': outstanding, 'available_total': available_total, 'paid': sum((item.paid for item in invoices), Decimal('0')),
        'whatsapp_reminder_url': _fee_reminder_url(request, student, outstanding),
        'back_url': reverse('student_fees', kwargs={'slug': request.tenant.slug, 'pk': student.pk}) if is_plan_page else reverse('fees', kwargs={'slug': request.tenant.slug}),
        'back_label': 'Back to fee account' if is_plan_page else 'Back to fees',
    })

@never_cache
@require_GET
@tenant_view('finance')
def finance_student_photo(request, pk):
    student = get_object_or_404(Person, pk=pk, institute=request.tenant, kind='student')
    return _serve_person_photo(student)

@tenant_view('finance')
def gateway_settings(request):
    if request.membership.role != 'owner': raise PermissionDenied
    active_conn = get_active_connection(request.tenant)
    provider = request.GET.get('provider') or request.POST.get('provider') or (active_conn.provider if active_conn else 'razorpay')
    if provider not in PROVIDER_SPECS:
        provider = 'razorpay'
    spec = PROVIDER_SPECS[provider]
    connection = PaymentGatewayConnection.objects.filter(institute=request.tenant, provider=provider).first()
    existing_cfg = decrypt_config(connection)
    form = GatewaySetupForm(request.POST if (request.method == 'POST' and provider == 'razorpay') else None, initial={'key_id': connection.key_id if connection else '', 'enabled': connection.enabled if connection else False})
    if request.method == 'POST':
        try:
            with transaction.atomic():
                lock_writable(request.tenant)
                if connection and OnlinePaymentAttempt.objects.filter(connection=connection, status__in=['creating', 'pending', 'reconcile']).exists():
                    raise ValidationError('Resolve pending online payments before changing gateway credentials.')
                if provider == 'razorpay':
                    if form.is_valid():
                        connection = connection or PaymentGatewayConnection(institute=request.tenant, provider='razorpay')
                        connection.key_id = form.cleaned_data['key_id']
                        connection.encrypted_key_secret = encrypt_secret(form.cleaned_data['key_secret'])
                        connection.encrypted_webhook_secret = encrypt_secret(form.cleaned_data['webhook_secret'])
                        connection.enabled = form.cleaned_data['enabled']
                        connection.test_mode = request.POST.get('test_mode', 'on') == 'on' if 'test_mode' in request.POST else True
                        make_default = request.POST.get('is_default') == 'on' or (connection.enabled and not PaymentGatewayConnection.objects.filter(institute=request.tenant, enabled=True, is_default=True).exclude(pk=connection.pk).exists())
                        connection.is_default = make_default
                        connection.full_clean()
                        connection.save()
                        if make_default:
                            PaymentGatewayConnection.objects.filter(institute=request.tenant).exclude(pk=connection.pk).update(is_default=False)
                        audit(request.tenant, request.user, 'gateway settings saved', connection)
                        messages.success(request, 'Razorpay settings saved.')
                        return redirect(f"{reverse('gateway_settings', kwargs={'slug': request.tenant.slug})}?provider=razorpay")
                else:
                    cfg_data = dict(existing_cfg)
                    for field in spec['fields']:
                        val = request.POST.get(f"cfg_{field['name']}", '').strip()
                        if field['secret']:
                            if val:
                                cfg_data[field['name']] = val
                            elif field['required'] and not cfg_data.get(field['name']):
                                raise ValidationError(f"{field['label']} is required.")
                        else:
                            if field['required'] and not val:
                                raise ValidationError(f"{field['label']} is required.")
                            if provider == 'custom_link' and field['name'] == 'payment_url' and val and not val.startswith('https://'):
                                raise ValidationError('Custom payment URL must start with https://')
                            cfg_data[field['name']] = val
                    connection = connection or PaymentGatewayConnection(institute=request.tenant, provider=provider)
                    connection.encrypted_config = encrypt_config(cfg_data)
                    connection.enabled = request.POST.get('enabled') == 'on'
                    connection.test_mode = request.POST.get('test_mode') == 'on' if spec['supports_test_mode'] else False
                    make_default = request.POST.get('is_default') == 'on' or (connection.enabled and not PaymentGatewayConnection.objects.filter(institute=request.tenant, enabled=True, is_default=True).exclude(pk=connection.pk).exists())
                    connection.is_default = make_default
                    connection.full_clean()
                    connection.save()
                    if make_default:
                        PaymentGatewayConnection.objects.filter(institute=request.tenant).exclude(pk=connection.pk).update(is_default=False)
                    audit(request.tenant, request.user, f'{provider} gateway settings saved', connection)
                    messages.success(request, f"{spec['label']} settings saved.")
                    return redirect(f"{reverse('gateway_settings', kwargs={'slug': request.tenant.slug})}?provider={provider}")
        except ValidationError as error:
            if provider == 'razorpay':
                form.add_error(None, '; '.join(error.messages))
            else:
                messages.error(request, '; '.join(error.messages))
    all_conns = {c.provider: c for c in PaymentGatewayConnection.objects.filter(institute=request.tenant)}
    provider_cards = []
    for key, meta in PROVIDER_SPECS.items():
        c = all_conns.get(key)
        provider_cards.append({
            'key': key, 'label': meta['label'], 'summary': meta['summary'], 'kind': meta['kind'],
            'configured': bool(c), 'enabled': bool(c and c.enabled), 'is_default': bool(c and c.is_default),
            'ready': is_connection_ready(c), 'active_tab': key == provider,
        })
    webhook_url = None
    if connection and spec['supports_webhook']:
        if provider == 'razorpay':
            webhook_url = request.build_absolute_uri(reverse('razorpay_webhook', kwargs={'slug': request.tenant.slug, 'token': connection.webhook_token}))
        else:
            webhook_url = request.build_absolute_uri(reverse('gateway_webhook', kwargs={'provider': provider, 'slug': request.tenant.slug, 'token': connection.webhook_token}))
    field_values = [{**f, 'value': '' if f['secret'] else existing_cfg.get(f['name'], ''), 'has_secret': bool(existing_cfg.get(f['name']))} for f in spec['fields']]
    return render(request, 'core/gateway_settings.html', {
        'title': 'Payment gateway setup', 'form': form, 'connection': connection,
        'provider': provider, 'spec': spec, 'provider_cards': provider_cards, 'field_values': field_values,
        'webhook_url': webhook_url, 'encryption_ready': bool(os.environ.get('GATEWAY_ENCRYPTION_KEY')),
        'gateway_ready': is_connection_ready(connection),
    })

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
    return gateway_webhook(request, 'razorpay', slug, token)

@csrf_exempt
@require_POST
def gateway_webhook(request, provider, slug, token):
    connection = PaymentGatewayConnection.objects.filter(institute__slug=slug, provider=provider, webhook_token=token, enabled=True).first()
    if not connection or (connection.test_mode and not settings.SANDBOX_ENABLED):
        raise Http404
    if provider == 'razorpay':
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
    if provider == 'cashfree':
        try:
            payload = verify_cashfree_webhook(connection, request.body, request.headers.get('x-webhook-signature', ''), request.headers.get('x-webhook-timestamp', ''))
            if payload.get('type') != 'PAYMENT_LINK_EVENT':
                return HttpResponse(status=200)
            data = payload.get('data') or {}
            if data.get('link_status') != 'PAID':
                return HttpResponse(status=200)
            link_id = data.get('link_id', '')
            attempt = OnlinePaymentAttempt.objects.filter(institute=connection.institute, connection=connection, provider_link_id=link_id).first()
            if not attempt: raise ValidationError('Unknown payment link.')
            event_id = str(data.get('cf_link_id') or f'cf:{attempt.token.hex}')[:120]
            with transaction.atomic():
                Institute.objects.select_for_update().get(pk=attempt.institute_id)
                attempt = OnlinePaymentAttempt.objects.select_for_update().select_related('invoice').get(pk=attempt.pk, connection=connection)
                if not GatewayWebhookEvent.objects.filter(connection=connection, event_id=event_id).exists() and attempt.status in ('pending', 'reconcile'):
                    method = 'gateway_test' if connection.test_mode else 'gateway_live'
                    payment = Payment.objects.create(institute=attempt.institute, invoice=attempt.invoice, amount=attempt.amount, method=method, reference=str(data.get('order_id') or link_id)[:120], idempotency_key=attempt.token)
                    attempt.payment, attempt.status = payment, 'paid'
                    attempt.save(update_fields=['payment', 'status'])
                    GatewayWebhookEvent.objects.create(institute=attempt.institute, connection=connection, attempt=attempt, event_id=event_id)
                    audit(attempt.institute, None, 'gateway payment confirmed', payment)
        except (ValidationError, AttributeError, TypeError):
            return HttpResponse('Gateway event was not accepted.', status=400)
        return HttpResponse(status=200)
    if provider == 'phonepe':
        try:
            decoded = verify_phonepe_webhook(connection, request.body, request.headers.get('X-VERIFY', ''))
            data = decoded.get('data') or {}
            if not decoded.get('success') or data.get('state') != 'COMPLETED':
                return HttpResponse(status=200)
            tx_id = data.get('merchantTransactionId', '')
            attempt = OnlinePaymentAttempt.objects.filter(institute=connection.institute, connection=connection, provider_link_id=tx_id).first()
            if not attempt: raise ValidationError('Unknown transaction.')
            event_id = str(data.get('transactionId') or f'pp:{attempt.token.hex}')[:120]
            with transaction.atomic():
                Institute.objects.select_for_update().get(pk=attempt.institute_id)
                attempt = OnlinePaymentAttempt.objects.select_for_update().select_related('invoice').get(pk=attempt.pk, connection=connection)
                if not GatewayWebhookEvent.objects.filter(connection=connection, event_id=event_id).exists() and attempt.status in ('pending', 'reconcile'):
                    method = 'gateway_test' if connection.test_mode else 'gateway_live'
                    payment = Payment.objects.create(institute=attempt.institute, invoice=attempt.invoice, amount=attempt.amount, method=method, reference=event_id, idempotency_key=attempt.token)
                    attempt.payment, attempt.status = payment, 'paid'
                    attempt.save(update_fields=['payment', 'status'])
                    GatewayWebhookEvent.objects.create(institute=attempt.institute, connection=connection, attempt=attempt, event_id=event_id)
                    audit(attempt.institute, None, 'gateway payment confirmed', payment)
        except (ValidationError, AttributeError, TypeError):
            return HttpResponse('Gateway event was not accepted.', status=400)
        return HttpResponse(status=200)
    return HttpResponse(status=200)

@tenant_view('finance')
def office_upi_qr(request, pk):
    inv = get_object_or_404(Invoice, pk=pk, institute=request.tenant)
    conn = get_active_connection(request.tenant)
    if not conn or conn.provider != 'upi_direct' or not is_connection_ready(conn) or inv.balance <= 0:
        raise Http404
    uri = build_upi_uri(conn, inv.balance, f'{inv.number} {inv.student.code}')
    return _qr_svg_response(uri, box_size=6, border=2)

@never_cache
def public_upi_qr(request, slug, pk, invoice_pk):
    institute = get_object_or_404(Institute, slug=slug)
    student = _public_student(institute, pk)
    if not _public_student_verified(request, institute, student):
        raise Http404
    inv = get_object_or_404(Invoice, pk=invoice_pk, institute=institute, student=student)
    conn = get_active_connection(institute)
    if not conn or conn.provider != 'upi_direct' or not is_connection_ready(conn) or inv.balance <= 0:
        raise Http404
    uri = build_upi_uri(conn, inv.balance, f'{inv.number} {student.code}')
    return _qr_svg_response(uri, box_size=6, border=2)

@tenant_view('finance')
def payment_share(request):
    url = request.build_absolute_uri(reverse('payment_portal', kwargs={'slug': request.tenant.slug}))
    return render(request, 'core/payment_share.html', {'title': 'Share payment link', 'portal_url': url})

def _qr_svg_response(uri, *, box_size=6, border=2, filename=None):
    """Render an XML-declared SVG QR code with an explicit white backdrop and dark ink."""
    qr = QRCode(box_size=box_size, border=border)
    qr.add_data(uri)
    qr.make(fit=True)
    output = BytesIO()
    qr.make_image(image_factory=SvgPathImage).save(output)
    svg = output.getvalue().decode('utf-8')
    svg = re.sub(r'(<path\b[^>]*?)\sfill="[^"]*"', r'\1', svg, count=1)
    svg = svg.replace('<path ', '<rect width="100%" height="100%" fill="#ffffff"/><path fill="#0f172a" ', 1)
    response = HttpResponse(svg.encode('utf-8'), content_type='image/svg+xml')
    if filename:
        response['Content-Disposition'] = f'inline; filename="{filename}"'
    response['X-Content-Type-Options'] = 'nosniff'
    return response

@tenant_view('finance')
def payment_qr(request):
    url = request.build_absolute_uri(reverse('payment_portal', kwargs={'slug': request.tenant.slug}))
    return _qr_svg_response(url, box_size=8, border=4, filename='centre-payment-qr.svg')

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
            query = form.cleaned_data['query']
            results = _public_student_matches(institute, query)
            searched_phone = _indian_phone(query)
            if searched_phone and results:
                for student in results:
                    if _indian_phone(student.phone) == searched_phone:
                        request.session[_public_verification_key(institute, student)] = int(timezone.now().timestamp()) + 900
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
    if request.method == 'POST' and request.POST.get('action') == 'submit_utr':
        conn = get_active_connection(institute)
        if not conn or conn.provider not in ('upi_direct', 'custom_link') or not is_connection_ready(conn):
            raise Http404
        utr = request.POST.get('utr', '').strip()
        inv_id = request.POST.get('invoice_id')
        try:
            inv = get_object_or_404(Invoice, pk=inv_id, institute=institute, student=student)
            if not utr:
                raise ValidationError('Enter your UPI / transaction reference ID.')
            if inv.available_balance <= 0:
                raise ValidationError('This bill has no remaining balance awaiting payment.')
            record_payment(institute, None, inv.pk, inv.available_balance, 'upi', utr[:120], uuid.uuid4(), require_confirmation=True)
            messages.success(request, f'Reference {utr} submitted for {inv.number}. The centre will confirm and issue your receipt.')
            return redirect('public_fee_profile', slug=slug, pk=student.pk)
        except ValidationError as err:
            messages.error(request, '; '.join(err.messages))
    invoices = list(Invoice.objects.filter(institute=institute, student=student).prefetch_related('payments'))
    outstanding = sum((item.balance for item in invoices), Decimal('0'))
    paid = sum((item.paid for item in invoices), Decimal('0'))
    connection = get_active_connection(institute)
    conn_spec = PROVIDER_SPECS.get(connection.provider, {}) if connection else {}
    conn_cfg = decrypt_config(connection) if connection and connection.provider in ('upi_direct', 'custom_link') else {}
    api_ready = bool(connection and conn_spec.get('kind') == 'api' and connection_usable_in_runtime(connection, settings.SANDBOX_ENABLED))
    pending = {a.invoice_id: a for a in OnlinePaymentAttempt.objects.filter(institute=institute, invoice__student=student, status='pending', source='public')}
    for item in invoices:
        item.pending_public_attempt = pending.get(item.pk)
        if connection and connection.provider == 'upi_direct' and is_connection_ready(connection) and item.available_balance > 0:
            item.upi_intent_url = build_upi_uri(
                connection,
                item.available_balance,
                f'{institute.name} {item.number}',
            )
        else:
            item.upi_intent_url = ''
    return _private_portal_response(request, 'core/public_fee_profile.html', {
        'title': f'Fees for {student.name}', 'institute': institute, 'student': student,
        'invoices': invoices, 'outstanding': outstanding, 'paid': paid,
        'gateway_available': api_ready,
        'active_gateway': connection,
        'active_gateway_kind': conn_spec.get('kind', '') if is_connection_ready(connection) else '',
        'active_gateway_cfg': conn_cfg,
    })

@never_cache
def public_student_photo(request, slug, pk):
    institute = get_object_or_404(Institute, slug=slug)
    student = _public_student(institute, pk)
    if not _public_student_verified(request, institute, student): raise Http404
    return _serve_person_photo(student, public=True)

@tenant_view('finance')
def invoice(request, pk):
    obj = get_object_or_404(Invoice.objects.select_related('student', 'waived_by').prefetch_related('payments__recorded_by', 'payments__confirmed_by'), pk=pk, institute=request.tenant)
    is_owner = request.membership.role == 'owner'
    require_admin_conf = request.tenant.require_admin_payment_confirmation and not is_owner
    if request.method == 'POST' and request.POST.get('action') == 'waive_invoice':
        try:
            waive_invoice(request.tenant, request.user, obj.pk, request.POST.get('reason', ''))
            messages.success(request, f'Waived {obj.number} for {obj.student.name}.')
        except ValidationError as e:
            messages.error(request, '; '.join(e.messages))
        return redirect('invoice', slug=request.tenant.slug, pk=obj.pk)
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
    connection = get_active_connection(request.tenant)
    conn_spec = PROVIDER_SPECS.get(connection.provider, {}) if connection else {}
    conn_cfg = decrypt_config(connection) if connection and connection.provider in ('upi_direct', 'custom_link') else {}
    api_ready = bool(connection and conn_spec.get('kind') == 'api' and connection_usable_in_runtime(connection, settings.SANDBOX_ENABLED))
    pending = OnlinePaymentAttempt.objects.filter(institute=request.tenant, invoice=obj, status__in=['creating', 'pending', 'reconcile']).first()
    pending_confirmations = [p for p in obj.payments.all() if p.status == 'pending_confirmation']
    return render(request, 'core/invoice.html', {
        'title': obj.number, 'invoice': obj, 'form': form,
        'sandbox_key': uuid.uuid4(),
        'gateway_available': api_ready,
        'active_gateway': connection,
        'active_gateway_kind': conn_spec.get('kind', '') if is_connection_ready(connection) else '',
        'active_gateway_cfg': conn_cfg,
        'upi_uri': build_upi_uri(connection, obj.balance, f'{obj.number} {obj.student.code}') if connection and connection.provider == 'upi_direct' and is_connection_ready(connection) and obj.balance > 0 else '',
        'pending_online': pending,
        'pending_confirmations': pending_confirmations,
        'is_owner': is_owner,
        'require_admin_conf': require_admin_conf,
        'whatsapp_reminder_url': _fee_reminder_url(request, obj.student, obj.balance, label=f'{obj.number} ({obj.description})'),
        'back_url': reverse('student_fees', kwargs={'slug': request.tenant.slug, 'pk': obj.student.pk}),
        'back_label': 'Back to student fees',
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
    if connection and request.tenant.subscription.writable and student.phone:
        body = f'{request.tenant.name} payment receipt {p.number}. INR {p.amount:.2f} received for {p.invoice.number} ({student.name}). Thank you!'
        try: whatsapp_link = click_to_chat(student.phone, body)
        except ValidationError: pass
    recorded_by_name = ''
    if p.recorded_by:
        recorded_by_name = p.recorded_by.get_full_name().strip() or p.recorded_by.username
    return render(request, 'core/receipt.html', {
        'title': p.number,
        'payment': p,
        'whatsapp_link': whatsapp_link,
        'recorded_by_name': recorded_by_name,
        'back_url': reverse('invoice', kwargs={'slug': request.tenant.slug, 'pk': p.invoice.pk}),
        'back_label': 'Back to invoice',
    })

@tenant_view('messaging')
def whatsapp_center(request):
    connection = WhatsAppConnection.objects.filter(institute=request.tenant).first()
    connection_form = WhatsAppConnectionForm(instance=connection)
    consent_form = WhatsAppConsentForm(tenant=request.tenant)
    draft_form = AnnouncementDraftForm(tenant=request.tenant)
    campaign_form = WhatsAppCampaignForm(tenant=request.tenant, initial={
        'message': f'Hi {{name}}, update from {request.tenant.name}: ',
    })
    draft_url = None
    draft_text = None
    campaign_queue = []
    campaign_skipped = []
    official_dispatched = False
    official_summary = None
    fee_map = {}
    for inv in Invoice.objects.filter(institute=request.tenant, waived=False).select_related('student').prefetch_related('payments'):
        bal = inv.balance
        if bal <= 0:
            continue
        entry = fee_map.setdefault(inv.student_id, {'amount': Decimal('0'), 'overdue_amount': Decimal('0'), 'due_date': inv.due_date})
        entry['amount'] += bal
        if inv.state == 'Overdue':
            entry['overdue_amount'] += bal
        if inv.due_date < entry['due_date']:
            entry['due_date'] = inv.due_date
    fee_due_count = len(fee_map)
    if request.method == 'POST' and request.POST.get('action') == 'settings':
        if 'messaging_settings' not in request.permissions: raise PermissionDenied
        connection_form = WhatsAppConnectionForm(request.POST, instance=connection)
        if connection_form.is_valid():
            try:
                with transaction.atomic():
                    lock_writable(request.tenant)
                    obj = connection_form.save(commit=False)
                    obj.institute = request.tenant
                    token = (connection_form.cleaned_data.get('access_token') or '').strip()
                    if token:
                        obj.access_token_encrypted = encrypt_secret(token)
                    obj.full_clean()
                    obj.save()
                    audit(request.tenant, request.user, 'WhatsApp settings updated', obj)
            except ValidationError as e: connection_form.add_error(None, '; '.join(e.messages))
            else:
                messages.success(request, 'WhatsApp configuration saved.')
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
        elif request.POST.get('send_official') == '1' and (not connection or not connection.has_official_api):
            draft_form.add_error(None, 'Configure Official WhatsApp Cloud API settings above first.')
        elif draft_form.is_valid():
            person = draft_form.cleaned_data['person']
            draft_text = draft_form.cleaned_data['message'].strip()
            if not draft_text:
                draft_form.add_error('message', 'Write a message before sending.')
            elif request.POST.get('send_official') == '1' and connection.has_official_api:
                ok, detail = send_official_whatsapp_message(connection, to_phone=person.phone, message_text=draft_text)
                if ok:
                    audit(request.tenant, request.user, f'whatsapp official api 1-on-1 sent ({person.code})', connection)
                    messages.success(request, f'Sent to {person.name} via Official WhatsApp Cloud API (ID: {detail}).')
                    return redirect('whatsapp_center', slug=request.tenant.slug)
                draft_form.add_error(None, f'Meta Cloud API error: {detail}')
            else:
                draft_url = click_to_chat(person.phone, draft_text)
    elif request.method == 'POST' and request.POST.get('action') == 'campaign':
        campaign_form = WhatsAppCampaignForm(request.POST, tenant=request.tenant)
        if not request.tenant.subscription.writable:
            campaign_form.add_error(None, 'This centre is read-only. Ask the owner to renew before preparing messages.')
        elif campaign_form.is_valid():
            cd = campaign_form.cleaned_data
            mode = cd['mode']
            selected_batches = list(cd['batches'])
            selected_students = list(cd['students'])
            selected_teachers = list(cd['teachers'])
            roles = set(cd['include_roles'] or [])
            target_people = []
            if mode == 'all':
                target_people = list(Person.objects.filter(institute=request.tenant, active=True).order_by('kind', 'name'))
            elif mode == 'custom':
                person_ids = {p.pk for p in selected_students} | {p.pk for p in selected_teachers}
                if selected_batches:
                    batch_q = Q()
                    if 'student' in roles:
                        batch_q |= Q(kind='student', enrollments__batch__in=selected_batches)
                    if 'teacher' in roles:
                        batch_q |= Q(kind='teacher', teaching_batches__in=selected_batches) | Q(kind='teacher', additional_teaching_batches__in=selected_batches)
                    if 'staff' in roles:
                        batch_q |= Q(kind='staff', staff_batches__in=selected_batches)
                    if batch_q:
                        person_ids |= set(Person.objects.filter(institute=request.tenant, active=True).filter(batch_q).values_list('pk', flat=True))
                target_people = list(Person.objects.filter(institute=request.tenant, active=True, pk__in=person_ids).order_by('kind', 'name'))
            elif mode == 'fee_due':
                overdue_only = cd.get('fee_scope') == 'overdue_only'
                due_ids = {
                    sid for sid, info in fee_map.items()
                    if (info['overdue_amount'] > 0 if overdue_only else info['amount'] > 0)
                }
                filter_ids = set()
                if selected_batches:
                    filter_ids |= set(Enrollment.objects.filter(institute=request.tenant, batch__in=selected_batches).values_list('student_id', flat=True))
                if selected_students:
                    filter_ids |= {p.pk for p in selected_students}
                if selected_batches or selected_students:
                    due_ids &= filter_ids
                target_people = list(Person.objects.filter(institute=request.tenant, active=True, kind='student', pk__in=due_ids).order_by('name'))
            portal_base_url = request.build_absolute_uri('/').rstrip('/')
            campaign_queue, campaign_skipped = build_whatsapp_queue(
                target_people,
                institute=request.tenant,
                template_text=cd['message'],
                fee_map=fee_map,
                portal_base_url=portal_base_url,
            )
            if not campaign_queue:
                campaign_form.add_error(None, 'No eligible recipients with a valid phone number matched your selection.')
            elif connection and connection.has_official_api and request.POST.get('preview_only') != '1':
                tpl_name = (cd.get('template_name') or '').strip()
                tpl_lang = (cd.get('template_lang') or '').strip()
                sent_ok = 0
                for item in campaign_queue:
                    ok, detail = send_official_whatsapp_message(
                        connection,
                        to_phone=item['wa_number'],
                        message_text=item['message'],
                        template_name=tpl_name,
                        template_lang=tpl_lang,
                    )
                    item['api_status'] = 'Sent' if ok else 'Failed'
                    item['api_detail'] = detail
                    if ok:
                        sent_ok += 1
                failed_count = len(campaign_queue) - sent_ok
                official_dispatched = True
                official_summary = {
                    'total': len(campaign_queue),
                    'sent': sent_ok,
                    'failed': failed_count,
                    'skipped': len(campaign_skipped),
                }
                audit(request.tenant, request.user, f'whatsapp official api sent ({sent_ok}/{len(campaign_queue)})', connection)
                if failed_count:
                    messages.warning(request, f'Official WhatsApp API: {sent_ok} sent, {failed_count} failed.')
                else:
                    messages.success(request, f'Delivered {sent_ok} of {len(campaign_queue)} message(s) via Official WhatsApp Cloud API.')
    elif request.method == 'POST':
        raise Http404
    eligible_count = draft_form.fields['person'].queryset.count()
    return render(request, 'core/whatsapp.html', {
        'title': 'WhatsApp',
        'connection': connection,
        'connection_form': connection_form,
        'consent_form': consent_form,
        'draft_form': draft_form,
        'campaign_form': campaign_form,
        'draft_url': draft_url,
        'draft_text': draft_text,
        'campaign_queue': campaign_queue,
        'campaign_skipped': campaign_skipped,
        'is_official_api': bool(connection and connection.has_official_api),
        'official_dispatched': official_dispatched,
        'official_summary': official_summary,
        'fee_due_count': fee_due_count,
        'eligible_count': eligible_count,
        'can_draft': bool(eligible_count and request.tenant.subscription.writable),
    })

@tenant_view('messaging')
def whatsapp_setup(request):
    if 'messaging_settings' not in request.permissions:
        raise PermissionDenied
    connection = WhatsAppConnection.objects.filter(institute=request.tenant).first()
    connection_form = WhatsAppConnectionForm(request.POST or None, instance=connection)
    if request.method == 'POST' and connection_form.is_valid():
        try:
            with transaction.atomic():
                lock_writable(request.tenant)
                obj = connection_form.save(commit=False)
                obj.institute = request.tenant
                token = (connection_form.cleaned_data.get('access_token') or '').strip()
                if token:
                    obj.access_token_encrypted = encrypt_secret(token)
                obj.full_clean()
                obj.save()
                audit(request.tenant, request.user, 'WhatsApp settings updated', obj)
        except ValidationError as e:
            connection_form.add_error(None, '; '.join(e.messages))
        else:
            messages.success(request, 'WhatsApp configuration saved.')
            return redirect('whatsapp_center', slug=request.tenant.slug)
    return render(request, 'core/whatsapp_setup.html', {
        'title': 'WhatsApp API setup',
        'connection': connection,
        'connection_form': connection_form,
        'is_official_api': bool(connection and connection.has_official_api),
        'back_url': reverse('whatsapp_center', kwargs={'slug': request.tenant.slug}),
        'back_label': 'Back to WhatsApp',
    })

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
                if form.cleaned_data.get('create_staff_profile'):
                    kind = 'teacher' if form.cleaned_data['role'] == 'teacher' else 'staff'
                    display_name = (form.cleaned_data.get('full_name') or '').strip() or user.username
                    if not Person.objects.filter(institute=request.tenant, name__iexact=display_name).exists():
                        staff_person = Person(
                            institute=request.tenant,
                            name=display_name,
                            kind=kind,
                            email=user.email,
                            phone=form.cleaned_data.get('phone', ''),
                        )
                        save_record(staff_person, request.tenant, request.user, code_prefix=request.tenant.person_code_prefix)
        except ValidationError as e: form.add_error(None, '; '.join(e.messages))
        else:
            messages.success(request, 'Team account created. Share its temporary password securely; the user can change it after signing in.')
            return redirect('team', slug=request.tenant.slug)
    requested = True
    base_qs = Membership.objects.filter(institute=request.tenant)
    team_count = base_qs.count()
    rows = base_qs.select_related('user') if requested else []
    return render(request, 'core/team.html', {'title': 'Team & access', 'rows': rows, 'requested': requested, 'team_count': team_count, 'form': form})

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
    form = PlanForm(request.POST if request.method == 'POST' and request.POST.get('action') != 'checkout' else None, initial={'plan': sub.plan})
    checkout_form = SubscriptionCheckoutForm(request.POST if request.method == 'POST' and request.POST.get('action') == 'checkout' else None, initial={'plan': sub.plan, 'billing_cycle': 'monthly'})
    if request.method == 'POST' and request.POST.get('action') == 'checkout':
        if checkout_form.is_valid():
            cd = checkout_form.cleaned_data
            try:
                order = submit_subscription_order(request.tenant, request.user, plan=cd['plan'], billing_cycle=cd['billing_cycle'], utr_reference=cd['utr_reference'])
                messages.success(request, f'Checkout {order.number} (₹{order.amount_inr}) submitted! Your subscription will be activated once the UTR is verified.')
                return redirect('subscription', slug=request.tenant.slug)
            except ValidationError as error:
                checkout_form.add_error(None, '; '.join(error.messages))
    elif request.method == 'POST':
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
    orders = list(SubscriptionOrder.objects.filter(institute=request.tenant)[:20])
    site = OfficialSiteConfig.get_solo()
    upi_id = site.checkout_upi_id or os.getenv('CENTREDESK_UPI_ID', 'centredesk@icici')
    plans = Subscription.get_plan_details()
    plan_prices = {k: {'label': v['label'], 'monthly': v['price_inr'], 'annual': v['annual_inr']} for k, v in plans.items()}
    return render(request, 'core/subscription.html', {
        'title': 'Institute subscription',
        'sub': sub,
        'form': form,
        'checkout_form': checkout_form,
        'orders': orders,
        'plans': plans,
        'plan_prices': plan_prices,
        'upi_id': upi_id,
    })

@tenant_view('subscription')
def subscription_upi_qr(request):
    plans = Subscription.get_plan_details()
    plan = request.GET.get('plan', request.tenant.subscription.plan)
    if plan not in plans:
        plan = 'starter'
    cycle = request.GET.get('cycle', 'monthly')
    info = plans[plan]
    amount = info['annual_inr'] if cycle == 'annual' else info['price_inr']
    from urllib.parse import quote
    site = OfficialSiteConfig.get_solo()
    upi_id = site.checkout_upi_id or os.getenv('CENTREDESK_UPI_ID', 'centredesk@icici')
    payee = site.checkout_payee_name or 'CentreDesk SaaS'
    note = f'{request.tenant.slug} {plan} {cycle}'[:50]
    uri = f"upi://pay?pa={quote(upi_id, safe='@._-')}&pn={quote(payee)}&am={Decimal(amount):.2f}&cu=INR&tn={quote(note)}"
    return _qr_svg_response(uri, box_size=6, border=2, filename='centredesk-upi-qr.svg')

@tenant_view('records')
def academic_years(request):
    year_form = AcademicYearForm(request.POST if request.method == 'POST' and request.POST.get('action') == 'create_year' else None, tenant=request.tenant)
    rollover_form = SessionRolloverForm(request.POST if request.method == 'POST' and request.POST.get('action') == 'rollover' else None, tenant=request.tenant)
    if request.method == 'POST' and request.POST.get('action') == 'create_year':
        if year_form.is_valid():
            try:
                with transaction.atomic():
                    lock_writable(request.tenant)
                    obj = year_form.save(commit=False)
                    obj.institute = request.tenant
                    obj.full_clean()
                    obj.save()
                    if obj.is_current:
                        AcademicYear.objects.filter(institute=request.tenant).exclude(pk=obj.pk).update(is_current=False)
                    audit(request.tenant, request.user, 'academic year created', obj)
                messages.success(request, f'Academic year {obj.name} saved.')
                return redirect('academic_years', slug=request.tenant.slug)
            except ValidationError as error:
                year_form.add_error(None, '; '.join(error.messages))
    elif request.method == 'POST' and request.POST.get('action') == 'rollover':
        if rollover_form.is_valid():
            cd = rollover_form.cleaned_data
            try:
                created_batches, copied_enr = rollover_academic_year(
                    request.tenant, request.user,
                    source_year=cd['source_year'],
                    target_year=cd['target_year'],
                    copy_enrollments=cd['copy_enrollments'],
                )
                messages.success(request, f'Session rollover complete: created {created_batches} batch(es) and copied {copied_enr} student enrollment(s) into {cd["target_year"].name}.')
                return redirect('academic_years', slug=request.tenant.slug)
            except ValidationError as error:
                rollover_form.add_error(None, '; '.join(error.messages))
    years = list(AcademicYear.objects.filter(institute=request.tenant))
    return render(request, 'core/academic_years.html', {
        'title': 'Academic years & rollover',
        'year_form': year_form,
        'rollover_form': rollover_form,
        'years': years,
    })

@tenant_view()
def bulk_id_cards(request):
    batch_id = request.GET.get('batch', '')
    q = request.GET.get('q', '').strip()
    show_all = request.GET.get('show') == '1'
    requested = bool(show_all or q or batch_id.isdigit())
    base_qs = Person.objects.filter(institute=request.tenant, active=True, kind='student')
    total_students = base_qs.count()
    cards = []
    page_obj = None
    if requested:
        qs = base_qs.prefetch_related('enrollments__batch').order_by('name', 'pk')
        if batch_id.isdigit():
            qs = qs.filter(enrollments__batch_id=int(batch_id)).distinct()
        else:
            batch_id = ''
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(code__icontains=q) | Q(phone__icontains=q))
        page_obj = Paginator(qs, 24).get_page(request.GET.get('page'))
        for person in page_obj.object_list:
            portal_url = request.build_absolute_uri(reverse('public_fee_profile', kwargs={'slug': request.tenant.slug, 'pk': person.pk}))
            qr = QRCode(border=1, box_size=3)
            qr.add_data(portal_url)
            qr.make(fit=True)
            cards.append({
                'person': person,
                'batches': [e.batch.name for e in person.enrollments.all()],
                'qr_svg': qr.make_image(image_factory=SvgPathImage).to_string(encoding='unicode'),
            })
    elif batch_id and not batch_id.isdigit():
        batch_id = ''
    batches_list = Batch.objects.filter(institute=request.tenant, active=True).order_by('name')
    return render(request, 'core/bulk_id_cards.html', {
        'title': 'Student ID cards',
        'cards': cards,
        'page_obj': page_obj,
        'requested': requested,
        'total_students': total_students,
        'batches_list': batches_list,
        'batch_id': batch_id,
        'q': q,
    })

@tenant_view('records')
def institute_settings(request):
    form = InstituteSettingsForm(request.POST or None, instance=request.tenant)
    if request.method == 'POST' and form.is_valid():
        try:
            with transaction.atomic():
                lock_writable(request.tenant)
                obj = form.save()
                audit(request.tenant, request.user, 'institute settings updated', obj)
            messages.success(request, 'Institute profile saved.')
            return redirect('institute_settings', slug=request.tenant.slug)
        except ValidationError as error:
            form.add_error(None, '; '.join(error.messages))
    return render(request, 'core/settings.html', {'title': 'Institute profile', 'form': form})

@tenant_view('records')
def enquiries(request):
    form = EnquiryForm(request.POST if request.method == 'POST' and request.POST.get('action', 'create') == 'create' else None, tenant=request.tenant)
    if request.method == 'POST':
        action = request.POST.get('action', 'create')
        if action == 'update_enquiry':
            enq = get_object_or_404(Enquiry, institute=request.tenant, pk=request.POST.get('enquiry_id'))
            up_form = EnquiryUpdateForm(request.POST, instance=enq)
            if up_form.is_valid():
                with transaction.atomic():
                    lock_writable(request.tenant)
                    up_form.save()
                    audit(request.tenant, request.user, f'enquiry updated ({enq.get_status_display()})', enq)
                messages.success(request, f'Updated {enq.student_name} to {enq.get_status_display()}.')
                return redirect('enquiries', slug=request.tenant.slug)
            messages.error(request, 'Choose a valid stage or follow-up date.')
        elif form.is_valid():
            try:
                with transaction.atomic():
                    lock_writable(request.tenant)
                    obj = form.save(commit=False)
                    obj.institute = request.tenant
                    obj.full_clean()
                    obj.save()
                    audit(request.tenant, request.user, 'enquiry recorded', obj)
                messages.success(request, 'Enquiry saved.')
                return redirect('enquiries', slug=request.tenant.slug)
            except ValidationError as error:
                form.add_error(None, '; '.join(error.messages))
    status = request.GET.get('status', '')
    follow_up = request.GET.get('follow_up', '')
    today = timezone.localdate()
    qs = Enquiry.objects.filter(institute=request.tenant).select_related('preferred_batch', 'converted_person')
    if status:
        qs = qs.filter(status=status)
    if follow_up == 'today':
        qs = qs.filter(follow_up_date=today).exclude(status__in=('converted', 'lost'))
    elif follow_up == 'overdue':
        qs = qs.filter(follow_up_date__lt=today).exclude(status__in=('converted', 'lost'))
    return render(request, 'core/enquiries.html', {
        'title': 'Enquiries',
        'form': form,
        'rows': list(qs[:150]),
        'status': status,
        'follow_up': follow_up,
        'statuses': Enquiry.STATUSES,
    })

@tenant_view('records')
def enquiry_create(request):
    form = EnquiryForm(request.POST or None, tenant=request.tenant)
    if request.method == 'POST' and form.is_valid():
        try:
            with transaction.atomic():
                lock_writable(request.tenant)
                obj = form.save(commit=False)
                obj.institute = request.tenant
                obj.full_clean()
                obj.save()
                audit(request.tenant, request.user, 'enquiry recorded', obj)
            messages.success(request, 'Enquiry saved.')
            return redirect('enquiries', slug=request.tenant.slug)
        except ValidationError as error:
            form.add_error(None, '; '.join(error.messages))
    return render(request, 'core/enquiry_form.html', {
        'title': 'New enquiry',
        'form': form,
        'editing': False,
        'back_url': reverse('enquiries', kwargs={'slug': request.tenant.slug}),
        'back_label': 'Back to enquiries',
    })

@tenant_view('records')
def enquiry_edit(request, pk):
    enq = get_object_or_404(Enquiry, institute=request.tenant, pk=pk)
    up_form = EnquiryUpdateForm(request.POST or None, instance=enq)
    if request.method == 'POST' and up_form.is_valid():
        try:
            with transaction.atomic():
                lock_writable(request.tenant)
                up_form.save()
                audit(request.tenant, request.user, f'enquiry updated ({enq.get_status_display()})', enq)
            messages.success(request, f'Updated {enq.student_name} to {enq.get_status_display()}.')
            return redirect('enquiries', slug=request.tenant.slug)
        except ValidationError as error:
            up_form.add_error(None, '; '.join(error.messages))
    return render(request, 'core/enquiry_form.html', {
        'title': f'Update · {enq.student_name}',
        'form': up_form,
        'enquiry': enq,
        'editing': True,
        'back_url': reverse('enquiries', kwargs={'slug': request.tenant.slug}),
        'back_label': 'Back to enquiries',
    })

@require_POST
@tenant_view('records')
def convert_enquiry(request, pk):
    enquiry = get_object_or_404(Enquiry, institute=request.tenant, pk=pk)
    try:
        person = convert_enquiry_to_student(request.tenant, request.user, enquiry.pk)
        messages.success(request, f'Converted {person.name} ({person.code}) into an enrolled student.')
    except ValidationError as error:
        messages.error(request, '; '.join(error.messages))
    return redirect('enquiries', slug=request.tenant.slug)

@tenant_view('records')
def student_import(request):
    initial = {}
    batch_param = request.GET.get('batch', '').strip()
    if batch_param.isdigit():
        b = Batch.objects.filter(institute=request.tenant, pk=int(batch_param), active=True).first()
        if b:
            initial['target_batch'] = b
    form = StudentImportForm(request.POST or None, request.FILES or None, tenant=request.tenant, initial=initial)
    skipped_rows = []
    if request.method == 'POST' and form.is_valid():
        try:
            target_batch = form.cleaned_data.get('target_batch')
            created, skipped_rows = import_students_csv(
                request.tenant,
                request.user,
                form.cleaned_data['csv_file'],
                target_batch=target_batch,
                default_fee_start_month=form.cleaned_data.get('default_fee_start_month'),
                default_fee_due_day=form.cleaned_data.get('default_fee_due_day'),
            )
            if created:
                messages.success(request, f'Imported {created} member(s) successfully.')
            if not created and skipped_rows:
                messages.warning(request, 'No members were imported. Review the skipped rows below.')
            elif not skipped_rows:
                if target_batch:
                    return redirect('batch_detail', slug=request.tenant.slug, batch_slug=target_batch.slug)
                return redirect('people', slug=request.tenant.slug)
        except ValidationError as error:
            form.add_error(None, '; '.join(error.messages))
    back_url = reverse('batches', kwargs={'slug': request.tenant.slug}) if batch_param else reverse('people', kwargs={'slug': request.tenant.slug})
    return render(request, 'core/people_import.html', {
        'title': 'Bulk import (Excel / CSV)',
        'form': form,
        'skipped_rows': skipped_rows,
        'back_url': back_url,
    })

_SAMPLE_HEADERS = ['role', 'roll_number', 'name', 'phone', 'email', 'guardian', 'qualification', 'standard_fee', 'batch', 'fee_start_month', 'fee_due_day']
_SAMPLE_ROWS = [
    ['student', 'S-201', 'Aarav Sharma', '+919876543210', 'aarav@example.com', 'Rajesh Sharma', '', '3500', 'Morning Batch', '2026-12', '10'],
    ['teacher', 'T-201', 'Meera Nair', '+919876543211', 'meera@example.com', '', 'M.Sc. Physics', '', 'Morning Batch', '', ''],
    ['staff', 'ST-201', 'Kiran Das', '+919876543212', 'kiran@example.com', '', 'Front desk', '', 'Morning Batch', '', ''],
]

@tenant_view('records')
def student_import_sample(request):
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="centredesk-roster-sample.csv"'
    writer = csv.writer(response)
    writer.writerow(_SAMPLE_HEADERS)
    for row in _SAMPLE_ROWS:
        writer.writerow(row)
    return response

@tenant_view('records')
def student_import_sample_xlsx(request):
    xlsx_bytes = build_xlsx_bytes(_SAMPLE_HEADERS, _SAMPLE_ROWS, sheet_name='CentreDesk Roster')
    response = HttpResponse(
        xlsx_bytes,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = 'attachment; filename="centredesk-roster-sample.xlsx"'
    return response

@tenant_view()
def student_id_card(request, pk):
    person = get_object_or_404(Person, institute=request.tenant, pk=pk, kind='student')
    batches = list(Batch.objects.filter(institute=request.tenant, enrollments__student=person).order_by('name'))
    portal_url = request.build_absolute_uri(reverse('public_fee_profile', kwargs={'slug': request.tenant.slug, 'pk': person.pk}))
    qr = QRCode(border=1, box_size=4)
    qr.add_data(portal_url)
    qr.make(fit=True)
    qr_svg = qr.make_image(image_factory=SvgPathImage).to_string(encoding='unicode')
    return render(request, 'core/student_id_card.html', {
        'title': f'ID Card · {person.name}',
        'person': person,
        'batches': batches,
        'portal_url': portal_url,
        'qr_svg': qr_svg,
    })

@require_POST
@tenant_view('finance')
def refund_payment_view(request, pk):
    payment = get_object_or_404(Payment, institute=request.tenant, pk=pk)
    try:
        refund_payment(request.tenant, request.user, payment.pk, request.POST.get('reason', ''))
        messages.success(request, f'Receipt {payment.number} marked as refunded. Invoice balance updated.')
    except ValidationError as error:
        messages.error(request, '; '.join(error.messages))
    return redirect('invoice', slug=request.tenant.slug, pk=payment.invoice_id)

@tenant_view('audit')
def audit_log(request):
    actor_filter = request.GET.get('actor', '').strip()
    base_qs = AuditEvent.objects.filter(institute=request.tenant).select_related('actor')
    actors = sorted({a for a in base_qs.exclude(actor__isnull=True).values_list('actor__username', flat=True).distinct()})
    if actor_filter:
        base_qs = base_qs.filter(actor__username=actor_filter)
    rows = base_qs[:50]
    return render(request, 'core/audit.html', {
        'title': 'Activity log',
        'requested': True,
        'rows': rows,
        'actors': actors,
        'actor_filter': actor_filter,
    })

def _export_table_response(filename_base, fmt, headers, rows, sheet_name='Report'):
    if fmt == 'xlsx':
        raw = build_xlsx_bytes(headers, rows, sheet_name=sheet_name)
        resp = HttpResponse(raw, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        resp['Content-Disposition'] = f'attachment; filename="{filename_base}.xlsx"'
        return resp
    resp = HttpResponse(content_type='text/csv; charset=utf-8')
    resp['Content-Disposition'] = f'attachment; filename="{filename_base}.csv"'
    resp.write('\ufeff')
    w = csv.writer(resp)
    w.writerow(headers)
    for r in rows:
        w.writerow(r)
    return resp


@tenant_view('finance')
def reports_view(request):
    today = timezone.localdate()
    try:
        year = int(request.GET.get('year', today.year))
        month = int(request.GET.get('month', today.month))
        if not (1 <= month <= 12):
            raise ValueError
    except ValueError:
        year, month = today.year, today.month
    start_date = today.replace(year=year, month=month, day=1)
    if month == 12:
        end_date = today.replace(year=year + 1, month=1, day=1) - timedelta(days=1)
    else:
        end_date = today.replace(year=year, month=month + 1, day=1) - timedelta(days=1)

    active_batches = list(Batch.objects.filter(institute=request.tenant, active=True).select_related('teacher').prefetch_related('enrollments'))
    batch_id_raw = request.GET.get('batch', '').strip()
    selected_batch = next((b for b in active_batches if str(b.pk) == batch_id_raw), None)

    invoices_qs = Invoice.objects.filter(institute=request.tenant, due_date__range=(start_date, end_date)).select_related('student', 'batch', 'waived_by').prefetch_related('payments')
    payments_qs = Payment.objects.filter(institute=request.tenant, status='confirmed', created_at__date__range=(start_date, end_date)).select_related('invoice', 'invoice__student', 'invoice__batch', 'recorded_by')
    att_qs = Attendance.objects.filter(institute=request.tenant, date__range=(start_date, end_date)).select_related('person', 'batch', 'recorded_by').order_by('-date', 'person__name')

    if selected_batch:
        enrolled_ids = {e.student_id for e in selected_batch.enrollments.all()}
        invoices_qs = invoices_qs.filter(Q(batch=selected_batch) | Q(batch__isnull=True, student_id__in=enrolled_ids))
        payments_qs = payments_qs.filter(Q(invoice__batch=selected_batch) | Q(invoice__batch__isnull=True, invoice__student_id__in=enrolled_ids))
        att_qs = att_qs.filter(Q(batch=selected_batch) | Q(batch__isnull=True, person_id__in=enrolled_ids))

    invoices = list(invoices_qs)
    payments = list(payments_qs)
    att_records = list(att_qs)

    billed = sum((i.amount for i in invoices if not i.waived), Decimal('0'))
    waived_total = sum((i.amount for i in invoices if i.waived), Decimal('0'))
    collected = sum((p.amount for p in payments), Decimal('0'))
    cash_total = sum((p.amount for p in payments if p.method == 'cash'), Decimal('0'))
    online_total = collected - cash_total
    pending = sum((i.balance for i in invoices), Decimal('0'))
    collection_pct = min(100, round(collected * 100 / billed)) if billed else 0

    att_total = len(att_records)
    att_present = sum(1 for a in att_records if a.status in ('present', 'late'))
    att_late = sum(1 for a in att_records if a.status == 'late')
    att_absent = sum(1 for a in att_records if a.status == 'absent')
    att_pct = round(att_present * 100 / att_total) if att_total else 0

    active_batch_ids = {b.pk for b in active_batches}
    student_active_batches = {}
    enrollment_dates = {}
    for b in active_batches:
        for e in b.enrollments.all():
            student_active_batches.setdefault(e.student_id, []).append(b.pk)
            enrollment_dates[(b.pk, e.student_id)] = e.enrolled_on

    batch_collected_map = {b.pk: Decimal('0') for b in active_batches}
    batch_billed_map = {b.pk: Decimal('0') for b in active_batches}
    batch_pending_map = {b.pk: Decimal('0') for b in active_batches}
    unallocated_collected = Decimal('0')
    for p in payments:
        inv_batch_id = p.invoice.batch_id
        if inv_batch_id and inv_batch_id in active_batch_ids:
            batch_collected_map[inv_batch_id] += p.amount
        else:
            s_batches = student_active_batches.get(p.invoice.student_id, [])
            if len(s_batches) == 1:
                batch_collected_map[s_batches[0]] += p.amount
            else:
                unallocated_collected += p.amount

    for inv in invoices:
        inv_b = inv.batch_id
        target_b = None
        if inv_b and inv_b in active_batch_ids:
            target_b = inv_b
        else:
            s_batches = student_active_batches.get(inv.student_id, [])
            if len(s_batches) == 1:
                target_b = s_batches[0]
        if target_b:
            if not inv.waived:
                batch_billed_map[target_b] += inv.amount
            batch_pending_map[target_b] += inv.balance

    batches_summary = []
    for b in active_batches:
        if selected_batch and b.pk != selected_batch.pk:
            continue
        s_ids = {e.student_id for e in b.enrollments.all()}
        b_att = [
            a for a in att_records
            if a.batch_id == b.pk or (a.batch_id is None and a.person_id in s_ids and a.date >= enrollment_dates[(b.pk, a.person_id)])
        ]
        b_tot = len(b_att)
        b_pres = sum(1 for a in b_att if a.status in ('present', 'late'))
        b_pct = round(b_pres * 100 / b_tot) if b_tot else None
        batches_summary.append({
            'batch': b,
            'students': len(s_ids),
            'billed': batch_billed_map[b.pk],
            'collected': batch_collected_map[b.pk],
            'pending': batch_pending_map[b.pk],
            'attendance_pct': b_pct,
            'marked_count': b_tot,
        })

    # Payment method breakdown
    method_totals = {}
    for p in payments:
        label = p.get_method_display()
        method_totals[label] = method_totals.get(label, Decimal('0')) + p.amount
    method_breakdown = [
        {'label': label, 'amount': amt, 'pct': round(amt * 100 / collected) if collected else 0}
        for label, amt in sorted(method_totals.items(), key=lambda kv: -kv[1])
    ]

    # Invoice status breakdown
    status_meta = {
        'Paid': {'tone': 'success', 'count': 0, 'amount': Decimal('0')},
        'Partial': {'tone': 'info', 'count': 0, 'amount': Decimal('0')},
        'Due': {'tone': 'warning', 'count': 0, 'amount': Decimal('0')},
        'Overdue': {'tone': 'danger', 'count': 0, 'amount': Decimal('0')},
        'Waived': {'tone': 'neutral', 'count': 0, 'amount': Decimal('0')},
    }
    for inv in invoices:
        st = inv.state
        if st in status_meta:
            status_meta[st]['count'] += 1
            status_meta[st]['amount'] += inv.amount if st in ('Paid', 'Waived') else inv.balance
    status_breakdown = [{'label': k, **v} for k, v in status_meta.items() if v['count'] > 0]

    export_kind = request.GET.get('export', '').strip().lower()
    export_fmt = request.GET.get('format', 'csv').strip().lower()
    if export_fmt not in ('csv', 'xlsx'):
        export_fmt = 'csv'
    period_tag = f'{year}-{month:02d}'

    if export_kind == 'csv':
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="{request.tenant.slug}-report-{period_tag}.csv"'
        response.write('\ufeff')
        w = csv.writer(response)
        w.writerow(['Monthly Report', request.tenant.name, start_date.strftime('%B %Y')])
        w.writerow(['Billed (INR)', f'{billed:.2f}', 'Collected (INR)', f'{collected:.2f}', 'Pending (INR)', f'{pending:.2f}'])
        w.writerow(['Attendance %', f'{att_pct}%', 'Present/Late', att_present, 'Absent', att_absent])
        w.writerow([])
        w.writerow(['Batch', 'Students', 'Billed (INR)', 'Collected (INR)', 'Pending (INR)', 'Attendance %'])
        for row in batches_summary:
            att_label = f'{row["attendance_pct"]}%' if row['attendance_pct'] is not None else 'No data'
            w.writerow([row['batch'].name, row['students'], f'{row["billed"]:.2f}', f'{row["collected"]:.2f}', f'{row["pending"]:.2f}', att_label])
        if unallocated_collected > 0:
            w.writerow(['Shared / Unallocated', '—', '—', f'{unallocated_collected:.2f}', '—', '—'])
        return response

    if export_kind == 'summary':
        headers = ['Batch', 'Students', 'Billed (INR)', 'Collected (INR)', 'Pending (INR)', 'Attendance %', 'Marked Records']
        rows_out = [
            [r['batch'].name, r['students'], f'{r["billed"]:.2f}', f'{r["collected"]:.2f}', f'{r["pending"]:.2f}', f'{r["attendance_pct"]}%' if r['attendance_pct'] is not None else 'No data', r['marked_count']]
            for r in batches_summary
        ]
        return _export_table_response(f'{request.tenant.slug}-summary-{period_tag}', export_fmt, headers, rows_out, sheet_name='Monthly Summary')

    if export_kind == 'attendance':
        headers = ['Date', 'Person Code', 'Name', 'Role', 'Batch', 'Status', 'Recorded By']
        rows_out = [
            [
                a.date.isoformat(),
                a.person.code,
                a.person.name,
                a.person.get_kind_display(),
                a.batch.name if a.batch else 'Centre-wide',
                a.get_status_display(),
                a.recorded_by.username if a.recorded_by else 'System',
            ]
            for a in att_records
        ]
        return _export_table_response(f'{request.tenant.slug}-attendance-{period_tag}', export_fmt, headers, rows_out, sheet_name='Attendance')

    if export_kind == 'fees':
        headers = ['Invoice #', 'Student Code', 'Student Name', 'Guardian', 'Phone', 'Batch', 'Description', 'Due Date', 'Total (INR)', 'Paid (INR)', 'Balance (INR)', 'Status', 'Waived By']
        rows_out = [
            [
                inv.reference or f'INV-{inv.pk:05d}',
                inv.student.code,
                inv.student.name,
                inv.student.guardian or inv.student.father_name or '',
                inv.student.phone or '',
                inv.batch.name if inv.batch else '—',
                inv.description,
                inv.due_date.isoformat(),
                f'{inv.amount:.2f}',
                f'{inv.paid:.2f}',
                f'{inv.balance:.2f}',
                inv.state,
                inv.waived_by.username if inv.waived_by else '',
            ]
            for inv in invoices
        ]
        return _export_table_response(f'{request.tenant.slug}-fees-{period_tag}', export_fmt, headers, rows_out, sheet_name='Fee Invoices')

    if export_kind == 'payments':
        headers = ['Payment #', 'Date', 'Student Code', 'Student Name', 'Invoice #', 'Amount (INR)', 'Method', 'Status', 'Reference', 'Recorded By']
        rows_out = [
            [
                f'PAY-{p.pk:05d}',
                timezone.localtime(p.created_at).strftime('%Y-%m-%d %H:%M'),
                p.invoice.student.code,
                p.invoice.student.name,
                p.invoice.reference or f'INV-{p.invoice_id:05d}',
                f'{p.amount:.2f}',
                p.get_method_display(),
                p.get_status_display(),
                p.reference or '',
                p.recorded_by.username if p.recorded_by else 'Online',
            ]
            for p in payments
        ]
        return _export_table_response(f'{request.tenant.slug}-payments-{period_tag}', export_fmt, headers, rows_out, sheet_name='Payments')

    if export_kind == 'people':
        people_qs = Person.objects.filter(institute=request.tenant).prefetch_related('enrollments__batch').order_by('kind', 'name')
        if selected_batch:
            people_qs = people_qs.filter(enrollments__batch=selected_batch).distinct()
        headers = ['Code', 'School / College Roll', 'Name', 'Role', 'Guardian', 'Phone', 'Email', 'Batches', 'Agreed Fee (INR)', 'Status', 'Joined']
        rows_out = [
            [
                person.code,
                person.school_roll_number or '',
                person.name,
                person.get_kind_display(),
                person.guardian or person.father_name or '',
                person.phone or '',
                person.email or '',
                ', '.join(e.batch.name for e in person.enrollments.all()),
                f'{person.standard_fee:.2f}' if person.standard_fee else '',
                'Active' if person.active else 'Inactive',
                person.joined_on.isoformat() if person.joined_on else '',
            ]
            for person in people_qs
        ]
        return _export_table_response(f'{request.tenant.slug}-people', export_fmt, headers, rows_out, sheet_name='People Directory')

    if export_kind == 'batches':
        headers = ['Batch', 'Course', 'Fee Cycle', 'Default Fee (INR)', 'Due Day', 'Lead Teacher', 'Students', 'Billed (INR)', 'Collected (INR)', 'Pending (INR)', 'Attendance %']
        rows_out = [
            [
                r['batch'].name,
                r['batch'].course or '',
                r['batch'].get_fee_cycle_display(),
                f'{r["batch"].default_fee:.2f}' if r['batch'].default_fee else '0.00',
                r['batch'].due_day,
                r['batch'].teacher.name if r['batch'].teacher else 'Unassigned',
                r['students'],
                f'{r["billed"]:.2f}',
                f'{r["collected"]:.2f}',
                f'{r["pending"]:.2f}',
                f'{r["attendance_pct"]}%' if r['attendance_pct'] is not None else 'No data',
            ]
            for r in batches_summary
        ]
        return _export_table_response(f'{request.tenant.slug}-batches-{period_tag}', export_fmt, headers, rows_out, sheet_name='Batches')

    if export_kind == 'enquiries':
        enq_qs = Enquiry.objects.filter(institute=request.tenant).select_related('preferred_batch').order_by('-created_at')
        if selected_batch:
            enq_qs = enq_qs.filter(preferred_batch=selected_batch)
        headers = ['Student Name', 'Guardian', 'Phone', 'Email', 'Course Interest', 'Preferred Batch', 'Source', 'Status', 'Follow-up Date', 'Notes', 'Created']
        rows_out = [
            [
                eq.student_name,
                eq.guardian_name or '',
                eq.phone,
                eq.email or '',
                eq.course_interest or '',
                eq.preferred_batch.name if eq.preferred_batch else '',
                eq.source or '',
                eq.get_status_display(),
                eq.follow_up_date.isoformat() if eq.follow_up_date else '',
                eq.notes or '',
                timezone.localtime(eq.created_at).strftime('%Y-%m-%d'),
            ]
            for eq in enq_qs
        ]
        return _export_table_response(f'{request.tenant.slug}-enquiries', export_fmt, headers, rows_out, sheet_name='Enquiries')

    people_count = Person.objects.filter(institute=request.tenant, active=True).count()
    enquiries_count = Enquiry.objects.filter(institute=request.tenant).count()

    return render(request, 'core/reports.html', {
        'title': 'Monthly reports',
        'month_label': start_date.strftime('%B %Y'),
        'year': year,
        'month': month,
        'months': [(m, today.replace(month=m, day=1).strftime('%B')) for m in range(1, 13)],
        'active_batches': active_batches,
        'selected_batch': selected_batch,
        'billed': billed,
        'waived_total': waived_total,
        'collected': collected,
        'cash_total': cash_total,
        'online_total': online_total,
        'pending': pending,
        'collection_pct': collection_pct,
        'att_total': att_total,
        'att_present': att_present,
        'att_late': att_late,
        'att_absent': att_absent,
        'att_pct': att_pct,
        'batches_summary': batches_summary,
        'unallocated_collected': unallocated_collected,
        'method_breakdown': method_breakdown,
        'status_breakdown': status_breakdown,
        'export_counts': {
            'attendance': att_total,
            'fees': len(invoices),
            'payments': len(payments),
            'people': people_count,
            'batches': len(batches_summary),
            'enquiries': enquiries_count,
        },
    })
