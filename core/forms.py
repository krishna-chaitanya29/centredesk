import json
import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import RegexValidator
from django.db.models import Q
from django.utils import timezone
from io import BytesIO
from PIL import Image, ImageOps, UnidentifiedImageError
from .models import Person, Batch, BatchFeeInstallment, Enrollment, ClassSession, Invoice, Payment, Membership, Subscription, WhatsAppConnection, AttendanceDisplayPreference, BillingSchedule, BillingWaiver, OfficialSiteConfig, PlatformAlert, Institute, Enquiry, AcademicYear, SubscriptionOrder, PlatformPlanConfig
from .services import parse_month_str

PHONE_REGEX = r'^\+?[0-9][0-9 ()-]{7,23}$'
PHONE_ERROR = 'Enter a valid phone number.'
phone_validator = RegexValidator(PHONE_REGEX, PHONE_ERROR)

def _normalize_phone(value):
    digits = re.sub(r'\D', '', value or '')
    if len(digits) == 12 and digits.startswith('91'):
        return digits[2:]
    if len(digits) == 11 and digits.startswith('0'):
        return digits[1:]
    return digits

def validate_real_phone(value):
    digits = re.sub(r'\D', '', value or '')
    if len(digits) < 10 or len(digits) > 15 or len(set(digits)) == 1 or len(set(digits[-10:])) == 1:
        raise forms.ValidationError('Enter a valid 10-digit phone number (avoid repeated digits like 0000000000).')
    return value

class InstituteForm(forms.Form):
    institute_name = forms.CharField(max_length=120, label='Institute or coaching centre name')
    institute_type = forms.ChoiceField(choices=Institute.INSTITUTE_TYPES, initial='coaching', required=False, label='Institute type')
    city = forms.CharField(max_length=80, required=False, label='City')
    admin_name = forms.CharField(max_length=120, label='Owner / admin full name')
    contact_phone = forms.RegexField(PHONE_REGEX, max_length=24, label='Phone / WhatsApp number', error_messages={'invalid': PHONE_ERROR}, widget=forms.TextInput(attrs={'type': 'tel', 'inputmode': 'tel'}))
    address = forms.CharField(max_length=300, label='Institute or coaching centre address', widget=forms.Textarea(attrs={'rows': 2}))

def _validate_unique_ci_username(username, *, context_label='login'):
    uname = (username or '').strip()
    if uname and User.objects.filter(username__iexact=uname).exists():
        base = re.sub(r'[^A-Za-z0-9_.-]+', '', uname)[:12] or 'user'
        suffix = 2
        while User.objects.filter(username__iexact=f'{base}{suffix}').exists() and suffix < 20:
            suffix += 1
        raise forms.ValidationError(f'Username "{uname}" is already taken for a {context_label}. Try "{base}{suffix}" or another unique username.')
    return uname


class SignupForm(UserCreationForm):
    institute_name = forms.CharField(max_length=120, label='Institute or coaching centre name')
    institute_type = forms.ChoiceField(choices=Institute.INSTITUTE_TYPES, initial='coaching', required=False, label='Institute type')
    city = forms.CharField(max_length=80, required=False, label='City')
    admin_name = forms.CharField(max_length=120, label='Owner / admin full name')
    contact_phone = forms.RegexField(PHONE_REGEX, max_length=24, label='Phone / WhatsApp number', error_messages={'invalid': PHONE_ERROR}, widget=forms.TextInput(attrs={'type': 'tel', 'inputmode': 'tel'}))
    address = forms.CharField(max_length=300, label='Institute or coaching centre address', widget=forms.Textarea(attrs={'rows': 2}))
    email = forms.EmailField(required=True, label='Owner email address')
    class Meta:
        model = User
        fields = ['username', 'email', 'admin_name', 'contact_phone', 'institute_name', 'institute_type', 'city', 'address', 'password1', 'password2']
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['username'].help_text = 'Choose your desired login username.'
        self.fields['institute_name'].widget.attrs['placeholder'] = 'e.g. BrightPath Academy'
        self.fields['contact_phone'].widget.attrs['placeholder'] = '+91 98765 43210'
        self.fields['address'].widget.attrs['placeholder'] = 'Street, area, city, state'
    def clean_username(self):
        return _validate_unique_ci_username(self.cleaned_data.get('username'), context_label='CentreDesk account')

