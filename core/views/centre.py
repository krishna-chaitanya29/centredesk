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
from ..access import tenant_view, PERMISSIONS, ASSIGNABLE_PERMISSIONS, ASSIGNABLE_KEYS
from ..services import add_months, setup_admission_billing, save_record, sync_person_batches, sync_batch_students, apply_batch_fee_to_student, delete_empty_batch, record_payment, confirm_payment, reject_payment, refund_payment, collect_split_payment, collect_selected_invoices, collect_student_payment, waive_invoice, record_prebilling_waiver, generate_due_invoices, generate_all_due_invoices, generate_weekly_sessions, import_students_csv, convert_enquiry_to_student, rollover_academic_year, submit_subscription_order, approve_subscription_order, create_online_attempt, settle_online_attempt, close_inactive_online_attempt, cancel_online_attempt, provision_institute_for_owner, lock_writable, audit
from ..online_gateway import PROVIDER_SPECS, build_payu_form_payload, build_upi_uri, connection_usable_in_runtime, decrypt_config, decrypt_secret, encrypt_config, encrypt_secret, get_active_connection, is_connection_ready, verify_cashfree_webhook, verify_phonepe_webhook, verify_webhook, gateway_ready
from ..gateways import SandboxGateway
from ..whatsapp import click_to_chat, build_whatsapp_queue, send_official_whatsapp_message, PACING_PRESETS
from ..storage import read_person_photo


from .common import *

__all__ = ['_export_table_response', 'academic_years', 'audit_log', 'centre_home', 'centre_root', 'dashboard', 'institute_settings', 'reports_view', 'reset_team_password', 'revoke_member', 'subscription', 'subscription_payu_redirect', 'subscription_payu_return', 'subscription_upi_qr', 'team', 'update_member']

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
        {'done': teachers_count > 0, 'label': 'Add teaching staff', 'url': reverse('add', kwargs={'slug': t.slug, 'kind': 'teacher'})},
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


def _team_cred_item(request, tenant, name, user, role_label, raw_password, phone=''):
    login_url = request.build_absolute_uri(reverse('login'))
    share_text = (
        f'Your CentreDesk login for {tenant.name}:\n'
        f'Login link: {login_url}\n'
        f'Email or username: {user.email or user.username} (or @{user.username})\n'
        f'Password: {raw_password}\n'
        f'Role: {role_label}'
    )
    wa_url = ''
    if phone:
        try:
            wa_url = click_to_chat(phone, share_text)
        except ValidationError:
            wa_url = ''
    return {
        'name': name,
        'username': user.username,
        'email': user.email or '',
        'password': raw_password,
        'role_label': role_label,
        'login_url': login_url,
        'share_text': share_text,
        'wa_url': wa_url,
    }


