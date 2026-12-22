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
from ..services import add_months, setup_admission_billing, save_record, sync_person_batches, sync_batch_students, apply_batch_fee_to_student, sync_batch_fee_to_enrolled_students, preview_selected_months_reconciliation, reconcile_selected_months_schedule, delete_empty_batch, record_payment, confirm_payment, reject_payment, refund_payment, collect_split_payment, SplitPaymentOnlineError, collect_selected_invoices, collect_student_payment, waive_invoice, record_prebilling_waiver, generate_due_invoices, generate_all_due_invoices, generate_weekly_sessions, import_students_csv, convert_enquiry_to_student, rollover_academic_year, submit_subscription_order, approve_subscription_order, create_online_attempt, settle_online_attempt, close_inactive_online_attempt, cancel_online_attempt, provision_institute_for_owner, lock_writable, audit
from ..online_gateway import PROVIDER_SPECS, build_payu_form_payload, build_upi_uri, connection_usable_in_runtime, decrypt_config, encrypt_config, encrypt_secret, get_active_connection, is_connection_ready, verify_cashfree_webhook, verify_payu_response_hash, verify_phonepe_webhook, verify_webhook, gateway_ready
from ..gateways import SandboxGateway
from ..whatsapp import click_to_chat, build_whatsapp_queue, send_official_whatsapp_message, PACING_PRESETS
from ..dues import build_standard_due_reminder_text, build_upcoming_installment_reminder_text, build_wa_link, classify_student_dues, institute_local_date, summarize_invoices
from ..storage import read_person_photo


from .common import *

__all__ = ['_fees_impl', '_student_fees_impl', 'batch_fees', 'cancel_office_online', 'confirm_payment_view', 'export_ledger', 'fees', 'fees_approvals', 'fees_batches', 'fees_collect', 'fees_controls', 'fees_due', 'fees_ledger', 'finance_student_photo', 'gateway_settings', 'invoice', 'office_online_qr', 'office_online_status', 'office_payu_redirect', 'office_payu_return', 'office_upi_qr', 'payment_qr', 'payment_share', 'receipt', 'refund_payment_view', 'reject_payment_view', 'sandbox_payment', 'start_office_online', 'student_fee_plan', 'student_fees', 'toggle_admin_confirmation', 'verify_office_online']