class TenantForm(forms.ModelForm):
    def __init__(self, *args, tenant, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.institute = tenant
        for field in self.fields.values():
            if isinstance(field, forms.ModelChoiceField): field.queryset = field.queryset.filter(institute=tenant)

def _parse_month_input(value):
    raw = (value or '').strip()
    if not raw:
        return None
    m = re.fullmatch(r'(\d{4})-(\d{2})(?:-\d{2})?', raw)
    if not m:
        raise forms.ValidationError('Enter a valid month in YYYY-MM format (for example 2026-12).')
    year, month = int(m.group(1)), int(m.group(2))
    if not (2000 <= year <= 2100 and 1 <= month <= 12):
        raise forms.ValidationError('Enter a valid month in YYYY-MM format.')
    return timezone.localdate().replace(year=year, month=month, day=1)


class PersonForm(TenantForm):
    code_prefix = forms.RegexField(r'^[A-Za-z]{1,8}$', max_length=8, label='Centre code prefix', help_text='Letters only. Codes are assigned in order, such as CD001, CD002.')
    batches = forms.ModelMultipleChoiceField(queryset=Batch.objects.none(), required=False, widget=forms.CheckboxSelectMultiple, label='Batches', help_text='Optional. Toggle each batch to assign this person.')
    photo_capture = forms.FileField(required=False, label='Take photo', widget=forms.ClearableFileInput(attrs={'accept': 'image/*', 'capture': 'environment'}), help_text='On a phone, this opens the camera when supported.')
    photo_upload = forms.FileField(required=False, label='Upload photo', widget=forms.ClearableFileInput(attrs={'accept': 'image/jpeg,image/png,image/webp'}), help_text='JPEG, PNG or WebP, up to 12 MB. Stored photos are resized and compressed.')
    remove_photo = forms.BooleanField(required=False, label='Remove existing photo')
    loaded_updated_at = forms.CharField(required=False, widget=forms.HiddenInput())
    admission_fee_cycle = forms.ChoiceField(
        choices=[('', 'Inherit from batch / set later'), ('1', 'Monthly fee plan'), ('3', 'Term / Quarterly fee plan'), ('selected_months', 'Selected months (from chosen batch)'), ('0', 'Reference only (no auto-bills)')],
        required=False, label='Fee billing cycle',
        help_text='Automatically sets up the student fee plan (including batch selected-month installments) on save.',
    )
    fee_start_month = forms.CharField(
        required=False, label='First fee month',
        widget=forms.TextInput(attrs={'type': 'month'}),
        help_text='Month to start generating fees (defaults to current month).',
    )
    fee_due_day = forms.IntegerField(
        min_value=1, max_value=28, required=False, label='Fee due day (1–28)',
        widget=forms.NumberInput(attrs={'min': 1, 'max': 28, 'placeholder': 'Batch default (1–28)'}),
        help_text='Day of each billing month when fees are due. Leave blank to use the selected batch due day.',
    )
    class Meta:
        model = Person
        fields = ['name', 'kind', 'email', 'phone', 'guardian', 'standard_fee', 'joined_on', 'active']
        labels = {'guardian': 'Father / mother / guardian', 'standard_fee': 'Monthly / cycle fee (INR)', 'active': 'Active'}
        help_texts = {'standard_fee': 'Leave blank to use the selected batch default fee.', 'active': 'Uncheck to mark as Discontinued without erasing attendance or fee receipts.'}
        widgets = {
            'kind': forms.HiddenInput(),
            'joined_on': forms.DateInput(attrs={'type': 'date'}),
            'phone': forms.TextInput(attrs={'type': 'tel', 'inputmode': 'tel', 'placeholder': '+91 98765 43210'}),
        }
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        tenant = self.instance.institute
        self.fields['kind'].required = False
        if not self.instance.pk:
            self.fields['kind'].initial = 'student'
        selected_kind = self.data.get('kind') if self.is_bound else (self.instance.kind or 'student')
        if not selected_kind:
            selected_kind = 'student'
        self.fields['guardian'].required = selected_kind == 'student'
        self.fields['batches'].queryset = Batch.objects.filter(institute=tenant, active=True)
        if self.instance.pk:
            self.fields.pop('code_prefix')
            self.fields.pop('admission_fee_cycle')
            self.fields.pop('fee_start_month')
            self.fields.pop('fee_due_day')
            if self.instance.updated_at:
                self.fields['loaded_updated_at'].initial = self.instance.updated_at.isoformat()
            student_ids = Enrollment.objects.filter(student=self.instance).values_list('batch_id', flat=True)
            teacher_ids = Batch.objects.filter(institute=tenant).filter(Q(teacher=self.instance) | Q(additional_teachers=self.instance)).values_list('pk', flat=True)
            staff_ids = self.instance.staff_batches.values_list('pk', flat=True)
            selected = list(set(student_ids) | set(teacher_ids) | set(staff_ids))
            self.fields['batches'].queryset = Batch.objects.filter(institute=tenant).filter(Q(active=True) | Q(pk__in=selected)).distinct()
            self.fields['batches'].initial = selected
        else:
            self.fields['code_prefix'].initial = tenant.person_code_prefix
            if not self.is_bound:
                self.fields['admission_fee_cycle'].initial = '1'
                self.fields['fee_start_month'].initial = timezone.localdate().strftime('%Y-%m')
        if not self.instance.has_photo: self.fields.pop('remove_photo')
        field_order = ['name', 'kind', 'code_prefix', 'guardian', 'batches', 'standard_fee']
        if 'admission_fee_cycle' in self.fields:
            field_order += ['admission_fee_cycle', 'fee_start_month', 'fee_due_day']
        field_order += ['email', 'phone', 'joined_on', 'active', 'photo_capture', 'photo_upload', 'remove_photo', 'loaded_updated_at']
        self.order_fields(field_order)
    def clean_code_prefix(self): return self.cleaned_data['code_prefix'].upper()
    def clean_fee_start_month(self):
        return _parse_month_input(self.cleaned_data.get('fee_start_month'))
    def clean_kind(self):
        return self.cleaned_data.get('kind') or (self.instance.kind if self.instance and self.instance.pk else 'student')
    def clean_phone(self):
        value = (self.cleaned_data.get('phone') or '').strip()
        if value:
            phone_validator(value)
            validate_real_phone(value)
        return value
    def clean(self):
        data = super().clean()
        if self.instance.pk and self.instance.updated_at:
            loaded_at = (data.get('loaded_updated_at') or '').strip()
            if loaded_at and loaded_at != self.instance.updated_at.isoformat():
                raise forms.ValidationError('This record was updated in another tab or by another user. Reload the page before saving your changes.')
        if data.get('kind') == 'student':
            if not (data.get('guardian') or '').strip(): self.add_error('guardian', 'Enter a father, mother or guardian name for a student.')
        else:
            data['guardian'] = ''
            data['standard_fee'] = None
        name = (data.get('name') or '').strip()
        phone_digits = _normalize_phone(data.get('phone'))
        if name and phone_digits and data.get('active', True):
            candidates = Person.objects.filter(institute=self.instance.institute, active=True, name__iexact=name).exclude(pk=self.instance.pk).exclude(phone='')
            if any(_normalize_phone(existing) == phone_digits for existing in candidates.values_list('phone', flat=True)):
                self.add_error('phone', 'A person with this name and phone number already exists in this centre.')
        if data.get('photo_capture') and data.get('photo_upload'):
            self.add_error('photo_upload', 'Choose either Take photo or Upload photo.')
        if self.instance.pk and data.get('kind') == 'teacher':
            primary_ids = set(self.instance.teaching_batches.values_list('pk', flat=True))
            selected_ids = {batch.pk for batch in data.get('batches', [])}
            if not primary_ids.issubset(selected_ids): self.add_error('batches', 'Change a lead teacher from the batch edit page first.')
        return data
    def _photo_bytes(self, upload):
        if not upload: return None
        if upload.size > 12 * 1024 * 1024: raise forms.ValidationError('Choose an image smaller than 12 MB.')
        try:
            upload.seek(0)
            with Image.open(upload) as source:
                if source.format not in ('JPEG', 'PNG', 'WEBP'): raise forms.ValidationError('Choose a JPEG, PNG or WebP image.')
                if source.width * source.height > 24_000_000: raise forms.ValidationError('Choose an image smaller than 24 megapixels.')
                source.load()
                image = ImageOps.exif_transpose(source)
                image.thumbnail((640, 640))
                if image.mode in ('RGBA', 'LA') or 'transparency' in image.info:
                    rgba = image.convert('RGBA')
                    rgb = Image.new('RGB', image.size, 'white')
                    rgb.paste(rgba, mask=rgba.getchannel('A'))
                    image = rgb
                else: image = image.convert('RGB')
                for quality in (82, 74, 66):
                    output = BytesIO()
                    image.save(output, format='JPEG', quality=quality, optimize=True)
                    if output.tell() <= 350_000: return output.getvalue()
                raise forms.ValidationError('Choose a simpler image; the processed photo is too large.')
        except (UnidentifiedImageError, OSError, ValueError):
            raise forms.ValidationError('Choose a valid image file.')
    def clean_photo_capture(self): return self._photo_bytes(self.cleaned_data['photo_capture'])
    def clean_photo_upload(self): return self._photo_bytes(self.cleaned_data['photo_upload'])
    def save(self, commit=True):
        person = super().save(commit=False)
        person._pending_photo_bytes = self.cleaned_data.get('photo_capture') or self.cleaned_data.get('photo_upload')
        person._pending_remove_photo = bool(self.cleaned_data.get('remove_photo'))
        if commit:
            person.save()
            from .storage import apply_pending_person_photo
            apply_pending_person_photo(person)
        return person

class TeacherForm(TenantForm):
    code_prefix = forms.RegexField(r'^[A-Za-z]{1,8}$', max_length=8, label='Centre code prefix', help_text='Letters only. Codes are assigned in order, such as CD001, CD002.')
    kind = forms.ChoiceField(choices=[('teacher', 'Teaching staff'), ('staff', 'Other staff')], initial='teacher', label='Role')
    email = forms.EmailField(required=True, label='Email address', widget=forms.EmailInput(attrs={'placeholder': 'teacher@example.com'}))
    phone = forms.RegexField(PHONE_REGEX, max_length=24, required=True, label='Phone / WhatsApp', error_messages={'invalid': PHONE_ERROR}, widget=forms.TextInput(attrs={'type': 'tel', 'inputmode': 'tel', 'placeholder': '+91 98765 43210'}))
    address = forms.CharField(max_length=300, required=False, label='Address', widget=forms.Textarea(attrs={'rows': 2, 'placeholder': 'Street, area, city'}))
    qualification = forms.CharField(max_length=160, required=False, label='Qualification', widget=forms.TextInput(attrs={'placeholder': 'e.g. M.Sc Mathematics, B.Ed'}))
    batches = forms.ModelMultipleChoiceField(queryset=Batch.objects.none(), required=False, widget=forms.CheckboxSelectMultiple, label='Batches', help_text='Optional. Assign batches for this teacher or staff member.')
    photo_capture = forms.FileField(required=False, label='Take photo', widget=forms.ClearableFileInput(attrs={'accept': 'image/*', 'capture': 'environment'}))
    photo_upload = forms.FileField(required=False, label='Upload photo', widget=forms.ClearableFileInput(attrs={'accept': 'image/jpeg,image/png,image/webp'}))
    remove_photo = forms.BooleanField(required=False, label='Remove existing photo')
    loaded_updated_at = forms.CharField(required=False, widget=forms.HiddenInput())
    class Meta:
        model = Person
        fields = ['name', 'kind', 'email', 'phone', 'address', 'qualification', 'joined_on', 'active']
        help_texts = {'active': 'Uncheck to mark as Discontinued without erasing batch or attendance history.'}
        widgets = {'joined_on': forms.DateInput(attrs={'type': 'date'})}
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        tenant = self.instance.institute
        if not self.instance.pk and not self.is_bound:
            self.instance.kind = 'teacher'
        self.fields['kind'].required = False
        self.fields['batches'].queryset = Batch.objects.filter(institute=tenant, active=True)
        if self.instance.pk:
            self.fields.pop('code_prefix')
            if self.instance.updated_at:
                self.fields['loaded_updated_at'].initial = self.instance.updated_at.isoformat()
            teacher_ids = set(Batch.objects.filter(institute=tenant).filter(Q(teacher=self.instance) | Q(additional_teachers=self.instance)).values_list('pk', flat=True))
            staff_ids = set(self.instance.staff_batches.values_list('pk', flat=True))
            selected = list(teacher_ids | staff_ids)
            self.fields['batches'].queryset = Batch.objects.filter(institute=tenant).filter(Q(active=True) | Q(pk__in=selected)).distinct()
            self.fields['batches'].initial = selected
        else:
            self.fields['code_prefix'].initial = tenant.person_code_prefix
        if not self.instance.has_photo:
            self.fields.pop('remove_photo')
        self.order_fields(['name', 'kind', 'email', 'phone', 'address', 'qualification', 'code_prefix', 'batches', 'joined_on', 'active', 'photo_capture', 'photo_upload', 'remove_photo', 'loaded_updated_at'])
    def clean_code_prefix(self): return self.cleaned_data['code_prefix'].upper()
    def clean_fee_start_month(self):
        return _parse_month_input(self.cleaned_data.get('fee_start_month'))
    def clean_kind(self):
        return self.cleaned_data.get('kind') or 'teacher'
    def clean_phone(self):
        value = (self.cleaned_data.get('phone') or '').strip()
        phone_validator(value)
        validate_real_phone(value)
        return value
    def clean(self):
        data = super().clean()
        if data.get('kind') not in ('teacher', 'staff'):
            data['kind'] = 'teacher'
        if self.instance.pk and self.instance.updated_at:
            loaded_at = (data.get('loaded_updated_at') or '').strip()
            if loaded_at and loaded_at != self.instance.updated_at.isoformat():
                raise forms.ValidationError('This record was updated in another tab or by another user. Reload the page before saving your changes.')
        name = (data.get('name') or '').strip()
        phone_digits = _normalize_phone(data.get('phone'))
        if name and phone_digits and data.get('active', True):
            candidates = Person.objects.filter(institute=self.instance.institute, active=True, name__iexact=name).exclude(pk=self.instance.pk).exclude(phone='')
            if any(_normalize_phone(existing) == phone_digits for existing in candidates.values_list('phone', flat=True)):
                raise forms.ValidationError('An active person with this name and phone number already exists in this institute.')
        return data

class BatchForm(TenantForm):
    installments_json = forms.CharField(required=False, widget=forms.HiddenInput())
    apply_to_enrolled = forms.BooleanField(
        required=False,
        initial=False,
        label='Apply this batch fee plan & generate invoices for all enrolled students now',
        help_text='Check to update existing enrolled students to this batch’s current fee schedule immediately.',
    )
    students = forms.ModelMultipleChoiceField(queryset=Person.objects.none(), required=False, widget=forms.CheckboxSelectMultiple, label='Enrolled students')
    class Meta:
        model = Batch
        fields = ['name', 'course', 'fee_cycle', 'default_fee', 'due_day', 'teacher', 'additional_teachers', 'staff_members', 'active']
        labels = {
            'fee_cycle': 'Batch fee schedule',
            'default_fee': 'Fee per cycle (₹)',
            'due_day': 'Fee due day (1–28)',
            'teacher': 'Lead teacher',
            'additional_teachers': 'Other teachers',
            'staff_members': 'Other staff',
        }
        widgets = {
            'additional_teachers': forms.CheckboxSelectMultiple,
            'staff_members': forms.CheckboxSelectMultiple,
            'due_day': forms.NumberInput(attrs={'min': 1, 'max': 28}),
        }
        help_texts = {
            'default_fee': 'Applied to newly enrolled students. For Selected months, auto-filled from your selected months total.',
            'due_day': 'Day of each billing month/term when fees are due (1–28).',
            'active': 'Uncheck to mark as Discontinued while keeping student fee & roster history.',
        }
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['teacher'].required = False
        self.fields['teacher'].empty_label = 'No lead teacher assigned yet'
        self.fields['fee_cycle'].required = False
        self.fields['default_fee'].required = False
        self.fields['due_day'].required = False
        self.fields['default_fee'].widget.attrs['placeholder'] = 'e.g. 1500'
        self.fields['teacher'].queryset = self.fields['teacher'].queryset.filter(kind='teacher').filter(Q(active=True) | Q(pk=self.instance.teacher_id))
        self.fields['additional_teachers'].queryset = Person.objects.filter(institute=self.instance.institute, kind='teacher', active=True)
        self.fields['staff_members'].queryset = Person.objects.filter(institute=self.instance.institute, kind='staff', active=True)
        self.fields['students'].queryset = Person.objects.filter(institute=self.instance.institute, kind='student', active=True)
        if self.instance.pk:
            self.fields['students'].initial = list(self.instance.enrollments.values_list('student_id', flat=True))
            self.fields['additional_teachers'].queryset = Person.objects.filter(institute=self.instance.institute, kind='teacher').filter(Q(active=True) | Q(pk__in=self.instance.additional_teachers.values_list('pk', flat=True)))
            self.fields['staff_members'].queryset = Person.objects.filter(institute=self.instance.institute, kind='staff').filter(Q(active=True) | Q(pk__in=self.instance.staff_members.values_list('pk', flat=True)))
            self.fields['students'].queryset = Person.objects.filter(institute=self.instance.institute, kind='student').filter(Q(active=True) | Q(pk__in=self.instance.enrollments.values_list('student_id', flat=True)))
            if not self.is_bound:
                inst_rows = [
                    {
                        'month': inst.billing_month.strftime('%Y-%m'),
                        'amount': f'{inst.amount:.2f}',
                        'due_day': inst.due_day if inst.due_day else '',
                        'label': inst.label,
                    }
                    for inst in self.instance.fee_installments.order_by('billing_month', 'pk')
                ]
                self.fields['installments_json'].initial = json.dumps(inst_rows)
        elif not self.is_bound:
            self.fields['installments_json'].initial = '[]'
            self.fields['apply_to_enrolled'].initial = True
        assigned = {}
        for batch in Batch.objects.filter(institute=self.instance.institute).select_related('teacher').prefetch_related('additional_teachers'):
            if batch.teacher_id:
                assigned.setdefault(batch.teacher_id, []).append(batch.name)
            for teacher in batch.additional_teachers.all(): assigned.setdefault(teacher.pk, []).append(batch.name)
        def teacher_label(person):
            names = assigned.get(person.pk, [])
            return f'{person.name} — {", ".join(names)}' if names else f'{person.name} — no batch yet'
        self.fields['teacher'].label_from_instance = teacher_label
        self.fields['additional_teachers'].label_from_instance = teacher_label
        self.order_fields(['name', 'course', 'fee_cycle', 'default_fee', 'due_day', 'installments_json', 'apply_to_enrolled', 'teacher', 'additional_teachers', 'staff_members', 'students', 'active'])
    def clean_fee_cycle(self):
        return self.cleaned_data.get('fee_cycle') or 'none'
    def clean_due_day(self):
        val = self.cleaned_data.get('due_day')
        if val is None:
            return 1
        if val < 1 or val > 28:
            raise forms.ValidationError('Choose a due day from 1 to 28.')
        return val
    def clean(self):
        data = super().clean()
        cycle = data.get('fee_cycle') or 'none'
        data['parsed_installments'] = []
        if cycle == 'selected_months':
            raw_json = (data.get('installments_json') or '').strip()
            try:
                items = json.loads(raw_json) if raw_json else []
            except (TypeError, ValueError):
                items = []
            if not isinstance(items, list) or not items:
                self.add_error(None, 'Select at least one collection month and enter its fee amount for Selected months.')
            else:
                parsed = []
                seen = set()
                total = Decimal('0')
                for idx, entry in enumerate(items, start=1):
                    if not isinstance(entry, dict):
                        continue
                    try:
                        m_date = parse_month_str(str(entry.get('month', '')))
                    except DjangoValidationError as exc:
                        self.add_error(None, '; '.join(exc.messages))
                        break
                    if m_date in seen:
                        self.add_error(None, f'Duplicate month {m_date:%b %Y} in selected months.')
                        break
                    seen.add(m_date)
                    try:
                        amt = Decimal(str(entry.get('amount', '0'))).quantize(Decimal('0.01'))
                        if amt <= 0:
                            raise InvalidOperation
                    except (InvalidOperation, ValueError):
                        self.add_error(None, f'Enter a valid positive amount for {m_date:%b %Y}.')
                        break
                    raw_dd = str(entry.get('due_day') or '').strip()
                    dd = None
                    if raw_dd:
                        try:
                            dd = int(raw_dd)
                            if dd < 1 or dd > 28:
                                raise ValueError
                        except ValueError:
                            self.add_error(None, f'Due day for {m_date:%b %Y} must be between 1 and 28.')
                            break
                    parsed.append({
                        'billing_month': m_date,
                        'amount': amt,
                        'due_day': dd,
                        'label': str(entry.get('label') or '').strip()[:80],
                    })
                    total += amt
                else:
                    parsed.sort(key=lambda r: r['billing_month'])
                    data['parsed_installments'] = parsed
                    if total > 0:
                        data['default_fee'] = total.quantize(Decimal('0.01'))
        elif cycle != 'none' and not data.get('default_fee'):
            self.add_error('default_fee', 'Enter the fee amount for this billing cycle.')
        if data.get('teacher') and data.get('additional_teachers') and data['teacher'] in data['additional_teachers']:
            self.add_error('additional_teachers', 'The lead teacher is already assigned.')
        if self.instance.pk and self.instance.sessions.filter(ends_at__gt=timezone.now()).exists():
            old = set(self.instance.additional_teachers.values_list('pk', flat=True))
            new = {p.pk for p in data.get('additional_teachers', [])}
            if old != new: self.add_error('additional_teachers', 'Remove future sessions before changing teachers.')
        return data

class BatchQuickPersonForm(forms.Form):
    KINDS = [('student', 'Student'), ('teacher', 'Teaching staff'), ('staff', 'Other staff')]
    kind = forms.ChoiceField(choices=KINDS, initial='student', label='Role')
    name = forms.CharField(max_length=120, label='Full name')
    phone = forms.CharField(max_length=24, required=False, label='Phone / WhatsApp', widget=forms.TextInput(attrs={'inputmode': 'tel', 'placeholder': '+91 98765 43210'}))
    guardian = forms.CharField(max_length=120, required=False, label='Guardian (for students)')

class EnrollmentForm(TenantForm):
    class Meta:
        model = Enrollment
        fields = ['batch', 'student']
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['student'].queryset = self.fields['student'].queryset.filter(kind='student', active=True)
        self.fields['batch'].queryset = self.fields['batch'].queryset.filter(active=True)

class SessionForm(TenantForm):
    class Meta:
        model = ClassSession
        fields = ['batch', 'starts_at', 'ends_at', 'room']
        widgets = {
            'starts_at': forms.DateTimeInput(format='%Y-%m-%dT%H:%M', attrs={'type': 'datetime-local'}),
            'ends_at': forms.DateTimeInput(format='%Y-%m-%dT%H:%M', attrs={'type': 'datetime-local'}),
            'room': forms.TextInput(attrs={'placeholder': 'Optional (e.g. Room 1)'}),
        }
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['room'].required = False
        self.fields['batch'].empty_label = 'Select a batch'
        if not self.instance.pk and not self.is_bound:
            now = timezone.localtime(timezone.now()).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
            self.fields['starts_at'].initial = now.strftime('%Y-%m-%dT%H:%M')
            self.fields['ends_at'].initial = (now + timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M')

    def clean(self):
        data = super().clean()
        starts_at = data.get('starts_at')
        ends_at = data.get('ends_at')
        if starts_at and ends_at and ends_at <= starts_at:
            self.add_error('ends_at', 'End time must be after start time.')
        return data

class InvoiceForm(TenantForm):
    class Meta:
        model = Invoice
        fields = ['student', 'batch', 'description', 'amount', 'due_date']
        widgets = {'due_date': forms.DateInput(attrs={'type': 'date'})}
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['student'].queryset = self.fields['student'].queryset.filter(kind='student', active=True)
        self.fields['batch'].queryset = self.fields['batch'].queryset.filter(active=True).order_by('name')
        self.fields['batch'].required = False
        self.fields['batch'].empty_label = 'General / Unassigned'

class BillingScheduleForm(forms.ModelForm):
    schedule_mode = forms.ChoiceField(
        choices=[('recurring', 'Month-by-month / Quarterly'), ('selected_months', 'Selected months (Custom installments)')],
        required=False, initial='recurring', label='Billing mode',
    )
    selected_months_json = forms.CharField(required=False, widget=forms.HiddenInput())
    generate_current_month = forms.BooleanField(required=False, initial=True, label='Generate due invoice(s) right away')
    class Meta:
        model = BillingSchedule
        fields = ['amount', 'interval_months', 'starts_on', 'ends_on', 'due_day', 'active']
        widgets = {
            'starts_on': forms.DateInput(attrs={'type': 'date'}),
            'ends_on': forms.DateInput(attrs={'type': 'date'}),
            'due_day': forms.HiddenInput(),
        }
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['amount'].label = 'Fee for each billing period (INR)'
        self.fields['amount'].required = False
        self.fields['interval_months'].required = False
        self.fields['starts_on'].required = False
        self.fields['starts_on'].label = 'First billing date'
        self.fields['ends_on'].required = False
        self.fields['ends_on'].label = 'Billing end date (optional)'
        self.fields['due_day'].required = False
        if self.instance and self.instance.pk and not self.is_bound:
            self.fields['schedule_mode'].initial = self.instance.schedule_mode or 'recurring'
            plan_rows = [
                {
                    'month': str(entry.get('month', ''))[:7],
                    'amount': str(entry.get('amount', '')),
                    'due_day': entry.get('due_day') or '',
                    'label': entry.get('label') or '',
                }
                for entry in (self.instance.selected_months_plan or [])
            ]
            self.fields['selected_months_json'].initial = json.dumps(plan_rows)
        elif not self.is_bound:
            self.fields['selected_months_json'].initial = '[]'
    def clean_schedule_mode(self):
        return self.cleaned_data.get('schedule_mode') or 'recurring'
    def clean_due_day(self):
        return self.cleaned_data.get('due_day') or (self.instance.due_day if self.instance and self.instance.pk else 1)
    def clean(self):
        data = super().clean()
        mode = data.get('schedule_mode') or 'recurring'
        data['parsed_selected_months'] = []
        if mode == 'selected_months':
            raw_json = (data.get('selected_months_json') or '').strip()
            try:
                items = json.loads(raw_json) if raw_json else []
            except (TypeError, ValueError):
                items = []
            if not isinstance(items, list) or not items:
                self.add_error(None, 'Select at least one month and amount for Selected months.')
            else:
                parsed = []
                seen = set()
                total = Decimal('0')
                base_dd = data.get('due_day') or 1
                for entry in items:
                    if not isinstance(entry, dict):
                        continue
                    try:
                        m_date = parse_month_str(str(entry.get('month', '')))
                    except DjangoValidationError as exc:
                        self.add_error(None, '; '.join(exc.messages))
                        break
                    if m_date.isoformat() in seen:
                        self.add_error(None, f'Duplicate month {m_date:%b %Y}.')
                        break
                    seen.add(m_date.isoformat())
                    try:
                        amt = Decimal(str(entry.get('amount', '0'))).quantize(Decimal('0.01'))
                        if amt <= 0:
                            raise InvalidOperation
                    except (InvalidOperation, ValueError):
                        self.add_error(None, f'Enter a valid positive amount for {m_date:%b %Y}.')
                        break
                    raw_dd = str(entry.get('due_day') or '').strip()
                    dd = base_dd
                    if raw_dd:
                        try:
                            dd = int(raw_dd)
                            if dd < 1 or dd > 28:
                                raise ValueError
                        except ValueError:
                            self.add_error(None, f'Due day for {m_date:%b %Y} must be between 1 and 28.')
                            break
                    parsed.append({
                        'month': m_date.isoformat(),
                        'amount': f'{amt:.2f}',
                        'due_day': dd,
                        'label': str(entry.get('label') or '').strip()[:80],
                    })
                    total += amt
                else:
                    parsed.sort(key=lambda r: r['month'])
                    data['parsed_selected_months'] = parsed
                    data['amount'] = total.quantize(Decimal('0.01'))
                    data['interval_months'] = 1
                    data['starts_on'] = parse_month_str(parsed[0]['month'])
        else:
            if not data.get('amount'):
                self.add_error('amount', 'Enter the fee amount.')
            if not data.get('interval_months'):
                data['interval_months'] = self.instance.interval_months if (self.instance and self.instance.pk) else 1
            if not data.get('starts_on'):
                self.add_error('starts_on', 'Choose a first billing date.')
        return data

class BillingWaiverForm(forms.ModelForm):
    class Meta:
        model = BillingWaiver
        fields = ['starts_on', 'ends_on', 'reason']
        widgets = {'starts_on': forms.DateInput(attrs={'type': 'date'}), 'ends_on': forms.DateInput(attrs={'type': 'date'})}
        labels = {'starts_on': 'Waive fees from', 'ends_on': 'Through', 'reason': 'Reason agreed with the student or guardian'}

class PaymentForm(forms.Form):
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0, label='Offline / cash amount (INR)')
    method = forms.ChoiceField(choices=[p for p in Payment.METHODS if p[0] not in ('sandbox', 'gateway_test', 'gateway_live')], label='Offline method')
    reference = forms.CharField(max_length=120, required=False, help_text='Required for transfers, UPI and cleared cheques.')
    online_amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=1, required=False, label='Online gateway balance (INR)', help_text='Optional: leave blank for offline-only, or enter the remaining amount to generate an online checkout link.')
    hold_for_confirmation = forms.BooleanField(required=False, label='Hold offline entry for centre admin confirmation', help_text='Requires the centre owner to confirm before an official receipt is issued.')
    idempotency_key = forms.UUIDField(widget=forms.HiddenInput)
    def clean(self):
        data = super().clean()
        amount = data.get('amount')
        online = data.get('online_amount')
        if amount is not None and amount == 0 and not online:
            self.add_error('amount', 'Enter a positive offline amount or an online gateway amount.')
        return data