@tenant_view('team')
def team(request):
    from django.contrib.auth import get_user_model
    from django.core.validators import validate_email as django_validate_email
    UserModel = get_user_model()
    post_action = request.POST.get('action', 'create_single') if request.method == 'POST' else ''
    form = MemberForm(request.POST if post_action == 'create_single' else None, tenant=request.tenant)

    if request.method == 'POST' and post_action == 'bulk_create':
        selected_ids = request.POST.getlist('bulk_person_ids')
        shared_pw = (request.POST.get('bulk_shared_password') or '').strip()
        auto_pw = request.POST.get('bulk_auto_password') == '1'
        valid_non_owner = {r for r, _ in Membership.ROLES if r != 'owner'}
        if not selected_ids:
            messages.error(request, 'Select at least one teacher or staff member to create logins.')
            return redirect(f"{reverse('team', kwargs={'slug': request.tenant.slug})}?tab=bulk")
        created_creds = []
        try:
            with transaction.atomic():
                lock_writable(request.tenant)
                people_map = {
                    str(p.pk): p
                    for p in Person.objects.filter(institute=request.tenant, pk__in=selected_ids, kind__in=('teacher', 'staff'), active=True)
                }
                if len(people_map) != len(set(selected_ids)):
                    raise ValidationError('One or more selected staff members could not be found in this institute.')
                for pid in selected_ids:
                    person = people_map[str(pid)]
                    if Membership.objects.filter(institute=request.tenant, person=person).exists():
                        raise ValidationError(f'{person.name} already has a workspace login.')
                    role = (request.POST.get(f'bulk_role_{pid}') or 'teacher').strip()
                    if role not in valid_non_owner:
                        role = 'teacher'
                    email = (request.POST.get(f'bulk_email_{pid}') or person.email or '').strip()
                    if not email:
                        raise ValidationError(f'Enter an email address for {person.name}.')
                    django_validate_email(email)
                    raw_uname = (request.POST.get(f'bulk_username_{pid}') or '').strip()
                    if not raw_uname:
                        raw_uname = (re.sub(r'[^a-z0-9]+', '', person.name.lower())[:12] or 'staff') + re.sub(r'[^a-z0-9]+', '', person.code.lower())
                    if UserModel.objects.filter(username__iexact=raw_uname).exists():
                        raise ValidationError(f'Username "{raw_uname}" is already taken. Pick another username for {person.name}.')
                    raw_pw = (request.POST.get(f'bulk_password_{pid}') or '').strip() or shared_pw
                    if not raw_pw:
                        if auto_pw:
                            raw_pw = secrets.token_urlsafe(8)
                        else:
                            raise ValidationError(f'Enter a password (min 8 chars) or enable auto-generate for {person.name}.')
                    if len(raw_pw) < 8:
                        raise ValidationError(f'Password for {person.name} must be at least 8 characters.')
                    user = UserModel.objects.create_user(username=raw_uname, email=email, password=raw_pw)
                    if not person.email:
                        person.email = email
                        person.save(update_fields=['email'])
                    obj = Membership.objects.create(institute=request.tenant, user=user, role=role, person=person)
                    audit(request.tenant, request.user, f'access granted ({obj.get_role_display()} · bulk)', obj)
                    created_creds.append(_team_cred_item(request, request.tenant, person.name, user, obj.get_role_display(), raw_pw, person.phone))
        except ValidationError as e:
            messages.error(request, '; '.join(e.messages))
            return redirect(f"{reverse('team', kwargs={'slug': request.tenant.slug})}?tab=bulk")
        request.session['team_created_credentials'] = created_creds
        messages.success(request, f'Created {len(created_creds)} workspace login(s). Copy or share the credentials below.')
        return redirect('team', slug=request.tenant.slug)

    if request.method == 'POST' and post_action == 'create_single' and form.is_valid():
        raw_pw = form.cleaned_data.get('password1', '')
        created_person_name = ''
        created_phone = ''
        try:
            with transaction.atomic():
                lock_writable(request.tenant)
                existing_person = form.cleaned_data.get('existing_person')
                if existing_person and existing_person.institute_id != request.tenant.pk:
                    raise ValidationError('Selected profile does not belong to this institute.')
                user = form.save()
                use_custom = bool(form.cleaned_data.get('use_custom_permissions'))
                custom_perms = [p for p in (form.cleaned_data.get('custom_permissions') or []) if p in ASSIGNABLE_KEYS]
                obj = Membership.objects.create(
                    institute=request.tenant,
                    user=user,
                    role=form.cleaned_data['role'],
                    person=existing_person,
                    use_custom_permissions=use_custom,
                    custom_permissions=custom_perms if use_custom else [],
                )
                audit(request.tenant, request.user, f'access granted ({obj.get_role_display()}{" · custom" if use_custom else ""})', obj)
                if existing_person:
                    created_person_name = existing_person.name
                    created_phone = existing_person.phone or ''
                    if not existing_person.email and user.email:
                        existing_person.email = user.email
                        existing_person.save(update_fields=['email'])
                elif form.cleaned_data.get('create_staff_profile'):
                    kind = 'teacher' if form.cleaned_data['role'] == 'teacher' else 'staff'
                    display_name = (form.cleaned_data.get('full_name') or '').strip() or user.username
                    created_person_name = display_name
                    created_phone = form.cleaned_data.get('phone', '')
                    existing_match = Person.objects.filter(institute=request.tenant, name__iexact=display_name).first()
                    if existing_match:
                        obj.person = existing_match
                        obj.save(update_fields=['person'])
                    else:
                        staff_person = Person(
                            institute=request.tenant,
                            name=display_name,
                            kind=kind,
                            email=user.email,
                            phone=created_phone,
                        )
                        save_record(staff_person, request.tenant, request.user, code_prefix=request.tenant.person_code_prefix)
                        obj.person = staff_person
                        obj.save(update_fields=['person'])
                else:
                    created_person_name = (form.cleaned_data.get('full_name') or '').strip() or user.username
        except ValidationError as e:
            form.add_error(None, '; '.join(e.messages))
        else:
            request.session['team_created_credentials'] = [
                _team_cred_item(request, request.tenant, created_person_name, user, obj.get_role_display(), raw_pw, created_phone)
            ]
            messages.success(request, f'Created login for {created_person_name}. Copy or share the sign-in details below.')
            return redirect('team', slug=request.tenant.slug)

    created_credentials = request.session.pop('team_created_credentials', None)
    rows = list(Membership.objects.filter(institute=request.tenant).select_related('user', 'person').order_by('role', 'user__username'))
    linked_person_ids = {m.person_id for m in rows if m.person_id}
    staff_options = list(Person.objects.filter(institute=request.tenant, kind__in=('teacher', 'staff'), active=True).order_by('kind', 'name'))
    label_map = {k: lbl for k, lbl, _ in ASSIGNABLE_PERMISSIONS}
    label_map.update({'team': 'Team', 'subscription': 'Billing', 'messaging_settings': 'API setup'})
    for m in rows:
        eff = m.effective_permissions()
        m.effective_perms = eff
        m.perm_chips = [label_map[k] for k in ('attendance', 'records', 'finance', 'messaging', 'audit', 'team', 'subscription', 'messaging_settings') if k in eff]

    unlinked_staff = []
    for p in staff_options:
        if p.pk not in linked_person_ids:
            p.suggested_username = (re.sub(r'[^a-z0-9]+', '', p.name.lower())[:12] or 'staff') + re.sub(r'[^a-z0-9]+', '', p.code.lower())
            p.default_role = 'teacher' if p.kind == 'teacher' else 'accountant'
            unlinked_staff.append(p)

    staff_meta = {
        str(p.pk): {
            'name': p.name,
            'code': p.code,
            'kind': p.kind,
            'email': p.email or '',
            'phone': p.phone or '',
            'suggested_username': (re.sub(r'[^a-z0-9]+', '', p.name.lower())[:12] or 'staff') + re.sub(r'[^a-z0-9]+', '', p.code.lower()),
        }
        for p in staff_options
    }
    role_defaults = {r: sorted(p for p in PERMISSIONS[r] if p in ASSIGNABLE_KEYS) for r in ('manager', 'teacher', 'accountant', 'viewer')}
    active_tab = request.GET.get('tab', 'accounts')
    if form.errors:
        active_tab = 'single'
    elif active_tab not in ('accounts', 'single', 'bulk'):
        active_tab = 'accounts'

    return render(request, 'core/team.html', {
        'title': 'Team & access',
        'rows': rows,
        'requested': True,
        'team_count': len(rows),
        'linked_count': sum(1 for m in rows if m.person_id),
        'custom_count': sum(1 for m in rows if m.use_custom_permissions and m.role != 'owner'),
        'unlinked_staff': unlinked_staff,
        'staff_options': staff_options,
        'staff_meta': staff_meta,
        'role_defaults': role_defaults,
        'assignable_permissions': ASSIGNABLE_PERMISSIONS,
        'editable_roles': [r for r in Membership.ROLES if r[0] != 'owner'],
        'created_credentials': created_credentials,
        'login_url': request.build_absolute_uri(reverse('login')),
        'active_tab': active_tab,
        'form': form,
    })


