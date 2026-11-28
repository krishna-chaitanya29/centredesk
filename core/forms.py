from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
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
    class Meta:
        model = Person
        fields = ['name', 'code', 'kind', 'email', 'phone', 'whatsapp_opt_in', 'guardian', 'joined_on', 'active']
        widgets = {'joined_on': forms.DateInput(attrs={'type': 'date'})}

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

class PublicFeeLookupForm(forms.Form):
    student_code = forms.CharField(max_length=32, label='Roll number or student code')
    phone = forms.CharField(max_length=24, label='Registered phone number', help_text='Enter the phone number saved by the centre. A name alone cannot safely identify a fee account.')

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
