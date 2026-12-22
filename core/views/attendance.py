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
from ..models import Institute, Membership, Subscription, Person, PersonStatusEvent, Batch, Enrollment, ClassSession, Attendance, AttendanceDisplayPreference, Invoice, Payment, AuditEvent, WhatsAppConnection, BillingSchedule, BillingWaiver, PaymentGatewayConnection, OnlinePaymentAttempt, PlatformPage, OfficialSiteConfig, PlatformAlert, Enquiry, AcademicYear, SubscriptionOrder, PlatformPlanConfig
from ..spreadsheet import build_xlsx_bytes
from ..forms import InstituteForm, SignupForm, PersonForm, TeacherForm, BatchForm, BatchQuickPersonForm, EnrollmentForm, SessionForm, InvoiceForm, PaymentForm, BillingScheduleForm, BillingWaiverForm, GatewaySetupForm, OnlineAmountForm, MemberForm, PlanForm, AttendanceFilter, AttendanceHistoryFilter, AttendanceDisplayForm, PublicFeeSearchForm, PublicFeeVerifyForm, WhatsAppConnectionForm, WhatsAppConsentForm, AnnouncementDraftForm, WhatsAppCampaignForm, InstituteSettingsForm, EnquiryForm, EnquiryUpdateForm, StudentImportForm, WeeklyScheduleForm, AcademicYearForm, SessionRolloverForm, SubscriptionCheckoutForm, PlatformProvisionForm, PlatformSubscriptionForm, PlatformPasswordResetForm, PlatformPageForm, OfficialSiteConfigForm, PlatformAlertForm, PlatformPlanConfigForm
from ..access import tenant_view
from ..services import add_months, setup_admission_billing, save_record, sync_person_batches, sync_batch_students, apply_batch_fee_to_student, delete_empty_batch, record_payment, confirm_payment, reject_payment, refund_payment, collect_split_payment, collect_selected_invoices, collect_student_payment, waive_invoice, record_prebilling_waiver, generate_due_invoices, generate_all_due_invoices, generate_weekly_sessions, import_students_csv, convert_enquiry_to_student, rollover_academic_year, submit_subscription_order, approve_subscription_order, create_online_attempt, settle_online_attempt, close_inactive_online_attempt, cancel_online_attempt, provision_institute_for_owner, lock_writable, audit
from ..online_gateway import PROVIDER_SPECS, build_upi_uri, connection_usable_in_runtime, decrypt_config, encrypt_config, encrypt_secret, get_active_connection, is_connection_ready, verify_cashfree_webhook, verify_phonepe_webhook, verify_webhook, gateway_ready
from ..gateways import SandboxGateway
from ..whatsapp import click_to_chat, build_whatsapp_queue, send_official_whatsapp_message, PACING_PRESETS
from ..storage import read_person_photo


from .common import *