@require_POST
@tenant_view('team')
def update_member(request, pk):
    obj = get_object_or_404(Membership, institute=request.tenant, pk=pk)
    if obj.role == 'owner' or obj.user_id == request.user.pk:
        raise PermissionDenied
    new_role = (request.POST.get('role') or obj.role).strip()
    valid_non_owner = {r for r, _ in Membership.ROLES if r != 'owner'}
    if new_role not in valid_non_owner:
        messages.error(request, 'Select a valid non-owner role.')
        return redirect('team', slug=request.tenant.slug)
    use_custom = request.POST.get('use_custom_permissions') == '1'
    selected_perms = [p for p in request.POST.getlist('custom_permissions') if p in ASSIGNABLE_KEYS]
    person_id = (request.POST.get('person_id') or '').strip()
    person_obj = None
    if person_id:
        person_obj = get_object_or_404(Person, institute=request.tenant, pk=person_id, kind__in=('teacher', 'staff'))
    try:
        with transaction.atomic():
            lock_writable(request.tenant)
            obj.role = new_role
            obj.person = person_obj
            obj.use_custom_permissions = use_custom
            obj.custom_permissions = selected_perms if use_custom else []
            obj.save(update_fields=['role', 'person', 'use_custom_permissions', 'custom_permissions'])
            audit(request.tenant, request.user, f'access updated ({obj.get_role_display()}{" · custom" if use_custom else ""})', obj)
        messages.success(request, f'Updated permissions for {obj.user.username}.')
    except ValidationError as e:
        messages.error(request, '; '.join(e.messages))
    return redirect('team', slug=request.tenant.slug)


