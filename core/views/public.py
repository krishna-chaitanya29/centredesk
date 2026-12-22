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
from ..models import Institute, Membership, Subscription, Person, Batch, Enrollment, ClassSession, Attendance, AttendanceDisplayPreference, Invoice, Payment, AuditEvent, WhatsAppConnection, BillingSchedule, BillingWaiver, PaymentGatewayConnection, OnlinePaymentAttempt, PlatformPage, OfficialSiteConfig, PlatformAlert, Enquiry, AcademicYear, SubscriptionOrder, PlatformPlanConfig
from ..spreadsheet import build_xlsx_bytes
from ..forms import InstituteForm, SignupForm, PersonForm, TeacherForm, BatchForm, BatchQuickPersonForm, EnrollmentForm, SessionForm, InvoiceForm, PaymentForm, BillingScheduleForm, BillingWaiverForm, GatewaySetupForm, OnlineAmountForm, MemberForm, PlanForm, AttendanceFilter, AttendanceHistoryFilter, AttendanceDisplayForm, PublicFeeSearchForm, PublicFeeVerifyForm, WhatsAppConnectionForm, WhatsAppConsentForm, AnnouncementDraftForm, WhatsAppCampaignForm, InstituteSettingsForm, EnquiryForm, EnquiryUpdateForm, StudentImportForm, WeeklyScheduleForm, AcademicYearForm, SessionRolloverForm, SubscriptionCheckoutForm, PlatformProvisionForm, PlatformSubscriptionForm, PlatformPasswordResetForm, PlatformPageForm, OfficialSiteConfigForm, PlatformAlertForm, PlatformPlanConfigForm
from ..access import tenant_view
from ..services import add_months, setup_admission_billing, save_record, sync_person_batches, sync_batch_students, apply_batch_fee_to_student, delete_empty_batch, record_payment, confirm_payment, reject_payment, refund_payment, collect_split_payment, collect_selected_invoices, collect_student_payment, waive_invoice, record_prebilling_waiver, generate_due_invoices, generate_all_due_invoices, generate_weekly_sessions, import_students_csv, convert_enquiry_to_student, rollover_academic_year, submit_subscription_order, approve_subscription_order, create_online_attempt, settle_online_attempt, record_webhook_online_settlement, mark_webhook_attempt_closed, close_inactive_online_attempt, cancel_online_attempt, provision_institute_for_owner, lock_writable, audit
from ..online_gateway import PROVIDER_SPECS, build_payu_form_payload, build_upi_uri, connection_usable_in_runtime, decrypt_config, encrypt_config, encrypt_secret, get_active_connection, is_connection_ready, normalize_gateway_webhook_event, verify_cashfree_webhook, verify_payu_response_hash, verify_phonepe_webhook, verify_webhook, gateway_ready
from ..gateways import SandboxGateway
from ..whatsapp import click_to_chat, build_whatsapp_queue, send_official_whatsapp_message, PACING_PRESETS
from ..dues import classify_student_dues, institute_local_date
from ..storage import read_person_photo


from .common import *

import sys

__all__ = ['_indian_phone', '_private_portal_response', '_public_student', '_public_student_matches', '_public_student_verified', '_public_verification_key', 'gateway_webhook', 'health', 'home', 'manifest_json', 'payment_portal', 'policy_page', 'public_fee_profile', 'public_online_status', 'public_payu_redirect', 'public_payu_return', 'public_student_photo', 'public_upi_qr', 'razorpay_webhook', 'readiness', 'robots_txt', 'service_worker_js', 'signup', 'start_public_online', 'verify_public_online']

def health(request): return HttpResponse('ok', content_type='text/plain')


@require_GET
def readiness(request):
    try:
        with sys.modules['core.views'].connection.cursor() as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchone()
    except Exception:
        return HttpResponse('unavailable', status=503, content_type='text/plain')
    return HttpResponse('ready', content_type='text/plain')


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


def manifest_json(request):
    path = settings.BASE_DIR / 'static' / 'manifest.json'
    return HttpResponse(path.read_text(encoding='utf-8'), content_type='application/manifest+json; charset=utf-8')


def service_worker_js(request):
    path = settings.BASE_DIR / 'static' / 'sw.js'
    resp = HttpResponse(path.read_text(encoding='utf-8'), content_type='application/javascript; charset=utf-8')
    resp['Service-Worker-Allowed'] = '/'
    resp['Cache-Control'] = 'no-cache'
    return resp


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
            conn = get_active_connection(institute)
            callback_url = ''
            if conn:
                callback_url = request.build_absolute_uri(
                    reverse('razorpay_webhook', kwargs={'slug': slug, 'token': conn.webhook_token})
                    if conn.provider == 'razorpay'
                    else reverse('gateway_webhook', kwargs={'provider': conn.provider, 'slug': slug, 'token': conn.webhook_token})
                )
            base_ret_url = request.build_absolute_uri(reverse('public_fee_profile', kwargs={'slug': slug, 'pk': student.pk}))
            return_url = f'{base_ret_url}?verify_online=1'
            attempt = create_online_attempt(institute, None, invoice.pk, form.cleaned_data['amount'], 'public', return_url=return_url, callback_url=callback_url)
            if attempt.connection.provider == 'payu':
                attempt.checkout_url = request.build_absolute_uri(reverse('public_payu_redirect', kwargs={'slug': slug, 'pk': student.pk, 'token': attempt.token}))
                attempt.save(update_fields=['checkout_url'])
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


