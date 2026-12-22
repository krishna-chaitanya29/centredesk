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
from ..services import add_months, setup_admission_billing, save_record, sync_person_batches, sync_batch_students, apply_batch_fee_to_student, delete_empty_batch, record_payment, confirm_payment, reject_payment, refund_payment, collect_split_payment, collect_selected_invoices, collect_student_payment, waive_invoice, record_prebilling_waiver, generate_due_invoices, generate_all_due_invoices, generate_weekly_sessions, import_students_csv, convert_enquiry_to_student, rollover_academic_year, submit_subscription_order, approve_subscription_order, create_online_attempt, settle_online_attempt, close_inactive_online_attempt, cancel_online_attempt, provision_institute_for_owner, lock_writable, audit
from ..online_gateway import PROVIDER_SPECS, build_upi_uri, connection_usable_in_runtime, decrypt_config, encrypt_config, encrypt_secret, get_active_connection, is_connection_ready, verify_cashfree_webhook, verify_phonepe_webhook, verify_webhook, gateway_ready
from ..gateways import SandboxGateway
from ..whatsapp import click_to_chat, build_whatsapp_queue, send_official_whatsapp_message, PACING_PRESETS
from ..dues import classify_student_dues, institute_local_date
from ..storage import read_person_photo


from .common import *

__all__ = ['convert_enquiry', 'enquiries', 'enquiry_create', 'enquiry_edit', 'whatsapp_center', 'whatsapp_setup']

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
    today = institute_local_date(request.tenant)
    student_invoices = {}
    for inv in Invoice.objects.filter(institute=request.tenant).select_related('student').prefetch_related('payments'):
        student_invoices.setdefault(inv.student_id, []).append(inv)
    dues_by_student = {
        sid: classify_student_dues(invs, today=today)
        for sid, invs in student_invoices.items()
    }
    fee_map = {}
    for sid, dues in dues_by_student.items():
        if dues['total_outstanding'] <= 0:
            continue
        fee_map[sid] = {
            **dues,
            'amount': dues['payable_now_amount'],
            'due_date': dues['earliest_payable_due_date'],
        }
    fee_due_count = sum(1 for dues in dues_by_student.values() if dues['payable_now_amount'] > 0)
    upcoming_due_count = sum(1 for dues in dues_by_student.values() if dues['upcoming_amount'] > 0)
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
            fee_map_for_queue = fee_map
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
                fee_scope = cd.get('fee_scope') or 'all_due'
                scoped_fee_map = {}
                for sid, dues in dues_by_student.items():
                    if fee_scope == 'overdue_only':
                        if dues['overdue_amount'] > 0:
                            scoped_fee_map[sid] = {
                                **dues,
                                'amount': dues['overdue_amount'],
                                'due_date': dues['earliest_overdue_due_date'],
                            }
                    elif fee_scope == 'upcoming_only':
                        if dues['upcoming_amount'] > 0 and dues['next_installment_amount'] > 0:
                            scoped_fee_map[sid] = {
                                **dues,
                                'amount': dues['next_installment_amount'],
                                'due_date': dues['next_installment_date'],
                            }
                    else:
                        if dues['payable_now_amount'] > 0:
                            scoped_fee_map[sid] = {
                                **dues,
                                'amount': dues['payable_now_amount'],
                                'due_date': dues['earliest_payable_due_date'],
                            }
                due_ids = set(scoped_fee_map.keys())
                filter_ids = set()
                if selected_batches:
                    filter_ids |= set(Enrollment.objects.filter(institute=request.tenant, batch__in=selected_batches).values_list('student_id', flat=True))
                if selected_students:
                    filter_ids |= {p.pk for p in selected_students}
                if selected_batches or selected_students:
                    due_ids &= filter_ids
                target_people = list(Person.objects.filter(institute=request.tenant, active=True, kind='student', pk__in=due_ids).order_by('name'))
                fee_map_for_queue = scoped_fee_map
            portal_base_url = request.build_absolute_uri('/').rstrip('/')
            campaign_queue, campaign_skipped = build_whatsapp_queue(
                target_people,
                institute=request.tenant,
                template_text=cd['message'],
                fee_map=fee_map_for_queue,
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
        'upcoming_due_count': upcoming_due_count,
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

