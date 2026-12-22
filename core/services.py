"""Business writes: tenant checks, locking, validation and audit in one transaction."""
import csv
import io
import re
import uuid
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from datetime import date, datetime, timedelta
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.text import slugify
from .models import Institute, Membership, Subscription, Person, PersonStatusEvent, Batch, BatchFeeInstallment, Enrollment, ClassSession, Attendance, Invoice, Payment, PaymentCollection, AuditEvent, BillingSchedule, BillingWaiver, PaymentGatewayConnection, OnlinePaymentAttempt, GatewayWebhookEvent, Enquiry, AcademicYear, SubscriptionOrder
from .spreadsheet import read_spreadsheet_rows
from .online_gateway import connection_usable_in_runtime, create_checkout, create_payment_link, fetch_paid_link, fetch_closed_link, cancel_payment_link, verify_connection_attempt_status, cancel_connection_attempt, gateway_ready, get_active_connection, is_connection_ready

def add_months(first, count):
    month = first.year * 12 + first.month - 1 + count
    return date(month // 12, month % 12 + 1, 1)

@transaction.atomic
def record_prebilling_waiver(tenant, user, schedule_id, starts_on, ends_on, reason):
    lock_writable(tenant)
    schedule = BillingSchedule.objects.select_for_update().select_related('student').get(pk=schedule_id, institute=tenant)
    if BillingWaiver.objects.filter(schedule=schedule).exists():
        raise ValidationError('A pre-billing waiver is already recorded for this student.')
    waiver = BillingWaiver(institute=tenant, schedule=schedule, starts_on=starts_on, ends_on=ends_on, reason=reason.strip(), recorded_by=user)
    waiver.full_clean()
    waiver.save()
    audit(tenant, user, 'pre-billing fee waiver recorded', waiver)
    return waiver

def parse_month_str(raw):
    """Parse 'YYYY-MM' or 'YYYY-MM-DD' into the 1st of that month."""
    text = (raw or '').strip()
    m = re.fullmatch(r'(\d{4})-(\d{1,2})(?:-\d{1,2})?', text)
    if not m:
        raise ValidationError(f'Invalid month "{text}". Use YYYY-MM format.')
    yr, mo = int(m.group(1)), int(m.group(2))
    if not (2000 <= yr <= 2100 and 1 <= mo <= 12):
        raise ValidationError(f'Month "{text}" is out of supported range.')
    return date(yr, mo, 1)


def build_selected_months_plan(installments, *, starts_on=None, target_total=None, due_day_override=None, batch_due_day=1):
    """Normalize and optionally filter/scale a batch's selected-month installments for a student."""
    normalized = []
    for inst in installments:
        if isinstance(inst, BatchFeeInstallment):
            m_date = inst.billing_month.replace(day=1)
            amt = inst.amount
            d_day = inst.due_day if inst.due_day else batch_due_day
            lbl = (inst.label or '').strip()
        else:
            m_raw = inst.get('billing_month') or inst.get('month') or ''
            m_date = m_raw.replace(day=1) if isinstance(m_raw, date) else parse_month_str(str(m_raw))
            amt = Decimal(str(inst['amount']))
            raw_dd = inst.get('due_day')
            d_day = int(raw_dd) if raw_dd not in (None, '', 0) else batch_due_day
            lbl = (inst.get('label') or '').strip()
        if due_day_override is not None:
            d_day = int(due_day_override)
        d_day = min(max(int(d_day or 1), 1), 28)
        if amt <= 0:
            continue
        normalized.append({'month_date': m_date, 'amount': amt, 'due_day': d_day, 'label': lbl})
    normalized.sort(key=lambda item: item['month_date'])
    if starts_on is not None:
        cutoff = starts_on.replace(day=1)
        normalized = [item for item in normalized if item['month_date'] >= cutoff]
    if not normalized:
        return [], Decimal('0'), None
    orig_total = sum((item['amount'] for item in normalized), Decimal('0'))
    if target_total is not None:
        target_dec = Decimal(str(target_total)).quantize(Decimal('0.01'))
        if target_dec <= 0:
            raise ValidationError('Total fee must be greater than zero.')
        if target_dec != orig_total and orig_total > 0:
            scaled_amounts = []
            running = Decimal('0')
            for item in normalized[:-1]:
                part = (item['amount'] * target_dec / orig_total).quantize(Decimal('0.01'), rounding=ROUND_DOWN)
                if part <= Decimal('0'):
                    part = Decimal('0.01')
                scaled_amounts.append(part)
                running += part
            last_part = target_dec - running
            if last_part <= Decimal('0'):
                # Fall back to equal integer-like distribution if extreme scaling underflowed
                count = len(normalized)
                even = (target_dec / count).quantize(Decimal('0.01'), rounding=ROUND_DOWN)
                if even <= Decimal('0'):
                    even = Decimal('0.01')
                scaled_amounts = [even] * (count - 1)
                last_part = target_dec - even * (count - 1)
                if last_part <= Decimal('0'):
                    raise ValidationError('Discounted total is too small to split across the remaining installments.')
            scaled_amounts.append(last_part)
            for item, new_amt in zip(normalized, scaled_amounts):
                item['amount'] = new_amt
    plan = [
        {
            'month': item['month_date'].isoformat(),
            'amount': f"{item['amount'].quantize(Decimal('0.01'))}",
            'due_day': item['due_day'],
            'label': item['label'],
        }
        for item in normalized
    ]
    total = sum((Decimal(entry['amount']) for entry in plan), Decimal('0'))
    return plan, total, normalized[0]['month_date']


@transaction.atomic
def save_batch_installments(batch, rows, tenant, user):
    """Persist selected-month installment rows on a batch and sync batch.default_fee."""
    lock_writable(tenant)
    BatchFeeInstallment.objects.filter(institute=tenant, batch=batch).delete()
    if batch.fee_cycle != 'selected_months':
        return Decimal('0')
    if not rows:
        raise ValidationError('Choose at least one collection month and fee amount for Selected months.')
    seen_months = set()
    total = Decimal('0')
    for row in rows:
        m_date = row['billing_month'].replace(day=1)
        if m_date in seen_months:
            raise ValidationError(f'Duplicate month {m_date:%b %Y} in selected months.')
        seen_months.add(m_date)
        amt = Decimal(str(row['amount'])).quantize(Decimal('0.01'))
        if amt <= 0:
            raise ValidationError(f'Amount for {m_date:%b %Y} must be greater than zero.')
        dd = row.get('due_day')
        inst = BatchFeeInstallment(
            institute=tenant,
            batch=batch,
            billing_month=m_date,
            amount=amt,
            due_day=int(dd) if dd not in (None, '') else None,
            label=(row.get('label') or '').strip()[:80],
        )
        inst.full_clean()
        inst.save()
        total += amt
    batch.default_fee = total.quantize(Decimal('0.01'))
    batch.save(update_fields=['default_fee'])
    audit(tenant, user, 'batch selected months saved', batch)
    return total


def _selected_month_entry_desc(schedule, entry, idx, total_inst, period):
    batch_prefix = f'{schedule.batch.name} · ' if schedule.batch else ''
    custom_lbl = (entry.get('label') or '').strip()
    desc = (
        f'{batch_prefix}{custom_lbl} ({period:%b %Y})'
        if custom_lbl
        else f'{batch_prefix}Installment {idx}/{total_inst} · {period:%b %Y}'
    )
    return desc[:180]


def preview_selected_months_reconciliation(tenant, schedule, new_plan):
    """Compare existing scheduled invoices against an updated selected-months plan."""
    if not schedule or not schedule.pk:
        return {
            'removed_reconcilable': [],
            'removed_preserved': [],
            'updated_untouched': [],
            'updated_preserved': [],
            'added_months': sorted(new_plan or [], key=lambda x: x.get('month', '')),
            'has_changes': bool(new_plan),
        }
    plan_sorted = sorted(new_plan or [], key=lambda x: x.get('month', ''))
    total_inst = len(plan_sorted)
    new_by_period = {}
    for idx, entry in enumerate(plan_sorted, start=1):
        period = date.fromisoformat(entry['month']).replace(day=1)
        new_by_period[period] = (idx, entry)

    existing_invs = list(
        Invoice.objects.filter(institute=tenant, billing_schedule=schedule)
        .select_related('batch')
        .prefetch_related('payments', 'online_attempts')
        .order_by('period_start', 'pk')
    )
    blocking_inv_ids = set(
        OnlinePaymentAttempt.objects.filter(
            institute=tenant,
            invoice_id__in=[i.pk for i in existing_invs],
            status__in=['creating', 'pending', 'reconcile'],
        ).values_list('invoice_id', flat=True)
    )
    existing_periods = set()
    removed_reconcilable = []
    removed_preserved = []
    updated_untouched = []
    updated_preserved = []

    for inv in existing_invs:
        if inv.period_start:
            existing_periods.add(inv.period_start)
        untouched = (
            inv.paid == Decimal('0')
            and inv.pending_confirmation_amount == Decimal('0')
            and inv.pk not in blocking_inv_ids
        )
        if inv.period_start not in new_by_period:
            if inv.waived:
                continue
            if untouched:
                removed_reconcilable.append(inv)
            else:
                removed_preserved.append(inv)
        else:
            idx, entry = new_by_period[inv.period_start]
            d_day = min(max(int(entry.get('due_day') or schedule.due_day or 1), 1), 28)
            new_amt = Decimal(str(entry['amount'])).quantize(Decimal('0.01'))
            new_due = inv.period_start + timedelta(days=d_day - 1)
            new_desc = _selected_month_entry_desc(schedule, entry, idx, total_inst, inv.period_start)
            changed = inv.waived or inv.amount != new_amt or inv.due_date != new_due or inv.description != new_desc
            if changed:
                if untouched:
                    updated_untouched.append({
                        'invoice': inv,
                        'amount': new_amt,
                        'due_date': new_due,
                        'description': new_desc,
                        'was_waived': inv.waived,
                    })
                else:
                    updated_preserved.append({
                        'invoice': inv,
                        'requested_amount': new_amt,
                        'requested_due_date': new_due,
                    })

    added_months = [
        entry for period, (_, entry) in sorted(new_by_period.items())
        if period not in existing_periods
    ]
    return {
        'removed_reconcilable': removed_reconcilable,
        'removed_preserved': removed_preserved,
        'updated_untouched': updated_untouched,
        'updated_preserved': updated_preserved,
        'added_months': added_months,
        'has_changes': bool(removed_reconcilable or updated_untouched or added_months),
    }


@transaction.atomic
def reconcile_selected_months_schedule(tenant, user, schedule, new_plan, *, reconcile_removed=True):
    """Apply selected-months plan diffs safely: reconcile untouched future bills, preserve paid history."""
    lock_writable(tenant)
    schedule = BillingSchedule.objects.select_for_update().select_related('student', 'batch').get(pk=schedule.pk, institute=tenant)
    diff = preview_selected_months_reconciliation(tenant, schedule, new_plan)
    now = timezone.now()
    actor_name = ((user.get_full_name() or user.username).strip() if user else 'Admin')
    if reconcile_removed:
        for inv in diff['removed_reconcilable']:
            inv.waived = True
            inv.waived_reason = f'Replaced on fee plan update (by {actor_name})'[:240]
            inv.waived_by = user
            inv.waived_at = now
            inv.save(update_fields=['waived', 'waived_reason', 'waived_by', 'waived_at'])
            audit(tenant, user, 'fee plan installment reconciled', inv)
    for upd in diff['updated_untouched']:
        inv = upd['invoice']
        inv.amount = upd['amount']
        inv.due_date = upd['due_date']
        inv.description = upd['description']
        update_fields = ['amount', 'due_date', 'description']
        if upd['was_waived']:
            inv.waived = False
            inv.waived_reason = ''
            inv.waived_by = None
            inv.waived_at = None
            update_fields.extend(['waived', 'waived_reason', 'waived_by', 'waived_at'])
        inv.full_clean()
        inv.save(update_fields=update_fields)
        audit(tenant, user, 'fee plan installment updated', inv)
    return diff


@transaction.atomic
def generate_due_invoices(tenant, user, schedule_id, *, through=None):
    lock_writable(tenant)
    schedule = BillingSchedule.objects.select_for_update().select_related('student', 'batch').get(pk=schedule_id, institute=tenant)
    if not schedule.active or not schedule.student.active: raise ValidationError('Activate the student and billing schedule first.')
    if schedule.batch_id and not schedule.batch.active and not schedule.ends_on and not schedule.batch.closed_on:
        raise ValidationError('This batch is discontinued.')
    end_candidates = [d for d in (schedule.ends_on, schedule.batch.closed_on if schedule.batch_id else None) if d is not None]
    effective_end = min(end_candidates) if end_candidates else None
    through = through or timezone.localdate()
    if schedule.schedule_mode != 'selected_months' and through > timezone.localdate():
        raise ValidationError('Future billing periods cannot be generated yet.')
    if schedule.batch_id:
        attributed_batch_id = schedule.batch_id
    else:
        student_batch_ids = list(Enrollment.objects.filter(institute=tenant, student=schedule.student, batch__active=True).values_list('batch_id', flat=True))
        attributed_batch_id = student_batch_ids[0] if len(student_batch_ids) == 1 else None
    count = 0
    if schedule.schedule_mode == 'selected_months':
        plan = sorted(schedule.selected_months_plan or [], key=lambda x: x.get('month', ''))
        total_inst = len(plan)
        for idx, entry in enumerate(plan, start=1):
            period = date.fromisoformat(entry['month']).replace(day=1)
            if effective_end is not None and period > effective_end:
                continue
            next_period = add_months(period, 1)
            d_day = min(max(int(entry.get('due_day') or schedule.due_day or 1), 1), 28)
            inv_amt = Decimal(str(entry['amount'])).quantize(Decimal('0.01'))
            if not Invoice.objects.filter(institute=tenant, billing_schedule=schedule, period_start=period).exists():
                desc = _selected_month_entry_desc(schedule, entry, idx, total_inst, period)
                obj = Invoice(
                    institute=tenant,
                    student=schedule.student,
                    batch_id=attributed_batch_id,
                    billing_schedule=schedule,
                    period_start=period,
                    period_end=next_period - timedelta(days=1),
                    description=desc,
                    amount=inv_amt,
                    due_date=period + timedelta(days=d_day - 1),
                )
                obj.full_clean()
                obj.save()
                audit(tenant, user, 'fee period invoiced', obj)
                count += 1
        return count
    period = schedule.starts_on
    for _ in range(120):
        if period > through: return count
        if effective_end is not None and period > effective_end: return count
        next_period = add_months(period, schedule.interval_months)
        if not Invoice.objects.filter(institute=tenant, billing_schedule=schedule, period_start=period).exists():
            period_label = f'{period:%b %Y}' if schedule.interval_months == 1 else f'{period:%b %Y}–{next_period - timedelta(days=1):%b %Y}'
            desc = f'{schedule.batch.name} · {period_label}' if schedule.batch else f'Tuition · {period_label}'
            obj = Invoice(institute=tenant, student=schedule.student, batch_id=attributed_batch_id, billing_schedule=schedule,
                          period_start=period, period_end=next_period - timedelta(days=1),
                          description=desc[:180],
                          amount=schedule.amount, due_date=period + timedelta(days=schedule.due_day - 1))
            obj.full_clean()
            obj.save()
            audit(tenant, user, 'fee period invoiced', obj)
            count += 1
        period = next_period
    if period > through or (effective_end is not None and period > effective_end): return count
    raise ValidationError('Schedule is more than 120 periods behind. Move its start date forward with the centre.')

@transaction.atomic
def generate_all_due_invoices(tenant, user, *, through=None):
    """Generate all due recurring invoices for active schedules in the institute."""
    lock_writable(tenant)
    through = through or timezone.localdate()
    if through > timezone.localdate():
        raise ValidationError('Future billing periods cannot be generated yet.')
    schedule_ids = list(
        BillingSchedule.objects.filter(institute=tenant, active=True, student__active=True)
        .exclude(batch__active=False)
        .values_list('pk', flat=True)
    )
    total = 0
    for schedule_id in schedule_ids:
        total += generate_due_invoices(tenant, user, schedule_id, through=through)
    return total, len(schedule_ids)

def audit(tenant, user, action, obj):
    AuditEvent.objects.create(institute=tenant, actor=user, action=action, object_type=type(obj).__name__, object_id=str(obj.pk))

def lock_writable(tenant):
    Institute.objects.select_for_update().get(pk=tenant.pk)
    # Re-read after locking: related-object caches may contain stale entitlement.
    tenant.subscription = Subscription.objects.get(institute=tenant)
    if not tenant.subscription.writable:
        raise ValidationError('Your subscription is read-only. Contact the institute owner.')

@transaction.atomic
def save_record(obj, tenant, user, *, code_prefix=None):
    lock_writable(tenant)
    if obj.pk and obj.institute_id != tenant.pk:
        raise ValidationError('Cannot move records between institutes.')
    obj.institute = tenant
    is_new = obj.pk is None
    if isinstance(obj, Person) and is_new and (code_prefix is not None or not obj.code):
        prefix = (code_prefix or tenant.person_code_prefix).upper()
        if not re.fullmatch(r'[A-Z]{1,8}', prefix): raise ValidationError('Use 1–8 letters for the centre code prefix.')
        numbers = [int(code[len(prefix):]) for code in Person.objects.filter(institute=tenant, code__startswith=prefix).values_list('code', flat=True) if re.fullmatch(re.escape(prefix) + r'\d+', code)]
        obj.code = f'{prefix}{max(numbers, default=0) + 1:03d}'
        if tenant.person_code_prefix != prefix:
            tenant.person_code_prefix = prefix
            tenant.save(update_fields=['person_code_prefix'])
    if isinstance(obj, Person) and obj.kind == 'student' and obj.active:
        count = Person.objects.filter(institute=tenant, kind='student', active=True).exclude(pk=obj.pk).count()
        if count >= tenant.subscription.student_limit: raise ValidationError('Active student limit reached for this plan.')
    if isinstance(obj, Batch) and not is_new:
        old = Batch.objects.get(pk=obj.pk, institute=tenant)
        if old.teacher_id != obj.teacher_id and old.sessions.filter(ends_at__gt=timezone.now()).exists():
            raise ValidationError('Remove future sessions before changing the batch teacher.')
        if not obj.active and old.sessions.filter(ends_at__gt=timezone.now()).exists():
            raise ValidationError('Remove future sessions before marking this batch inactive.')
        if old.active and not obj.active:
            obj.closed_on = obj.closed_on or timezone.localdate()
        elif not old.active and obj.active:
            obj.closed_on = None
    if isinstance(obj, Person) and not is_new:
        old = Person.objects.get(pk=obj.pk, institute=tenant)
        if old.kind != obj.kind and (obj.enrollments.exists() or obj.teaching_batches.exists() or obj.additional_teaching_batches.exists() or obj.staff_batches.exists() or obj.invoices.exists() or BillingSchedule.objects.filter(student=obj).exists() or Attendance.objects.filter(person=obj).exists()):
            raise ValidationError('A person with linked records cannot change type.')
        if not obj.active and obj.teaching_batches.filter(active=True, sessions__ends_at__gt=timezone.now()).exists():
            raise ValidationError('Reassign or remove future sessions on active batches before marking this lead teacher inactive.')
        if obj.kind == 'student':
            waiver = BillingWaiver.objects.filter(institute=tenant, schedule__student=obj).first()
            if waiver and obj.joined_on and waiver.starts_on < obj.joined_on:
                raise ValidationError('Joining date cannot be later than an existing pre-billing tuition waiver.')
    if isinstance(obj, Enrollment):
        if not obj.student.active or not obj.batch.active: raise ValidationError('Student and batch must be active.')
    obj.full_clean()
    if isinstance(obj, ClassSession):
        if not obj.batch.active: raise ValidationError('Choose an active batch.')
        validate_session_conflicts(obj, tenant)
        obj.room = obj.room.strip()
    obj.save()
    if isinstance(obj, Batch) and not is_new and old.active and not obj.active:
        _close_batch_billing(tenant, user, obj, obj.closed_on or timezone.localdate(), reason='Batch discontinued')
    if isinstance(obj, Person):
        from .storage import apply_pending_person_photo
        apply_pending_person_photo(obj)
        if is_new or old.active != obj.active:
            PersonStatusEvent.objects.create(institute=tenant, person=obj, active=obj.active, changed_by=user)
    audit(tenant, user, 'created' if is_new else 'updated', obj)
    return obj

def validate_session_conflicts(session, tenant):
    conflicts = ClassSession.objects.filter(institute=tenant, starts_at__lt=session.ends_at, ends_at__gt=session.starts_at).exclude(pk=session.pk)
    teacher_ids = {session.batch.teacher_id} | set(session.batch.additional_teachers.values_list('pk', flat=True))
    room_name = (session.room or '').strip().lower()
    for existing in conflicts.select_related('batch').prefetch_related('batch__additional_teachers'):
        assigned = {existing.batch.teacher_id} | {p.pk for p in existing.batch.additional_teachers.all()}
        same_room = bool(room_name) and (existing.room or '').strip().lower() == room_name
        if existing.batch_id == session.batch_id or same_room or teacher_ids & assigned:
            raise ValidationError('This time overlaps another session for the batch, teacher, or room.')

def sync_person_batches(person, batches, tenant, user):
    """Call inside the same transaction as save_record(person)."""
    selected = {batch.pk for batch in batches}
    if any(batch.institute_id != tenant.pk for batch in batches): raise ValidationError('A batch belongs to another institute.')
    if person.kind == 'student':
        existing = {row.batch_id: row for row in Enrollment.objects.filter(institute=tenant, student=person)}
        for batch_id in selected - existing.keys():
            if not person.active or not Batch.objects.filter(pk=batch_id, institute=tenant, active=True).exists(): raise ValidationError('Student and batch must be active for a new enrollment.')
            row = Enrollment(institute=tenant, batch_id=batch_id, student=person)
            row.full_clean()
            row.save()
            audit(tenant, user, 'enrolled', row)
        for batch_id in existing.keys() - selected:
            audit(tenant, user, 'unenrolled', existing[batch_id])
            existing[batch_id].delete()
    elif person.kind == 'teacher':
        primary = set(person.teaching_batches.values_list('pk', flat=True))
        if not primary.issubset(selected): raise ValidationError('Change a lead teacher from the batch edit page first.')
        current = set(person.additional_teaching_batches.values_list('pk', flat=True))
        for batch in Batch.objects.filter(institute=tenant, pk__in=selected - primary - current):
            if not person.active or not batch.active: raise ValidationError('Teacher and batch must be active for a new assignment.')
            batch.additional_teachers.add(person)
            for session in batch.sessions.filter(ends_at__gt=timezone.now()): validate_session_conflicts(session, tenant)
        for batch in Batch.objects.filter(institute=tenant, pk__in=current - selected): batch.additional_teachers.remove(person)
    else:
        current = set(person.staff_batches.values_list('pk', flat=True))
        for batch in Batch.objects.filter(institute=tenant, pk__in=selected - current):
            if not person.active or not batch.active: raise ValidationError('Staff member and batch must be active for a new assignment.')
            batch.staff_members.add(person)
        for batch in Batch.objects.filter(institute=tenant, pk__in=current - selected): batch.staff_members.remove(person)

@transaction.atomic
def setup_admission_billing(tenant, user, student, amount, interval_months, start_mode='this_month', *, starts_on=None, due_day=None, batch=None, selected_months_plan=None, generate_now=True):
    """Create or update an active BillingSchedule at student admission and generate due bill if starting now."""
    lock_writable(tenant)
    is_selected = bool(selected_months_plan)
    if not is_selected and (not amount or amount <= 0 or interval_months not in (1, 2, 3)):
        return None
    batches = [batch] if batch else list(Batch.objects.filter(institute=tenant, enrollments__student=student).order_by('pk'))
    if due_day is not None:
        resolved_due_day = min(max(int(due_day), 1), 28)
    else:
        resolved_due_day = min(max(int(batches[0].due_day if batches else 1), 1), 28)
    anchor = student.joined_on or timezone.localdate()
    if is_selected:
        plan_total = sum((Decimal(str(item['amount'])) for item in selected_months_plan), Decimal('0'))
        resolved_starts_on = min(date.fromisoformat(item['month']).replace(day=1) for item in selected_months_plan)
        schedule_mode = 'selected_months'
        resolved_amount = plan_total
        resolved_interval = 1
    else:
        if starts_on is not None:
            resolved_starts_on = starts_on.replace(day=1)
        else:
            resolved_starts_on = add_months(anchor.replace(day=1), 1) if start_mode == 'next_month' else anchor.replace(day=1)
        schedule_mode = 'recurring'
        resolved_amount = amount
        resolved_interval = interval_months
    if batch is not None:
        sched = BillingSchedule.objects.filter(institute=tenant, student=student, batch=batch).first()
    else:
        sched = BillingSchedule.objects.filter(institute=tenant, student=student, batch__isnull=True).first()
    if sched is None:
        sched = BillingSchedule(
            institute=tenant,
            student=student,
            batch=batch,
            schedule_mode=schedule_mode,
            selected_months_plan=selected_months_plan or [],
            amount=resolved_amount,
            interval_months=resolved_interval,
            starts_on=resolved_starts_on,
            due_day=resolved_due_day,
            active=True,
        )
        sched.full_clean()
        sched.save()
        audit(tenant, user, 'fee plan created at admission', sched)
    else:
        sched.schedule_mode = schedule_mode
        sched.selected_months_plan = selected_months_plan or []
        sched.amount = resolved_amount
        sched.interval_months = resolved_interval
        sched.starts_on = resolved_starts_on
        sched.due_day = resolved_due_day
        sched.active = True
        sched.full_clean()
        sched.save()
    if generate_now:
        if schedule_mode == 'selected_months' or (resolved_starts_on <= timezone.localdate() and (starts_on is not None or start_mode != 'next_month')):
            generate_due_invoices(tenant, user, sched.pk)
    return sched


def apply_batch_fee_to_student(batch, student, tenant, user, *, force=False, target_total=None, starts_on=None, due_day=None, generate_now=False):
    if batch.fee_cycle == 'none':
        return None
    existing_batch = BillingSchedule.objects.filter(institute=tenant, student=student, batch=batch).first()
    legacy_general = BillingSchedule.objects.filter(institute=tenant, student=student, batch__isnull=True).first()
    existing = existing_batch or (legacy_general if force or not BillingSchedule.objects.filter(institute=tenant, student=student).exists() else legacy_general)
    if existing and not force:
        return existing
    today = timezone.localdate()
    batch_due_day = min(max(int(due_day if due_day is not None else (batch.due_day or 1)), 1), 28)

    if batch.fee_cycle == 'selected_months':
        insts = list(batch.fee_installments.order_by('billing_month', 'pk'))
        if not insts:
            return None
        anchor = (starts_on or student.joined_on or today).replace(day=1)
        plan, total_amt, earliest = build_selected_months_plan(
            insts,
            starts_on=anchor,
            target_total=target_total,
            due_day_override=due_day,
            batch_due_day=batch.due_day or 1,
        )
        if not plan:
            return None
        target_sched = existing_batch or (legacy_general if force else None)
        if target_sched:
            target_sched.batch = batch
            target_sched.schedule_mode = 'selected_months'
            target_sched.selected_months_plan = plan
            target_sched.amount = total_amt
            target_sched.interval_months = 1
            target_sched.starts_on = earliest
            target_sched.due_day = batch_due_day
            target_sched.ends_on = None
            target_sched.active = True
            target_sched.full_clean()
            target_sched.save()
            reconcile_selected_months_schedule(tenant, user, target_sched, plan, reconcile_removed=True)
            audit(tenant, user, f'billing schedule updated to batch {batch.fee_cycle}', target_sched)
            sched = target_sched
        else:
            sched = BillingSchedule(
                institute=tenant,
                student=student,
                batch=batch,
                schedule_mode='selected_months',
                selected_months_plan=plan,
                amount=total_amt,
                interval_months=1,
                starts_on=earliest,
                due_day=batch_due_day,
                active=True,
            )
            sched.full_clean()
            sched.save()
            audit(tenant, user, f'billing schedule created from batch {batch.fee_cycle}', sched)
        generate_due_invoices(tenant, user, sched.pk)
        return sched

    interval = batch.fee_interval_months
    eff_amount = Decimal(str(target_total)) if (target_total and Decimal(str(target_total)) > 0) else batch.default_fee
    if not interval or not eff_amount:
        return None
    anchor_month = (starts_on or today).replace(day=1)
    target_sched = existing_batch or (legacy_general if force else None)
    if target_sched:
        target_sched.batch = batch
        target_sched.schedule_mode = 'recurring'
        target_sched.selected_months_plan = []
        target_sched.amount = eff_amount
        target_sched.interval_months = interval
        target_sched.due_day = batch_due_day
        target_sched.ends_on = None
        target_sched.active = True
        target_sched.full_clean()
        target_sched.save()
        audit(tenant, user, f'billing schedule updated to batch {batch.fee_cycle}', target_sched)
        if generate_now and target_sched.starts_on <= today:
            generate_due_invoices(tenant, user, target_sched.pk)
        return target_sched
    sched = BillingSchedule(
        institute=tenant,
        student=student,
        batch=batch,
        schedule_mode='recurring',
        selected_months_plan=[],
        amount=eff_amount,
        interval_months=interval,
        starts_on=anchor_month,
        due_day=batch_due_day,
        active=True,
    )
    sched.full_clean()
    sched.save()
    audit(tenant, user, f'billing schedule created from batch {batch.fee_cycle}', sched)
    if generate_now and sched.starts_on <= today:
        generate_due_invoices(tenant, user, sched.pk)
    return sched


@transaction.atomic
def sync_batch_fee_to_enrolled_students(batch, tenant, user, *, generate_now=True):
    """Apply the batch's fee schedule to all active enrolled students without altering other batches."""
    lock_writable(tenant)
    if batch.fee_cycle == 'none':
        return 0
    enrollments = list(Enrollment.objects.filter(institute=tenant, batch=batch, student__active=True).select_related('student'))
    updated = 0
    for enr in enrollments:
        sched = apply_batch_fee_to_student(batch, enr.student, tenant, user, force=True, generate_now=generate_now)
        if sched:
            updated += 1
    return updated

def sync_batch_students(batch, students, tenant, user):
    selected = {student.pk for student in students}
    if any(student.institute_id != tenant.pk or student.kind != 'student' for student in students): raise ValidationError('Choose students from this institute.')
    existing = {row.student_id: row for row in Enrollment.objects.filter(institute=tenant, batch=batch)}
    for student_id in selected - existing.keys():
        if not batch.active or not Person.objects.filter(pk=student_id, institute=tenant, active=True).exists(): raise ValidationError('Student and batch must be active for a new enrollment.')
        row = Enrollment(institute=tenant, batch=batch, student_id=student_id)
        row.full_clean()
        row.save()
        audit(tenant, user, 'enrolled', row)
        apply_batch_fee_to_student(batch, row.student, tenant, user, force=False)
    for student_id in existing.keys() - selected:
        audit(tenant, user, 'unenrolled', existing[student_id])
        existing[student_id].delete()

@transaction.atomic
def delete_empty_batch(tenant, user, batch_id):
    """Delete only a batch that has no enrollment or class history."""
    lock_writable(tenant)
    batch = Batch.objects.select_for_update().get(pk=batch_id, institute=tenant)
    if batch.enrollments.exists() or batch.sessions.exists():
        raise ValidationError('Remove all enrollments and class sessions before deleting this batch.')
    audit(tenant, user, 'deleted', batch)
    batch.delete()


def get_person_delete_impact(tenant, person):
    """Summarize linked records that would be permanently deleted with this person."""
    inv_qs = Invoice.objects.filter(institute=tenant, student=person)
    inv_ids = list(inv_qs.values_list('pk', flat=True))
    payments_count = Payment.objects.filter(institute=tenant, invoice_id__in=inv_ids).count() if inv_ids else 0
    enrollments_count = Enrollment.objects.filter(institute=tenant, student=person).count()
    attendance_count = Attendance.objects.filter(institute=tenant, person=person).count()
    schedule_count = BillingSchedule.objects.filter(institute=tenant, student=person).count()
    teaching_batches_count = Batch.objects.filter(institute=tenant, teacher=person).count()
    extra_teaching_count = person.additional_teaching_batches.filter(institute=tenant).count()
    staff_batches_count = person.staff_batches.filter(institute=tenant).count()
    team_logins_count = Membership.objects.filter(institute=tenant, person=person).exclude(role='owner').count()
    has_history = bool(inv_ids or payments_count or attendance_count or schedule_count or teaching_batches_count)
    return {
        'enrollments': enrollments_count,
        'attendance': attendance_count,
        'invoices': len(inv_ids),
        'payments': payments_count,
        'billing_schedules': schedule_count,
        'teaching_batches': teaching_batches_count,
        'extra_teaching_batches': extra_teaching_count,
        'staff_batches': staff_batches_count,
        'team_logins': team_logins_count,
        'has_history': has_history,
    }


@transaction.atomic
def discontinue_person(
    tenant, user, person_id, *,
    reason='', unenroll_batches=True, waive_unpaid=False, revoke_team_login=True,
):
    """Mark a student, teacher, or staff member discontinued with optional batch, fee, and login cleanup."""
    lock_writable(tenant)
    person = Person.objects.select_for_update().get(pk=person_id, institute=tenant)
    clean_reason = (reason or '').strip()[:200]
    was_active = person.active
    person.active = False
    person.save(update_fields=['active', 'updated_at'])
    if was_active or clean_reason:
        PersonStatusEvent.objects.create(
            institute=tenant,
            person=person,
            active=False,
            reason=clean_reason,
            changed_by=user,
        )
    if person.kind == 'student':
        BillingSchedule.objects.filter(institute=tenant, student=person, active=True).update(active=False)
        if unenroll_batches:
            for enr in list(Enrollment.objects.filter(institute=tenant, student=person)):
                audit(tenant, user, 'unenrolled', enr)
                enr.delete()
        if waive_unpaid:
            for inv in Invoice.objects.filter(institute=tenant, student=person, waived=False).prefetch_related('payments'):
                if inv.balance > 0:
                    waive_invoice(tenant, user, inv.pk, clean_reason or 'Student discontinued')
    else:
        if unenroll_batches:
            Batch.objects.filter(institute=tenant, teacher=person).update(teacher=None)
            person.additional_teaching_batches.clear()
            person.staff_batches.clear()
        elif person.teaching_batches.filter(active=True, sessions__ends_at__gt=timezone.now()).exists():
            raise ValidationError('Reassign future batch sessions or allow unassigning from batches before discontinuing.')
        if revoke_team_login:
            revoked = Membership.objects.filter(institute=tenant, person=person).exclude(role='owner')
            for mem in list(revoked):
                audit(tenant, user, f'revoked login ({mem.user.username})', mem)
                mem.delete()
    audit(tenant, user, f'discontinued {person.name}', person)
    return person


@transaction.atomic
def reactivate_person(tenant, user, person_id, *, reason=''):
    """Restore a discontinued person back to active status."""
    lock_writable(tenant)
    person = Person.objects.select_for_update().get(pk=person_id, institute=tenant)
    if person.kind == 'student' and not person.active:
        count = Person.objects.filter(institute=tenant, kind='student', active=True).exclude(pk=person.pk).count()
        if count >= tenant.subscription.student_limit:
            raise ValidationError('Active student limit reached for this plan.')
    clean_reason = (reason or '').strip()[:200]
    was_active = person.active
    person.active = True
    person.save(update_fields=['active', 'updated_at'])
    if not was_active or clean_reason:
        PersonStatusEvent.objects.create(
            institute=tenant,
            person=person,
            active=True,
            reason=clean_reason,
            changed_by=user,
        )
    audit(tenant, user, f'reactivated {person.name}', person)
    return person


@transaction.atomic
def permanently_delete_person(tenant, user, person_id, *, confirm_text='', confirm_purge=False):
    """Permanently delete a person and all linked records (owner-only action)."""
    from .storage import delete_local_photo_key

    lock_writable(tenant)
    person = Person.objects.select_for_update().get(pk=person_id, institute=tenant)
    impact = get_person_delete_impact(tenant, person)
    if impact['has_history']:
        entered = (confirm_text or '').strip().lower()
        allowed = {person.code.strip().lower(), person.name.strip().lower()}
        if entered not in allowed or not confirm_purge:
            raise ValidationError(f'Type "{person.code}" (or full name) and confirm the permanent-delete checkbox to proceed.')
    person_pk = str(person.pk)
    person_label = f'{person.code} · {person.name}'
    photo_key = person.photo_object_key
    inv_ids = list(Invoice.objects.filter(institute=tenant, student=person).values_list('pk', flat=True))
    if inv_ids:
        attempt_ids = list(OnlinePaymentAttempt.objects.filter(institute=tenant, invoice_id__in=inv_ids).values_list('pk', flat=True))
        if attempt_ids:
            GatewayWebhookEvent.objects.filter(institute=tenant, attempt_id__in=attempt_ids).delete()
            OnlinePaymentAttempt.objects.filter(institute=tenant, pk__in=attempt_ids).delete()
        Payment.objects.filter(institute=tenant, invoice_id__in=inv_ids).delete()
        Invoice.objects.filter(institute=tenant, pk__in=inv_ids).delete()
    BillingWaiver.objects.filter(institute=tenant, schedule__student=person).delete()
    BillingSchedule.objects.filter(institute=tenant, student=person).delete()
    Attendance.objects.filter(institute=tenant, person=person).delete()
    Enrollment.objects.filter(institute=tenant, student=person).delete()
    Batch.objects.filter(institute=tenant, teacher=person).update(teacher=None)
    person.additional_teaching_batches.clear()
    person.staff_batches.clear()
    Membership.objects.filter(institute=tenant, person=person).exclude(role='owner').delete()
    Enquiry.objects.filter(institute=tenant, converted_person=person).update(converted_person=None)
    AuditEvent.objects.create(
        institute=tenant,
        actor=user,
        action=f'permanently deleted {person_label}',
        object_type='Person',
        object_id=person_pk,
    )
    person.delete()
    if photo_key:
        transaction.on_commit(lambda key=photo_key: delete_local_photo_key(key))
    return person_label


def get_batch_delete_impact(tenant, batch):
    """Summarize linked records for a batch before permanent deletion."""
    enrollments = Enrollment.objects.filter(institute=tenant, batch=batch).count()
    sessions = ClassSession.objects.filter(institute=tenant, batch=batch).count()
    attendance = Attendance.objects.filter(institute=tenant, batch=batch).count()
    invoices = Invoice.objects.filter(institute=tenant, batch=batch).count()
    return {
        'enrollments': enrollments,
        'sessions': sessions,
        'attendance': attendance,
        'invoices': invoices,
        'has_history': bool(enrollments or sessions),
    }


def _close_schedule_billing(tenant, user, schedule, effective_date, *, reason='Billing closed'):
    """Stop future charges on a billing schedule from effective_date while preserving valid dues."""
    schedule.ends_on = min(schedule.ends_on, effective_date) if schedule.ends_on else effective_date
    if effective_date <= timezone.localdate() or not (schedule.batch_id and schedule.batch.active):
        schedule.active = False
    else:
        schedule.active = False
    schedule.save(update_fields=['ends_on', 'active'])
    audit(tenant, user, reason.lower()[:80], schedule)
    future_invs = list(
        Invoice.objects.filter(
            institute=tenant,
            billing_schedule=schedule,
            waived=False,
            period_start__gt=effective_date,
        ).prefetch_related('payments')
    )
    blocking_ids = set(
        OnlinePaymentAttempt.objects.filter(
            institute=tenant,
            invoice_id__in=[i.pk for i in future_invs],
            status__in=['creating', 'pending', 'reconcile'],
        ).values_list('invoice_id', flat=True)
    )
    now = timezone.now()
    actor_name = ((user.get_full_name() or user.username).strip() if user else 'Admin')
    for inv in future_invs:
        if inv.paid == Decimal('0') and inv.pending_confirmation_amount == Decimal('0') and inv.pk not in blocking_ids:
            inv.waived = True
            inv.waived_reason = f'{reason} ({effective_date:%d %b %Y}) (by {actor_name})'[:240]
            inv.waived_by = user
            inv.waived_at = now
            inv.save(update_fields=['waived', 'waived_reason', 'waived_by', 'waived_at'])
            audit(tenant, user, 'future installment reconciled', inv)


def _close_batch_billing(tenant, user, batch, closed_on, *, reason='Batch discontinued'):
    for sched in BillingSchedule.objects.select_for_update().filter(institute=tenant, batch=batch, active=True):
        _close_schedule_billing(tenant, user, sched, closed_on, reason=reason)


@transaction.atomic
def discontinue_batch(tenant, user, batch_id, *, remove_future_sessions=True, unenroll_students=False, closed_on=None, stop_future_billing=True):
    """Mark a batch discontinued/closed with an effective end date while preserving valid dues."""
    lock_writable(tenant)
    batch = Batch.objects.select_for_update().get(pk=batch_id, institute=tenant)
    effective_close = closed_on or timezone.localdate()
    future_sessions = ClassSession.objects.filter(institute=tenant, batch=batch, ends_at__gt=timezone.now())
    if future_sessions.exists():
        if remove_future_sessions:
            future_sessions.delete()
        else:
            raise ValidationError('Remove future sessions or check the option to clear upcoming sessions first.')
    if unenroll_students:
        for enr in list(Enrollment.objects.filter(institute=tenant, batch=batch)):
            audit(tenant, user, 'unenrolled', enr)
            enr.delete()
    batch.active = False
    batch.closed_on = effective_close
    batch.save(update_fields=['active', 'closed_on'])
    if stop_future_billing:
        _close_batch_billing(tenant, user, batch, effective_close, reason='Batch discontinued')
    audit(tenant, user, f'discontinued {batch.name}', batch)
    return batch


@transaction.atomic
def reactivate_batch(tenant, user, batch_id):
    """Restore a discontinued batch back to active status."""
    lock_writable(tenant)
    batch = Batch.objects.select_for_update().get(pk=batch_id, institute=tenant)
    batch.active = True
    batch.closed_on = None
    batch.save(update_fields=['active', 'closed_on'])
    audit(tenant, user, f'reactivated {batch.name}', batch)
    return batch


@transaction.atomic
def transfer_student_batch(tenant, user, student_id, from_batch_id, to_batch_id, *, effective_date=None, billing_action='switch', custom_amount=None, due_day=None):
    """Transfer a student between batches with an effective date and clean billing transition."""
    lock_writable(tenant)
    student = Person.objects.select_for_update().get(pk=student_id, institute=tenant, kind='student')
    from_batch = Batch.objects.select_for_update().get(pk=from_batch_id, institute=tenant)
    to_batch = Batch.objects.select_for_update().get(pk=to_batch_id, institute=tenant, active=True)
    if from_batch.pk == to_batch.pk:
        raise ValidationError('Choose a different destination batch.')
    if not student.active:
        raise ValidationError('Activate the student before transferring batches.')
    eff_date = effective_date or timezone.localdate()

    Enrollment.objects.filter(institute=tenant, batch=from_batch, student=student).delete()
    enr, created = Enrollment.objects.get_or_create(
        institute=tenant,
        batch=to_batch,
        student=student,
        defaults={'enrolled_on': eff_date},
    )
    if not created and enr.enrolled_on != eff_date:
        enr.enrolled_on = eff_date
        enr.save(update_fields=['enrolled_on'])
    audit(tenant, user, f'transferred student to {to_batch.name}', enr)

    old_schedule = BillingSchedule.objects.select_for_update().filter(institute=tenant, student=student, batch=from_batch).first()
    if not old_schedule:
        # Check if student has a single legacy general schedule while having no other active batch enrollments
        other_active = Enrollment.objects.filter(institute=tenant, student=student).exclude(batch_id__in=[from_batch.pk, to_batch.pk]).exists()
        if not other_active:
            old_schedule = BillingSchedule.objects.select_for_update().filter(institute=tenant, student=student, batch__isnull=True, active=True).first()

    new_schedule = None
    if billing_action == 'switch':
        eff_month = eff_date.replace(day=1)
        already_billed_eff_month = False
        if old_schedule:
            already_billed_eff_month = Invoice.objects.filter(
                institute=tenant,
                billing_schedule=old_schedule,
                period_start=eff_month,
                waived=False,
            ).exists()
            _close_schedule_billing(tenant, user, old_schedule, eff_date, reason=f'Transferred to {to_batch.name}')
        new_starts_on = add_months(eff_month, 1) if already_billed_eff_month else eff_month
        if to_batch.fee_cycle != 'none':
            new_schedule = apply_batch_fee_to_student(
                to_batch, student, tenant, user,
                force=True,
                target_total=custom_amount,
                starts_on=new_starts_on,
                due_day=due_day,
                generate_now=True,
            )
    return {
        'student': student,
        'from_batch': from_batch,
        'to_batch': to_batch,
        'effective_date': eff_date,
        'old_schedule': old_schedule,
        'new_schedule': new_schedule,
    }


@transaction.atomic
def permanently_delete_batch(tenant, user, batch_id, *, confirm_name='', confirm_purge=False):
    """Permanently delete a batch, its enrollments, and its class sessions (owner-only when non-empty)."""
    lock_writable(tenant)
    batch = Batch.objects.select_for_update().get(pk=batch_id, institute=tenant)
    impact = get_batch_delete_impact(tenant, batch)
    if impact['has_history']:
        if (confirm_name or '').strip().lower() != batch.name.strip().lower() or not confirm_purge:
            raise ValidationError(f'Type "{batch.name}" and confirm the permanent-delete checkbox to proceed.')
    batch_pk = str(batch.pk)
    batch_name = batch.name
    ClassSession.objects.filter(institute=tenant, batch=batch).delete()
    Enrollment.objects.filter(institute=tenant, batch=batch).delete()
    AuditEvent.objects.create(
        institute=tenant,
        actor=user,
        action=f'permanently deleted {batch_name}',
        object_type='Batch',
        object_id=batch_pk,
    )
    batch.delete()
    return batch_name

def _finalize_payment_reference(user, method, reference):
    raw_ref = (reference or '').strip()
    if method != 'cash' and not raw_ref:
        raise ValidationError('A transaction reference is required.')
    if user and method in ('cash', 'upi', 'bank', 'cheque'):
        collector_name = (user.get_full_name() or user.username).strip()
        if not raw_ref:
            return f'Collected by {collector_name}'[:120]
        if collector_name.lower() not in raw_ref.lower():
            return f'{raw_ref} (by {collector_name})'[:120]
        return raw_ref[:120]
    return raw_ref[:120]


@transaction.atomic
def record_payment(tenant, user, invoice_id, amount, method, reference, key, *, require_confirmation=False, collection=None):
    lock_writable(tenant)
    invoice = Invoice.objects.select_for_update().get(pk=invoice_id, institute=tenant)
    amount = Decimal(amount)
    if method not in dict(Payment.METHODS): raise ValidationError('Invalid payment method.')
    reference = _finalize_payment_reference(user, method, reference)
    existing = Payment.objects.filter(idempotency_key=key).first()
    if existing:
        if (existing.institute_id, existing.invoice_id, existing.amount, existing.method, existing.reference) != (tenant.pk, invoice.pk, amount, method, reference):
            raise ValidationError('Payment submission key already used with different details.')
        return existing
    if not amount.is_finite() or amount <= 0 or amount > invoice.available_balance:
        raise ValidationError('Payment must be positive and cannot exceed the available outstanding balance.')
    if OnlinePaymentAttempt.objects.filter(institute=tenant, invoice=invoice, status__in=['creating', 'pending', 'reconcile']).exists():
        raise ValidationError('An online payment is in progress. Confirm or reconcile it before recording another payment.')
    status = 'pending_confirmation' if require_confirmation else 'confirmed'
    confirmed_by = None if require_confirmation else user
    confirmed_at = None if require_confirmation else timezone.now()
    payment = Payment(institute=tenant, collection=collection, invoice=invoice, amount=amount, method=method, status=status, reference=reference, idempotency_key=key, recorded_by=user, confirmed_by=confirmed_by, confirmed_at=confirmed_at)
    payment.full_clean()
    payment.save()
    audit(tenant, user, 'payment submitted for admin confirmation' if require_confirmation else 'payment recorded', payment)
    return payment

@transaction.atomic
def confirm_payment(tenant, admin_user, payment_id):
    lock_writable(tenant)
    payment = Payment.objects.select_for_update().select_related('invoice').get(pk=payment_id, institute=tenant)
    if payment.status == 'confirmed':
        return payment
    if payment.status != 'pending_confirmation':
        raise ValidationError('Only pending payments can be confirmed.')
    invoice = Invoice.objects.select_for_update().get(pk=payment.invoice_id, institute=tenant)
    if payment.amount > invoice.balance:
        raise ValidationError('Payment exceeds the remaining invoice balance.')
    payment.status = 'confirmed'
    payment.confirmed_by = admin_user
    payment.confirmed_at = timezone.now()
    payment.save(update_fields=['status', 'confirmed_by', 'confirmed_at'])
    audit(tenant, admin_user, 'payment confirmed by admin', payment)
    return payment

@transaction.atomic
def reject_payment(tenant, admin_user, payment_id):
    lock_writable(tenant)
    payment = Payment.objects.select_for_update().get(pk=payment_id, institute=tenant)
    if payment.status != 'pending_confirmation':
        raise ValidationError('Only pending payments can be rejected.')
    payment.status = 'rejected'
    payment.confirmed_by = admin_user
    payment.confirmed_at = timezone.now()
    payment.save(update_fields=['status', 'confirmed_by', 'confirmed_at'])
    audit(tenant, admin_user, 'payment rejected by admin', payment)
    return payment

@transaction.atomic
def collect_selected_invoices(tenant, user, student_id, invoice_ids, method, reference, key, *, require_confirmation=False):
    """Collect full available balance across multiple selected invoices as one idempotent collection."""
    lock_writable(tenant)
    unique_ids = []
    seen = set()
    for raw_id in invoice_ids:
        try:
            pk = int(raw_id)
        except (TypeError, ValueError):
            raise ValidationError('Choose valid bills to collect.')
        if pk not in seen:
            seen.add(pk)
            unique_ids.append(pk)
    if not unique_ids:
        raise ValidationError('Select at least one month or bill to collect.')
    try:
        base_key = uuid.UUID(str(key))
    except (ValueError, TypeError):
        raise ValidationError('Invalid payment submission key.')
    if method not in dict(Payment.METHODS):
        raise ValidationError('Invalid payment method.')
    canonical_ref = _finalize_payment_reference(user, method, reference)

    existing_collection = PaymentCollection.objects.select_for_update().filter(idempotency_key=base_key).first()
    if existing_collection:
        if (
            existing_collection.institute_id != tenant.pk
            or existing_collection.student_id != int(student_id)
            or existing_collection.method != method
            or existing_collection.reference != canonical_ref
            or sorted(existing_collection.requested_invoice_ids or []) != sorted(unique_ids)
        ):
            raise ValidationError('Payment submission key already used with different details.')
        return list(existing_collection.payments.select_related('invoice', 'invoice__student').order_by('pk'))

    invoices = list(
        Invoice.objects.select_for_update()
        .filter(institute=tenant, student_id=student_id, pk__in=unique_ids)
        .order_by('due_date', 'pk')
    )
    if len(invoices) != len(unique_ids):
        raise ValidationError('One or more selected bills could not be found for this student.')
    total_selected = Decimal('0')
    for inv in invoices:
        if inv.available_balance <= 0:
            raise ValidationError(f'{inv.number} has no remaining balance to collect.')
        total_selected += inv.available_balance

    student_obj = Person.objects.get(pk=student_id, institute=tenant, kind='student')
    collection = PaymentCollection.objects.create(
        institute=tenant,
        student=student_obj,
        idempotency_key=base_key,
        amount=total_selected,
        method=method,
        reference=canonical_ref,
        require_confirmation=require_confirmation,
        requested_invoice_ids=sorted(unique_ids),
        recorded_by=user,
    )
    payments = []
    for inv in invoices:
        item_key = uuid.uuid5(base_key, f'inv:{inv.pk}')
        payments.append(
            record_payment(
                tenant, user, inv.pk, inv.available_balance,
                method, reference, item_key,
                require_confirmation=require_confirmation,
                collection=collection,
            )
        )
    return payments


@transaction.atomic
def collect_student_payment(tenant, user, student_id, amount, method, reference, key, *, invoice_ids=None, require_confirmation=False):
    """Collect any positive amount from a student as one idempotent multi-invoice collection."""
    lock_writable(tenant)
    try:
        remaining = Decimal(str(amount)).quantize(Decimal('0.01'))
    except Exception:
        raise ValidationError('Enter a valid collection amount.')
    if remaining <= 0:
        raise ValidationError('Enter an amount greater than ₹0.')
    try:
        base_key = uuid.UUID(str(key))
    except (ValueError, TypeError):
        raise ValidationError('Invalid payment submission key.')
    if method not in dict(Payment.METHODS):
        raise ValidationError('Invalid payment method.')
    canonical_ref = _finalize_payment_reference(user, method, reference)

    valid_ids = []
    if invoice_ids:
        seen = set()
        for raw_id in invoice_ids:
            try:
                pk = int(raw_id)
            except (TypeError, ValueError):
                raise ValidationError('Choose valid bills to collect.')
            if pk not in seen:
                seen.add(pk)
                valid_ids.append(pk)
        valid_ids.sort()

    existing_collection = PaymentCollection.objects.select_for_update().filter(idempotency_key=base_key).first()
    if existing_collection:
        if (
            existing_collection.institute_id != tenant.pk
            or existing_collection.student_id != int(student_id)
            or existing_collection.amount != remaining
            or existing_collection.method != method
            or existing_collection.reference != canonical_ref
            or (existing_collection.requested_invoice_ids or []) != valid_ids
        ):
            raise ValidationError('Payment submission key already used with different details.')
        return list(existing_collection.payments.select_related('invoice', 'invoice__student').order_by('pk'))

    qs = Invoice.objects.select_for_update().filter(institute=tenant, student_id=student_id, waived=False).order_by('due_date', 'pk')
    if valid_ids:
        qs = qs.filter(pk__in=valid_ids)
    candidates = [inv for inv in qs if inv.available_balance > 0]
    if not candidates:
        raise ValidationError('This student has no pending balance to collect.')
    total_available = sum((inv.available_balance for inv in candidates), Decimal('0'))
    if remaining > total_available:
        raise ValidationError(f'Entered ₹{remaining:.2f} exceeds pending balance ₹{total_available:.2f}.')

    student_obj = Person.objects.get(pk=student_id, institute=tenant, kind='student')
    collection = PaymentCollection.objects.create(
        institute=tenant,
        student=student_obj,
        idempotency_key=base_key,
        amount=remaining,
        method=method,
        reference=canonical_ref,
        require_confirmation=require_confirmation,
        requested_invoice_ids=valid_ids,
        recorded_by=user,
    )
    payments = []
    for inv in candidates:
        if remaining <= 0:
            break
        take = min(remaining, inv.available_balance)
        if take <= 0:
            continue
        item_key = uuid.uuid5(base_key, f'inv:{inv.pk}')
        payments.append(
            record_payment(
                tenant, user, inv.pk, take,
                method, reference, item_key,
                require_confirmation=require_confirmation,
                collection=collection,
            )
        )
        remaining -= take
    return payments

@transaction.atomic
def waive_invoice(tenant, user, invoice_id, reason=''):
    """Mark an unpaid or partially paid invoice as waived so remaining balance due becomes zero."""
    lock_writable(tenant)
    invoice = Invoice.objects.select_for_update().get(pk=invoice_id, institute=tenant)
    if invoice.waived:
        return invoice
    if invoice.balance <= 0:
        raise ValidationError('This bill is already fully paid.')
    if invoice.pending_confirmation_amount > 0:
        raise ValidationError('Bills with pending payment confirmations cannot be waived yet.')
    if OnlinePaymentAttempt.objects.filter(institute=tenant, invoice=invoice, status__in=['creating', 'pending', 'reconcile']).exists():
        raise ValidationError('An online payment is in progress for this bill.')
    clean_reason = (reason or '').strip()
    if user:
        waiver_name = (user.get_full_name() or user.username).strip()
        if not clean_reason:
            clean_reason = f'Waived by {waiver_name}'
        elif waiver_name.lower() not in clean_reason.lower():
            clean_reason = f'{clean_reason} (by {waiver_name})'
    invoice.waived = True
    invoice.waived_reason = clean_reason[:240]
    invoice.waived_by = user
    invoice.waived_at = timezone.now()
    invoice.save(update_fields=['waived', 'waived_reason', 'waived_by', 'waived_at'])
    audit(tenant, user, 'invoice waived', invoice)
    return invoice

class SplitPaymentOnlineError(ValidationError):
    """Raised when the offline portion succeeded but the online checkout step failed."""
    def __init__(self, message, *, payment=None, attempt=None):
        super().__init__(message)
        self.payment = payment
        self.attempt = attempt


def collect_split_payment(tenant, user, invoice_id, cash_amount, online_amount, method, reference, key, *, require_confirmation=False):
    from django.conf import settings

    cash_amount = Decimal(cash_amount or '0')
    online_amount = Decimal(online_amount or '0')
    if cash_amount < 0 or online_amount < 0 or (cash_amount <= 0 and online_amount <= 0):
        raise ValidationError('Enter a positive cash amount, online amount, or both.')
    if online_amount <= 0:
        payment = record_payment(tenant, user, invoice_id, cash_amount, method, reference, key, require_confirmation=require_confirmation)
        return payment, None

    # Step 1: Validate the entire split upfront inside one transaction before committing anything.
    with transaction.atomic():
        lock_writable(tenant)
        invoice = Invoice.objects.select_for_update().select_related('student').get(pk=invoice_id, institute=tenant)
        existing = Payment.objects.filter(idempotency_key=key).first() if cash_amount > 0 else None
        if not existing and (cash_amount + online_amount) > invoice.available_balance:
            raise ValidationError(
                f'Combined split (₹{cash_amount + online_amount:.2f}) exceeds available balance ₹{invoice.available_balance:.2f}.'
            )
        if OnlinePaymentAttempt.objects.filter(institute=tenant, invoice=invoice, status__in=['creating', 'pending', 'reconcile']).exists():
            raise ValidationError('An online payment is already pending for this invoice.')

        if not online_amount.is_finite() or online_amount < 1:
            raise ValidationError('Online split amount must be at least ₹1.')
        connection = get_active_connection(tenant)
        if not connection_usable_in_runtime(connection, settings.SANDBOX_ENABLED):
            raise ValidationError('This centre has not enabled an active online payment gateway for this environment.')

        payment = None
        if cash_amount > 0:
            payment = record_payment(tenant, user, invoice_id, cash_amount, method, reference, key, require_confirmation=require_confirmation)

        if payment and online_amount > invoice.available_balance:
            raise ValidationError(
                f'Online split (₹{online_amount:.2f}) exceeds remaining available balance ₹{invoice.available_balance:.2f}.'
            )

        attempt = OnlinePaymentAttempt.objects.create(
            institute=tenant,
            connection=connection,
            invoice=invoice,
            amount=online_amount,
            source='office',
            created_by=user,
        )

    # Step 2: Create provider checkout outside DB lock; if provider call fails, surface cash saved + online retry explicitly.
    try:
        link_id, url = (
            create_payment_link(connection, attempt, callback_url='')
            if connection.provider == 'razorpay'
            else create_checkout(connection, attempt, return_url='', callback_url='', payu_url='')
        )
    except ValidationError as exc:
        OnlinePaymentAttempt.objects.filter(pk=attempt.pk, status='creating').update(status='reconcile')
        attempt.refresh_from_db()
        if payment is not None:
            raise SplitPaymentOnlineError('; '.join(exc.messages), payment=payment, attempt=attempt)
        raise
    attempt.provider_link_id, attempt.checkout_url, attempt.status = link_id, url, 'pending'
    attempt.save(update_fields=['provider_link_id', 'checkout_url', 'status'])
    audit(tenant, user, 'online payment link created', attempt)
    return payment, attempt

def create_online_attempt(tenant, user, invoice_id, amount, source, *, return_url='', callback_url='', payu_url=''):
    from django.conf import settings
    if source not in ('office', 'public'): raise ValidationError('Invalid payment source.')
    with transaction.atomic():
        lock_writable(tenant)
        invoice = Invoice.objects.select_for_update().select_related('student').get(pk=invoice_id, institute=tenant)
        amount = Decimal(amount)
        if not amount.is_finite() or amount < 1 or amount > invoice.available_balance:
            raise ValidationError('Choose an amount from ₹1 up to the available outstanding balance.')
        if OnlinePaymentAttempt.objects.filter(institute=tenant, invoice=invoice, status__in=['creating', 'pending', 'reconcile']).exists():
            raise ValidationError('An online payment is already pending for this invoice.')
        connection = get_active_connection(tenant)
        if not connection_usable_in_runtime(connection, settings.SANDBOX_ENABLED):
            raise ValidationError('This centre has not enabled an active online payment gateway for this environment.')
        attempt = OnlinePaymentAttempt.objects.create(institute=tenant, connection=connection, invoice=invoice, amount=amount, source=source, created_by=user)
    try:
        link_id, url = create_payment_link(connection, attempt, callback_url=return_url) if connection.provider == 'razorpay' else create_checkout(connection, attempt, return_url=return_url, callback_url=callback_url, payu_url=payu_url)
    except ValidationError:
        # The provider may have created the link before our network failed. Keep the invoice reserved.
        OnlinePaymentAttempt.objects.filter(pk=attempt.pk, status='creating').update(status='reconcile')
        raise
    attempt.provider_link_id, attempt.checkout_url, attempt.status = link_id, url, 'pending'
    attempt.save(update_fields=['provider_link_id', 'checkout_url', 'status'])
    audit(tenant, user, 'online payment link created', attempt)
    return attempt


def record_webhook_online_settlement(connection, attempt, *, event_id, payment_ref, paid_amount_inr=None):
    """Idempotently record a webhook-verified payment across Cashfree/PhonePe/other non-Razorpay gateways."""
    if paid_amount_inr is not None and Decimal(str(paid_amount_inr)) != attempt.amount:
        raise ValidationError('Paid amount does not match the payment link amount.')
    with transaction.atomic():
        Institute.objects.select_for_update().get(pk=attempt.institute_id)
        attempt = OnlinePaymentAttempt.objects.select_for_update().select_related('invoice').get(pk=attempt.pk, connection=connection)
        if GatewayWebhookEvent.objects.filter(connection=connection, event_id=event_id).exists() or attempt.status == 'paid':
            return attempt.payment
        if attempt.status not in ('pending', 'reconcile'):
            return None
        if attempt.amount > attempt.invoice.balance:
            attempt.status = 'reconcile'
            attempt.save(update_fields=['status'])
            GatewayWebhookEvent.objects.create(institute=attempt.institute, connection=connection, attempt=attempt, event_id=event_id)
            audit(attempt.institute, None, 'gateway payment needs reconciliation', attempt)
            return None
        method = 'gateway_test' if connection.test_mode else 'gateway_live'
        payment = Payment(
            institute=attempt.institute,
            invoice=attempt.invoice,
            amount=attempt.amount,
            method=method,
            reference=str(payment_ref or event_id)[:120],
            idempotency_key=attempt.token,
            recorded_by=None,
        )
        payment.full_clean()
        payment.save()
        attempt.payment, attempt.status = payment, 'paid'
        attempt.save(update_fields=['payment', 'status'])
        GatewayWebhookEvent.objects.create(institute=attempt.institute, connection=connection, attempt=attempt, event_id=event_id)
        audit(attempt.institute, None, 'gateway payment confirmed', payment)
        return payment


def mark_webhook_attempt_closed(connection, attempt, *, status_value='failed', event_id=None):
    """Mark an open OnlinePaymentAttempt as failed/cancelled when the gateway reports expiry/cancellation."""
    with transaction.atomic():
        Institute.objects.select_for_update().get(pk=attempt.institute_id)
        attempt = OnlinePaymentAttempt.objects.select_for_update().get(pk=attempt.pk, connection=connection)
        if attempt.status in ('pending', 'reconcile'):
            attempt.status = status_value
            attempt.save(update_fields=['status'])
            if event_id and not GatewayWebhookEvent.objects.filter(connection=connection, event_id=event_id).exists():
                GatewayWebhookEvent.objects.create(institute=attempt.institute, connection=connection, attempt=attempt, event_id=event_id)
            audit(attempt.institute, None, 'gateway link closed without payment', attempt)
            return True
    return False

def settle_online_attempt(connection, attempt, event_id):
    if connection.provider == 'razorpay':
        provider_payment_id = fetch_paid_link(connection, attempt.provider_link_id, attempt.amount, attempt.token.hex)
    else:
        st = verify_connection_attempt_status(connection, attempt)
        if st['outcome'] != 'paid':
            raise ValidationError('The provider has not confirmed this exact payment.')
        provider_payment_id = st['payment_id'] or attempt.provider_link_id or attempt.token.hex
    with transaction.atomic():
        Institute.objects.select_for_update().get(pk=attempt.institute_id)
        attempt = OnlinePaymentAttempt.objects.select_for_update().select_related('invoice').get(pk=attempt.pk, connection=connection)
        invoice = Invoice.objects.select_for_update().get(pk=attempt.invoice_id, institute=attempt.institute)
        if GatewayWebhookEvent.objects.filter(connection=connection, event_id=event_id).exists(): return attempt.payment
        if attempt.status == 'paid': return attempt.payment
        if attempt.status not in ('pending', 'reconcile'): raise ValidationError('Payment link is not pending.')
        if attempt.amount > invoice.balance:
            attempt.status = 'reconcile'
            attempt.save(update_fields=['status'])
            audit(attempt.institute, None, 'gateway payment needs reconciliation', attempt)
            GatewayWebhookEvent.objects.create(institute=attempt.institute, connection=connection, attempt=attempt, event_id=event_id)
            return None
        method = 'gateway_test' if connection.test_mode else 'gateway_live'
        payment = Payment(institute=attempt.institute, invoice=invoice, amount=attempt.amount, method=method, reference=provider_payment_id, idempotency_key=attempt.token, recorded_by=None)
        payment.full_clean()
        payment.save()
        attempt.payment, attempt.status = payment, 'paid'
        attempt.save(update_fields=['payment', 'status'])
        GatewayWebhookEvent.objects.create(institute=attempt.institute, connection=connection, attempt=attempt, event_id=event_id)
        audit(attempt.institute, None, 'gateway test payment confirmed' if connection.test_mode else 'gateway payment confirmed', payment)
        return payment

def close_inactive_online_attempt(connection, attempt):
    if not attempt.provider_link_id: return False
    if connection.provider == 'razorpay':
        is_closed = fetch_closed_link(connection, attempt.provider_link_id, attempt.amount, attempt.token.hex)
    else:
        st = verify_connection_attempt_status(connection, attempt)
        is_closed = st['outcome'] == 'closed'
    if not is_closed: return False
    with transaction.atomic():
        Institute.objects.select_for_update().get(pk=attempt.institute_id)
        attempt = OnlinePaymentAttempt.objects.select_for_update().get(pk=attempt.pk, connection=connection)
        if attempt.status == 'pending':
            attempt.status = 'failed'
            attempt.save(update_fields=['status'])
            audit(attempt.institute, None, 'gateway link closed without payment', attempt)
            return True
    return False

def cancel_online_attempt(tenant, user, token):
    with transaction.atomic():
        lock_writable(tenant)
        attempt = OnlinePaymentAttempt.objects.select_for_update().select_related('connection').get(token=token, institute=tenant)
        if attempt.status not in ('creating', 'pending', 'reconcile'):
            raise ValidationError('This payment request is already closed.')
        link_id = attempt.provider_link_id
        connection = attempt.connection
        amount = attempt.amount
        ref = attempt.token.hex
    if link_id:
        try:
            payment = settle_online_attempt(connection, attempt, f'cancel-check:{ref}')
            if payment:
                return payment
        except ValidationError:
            pass
        cancelled_ok = cancel_payment_link(connection, link_id, amount, ref) if connection.provider == 'razorpay' else cancel_connection_attempt(connection, attempt)
        if not cancelled_ok:
            raise ValidationError(f'The provider link could not be cancelled. Check {connection.get_provider_display()} before unlocking this invoice.')
    with transaction.atomic():
        lock_writable(tenant)
        attempt = OnlinePaymentAttempt.objects.select_for_update().get(token=token, institute=tenant)
        if attempt.status == 'paid':
            return attempt.payment
        if attempt.status in ('creating', 'pending', 'reconcile'):
            attempt.status = 'failed'
            attempt.save(update_fields=['status'])
            audit(tenant, user, 'online payment attempt cancelled', attempt)
    return None

@transaction.atomic
def provision_institute_for_owner(*, institute_name, owner_username, owner_email='', password='', code_prefix='CD', plan='starter', days=30, status='active', add_branch=False, custom_student_limit=None, custom_monthly_price_inr=None, custom_annual_price_inr=None, offered_note=''):
    User = get_user_model()
    institute_name = institute_name.strip()
    owner_username = owner_username.strip()
    prefix = (code_prefix or 'CD').strip().upper()
    if not institute_name:
        raise ValidationError('Institute name is required.')
    if not owner_username:
        raise ValidationError('Owner username is required.')
    if not re.fullmatch(r'[A-Z]{1,8}', prefix):
        raise ValidationError('Use 1–8 letters for the centre code prefix.')
    if plan not in dict(Subscription.PLANS):
        raise ValidationError('Invalid subscription plan.')
    if status not in ('trial', 'active', 'past_due', 'cancelled'):
        raise ValidationError('Invalid subscription status.')
    if days < 1:
        raise ValidationError('Validity days must be at least 1.')
    user = User.objects.filter(username__iexact=owner_username).first()
    if user:
        if not add_branch:
            raise ValidationError('This username already exists. Enable "Add branch to existing owner" to attach another institute.')
    else:
        if not password or len(password) < 8:
            raise ValidationError('Provide a password of at least 8 characters for a new owner.')
        user = User.objects.create_user(username=owner_username, email=owner_email.strip(), password=password)
    slug = f'{slugify(institute_name)[:40] or "institute"}-{uuid.uuid4().hex[:8]}'
    tenant = Institute.objects.create(name=institute_name, slug=slug, person_code_prefix=prefix)
    Membership.objects.create(user=user, institute=tenant, role='owner')
    Subscription.objects.create(institute=tenant, plan=plan, status=status, valid_until=timezone.localdate() + timedelta(days=days), custom_student_limit=custom_student_limit or None, custom_monthly_price_inr=custom_monthly_price_inr or None, custom_annual_price_inr=custom_annual_price_inr or None, offered_note=(offered_note or '').strip(), sandbox=False)
    audit(tenant, user, 'institute provisioned by operator', tenant)
    return tenant, user

@transaction.atomic
def refund_payment(tenant, user, payment_id, reason=''):
    lock_writable(tenant)
    payment = Payment.objects.select_for_update().select_related('invoice').get(pk=payment_id, institute=tenant)
    if payment.status != 'confirmed':
        raise ValidationError('Only confirmed payments can be refunded or reversed.')
    payment.status = 'refunded'
    payment.refunded_by = user
    payment.refunded_at = timezone.now()
    payment.refund_reason = (reason or '').strip()[:240]
    payment.save(update_fields=['status', 'refunded_by', 'refunded_at', 'refund_reason'])
    audit(tenant, user, 'payment refunded', payment)
    return payment

@transaction.atomic
def generate_weekly_sessions(tenant, user, *, batch, room, weekdays, start_time, end_time, start_date, weeks):
    lock_writable(tenant)
    if not batch.active:
        raise ValidationError('Choose an active batch.')
    if not weekdays:
        raise ValidationError('Select at least one weekday.')
    if end_time <= start_time:
        raise ValidationError('End time must be after start time.')
    if not 1 <= weeks <= 12:
        raise ValidationError('Choose between 1 and 12 weeks.')
    tz = timezone.get_current_timezone()
    weekday_set = {int(d) for d in weekdays}
    created = 0
    skipped = 0
    for offset in range(weeks * 7):
        day = start_date + timedelta(days=offset)
        if day.weekday() not in weekday_set:
            continue
        starts_at = timezone.make_aware(datetime.combine(day, start_time), tz)
        ends_at = timezone.make_aware(datetime.combine(day, end_time), tz)
        if ClassSession.objects.filter(institute=tenant, batch=batch, starts_at=starts_at, ends_at=ends_at).exists():
            skipped += 1
            continue
        session = ClassSession(institute=tenant, batch=batch, starts_at=starts_at, ends_at=ends_at, room=room.strip())
        session.full_clean()
        try:
            validate_session_conflicts(session, tenant)
        except ValidationError as err:
            raise ValidationError(f'{day:%d %b %Y} ({start_time:%H:%M}–{end_time:%H:%M}): {"; ".join(err.messages)}')
        session.save()
        audit(tenant, user, 'session created', session)
        created += 1
    return created, skipped

def _norm_phone(value):
    digits = re.sub(r'\D', '', value or '')
    if len(digits) == 12 and digits.startswith('91'):
        return digits[2:]
    if len(digits) == 11 and digits.startswith('0'):
        return digits[1:]
    return digits

@transaction.atomic
def import_students_csv(tenant, user, uploaded_file, *, target_batch=None, default_fee_start_month=None, default_fee_due_day=None):
    """Import students, teachers, or staff from an .xlsx (Excel/Google Sheets) or UTF-8 .csv file."""
    lock_writable(tenant)
    headers, dict_rows = read_spreadsheet_rows(uploaded_file)
    if not headers:
        raise ValidationError('The spreadsheet is empty or missing a header row.')
    existing_pairs = {
        (p.name.strip().lower(), _norm_phone(p.phone))
        for p in Person.objects.filter(institute=tenant).exclude(phone='')
    }
    existing_codes = {
        c.strip().lower()
        for c in Person.objects.filter(institute=tenant).values_list('code', flat=True)
    }
    batches_by_name = {b.name.strip().lower(): b for b in Batch.objects.filter(institute=tenant, active=True)}
    created = 0
    skipped = []
    for idx, row in enumerate(dict_rows, start=2):
        if idx > 502:
            skipped.append(f'Row {idx}: limit of 500 rows per upload reached.')
            break
        norm_row = {(k or '').strip().lower(): (v or '').strip() for k, v in row.items()}
        name = norm_row.get('name') or norm_row.get('full_name') or ''
        role_raw = (norm_row.get('role') or norm_row.get('kind') or norm_row.get('type') or 'student').strip().lower()
        if role_raw in ('teacher', 'teaching staff', 'teaching_staff', 'tutor', 'faculty'):
            kind = 'teacher'
        elif role_raw in ('staff', 'other staff', 'other_staff', 'support'):
            kind = 'staff'
        else:
            kind = 'student'
        custom_code = (norm_row.get('roll_number') or norm_row.get('code') or norm_row.get('centre_code') or norm_row.get('roll') or '').strip()
        guardian = norm_row.get('guardian') or norm_row.get('father_name') or ''
        phone = norm_row.get('phone') or norm_row.get('mobile') or ''
        email = norm_row.get('email', '')
        school_roll = norm_row.get('school_roll_number', '')
        qualification = norm_row.get('qualification', '')
        fee_raw = norm_row.get('standard_fee') or norm_row.get('fee') or ''
        batch_name = norm_row.get('batch') or norm_row.get('batch_name') or ''
        if not name:
            skipped.append(f'Row {idx}: name is required.')
            continue
        if custom_code:
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,23}', custom_code):
                skipped.append(f'Row {idx} ({name}): invalid roll number "{custom_code}" (use letters, digits, - or _).')
                continue
            if custom_code.lower() in existing_codes:
                skipped.append(f'Row {idx} ({name}): roll number "{custom_code}" already exists.')
                continue
        if phone and not re.fullmatch(r'^\+?[0-9][0-9 ()-]{7,23}$', phone):
            skipped.append(f'Row {idx} ({name}): invalid phone "{phone}".')
            continue
        norm_p = _norm_phone(phone)
        if norm_p and (name.lower(), norm_p) in existing_pairs:
            skipped.append(f'Row {idx} ({name}): duplicate name and phone.')
            continue
        fee = None
        if fee_raw and kind == 'student':
            try:
                fee = Decimal(fee_raw)
                if fee <= 0:
                    raise InvalidOperation
            except (InvalidOperation, ValueError):
                skipped.append(f'Row {idx} ({name}): invalid fee "{fee_raw}".')
                continue
        row_start_month = default_fee_start_month
        start_month_raw = norm_row.get('fee_start_month') or norm_row.get('start_month') or norm_row.get('billing_start') or ''
        if start_month_raw and kind == 'student':
            if start_month_raw.isdigit() and 36526 <= int(start_month_raw) <= 73050:
                serial_dt = date(1899, 12, 30) + timedelta(days=int(start_month_raw))
                row_start_month = timezone.localdate().replace(year=serial_dt.year, month=serial_dt.month, day=1)
            else:
                m_match = re.fullmatch(r'(\d{4})[-/](\d{1,2})(?:[-/]\d{1,2})?', start_month_raw)
                if not m_match:
                    skipped.append(f'Row {idx} ({name}): invalid fee_start_month "{start_month_raw}" (use YYYY-MM).')
                    continue
                sm_year, sm_month = int(m_match.group(1)), int(m_match.group(2))
                if not (2000 <= sm_year <= 2100 and 1 <= sm_month <= 12):
                    skipped.append(f'Row {idx} ({name}): invalid fee_start_month "{start_month_raw}".')
                    continue
                row_start_month = timezone.localdate().replace(year=sm_year, month=sm_month, day=1)
        row_due_day = default_fee_due_day
        due_day_raw = norm_row.get('fee_due_day') or norm_row.get('due_day') or norm_row.get('due_date') or ''
        if due_day_raw and kind == 'student':
            try:
                day_dec = Decimal(due_day_raw)
                if not day_dec.is_finite() or day_dec != day_dec.to_integral_value():
                    raise ValueError
                parsed_day = int(day_dec)
                if not (1 <= parsed_day <= 28):
                    raise ValueError
                row_due_day = parsed_day
            except (InvalidOperation, ValueError):
                skipped.append(f'Row {idx} ({name}): invalid fee_due_day "{due_day_raw}" (use 1–28).')
                continue
        person = Person(
            institute=tenant,
            kind=kind,
            code=custom_code[:24] if custom_code else '',
            name=name[:120],
            guardian=guardian[:120] if kind == 'student' else '',
            phone=phone[:24],
            email=email[:254],
            qualification=qualification[:120] if kind in ('teacher', 'staff') else '',
            school_roll_number=school_roll[:40],
            standard_fee=fee,
        )
        prefix = None if custom_code else (tenant.person_code_prefix if kind == 'student' else ('T' if kind == 'teacher' else 'ST'))
        save_record(person, tenant, user, code_prefix=prefix)
        existing_codes.add(person.code.lower())
        if norm_p:
            existing_pairs.add((name.lower(), norm_p))
        if batch_name:
            clean_batch_name = batch_name.strip()[:100]
            batch_obj = batches_by_name.get(clean_batch_name.lower())
            if not batch_obj:
                display_batch = ' '.join(w.capitalize() for w in clean_batch_name.split()) if clean_batch_name == clean_batch_name.lower() else clean_batch_name
                batch_kwargs = {
                    'institute': tenant,
                    'name': display_batch,
                    'course': display_batch,
                    'active': True,
                }
                if fee and fee > 0:
                    batch_kwargs['fee_cycle'] = 'monthly'
                    batch_kwargs['default_fee'] = fee
                if row_due_day:
                    batch_kwargs['due_day'] = row_due_day
                batch_obj = Batch(**batch_kwargs)
                batch_obj.full_clean()
                batch_obj.save()
                audit(tenant, user, f'auto-created batch from import: {batch_obj.name}', batch_obj)
                batches_by_name[clean_batch_name.lower()] = batch_obj
        else:
            batch_obj = target_batch
        if batch_obj:
            if kind == 'student':
                Enrollment.objects.get_or_create(institute=tenant, student=person, batch=batch_obj)
            elif kind == 'teacher':
                if batch_obj.teacher_id is None:
                    batch_obj.teacher = person
                    batch_obj.save(update_fields=['teacher'])
                else:
                    batch_obj.additional_teachers.add(person)
            elif kind == 'staff':
                batch_obj.staff_members.add(person)
        if kind == 'student':
            if batch_obj and batch_obj.fee_cycle == 'selected_months':
                apply_batch_fee_to_student(
                    batch_obj, person, tenant, user,
                    force=True, target_total=fee,
                    starts_on=row_start_month, due_day=row_due_day, generate_now=True,
                )
            else:
                eff_fee = fee or (batch_obj.default_fee if batch_obj and batch_obj.fee_cycle != 'none' and batch_obj.default_fee else None)
                eff_cycle = batch_obj.fee_interval_months if batch_obj and batch_obj.fee_interval_months in (1, 2, 3) else 1
                if eff_fee and eff_fee > 0:
                    setup_admission_billing(
                        tenant, user, person, eff_fee, eff_cycle,
                        starts_on=row_start_month, due_day=row_due_day,
                        batch=batch_obj if (batch_obj and batch_obj.fee_cycle != 'none') else None,
                    )
        created += 1
    return created, skipped