@require_POST
@tenant_view('team')
def reset_team_password(request, pk):
    obj = get_object_or_404(Membership, institute=request.tenant, pk=pk)
    if obj.role == 'owner' or obj.user_id == request.user.pk:
        raise PermissionDenied
    new_pw = (request.POST.get('new_password') or '').strip()
    if len(new_pw) < 8:
        messages.error(request, 'New password must be at least 8 characters.')
        return redirect('team', slug=request.tenant.slug)
    try:
        with transaction.atomic():
            lock_writable(request.tenant)
            obj.user.set_password(new_pw)
            obj.user.save(update_fields=['password'])
            audit(request.tenant, request.user, 'team member password reset', obj)
        request.session['team_created_credentials'] = [
            _team_cred_item(
                request,
                request.tenant,
                obj.person.name if obj.person else obj.user.username,
                obj.user,
                obj.get_role_display(),
                new_pw,
                obj.person.phone if obj.person else '',
            )
        ]
        messages.success(request, f'Password updated for {obj.user.username}. Copy or share the sign-in details below.')
    except ValidationError as e:
        messages.error(request, '; '.join(e.messages))
    return redirect('team', slug=request.tenant.slug)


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


def _resolve_subscription_charge(sub, plans, plan, requested_cycle):
    default_cycle = 'monthly' if (sub.custom_monthly_price_inr and not sub.custom_annual_price_inr) else 'annual'
    cycle = requested_cycle or default_cycle
    if plan not in plans or cycle not in ('monthly', 'annual'):
        return None, None
    if plan == sub.plan and sub.has_custom_pricing:
        if sub.custom_annual_price_inr and not sub.custom_monthly_price_inr:
            cycle = 'annual'
            return cycle, int(sub.custom_annual_price_inr)
        return cycle, (sub.effective_annual_price(plan) if cycle == 'annual' else sub.effective_monthly_price(plan))
    return cycle, int(plans[plan]['annual_inr'] if cycle == 'annual' else plans[plan]['price_inr'])


