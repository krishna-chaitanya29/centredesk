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
from ..services import add_months, setup_admission_billing, save_record, sync_person_batches, sync_batch_students, apply_batch_fee_to_student, save_batch_installments, sync_batch_fee_to_enrolled_students, transfer_student_batch, delete_empty_batch, discontinue_person, reactivate_person, get_person_delete_impact, permanently_delete_person, discontinue_batch, reactivate_batch, get_batch_delete_impact, permanently_delete_batch, record_payment, confirm_payment, reject_payment, refund_payment, collect_split_payment, collect_selected_invoices, collect_student_payment, waive_invoice, record_prebilling_waiver, generate_due_invoices, generate_all_due_invoices, generate_weekly_sessions, import_students_csv, convert_enquiry_to_student, rollover_academic_year, submit_subscription_order, approve_subscription_order, create_online_attempt, settle_online_attempt, close_inactive_online_attempt, cancel_online_attempt, provision_institute_for_owner, lock_writable, audit
from ..online_gateway import PROVIDER_SPECS, build_upi_uri, connection_usable_in_runtime, decrypt_config, encrypt_config, encrypt_secret, get_active_connection, is_connection_ready, verify_cashfree_webhook, verify_phonepe_webhook, verify_webhook, gateway_ready
from ..gateways import SandboxGateway
from ..whatsapp import click_to_chat, build_whatsapp_queue, send_official_whatsapp_message, PACING_PRESETS
from ..dues import classify_student_dues, institute_local_date
from ..storage import read_person_photo


from .common import *

FORM_CONFIG = {
    'person': (Person, PersonForm, 'Person', 'people'),
    'teacher': (Person, TeacherForm, 'Teacher / staff', 'people'),
    'batch': (Batch, BatchForm, 'Batch', 'batches'),
    'enrollment': (Enrollment, EnrollmentForm, 'Enrollment', 'batches'),
    'session': (ClassSession, SessionForm, 'Class session', 'schedule'),
    'invoice': (Invoice, InvoiceForm, 'Fee invoice', 'fees'),
}


_SAMPLE_HEADERS = ['role', 'roll_number', 'name', 'phone', 'email', 'guardian', 'qualification', 'standard_fee', 'batch', 'fee_start_month', 'fee_due_day']


_SAMPLE_ROWS = [
    ['student', 'S-201', 'Aarav Sharma', '+919876543210', 'aarav@example.com', 'Rajesh Sharma', '', '3500', 'Morning Batch', '2026-12', '10'],
    ['teacher', 'T-201', 'Meera Nair', '+919876543211', 'meera@example.com', '', 'M.Sc. Physics', '', 'Morning Batch', '', ''],
    ['staff', 'ST-201', 'Kiran Das', '+919876543212', 'kiran@example.com', '', 'Front desk', '', 'Morning Batch', '', ''],
]


__all__ = ['batch_detail', 'batch_export', 'batch_lifecycle', 'batches', 'bulk_id_cards', 'people', 'person_detail', 'person_lifecycle', 'record_form', 'remove_record', 'student_id_card', 'student_import', 'student_import_sample', 'student_import_sample_xlsx']

