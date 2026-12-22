import uuid
from decimal import Decimal
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.core.validators import RegexValidator
from django.db import models
from django.utils import timezone
from django.utils.text import slugify

class Institute(models.Model):
    INSTITUTE_TYPES = [
        ('coaching', 'Coaching / Competitive Exams'),
        ('tuition', 'School / Tuition Centre'),
        ('skill', 'Skill / Coding / Arts Academy'),
        ('school', 'School / College'),
        ('other', 'Other'),
    ]
    name = models.CharField(max_length=120)
    slug = models.SlugField(unique=True)
    institute_type = models.CharField(max_length=24, choices=INSTITUTE_TYPES, default='coaching', blank=True)
    city = models.CharField(max_length=80, blank=True, default='')
    person_code_prefix = models.CharField(max_length=8, default='CD')
    admin_name = models.CharField(max_length=120, blank=True, default='')
    contact_phone = models.CharField(max_length=24, blank=True, default='')
    address = models.CharField(max_length=300, blank=True, default='')
    gstin = models.CharField(max_length=20, blank=True, default='')
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'), validators=[MinValueValidator(Decimal('0.00'))])
    require_admin_payment_confirmation = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    def __str__(self): return self.name

class PlatformPage(models.Model):
    """Operator-edited public information; a missing row uses the shipped copy."""
    key = models.CharField(max_length=20, unique=True)
    title = models.CharField(max_length=120)
    body = models.TextField(max_length=12000)
    contact_email = models.EmailField(blank=True)
    contact_phone = models.CharField(max_length=40, blank=True)
    contact_address = models.CharField(max_length=240, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    def __str__(self): return self.title

class OfficialSiteConfig(models.Model):
    """Superadmin-controlled content and trial offer for the public landing page (/)."""
    announcement_bar = models.CharField(max_length=200, blank=True, default='14-day free trial · Annual plans tailored to your student strength & usability')
    hero_badge = models.CharField(max_length=120, default='14-day free trial · Full workspace access')
    hero_title = models.CharField(max_length=180, default='The operating system for coaching & tuition institutes.')
    hero_subtitle = models.TextField(max_length=600, default='Mark daily attendance in 30 seconds, collect selected-month fees, accept 0%-fee UPI QR or Razorpay/Cashfree/PhonePe, and send WhatsApp reminders—on mobile and desktop.')
    primary_cta_label = models.CharField(max_length=60, default='Start 14-day free trial')
    secondary_cta_label = models.CharField(max_length=60, default='Try interactive demo')
    demo_video_url = models.URLField(blank=True, help_text='Optional MP4 or YouTube/Vimeo URL shown in the product demo section.')
    free_trial_days = models.PositiveSmallIntegerField(default=14, validators=[MinValueValidator(1)])
    offer_title = models.CharField(max_length=140, default='Start your 14-day free trial')
    offer_subtitle = models.TextField(max_length=500, default='Register with your desired username and password. Full workspace access is auto-granted for 14 days—no credit card required.')
    show_demo_section = models.BooleanField(default=True)
    show_faq_section = models.BooleanField(default=True)
    show_pricing_section = models.BooleanField(default=True)
    contact_email = models.EmailField(blank=True, default='kc.koti85131@gmail.com')
    contact_phone = models.CharField(max_length=30, blank=True, default='+91 8309291184')
    checkout_upi_id = models.CharField(max_length=120, default='centredesk@icici', help_text='Platform UPI ID shown on institute self-serve subscription checkout.')
    checkout_payee_name = models.CharField(max_length=120, default='CentreDesk SaaS')
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    @classmethod
    def get_solo(cls):
        obj = cls.objects.first()
        return obj if obj else cls()

class PlatformAlert(models.Model):
    """Superadmin broadcast alerts shown to all users or selected institutes."""
    LEVELS = [('info', 'Info'), ('success', 'Success'), ('warning', 'Warning'), ('error', 'Urgent')]
    title = models.CharField(max_length=120)
    message = models.TextField(max_length=1000)
    level = models.CharField(max_length=12, choices=LEVELS, default='info')
    target_all = models.BooleanField(default=True)
    target_institutes = models.ManyToManyField(Institute, blank=True, related_name='platform_alerts')
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return self.title

class Membership(models.Model):
    ROLES = [('owner', 'Owner'), ('manager', 'Manager'), ('teacher', 'Teacher'), ('accountant', 'Accountant'), ('viewer', 'Viewer')]
    institute = models.ForeignKey(Institute, on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    role = models.CharField(max_length=20, choices=ROLES)
    person = models.ForeignKey('Person', on_delete=models.SET_NULL, null=True, blank=True, related_name='memberships')
    use_custom_permissions = models.BooleanField(default=False)
    custom_permissions = models.JSONField(default=list, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['institute', 'user'], name='one_membership')]

    def effective_permissions(self):
        from .access import PERMISSIONS, ASSIGNABLE_KEYS
        if self.role == 'owner':
            return set(PERMISSIONS['owner'])
        if self.use_custom_permissions:
            return {p for p in (self.custom_permissions or []) if p in ASSIGNABLE_KEYS}
        return set(PERMISSIONS.get(self.role, set()))

class Subscription(models.Model):
    PLANS = [('starter', 'Starter · 100 students'), ('growth', 'Growth · 500 students'), ('scale', 'Scale · 2,000 students')]
    PLAN_DETAILS = {
        'starter': {'price_inr': 499, 'students': 100, 'label': 'Starter', 'summary': 'Up to 100 active students · Unlimited batches & attendance'},
        'growth': {'price_inr': 999, 'students': 500, 'label': 'Growth', 'summary': 'Up to 500 active students · Multi-staff roles, UPI QR & WhatsApp'},
        'scale': {'price_inr': 1999, 'students': 2000, 'label': 'Scale', 'summary': 'Up to 2,000 active students · Priority support & full scale'},
    }
    institute = models.OneToOneField(Institute, on_delete=models.CASCADE)
    plan = models.CharField(max_length=20, choices=PLANS, default='starter')
    status = models.CharField(max_length=20, choices=[('trial', 'Trial'), ('active', 'Active'), ('paused', 'Paused'), ('past_due', 'Past due'), ('cancelled', 'Cancelled')], default='trial')
    valid_until = models.DateField()
    paused_at = models.DateTimeField(null=True, blank=True)
    pause_reason = models.CharField(max_length=240, blank=True)
    custom_student_limit = models.PositiveIntegerField(null=True, blank=True)
    custom_monthly_price_inr = models.PositiveIntegerField(null=True, blank=True, validators=[MinValueValidator(1)])
    custom_annual_price_inr = models.PositiveIntegerField(null=True, blank=True, validators=[MinValueValidator(1)])
    offered_note = models.CharField(max_length=240, blank=True)
    sandbox = models.BooleanField(default=True)
    @property
    def writable(self): return self.status in ('trial', 'active') and self.valid_until >= timezone.localdate()
    @property
    def days_remaining(self): return (self.valid_until - timezone.localdate()).days
    @property
    def is_expired(self): return self.valid_until < timezone.localdate()
    @property
    def student_limit(self):
        if self.custom_student_limit:
            return self.custom_student_limit
        details = self.get_plan_details()
        return details.get(self.plan, {}).get('students', 100)
    @property
    def has_custom_pricing(self):
        return bool(self.custom_annual_price_inr or self.custom_monthly_price_inr)
    def effective_annual_price(self, plan=None):
        target = plan or self.plan
        if target == self.plan:
            if self.custom_annual_price_inr:
                return int(self.custom_annual_price_inr)
            if self.custom_monthly_price_inr:
                return int(self.custom_monthly_price_inr) * 10
        details = self.get_plan_details()
        return int(details.get(target, details.get('starter', {})).get('annual_inr', 4990))
    def effective_monthly_price(self, plan=None):
        target = plan or self.plan
        if target == self.plan and self.custom_monthly_price_inr:
            return int(self.custom_monthly_price_inr)
        details = self.get_plan_details()
        return int(details.get(target, details.get('starter', {})).get('price_inr', 499))
    @classmethod
    def get_plan_details(cls):
        details = {k: dict(v, annual_inr=v['price_inr'] * 10, is_featured=(k == 'growth'), is_active=True) for k, v in cls.PLAN_DETAILS.items()}
        for cfg in PlatformPlanConfig.objects.all():
            if cfg.code in details:
                details[cfg.code] = {
                    'label': cfg.label,
                    'price_inr': cfg.monthly_price_inr,
                    'annual_inr': cfg.annual_price_inr,
                    'students': cfg.student_limit,
                    'summary': cfg.summary,
                    'is_featured': cfg.is_featured,
                    'is_active': cfg.is_active,
                }
        return details

class PlatformPlanConfig(models.Model):
    code = models.CharField(max_length=20, choices=Subscription.PLANS, unique=True)
    label = models.CharField(max_length=60)
    monthly_price_inr = models.PositiveIntegerField()
    annual_price_inr = models.PositiveIntegerField()
    student_limit = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    summary = models.CharField(max_length=240)
    is_featured = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        ordering = ['monthly_price_inr', 'pk']
    def __str__(self):
        return f'{self.label} (₹{self.monthly_price_inr}/mo)'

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
    address = models.CharField(max_length=300, blank=True)
    qualification = models.CharField(max_length=160, blank=True)
    whatsapp_opt_in = models.BooleanField(default=False, help_text='This person or their guardian agreed to receive WhatsApp messages from this centre.')
    guardian = models.CharField(max_length=120, blank=True)
    father_name = models.CharField(max_length=120, blank=True)
    school_roll_number = models.CharField(max_length=40, blank=True)
    aadhaar_last4 = models.CharField(max_length=4, blank=True, validators=[RegexValidator(r'^\d{4}$', 'Enter only the last four digits of Aadhaar.')])
    standard_fee = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(Decimal('0.01'))])
    photo_jpeg = models.BinaryField(blank=True, null=True, editable=False)
    photo_object_key = models.CharField(max_length=255, blank=True, default='', editable=False)
    photo_size_bytes = models.PositiveIntegerField(default=0, editable=False)
    joined_on = models.DateField(default=timezone.localdate)
    active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        ordering = ['name']
        constraints = [models.UniqueConstraint(fields=['institute', 'code'], name='unique_person_code')]
    @property
    def has_photo(self):
        if 'has_photo_flag' in self.__dict__:
            return bool(self.__dict__['has_photo_flag'])
        return bool(self.photo_object_key or self.photo_jpeg)
    @property
    def billing_schedule(self):
        return self.billing_schedules.order_by('-active', 'pk').first()

    def __str__(self): return f'{self.name} · {self.code}'

