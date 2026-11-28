"""Business writes: tenant checks, locking, validation and audit in one transaction."""
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from .models import Institute, Subscription, Person, Batch, Enrollment, ClassSession, Invoice, Payment, AuditEvent

def audit(tenant, user, action, obj):
    AuditEvent.objects.create(institute=tenant, actor=user, action=action, object_type=type(obj).__name__, object_id=str(obj.pk))

def lock_writable(tenant):
    Institute.objects.select_for_update().get(pk=tenant.pk)
    # Re-read after locking: related-object caches may contain stale entitlement.
    tenant.subscription = Subscription.objects.get(institute=tenant)
    if not tenant.subscription.writable:
        raise ValidationError('Your subscription is read-only. Contact the institute owner.')

@transaction.atomic
def save_record(obj, tenant, user):
    lock_writable(tenant)
    if obj.pk and obj.institute_id != tenant.pk:
        raise ValidationError('Cannot move records between institutes.')
    obj.institute = tenant
    is_new = obj.pk is None
    if isinstance(obj, Person) and obj.kind == 'student' and obj.active:
        count = Person.objects.filter(institute=tenant, kind='student', active=True).exclude(pk=obj.pk).count()
        if count >= tenant.subscription.student_limit: raise ValidationError('Active student limit reached for this plan.')
    if isinstance(obj, Batch) and not is_new:
        old = Batch.objects.get(pk=obj.pk, institute=tenant)
        if old.teacher_id != obj.teacher_id and old.sessions.filter(ends_at__gt=timezone.now()).exists():
            raise ValidationError('Remove future sessions before changing the batch teacher.')
        if obj.capacity < obj.enrollments.count(): raise ValidationError('Capacity cannot be below current enrollment.')
    if isinstance(obj, Person) and not is_new:
        old = Person.objects.get(pk=obj.pk, institute=tenant)
        if old.kind != obj.kind and (obj.enrollments.exists() or obj.teaching_batches.exists() or obj.invoices.exists()):
            raise ValidationError('A person with linked records cannot change type.')
    if isinstance(obj, Enrollment):
        if not obj.student.active or not obj.batch.active: raise ValidationError('Student and batch must be active.')
        if obj.batch.enrollments.count() >= obj.batch.capacity: raise ValidationError('This batch is full.')
    obj.full_clean()
    if isinstance(obj, ClassSession):
        if not obj.batch.active: raise ValidationError('Choose an active batch.')
        conflicts = ClassSession.objects.filter(institute=tenant, starts_at__lt=obj.ends_at, ends_at__gt=obj.starts_at).exclude(pk=obj.pk)
        if conflicts.filter(Q(batch=obj.batch) | Q(batch__teacher=obj.batch.teacher) | Q(room__iexact=obj.room.strip())).exists():
            raise ValidationError('This time overlaps another session for the batch, teacher, or room.')
        obj.room = obj.room.strip()
    obj.save()
    audit(tenant, user, 'created' if is_new else 'updated', obj)
    return obj

@transaction.atomic
def record_payment(tenant, user, invoice_id, amount, method, reference, key):
    lock_writable(tenant)
    invoice = Invoice.objects.select_for_update().get(pk=invoice_id, institute=tenant)
    amount = Decimal(amount)
    existing = Payment.objects.filter(idempotency_key=key).first()
    if existing:
        if (existing.institute_id, existing.invoice_id, existing.amount, existing.method, existing.reference) != (tenant.pk, invoice.pk, amount, method, reference):
            raise ValidationError('Payment submission key already used with different details.')
        return existing
    if not amount.is_finite() or amount <= 0 or amount > invoice.balance:
        raise ValidationError('Payment must be positive and cannot exceed the outstanding balance.')
    if method not in dict(Payment.METHODS): raise ValidationError('Invalid payment method.')
    if method != 'cash' and not reference.strip(): raise ValidationError('A transaction reference is required.')
    payment = Payment(institute=tenant, invoice=invoice, amount=amount, method=method, reference=reference, idempotency_key=key, recorded_by=user)
    payment.full_clean()
    payment.save()
    audit(tenant, user, 'payment recorded', payment)
    return payment
