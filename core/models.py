import uuid
from decimal import Decimal
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.core.validators import RegexValidator
from django.db import models
from django.utils import timezone

class Institute(models.Model):
    name = models.CharField(max_length=120)
    slug = models.SlugField(unique=True)
    person_code_prefix = models.CharField(max_length=8, default='CD')
    created_at = models.DateTimeField(auto_now_add=True)
    def __str__(self): return self.name

class Membership(models.Model):
    ROLES = [('owner', 'Owner'), ('manager', 'Manager'), ('teacher', 'Teacher'), ('accountant', 'Accountant'), ('viewer', 'Viewer')]
    institute = models.ForeignKey(Institute, on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    role = models.CharField(max_length=20, choices=ROLES)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['institute', 'user'], name='one_membership')]

class Subscription(models.Model):
    PLANS = [('starter', 'Starter · 100 students'), ('growth', 'Growth · 500 students'), ('scale', 'Scale · 2,000 students')]
    institute = models.OneToOneField(Institute, on_delete=models.CASCADE)
    plan = models.CharField(max_length=20, choices=PLANS, default='starter')
    status = models.CharField(max_length=20, choices=[('trial', 'Trial'), ('active', 'Active'), ('past_due', 'Past due'), ('cancelled', 'Cancelled')], default='trial')
    valid_until = models.DateField()
    sandbox = models.BooleanField(default=True)
    @property
    def writable(self): return self.status in ('trial', 'active') and self.valid_until >= timezone.localdate()
    @property
    def student_limit(self): return {'starter': 100, 'growth': 500, 'scale': 2000}[self.plan]

class TenantModel(models.Model):
    institute = models.ForeignKey(Institute, on_delete=models.CASCADE)
    class Meta: abstract = True
    def clean(self):
        super().clean()
        for field in self._meta.fields:
            if isinstance(field, models.ForeignKey) and field.name != 'institute':
                obj = getattr(self, field.name, None)
                if isinstance(obj, TenantModel) and obj.institute_id != self.institute_id:
                    raise ValidationError({field.name: 'This record belongs to another institute.'})

class Person(TenantModel):
    KINDS = [('student', 'Student'), ('teacher', 'Teaching staff'), ('staff', 'Other staff')]
    name = models.CharField(max_length=120)
    code = models.CharField(max_length=32)
    kind = models.CharField(max_length=12, choices=KINDS)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=24, blank=True)
    whatsapp_opt_in = models.BooleanField(default=False, help_text='This person or their guardian agreed to receive WhatsApp messages from this centre.')
    guardian = models.CharField(max_length=120, blank=True)
    father_name = models.CharField(max_length=120, blank=True)
    school_roll_number = models.CharField(max_length=40, blank=True)
    aadhaar_last4 = models.CharField(max_length=4, blank=True, validators=[RegexValidator(r'^\d{4}$', 'Enter only the last four digits of Aadhaar.')])
    standard_fee = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(Decimal('0.01'))])
    photo_jpeg = models.BinaryField(blank=True, null=True, editable=False)
    joined_on = models.DateField(default=timezone.localdate)
    active = models.BooleanField(default=True)
    class Meta:
        ordering = ['name']
        constraints = [models.UniqueConstraint(fields=['institute', 'code'], name='unique_person_code')]
    def __str__(self): return f'{self.name} · {self.code}'

class PersonStatusEvent(TenantModel):
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name='status_events')
    active = models.BooleanField()
    changed_at = models.DateTimeField(default=timezone.now)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    class Meta: ordering = ['-changed_at', '-pk']

class WhatsAppConnection(models.Model):
    institute = models.OneToOneField(Institute, on_delete=models.CASCADE, related_name='whatsapp_connection')
    phone = models.CharField(max_length=16, validators=[RegexValidator(r'^\+?[1-9]\d{7,14}$', 'Enter an international phone number, for example +919876543210.')])
    enabled = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