class PersonStatusEvent(TenantModel):
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name='status_events')
    active = models.BooleanField()
    reason = models.CharField(max_length=200, blank=True, default='')
    changed_at = models.DateTimeField(default=timezone.now)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    class Meta: ordering = ['-changed_at', '-pk']

class WhatsAppConnection(models.Model):
    MODES = [
        ('official_api', 'Official WhatsApp Cloud API (Meta)'),
        ('click_to_chat', 'Paced WhatsApp Web / App links'),
    ]
    institute = models.OneToOneField(Institute, on_delete=models.CASCADE, related_name='whatsapp_connection')
    phone = models.CharField(max_length=16, validators=[RegexValidator(r'^\+?[1-9]\d{7,14}$', 'Enter an international phone number, for example +919876543210.')])
    enabled = models.BooleanField(default=False)
    send_mode = models.CharField(max_length=20, choices=MODES, default='official_api')
    phone_number_id = models.CharField(max_length=80, blank=True, default='')
    business_account_id = models.CharField(max_length=80, blank=True, default='')
    access_token_encrypted = models.TextField(blank=True, default='')
    default_template_name = models.CharField(max_length=120, blank=True, default='')
    default_template_lang = models.CharField(max_length=20, blank=True, default='en_US')
    updated_at = models.DateTimeField(auto_now=True)
    @property
    def has_official_api(self):
        return bool(self.enabled and self.send_mode == 'official_api' and self.phone_number_id.strip() and self.access_token_encrypted.strip())

