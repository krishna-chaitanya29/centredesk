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
from django.contrib.auth.views import LoginView, PasswordChangeView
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
from ..forms import InstituteForm, SignupForm, PersonForm, TeacherForm, BatchForm, BatchQuickPersonForm, EnrollmentForm, SessionForm, InvoiceForm, PaymentForm, BillingScheduleForm, BillingWaiverForm, GatewaySetupForm, OnlineAmountForm, MemberForm, PlanForm, AttendanceFilter, AttendanceHistoryFilter, AttendanceDisplayForm, PublicFeeSearchForm, PublicFeeVerifyForm, WhatsAppConnectionForm, WhatsAppConsentForm, AnnouncementDraftForm, WhatsAppCampaignForm, InstituteSettingsForm, EnquiryForm, EnquiryUpdateForm, StudentImportForm, WeeklyScheduleForm, AcademicYearForm, SessionRolloverForm, SubscriptionCheckoutForm, PlatformProvisionForm, PlatformSubscriptionForm, PlatformPasswordResetForm, PlatformPageForm, OfficialSiteConfigForm, PlatformAlertForm, PlatformPlanConfigForm, EmailOrUsernameAuthenticationForm
from ..access import tenant_view
from ..services import add_months, setup_admission_billing, save_record, sync_person_batches, sync_batch_students, apply_batch_fee_to_student, delete_empty_batch, record_payment, confirm_payment, reject_payment, refund_payment, collect_split_payment, collect_selected_invoices, collect_student_payment, waive_invoice, record_prebilling_waiver, generate_due_invoices, generate_all_due_invoices, generate_weekly_sessions, import_students_csv, convert_enquiry_to_student, rollover_academic_year, submit_subscription_order, approve_subscription_order, create_online_attempt, settle_online_attempt, close_inactive_online_attempt, cancel_online_attempt, provision_institute_for_owner, lock_writable, audit
from ..online_gateway import PROVIDER_SPECS, build_upi_uri, connection_usable_in_runtime, decrypt_config, encrypt_config, encrypt_secret, get_active_connection, is_connection_ready, verify_cashfree_webhook, verify_phonepe_webhook, verify_webhook, gateway_ready
from ..gateways import SandboxGateway
from ..whatsapp import click_to_chat, build_whatsapp_queue, send_official_whatsapp_message, PACING_PRESETS
from ..dues import build_invoice_reminder_text, build_standard_due_reminder_text, build_upcoming_installment_reminder_text, build_wa_link
from ..storage import read_person_photo


__all__ = ['POLICY_CONTENT', 'PlatformLoginView', 'RestrictedPasswordChangeView', 'ThrottledLoginView', '_MONTH_RE', '_client_ip', '_fee_reminder_url', '_fmt_inr', '_invoice_due_month_tags', '_person_has_photo_annotation', '_qr_svg_response', '_serve_person_photo']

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


_MONTH_RE = re.compile(r'\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)(?:\s+(20\d{2}))?\b', re.IGNORECASE)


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
    authentication_form = EmailOrUsernameAuthenticationForm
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


class RestrictedPasswordChangeView(PasswordChangeView):
    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not request.user.is_superuser:
            if not Membership.objects.filter(user=request.user, role='owner').exists():
                raise PermissionDenied('Only your centre owner/admin can set or reset your password.')
        return super().dispatch(request, *args, **kwargs)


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


def _fee_reminder_url(request, student, amount=None, label='pending fees', *, dues=None, invoice=None, kind='standard', today=None):
    if not student.phone:
        return None
    portal_url = request.build_absolute_uri(reverse('public_fee_profile', kwargs={'slug': request.tenant.slug, 'pk': student.pk}))
    if invoice is not None:
        msg = build_invoice_reminder_text(institute=request.tenant, invoice=invoice, portal_url=portal_url, today=today)
    elif dues is not None:
        if kind == 'upcoming':
            msg = build_upcoming_installment_reminder_text(institute=request.tenant, student=student, dues=dues, portal_url=portal_url)
        else:
            msg = build_standard_due_reminder_text(institute=request.tenant, student=student, dues=dues, portal_url=portal_url)
    else:
        if amount is None or amount <= 0:
            return None
        msg = f'Hello, fee reminder from {request.tenant.name}: ₹{amount:.2f} for {student.name} ({student.code}) — {label}. View & pay here: {portal_url}'
    return build_wa_link(student.phone, msg) or None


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