@tenant_view('subscription')
def subscription(request):
    from urllib.parse import quote
    from ..platform_billing import (
        get_platform_payment_setups,
        create_platform_checkout_link,
        verify_platform_razorpay_callback,
        sync_platform_order,
    )
    sub = request.tenant.subscription
    setups = get_platform_payment_setups()
    active_gateway = setups['api_gateway']
    upi_setup = setups['upi']
    custom_link_setup = setups['custom_link']
    post_action = request.POST.get('action') if request.method == 'POST' else None
    form = PlanForm(request.POST if (request.method == 'POST' and post_action not in ('checkout', 'online_checkout', 'upi_checkout', 'custom_link_checkout', 'verify_online_order')) else None, initial={'plan': sub.plan})
    plans = Subscription.get_plan_details()
    plan_prices = {k: {'label': v['label'], 'monthly': v['price_inr'], 'annual': v['annual_inr']} for k, v in plans.items()}
    default_cycle = 'monthly' if (sub.custom_monthly_price_inr and not sub.custom_annual_price_inr) else 'annual'

    if request.method == 'GET' and request.GET.get('razorpay_payment_id') and request.GET.get('razorpay_signature'):
        try:
            activated_order, changed = verify_platform_razorpay_callback(active_gateway, request.tenant, request.GET, actor=request.user)
            if activated_order and changed:
                sub.refresh_from_db()
                messages.success(request, f'Payment verified via Razorpay! {activated_order.get_plan_display()} activated through {sub.valid_until:%d %b %Y}.')
            elif activated_order:
                messages.success(request, f'{activated_order.number} is already verified and active.')
            else:
                messages.info(request, 'Razorpay payment was not completed yet.')
        except ValidationError as error:
            messages.error(request, '; '.join(error.messages))
        return redirect('subscription', slug=request.tenant.slug)

    if request.method == 'GET' and request.GET.get('verify_order') and request.GET.get('verify_order', '').isdigit() and active_gateway:
        order = SubscriptionOrder.objects.filter(pk=int(request.GET['verify_order']), institute=request.tenant).first()
        if order:
            try:
                synced, changed = sync_platform_order(active_gateway, order, actor=request.user)
                if changed:
                    sub.refresh_from_db()
                    messages.success(request, f'{synced.number} verified with {active_gateway.get_provider_display()}! Activated through {sub.valid_until:%d %b %Y}.')
                elif synced.status == 'paid':
                    messages.success(request, f'{synced.number} is already paid and active.')
                else:
                    messages.info(request, f'{synced.number} is still awaiting payment on {active_gateway.get_provider_display()}.')
            except ValidationError as error:
                messages.error(request, '; '.join(error.messages))
        return redirect('subscription', slug=request.tenant.slug)

    if request.method == 'POST' and post_action == 'verify_online_order':
        order = get_object_or_404(SubscriptionOrder, pk=request.POST.get('order_id'), institute=request.tenant)
        try:
            synced, changed = sync_platform_order(active_gateway, order, actor=request.user)
            if changed:
                sub.refresh_from_db()
                messages.success(request, f'{synced.number} verified with {active_gateway.get_provider_display()}! Activated through {sub.valid_until:%d %b %Y}.')
            elif synced.status == 'paid':
                messages.success(request, f'{synced.number} is already paid and active.')
            else:
                messages.info(request, f'{synced.number} is still awaiting payment on {active_gateway.get_provider_display()}.')
        except ValidationError as error:
            messages.error(request, '; '.join(error.messages))
        return redirect('subscription', slug=request.tenant.slug)

    if request.method == 'POST' and post_action == 'online_checkout':
        if not active_gateway:
            messages.error(request, 'Online subscription gateway is not configured yet. Please use another active payment option or contact the CentreDesk team.')
            return redirect('subscription', slug=request.tenant.slug)
        plan = request.POST.get('plan', sub.plan)
        cycle, amount_inr = _resolve_subscription_charge(sub, plans, plan, request.POST.get('billing_cycle', default_cycle))
        if not cycle:
            messages.error(request, 'Choose a valid plan and billing cycle.')
            return redirect('subscription', slug=request.tenant.slug)
        order = SubscriptionOrder.objects.create(
            institute=request.tenant,
            plan=plan,
            billing_cycle=cycle,
            amount_inr=amount_inr,
            provider=active_gateway.provider,
            test_mode=active_gateway.test_mode,
            status='pending',
            created_by=request.user,
        )
        try:
            base_sub_url = request.build_absolute_uri(reverse('subscription', kwargs={'slug': request.tenant.slug}))
            return_url = base_sub_url if active_gateway.provider == 'razorpay' else f'{base_sub_url}?verify_order={order.pk}'
            callback_url = request.build_absolute_uri(reverse('platform_webhook', kwargs={'provider': active_gateway.provider, 'token': active_gateway.webhook_token}))
            if active_gateway.provider == 'payu':
                payu_url = request.build_absolute_uri(reverse('subscription_payu_redirect', kwargs={'slug': request.tenant.slug, 'token': order.token}))
                link_id, payment_url = create_platform_checkout_link(active_gateway, order, return_url=return_url, callback_url=callback_url, payu_url=payu_url)
            else:
                link_id, payment_url = create_platform_checkout_link(active_gateway, order, return_url=return_url, callback_url=callback_url)
            order.provider_order_id = link_id
            order.payment_url = payment_url
            order.save(update_fields=['provider_order_id', 'payment_url'])
            return redirect(payment_url)
        except ValidationError as error:
            order.status = 'failed'
            order.save(update_fields=['status'])
            messages.error(request, '; '.join(error.messages))
            return redirect('subscription', slug=request.tenant.slug)
    elif request.method == 'POST' and post_action in ('upi_checkout', 'custom_link_checkout'):
        target_setup = upi_setup if post_action == 'upi_checkout' else custom_link_setup
        provider_code = 'upi_direct' if post_action == 'upi_checkout' else 'custom_link'
        if not target_setup:
            messages.error(request, 'This payment method is currently disabled by CentreDesk.')
            return redirect('subscription', slug=request.tenant.slug)
        plan = request.POST.get('plan', sub.plan)
        cycle, amount_inr = _resolve_subscription_charge(sub, plans, plan, request.POST.get('billing_cycle', default_cycle))
        utr = (request.POST.get('utr_reference') or '').strip()[:80]
        if not cycle:
            messages.error(request, 'Choose a valid plan and billing cycle.')
            return redirect('subscription', slug=request.tenant.slug)
        if len(utr) < 4:
            messages.error(request, 'Enter a valid UTR / transaction reference ID (at least 4 characters).')
            return redirect('subscription', slug=request.tenant.slug)
        order = SubscriptionOrder.objects.create(
            institute=request.tenant,
            plan=plan,
            billing_cycle=cycle,
            amount_inr=amount_inr,
            provider=provider_code,
            test_mode=False,
            utr_reference=utr,
            status='pending_verification',
            created_by=request.user,
        )
        audit(request.tenant, request.user, f'submitted {provider_code} subscription payment {order.number} (UTR {utr})', order)
        messages.success(request, f'Submitted {order.number} (₹{amount_inr}, Ref: {utr}) for CentreDesk verification.')
        return redirect('subscription', slug=request.tenant.slug)
    elif request.method == 'POST' and post_action == 'checkout':
        messages.error(request, 'Subscriptions are online-only. Use the active payment option shown below or contact the CentreDesk team for a custom annual plan.')
        return redirect('subscription', slug=request.tenant.slug)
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
                    sub.paused_at = None
                    sub.pause_reason = ''
                    sub.valid_until = timezone.localdate() + timedelta(days=30)
                    sub.save()
                    audit(request.tenant, request.user, 'sandbox plan changed', sub)
                    messages.success(request, 'Sandbox plan activated for 30 days. No money charged.')
                    return redirect('subscription', slug=request.tenant.slug)
    orders = list(SubscriptionOrder.objects.filter(institute=request.tenant)[:20])
    latest_paid_order = next((o for o in orders if o.status == 'paid'), None)
    pending_order = next(
        (
            o for o in orders
            if o.status in ('pending', 'pending_verification')
            and (o.status == 'pending_verification' or not latest_paid_order or o.pk > latest_paid_order.pk)
        ),
        None,
    )
    active_students = Person.objects.filter(institute=request.tenant, kind='student', active=True).count()
    student_limit = sub.student_limit or 0
    over_limit_count = max(0, active_students - student_limit)
    usage_pct = min(100, round(active_students * 100 / student_limit)) if student_limit > 0 else 100
    display_offered_note = '' if (sub.status == 'active' and (sub.offered_note or '').startswith('Auto-granted by system:')) else sub.offered_note
    site = OfficialSiteConfig.get_solo()
    effective_annual = sub.effective_annual_price()
    effective_monthly = sub.effective_monthly_price()
    default_amount = effective_monthly if default_cycle == 'monthly' else effective_annual
    upi_uri = ''
    if upi_setup:
        note = f'{request.tenant.slug} {sub.plan} {default_cycle}'[:50]
        upi_uri = f"upi://pay?pa={quote(upi_setup['upi_id'], safe='@._-')}&pn={quote(upi_setup['payee_name'])}&am={Decimal(default_amount):.2f}&cu=INR&tn={quote(note)}"
    return render(request, 'core/subscription.html', {
        'title': 'Institute subscription',
        'sub': sub,
        'form': form,
        'orders': orders,
        'latest_paid_order': latest_paid_order,
        'pending_order': pending_order,
        'active_students': active_students,
        'over_limit_count': over_limit_count,
        'at_limit': student_limit > 0 and active_students >= student_limit,
        'usage_pct': usage_pct,
        'days_remaining': sub.days_remaining,
        'days_remaining_abs': abs(sub.days_remaining),
        'display_offered_note': display_offered_note,
        'plans': plans,
        'plan_prices': plan_prices,
        'has_custom_pricing': sub.has_custom_pricing,
        'effective_annual_price': effective_annual,
        'effective_monthly_price': effective_monthly,
        'default_cycle': default_cycle,
        'default_amount': default_amount,
        'active_gateway': active_gateway,
        'upi_setup': upi_setup,
        'upi_uri': upi_uri,
        'custom_link_setup': custom_link_setup,
        'has_any_setup': setups['has_any'],
        'support_email': site.contact_email or 'kc.koti85131@gmail.com',
        'support_phone': site.contact_phone or '+91 8309291184',
    })