class AcademicYear(TenantModel):
    name = models.CharField(max_length=40)
    starts_on = models.DateField()
    ends_on = models.DateField()
    is_current = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ['-starts_on', '-pk']
        constraints = [models.UniqueConstraint(fields=['institute', 'name'], name='unique_academic_year_name')]
    def clean(self):
        super().clean()
        if self.starts_on and self.ends_on and self.ends_on <= self.starts_on:
            raise ValidationError('End date must be after start date.')
    def __str__(self):
        return self.name

class Batch(TenantModel):
    FEE_CYCLES = [
        ('none', 'No default batch fee'),
        ('monthly', 'Month-by-month (Monthly)'),
        ('selected_months', 'Selected months (Custom installments)'),
        ('term', 'Every 3 months (Quarterly / Term)'),
    ]
    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=120, blank=True, default='')
    course = models.CharField(max_length=120)
    academic_year = models.ForeignKey(AcademicYear, on_delete=models.SET_NULL, null=True, blank=True, related_name='batches')
    fee_cycle = models.CharField(max_length=16, choices=FEE_CYCLES, default='none')
    default_fee = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(Decimal('0.01'))])
    due_day = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1)])
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    teacher = models.ForeignKey(Person, on_delete=models.SET_NULL, null=True, blank=True, related_name='teaching_batches')
    additional_teachers = models.ManyToManyField(Person, blank=True, related_name='additional_teaching_batches')
    staff_members = models.ManyToManyField(Person, blank=True, related_name='staff_batches')
    active = models.BooleanField(default=True)
    closed_on = models.DateField(null=True, blank=True)
    class Meta:
        ordering = ['name']
        constraints = [models.UniqueConstraint(fields=['institute', 'slug'], name='unique_batch_slug')]
    def _generate_unique_slug(self):
        base = slugify(self.name)[:100] or 'batch'
        candidate = base
        idx = 2
        qs = Batch.objects.filter(institute_id=self.institute_id).exclude(pk=self.pk)
        while qs.filter(slug=candidate).exists():
            suffix = f'-{idx}'
            candidate = f'{base[:120 - len(suffix)]}{suffix}'
            idx += 1
        return candidate
    def save(self, *args, **kwargs):
        for attr in ('name', 'course'):
            raw_val = getattr(self, attr, '')
            if raw_val:
                cleaned = ' '.join(raw_val.split())
                if cleaned == cleaned.lower():
                    cleaned = ' '.join(w.capitalize() for w in cleaned.split())
                setattr(self, attr, cleaned)
        if not self.slug:
            self.slug = self._generate_unique_slug()
        super().save(*args, **kwargs)
    def clean(self):
        super().clean()
        if self.teacher_id and self.teacher.kind != 'teacher': raise ValidationError({'teacher': 'Choose teaching staff.'})
        if self.fee_cycle in ('monthly', 'term') and not self.default_fee:
            raise ValidationError({'default_fee': 'Enter the fee amount for this billing cycle.'})
        if self.due_day and self.due_day > 28:
            raise ValidationError({'due_day': 'Choose a due day from 1 to 28.'})
    @property
    def is_selected_months(self):
        return self.fee_cycle == 'selected_months'
    @property
    def fee_interval_months(self):
        return 1 if self.fee_cycle == 'monthly' else (3 if self.fee_cycle == 'term' else None)
    @property
    def fee_summary_label(self):
        if self.fee_cycle == 'none':
            return 'No default fee'
        if self.fee_cycle == 'selected_months':
            insts = list(self.fee_installments.all())
            cnt = len(insts)
            total = sum((i.amount for i in insts), Decimal('0')) if insts else (self.default_fee or Decimal('0'))
            return f'Selected months ({cnt}) · ₹{total:.0f}'
        amt = f'₹{self.default_fee:.0f}' if self.default_fee else ''
        return f'{self.get_fee_cycle_display()} · {amt}'.strip(' ·')
    def __str__(self): return self.name