@never_cache
def public_payu_redirect(request, slug, pk, token):
    institute = get_object_or_404(Institute, slug=slug)
    student = _public_student(institute, pk)
    if not _public_student_verified(request, institute, student): raise Http404
    attempt = get_object_or_404(OnlinePaymentAttempt.objects.select_related('connection', 'invoice__student'), token=token, institute=institute, invoice__student=student, source='public')
    if attempt.connection.provider != 'payu':
        return redirect('public_online_status', slug=slug, pk=student.pk, token=attempt.token)
    cfg = decrypt_config(attempt.connection)
    return_url = request.build_absolute_uri(reverse('public_payu_return', kwargs={'slug': slug, 'pk': student.pk, 'token': attempt.token}))
    action_url, fields = build_payu_form_payload(
        key=cfg.get('merchant_key', ''),
        salt=cfg.get('merchant_salt', ''),
        test_mode=attempt.connection.test_mode,
        txnid=attempt.provider_link_id or attempt.token.hex,
        amount_inr=attempt.amount,
        productinfo=f'{attempt.invoice.number} {student.code}',
        firstname=student.name,
        email=student.email or f'{institute.slug}@centredesk.app',
        phone=student.phone or '9999999999',
        surl=return_url,
        furl=return_url,
    )
    return _private_portal_response(request, 'core/payu_redirect.html', {
        'title': 'Opening PayU Checkout',
        'action_url': action_url,
        'fields': fields,
        'amount': attempt.amount,
        'cancel_url': reverse('public_online_status', kwargs={'slug': slug, 'pk': student.pk, 'token': attempt.token}),
    })


@csrf_exempt
def public_payu_return(request, slug, pk, token):
    institute = get_object_or_404(Institute, slug=slug)
    student = _public_student(institute, pk)
    attempt = get_object_or_404(OnlinePaymentAttempt.objects.select_related('connection', 'invoice'), token=token, institute=institute, invoice__student=student, source='public')
    params = request.POST if request.method == 'POST' else request.GET
    cfg = decrypt_config(attempt.connection)
    if verify_payu_response_hash(cfg.get('merchant_key', ''), cfg.get('merchant_salt', ''), params):
        status_str = (params.get('status') or '').strip().lower()
        if status_str == 'success':
            try:
                payment = settle_online_attempt(attempt.connection, attempt, f"payu-ret:{params.get('mihpayid') or attempt.token.hex}"[:120])
                if payment:
                    messages.success(request, 'Online payment confirmed via PayU.')
            except ValidationError as err:
                messages.warning(request, '; '.join(err.messages))
        else:
            close_inactive_online_attempt(attempt.connection, attempt)
            messages.warning(request, 'PayU payment was not completed.')
    else:
        messages.error(request, 'Invalid PayU return signature.')
    return redirect('public_online_status', slug=slug, pk=student.pk, token=attempt.token)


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
        if payment: messages.success(request, 'Provider-confirmed test payment recorded.' if attempt.connection.test_mode else 'Online payment confirmed and recorded.')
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
    try:
        event = normalize_gateway_webhook_event(provider, connection, request.body, request.headers, is_platform=False)
        if event['outcome'] == 'ignored':
            return HttpResponse(status=200)
        attempt = None
        if event['provider_link_id']:
            attempt = OnlinePaymentAttempt.objects.filter(institute=connection.institute, connection=connection, provider_link_id=event['provider_link_id']).first()
        if not attempt and event['reference_id']:
            try:
                attempt = OnlinePaymentAttempt.objects.filter(institute=connection.institute, connection=connection, token=uuid.UUID(event['reference_id'])).first()
            except ValueError:
                attempt = None
        if not attempt:
            # Signature verified, but event belongs to a non-fee link (e.g. shared Razorpay account platform order)
            return HttpResponse(status=200)
        if event['outcome'] in ('cancelled', 'failed'):
            mark_webhook_attempt_closed(connection, attempt, status_value='failed', event_id=event['event_id'])
            return HttpResponse(status=200)
        if event['outcome'] == 'paid':
            if provider == 'razorpay':
                event_id = event['event_id'] or f"rzp:{event['payment_id'] or attempt.token.hex}"
                settle_online_attempt(connection, attempt, event_id[:120])
            else:
                event_id = (event['event_id'] or f"{provider}:{attempt.token.hex}")[:120]
                record_webhook_online_settlement(
                    connection,
                    attempt,
                    event_id=event_id,
                    payment_ref=event['payment_id'],
                    paid_amount_inr=event['amount_inr'],
                )
            return HttpResponse(status=200)
    except (ValidationError, AttributeError, TypeError, ValueError):
        return HttpResponse('Gateway event was not accepted.', status=400)
    return HttpResponse(status=200)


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
    return True


@never_cache
def public_fee_profile(request, slug, pk):
    institute = get_object_or_404(Institute, slug=slug)
    student = _public_student(institute, pk)
    if request.method == 'GET' and (request.GET.get('verify_online') or request.GET.get('razorpay_payment_id')):
        for ret_attempt in OnlinePaymentAttempt.objects.filter(institute=institute, invoice__student=student, status='pending', source='public').select_related('connection'):
            if ret_attempt.provider_link_id:
                try:
                    pay = settle_online_attempt(ret_attempt.connection, ret_attempt, f'ret:{ret_attempt.token.hex}')
                    if pay:
                        messages.success(request, f'Online payment confirmed via {ret_attempt.connection.get_provider_display()}.')
                        return redirect('public_fee_profile', slug=slug, pk=student.pk)
                except ValidationError:
                    pass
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
    invoices = list(Invoice.objects.filter(institute=institute, student=student).prefetch_related('payments').order_by('due_date', 'pk'))
    dues = classify_student_dues(invoices, today=institute_local_date(institute))
    outstanding = dues['total_outstanding']
    paid = dues['paid_total']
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
        'invoices': invoices, 'dues': dues, 'outstanding': outstanding, 'paid': paid,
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

