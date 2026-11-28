from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
from io import BytesIO
from PIL import Image, ImageOps, UnidentifiedImageError
from .models import Person, Batch, Enrollment, ClassSession, Invoice, Payment, Membership, Subscription, WhatsAppConnection

class InstituteForm(forms.Form):
    institute_name = forms.CharField(max_length=120)

class SignupForm(UserCreationForm):
    institute_name = forms.CharField(max_length=120)
    email = forms.EmailField(required=True)
    class Meta:
        model = User
        fields = ['username', 'email', 'institute_name', 'password1', 'password2']

class TenantForm(forms.ModelForm):
    def __init__(self, *args, tenant, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.institute = tenant
        for field in self.fields.values():
            if isinstance(field, forms.ModelChoiceField): field.queryset = field.queryset.filter(institute=tenant)

class PersonForm(TenantForm):
    photo_upload = forms.FileField(required=False, label='Person photo', help_text='Optional JPEG, PNG or WebP. Maximum 2 MB.')
    remove_photo = forms.BooleanField(required=False, label='Remove existing photo')
    class Meta:
        model = Person
        fields = ['name', 'code', 'kind', 'email', 'phone', 'whatsapp_opt_in', 'guardian', 'father_name', 'joined_on', 'active']
        widgets = {'joined_on': forms.DateInput(attrs={'type': 'date'})}
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.photo_jpeg: self.fields.pop('remove_photo')
    def clean_photo_upload(self):
        upload = self.cleaned_data['photo_upload']
        if not upload: return None
        if upload.size > 2 * 1024 * 1024: raise forms.ValidationError('Choose an image smaller than 2 MB.')
        try:
            upload.seek(0)
            with Image.open(upload) as source:
                if source.format not in ('JPEG', 'PNG', 'WEBP'): raise forms.ValidationError('Choose a JPEG, PNG or WebP image.')
                if source.width * source.height > 4_000_000: raise forms.ValidationError('Choose an image smaller than 4 megapixels.')
                source.load()
                image = ImageOps.exif_transpose(source)
                image.thumbnail((600, 600))
                output = BytesIO()
                image.convert('RGB').save(output, format='JPEG', quality=80, optimize=True)
                if output.tell() > 350_000: raise forms.ValidationError('Choose a simpler image; the processed photo is too large.')
                return output.getvalue()
        except (UnidentifiedImageError, OSError, ValueError):
            raise forms.ValidationError('Choose a valid image file.')
    def save(self, commit=True):
        person = super().save(commit=False)
        if self.cleaned_data.get('photo_upload'): person.photo_jpeg = self.cleaned_data['photo_upload']
        elif self.cleaned_data.get('remove_photo'): person.photo_jpeg = None
        if commit: person.save()
        return person

class BatchForm(TenantForm):
    class Meta:
        model = Batch
        fields = ['name', 'course', 'teacher', 'capacity', 'active']
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['teacher'].queryset = self.fields['teacher'].queryset.filter(kind='teacher', active=True)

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
        widgets = {k: forms.DateTimeInput(format='%Y-%m-%dT%H:%M', attrs={'type': 'datetime-local'}) for k in ['starts_at', 'ends_at']}

class InvoiceForm(TenantForm):
    class Meta:
        model = Invoice
        fields = ['student', 'description', 'amount', 'due_date']
        widgets = {'due_date': forms.DateInput(attrs={'type': 'date'})}
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['student'].queryset = self.fields['student'].queryset.filter(kind='student', active=True)

class PaymentForm(forms.Form):
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=.01)
    method = forms.ChoiceField(choices=[p for p in Payment.METHODS if p[0] != 'sandbox'])
    reference = forms.CharField(max_length=120, required=False, help_text='Required for transfers, UPI and cleared cheques.')
    idempotency_key = forms.UUIDField(widget=forms.HiddenInput)

class MemberForm(UserCreationForm):
    role = forms.ChoiceField(choices=[r for r in Membership.ROLES if r[0] != 'owner'])
    email = forms.EmailField(required=True)
    class Meta:
        model = User
        fields = ['username', 'email', 'role', 'password1', 'password2']

class PlanForm(forms.Form):
    plan = forms.ChoiceField(choices=Subscription.PLANS)

class AttendanceFilter(forms.Form):
    date = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}))
    kind = forms.ChoiceField(choices=[('', 'All people')] + Person.KINDS, required=False)
    batch = forms.ModelChoiceField(queryset=Batch.objects.none(), required=False)
    def __init__(self, *args, tenant, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['batch'].queryset = Batch.objects.filter(institute=tenant)

class PublicFeeSearchForm(forms.Form):
    query = forms.CharField(min_length=2, max_length=120, label='Student name, roll number or phone', help_text='Enter at least two characters. Phone search needs the full registered number.')

class PublicFeeVerifyForm(forms.Form):
    student_id = forms.IntegerField(widget=forms.HiddenInput)
    query = forms.CharField(widget=forms.HiddenInput, required=False)
    phone = forms.CharField(max_length=24, label='Registered phone number')

class WhatsAppConnectionForm(forms.ModelForm):
    class Meta:
        model = WhatsAppConnection
        fields = ['phone', 'enabled']
        labels = {'phone': 'Centre WhatsApp number', 'enabled': 'Show WhatsApp contact and enable manual drafts'}
        help_texts = {'phone': 'Use international format, such as +919876543210. Open drafts on a device signed in to this number.'}

class AnnouncementDraftForm(forms.Form):
    person = forms.ModelChoiceField(queryset=Person.objects.none(), label='Recipient')
    message = forms.CharField(max_length=500, widget=forms.Textarea(attrs={'rows': 4}), help_text='A draft opens in WhatsApp. Review and press Send there yourself.')
    def __init__(self, *args, tenant, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['person'].queryset = Person.objects.filter(institute=tenant, active=True, whatsapp_opt_in=True).exclude(phone='')
    def clean_person(self):
        from .whatsapp import whatsapp_digits
        person = self.cleaned_data['person']
        try: whatsapp_digits(person.phone)
        except forms.ValidationError: raise forms.ValidationError('This person needs a valid phone number before opening WhatsApp.')
        return person