class BatchFeeInstallment(TenantModel):
    """Target collection month and amount for a selected-months batch fee plan."""
    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name='fee_installments')
    billing_month = models.DateField()
    amount = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    due_day = models.PositiveSmallIntegerField(null=True, blank=True, validators=[MinValueValidator(1)])
    label = models.CharField(max_length=80, blank=True, default='')
    class Meta:
        ordering = ['billing_month', 'pk']
        constraints = [
            models.UniqueConstraint(fields=['batch', 'billing_month'], name='unique_batch_installment_month'),
            models.CheckConstraint(condition=models.Q(amount__gt=0), name='batch_installment_positive'),
        ]
    def clean(self):
        super().clean()
        if self.billing_month and self.billing_month.day != 1:
            raise ValidationError({'billing_month': 'Choose the first day of a month.'})
        if self.due_day is not None and self.due_day > 28:
            raise ValidationError({'due_day': 'Choose a due day from 1 to 28.'})
    def __str__(self):
        return f'{self.batch.name} · {self.billing_month:%b %Y} · ₹{self.amount}'

class Enrollment(TenantModel):
    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name='enrollments')
    student = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='enrollments')
    enrolled_on = models.DateField(default=timezone.localdate)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['batch', 'student'], name='unique_enrollment')]
    def clean(self):
        super().clean()
        if self.student_id and self.student.kind != 'student': raise ValidationError({'student': 'Choose a student.'})