@transaction.atomic
def convert_enquiry_to_student(tenant, user, enquiry_id):
    lock_writable(tenant)
    enquiry = Enquiry.objects.select_for_update().select_related('preferred_batch').get(pk=enquiry_id, institute=tenant)
    if enquiry.converted_person_id:
        raise ValidationError('This enquiry has already been converted to a student.')
    person = Person(
        institute=tenant,
        kind='student',
        name=enquiry.student_name,
        guardian=enquiry.guardian_name or 'Guardian',
        phone=enquiry.phone,
        email=enquiry.email,
    )
    save_record(person, tenant, user, code_prefix=tenant.person_code_prefix)
    if enquiry.preferred_batch_id:
        Enrollment.objects.get_or_create(institute=tenant, student=person, batch=enquiry.preferred_batch)
        apply_batch_fee_to_student(enquiry.preferred_batch, person, tenant, user, force=False)
    enquiry.status = 'converted'
    enquiry.converted_person = person
    enquiry.save(update_fields=['status', 'converted_person'])
    audit(tenant, user, 'enquiry converted to student', enquiry)
    return person

@transaction.atomic
def rollover_academic_year(tenant, user, *, source_year, target_year, copy_enrollments=True):
    lock_writable(tenant)
    if source_year and target_year.pk == source_year.pk:
        raise ValidationError('Source and target academic years must be different.')
    source_batches = Batch.objects.filter(institute=tenant, active=True)
    if source_year:
        source_batches = source_batches.filter(academic_year=source_year)
    else:
        source_batches = source_batches.filter(academic_year__isnull=True)
    created_batches = 0
    copied_enrollments = 0
    for src in source_batches.select_related('teacher').prefetch_related('additional_teachers', 'staff_members', 'enrollments__student'):
        new_batch, created = Batch.objects.get_or_create(
            institute=tenant,
            name=src.name,
            academic_year=target_year,
            defaults={'course': src.course, 'teacher': src.teacher, 'active': True},
        )
        if created:
            new_batch.additional_teachers.set(src.additional_teachers.all())
            new_batch.staff_members.set(src.staff_members.all())
            created_batches += 1
        if copy_enrollments:
            for enr in src.enrollments.all():
                if enr.student.active:
                    _, e_created = Enrollment.objects.get_or_create(institute=tenant, student=enr.student, batch=new_batch)
                    if e_created:
                        copied_enrollments += 1
    AcademicYear.objects.filter(institute=tenant).exclude(pk=target_year.pk).update(is_current=False)
    target_year.is_current = True
    target_year.save(update_fields=['is_current'])
    audit(tenant, user, 'academic year rollover completed', target_year)
    return created_batches, copied_enrollments