class GatewaySetupForm(forms.Form):
    key_id = forms.CharField(
        max_length=120,
        label='Razorpay Key ID',
        widget=forms.TextInput(attrs={'placeholder': 'rzp_live_... or rzp_test_...'}),
        help_text='Use rzp_live_... for real payments or rzp_test_... for sandbox testing.',
    )
    key_secret = forms.CharField(
        max_length=200,
        required=False,
        widget=forms.PasswordInput(render_value=False, attrs={'placeholder': 'Razorpay Key Secret'}),
        label='Key secret',
    )
    webhook_secret = forms.CharField(
        max_length=200,
        required=False,
        widget=forms.PasswordInput(render_value=False, attrs={'placeholder': 'Any strong secret string'}),
        label='Webhook secret',
        help_text='Use the exact same secret in Razorpay Dashboard → Webhooks → Secret.',
    )
    enabled = forms.BooleanField(required=False, label='Enable Razorpay checkout')

    def __init__(self, *args, has_existing=False, **kwargs):
        self.has_existing = has_existing
        super().__init__(*args, **kwargs)
        if not has_existing:
            self.fields['key_secret'].required = True
            self.fields['webhook_secret'].required = True
        else:
            self.fields['key_secret'].help_text = 'Saved — leave blank to keep existing secret.'
            self.fields['webhook_secret'].help_text = 'Saved — leave blank to keep existing webhook secret.'

    def clean_key_id(self):
        value = self.cleaned_data['key_id'].strip()
        if not (value.startswith('rzp_live_') or value.startswith('rzp_test_')):
            raise forms.ValidationError('Enter a valid Razorpay Key ID (starts with rzp_live_ or rzp_test_).')
        return value