class ClassSession(TenantModel):
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name='sessions')
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    room = models.CharField(max_length=80, blank=True, default='')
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
    batch = models.ForeignKey(Batch, on_delete=models.SET_NULL, null=True, blank=True, related_name='attendance_records')
    date = models.DateField()
    status = models.CharField(max_length=12, choices=STATUSES)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['person', 'batch', 'date'], condition=models.Q(batch__isnull=False), name='one_batch_daily_attendance'),
            models.UniqueConstraint(fields=['person', 'date'], condition=models.Q(batch__isnull=True), name='one_centre_daily_attendance'),
        ]
        ordering = ['-date', 'person__name']

class AttendanceDisplayPreference(TenantModel):
    LAYOUTS = [('list', 'List'), ('grid', 'Cards'), ('quick', 'Quick grid')]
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

class BillingSchedule(TenantModel):
    INTERVALS = [(1, 'Monthly'), (2, 'Every 2 months'), (3, 'Quarterly')]
    SCHEDULE_MODES = [('recurring', 'Recurring'), ('selected_months', 'Selected months')]
    student = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='billing_schedules')
    batch = models.ForeignKey(Batch, on_delete=models.SET_NULL, null=True, blank=True, related_name='billing_schedules')
    schedule_mode = models.CharField(max_length=20, choices=SCHEDULE_MODES, default='recurring')
    selected_months_plan = models.JSONField(default=list, blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    interval_months = models.PositiveSmallIntegerField(choices=INTERVALS, default=1)
    starts_on = models.DateField()
    ends_on = models.DateField(null=True, blank=True)
    due_day = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1)])
    active = models.BooleanField(default=True)
    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['student', 'batch'], condition=models.Q(batch__isnull=False), name='one_schedule_per_student_batch'),
            models.UniqueConstraint(fields=['student'], condition=models.Q(batch__isnull=True), name='one_general_schedule_per_student'),
        ]
    def clean(self):
        super().clean()
        if self.student_id and self.student.kind != 'student': raise ValidationError({'student': 'Choose a student.'})
        if self.starts_on and self.starts_on.day != 1: raise ValidationError({'starts_on': 'Choose the first day of a month.'})
        if self.starts_on and self.ends_on and self.ends_on < self.starts_on: raise ValidationError({'ends_on': 'Billing end date cannot be earlier than the first billing date.'})
        if self.due_day and self.due_day > 28: raise ValidationError({'due_day': 'Choose a day from 1 to 28.'})
        if self.schedule_mode == 'selected_months':
            if not isinstance(self.selected_months_plan, list) or not self.selected_months_plan:
                raise ValidationError({'selected_months_plan': 'Select at least one collection month with an amount.'})
            seen_months = set()
            for item in self.selected_months_plan:
                if not isinstance(item, dict) or not item.get('month'):
                    raise ValidationError({'selected_months_plan': 'Each selected installment must include a valid month.'})
                if item['month'] in seen_months:
                    raise ValidationError({'selected_months_plan': f'Duplicate month {item["month"]} in schedule.'})
                seen_months.add(item['month'])
                try:
                    amt = Decimal(str(item.get('amount', '0')))
                    if amt <= 0:
                        raise ValidationError({'selected_months_plan': 'Each selected month fee must be greater than zero.'})
                except Exception as exc:
                    if isinstance(exc, ValidationError):
                        raise
                    raise ValidationError({'selected_months_plan': 'Enter a valid fee amount for every selected month.'})
    @property
    def cycle_summary(self):
        if self.schedule_mode == 'selected_months':
            cnt = len(self.selected_months_plan or [])
            return f'Selected months ({cnt})'
        return self.get_interval_months_display()