@transaction.atomic
def submit_subscription_order(tenant, user, *, plan, billing_cycle, utr_reference):
    plan_details = Subscription.get_plan_details()
    if plan not in plan_details:
        raise ValidationError('Select a valid subscription plan.')
    if billing_cycle not in dict(SubscriptionOrder.CYCLES):
        raise ValidationError('Select a valid billing cycle.')
    utr = (utr_reference or '').strip()
    if len(utr) < 6:
        raise ValidationError('Enter a valid UPI / transaction reference (at least 6 characters).')
    info = plan_details[plan]
    amount_inr = info['annual_inr'] if billing_cycle == 'annual' else info['price_inr']
    order = SubscriptionOrder.objects.create(
        institute=tenant,
        plan=plan,
        billing_cycle=billing_cycle,
        amount_inr=amount_inr,
        utr_reference=utr,
        status='pending_verification',
        created_by=user,
    )
    audit(tenant, user, 'subscription checkout submitted', order)
    return order

@transaction.atomic
def approve_subscription_order(user, order_id):
    order = SubscriptionOrder.objects.select_for_update().select_related('institute__subscription').get(pk=order_id)
    if order.status != 'pending_verification':
        raise ValidationError('Only pending orders can be activated.')
    sub = order.institute.subscription
    days = 365 if order.billing_cycle == 'annual' else 30
    base_date = max(timezone.localdate(), sub.valid_until)
    sub.plan = order.plan
    sub.status = 'active'
    sub.sandbox = False
    sub.valid_until = base_date + timedelta(days=days)
    sub.save(update_fields=['plan', 'status', 'sandbox', 'valid_until'])
    order.status = 'paid'
    order.verified_at = timezone.now()
    order.save(update_fields=['status', 'verified_at'])
    audit(order.institute, user, 'subscription order activated', order)
    return order