__all__ = ['attendance', 'attendance_display', 'attendance_history', 'attendance_person_photo', 'schedule', 'schedule_recurring']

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
            selected_att_batch = form.cleaned_data.get('batch')
            att_qs = Attendance.objects.filter(institute=request.tenant, date=day)
            if selected_att_batch is not None:
                saved = {a.person_id: a.status for a in att_qs.filter(batch=selected_att_batch)}
            else:
                saved = {}
                for a in att_qs.order_by('pk'):
                    if a.batch_id is None or a.person_id not in saved:
                        saved[a.person_id] = a.status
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
                            if selected_att_batch is not None:
                                current_for_scope = saved.get(p.pk)
                            else:
                                current_for_scope = Attendance.objects.filter(institute=request.tenant, person=p, date=day, batch__isnull=True).values_list('status', flat=True).first()
                            if status == current_for_scope: continue
                            if selected_att_batch is not None:
                                obj, _ = Attendance.objects.update_or_create(
                                    institute=request.tenant, person=p, date=day, batch=selected_att_batch,
                                    defaults={'status': status, 'recorded_by': request.user},
                                )
                            else:
                                obj = Attendance.objects.filter(institute=request.tenant, person=p, date=day, batch__isnull=True).first()
                                if obj:
                                    obj.status = status
                                    obj.recorded_by = request.user
                                    obj.save(update_fields=['status', 'recorded_by', 'updated_at'])
                                else:
                                    obj = Attendance.objects.create(
                                        institute=request.tenant, person=p, date=day, batch=None,
                                        status=status, recorded_by=request.user,
                                    )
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
                    if selected_att_batch is not None:
                        saved = {a.person_id: a.status for a in Attendance.objects.filter(institute=request.tenant, date=day, batch=selected_att_batch)}
                    else:
                        saved = {a.person_id: a.status for a in Attendance.objects.filter(institute=request.tenant, date=day, batch__isnull=True)}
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
    people_qs = Person.objects.filter(institute=request.tenant)
    if kind:
        people_qs = people_qs.filter(kind=kind)
    all_people = list(people_qs)
    all_person_ids = {person.pk for person in all_people}
    records = list(Attendance.objects.filter(institute=request.tenant, date__range=(start, end), person_id__in=all_person_ids).select_related('batch').order_by('date', 'pk'))
    recorded_ids = {record.person_id for record in records}

    # Historical roster includes anyone with saved marks in [start, end] OR active during [start, end].
    events_by_person = {}
    for ev in PersonStatusEvent.objects.filter(institute=request.tenant, person_id__in=all_person_ids).order_by('changed_at', 'pk'):
        events_by_person.setdefault(ev.person_id, []).append(ev)

    def _active_during_period(person):
        if person.pk in recorded_ids:
            return True
        if person.joined_on and person.joined_on > end:
            return False
        evs = events_by_person.get(person.pk)
        if not evs:
            return bool(person.active)
        # Reconstruct active status across [start, end]
        prior = [e for e in evs if timezone.localtime(e.changed_at).date() < start]
        in_win = [e for e in evs if start <= timezone.localtime(e.changed_at).date() <= end]
        if any(e.active for e in in_win):
            return True
        if prior:
            return bool(prior[-1].active)
        # Only inactive transition during [start, end] -> was active before transitioning
        return any(not e.active for e in in_win) or bool(person.active)

    people = [person for person in all_people if _active_during_period(person)]
    people_ids = {person.pk for person in people}
    records_by_pd = {}
    records_by_person = {}
    for record in records:
        records_by_pd.setdefault((record.person_id, record.date), []).append(record)
        records_by_person.setdefault(record.person_id, []).append(record)

    batches_qs = list(Batch.objects.filter(institute=request.tenant).select_related('teacher').prefetch_related('additional_teachers', 'staff_members', 'enrollments').order_by('pk'))
    legacy_primary_batch = {}
    batch_member_ids = {}
    for batch in batches_qs:
        enrolled_in_period = {row.student_id for row in batch.enrollments.all() if not row.enrolled_on or row.enrolled_on <= end}
        ids = ({batch.teacher_id} if batch.teacher_id else set()) | {person.pk for person in batch.additional_teachers.all()} | {person.pk for person in batch.staff_members.all()} | enrolled_in_period
        ids &= people_ids
        # Also include anyone whose saved attendance in [start, end] is tagged with this batch (e.g. transferred/discontinued)
        ids |= {record.person_id for record in records if record.batch_id == batch.pk and record.person_id in people_ids}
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
        if selected:
            cells = [{'day': day, 'status': batch_lookup.get((person.pk, day), '')} for day in days]
            p_records = [r for r in records_by_person.get(person.pk, []) if r.batch_id == selected.pk or (r.batch_id is None and legacy_primary_batch.get(person.pk) == selected.pk)]
        else:
            cells = []
            for day in days:
                day_recs = records_by_pd.get((person.pk, day), [])
                if not day_recs:
                    cells.append({'day': day, 'status': ''})
                elif len(day_recs) == 1:
                    cells.append({'day': day, 'status': day_recs[0].status})
                else:
                    # Multi-batch marks on the same date: preserve visibility by surfacing worst mark if mixed
                    statuses = [r.status for r in day_recs]
                    if 'absent' in statuses:
                        pick = 'absent'
                    elif 'late' in statuses:
                        pick = 'late'
                    elif 'excused' in statuses:
                        pick = 'excused'
                    else:
                        pick = 'present'
                    cells.append({'day': day, 'status': pick})
            p_records = records_by_person.get(person.pk, [])
        present_count = sum(r.status == 'present' for r in p_records)
        late_count = sum(r.status == 'late' for r in p_records)
        absent_count = sum(r.status == 'absent' for r in p_records)
        excused_count = sum(r.status == 'excused' for r in p_records)
        attended_count = present_count + late_count
        marked_count = len(p_records)
        rate = round(100 * attended_count / marked_count) if marked_count else None
        tone = 'neutral' if rate is None else ('success' if rate >= 75 else ('warning' if rate >= 50 else 'danger'))
        detail.append({
            'person': person,
            'cells': cells,
            'present': present_count,
            'late': late_count,
            'absent': absent_count,
            'excused': excused_count,
            'attended': attended_count,
            'marked': marked_count,
            'rate': rate,
            'tone': tone,
        })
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
        'back_url': reverse('attendance', kwargs={'slug': request.tenant.slug}),
        'back_label': 'Back to attendance',
    })