class Batch(TenantModel):
    name = models.CharField(max_length=100)
    course = models.CharField(max_length=120)
    teacher = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='teaching_batches')
    additional_teachers = models.ManyToManyField(Person, blank=True, related_name='additional_teaching_batches')
    staff_members = models.ManyToManyField(Person, blank=True, related_name='staff_batches')
    active = models.BooleanField(default=True)
    class Meta: ordering = ['name']
    def clean(self):
        super().clean()
        if self.teacher_id and self.teacher.kind != 'teacher': raise ValidationError({'teacher': 'Choose teaching staff.'})
    def __str__(self): return self.name

class Enrollment(TenantModel):
    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name='enrollments')
    student = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='enrollments')
    class Meta:
        constraints = [models.UniqueConstraint(fields=['batch', 'student'], name='unique_enrollment')]
    def clean(self):
        super().clean()
        if self.student_id and self.student.kind != 'student': raise ValidationError({'student': 'Choose a student.'})

class ClassSession(TenantModel):
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name='sessions')
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    room = models.CharField(max_length=80)
    class Meta:
        ordering = ['starts_at']
        constraints = [models.CheckConstraint(condition=models.Q(ends_at__gt=models.F('starts_at')), name='session_positive_duration')]
    def clean(self):
        super().clean()
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            raise ValidationError('End must be later than start.')

class Attendance(TenantModel):
    STATUSES = [('present', 'Present'), ('absent', 'Absent'), ('late', 'Late'), ('excused', 'Excused')]
    person = models.ForeignKey(Person, on_delete=models.PROTECT)
    date = models.DateField()
    status = models.CharField(max_length=12, choices=STATUSES)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['person', 'date'], name='one_daily_attendance')]
        ordering = ['-date', 'person__name']

class AttendanceDisplayPreference(TenantModel):
    LAYOUTS = [('list', 'List'), ('grid', 'Cards')]
    COLUMNS = [(2, '2 columns'), (3, '3 columns'), (4, '4 columns')]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    layout = models.CharField(max_length=8, choices=LAYOUTS, default='list')
    columns = models.PositiveSmallIntegerField(choices=COLUMNS, default=3)
    show_photo = models.BooleanField(default=True)
    show_code = models.BooleanField(default=True)
    show_kind = models.BooleanField(default=False)
    show_school_roll = models.BooleanField(default=False)
    show_guardian = models.BooleanField(default=False)
    show_phone = models.BooleanField(default=False)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['institute', 'user'], name='one_attendance_display_per_member')]

class Invoice(TenantModel):
    reference = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    student = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='invoices')
    description = models.CharField(max_length=180)
    amount = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    due_date = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ['-created_at']
        constraints = [models.CheckConstraint(condition=models.Q(amount__gt=0), name='invoice_positive')]
    def clean(self):
        super().clean()
        if self.student_id and self.student.kind != 'student': raise ValidationError({'student': 'Fees must be assigned to a student.'})
    @property
    def paid(self): return sum((p.amount for p in self.payments.all()), Decimal('0'))
    @property
    def balance(self): return self.amount - self.paid
    @property
    def state(self):
        if self.balance == 0: return 'Paid'
        if self.due_date < timezone.localdate(): return 'Overdue'
        return 'Part paid' if self.paid else 'Open'
    @property
    def number(self): return f'INV-{self.pk:05d}'

class Payment(TenantModel):
    METHODS = [('cash', 'Cash'), ('bank', 'Bank transfer'), ('upi', 'UPI · manually verified'), ('cheque', 'Cheque · cleared'), ('sandbox', 'Sandbox gateway')]
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name='payments')
    amount = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    method = models.CharField(max_length=16, choices=METHODS)
    reference = models.CharField(max_length=120, blank=True)
    idempotency_key = models.UUIDField(default=uuid.uuid4, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    class Meta:
        ordering = ['-created_at']
        constraints = [models.CheckConstraint(condition=models.Q(amount__gt=0), name='payment_positive')]
    @property
    def number(self): return f'RCT-{self.pk:06d}'

class AuditEvent(TenantModel):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    action = models.CharField(max_length=80)
    object_type = models.CharField(max_length=40)
    object_id = models.CharField(max_length=80)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta: ordering = ['-created_at']