@tenant_view('subscription')
def subscription_payu_redirect(request, token):
    from ..platform_billing import get_active_platform_gateway
    order = get_object_or_404(SubscriptionOrder, token=token, institute=request.tenant)
    cfg_obj = get_active_platform_gateway()
    if not cfg_obj or cfg_obj.provider != 'payu':
        messages.error(request, 'PayU is not currently active for subscription checkout.')
        return redirect('subscription', slug=request.tenant.slug)
    cfg = decrypt_config(cfg_obj)
    key = cfg.get('merchant_key', '') or cfg_obj.key_id
    salt = cfg.get('merchant_salt', '') or (decrypt_secret(cfg_obj.encrypted_key_secret) if cfg_obj.encrypted_key_secret else '')
    return_url = request.build_absolute_uri(reverse('subscription_payu_return', kwargs={'slug': request.tenant.slug, 'token': order.token}))
    action_url, fields = build_payu_form_payload(
        key=key,
        salt=salt,
        test_mode=cfg_obj.test_mode,
        txnid=order.provider_order_id or order.token.hex,
        amount_inr=order.amount_inr,
        productinfo=f'CentreDesk {order.get_plan_display()} ({order.get_billing_cycle_display()})',
        firstname=request.tenant.admin_name or request.user.username,
        email=request.user.email or f'{request.tenant.slug}@centredesk.app',
        phone=request.tenant.contact_phone or '9999999999',
        surl=return_url,
        furl=return_url,
    )
    return render(request, 'core/payu_redirect.html', {
        'title': 'Opening PayU Checkout',
        'action_url': action_url,
        'fields': fields,
        'amount': order.amount_inr,
        'cancel_url': reverse('subscription', kwargs={'slug': request.tenant.slug}),
    })