@tenant_view()
def people(request):
    q = request.GET.get('q', '').strip()
    kind = request.GET.get('kind', '')
    status = request.GET.get('status', '')
    show_all = request.GET.get('show') == '1'
    requested = True
    base_qs = Person.objects.filter(institute=request.tenant)
    total_people = base_qs.count()
    active_people_count = base_qs.filter(active=True).count()
    discontinued_people_count = total_people - active_people_count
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
        elif status in ('inactive', 'discontinued'):
            status = 'inactive'
            qs = qs.filter(active=False)
        else:
            status = ''
        page_obj = Paginator(qs, 25).get_page(request.GET.get('page'))
        rows = page_obj.object_list
    else:
        status = ''
    return render(request, 'core/people.html', {'title': 'People', 'rows': rows, 'page_obj': page_obj, 'q': q, 'kind': kind, 'status': status, 'kinds': Person.KINDS, 'requested': requested, 'show_all': show_all, 'total_people': total_people, 'active_people_count': active_people_count, 'discontinued_people_count': discontinued_people_count, 'students_count': students_count, 'staff_count': staff_count})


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
    fee_status_label = 'No bills'
    unpaid_invoices_count = 0
    if person.kind == 'student' and 'finance' in request.permissions:
        all_student_invoices = list(Invoice.objects.filter(institute=request.tenant, student=person).prefetch_related('payments').order_by('-due_date', '-pk'))
        invoices = all_student_invoices[:10]
        fee_billed = sum((i.amount for i in all_student_invoices if not i.waived), Decimal('0'))
        fee_paid = sum((i.paid for i in all_student_invoices), Decimal('0'))
        fee_pending = sum((i.balance for i in all_student_invoices), Decimal('0'))
        unpaid_invoices_count = sum(1 for i in all_student_invoices if not i.waived and i.balance > 0)
        schedule = BillingSchedule.objects.filter(institute=request.tenant, student=person).first()
        has_billing_setup = bool(all_student_invoices) or bool(schedule)
        if fee_pending > 0:
            fee_status_label = f'₹{fee_pending:.0f} due' if fee_pending == int(fee_pending) else f'₹{fee_pending:.2f} due'
        elif not all_student_invoices:
            fee_status_label = 'Inactive plan' if (schedule and not schedule.active) else 'No bills'
        elif fee_paid > 0:
            fee_status_label = 'Paid'
        else:
            fee_status_label = 'No payment due'
    elif person.kind == 'student':
        unpaid_invoices_count = sum(
            1 for i in Invoice.objects.filter(institute=request.tenant, student=person, waived=False).prefetch_related('payments')
            if i.balance > 0
        )
    delete_impact = get_person_delete_impact(request.tenant, person)
    discontinued_event = next((e for e in person.status_events.all() if not e.active), None)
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
        'fee_status_label': fee_status_label,
        'unpaid_invoices_count': unpaid_invoices_count,
        'delete_impact': delete_impact,
        'discontinued_event': discontinued_event,
        'is_owner': request.membership.role == 'owner',
        'wa_url': wa_url,
        'back_url': reverse('people', kwargs={'slug': request.tenant.slug}),
        'back_label': 'Back to people',
    })