class BillingWaiver(TenantModel):
    """A documented fee-free period before the first scheduled invoice."""
    schedule = models.OneToOneField(BillingSchedule, on_delete=models.PROTECT, related_name='prebilling_waiver')
    starts_on = models.DateField()
    ends_on = models.DateField()
    reason = models.CharField(max_length=240)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)
    def clean(self):
        super().clean()
        if self.starts_on and self.ends_on and self.ends_on < self.starts_on:
            raise ValidationError({'ends_on': 'End must be on or after the start.'})
        if self.schedule_id and self.starts_on and self.ends_on:
            if self.starts_on < self.schedule.student.joined_on or self.ends_on >= self.schedule.starts_on:
                raise ValidationError('A pre-billing waiver must be between joining and the first billing month.')

class PaymentGatewayConnection(TenantModel):
    PROVIDERS = [
        ('razorpay', 'Razorpay'),
        ('cashfree', 'Cashfree'),
        ('phonepe', 'PhonePe PG'),
        ('payu', 'PayU'),
        ('upi_direct', 'Direct UPI ID / QR (0% fee)'),
        ('custom_link', 'Custom Payment Link'),
    ]
    provider = models.CharField(max_length=20, choices=PROVIDERS)
    key_id = models.CharField(max_length=120, blank=True)
    encrypted_key_secret = models.TextField(blank=True)
    encrypted_webhook_secret = models.TextField(blank=True)
    encrypted_config = models.TextField(blank=True)
    webhook_token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    enabled = models.BooleanField(default=False)
    is_default = models.BooleanField(default=False)
    test_mode = models.BooleanField(default=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['institute', 'provider'], name='one_gateway_provider_per_institute')]

class Invoice(TenantModel):
    reference = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    student = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='invoices')
    batch = models.ForeignKey(Batch, on_delete=models.SET_NULL, null=True, blank=True, related_name='invoices')
    description = models.CharField(max_length=180)
    amount = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    due_date = models.DateField()
    billing_schedule = models.ForeignKey(BillingSchedule, on_delete=models.PROTECT, null=True, blank=True, related_name='invoices')
    period_start = models.DateField(null=True, blank=True)
    period_end = models.DateField(null=True, blank=True)
    waived = models.BooleanField(default=False)
    waived_reason = models.CharField(max_length=240, blank=True)
    waived_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='waived_invoices')
    waived_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ['-created_at']
        constraints = [models.CheckConstraint(condition=models.Q(amount__gt=0), name='invoice_positive'), models.UniqueConstraint(fields=['billing_schedule', 'period_start'], name='one_invoice_per_schedule_period')]
    def clean(self):
        super().clean()
        if self.student_id and self.student.kind != 'student': raise ValidationError({'student': 'Fees must be assigned to a student.'})
        if self.billing_schedule_id and self.student_id != self.billing_schedule.student_id:
            raise ValidationError({'billing_schedule': 'Billing schedule belongs to another student.'})
        if self.billing_schedule_id and (not self.period_start or not self.period_end or self.period_end < self.period_start):
            raise ValidationError('A scheduled invoice needs a valid billing period.')
    @property
    def paid(self): return sum((p.amount for p in self.payments.all() if p.status == 'confirmed'), Decimal('0'))
    @property
    def pending_confirmation_amount(self): return sum((p.amount for p in self.payments.all() if p.status == 'pending_confirmation'), Decimal('0'))
    @property
    def balance(self): return Decimal('0') if self.waived else self.amount - self.paid
    @property
    def available_balance(self): return Decimal('0') if self.waived else self.amount - self.paid - self.pending_confirmation_amount
    @property
    def state(self):
        if self.waived: return 'Waived'
        if self.balance == 0: return 'Paid'
        if self.pending_confirmation_amount > 0 and self.available_balance == 0: return 'Pending confirmation'
        if self.due_date < timezone.localdate(): return 'Overdue'
        return 'Part paid' if self.paid else 'Open'
    @property
    def number(self): return f'INV-{self.pk:05d}'