class OnlineAmountForm(forms.Form):
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=1, label='Online amount (INR)')

class EmailOrUsernameAuthenticationForm(AuthenticationForm):
    username = forms.CharField(
        label='Username or email',
        widget=forms.TextInput(attrs={'autofocus': True, 'placeholder': 'Username or email address'}),
    )

    def clean(self):
        raw_id = (self.cleaned_data.get('username') or '').strip()
        if '@' in raw_id and not User.objects.filter(username=raw_id).exists():
            matches = list(User.objects.filter(email__iexact=raw_id, is_active=True)[:2])
            if len(matches) == 1:
                self.cleaned_data['username'] = matches[0].username
        return super().clean()


class MemberForm(UserCreationForm):
    existing_person = forms.ModelChoiceField(
        queryset=Person.objects.none(),
        required=False,
        empty_label='— Create new / don’t link —',
        label='Use existing teacher / staff profile (optional)',
    )
    role = forms.ChoiceField(choices=[r for r in Membership.ROLES if r[0] != 'owner'], initial='teacher')
    email = forms.EmailField(required=True)
    full_name = forms.CharField(max_length=120, required=False, label='Full name (for People / Batches)')
    phone = forms.RegexField(PHONE_REGEX, max_length=24, required=False, label='Phone (optional)', error_messages={'invalid': PHONE_ERROR}, widget=forms.TextInput(attrs={'type': 'tel', 'inputmode': 'tel'}))
    create_staff_profile = forms.BooleanField(required=False, initial=True, label='Also create a People profile so they can be assigned to batches')
    use_custom_permissions = forms.BooleanField(required=False, initial=False, label='Customize exact permissions below')
    custom_permissions = forms.MultipleChoiceField(
        required=False,
        choices=[('attendance', 'Attendance'), ('records', 'Records & ops'), ('finance', 'Fees & reports'), ('messaging', 'WhatsApp'), ('audit', 'Activity log')],
        widget=forms.CheckboxSelectMultiple,
        label='Allowed actions & views',
    )

    class Meta:
        model = User
        fields = ['existing_person', 'username', 'email', 'role', 'full_name', 'phone', 'create_staff_profile', 'use_custom_permissions', 'custom_permissions', 'password1', 'password2']

    def __init__(self, *args, tenant=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tenant = tenant
        if tenant is not None:
            self.fields['existing_person'].queryset = Person.objects.filter(
                institute=tenant, kind__in=('teacher', 'staff'), active=True
            ).order_by('kind', 'name')
    def clean_username(self):
        return _validate_unique_ci_username(self.cleaned_data.get('username'), context_label='staff login')

class PlanForm(forms.Form):
    plan = forms.ChoiceField(choices=Subscription.PLANS)

class InstituteSettingsForm(forms.ModelForm):
    contact_phone = forms.RegexField(PHONE_REGEX, max_length=24, required=False, label='Phone / WhatsApp number', error_messages={'invalid': PHONE_ERROR}, widget=forms.TextInput(attrs={'type': 'tel', 'inputmode': 'tel'}))
    person_code_prefix = forms.RegexField(r'^[A-Za-z]{1,8}$', max_length=8, label='Default student code prefix')
    class Meta:
        model = Institute
        fields = ['name', 'institute_type', 'city', 'admin_name', 'contact_phone', 'address', 'person_code_prefix', 'gstin', 'tax_rate']
        labels = {
            'name': 'Institute or coaching centre name',
            'institute_type': 'Institute type',
            'city': 'City',
            'admin_name': 'Owner / admin full name',
            'address': 'Centre address',
            'gstin': 'GSTIN (optional)',
            'tax_rate': 'Tax / GST % (optional)',
        }
        widgets = {'address': forms.Textarea(attrs={'rows': 2})}
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['tax_rate'].required = False
    def clean_tax_rate(self):
        return self.cleaned_data.get('tax_rate') or 0
    def clean_person_code_prefix(self):
        return self.cleaned_data['person_code_prefix'].upper()

class EnquiryForm(TenantForm):
    phone = forms.RegexField(PHONE_REGEX, max_length=24, required=False, label='Phone / WhatsApp', error_messages={'invalid': PHONE_ERROR}, widget=forms.TextInput(attrs={'type': 'tel', 'inputmode': 'tel', 'placeholder': '+91 98765 43210'}))
    contact_unavailable = forms.BooleanField(required=False, label='Contact unavailable')
    class Meta:
        model = Enquiry
        fields = ['student_name', 'guardian_name', 'phone', 'contact_unavailable', 'email', 'course_interest', 'preferred_batch', 'source', 'status', 'follow_up_date', 'notes']
        widgets = {
            'follow_up_date': forms.DateInput(attrs={'type': 'date'}),
            'notes': forms.Textarea(attrs={'rows': 2}),
        }
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['preferred_batch'].empty_label = 'Select a batch (optional)'
    def clean(self):
        data = super().clean()
        phone = (data.get('phone') or '').strip()
        unavailable = data.get('contact_unavailable')
        if phone:
            validate_real_phone(phone)
        elif not unavailable:
            self.add_error('phone', 'Enter a valid 10-digit phone number or check Contact unavailable.')
        return data

class EnquiryUpdateForm(forms.ModelForm):
    class Meta:
        model = Enquiry
        fields = ['status', 'follow_up_date', 'notes']
        widgets = {
            'follow_up_date': forms.DateInput(attrs={'type': 'date'}),
            'notes': forms.TextInput(attrs={'placeholder': 'Call notes or next step...'}),
        }

class StudentImportForm(forms.Form):
    csv_file = forms.FileField(
        label='Excel (.xlsx) or CSV file',
        widget=forms.ClearableFileInput(attrs={'accept': '.xlsx,.csv,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}),
        help_text='Upload .xlsx (Excel / Google Sheets export) or UTF-8 .csv. Supports students, teachers, staff, and custom roll numbers.',
    )
    target_batch = forms.ModelChoiceField(
        queryset=Batch.objects.none(),
        required=False,
        label='Assign to batch (optional default)',
        help_text='Used when a row leaves the batch column blank. Students automatically inherit the batch’s Monthly or Selected-Months installment schedule.',
    )
    default_fee_start_month = forms.CharField(
        required=False,
        label='Default first fee month (optional)',
        widget=forms.TextInput(attrs={'type': 'month'}),
        help_text='Used when a spreadsheet row leaves fee_start_month blank (defaults to current month).',
    )
    default_fee_due_day = forms.IntegerField(
        min_value=1, max_value=28, required=False,
        label='Default fee due day (1–28, optional)',
        widget=forms.NumberInput(attrs={'min': 1, 'max': 28, 'placeholder': 'Batch default (1–28)'}),
        help_text='Used when a spreadsheet row leaves fee_due_day blank.',
    )

    def __init__(self, *args, tenant=None, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            self.fields['default_fee_start_month'].initial = timezone.localdate().strftime('%Y-%m')
        if tenant is not None:
            self.fields['target_batch'].queryset = Batch.objects.filter(institute=tenant, active=True).order_by('name')

    def clean_default_fee_start_month(self):
        return _parse_month_input(self.cleaned_data.get('default_fee_start_month'))

class WeeklyScheduleForm(forms.Form):
    WEEKDAYS = [(0, 'Mon'), (1, 'Tue'), (2, 'Wed'), (3, 'Thu'), (4, 'Fri'), (5, 'Sat'), (6, 'Sun')]
    batch = forms.ModelChoiceField(queryset=Batch.objects.none(), label='Batch')
    room = forms.CharField(max_length=80, required=False, label='Room / Hall (optional)')
    weekdays = forms.MultipleChoiceField(choices=WEEKDAYS, widget=forms.CheckboxSelectMultiple, label='Repeat on days')
    start_time = forms.TimeField(widget=forms.TimeInput(attrs={'type': 'time'}), label='Start time')
    end_time = forms.TimeField(widget=forms.TimeInput(attrs={'type': 'time'}), label='End time')
    start_date = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}), label='Starting from')
    weeks = forms.IntegerField(min_value=1, max_value=12, initial=4, label='Number of weeks')
    def __init__(self, *args, tenant, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['batch'].queryset = Batch.objects.filter(institute=tenant, active=True).order_by('name')
    def clean(self):
        data = super().clean()
        if data.get('start_time') and data.get('end_time') and data['end_time'] <= data['start_time']:
            self.add_error('end_time', 'End time must be after start time.')
        return data

class AcademicYearForm(TenantForm):
    class Meta:
        model = AcademicYear
        fields = ['name', 'starts_on', 'ends_on', 'is_current']
        labels = {'name': 'Academic year (e.g. 2026-27)', 'is_current': 'Set as active academic year'}
        widgets = {'starts_on': forms.DateInput(attrs={'type': 'date'}), 'ends_on': forms.DateInput(attrs={'type': 'date'})}

class SessionRolloverForm(forms.Form):
    source_year = forms.ModelChoiceField(queryset=AcademicYear.objects.none(), required=False, empty_label='Unassigned / Current active batches', label='Copy batches from')
    target_year = forms.ModelChoiceField(queryset=AcademicYear.objects.none(), label='Roll over into')
    copy_enrollments = forms.BooleanField(required=False, initial=True, label='Promote / copy active student enrollments into new batches')
    def __init__(self, *args, tenant, **kwargs):
        super().__init__(*args, **kwargs)
        qs = AcademicYear.objects.filter(institute=tenant)
        self.fields['source_year'].queryset = qs
        self.fields['target_year'].queryset = qs

class SubscriptionCheckoutForm(forms.Form):
    plan = forms.ChoiceField(choices=Subscription.PLANS, label='Select plan')
    billing_cycle = forms.ChoiceField(choices=[('monthly', 'Monthly'), ('annual', 'Annual billing')], initial='monthly', label='Billing cycle')
    utr_reference = forms.CharField(max_length=80, label='UPI / Transaction reference (UTR)', widget=forms.TextInput(attrs={'placeholder': 'e.g. UTR412345678901'}))

class AttendanceFilter(forms.Form):
    date = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}))
    kind = forms.ChoiceField(choices=[('', 'All people')] + Person.KINDS, required=False)
    batch = forms.ModelChoiceField(queryset=Batch.objects.none(), required=False)
    def __init__(self, *args, tenant, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['batch'].queryset = Batch.objects.filter(institute=tenant)
        self.fields['batch'].empty_label = 'All batches'

class AttendanceHistoryFilter(forms.Form):
    day = forms.DateField(label='Date in period', widget=forms.DateInput(attrs={'type': 'date'}))
    period = forms.ChoiceField(choices=[('week', 'Week'), ('month', 'Month')])
    kind = forms.ChoiceField(choices=[('', 'All people')] + Person.KINDS, required=False)
    batch = forms.ModelChoiceField(queryset=Batch.objects.none(), required=False, empty_label='Whole centre')
    def __init__(self, *args, tenant, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['batch'].queryset = Batch.objects.filter(institute=tenant)

class AttendanceDisplayForm(forms.ModelForm):
    class Meta:
        model = AttendanceDisplayPreference
        fields = ['layout', 'columns', 'show_photo', 'show_code', 'show_kind', 'show_guardian', 'show_phone']
        labels = {'show_photo': 'Photo', 'show_code': 'Centre code', 'show_kind': 'Person type', 'show_guardian': 'Father / guardian', 'show_phone': 'Phone'}

class PublicFeeSearchForm(forms.Form):
    query = forms.CharField(min_length=2, max_length=120, label='Student, father / guardian, roll code or phone', help_text='Enter at least two characters. Phone search needs the full registered number.', widget=forms.TextInput(attrs={'type': 'search', 'placeholder': 'Search by student name, roll code, father / guardian or phone...'}))

class PublicFeeVerifyForm(forms.Form):
    student_id = forms.IntegerField(widget=forms.HiddenInput)
    query = forms.CharField(widget=forms.HiddenInput, required=False)
    phone = forms.CharField(max_length=24, label='Registered phone number')

class WhatsAppConnectionForm(forms.ModelForm):
    MODE_CHOICES = [
        ('official_api', 'Official WhatsApp Cloud API (Meta)'),
        ('click_to_chat', 'Manual WhatsApp Web links (no API token)'),
    ]
    send_mode = forms.ChoiceField(choices=MODE_CHOICES, required=False, initial='official_api', label='Sending method')
    access_token = forms.CharField(
        required=False,
        widget=forms.PasswordInput(render_value=False, attrs={'placeholder': 'Paste Meta Cloud API permanent token (leave blank to keep existing)'}),
        label='Meta Cloud API Access Token',
    )
    def clean_send_mode(self):
        return self.cleaned_data.get('send_mode') or 'official_api'
    class Meta:
        model = WhatsAppConnection
        fields = ['phone', 'send_mode', 'phone_number_id', 'business_account_id', 'default_template_name', 'default_template_lang', 'enabled']
        labels = {
            'phone': 'Centre WhatsApp Business number',
            'send_mode': 'Sending method',
            'phone_number_id': 'Meta Phone Number ID',
            'business_account_id': 'WhatsApp Business Account ID (optional)',
            'default_template_name': 'Approved Meta template name (optional)',
            'default_template_lang': 'Template language code',
            'enabled': 'Enable WhatsApp messaging for this centre',
        }
        help_texts = {
            'phone': 'International format, e.g. +919876543210.',
            'phone_number_id': 'Found in Meta Developers → WhatsApp → API Setup.',
            'default_template_name': 'Required for first-time outbound messages outside the 24h window (e.g. fee_reminder or hello_world). Leave blank for 24h session text.',
        }

class WhatsAppConsentForm(forms.Form):
    person = forms.ModelChoiceField(queryset=Person.objects.none(), label='Person')
    choice = forms.ChoiceField(choices=[('grant', 'Permission recorded'), ('revoke', 'Permission withdrawn')], label='WhatsApp permission')
    def __init__(self, *args, tenant, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['person'].queryset = Person.objects.filter(institute=tenant, active=True)

class AnnouncementDraftForm(forms.Form):
    person = forms.ModelChoiceField(queryset=Person.objects.none(), label='Recipient')
    message = forms.CharField(max_length=500, widget=forms.Textarea(attrs={'rows': 4}), help_text='Send directly via Official Cloud API when configured, or open a pre-filled WhatsApp chat.')
    def __init__(self, *args, tenant, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['person'].queryset = Person.objects.filter(institute=tenant, active=True).exclude(phone='')
    def clean_person(self):
        from .whatsapp import whatsapp_digits
        person = self.cleaned_data['person']
        try: whatsapp_digits(person.phone)
        except forms.ValidationError: raise forms.ValidationError('This person needs a valid phone number before opening WhatsApp.')
        return person

class WhatsAppCampaignForm(forms.Form):
    MODES = [
        ('all', 'Announce to all (students, teachers & staff)'),
        ('custom', 'Announce to selected batches, students or teachers'),
        ('fee_due', 'Pay fee reminder (pending / overdue fees)'),
    ]
    FEE_SCOPES = [
        ('all_due', 'Payable now (overdue + due today)'),
        ('overdue_only', 'Overdue only (past due date)'),
        ('upcoming_only', 'Upcoming installments (future due dates)'),
    ]
    ROLE_CHOICES = [('student', 'Students'), ('teacher', 'Teachers'), ('staff', 'Other staff')]
    mode = forms.ChoiceField(choices=MODES, initial='all', label='Campaign type', widget=forms.RadioSelect)
    batches = forms.ModelMultipleChoiceField(queryset=Batch.objects.none(), required=False, widget=forms.CheckboxSelectMultiple, label='Batches')
    include_roles = forms.MultipleChoiceField(choices=ROLE_CHOICES, initial=['student', 'teacher'], required=False, widget=forms.CheckboxSelectMultiple, label='Include from selected batches')
    students = forms.ModelMultipleChoiceField(queryset=Person.objects.none(), required=False, widget=forms.CheckboxSelectMultiple, label='Specific students')
    teachers = forms.ModelMultipleChoiceField(queryset=Person.objects.none(), required=False, widget=forms.CheckboxSelectMultiple, label='Specific teachers / staff')
    fee_scope = forms.ChoiceField(choices=FEE_SCOPES, initial='all_due', required=False, label='Fee due filter')
    template_name = forms.CharField(max_length=120, required=False, label='Meta template override (optional)', widget=forms.TextInput(attrs={'placeholder': 'Leave blank to use saved default or 24h session text'}))
    template_lang = forms.CharField(max_length=20, required=False, initial='en_US', label='Template language', widget=forms.TextInput(attrs={'placeholder': 'en_US'}))
    message = forms.CharField(
        max_length=1000,
        widget=forms.Textarea(attrs={'rows': 4}),
        label='Message body',
        help_text='Variables: {name}, {code}, {institute}, {amount} (matches selected fee filter), {due_date}, {next_installment_amount}, {next_installment_date}, {portal_url}.',
    )
    def __init__(self, *args, tenant, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['batches'].queryset = Batch.objects.filter(institute=tenant, active=True).order_by('name')
        self.fields['students'].queryset = Person.objects.filter(institute=tenant, active=True, kind='student').order_by('name')
        self.fields['teachers'].queryset = Person.objects.filter(institute=tenant, active=True, kind__in=('teacher', 'staff')).order_by('name')
    def clean(self):
        data = super().clean()
        mode = data.get('mode')
        if mode == 'custom':
            if not data.get('batches') and not data.get('students') and not data.get('teachers'):
                raise forms.ValidationError('Select at least one batch, student, or teacher.')
            if data.get('batches') and not data.get('include_roles') and not data.get('students') and not data.get('teachers'):
                raise forms.ValidationError('Choose whether to include students, teachers, or staff from the selected batches.')
        return data

class PlatformProvisionForm(forms.Form):
    institute_name = forms.CharField(max_length=120, label='Institute / branch name')
    code_prefix = forms.RegexField(r'^[A-Za-z]{1,8}$', max_length=8, initial='CD', label='Code prefix')
    owner_username = forms.CharField(max_length=150, label='Owner username')
    owner_email = forms.EmailField(required=False, label='Owner email')
    password = forms.CharField(max_length=128, required=False, widget=forms.PasswordInput(render_value=False), label='Preferred password', help_text='At least 8 characters for a new owner. Leave blank when adding a branch to an existing owner.')
    add_branch = forms.BooleanField(required=False, label='Add branch to existing owner username')
    plan = forms.ChoiceField(choices=Subscription.PLANS, initial='starter')
    custom_student_limit = forms.IntegerField(min_value=1, max_value=100000, required=False, label='Custom student limit (optional)', help_text='Leave blank to use the selected plan limit.')
    custom_annual_price_inr = forms.IntegerField(min_value=1, max_value=10000000, required=False, label='Custom annual price ₹ (optional)', help_text='Negotiated yearly price shown to this client on their Subscription page.')
    custom_monthly_price_inr = forms.IntegerField(min_value=1, max_value=1000000, required=False, label='Custom monthly price ₹ (optional)', help_text='Optional monthly rate for this client.')
    offered_note = forms.CharField(max_length=240, required=False, label='Offered plan terms / price note', help_text='Shown on the institute’s Subscription page, e.g. Founding centre · Annual deal.')
    days = forms.IntegerField(min_value=1, max_value=3650, initial=30, label='Validity (days)')

class PlatformSubscriptionForm(forms.ModelForm):
    class Meta:
        model = Subscription
        fields = ['plan', 'status', 'valid_until', 'custom_student_limit', 'custom_annual_price_inr', 'custom_monthly_price_inr', 'offered_note']
        widgets = {'valid_until': forms.DateInput(attrs={'type': 'date'})}
        labels = {
            'custom_student_limit': 'Custom student limit (optional)',
            'custom_annual_price_inr': 'Custom annual price ₹ (optional)',
            'custom_monthly_price_inr': 'Custom monthly price ₹ (optional)',
            'offered_note': 'Offered plan terms / price note',
        }
        help_texts = {
            'custom_annual_price_inr': 'Shown directly as the client’s annual payment amount on their Subscription page.',
            'custom_monthly_price_inr': 'Optional custom monthly price for this client (leave blank to use annual-only or standard price).',
        }

class PlatformPasswordResetForm(forms.Form):
    username = forms.CharField(max_length=150, label='Username')
    new_password = forms.CharField(min_length=8, max_length=128, widget=forms.PasswordInput(render_value=False), label='New password')

class PlatformPageForm(forms.Form):
    title = forms.CharField(max_length=120, label='Page title')
    body = forms.CharField(max_length=12000, widget=forms.Textarea(attrs={'rows': 13}), label='Page content', help_text='Plain text only. Leave a blank line between paragraphs. Changes appear on the public page as soon as you save.')
    contact_email = forms.EmailField(required=False, label='Support email')
    contact_phone = forms.RegexField(r'^\+?[0-9][0-9 ()-]{6,39}$', max_length=40, required=False, label='Phone / WhatsApp', error_messages={'invalid': 'Enter a phone number with digits and optional spaces, brackets or hyphens.'})
    contact_address = forms.CharField(max_length=240, required=False, label='Address')

    def __init__(self, *args, is_contact=False, **kwargs):
        super().__init__(*args, **kwargs)
        if is_contact:
            for name in ('contact_email', 'contact_phone', 'contact_address'):
                self.fields[name].required = True
        else:
            for name in ('contact_email', 'contact_phone', 'contact_address'):
                self.fields.pop(name)

    def clean_body(self):
        paragraphs = [part.strip() for part in self.cleaned_data['body'].split('\n\n') if part.strip()]
        if not paragraphs:
            raise forms.ValidationError('Enter at least one paragraph.')
        return '\n\n'.join(paragraphs)

class OfficialSiteConfigForm(forms.ModelForm):
    checkout_upi_id = forms.CharField(max_length=120, required=False, label='Platform checkout UPI ID')
    checkout_payee_name = forms.CharField(max_length=120, required=False, label='Platform checkout payee name')
    class Meta:
        model = OfficialSiteConfig
        fields = [
            'announcement_bar', 'hero_badge', 'hero_title', 'hero_subtitle',
            'primary_cta_label', 'secondary_cta_label', 'demo_video_url',
            'free_trial_days', 'offer_title', 'offer_subtitle',
            'show_demo_section', 'show_pricing_section', 'show_faq_section',
            'contact_email', 'contact_phone',
            'checkout_upi_id', 'checkout_payee_name',
        ]
        widgets = {
            'hero_subtitle': forms.Textarea(attrs={'rows': 3}),
            'offer_subtitle': forms.Textarea(attrs={'rows': 3}),
        }
    def clean_checkout_upi_id(self):
        return (self.cleaned_data.get('checkout_upi_id') or '').strip() or 'centredesk@icici'
    def clean_checkout_payee_name(self):
        return (self.cleaned_data.get('checkout_payee_name') or '').strip() or 'CentreDesk SaaS'

class PlatformPlanConfigForm(forms.ModelForm):
    class Meta:
        model = PlatformPlanConfig
        fields = ['label', 'monthly_price_inr', 'annual_price_inr', 'student_limit', 'summary', 'is_featured', 'is_active']
        labels = {
            'label': 'Plan display name',
            'monthly_price_inr': 'Monthly price (INR)',
            'annual_price_inr': 'Annual price (INR)',
            'student_limit': 'Active student limit',
            'summary': 'Plan summary / features shown to users',
            'is_featured': 'Highlight as featured / popular',
            'is_active': 'Visible on public & checkout pages',
        }

class PlatformAlertForm(forms.ModelForm):
    target_institutes = forms.ModelMultipleChoiceField(
        queryset=Institute.objects.order_by('name'),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label='Selected institutes (used when "Target all institutes" is unchecked)',
    )
    class Meta:
        model = PlatformAlert
        fields = ['title', 'message', 'level', 'target_all', 'target_institutes', 'active']
        labels = {'target_all': 'Show to all institutes & users'}
        widgets = {'message': forms.Textarea(attrs={'rows': 3})}