@csrf_exempt
def subscription_payu_return(request, slug, token):
    from ..platform_billing import get_active_platform_gateway, verify_platform_payu_callback
    institute = get_object_or_404(Institute, slug=slug)
    order = get_object_or_404(SubscriptionOrder, token=token, institute=institute)
    params = request.POST if request.method == 'POST' else request.GET
    cfg_obj = get_active_platform_gateway()
    try:
        synced, changed = verify_platform_payu_callback(cfg_obj, institute, params)
        if changed:
            messages.success(request, f'Payment verified via PayU! {synced.get_plan_display()} subscription is now active.')
        elif synced and synced.status == 'paid':
            messages.success(request, f'{synced.number} is already verified and active.')
        else:
            messages.warning(request, 'PayU reported this payment as incomplete or cancelled.')
    except ValidationError as error:
        messages.error(request, '; '.join(error.messages))
    return redirect('subscription', slug=institute.slug)


@tenant_view('subscription')
def subscription_upi_qr(request):
    from ..platform_billing import get_platform_payment_setups
    sub = request.tenant.subscription
    plans = Subscription.get_plan_details()
    plan = request.GET.get('plan', sub.plan)
    if plan not in plans:
        plan = 'starter'
    cycle = request.GET.get('cycle', 'monthly')
    amount = sub.effective_annual_price(plan) if cycle == 'annual' else sub.effective_monthly_price(plan)
    from urllib.parse import quote
    upi_setup = get_platform_payment_setups().get('upi')
    site = OfficialSiteConfig.get_solo()
    upi_id = (upi_setup['upi_id'] if upi_setup else '') or site.checkout_upi_id or os.getenv('CENTREDESK_UPI_ID', 'centredesk@icici')
    payee = (upi_setup['payee_name'] if upi_setup else '') or site.checkout_payee_name or 'CentreDesk SaaS'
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
        'back_url': reverse('institute_settings', kwargs={'slug': request.tenant.slug}),
        'back_label': 'Back to settings',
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