class PaymentCollection(TenantModel):
    """Single collection submission linking one or more per-invoice Payment allocations."""
    student = models.ForeignKey(Person, on_delete=models.PROTECT, related_name='payment_collections')
    idempotency_key = models.UUIDField(default=uuid.uuid4, unique=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    method = models.CharField(max_length=16)
    reference = models.CharField(max_length=120, blank=True)
    require_confirmation = models.BooleanField(default=False)
    requested_invoice_ids = models.JSONField(default=list, blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ['-created_at']
        constraints = [models.CheckConstraint(condition=models.Q(amount__gt=0), name='collection_positive')]


class Payment(TenantModel):
    METHODS = [('cash', 'Cash'), ('bank', 'Bank transfer'), ('upi', 'UPI · manually verified'), ('cheque', 'Cheque · cleared'), ('sandbox', 'Sandbox gateway'), ('gateway_test', 'Test gateway'), ('gateway_live', 'Online gateway')]
    STATUSES = [('confirmed', 'Confirmed'), ('pending_confirmation', 'Pending admin confirmation'), ('rejected', 'Rejected'), ('refunded', 'Refunded')]
    collection = models.ForeignKey(PaymentCollection, on_delete=models.PROTECT, null=True, blank=True, related_name='payments')
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name='payments')
    amount = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    method = models.CharField(max_length=16, choices=METHODS)
    status = models.CharField(max_length=24, choices=STATUSES, default='confirmed')
    reference = models.CharField(max_length=120, blank=True)
    idempotency_key = models.UUIDField(default=uuid.uuid4, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='confirmed_payments')
    confirmed_at = models.DateTimeField(null=True, blank=True)
    refunded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='refunded_payments')
    refunded_at = models.DateTimeField(null=True, blank=True)
    refund_reason = models.CharField(max_length=240, blank=True, default='')
    class Meta:
        ordering = ['-created_at']
        constraints = [models.CheckConstraint(condition=models.Q(amount__gt=0), name='payment_positive')]
    @property
    def number(self): return f'RCT-{self.pk:06d}'

class OnlinePaymentAttempt(TenantModel):
    STATUSES = [('creating', 'Creating'), ('pending', 'Pending'), ('paid', 'Paid'), ('failed', 'Failed'), ('reconcile', 'Needs reconciliation')]
    connection = models.ForeignKey(PaymentGatewayConnection, on_delete=models.PROTECT)
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name='online_attempts')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    token = models.UUIDField(default=uuid.uuid4, unique=True)
    provider_link_id = models.CharField(max_length=120, null=True, blank=True, default=None)
    checkout_url = models.URLField(blank=True)
    status = models.CharField(max_length=12, choices=STATUSES, default='creating')
    source = models.CharField(max_length=12, choices=[('office', 'Office'), ('public', 'Public')])
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    payment = models.OneToOneField(Payment, on_delete=models.PROTECT, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    def save(self, *args, **kwargs):
        if self.provider_link_id == '':
            self.provider_link_id = None
        super().save(*args, **kwargs)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['connection', 'provider_link_id'], name='unique_gateway_link_per_connection'), models.CheckConstraint(condition=models.Q(amount__gt=0), name='online_attempt_positive')]