@require_POST
@tenant_view('records')
def person_lifecycle(request, pk):
    person = get_object_or_404(Person, pk=pk, institute=request.tenant)
    action = request.POST.get('action', '')
    if action == 'discontinue':
        reason = request.POST.get('reason', '')
        unenroll = bool(request.POST.get('unenroll_batches'))
        waive = bool(request.POST.get('waive_unpaid')) and ('finance' in request.permissions)
        revoke_login = bool(request.POST.get('revoke_team_login'))
        try:
            discontinue_person(
                request.tenant,
                request.user,
                person.pk,
                reason=reason,
                unenroll_batches=unenroll,
                waive_unpaid=waive,
                revoke_team_login=revoke_login,
            )
            messages.success(request, f'{person.name} ({person.code}) marked as Discontinued.')
        except ValidationError as err:
            messages.error(request, '; '.join(err.messages))
        return redirect('person_detail', slug=request.tenant.slug, pk=person.pk)
    if action == 'reactivate':
        reason = request.POST.get('reason', '')
        try:
            reactivate_person(request.tenant, request.user, person.pk, reason=reason)
            messages.success(request, f'{person.name} ({person.code}) reactivated.')
        except ValidationError as err:
            messages.error(request, '; '.join(err.messages))
        return redirect('person_detail', slug=request.tenant.slug, pk=person.pk)
    if action == 'permanent_delete':
        if request.membership.role != 'owner':
            raise PermissionDenied
        try:
            label = permanently_delete_person(
                request.tenant,
                request.user,
                person.pk,
                confirm_text=request.POST.get('confirm_text', ''),
                confirm_purge=bool(request.POST.get('confirm_purge')),
            )
            messages.success(request, f'Permanently deleted {label} and all linked records.')
            return redirect('people', slug=request.tenant.slug)
        except ValidationError as err:
            messages.error(request, '; '.join(err.messages))
            return redirect('person_detail', slug=request.tenant.slug, pk=person.pk)
    raise Http404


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
                        fee_start = form.cleaned_data.get('fee_start_month')
                        fee_due = form.cleaned_data.get('fee_due_day')
                        custom_fee = obj.standard_fee
                        priced_batches = [b for b in batches_picked if b.fee_cycle != 'none']
                        if adm_cycle != '0':
                            if priced_batches:
                                single_priced = len(priced_batches) == 1
                                for b in priced_batches:
                                    target_override = custom_fee if (single_priced and custom_fee) else None
                                    if b.fee_cycle == 'selected_months':
                                        apply_batch_fee_to_student(
                                            b, obj, request.tenant, request.user,
                                            force=True, target_total=target_override,
                                            starts_on=fee_start, due_day=fee_due, generate_now=True,
                                        )
                                    else:
                                        cycle_val = int(adm_cycle) if adm_cycle in ('1', '3') else (b.fee_interval_months or 1)
                                        eff_fee = target_override or b.default_fee
                                        if eff_fee and eff_fee > 0:
                                            setup_admission_billing(
                                                request.tenant, request.user, obj, eff_fee, cycle_val,
                                                starts_on=fee_start, due_day=fee_due, batch=b,
                                            )
                            elif adm_cycle in ('1', '3') and custom_fee and custom_fee > 0:
                                setup_admission_billing(
                                    request.tenant, request.user, obj, custom_fee, int(adm_cycle),
                                    starts_on=fee_start, due_day=fee_due,
                                )
                if kind == 'batch':
                    if obj.fee_cycle == 'selected_months':
                        save_batch_installments(obj, form.cleaned_data.get('parsed_installments', []), request.tenant, request.user)
                    else:
                        obj.fee_installments.all().delete()
                    form.save_m2m()
                    sync_batch_students(obj, list(form.cleaned_data['students']), request.tenant, request.user)
                    if form.cleaned_data.get('apply_to_enrolled') and obj.fee_cycle != 'none':
                        sync_batch_fee_to_enrolled_students(obj, request.tenant, request.user, generate_now=True)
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
        for b in Batch.objects.filter(institute=request.tenant, active=True).prefetch_related('fee_installments'):
            if b.fee_cycle == 'selected_months':
                insts = list(b.fee_installments.all())
                if insts:
                    total = sum((i.amount for i in insts), Decimal('0'))
                    preview = ', '.join(f'{i.billing_month:%b} ₹{i.amount:.0f}' for i in insts[:4])
                    if len(insts) > 4:
                        preview += f' (+{len(insts) - 4} more)'
                    batch_fee_meta[str(b.pk)] = {
                        'name': b.name,
                        'fee': f'{total:.0f}',
                        'cycle_label': f'Selected months ({len(insts)}): {preview}',
                        'cycle_val': 'selected_months',
                        'due_day': b.due_day or 1,
                    }
            elif b.fee_cycle != 'none' and b.default_fee:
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
        'batch_delete_impact': get_batch_delete_impact(request.tenant, instance) if kind == 'batch' and instance else None,
        'is_owner': request.membership.role == 'owner',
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
    elif status_filter in ('inactive', 'discontinued'):
        status_filter = 'inactive'
        qs = qs.filter(active=False)
    else:
        status_filter = 'all'

    all_batches_qs = Batch.objects.filter(institute=request.tenant)
    total_all_batches = all_batches_qs.count()
    all_active_batches_count = all_batches_qs.filter(active=True).count()
    discontinued_batches_count = total_all_batches - all_active_batches_count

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
        'total_all_batches': total_all_batches,
        'all_active_batches_count': all_active_batches_count,
        'discontinued_batches_count': discontinued_batches_count,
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
        elif action == 'sync_batch_fees':
            if batch.fee_cycle == 'none':
                messages.error(request, 'Configure a monthly or selected-months fee schedule on this batch first.')
            else:
                try:
                    updated_count = sync_batch_fee_to_enrolled_students(batch, request.tenant, request.user, generate_now=True)
                    messages.success(request, f'Applied batch fee schedule and generated invoices for {updated_count} student(s).')
                except ValidationError as err:
                    messages.error(request, '; '.join(err.messages))
            return redirect('batch_detail', slug=request.tenant.slug, batch_slug=batch.slug)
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
            eff_date = timezone.localdate()
            raw_eff = (request.POST.get('effective_date') or '').strip()
            if raw_eff:
                try:
                    eff_date = date_cls.fromisoformat(raw_eff)
                except ValueError:
                    messages.error(request, 'Enter a valid transfer effective date.')
                    return redirect(f"{reverse('batch_detail', kwargs={'slug': request.tenant.slug, 'batch_slug': batch.slug})}?tab=students")
            billing_action = request.POST.get('billing_action') or 'switch'
            if billing_action not in ('switch', 'manual'):
                billing_action = 'switch'
            moved = 0
            switched_billing = 0
            try:
                with transaction.atomic():
                    lock_writable(request.tenant)
                    for p in Person.objects.filter(institute=request.tenant, pk__in=move_ids):
                        if p.kind == 'student':
                            tr_res = transfer_student_batch(
                                request.tenant, request.user, p.pk, batch.pk, target_batch.pk,
                                effective_date=eff_date, billing_action=billing_action,
                            )
                            if tr_res.get('old_schedule') or tr_res.get('new_schedule'):
                                switched_billing += 1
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
            except ValidationError as err:
                messages.error(request, '; '.join(err.messages))
                return redirect(f"{reverse('batch_detail', kwargs={'slug': request.tenant.slug, 'batch_slug': batch.slug})}?tab=students")
            if switched_billing:
                messages.success(request, f'Moved {moved} person(s) to {target_batch.name} effective {eff_date:%d %b %Y} and updated billing for {switched_billing} student(s) (earlier dues preserved).')
            else:
                messages.success(request, f'Moved {moved} person(s) to {target_batch.name} effective {eff_date:%d %b %Y}.')
            return redirect('batch_detail', slug=request.tenant.slug, batch_slug=target_batch.slug)

    fee_conflicts = []
    if batch.fee_cycle != 'none' and (batch.fee_cycle == 'selected_months' or (batch.fee_interval_months and batch.default_fee)):
        kept_ids = set(request.session.get(keep_key, []))
        enrolled_schedules = BillingSchedule.objects.filter(
            institute=request.tenant,
            student__enrollments__batch=batch,
        ).filter(Q(batch=batch) | Q(batch__isnull=True)).select_related('student')
        batch_insts = list(batch.fee_installments.all()) if batch.fee_cycle == 'selected_months' else []
        batch_total = sum((i.amount for i in batch_insts), Decimal('0')) if batch_insts else (batch.default_fee or Decimal('0'))
        for sched in enrolled_schedules:
            if sched.student_id in kept_ids:
                continue
            if batch.fee_cycle == 'selected_months':
                conflict = sched.schedule_mode != 'selected_months' or sched.amount != batch_total
            else:
                conflict = sched.schedule_mode != 'recurring' or sched.interval_months != batch.fee_interval_months or sched.amount != batch.default_fee
            if conflict:
                fee_conflicts.append({
                    'student': sched.student,
                    'student_cycle': sched.cycle_summary,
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
        today = institute_local_date(request.tenant)
        today_year = today.year
        batch_student_invs = {}
        if page_student_ids:
            for item in Invoice.objects.filter(institute=request.tenant, student_id__in=page_student_ids).filter(Q(batch=batch) | Q(batch__isnull=True)).prefetch_related('payments').order_by('due_date', 'pk'):
                batch_student_invs.setdefault(item.student_id, []).append(item)
        fee_rows = []
        for e in fee_page.object_list:
            invs = batch_student_invs.get(e.student_id, [])
            dues = classify_student_dues(invs, today=today)
            months = []
            for item in dues['unpaid_invoices']:
                for m_tag in _invoice_due_month_tags(item, today_year):
                    if m_tag not in months:
                        months.append(m_tag)
            acct = {
                'paid': dues['paid_total'],
                'pending': dues['total_outstanding'],
                'overdue_amount': dues['overdue_amount'],
                'due_today_amount': dues['due_today_amount'],
                'upcoming_amount': dues['upcoming_amount'],
                'payable_now_amount': dues['payable_now_amount'],
                'next_installment_date': dues['next_installment_date'],
                'next_installment_amount': dues['next_installment_amount'],
                'periods_paid': sum(1 for item in invs if item.balance == 0),
                'periods_pending': dues['unpaid_count'],
                'overdue_count': dues['overdue_count'],
                'due_today_count': dues['due_today_count'],
                'upcoming_count': dues['upcoming_count'],
                'next_unpaid_id': dues['next_collectible_id'],
                'months': months,
                'paid_display': _fmt_inr(dues['paid_total']),
                'pending_display': _fmt_inr(dues['total_outstanding']),
                'payable_now_display': _fmt_inr(dues['payable_now_amount']),
                'upcoming_display': _fmt_inr(dues['upcoming_amount']),
                'months_preview': months[:3],
            }
            fee_rows.append({'person': e.student, 'account': acct})

    return render(request, 'core/batch_detail.html', {
        'title': batch.name,
        'batch': batch,
        'batch_installments': list(batch.fee_installments.order_by('billing_month', 'pk')),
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
        'delete_impact': get_batch_delete_impact(request.tenant, batch),
        'future_sessions_count': ClassSession.objects.filter(institute=request.tenant, batch=batch, ends_at__gt=timezone.now()).count(),
        'is_owner': request.membership.role == 'owner',
    })


@require_POST
@tenant_view('records')
def batch_lifecycle(request, batch_slug):
    batch = get_object_or_404(Batch, institute=request.tenant, slug=batch_slug)
    action = request.POST.get('action', '')
    if action == 'discontinue':
        closed_on = None
        raw_closed = (request.POST.get('closed_on') or '').strip()
        if raw_closed:
            try:
                closed_on = date_cls.fromisoformat(raw_closed)
            except ValueError:
                messages.error(request, 'Enter a valid billing end date.')
                return redirect('batch_detail', slug=request.tenant.slug, batch_slug=batch.slug)
        try:
            discontinue_batch(
                request.tenant,
                request.user,
                batch.pk,
                remove_future_sessions=bool(request.POST.get('remove_future_sessions')),
                unenroll_students=bool(request.POST.get('unenroll_students')),
                closed_on=closed_on,
                stop_future_billing=request.POST.get('stop_future_billing', '1') != '0',
            )
            messages.success(request, f'Batch "{batch.name}" marked as Discontinued and future recurring charges stopped.')
        except ValidationError as err:
            messages.error(request, '; '.join(err.messages))
        return redirect('batch_detail', slug=request.tenant.slug, batch_slug=batch.slug)
    if action == 'reactivate':
        try:
            reactivate_batch(request.tenant, request.user, batch.pk)
            messages.success(request, f'Batch "{batch.name}" reactivated.')
        except ValidationError as err:
            messages.error(request, '; '.join(err.messages))
        return redirect('batch_detail', slug=request.tenant.slug, batch_slug=batch.slug)
    if action == 'permanent_delete':
        if request.membership.role != 'owner':
            raise PermissionDenied
        try:
            name = permanently_delete_batch(
                request.tenant,
                request.user,
                batch.pk,
                confirm_name=request.POST.get('confirm_name', ''),
                confirm_purge=bool(request.POST.get('confirm_purge')),
            )
            messages.success(request, f'Permanently deleted batch "{name}".')
            return redirect('batches', slug=request.tenant.slug)
        except ValidationError as err:
            messages.error(request, '; '.join(err.messages))
            return redirect('batch_detail', slug=request.tenant.slug, batch_slug=batch.slug)
    raise Http404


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
    schedules = {}
    for s in BillingSchedule.objects.filter(institute=request.tenant, student_id__in=student_ids).filter(Q(batch=batch) | Q(batch__isnull=True)).order_by('-batch_id', 'pk'):
        if s.student_id not in schedules:
            schedules[s.student_id] = s
    fee_map = {}
    if 'finance' in request.permissions and student_ids:
        for inv in Invoice.objects.filter(institute=request.tenant, batch=batch, student_id__in=student_ids).prefetch_related('payments'):
            entry = fee_map.setdefault(inv.student_id, {'paid': Decimal('0'), 'pending': Decimal('0')})
            entry['paid'] += inv.paid
            entry['pending'] += inv.balance
    for e in enrollments:
        st = e.student
        sched = schedules.get(st.pk)
        fm = fee_map.get(st.pk, {'paid': Decimal('0'), 'pending': Decimal('0')})
        writer.writerow([
            'Student', st.code, st.name, st.phone, st.guardian,
            sched.cycle_summary if sched else '',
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