@tenant_view('finance')
def fees(request):
    return _fees_impl(request, 'core/fees.html', 'Fees & payments')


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
    all_invoices = list(Invoice.objects.filter(institute=request.tenant).select_related('student', 'batch', 'waived_by').defer('student__photo_jpeg').prefetch_related('payments'))
    overall_summary = summarize_invoices(all_invoices)
    total_billed = overall_summary['gross_billed']
    total_waived = overall_summary['waived_amount']
    total_net_billed = overall_summary['net_collectible']
    total_collected = overall_summary['collected']
    total_pending = overall_summary['pending']
    overall_collection_pct = overall_summary['collection_pct']
    overdue_invoices = [i for i in all_invoices if i.state == 'Overdue']
    overdue_amount = sum((i.balance for i in overdue_invoices), Decimal('0'))
    cash_collected = sum((p.amount for i in all_invoices for p in i.payments.all() if p.status == 'confirmed' and p.method == 'cash'), Decimal('0'))
    online_collected = sum((p.amount for i in all_invoices for p in i.payments.all() if p.status == 'confirmed' and p.method in ('gateway_live', 'gateway_test', 'sandbox')), Decimal('0'))
    other_collected = total_collected - cash_collected - online_collected

    today = institute_local_date(request.tenant)
    today_year = today.year
    invoices_by_student = {}
    student_objs = {}
    for inv in all_invoices:
        invoices_by_student.setdefault(inv.student_id, []).append(inv)
        student_objs[inv.student_id] = inv.student
    dues_by_student = {
        sid: classify_student_dues(invs, today=today)
        for sid, invs in invoices_by_student.items()
    }
    payable_now_total = sum((d['payable_now_amount'] for d in dues_by_student.values()), Decimal('0'))
    due_today_total = sum((d['due_today_amount'] for d in dues_by_student.values()), Decimal('0'))
    upcoming_total = sum((d['upcoming_amount'] for d in dues_by_student.values()), Decimal('0'))
    due_now_student_count = sum(1 for d in dues_by_student.values() if d['payable_now_amount'] > 0)
    upcoming_student_count = sum(1 for d in dues_by_student.values() if d['upcoming_amount'] > 0)

    batch_overview = []
    batches_list = list(
        Batch.objects.filter(institute=request.tenant)
        .select_related('teacher').defer('teacher__photo_jpeg')
        .prefetch_related('fee_installments', Prefetch('enrollments', queryset=Enrollment.objects.select_related('student').defer('student__photo_jpeg')))
    )
    batch_student_ids = {}
    student_batch_names = {}
    for batch in batches_list:
        s_ids = [e.student_id for e in batch.enrollments.all()]
        s_set = set(s_ids)
        for sid in s_ids:
            student_batch_names.setdefault(sid, []).append(batch.name)
        batch_student_ids[str(batch.pk)] = s_set
        batch_invs = [inv for inv in all_invoices if inv.batch_id == batch.pk]
        b_sum = summarize_invoices(batch_invs)
        billed = b_sum['gross_billed']
        waived = b_sum['waived_amount']
        net_billed = b_sum['net_collectible']
        collected = b_sum['collected']
        pending = b_sum['pending']
        per_st_b = {}
        for inv in batch_invs:
            e = per_st_b.setdefault(inv.student_id, {'invs': []})
            e['invs'].append(inv)
        pending_students = sum(1 for sid in s_ids if any(i.balance > 0 for i in per_st_b.get(sid, {}).get('invs', [])))
        paid_students = sum(1 for sid in s_ids if per_st_b.get(sid, {}).get('invs') and all(i.balance == 0 for i in per_st_b[sid]['invs']))
        pct = b_sum['collection_pct']
        batch_overview.append({
            'batch': batch,
            'enrolled_count': len(s_ids),
            'paid_students': paid_students,
            'pending_students': pending_students,
            'billed': billed,
            'waived': waived,
            'net_billed': net_billed,
            'collected': collected,
            'pending': pending,
            'collection_pct': pct,
        })
    unassigned_invs = [inv for inv in all_invoices if inv.batch_id is None]
    unassigned_summary = summarize_invoices(unassigned_invs)
    unassigned_summary['count'] = len(unassigned_invs)

    pending_confirmations = list(Payment.objects.filter(institute=request.tenant, status='pending_confirmation').select_related('invoice__student', 'recorded_by').order_by('-created_at'))
    pending_conf_total = sum((p.amount for p in pending_confirmations), Decimal('0'))

    all_due = [i for i in all_invoices if i.balance > 0]
    due_total_count = len(all_due)
    due_invoices = sorted(all_due, key=lambda i: (0 if i.state == 'Overdue' else 1, i.due_date, i.pk))[:25]
    portal_base = request.build_absolute_uri('/').rstrip('/')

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
        payment_times = [p.created_at for p in inv.payments.all() if p.status != 'rejected']
        inv.last_payment_at = max(payment_times) if payment_times else None
        inv.activity_at = max([inv.created_at] + payment_times)
        if inv.balance > 0:
            plist = student_pending_months.setdefault(inv.student_id, [])
            for tag in inv.due_month_tags:
                if tag not in plist:
                    plist.append(tag)

    for inv in due_invoices:
        inv.whatsapp_url = _fee_reminder_url(request, inv.student, invoice=inv, today=today) or ''

    # Group due bills by student using unified dues classification (never conflate future installments with payable now)
    student_due_queue = []
    for sid, dues in dues_by_student.items():
        if dues['total_outstanding'] <= 0:
            continue
        student_obj = student_objs[sid]
        months = []
        for inv in dues['unpaid_invoices']:
            for tag in _invoice_due_month_tags(inv, today_year):
                if tag not in months:
                    months.append(tag)
        pay_url = f'{portal_base}/pay/{request.tenant.slug}/student/{student_obj.pk}/'
        std_msg = build_standard_due_reminder_text(
            institute=request.tenant, student=student_obj, dues=dues, portal_url=pay_url,
        )
        upc_msg = build_upcoming_installment_reminder_text(
            institute=request.tenant, student=student_obj, dues=dues, portal_url=pay_url,
        )
        student_due_queue.append({
            'student': student_obj,
            'dues': dues,
            'batch_names': student_batch_names.get(sid, []),
            'months': months,
            'months_preview': months[:3],
            'extra_months': max(0, len(months) - 3),
            'bill_count': dues['unpaid_count'],
            'pending_total': dues['total_outstanding'],
            'pending_display': _fmt_inr(dues['total_outstanding']),
            'available_total': dues['available_total_outstanding'],
            'available_payable_now': dues['available_payable_now'],
            'pending_confirmation_amount': dues['pending_confirmation_amount'],
            'overdue_amount': dues['overdue_amount'],
            'overdue_display': _fmt_inr(dues['overdue_amount']),
            'due_today_amount': dues['due_today_amount'],
            'due_today_display': _fmt_inr(dues['due_today_amount']),
            'upcoming_amount': dues['upcoming_amount'],
            'upcoming_display': _fmt_inr(dues['upcoming_amount']),
            'payable_now_amount': dues['payable_now_amount'],
            'payable_now_display': _fmt_inr(dues['payable_now_amount']),
            'overdue_count': dues['overdue_count'],
            'due_today_count': dues['due_today_count'],
            'upcoming_count': dues['upcoming_count'],
            'earliest_due': dues['earliest_unpaid_due_date'],
            'earliest_payable_due': dues['earliest_payable_due_date'],
            'earliest_overdue_due': dues['earliest_overdue_due_date'],
            'next_installment_date': dues['next_installment_date'],
            'next_installment_amount': dues['next_installment_amount'],
            'next_installment_display': _fmt_inr(dues['next_installment_amount']),
            'next_unpaid_id': dues['next_collectible_id'],
            'next_unpaid_number': dues['next_collectible_number'],
            'whatsapp_url': build_wa_link(student_obj.phone, std_msg),
            'upcoming_whatsapp_url': build_wa_link(student_obj.phone, upc_msg),
        })
    student_due_queue = sorted(
        student_due_queue,
        key=lambda e: (
            0 if e['overdue_count'] else (1 if e['due_today_count'] else 2),
            e['earliest_payable_due'] or e['next_installment_date'] or today,
            e['student'].name,
        ),
    )[:30]

    state = request.GET.get('state', '')
    batch_id = request.GET.get('batch', '')
    q = request.GET.get('q', '').strip().lower()
    show_ledger = True
    invoices = []
    ledger_page = None
    if show_ledger:
        invoices = sorted(all_invoices, key=lambda i: (i.activity_at, i.pk), reverse=True)
        if q: invoices = [i for i in invoices if q in i.student.name.lower() or q in i.number.lower() or q in i.student.code.lower()]
        if state == 'Part paid':
            invoices = [i for i in invoices if not i.waived and i.paid > 0 and i.balance > 0]
        elif state:
            invoices = [i for i in invoices if i.state == state]
        if batch_id == 'unassigned':
            invoices = [i for i in invoices if i.batch_id is None]
        elif batch_id in batch_student_ids:
            allowed_students = batch_student_ids[batch_id]
            b_pk = int(batch_id)
            invoices = [i for i in invoices if i.batch_id == b_pk or (i.batch_id is None and i.student_id in allowed_students)]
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
            dues = dues_by_student.get(person.pk) or classify_student_dues([], today=today)
            person.dues = dues
            person.fee_billed = dues['billed_total']
            person.fee_paid = dues['paid_total']
            person.fee_pending = dues['total_outstanding']
            person.fee_available = dues['available_total_outstanding']
            person.fee_overdue = dues['overdue_amount']
            person.fee_due_today = dues['due_today_amount']
            person.fee_upcoming = dues['upcoming_amount']
            person.fee_payable_now = dues['payable_now_amount']
            person.fee_available_payable_now = dues['available_payable_now']
            person.next_installment_date = dues['next_installment_date']
            person.next_installment_amount = dues['next_installment_amount']
            person.next_unpaid_id = dues['next_collectible_id']
            person.next_unpaid_number = dues['next_collectible_number']
            person.pending_months = student_pending_months.get(person.pk, [])[:3]
            pay_url = f'{portal_base}/pay/{request.tenant.slug}/student/{person.pk}/'
            person.whatsapp_url = build_wa_link(
                person.phone,
                build_standard_due_reminder_text(institute=request.tenant, student=person, dues=dues, portal_url=pay_url),
            )
            person.upcoming_whatsapp_url = build_wa_link(
                person.phone,
                build_upcoming_installment_reminder_text(institute=request.tenant, student=person, dues=dues, portal_url=pay_url),
            )
            if dues['billed_total'] == 0:
                person.fee_status = 'No bills'
            elif dues['total_outstanding'] == 0:
                person.fee_status = 'Paid'
            elif dues['overdue_amount'] > 0:
                person.fee_status = 'Overdue'
            elif dues['due_today_amount'] > 0:
                person.fee_status = 'Due today'
            else:
                person.fee_status = 'Upcoming'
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
        'total_billed': total_billed, 'total_waived': total_waived, 'total_net_billed': total_net_billed,
        'total_collected': total_collected, 'total_pending': total_pending, 'overall_collection_pct': overall_collection_pct,
        'total_collected_display': _fmt_inr(total_collected), 'total_pending_display': _fmt_inr(total_pending),
        'unassigned_summary': unassigned_summary,
        'payable_now_total': payable_now_total, 'payable_now_display': _fmt_inr(payable_now_total),
        'due_today_total': due_today_total, 'due_today_display': _fmt_inr(due_today_total),
        'upcoming_total': upcoming_total, 'upcoming_display': _fmt_inr(upcoming_total),
        'due_now_student_count': due_now_student_count, 'upcoming_student_count': upcoming_student_count,
        'overdue_count': len(overdue_invoices), 'overdue_amount': overdue_amount, 'overdue_amount_display': _fmt_inr(overdue_amount),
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
    batch = get_object_or_404(Batch.objects.select_related('teacher').prefetch_related('fee_installments'), pk=pk, institute=request.tenant)
    if request.method == 'POST' and request.POST.get('action') == 'sync_batch_fees':
        if batch.fee_cycle == 'none':
            messages.error(request, 'Configure a monthly or selected-months fee schedule on this batch first.')
        else:
            try:
                updated_cnt = sync_batch_fee_to_enrolled_students(batch, request.tenant, request.user, generate_now=True)
                messages.success(request, f'Applied batch fee schedule and generated invoices for {updated_cnt} student(s).')
            except ValidationError as err:
                messages.error(request, '; '.join(err.messages))
        return redirect('batch_fees', slug=request.tenant.slug, pk=batch.pk)
    enrollments = list(Enrollment.objects.filter(institute=request.tenant, batch=batch).select_related('student').defer('student__photo_jpeg').order_by('student__name'))
    student_ids = [e.student_id for e in enrollments]
    schedules = {}
    if student_ids:
        for s in (
            BillingSchedule.objects.filter(institute=request.tenant, student_id__in=student_ids)
            .filter(Q(batch=batch) | Q(batch__isnull=True))
            .order_by(Case(When(batch=batch, then=0), default=1), 'pk')
        ):
            if s.student_id not in schedules:
                schedules[s.student_id] = s
    invoices = list(
        Invoice.objects.filter(institute=request.tenant, batch=batch)
        .select_related('student', 'batch').defer('student__photo_jpeg').prefetch_related('payments')
    )
    general_invoices = (
        list(
            Invoice.objects.filter(institute=request.tenant, student_id__in=student_ids, batch__isnull=True)
            .select_related('student').defer('student__photo_jpeg').prefetch_related('payments')
        )
        if student_ids else []
    )
    by_student = {}
    for inv in invoices:
        by_student.setdefault(inv.student_id, []).append(inv)
    student_rows = []
    for e in enrollments:
        s = e.student
        s_invs = by_student.get(s.pk, [])
        s_sum = summarize_invoices(s_invs)
        billed = s_sum['gross_billed']
        waived_amt = s_sum['waived_amount']
        paid = s_sum['collected']
        pending = s_sum['pending']
        pending_conf = sum((i.pending_confirmation_amount for i in s_invs if not i.waived), Decimal('0'))
        overdue_cnt = sum(1 for i in s_invs if i.state == 'Overdue')
        if not s_invs:
            status = 'No bills'
        elif s_sum['net_collectible'] == 0 and pending == 0 and any(i.waived for i in s_invs):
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
        next_unpaid = next((i for i in reversed(s_invs) if i.available_balance > 0), None)
        student_rows.append({
            'student': s,
            'schedule': schedules.get(s.pk),
            'billed': billed, 'waived': waived_amt, 'paid': paid, 'pending': pending,
            'pending_conf': pending_conf, 'status': status,
            'invoice_count': len(s_invs), 'next_unpaid': next_unpaid,
        })
    batch_sum = summarize_invoices(invoices)
    batch_gross_billed = batch_sum['gross_billed']
    batch_waived = batch_sum['waived_amount']
    batch_net_billed = batch_sum['net_collectible']
    batch_billed = batch_net_billed
    batch_collected = batch_sum['collected']
    batch_pending = batch_sum['pending']
    collection_pct = batch_sum['collection_pct']
    return render(request, 'core/batch_fees.html', {
        'title': f'Fees · {batch.name}',
        'batch': batch,
        'batch_installments': list(batch.fee_installments.all()),
        'student_rows': student_rows,
        'invoices': invoices,
        'general_invoices': general_invoices,
        'batch_gross_billed': batch_gross_billed,
        'batch_billed': batch_billed,
        'batch_waived': batch_waived,
        'batch_net_billed': batch_net_billed,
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


@tenant_view('finance')
def student_fees(request, pk):
    return _student_fees_impl(request, pk, 'core/student_fees.html', is_plan_page=False)


@tenant_view('finance')
def student_fee_plan(request, pk):
    return _student_fees_impl(request, pk, 'core/student_fee_plan.html', is_plan_page=True)


def _student_fees_impl(request, pk, template_name, *, is_plan_page=False):
    student = get_object_or_404(Person, pk=pk, institute=request.tenant, kind='student')
    schedules = list(BillingSchedule.objects.filter(institute=request.tenant, student=student).select_related('batch').order_by('-active', 'batch__name', 'pk'))
    req_sched_id = request.GET.get('schedule') or request.POST.get('schedule_id') or ''
    if req_sched_id and str(req_sched_id).isdigit():
        schedule = next((s for s in schedules if s.pk == int(req_sched_id)), schedules[0] if schedules else None)
    else:
        schedule = schedules[0] if schedules else None
    action = request.POST.get('action') if request.method == 'POST' else None
    student_batches = list(Batch.objects.filter(institute=request.tenant, enrollments__student=student).distinct().order_by('name'))
    default_due_day = (schedule.batch.due_day if schedule and schedule.batch else (student_batches[0].due_day if student_batches else 1))
    first_month = student.joined_on.replace(day=1)
    if default_due_day < student.joined_on.day:
        first_month = add_months(first_month, 1)
    form = BillingScheduleForm(request.POST if action in ('save_schedule', 'preview_schedule') else None, instance=schedule, initial=None if schedule else {'amount': student.standard_fee, 'starts_on': first_month, 'due_day': default_due_day})
    waiver = BillingWaiver.objects.filter(institute=request.tenant, schedule=schedule).first() if schedule else None
    waiver_form = BillingWaiverForm(request.POST if action == 'record_waiver' else None, prefix='waiver', initial={'starts_on': student.joined_on, 'ends_on': schedule.starts_on - timedelta(days=1) if schedule else None})
    plan_preview = None
    if request.method == 'POST':
        if action == 'preview_schedule' and form.is_valid():
            mode = form.cleaned_data.get('schedule_mode') or 'recurring'
            if mode == 'selected_months':
                plan_preview = preview_selected_months_reconciliation(
                    request.tenant, schedule, form.cleaned_data.get('parsed_selected_months', []),
                )
        elif action == 'save_schedule' and form.is_valid():
            try:
                with transaction.atomic():
                    lock_writable(request.tenant)
                    mode = form.cleaned_data.get('schedule_mode') or 'recurring'
                    if schedule and mode != 'selected_months':
                        original = BillingSchedule.objects.select_for_update().get(pk=schedule.pk, institute=request.tenant)
                        if (original.invoices.exists() or waiver) and original.schedule_mode != 'selected_months' and (form.cleaned_data['starts_on'] != original.starts_on or form.cleaned_data['interval_months'] != original.interval_months):
                            raise ValidationError('The first billing month and interval are locked after bills or a waiver are recorded. Adjust the fee amount for future periods.')
                    obj = form.save(commit=False)
                    obj.institute, obj.student = request.tenant, student
                    obj.schedule_mode = mode
                    new_plan = []
                    if mode == 'selected_months':
                        new_plan = form.cleaned_data.get('parsed_selected_months', [])
                        obj.selected_months_plan = new_plan
                        obj.amount = form.cleaned_data['amount']
                        obj.interval_months = 1
                        obj.starts_on = form.cleaned_data['starts_on']
                    else:
                        obj.selected_months_plan = []
                    if not (request.POST.get('due_day') or '').strip() and not schedule:
                        obj.due_day = default_due_day
                    obj.full_clean()
                    obj.save()
                    audit(request.tenant, request.user, 'billing schedule saved', obj)
                    diff = None
                    if mode == 'selected_months':
                        reconcile_removed = request.POST.get('reconcile_removed', '1') != '0'
                        diff = reconcile_selected_months_schedule(
                            request.tenant, request.user, obj, new_plan,
                            reconcile_removed=reconcile_removed,
                        )
                    created_now = 0
                    if (form.cleaned_data.get('generate_current_month') or mode == 'selected_months') and obj.active:
                        created_now = generate_due_invoices(request.tenant, request.user, obj.pk)
                parts = []
                if created_now:
                    parts.append(f'{created_now} new bill(s) generated')
                if diff and diff['removed_reconcilable'] and request.POST.get('reconcile_removed', '1') != '0':
                    parts.append(f"{len(diff['removed_reconcilable'])} untouched old bill(s) reconciled")
                if diff and diff['updated_untouched']:
                    parts.append(f"{len(diff['updated_untouched'])} untouched bill(s) updated")
                if diff and diff['removed_preserved']:
                    parts.append(f"{len(diff['removed_preserved'])} paid/active bill(s) preserved")
                if parts:
                    messages.success(request, f'Billing schedule saved ({"; ".join(parts)}).')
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
    invoices = list(Invoice.objects.filter(institute=request.tenant, student=student).select_related('batch').prefetch_related('payments').order_by('due_date', 'pk'))
    batches = list(Batch.objects.filter(institute=request.tenant, enrollments__student=student).distinct().order_by('name'))
    today = institute_local_date(request.tenant)
    dues = classify_student_dues(invoices, today=today)
    outstanding = dues['total_outstanding']
    collectible_invoices = dues['collectible_invoices']
    available_total = dues['available_total_outstanding']
    default_collect_amount = dues['available_payable_now'] if dues['available_payable_now'] > 0 else available_total
    is_owner = request.membership.role == 'owner'
    require_admin_conf = request.tenant.require_admin_payment_confirmation and not is_owner
    return render(request, template_name, {
        'title': f'Fee plan · {student.name}' if is_plan_page else f'Fees for {student.name}',
        'student': student, 'schedule': schedule, 'schedules': schedules, 'waiver': waiver, 'plan_preview': plan_preview,
        'waiver_form': waiver_form, 'batches': batches, 'form': form, 'invoices': invoices,
        'collectible_invoices': collectible_invoices,
        'offline_methods': [('cash', 'Cash'), ('upi', 'UPI · manually verified'), ('bank', 'Bank transfer'), ('cheque', 'Cheque · cleared')],
        'collect_key': uuid.uuid4(),
        'is_owner': is_owner, 'require_admin_conf': require_admin_conf,
        'dues': dues,
        'outstanding': outstanding, 'available_total': available_total, 'default_collect_amount': default_collect_amount,
        'paid': dues['paid_total'],
        'whatsapp_reminder_url': _fee_reminder_url(request, student, dues=dues, kind='standard', today=today),
        'upcoming_whatsapp_url': _fee_reminder_url(request, student, dues=dues, kind='upcoming', today=today),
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
    form = GatewaySetupForm(
        request.POST if (request.method == 'POST' and provider == 'razorpay') else None,
        has_existing=bool(connection and provider == 'razorpay' and connection.encrypted_key_secret and connection.encrypted_webhook_secret),
        initial={'key_id': connection.key_id if connection else '', 'enabled': connection.enabled if connection else False},
    )
    if request.method == 'POST':
        try:
            with transaction.atomic():
                lock_writable(request.tenant)
                if connection and OnlinePaymentAttempt.objects.filter(connection=connection, status__in=['creating', 'pending', 'reconcile']).exists():
                    raise ValidationError('Resolve pending online payments before changing gateway credentials.')
                if provider == 'razorpay':
                    if form.is_valid():
                        connection = connection or PaymentGatewayConnection(institute=request.tenant, provider='razorpay')
                        key_id = form.cleaned_data['key_id']
                        connection.key_id = key_id
                        if form.cleaned_data['key_secret']:
                            connection.encrypted_key_secret = encrypt_secret(form.cleaned_data['key_secret'])
                        if form.cleaned_data['webhook_secret']:
                            connection.encrypted_webhook_secret = encrypt_secret(form.cleaned_data['webhook_secret'])
                        connection.enabled = form.cleaned_data['enabled']
                        if key_id.startswith('rzp_live_'):
                            connection.test_mode = False
                        elif key_id.startswith('rzp_test_'):
                            connection.test_mode = True
                        elif 'test_mode_present' in request.POST:
                            connection.test_mode = request.POST.get('test_mode') == 'on'
                        else:
                            connection.test_mode = request.POST.get('test_mode', 'on') == 'on'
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
            'test_mode': bool(c and c.test_mode),
            'ready': is_connection_ready(c), 'active_tab': key == provider,
        })
    portal_url = request.build_absolute_uri(reverse('payment_portal', kwargs={'slug': request.tenant.slug}))
    webhook_url = None
    webhook_preview_url = None
    if spec['supports_webhook']:
        if connection:
            if provider == 'razorpay':
                webhook_url = request.build_absolute_uri(reverse('razorpay_webhook', kwargs={'slug': request.tenant.slug, 'token': connection.webhook_token}))
            else:
                webhook_url = request.build_absolute_uri(reverse('gateway_webhook', kwargs={'provider': provider, 'slug': request.tenant.slug, 'token': connection.webhook_token}))
        else:
            prefix = f"/webhooks/razorpay/{request.tenant.slug}/" if provider == 'razorpay' else f"/webhooks/gateway/{provider}/{request.tenant.slug}/"
            webhook_preview_url = request.build_absolute_uri(prefix) + '<unique-token>/'
    field_values = [{**f, 'value': '' if f['secret'] else existing_cfg.get(f['name'], ''), 'has_secret': bool(existing_cfg.get(f['name']))} for f in spec['fields']]
    return render(request, 'core/gateway_settings.html', {
        'title': 'Payment gateway setup', 'form': form, 'connection': connection,
        'provider': provider, 'spec': spec, 'provider_cards': provider_cards, 'field_values': field_values,
        'portal_url': portal_url, 'webhook_url': webhook_url, 'webhook_preview_url': webhook_preview_url,
        'encryption_ready': bool(os.environ.get('GATEWAY_ENCRYPTION_KEY')),
        'gateway_ready': is_connection_ready(connection),
        'back_url': reverse('fees', kwargs={'slug': request.tenant.slug}),
        'back_label': 'Back to fees',
    })


@require_POST
@tenant_view('finance')
def start_office_online(request, pk):
    invoice = get_object_or_404(Invoice, pk=pk, institute=request.tenant)
    form = OnlineAmountForm(request.POST)
    if form.is_valid():
        try:
            conn = get_active_connection(request.tenant)
            callback_url = ''
            if conn:
                callback_url = request.build_absolute_uri(
                    reverse('razorpay_webhook', kwargs={'slug': request.tenant.slug, 'token': conn.webhook_token})
                    if conn.provider == 'razorpay'
                    else reverse('gateway_webhook', kwargs={'provider': conn.provider, 'slug': request.tenant.slug, 'token': conn.webhook_token})
                )
            base_inv_url = request.build_absolute_uri(reverse('invoice', kwargs={'slug': request.tenant.slug, 'pk': invoice.pk}))
            return_url = f'{base_inv_url}?verify_online=1'
            attempt = create_online_attempt(request.tenant, request.user, invoice.pk, form.cleaned_data['amount'], 'office', return_url=return_url, callback_url=callback_url)
            if attempt.connection.provider == 'payu':
                attempt.checkout_url = request.build_absolute_uri(reverse('office_payu_redirect', kwargs={'slug': request.tenant.slug, 'token': attempt.token}))
                attempt.save(update_fields=['checkout_url'])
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
        messages.warning(request, f'No {attempt.connection.get_provider_display()} payment link was recorded for this attempt. Cancel it to unlock the invoice.')
        return redirect('office_online_status', slug=request.tenant.slug, token=token)
    try:
        payment = settle_online_attempt(attempt.connection, attempt, f'manual:{attempt.token.hex}')
        if payment: messages.success(request, 'Provider-confirmed test payment recorded.' if attempt.connection.test_mode else 'Online payment confirmed and recorded.')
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


@tenant_view('finance')
def office_payu_redirect(request, token):
    attempt = get_object_or_404(OnlinePaymentAttempt.objects.select_related('connection', 'invoice__student'), token=token, institute=request.tenant)
    if attempt.connection.provider != 'payu':
        return redirect('office_online_status', slug=request.tenant.slug, token=attempt.token)
    cfg = decrypt_config(attempt.connection)
    return_url = request.build_absolute_uri(reverse('office_payu_return', kwargs={'slug': request.tenant.slug, 'token': attempt.token}))
    action_url, fields = build_payu_form_payload(
        key=cfg.get('merchant_key', ''),
        salt=cfg.get('merchant_salt', ''),
        test_mode=attempt.connection.test_mode,
        txnid=attempt.provider_link_id or attempt.token.hex,
        amount_inr=attempt.amount,
        productinfo=f'{attempt.invoice.number} {attempt.invoice.student.code}',
        firstname=attempt.invoice.student.name,
        email=attempt.invoice.student.email or f'{request.tenant.slug}@centredesk.app',
        phone=attempt.invoice.student.phone or '9999999999',
        surl=return_url,
        furl=return_url,
    )
    return render(request, 'core/payu_redirect.html', {
        'title': 'Opening PayU Checkout',
        'action_url': action_url,
        'fields': fields,
        'amount': attempt.amount,
        'cancel_url': reverse('office_online_status', kwargs={'slug': request.tenant.slug, 'token': attempt.token}),
    })


@csrf_exempt
def office_payu_return(request, slug, token):
    institute = get_object_or_404(Institute, slug=slug)
    attempt = get_object_or_404(OnlinePaymentAttempt.objects.select_related('connection', 'invoice'), token=token, institute=institute)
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
    return redirect('office_online_status', slug=institute.slug, token=attempt.token)


@tenant_view('finance')
def office_upi_qr(request, pk):
    inv = get_object_or_404(Invoice, pk=pk, institute=request.tenant)
    conn = get_active_connection(request.tenant)
    if not conn or conn.provider != 'upi_direct' or not is_connection_ready(conn) or inv.balance <= 0:
        raise Http404
    uri = build_upi_uri(conn, inv.balance, f'{inv.number} {inv.student.code}')
    return _qr_svg_response(uri, box_size=6, border=2)


@tenant_view('finance')
def payment_share(request):
    url = request.build_absolute_uri(reverse('payment_portal', kwargs={'slug': request.tenant.slug}))
    return render(request, 'core/payment_share.html', {
        'title': 'Share payment link',
        'portal_url': url,
        'back_url': reverse('fees', kwargs={'slug': request.tenant.slug}),
        'back_label': 'Back to fees',
    })


@tenant_view('finance')
def payment_qr(request):
    url = request.build_absolute_uri(reverse('payment_portal', kwargs={'slug': request.tenant.slug}))
    return _qr_svg_response(url, box_size=8, border=4, filename='centre-payment-qr.svg')


@tenant_view('finance')
def invoice(request, pk):
    obj = get_object_or_404(Invoice.objects.select_related('student', 'waived_by').prefetch_related('payments__recorded_by', 'payments__confirmed_by'), pk=pk, institute=request.tenant)
    if request.method == 'GET' and (request.GET.get('verify_online') or request.GET.get('razorpay_payment_id')):
        ret_attempt = OnlinePaymentAttempt.objects.filter(institute=request.tenant, invoice=obj, status='pending').select_related('connection').first()
        if ret_attempt and ret_attempt.provider_link_id:
            try:
                pay = settle_online_attempt(ret_attempt.connection, ret_attempt, f'ret:{ret_attempt.token.hex}')
                if pay:
                    messages.success(request, f'Online payment confirmed via {ret_attempt.connection.get_provider_display()}.')
                    return redirect('invoice', slug=request.tenant.slug, pk=obj.pk)
            except ValidationError:
                pass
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
        except SplitPaymentOnlineError as split_err:
            if split_err.payment:
                messages.success(request, f'Offline portion ₹{split_err.payment.amount:.2f} ({split_err.payment.number}) was recorded.')
            messages.warning(request, f'Online portion ₹{split_err.attempt.amount:.2f} could not start ({" ".join(split_err.messages)}). Retry or cancel only the online checkout below.')
            return redirect('invoice', slug=request.tenant.slug, pk=obj.pk)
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
        'whatsapp_reminder_url': _fee_reminder_url(request, obj.student, invoice=obj),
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