class GatewayWebhookEvent(TenantModel):
    connection = models.ForeignKey(PaymentGatewayConnection, on_delete=models.PROTECT)
    event_id = models.CharField(max_length=120)
    attempt = models.ForeignKey(OnlinePaymentAttempt, on_delete=models.PROTECT)
    received_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['connection', 'event_id'], name='unique_gateway_webhook_event')]

class AuditEvent(TenantModel):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    action = models.CharField(max_length=80)
    object_type = models.CharField(max_length=40)
    object_id = models.CharField(max_length=80)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta: ordering = ['-created_at']

class Enquiry(TenantModel):
    STATUSES = [('new', 'New'), ('contacted', 'Contacted'), ('follow_up', 'Follow-up'), ('converted', 'Converted'), ('lost', 'Closed / Lost')]
    student_name = models.CharField(max_length=120)
    guardian_name = models.CharField(max_length=120, blank=True)
    phone = models.CharField(max_length=24, blank=True)
    email = models.EmailField(blank=True)
    course_interest = models.CharField(max_length=120, blank=True)
    preferred_batch = models.ForeignKey(Batch, on_delete=models.SET_NULL, null=True, blank=True, related_name='enquiries')
    source = models.CharField(max_length=60, blank=True, default='Walk-in')
    status = models.CharField(max_length=20, choices=STATUSES, default='new')
    follow_up_date = models.DateField(null=True, blank=True)
    notes = models.TextField(max_length=500, blank=True)
    converted_person = models.ForeignKey(Person, on_delete=models.SET_NULL, null=True, blank=True, related_name='source_enquiries')
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ['-created_at']
    def __str__(self):
        return f'{self.student_name} ({self.get_status_display()})'

class PlatformGatewayConfig(models.Model):
    PROVIDERS = [
        ('razorpay', 'Razorpay'),
        ('cashfree', 'Cashfree PG'),
        ('phonepe', 'PhonePe PG'),
        ('payu', 'PayU'),
        ('upi_direct', 'Direct UPI ID / QR (0% fee)'),
        ('custom_link', 'Custom Payment Link'),
    ]
    provider = models.CharField(max_length=20, choices=PROVIDERS, unique=True)
    enabled = models.BooleanField(default=False)
    test_mode = models.BooleanField(default=True)
    key_id = models.CharField(max_length=160, blank=True)
    encrypted_key_secret = models.TextField(blank=True)
    encrypted_webhook_secret = models.TextField(blank=True)
    encrypted_config = models.TextField(blank=True)
    webhook_token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['provider']

    def __str__(self):
        return f'{self.get_provider_display()} ({ "Test" if self.test_mode else "Live" })'


class SubscriptionOrder(models.Model):
    CYCLES = [('monthly', 'Monthly'), ('annual', 'Annual (10 months · 2 months free)')]
    STATUSES = [
        ('pending', 'Awaiting online payment'),
        ('pending_verification', 'Pending verification'),
        ('paid', 'Activated / Paid'),
        ('failed', 'Failed'),
        ('refunded', 'Refunded'),
        ('cancelled', 'Cancelled'),
    ]
    institute = models.ForeignKey(Institute, on_delete=models.CASCADE, related_name='subscription_orders')
    plan = models.CharField(max_length=20, choices=Subscription.PLANS)
    billing_cycle = models.CharField(max_length=12, choices=CYCLES, default='monthly')
    amount_inr = models.PositiveIntegerField()
    provider = models.CharField(max_length=20, blank=True)
    test_mode = models.BooleanField(default=True)
    token = models.UUIDField(default=uuid.uuid4, editable=False, db_index=True)
    provider_order_id = models.CharField(max_length=120, blank=True)
    provider_payment_id = models.CharField(max_length=120, blank=True)
    provider_event_id = models.CharField(max_length=120, null=True, blank=True, unique=True)
    payment_url = models.URLField(max_length=500, blank=True)
    utr_reference = models.CharField(max_length=80, blank=True, default='')
    status = models.CharField(max_length=24, choices=STATUSES, default='pending')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    class Meta:
        ordering = ['-created_at']
    @property
    def number(self):
        return f'SUB-{self.pk:05d}'
