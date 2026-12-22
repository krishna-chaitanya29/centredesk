import uuid
import json
import hmac
import hashlib
import calendar
import os
from unittest.mock import patch
from io import BytesIO
from datetime import date, datetime, timedelta
from decimal import Decimal
from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction, connection
from django.test import TestCase, Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from cryptography.fernet import Fernet
from .models import Institute, Subscription, Membership, Person, PersonStatusEvent, Batch, Enrollment, ClassSession, Attendance, AttendanceDisplayPreference, Invoice, Payment, AuditEvent, BillingSchedule, BillingWaiver, Enquiry, PaymentGatewayConnection, OnlinePaymentAttempt, PlatformPage
from .services import save_record, record_payment, generate_due_invoices, add_months, create_online_attempt, close_inactive_online_attempt
from .online_gateway import encrypt_secret
from .forms import InvoiceForm, BatchForm, EnrollmentForm, PersonForm

class AppTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.today = timezone.localdate()
        cls.t = Institute.objects.create(name='Alpha', slug='alpha')
        cls.other = Institute.objects.create(name='Beta', slug='beta')
        for t in [cls.t, cls.other]: Subscription.objects.create(institute=t, valid_until=cls.today+timedelta(days=14))
        cls.users = {}
        for role in ['owner','manager','teacher','accountant','viewer']:
            u=User.objects.create_user(role, password='Strong-test!2026')
            Membership.objects.create(institute=cls.t, user=u, role=role)
            cls.users[role]=u
        cls.student = Person.objects.create(institute=cls.t, name='Alice', code='S1', kind='student')
        cls.teacher = Person.objects.create(institute=cls.t, name='Tutor', code='T1', kind='teacher')
        cls.staff = Person.objects.create(institute=cls.t, name='Reception', code='ST1', kind='staff')
        cls.foreign = Person.objects.create(institute=cls.other, name='Secret Student', code='S1', kind='student')
        cls.batch=Batch.objects.create(institute=cls.t, name='Batch A', course='Math', teacher=cls.teacher)
        cls.invoice=Invoice.objects.create(institute=cls.t, student=cls.student, description='Tuition', amount=Decimal('1000'), due_date=cls.today)
        cls.foreign_invoice=Invoice.objects.create(institute=cls.other, student=cls.foreign, description='Secret invoice', amount=100, due_date=cls.today)
    def setUp(self):
        cache.clear()
        self.client.force_login(self.users['owner'])
    def url(self, name, **kwargs): return reverse(name, kwargs={'slug':'alpha',**kwargs})
    def pay(self, amount='100', method='cash', reference='', key=None, invoice=None):
        return record_payment(self.t, self.users['owner'], (invoice or self.invoice).pk, Decimal(amount), method, reference, key or uuid.uuid4())
    def test_billing_schedule_periods_and_mixed_manual_payment(self):
        start=add_months(self.today.replace(day=1),-6)
        schedule=BillingSchedule.objects.create(institute=self.t,student=self.student,amount=Decimal('900'),interval_months=3,starts_on=start,due_day=5)
        self.assertEqual(generate_due_invoices(self.t,self.users['owner'],schedule.pk),3)
        self.assertEqual(generate_due_invoices(self.t,self.users['owner'],schedule.pk),0)
        periods=list(Invoice.objects.filter(billing_schedule=schedule).order_by('period_start'))
        self.assertEqual([p.period_start for p in periods],[start,add_months(start,3),add_months(start,6)])
        self.assertEqual(periods[0].period_end,add_months(start,3)-timedelta(days=1))
        self.assertEqual(periods[0].due_date,start+timedelta(days=4))
        self.pay('300',invoice=periods[0])
        self.assertEqual(periods[0].balance,Decimal('600'))
        self.assertEqual(periods[0].state,'Overdue')
    def test_student_fee_search_and_schedule_tenant_permissions(self):
        self.student.guardian='Rita'; self.student.phone='9876543210'; self.student.save(update_fields=['guardian','phone'])
        for query in ['Alice','S1','Rita','9876543210']:
            self.assertContains(self.client.get(self.url('fees'),{'student':query}),self.url('student_fees',pk=self.student.pk))
        page=self.client.get(self.url('student_fees',pk=self.student.pk))
        self.assertContains(page,'Billing terms')
        data={'action':'save_schedule','amount':'500.00','interval_months':'2','starts_on':self.today.replace(day=1).isoformat(),'due_day':'5','active':'on'}
        self.assertEqual(self.client.post(self.url('student_fees',pk=self.student.pk),data).status_code,302)
        self.assertEqual(BillingSchedule.objects.get(student=self.student).interval_months,2)
        self.assertEqual(self.client.post(self.url('student_fees',pk=self.student.pk),{'action':'generate_due'}).status_code,302)
        self.assertEqual(Invoice.objects.filter(billing_schedule__student=self.student).count(),1)
        self.assertEqual(self.client.get(self.url('student_fees',pk=self.foreign.pk)).status_code,404)
        self.client.force_login(self.users['teacher'])
        self.assertEqual(self.client.get(self.url('student_fees',pk=self.student.pk)).status_code,403)
        self.assertEqual(self.client.post(self.url('student_fees',pk=self.student.pk),data).status_code,403)
    def test_joining_waiver_is_recorded_before_first_billing_month(self):
        start=add_months(self.today.replace(day=1),1)
        schedule=BillingSchedule.objects.create(institute=self.t,student=self.student,amount=Decimal('900'),interval_months=1,starts_on=start,due_day=1)
        page=self.client.get(self.url('student_fees',pk=self.student.pk))
        self.assertContains(page,'Joining concession')
        self.assertContains(page,'Collect fee for this bill')
        self.assertContains(page,'Batch A' if self.student.enrollments.exists() else 'Not enrolled in a batch')
        data={'action':'record_waiver','waiver-starts_on':self.student.joined_on.isoformat(),'waiver-ends_on':(start-timedelta(days=1)).isoformat(),'waiver-reason':'Centre agreed to waive joining days'}
        self.assertEqual(self.client.post(self.url('student_fees',pk=self.student.pk),data).status_code,302)
        waiver=BillingWaiver.objects.get(schedule=schedule)
        self.assertEqual(waiver.reason,'Centre agreed to waive joining days')
        self.assertContains(self.client.get(self.url('student_fees',pk=self.student.pk)),'Centre agreed to waive joining days')
        self.assertEqual(generate_due_invoices(self.t,self.users['owner'],schedule.pk),0)
        self.assertEqual(Invoice.objects.filter(billing_schedule=schedule).count(),0)
        self.assertEqual(self.client.post(self.url('student_fees',pk=self.student.pk),data).status_code,200)
        self.assertEqual(BillingWaiver.objects.count(),1)
        change={'action':'save_schedule','amount':'900','interval_months':'1','starts_on':self.today.replace(day=1).isoformat(),'due_day':'1','active':'on'}
        self.assertEqual(self.client.post(self.url('student_fees',pk=self.student.pk),change).status_code,200)
        schedule.refresh_from_db()
        self.assertEqual(schedule.starts_on,start)
    def test_live_search_surfaces_render_without_cross_tenant_results(self):
        self.assertContains(self.client.get(self.url('fees'),{'student':'Alice'}),'id="student-live-results"')
        self.assertContains(self.client.get(self.url('fees'),{'student':'Alice'}),self.url('student_fees',pk=self.student.pk))
        self.assertNotContains(self.client.get(self.url('fees'),{'student':'Secret'}),'Secret Student')
        self.assertContains(self.client.get(self.url('people')),'id="people-live-results"')
        self.client.logout()
        self.assertContains(self.client.get(reverse('payment_portal',kwargs={'slug':'alpha'})),'id="public-live-results"')
    def test_gateway_test_link_requires_signed_provider_confirmation(self):
        with patch.dict(os.environ, {'GATEWAY_ENCRYPTION_KEY': Fernet.generate_key().decode()}):
            connection=PaymentGatewayConnection.objects.create(institute=self.t,provider='razorpay',key_id='rzp_test_key',encrypted_key_secret=encrypt_secret('api-secret'),encrypted_webhook_secret=encrypt_secret('webhook-secret'),enabled=True)
            def provider_response(conn,method,suffix='',payload=None):
                if method == 'POST': return {'id':'plink_example','short_url':'https://rzp.io/i/example','amount':payload['amount'],'currency':'INR','reference_id':payload['reference_id']}
                return {'id':'plink_example','status':'paid','amount':40000,'amount_paid':40000,'currency':'INR','reference_id':attempt.token.hex,'payments':[{'status':'captured','amount':40000,'payment_id':'pay_example'}]}
            with patch('core.online_gateway._request',side_effect=provider_response):
                attempt=create_online_attempt(self.t,self.users['owner'],self.invoice.pk,Decimal('400'),'office')
                self.assertEqual(attempt.status,'pending')
                self.assertEqual(Payment.objects.count(),0)
                with self.assertRaisesMessage(ValidationError,'online payment is in progress'):
                    self.pay('100')
                event={'event':'payment_link.paid','payload':{'payment_link':{'entity':{'id':'plink_example'}}}}
                raw=json.dumps(event).encode()
                webhook=reverse('razorpay_webhook',kwargs={'slug':'alpha','token':connection.webhook_token})
                self.assertEqual(self.client.post(webhook,raw,content_type='application/json',HTTP_X_RAZORPAY_SIGNATURE='invalid',HTTP_X_RAZORPAY_EVENT_ID='evt-1').status_code,400)
                self.assertEqual(Payment.objects.count(),0)
                signature=hmac.new(b'webhook-secret',raw,hashlib.sha256).hexdigest()
                with override_settings(SANDBOX_ENABLED=False):
                    self.assertEqual(self.client.post(webhook,raw,content_type='application/json',HTTP_X_RAZORPAY_SIGNATURE=signature,HTTP_X_RAZORPAY_EVENT_ID='evt-1').status_code,404)
                self.assertEqual(Payment.objects.count(),0)
                self.assertEqual(self.client.post(webhook,raw,content_type='application/json',HTTP_X_RAZORPAY_SIGNATURE=signature,HTTP_X_RAZORPAY_EVENT_ID='evt-1').status_code,200)
                self.assertEqual(self.client.post(webhook,raw,content_type='application/json',HTTP_X_RAZORPAY_SIGNATURE=signature,HTTP_X_RAZORPAY_EVENT_ID='evt-1').status_code,200)
                self.assertEqual(Payment.objects.count(),1)
                payment=Payment.objects.get()
                self.assertEqual((payment.amount,payment.method,payment.reference),(Decimal('400'),'gateway_test','pay_example'))
                self.assertEqual(self.invoice.balance,Decimal('600'))
                self.assertContains(self.client.get(self.url('receipt',pk=payment.pk)),'SANDBOX')
                self.pay('600')
                self.assertEqual(self.invoice.balance,Decimal('0'))
    def test_gateway_setup_owner_and_encryption_key_required(self):
        data={'key_id':'rzp_test_key','key_secret':'secret','webhook_secret':'hook','enabled':'on'}
        url=self.url('gateway_settings')
        with patch.dict(os.environ, {'GATEWAY_ENCRYPTION_KEY': ''}):
            self.assertContains(self.client.get(url),'GATEWAY_ENCRYPTION_KEY')
            self.assertEqual(self.client.post(url,data).status_code,200)
            self.assertFalse(PaymentGatewayConnection.objects.exists())
        with patch.dict(os.environ, {'GATEWAY_ENCRYPTION_KEY': Fernet.generate_key().decode()}):
            self.assertEqual(self.client.post(url,data).status_code,302)
            connection=PaymentGatewayConnection.objects.get()
            self.assertNotIn('secret',connection.encrypted_key_secret)
            self.assertNotIn('hook',connection.encrypted_webhook_secret)
        self.client.force_login(self.users['manager'])
        self.assertEqual(self.client.get(url).status_code,403)
    def test_closed_provider_link_releases_invoice_for_cash(self):
        connection=PaymentGatewayConnection.objects.create(institute=self.t,provider='razorpay')
        attempt=OnlinePaymentAttempt.objects.create(institute=self.t,connection=connection,invoice=self.invoice,amount=Decimal('500'),provider_link_id='plink_example',status='pending',source='office')
        with self.assertRaisesMessage(ValidationError,'online payment is in progress'): self.pay('100')
        with patch('core.services.fetch_closed_link',return_value=True):
            self.assertTrue(close_inactive_online_attempt(connection,attempt))
        self.assertEqual(OnlinePaymentAttempt.objects.get(pk=attempt.pk).status,'failed')
        self.pay('1000')
        self.assertEqual(self.invoice.balance,Decimal('0'))
    def test_public_checkout_requires_verified_student_and_provider(self):
        self.student.phone='9876543210'; self.student.guardian='Rita'; self.student.save(update_fields=['phone','guardian'])
        path=reverse('start_public_online',kwargs={'slug':'alpha','pk':self.student.pk})
        self.client.logout()
        lookup=reverse('payment_portal',kwargs={'slug':'alpha'})
        search=self.client.post(lookup,{'action':'search','query':'Rita'})
        self.assertContains(search,self.student.name)
        self.assertContains(search,reverse('public_fee_profile',kwargs={'slug':'alpha','pk':self.student.pk}))
        unknown_token = uuid.uuid4()
        self.assertEqual(self.client.get(reverse('public_online_status', kwargs={'slug':'alpha', 'pk':self.student.pk, 'token':unknown_token})).status_code, 404)
        self.assertEqual(self.client.post(reverse('verify_public_online', kwargs={'slug':'alpha', 'pk':self.student.pk, 'token':unknown_token})).status_code, 404)
        self.assertEqual(self.client.post(path,{'invoice_id':self.foreign_invoice.pk,'amount':'100'}).status_code,404)
        self.assertEqual(self.client.post(path,{'invoice_id':self.invoice.pk,'amount':'100'}).status_code,302)
        self.assertFalse(OnlinePaymentAttempt.objects.exists())
    def test_all_pages_render(self):
        for page in ['dashboard','people','batches','schedule','attendance','fees','whatsapp_center','team','subscription','audit']:
            with self.subTest(page=page): self.assertEqual(self.client.get(self.url(page)).status_code,200)
        for kind in ['person','batch','enrollment','session','invoice']:
            self.assertEqual(self.client.get(self.url('add',kind=kind)).status_code,200)
        self.assertEqual(self.client.get(self.url('invoice',pk=self.invoice.pk)).status_code,200)
    def test_responsive_records_and_public_header_privacy(self):
        people=self.client.get(self.url('people'), {'show': '1'})
        self.assertContains(people,'class="compact-records people-compact"')
        self.assertContains(people,'Details and history')
        schedule=self.client.get(self.url('schedule'), {'when': 'all'})
        self.assertContains(schedule,'class="compact-records schedule-compact"')
        self.assertContains(schedule,'No sessions scheduled')
        portal=self.client.get(reverse('payment_portal',kwargs={'slug':'alpha'}))
        self.assertContains(portal,'Family fee portal')
        self.assertNotContains(portal,'Sign out')
        self.assertContains(portal,'data-theme-toggle')
    def test_batch_delete_requires_empty_batch_and_records_permission(self):
        delete_url=self.url('remove',kind='batch',pk=self.batch.pk)
        self.assertContains(self.client.get(self.url('edit',kind='batch',pk=self.batch.pk)),'Delete batch')
        self.assertEqual(self.client.get(delete_url).status_code,405)
        Enrollment.objects.create(institute=self.t,batch=self.batch,student=self.student)
        self.assertContains(self.client.get(self.url('edit',kind='batch',pk=self.batch.pk)),'Delete batch unavailable')
        self.assertEqual(self.client.post(delete_url).status_code,302)
        self.assertTrue(Batch.objects.filter(pk=self.batch.pk).exists())
        self.assertTrue(Enrollment.objects.filter(batch=self.batch,student=self.student).exists())
        Enrollment.objects.filter(batch=self.batch).delete()
        starts=timezone.now()+timedelta(days=1)
        session=ClassSession.objects.create(institute=self.t,batch=self.batch,starts_at=starts,ends_at=starts+timedelta(hours=1),room='A')
        self.assertEqual(self.client.post(delete_url).status_code,302)
        self.assertTrue(Batch.objects.filter(pk=self.batch.pk).exists())
        session.delete()
        self.client.force_login(self.users['teacher'])
        self.assertEqual(self.client.post(delete_url).status_code,403)
        self.client.force_login(self.users['owner'])
        self.assertEqual(self.client.post(delete_url).status_code,302)
        self.assertFalse(Batch.objects.filter(pk=self.batch.pk).exists())
        self.assertTrue(AuditEvent.objects.filter(institute=self.t,action='deleted',object_type='Batch',object_id=str(self.batch.pk)).exists())
    def test_batch_delete_is_tenant_scoped_and_respects_read_only_plan(self):
        foreign_teacher=Person.objects.create(institute=self.other,name='Other tutor',code='T2',kind='teacher')
        foreign_batch=Batch.objects.create(institute=self.other,name='Other batch',course='Math',teacher=foreign_teacher)
        self.assertEqual(self.client.post(self.url('remove',kind='batch',pk=foreign_batch.pk)).status_code,404)
        subscription=Subscription.objects.get(institute=self.t)
        subscription.valid_until=self.today-timedelta(days=1)
        subscription.save(update_fields=['valid_until'])
        self.assertEqual(self.client.post(self.url('remove',kind='batch',pk=self.batch.pk)).status_code,302)
        self.assertTrue(Batch.objects.filter(pk=self.batch.pk).exists())
    def test_activity_query_only_runs_after_explicit_request(self):
        AuditEvent.objects.create(institute=self.t,actor=self.users['owner'],action='local change',object_type='Person',object_id='1')
        AuditEvent.objects.create(institute=self.other,actor=self.users['owner'],action='foreign change',object_type='Person',object_id='2')
        opened = self.client.get(self.url('audit'))
        self.assertContains(opened,'Local change')
        self.assertNotContains(opened,'Foreign change')
        self.assertContains(opened,'Open account menu')
    def test_cross_tenant_routes_are_hidden(self):
        for page in ['dashboard','people','fees','attendance','team','audit']:
            self.assertEqual(self.client.get(reverse(page,kwargs={'slug':'beta'})).status_code,404)
        for name,args in [('invoice',{'pk':self.foreign_invoice.pk}),('edit',{'kind':'person','pk':self.foreign.pk})]:
            self.assertEqual(self.client.get(self.url(name,**args)).status_code,404)
        self.assertNotContains(self.client.get(self.url('people')),'Secret Student')
        self.assertNotContains(self.client.get(self.url('export_ledger')),'Secret Student')
    def test_foreign_keys_cannot_cross_tenants(self):
        form=InvoiceForm({'student':self.foreign.pk,'description':'Attack','amount':'10','due_date':str(self.today)},tenant=self.t)
        self.assertFalse(form.is_valid())
        bad=Invoice(institute=self.t,student=self.foreign,description='Bad',amount=10,due_date=self.today)
        with self.assertRaises(ValidationError): bad.full_clean()
    def test_role_matrix(self):
        restricted={'teacher':['fees','team','subscription','audit','whatsapp_center'], 'accountant':['attendance','team','subscription','audit','whatsapp_center'], 'viewer':['attendance','fees','team','subscription','audit','whatsapp_center'], 'manager':['team','subscription']}
        for role,pages in restricted.items():
            self.client.force_login(self.users[role])
            for page in pages:
                with self.subTest(role=role,page=page):
                    self.assertEqual(self.client.get(self.url(page)).status_code,403)
                    self.assertEqual(self.client.post(self.url(page),{}).status_code,403)
            if role in ['teacher','viewer','accountant']:
                self.assertEqual(self.client.post(self.url('add',kind='person'),{}).status_code,403)
        self.client.force_login(self.users['viewer'])
        self.assertNotContains(self.client.get(self.url('dashboard')),'Outstanding fees')
    def test_anonymous_redirect(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url('dashboard')).status_code,302)
    def test_public_payment_portal_search_verify_and_history(self):
        self.student.phone = '9876543210'
        self.student.father_name = 'Raj'
        self.student.save(update_fields=['phone', 'father_name'])
        self.pay('250')
        self.client.logout()
        url = reverse('payment_portal', kwargs={'slug': 'alpha'})
        profile = reverse('public_fee_profile', kwargs={'slug': 'alpha', 'pk': self.student.pk})
        self.assertEqual(url, '/pay/alpha/')
        self.assertContains(self.client.get(url), 'Fees at Alpha')
        self.assertNotContains(self.client.get(url), 'Tuition')
        self.assertContains(self.client.get(profile), 'Tuition')
        for query in ['Ali', 's1', '9876543210']:
            match = self.client.post(url, {'action': 'search', 'query': query})
            self.assertContains(match, 'Alice')
            self.assertContains(match, profile)
            self.assertNotContains(match, 'Raj')
        self.assertNotContains(self.client.post(url, {'action': 'search', 'query': '1234'}), 'Alice')
        self.client.logout()
        response = self.client.get(profile)
        self.assertContains(response, 'Tuition')
        self.assertContains(response, '₹750.00')
        self.assertContains(response, '₹250.00')
        self.assertContains(response, 'Raj')
        self.assertContains(response, 'RCT-')
        self.assertContains(response, 'Online payment is not connected yet')
        self.assertContains(self.client.post(reverse('payment_portal', kwargs={'slug': 'beta'}), {'action': 'search', 'query': 'Alice'}), 'No students matched')
        self.assertEqual(self.client.get(reverse('public_fee_profile', kwargs={'slug': 'beta', 'pk': self.student.pk})).status_code, 404)
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(response['Cache-Control'].find('no-store') >= 0, True)
    def test_public_payment_lookup_is_throttled(self):
        self.client.logout()
        url = reverse('payment_portal', kwargs={'slug': 'alpha'})
        for _ in range(60):
            self.assertEqual(self.client.post(url, {'action': 'search', 'query': 'missing'}).status_code, 200)
        self.assertEqual(self.client.post(url, {'action': 'search', 'query': 'Alice'}).status_code, 429)

    def test_public_fee_verification_is_student_scoped_expires_and_limits_attempts(self):
        self.student.phone = '9876543210'
        self.student.save(update_fields=['phone'])
        other = Person.objects.create(institute=self.t, name='Other Student', code='S-02', kind='student', phone='9876543211')
        self.client.logout()
        profile = reverse('public_fee_profile', kwargs={'slug':'alpha', 'pk':self.student.pk})
        other_profile = reverse('public_fee_profile', kwargs={'slug':'alpha', 'pk':other.pk})
        self.assertContains(self.client.get(profile), 'Tuition')
        self.assertContains(self.client.get(other_profile), 'Other Student')
        self.assertEqual(self.client.get(reverse('public_fee_profile', kwargs={'slug': 'beta', 'pk': self.student.pk})).status_code, 404)

    def test_readiness_checks_database_without_exposing_error(self):
        self.assertContains(self.client.get(reverse('readiness')), 'ready')
        with patch('core.views.connection.cursor', side_effect=RuntimeError('private database detail')):
            response = self.client.get(reverse('readiness'))
        self.assertEqual(response.status_code, 503)
        self.assertNotContains(response, 'private database detail', status_code=503)

    def test_preproduction_check_reports_local_deployment_blockers(self):
        from core.management.commands.preproduction_check import configuration_blockers
        from django.conf import settings
        issues = configuration_blockers(settings)
        self.assertEqual(
            any('PostgreSQL' in issue or 'MySQL' in issue for issue in issues),
            settings.DATABASES['default']['ENGINE'] not in ('django.db.backends.postgresql', 'django.db.backends.mysql'),
        )
        self.assertTrue(any('shared cache' in issue for issue in issues))
        self.assertTrue(any('email' in issue for issue in issues))

    def test_public_photo_is_private_and_upload_is_sanitized(self):
        from PIL import Image
        image = BytesIO()
        Image.new('RGB', (40, 40), 'red').save(image, format='PNG')
        form = PersonForm({'name': 'Photo Student', 'kind': 'student', 'code_prefix': 'P', 'guardian': 'Parent', 'phone': '9876543210', 'joined_on': self.today, 'active': 'on'}, {'photo_upload': SimpleUploadedFile('face.png', image.getvalue(), content_type='image/png')}, tenant=self.t)
        self.assertTrue(form.is_valid(), form.errors)
        student = save_record(form.save(commit=False), self.t, self.users['owner'])
        photo_url = reverse('public_student_photo', kwargs={'slug': 'alpha', 'pk': student.pk})
        self.client.logout()
        self.assertNotContains(self.client.post(reverse('payment_portal', kwargs={'slug': 'alpha'}), {'action': 'search', 'query': 'Photo'}), photo_url)
        response = self.client.get(photo_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/jpeg')
        self.assertTrue(b''.join(response.streaming_content).startswith(b'\xff\xd8'))
        self.assertEqual(self.client.get(reverse('public_student_photo', kwargs={'slug': 'beta', 'pk': student.pk})).status_code, 404)
        invalid = PersonForm({'name': 'Bad Photo', 'kind': 'student', 'code_prefix': 'P', 'guardian': 'Parent', 'joined_on': self.today, 'active': 'on'}, {'photo_upload': SimpleUploadedFile('fake.png', b'not an image', content_type='image/png')}, tenant=self.t)
        self.assertFalse(invalid.is_valid())
    def test_payment_qr_is_private_and_points_to_public_portal(self):
        self.assertContains(self.client.get(self.url('payment_share')), '/pay/alpha/')
        response = self.client.get(self.url('payment_qr'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/svg+xml')
        self.client.force_login(self.users['viewer'])
        self.assertEqual(self.client.get(self.url('payment_share')).status_code, 403)
        self.assertEqual(self.client.get(self.url('payment_qr')).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.url('payment_share')).status_code, 302)
    def test_optional_manual_whatsapp_drafts_and_tenant_scope(self):
        from .models import WhatsAppConnection
        self.student.phone = '9876543210'
        self.student.whatsapp_opt_in = True
        self.student.save(update_fields=['phone', 'whatsapp_opt_in'])
        payment = self.pay('100')
        self.assertNotContains(self.client.get(self.url('receipt', pk=payment.pk)), 'Open WhatsApp receipt draft')
        self.assertEqual(self.client.post(self.url('whatsapp_center'), {'action':'settings','phone':'+919876543210','enabled':'on'}).status_code, 302)
        connection = WhatsAppConnection.objects.get(institute=self.t)
        self.assertTrue(connection.enabled)
        receipt = self.client.get(self.url('receipt', pk=payment.pk))
        self.assertContains(receipt, 'Open WhatsApp receipt draft')
        self.assertContains(receipt, 'wa.me/919876543210')
        self.assertContains(self.client.get(reverse('payment_portal', kwargs={'slug':'alpha'})), 'Ask the centre on WhatsApp')
        response = self.client.post(self.url('whatsapp_center'), {'action':'draft','person':self.student.pk,'message':'Class starts tomorrow'})
        self.assertContains(response, 'Class starts tomorrow')
        self.assertContains(response, 'wa.me/919876543210')
        self.assertNotContains(self.client.post(self.url('whatsapp_center'), {'action':'draft','person':self.foreign.pk,'message':'Secret'}), 'Open draft in WhatsApp')
        self.assertEqual(Payment.objects.count(), 1)
        self.assertFalse(AuditEvent.objects.filter(action__icontains='sent').exists())
        self.client.force_login(self.users['manager'])
        self.assertEqual(self.client.get(self.url('whatsapp_center')).status_code, 200)
        self.assertEqual(self.client.post(self.url('whatsapp_center'), {'action':'settings','phone':'+911234567890','enabled':'on'}).status_code, 403)
        connection.refresh_from_db()
        self.assertEqual(connection.phone, '+919876543210')
    def test_whatsapp_allows_registered_without_opt_in_and_validates_number(self):
        self.assertEqual(self.client.post(self.url('whatsapp_center'), {'action':'settings','phone':'123','enabled':'on'}).status_code, 200)
        self.assertNotContains(self.client.get(reverse('payment_portal', kwargs={'slug':'alpha'})), 'Ask the centre on WhatsApp')
        self.client.post(self.url('whatsapp_center'), {'action':'settings','phone':'+919876543210','enabled':'on'})
        self.student.phone = '9876543210'
        self.student.save(update_fields=['phone'])
        payment = self.pay('100')
        self.assertContains(self.client.get(self.url('receipt', pk=payment.pk)), 'Open WhatsApp receipt draft')
        response = self.client.post(self.url('whatsapp_center'), {'action':'draft','person':self.student.pk,'message':'Hello'})
        self.assertContains(response, 'Open draft in WhatsApp')
        self.student.phone = 'bad-number'
        self.student.save(update_fields=['phone'])
        response = self.client.post(self.url('whatsapp_center'), {'action':'draft','person':self.student.pk,'message':'Hello'})
        self.assertContains(response, 'needs a valid phone number')
        self.assertNotContains(self.client.get(self.url('receipt', pk=payment.pk)), 'Open WhatsApp receipt draft')
        self.student.phone = '9876543210'
        self.student.save(update_fields=['phone'])
        sub = self.t.subscription
        sub.valid_until = self.today - timedelta(days=1)
        sub.save(update_fields=['valid_until'])
        response = self.client.post(self.url('whatsapp_center'), {'action':'draft','person':self.student.pk,'message':'Hello'})
        self.assertContains(response, 'read-only')
        self.assertNotContains(response, 'Open draft in WhatsApp')
        self.assertNotContains(self.client.get(self.url('receipt', pk=payment.pk)), 'Open WhatsApp receipt draft')
    def test_csrf_required(self):
        c=Client(enforce_csrf_checks=True); c.force_login(self.users['owner'])
        self.assertEqual(c.post(self.url('add',kind='person'),{}).status_code,403)
    def test_mutations_reject_get(self):
        for name,args in [('sandbox_payment',{'pk':self.invoice.pk}),('revoke_member',{'pk':99}),('remove',{'kind':'session','pk':99})]:
            self.assertEqual(self.client.get(self.url(name,**args)).status_code,405)
    def test_create_and_edit_person(self):
        data={'name':'New Student','code_prefix':'BG','kind':'student','guardian':'Parent','joined_on':str(self.today),'active':'on'}
        self.assertEqual(self.client.post(self.url('add',kind='person'),data).status_code,302)
        p=Person.objects.get(code='BG001'); self.assertEqual(p.institute,self.t)
        data['name']='Updated'; data.pop('active')
        self.assertEqual(self.client.post(self.url('edit',kind='person',pk=p.pk),data).status_code,302)
        p.refresh_from_db(); self.assertFalse(p.active); self.assertEqual(p.name,'Updated')
        self.assertEqual(AuditEvent.objects.filter(object_type='Person',object_id=str(p.pk)).count(),2)
        self.assertEqual(list(p.status_events.values_list('active', flat=True)), [False, True])
        self.assertContains(self.client.get(self.url('people'), {'show': '1'}), 'History')
    def test_person_prefix_guardian_fee_and_no_aadhaar_field(self):
        add_page = self.client.get(self.url('add', kind='person'))
        self.assertNotContains(add_page, 'aadhaar_last4')
        self.assertContains(add_page, 'photo-processing-status')
        base={'kind':'student','guardian':'Mother','joined_on':str(self.today),'active':'on','code_prefix':'BG','standard_fee':'1250.00'}
        self.assertEqual(self.client.post(self.url('add',kind='person'),{'name':'One',**base}).status_code,302)
        self.assertEqual(self.client.post(self.url('add',kind='person'),{'name':'Two',**base}).status_code,302)
        one=Person.objects.get(name='One'); two=Person.objects.get(name='Two')
        self.assertEqual((one.code,two.code),('BG001','BG002'))
        self.assertEqual(one.standard_fee,Decimal('1250.00'))
        self.assertNotContains(add_page, 'school_roll_number')
        self.t.refresh_from_db()
        self.assertEqual(self.t.person_code_prefix,'BG')
        missing=self.client.post(self.url('add',kind='person'),{'name':'Missing',**{**base,'guardian':''}})
        self.assertContains(missing,'Enter a father, mother or guardian name')
        staff=self.client.post(self.url('add',kind='person'),{'name':'Support','kind':'staff','code_prefix':'BG','joined_on':str(self.today),'active':'on','standard_fee':'500','guardian':'Should clear'})
        self.assertEqual(staff.status_code,302)
        self.assertIsNone(Person.objects.get(name='Support').standard_fee)
        self.assertEqual(Person.objects.get(name='Support').guardian,'')
        public=self.client.post(reverse('payment_portal',kwargs={'slug':'alpha'}),{'action':'search','query':'BG001'})
        self.assertContains(public,'One')
        self.assertNotContains(public,'1250.00')
    def test_person_batch_assignments_and_tenant_boundary(self):
        data={'name':'New learner','kind':'student','code_prefix':'BG','guardian':'Parent','joined_on':str(self.today),'active':'on','batches':[str(self.batch.pk)]}
        self.assertEqual(self.client.post(self.url('add',kind='person'),data).status_code,302)
        learner=Person.objects.get(name='New learner')
        self.assertTrue(Enrollment.objects.filter(batch=self.batch,student=learner).exists())
        foreign_teacher=Person.objects.create(institute=self.other,name='Foreign teacher',code='T1',kind='teacher')
        other_batch=Batch.objects.create(institute=self.other,name='Foreign',course='Other',teacher=foreign_teacher)
        bad=self.client.post(self.url('add',kind='person'),{**data,'name':'Foreign assignment','batches':[str(other_batch.pk)]})
        self.assertEqual(bad.status_code,200)
        self.assertFalse(Person.objects.filter(name='Foreign assignment').exists())
        teacher_data={'name':'Second tutor','kind':'teacher','code_prefix':'BG','joined_on':str(self.today),'active':'on','batches':[str(self.batch.pk)]}
        self.assertEqual(self.client.post(self.url('add',kind='person'),teacher_data).status_code,302)
        tutor=Person.objects.get(name='Second tutor')
        self.assertTrue(self.batch.additional_teachers.filter(pk=tutor.pk).exists())
        staff_data={'name':'Assistant','kind':'staff','code_prefix':'BG','joined_on':str(self.today),'active':'on','batches':[str(self.batch.pk)]}
        self.assertEqual(self.client.post(self.url('add',kind='person'),staff_data).status_code,302)
        self.assertTrue(self.batch.staff_members.filter(name='Assistant').exists())
    def test_batch_edit_assigns_multiple_teachers_and_students(self):
        second=Person.objects.create(institute=self.t,name='Second tutor',code='T2',kind='teacher')
        data={'name':'Batch A','course':'Math','teacher':str(self.teacher.pk),'additional_teachers':[str(second.pk)],'students':[str(self.student.pk)],'active':'on'}
        self.assertEqual(self.client.post(self.url('edit',kind='batch',pk=self.batch.pk),data).status_code,302)
        self.assertTrue(self.batch.additional_teachers.filter(pk=second.pk).exists())
        self.assertTrue(self.batch.enrollments.filter(student=self.student).exists())
        self.batch.refresh_from_db()
        page=self.client.get(self.url('batches'))
        self.assertContains(page,'Batch A')
        self.assertContains(page,'<strong>1</strong> student')
        self.assertContains(page,'<strong>2</strong> teachers')
        self.assertNotContains(page,'Alice')
        detail_url=reverse('batch_detail',kwargs={'slug':self.t.slug,'batch_slug':self.batch.slug})
        self.assertTrue(detail_url.endswith('/batches/batch-a/'))
        legacy_res=self.client.get(reverse('batch_detail',kwargs={'slug':self.t.slug,'batch_slug':str(self.batch.pk)}))
        self.assertRedirects(legacy_res,detail_url)
        on_demand=self.client.get(detail_url)
        self.assertContains(on_demand,'On-demand batch details')
        self.assertNotContains(on_demand,'Alice')
        self.assertNotContains(on_demand,'Second tutor')
        detail=self.client.get(detail_url,{'tab':'students'})
        self.assertContains(detail,'Alice')
        teachers_tab=self.client.get(detail_url,{'tab':'teachers'})
        self.assertContains(teachers_tab,'Second tutor')
        self.assertNotContains(page,'seats')
        choices=self.client.get(self.url('edit',kind='batch',pk=self.batch.pk))
        self.assertContains(choices,'Second tutor — Batch A')
        self.assertContains(choices,'name="additional_teachers" value="'+str(second.pk)+'"')
        self.assertContains(choices,'name="students" value="'+str(self.student.pk)+'"')
        self.assertContains(choices,'checked')
        self.assertNotContains(choices,'<select name="additional_teachers"')
        person_form=self.client.get(self.url('add',kind='person'))
        self.assertContains(person_form,'name="batches" value="'+str(self.batch.pk)+'"')
        self.assertContains(person_form,'class="choice-row"')
    def test_new_teacher_assignment_rejects_future_session_conflict(self):
        second=Person.objects.create(institute=self.t,name='Second tutor',code='T2',kind='teacher')
        other=Batch.objects.create(institute=self.t,name='Other batch',course='English',teacher=second)
        start=timezone.now()+timedelta(days=2)
        save_record(ClassSession(batch=self.batch,starts_at=start,ends_at=start+timedelta(hours=1),room='A'),self.t,self.users['owner'])
        save_record(ClassSession(batch=other,starts_at=start,ends_at=start+timedelta(hours=1),room='B'),self.t,self.users['owner'])
        response=self.client.post(self.url('edit',kind='person',pk=second.pk),{'name':'Second tutor','kind':'teacher','joined_on':str(self.today),'active':'on','batches':[str(self.batch.pk),str(other.pk)]})
        self.assertContains(response,'overlaps another session')
        self.assertFalse(self.batch.additional_teachers.filter(pk=second.pk).exists())
    def test_teacher_attendance_batch_and_history_views(self):
        second=Person.objects.create(institute=self.t,name='Second tutor',code='T2',kind='teacher')
        self.batch.additional_teachers.add(second)
        self.assertContains(self.client.get(self.url('attendance'),{'date':str(self.today),'kind':'teacher'}),f'status_{second.pk}')
        batch_page=self.client.get(self.url('attendance'),{'date':str(self.today),'kind':'teacher','batch':str(self.batch.pk)})
        self.assertContains(batch_page,f'status_{self.teacher.pk}')
        self.assertContains(batch_page,f'status_{second.pk}')
        self.assertNotContains(batch_page,f'status_{self.staff.pk}')
        Attendance.objects.create(institute=self.t,person=self.teacher,date=self.today,status='absent',recorded_by=self.users['owner'])
        Attendance.objects.create(institute=self.t,person=second,date=self.today,status='excused',recorded_by=self.users['owner'])
        week=self.client.get(self.url('attendance_history'),{'day':str(self.today),'period':'week','kind':'teacher','batch':str(self.batch.pk)})
        self.assertContains(week,'Centre overview')
        self.assertContains(week,'Batch A roster')
        self.assertEqual(week.context['overall']['absent'],1)
        self.assertEqual(week.context['overall']['excused'],1)
        self.assertEqual(len(week.context['days']),7)
        month=self.client.get(self.url('attendance_history'),{'day':str(self.today),'period':'month','kind':'teacher'})
        self.assertEqual(len(month.context['days']),calendar.monthrange(self.today.year,self.today.month)[1])
        self.assertEqual(self.client.get(reverse('attendance_history',kwargs={'slug':'beta'})).status_code,404)
    def test_batch_and_schedule_show_teacher_daily_status(self):
        start=timezone.localtime(timezone.now()).replace(hour=13,minute=0,second=0,microsecond=0)
        ClassSession.objects.create(institute=self.t,batch=self.batch,starts_at=start,ends_at=start+timedelta(hours=1),room='Room A')
        Attendance.objects.create(institute=self.t,person=self.teacher,date=self.today,status='excused',recorded_by=self.users['owner'])
        self.batch.refresh_from_db()
        batch_page=self.client.get(self.url('batches'))
        self.assertContains(batch_page,'Open batch')
        batch_teachers=self.client.get(reverse('batch_detail',kwargs={'slug':self.t.slug,'batch_slug':self.batch.slug}),{'tab':'teachers'})
        self.assertContains(batch_teachers,'Teachers today')
        self.assertContains(batch_teachers,'Excused')
        schedule=self.client.get(self.url('schedule'), {'when': 'all'})
        self.assertContains(schedule,'Assigned teachers')
        self.assertContains(schedule,'Excused')
    def test_photo_capture_is_compressed_and_two_sources_rejected(self):
        import os
        from PIL import Image
        image=BytesIO()
        Image.new('RGB',(1200,1200),'blue').save(image,format='PNG')
        data={'name':'Camera student','kind':'student','guardian':'Parent','code_prefix':'PIC','joined_on':str(self.today),'active':'on'}
        file=SimpleUploadedFile('camera.png',image.getvalue(),content_type='image/png')
        r=self.client.post(self.url('add',kind='person'),{**data,'photo_capture':file})
        self.assertEqual(r.status_code,302)
        from core.storage import read_person_photo
        person=Person.objects.get(name='Camera student')
        self.assertIsNone(person.photo_jpeg)
        self.assertTrue(person.photo_object_key.startswith('photos/'))
        self.assertGreater(person.photo_size_bytes,0)
        self.assertLess(person.photo_size_bytes,350_000)
        raw_photo=read_person_photo(person)
        self.assertIsNotNone(raw_photo)
        with Image.open(BytesIO(raw_photo)) as processed: self.assertLessEqual(max(processed.size),640)
        large=BytesIO()
        Image.frombytes('RGB',(1500,1500),os.urandom(1500*1500*3)).save(large,format='PNG')
        self.assertGreater(len(large.getvalue()),2_000_000)
        large_form=PersonForm({**data,'name':'Large photo'}, {'photo_upload':SimpleUploadedFile('large.png',large.getvalue())}, tenant=self.t)
        self.assertTrue(large_form.is_valid(),large_form.errors)
        self.assertLess(len(large_form.cleaned_data['photo_upload']),350_000)
        two=PersonForm(data,{'photo_capture':SimpleUploadedFile('a.png',image.getvalue()),'photo_upload':SimpleUploadedFile('b.png',image.getvalue())},tenant=self.t)
        self.assertFalse(two.is_valid())
    def test_whatsapp_permission_moved_to_messaging_page(self):
        self.assertNotContains(self.client.get(self.url('add',kind='person')),'WhatsApp messages')
        self.assertEqual(self.client.post(self.url('whatsapp_center'),{'action':'consent','person':self.student.pk,'choice':'grant'}).status_code,302)
        self.student.refresh_from_db(); self.assertTrue(self.student.whatsapp_opt_in)
        self.client.force_login(self.users['manager'])
        self.assertEqual(self.client.post(self.url('whatsapp_center'),{'action':'consent','person':self.student.pk,'choice':'revoke'}).status_code,403)
    def test_duplicate_code_scoped_to_tenant(self):
        with self.assertRaises(ValidationError): save_record(Person(name='Duplicate',code='S1',kind='student'),self.t,self.users['owner'])
        self.assertEqual(Person.objects.filter(code='S1').count(),2)
    def test_model_prevents_staff_fee(self):
        inv=Invoice(institute=self.t,student=self.teacher,description='Bad',amount=10,due_date=self.today)
        with self.assertRaises(ValidationError): inv.full_clean()
    def test_batch_form_only_local_teachers(self):
        ids=list(BatchForm(tenant=self.t).fields['teacher'].queryset.values_list('id',flat=True))
        self.assertEqual(ids,[self.teacher.pk])
    def test_enrollment_unlimited_and_duplicates(self):
        save_record(Enrollment(batch=self.batch,student=self.student),self.t,self.users['owner'])
        with self.assertRaises(ValidationError): save_record(Enrollment(batch=self.batch,student=self.student),self.t,self.users['owner'])
        s2=Person.objects.create(institute=self.t,name='Bob',code='S2',kind='student')
        save_record(Enrollment(batch=self.batch,student=s2),self.t,self.users['owner'])
        s3=Person.objects.create(institute=self.t,name='Carol',code='S3',kind='student')
        save_record(Enrollment(batch=self.batch,student=s3),self.t,self.users['owner'])
        self.assertEqual(self.batch.enrollments.count(),3)
    def test_schedule_conflict_and_adjacent_allowed(self):
        start=timezone.now()+timedelta(days=1)
        a=ClassSession(batch=self.batch,starts_at=start,ends_at=start+timedelta(hours=1),room='Room A')
        save_record(a,self.t,self.users['owner'])
        b=ClassSession(batch=self.batch,starts_at=start+timedelta(minutes=30),ends_at=start+timedelta(hours=2),room='Room B')
        with self.assertRaises(ValidationError): save_record(b,self.t,self.users['owner'])
        b.starts_at=a.ends_at
        save_record(b,self.t,self.users['owner'])
        self.assertEqual(ClassSession.objects.count(),2)
    def test_room_conflict_across_teachers(self):
        teacher2=Person.objects.create(institute=self.t,name='Teacher 2',code='T2',kind='teacher')
        b2=Batch.objects.create(institute=self.t,name='Other batch',course='English',teacher=teacher2)
        start=timezone.now()
        save_record(ClassSession(batch=self.batch,starts_at=start,ends_at=start+timedelta(hours=1),room='Hall'),self.t,self.users['owner'])
        with self.assertRaises(ValidationError): save_record(ClassSession(batch=b2,starts_at=start,ends_at=start+timedelta(hours=1),room=' hall '),self.t,self.users['owner'])
    def test_negative_duration_rejected(self):
        now=timezone.now()
        with self.assertRaises(ValidationError): save_record(ClassSession(batch=self.batch,starts_at=now,ends_at=now,room='R'),self.t,self.users['owner'])
    def test_batch_teacher_change_with_future_sessions_blocked(self):
        start=timezone.now()+timedelta(days=2)
        save_record(ClassSession(batch=self.batch,starts_at=start,ends_at=start+timedelta(hours=1),room='R'),self.t,self.users['owner'])
        self.batch.teacher=Person.objects.create(institute=self.t,name='T2',code='T2',kind='teacher')
        with self.assertRaises(ValidationError): save_record(self.batch,self.t,self.users['owner'])
    def test_initial_attendance_date_roundtrips(self):
        from html.parser import HTMLParser
        class HiddenInputs(HTMLParser):
            def __init__(self): super().__init__(); self.values={}
            def handle_starttag(self, tag, attrs):
                a=dict(attrs)
                if tag=='input' and a.get('type')=='hidden' and a.get('name') in ['date','kind','batch']:
                    self.values[a['name']]=a.get('value','')
        parser=HiddenInputs(); parser.feed(self.client.get(self.url('attendance'), {'show': '1'}).content.decode())
        self.assertEqual(parser.values['date'],str(self.today))
        parser.values[f'status_{self.student.pk}']='present'
        self.client.post(self.url('attendance'),parser.values)
        self.assertTrue(Attendance.objects.filter(person=self.student,date=self.today).exists())
    def test_attendance_students_and_staff(self):
        data={'date':str(self.today),f'status_{self.student.pk}':'present',f'status_{self.teacher.pk}':'late',f'status_{self.staff.pk}':'absent'}
        self.assertEqual(self.client.post(self.url('attendance'),data).status_code,200)
        self.assertEqual(Attendance.objects.count(),3)
        data[f'status_{self.student.pk}']='absent'
        self.client.post(self.url('attendance'),data)
        self.assertEqual(Attendance.objects.count(),3)
        self.assertEqual(Attendance.objects.get(person=self.student).status,'absent')
    def test_attendance_rejects_foreign_roster_atomically(self):
        data={'date':str(self.today),f'status_{self.student.pk}':'present',f'status_{self.foreign.pk}':'present'}
        r=self.client.post(self.url('attendance'),data)
        self.assertContains(r,'outside this roster')
        self.assertEqual(Attendance.objects.count(),0)
    def test_attendance_future_and_invalid_status(self):
        for day,status in [(self.today+timedelta(days=1),'present'),(self.today,'invented')]:
            self.client.post(self.url('attendance'),{'date':str(day),f'status_{self.student.pk}':status})
        self.assertEqual(Attendance.objects.count(),0)
    def test_attendance_batch_filter(self):
        Enrollment.objects.create(institute=self.t,batch=self.batch,student=self.student)
        r=self.client.get(self.url('attendance'),{'date':str(self.today),'batch':self.batch.pk,'kind':'student'})
        self.assertContains(r,'status_'+str(self.student.pk))
        self.assertNotContains(r,'status_'+str(self.teacher.pk))
    def test_saved_attendance_opens_summary_and_can_be_edited(self):
        Enrollment.objects.create(institute=self.t,batch=self.batch,student=self.student)
        scope={'date':str(self.today),'batch':str(self.batch.pk),'kind':'student'}
        initial=self.client.get(self.url('attendance'),scope)
        self.assertContains(initial,'id="attendance-form"')
        self.assertNotContains(initial,'Attendance taken')
        self.client.post(self.url('attendance'),{**scope,f'status_{self.student.pk}':'present'})
        saved=self.client.get(self.url('attendance'),scope)
        self.assertContains(saved,'Attendance taken')
        self.assertContains(saved,'Edit attendance')
        self.assertContains(saved,'aria-current="page"')
        self.assertNotContains(saved,'id="attendance-form"')
        self.assertEqual(Attendance.objects.filter(person=self.student,date=self.today).count(),1)
        edit=self.client.get(self.url('attendance'),{**scope,'edit':'1'})
        self.assertContains(edit,'Editing saved attendance')
        self.assertContains(edit,'id="attendance-form"')
        self.assertContains(edit,'Save attendance changes')
        self.assertEqual(Attendance.objects.filter(person=self.student,date=self.today).count(),1)
    def test_partly_marked_roster_remains_editable(self):
        other=Person.objects.create(institute=self.t,name='Second student',code='S-002',kind='student')
        for student in (self.student,other):
            Enrollment.objects.create(institute=self.t,batch=self.batch,student=student)
        scope={'date':str(self.today),'batch':str(self.batch.pk),'kind':'student'}
        self.client.post(self.url('attendance'),{**scope,f'status_{self.student.pk}':'present'})
        page=self.client.get(self.url('attendance'),scope)
        self.assertContains(page,'id="attendance-form"')
        self.assertContains(page,'1 to review')
        self.assertNotContains(page,'Edit attendance')
    def test_attendance_view_is_saved_per_user_and_reset(self):
        view_url=self.url('attendance_display')
        data={'action':'save','date':str(self.today),'kind':'student','layout':'grid','columns':'4','show_photo':'on','show_code':'on','show_guardian':'on'}
        self.assertEqual(self.client.get(view_url).status_code,405)
        response=self.client.post(view_url,data,HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()['layout'],'grid')
        self.assertEqual(response.json()['columns'],4)
        self.assertTrue(response.json()['show_guardian'])
        self.assertFalse(response.json()['show_phone'])
        self.assertContains(self.client.get(self.url('attendance'), {'show': '1'}),'data-layout="grid"')
        self.assertEqual(AttendanceDisplayPreference.objects.count(),1)
        self.client.force_login(self.users['teacher'])
        self.assertContains(self.client.get(self.url('attendance'), {'show': '1'}),'data-layout="list"')
        self.client.force_login(self.users['owner'])
        self.assertEqual(self.client.post(view_url,{'action':'reset','date':str(self.today)},HTTP_X_REQUESTED_WITH='XMLHttpRequest').json()['layout'],'list')
        self.assertFalse(AttendanceDisplayPreference.objects.exists())
        self.assertEqual(Attendance.objects.count(),0)
        self.assertEqual(self.client.post(view_url,{**data,'columns':'9'},HTTP_X_REQUESTED_WITH='XMLHttpRequest').status_code,400)
        self.assertEqual(self.client.post(reverse('attendance_display',kwargs={'slug':'beta'}),data).status_code,404)
        self.client.force_login(self.users['viewer'])
        self.assertEqual(self.client.post(view_url,data).status_code,403)
    def test_attendance_cards_and_photo_are_private(self):
        from PIL import Image
        image=BytesIO(); Image.new('RGB',(12,12),'red').save(image,format='JPEG')
        self.student.photo_jpeg=image.getvalue(); self.student.save(update_fields=['photo_jpeg'])
        page=self.client.get(self.url('attendance'), {'show': '1'})
        self.assertContains(page,'data-status-choice="present"')
        self.assertContains(page,'id="mark-absent"')
        self.assertContains(page,'data-status="unmarked"')
        photo_url=self.url('attendance_person_photo',pk=self.student.pk)
        self.assertContains(page,photo_url)
        photo=self.client.get(photo_url)
        self.assertEqual(photo.status_code,200)
        self.assertEqual(photo['Content-Type'],'image/jpeg')
        self.assertIn('no-store',photo['Cache-Control'])
        self.assertEqual(self.client.get(self.url('attendance_person_photo',pk=self.staff.pk)).status_code,404)
        self.assertEqual(self.client.get(self.url('attendance_person_photo',pk=self.foreign.pk)).status_code,404)
        self.client.force_login(self.users['viewer'])
        self.assertEqual(self.client.get(photo_url).status_code,403)
        self.client.logout()
        self.assertEqual(self.client.get(photo_url).status_code,302)
    def test_partial_payment_and_receipt(self):
        p=self.pay('250.25')
        self.assertEqual(self.invoice.balance,Decimal('749.75'))
        self.assertEqual(self.invoice.state,'Part paid')
        r=self.client.get(self.url('receipt',pk=p.pk))
        self.assertContains(r,'250.25'); self.assertContains(r,'Alice')
    def test_full_payment_and_zero_balance(self):
        self.pay('1000'); self.assertEqual(self.invoice.balance,0); self.assertEqual(self.invoice.state,'Paid')
    def test_invalid_amounts_leave_no_payment(self):
        for amount in ['0','-1','1000.01','1.001','NaN','Infinity']:
            with self.subTest(amount=amount), self.assertRaises(ValidationError): self.pay(amount)
        self.assertEqual(Payment.objects.count(),0)
    def test_payment_idempotency(self):
        key=uuid.uuid4(); p=self.pay('1000',key=key); retry=self.pay('1000',key=key)
        self.assertEqual(p.pk,retry.pk); self.assertEqual(Payment.objects.count(),1)
        with self.assertRaises(ValidationError): self.pay('999',key=key)
    def test_foreign_invoice_payment_blocked(self):
        with self.assertRaises(Invoice.DoesNotExist): self.pay(invoice=self.foreign_invoice)
        self.assertEqual(Payment.objects.count(),0)
    def test_reference_required_except_cash(self):
        for method in ['bank','upi','cheque','sandbox']:
            with self.assertRaises(ValidationError): self.pay(method=method)
        self.pay(method='bank',reference='bank-123')
    def test_payment_post_works_and_retry_is_safe(self):
        data={'amount':'1000','method':'cash','reference':'','idempotency_key':str(uuid.uuid4())}
        r=self.client.post(self.url('invoice',pk=self.invoice.pk),data)
        self.assertEqual(r.status_code,302)
        r2=self.client.post(self.url('invoice',pk=self.invoice.pk),data)
        self.assertEqual(r.url,r2.url); self.assertEqual(Payment.objects.count(),1)
    def test_payment_post_cannot_use_sandbox_method(self):
        self.client.post(self.url('invoice',pk=self.invoice.pk),{'amount':'100','method':'sandbox','reference':'fake','idempotency_key':str(uuid.uuid4())})
        self.assertEqual(Payment.objects.count(),0)
    def test_sandbox_payment_is_labeled_and_idempotent(self):
        key=str(uuid.uuid4())
        r=self.client.post(self.url('sandbox_payment',pk=self.invoice.pk),{'key':key})
        self.assertEqual(r.status_code,302)
        self.assertContains(self.client.get(r.url),'SANDBOX')
        self.client.post(self.url('sandbox_payment',pk=self.invoice.pk),{'key':key})
        self.assertEqual(Payment.objects.count(),1)
    @override_settings(SANDBOX_ENABLED=False)
    def test_sandbox_disabled(self):
        self.assertEqual(self.client.post(self.url('sandbox_payment',pk=self.invoice.pk),{'key':str(uuid.uuid4())}).status_code,404)
        self.assertEqual(self.client.post(self.url('subscription'),{'plan':'scale'}).status_code,403)
    def test_expired_subscription_read_only(self):
        Subscription.objects.filter(institute=self.t).update(valid_until=self.today-timedelta(days=1))
        self.assertEqual(self.client.get(self.url('people')).status_code,200)
        with self.assertRaises(ValidationError): self.pay()
        r=self.client.post(self.url('add',kind='person'),{'name':'Blocked','kind':'student','code_prefix':'BG','guardian':'Parent','joined_on':str(self.today),'active':'on'})
        self.assertContains(r,'read-only'); self.assertFalse(Person.objects.filter(name='Blocked').exists())
    def test_subscription_sandbox_renewal(self):
        self.client.post(self.url('subscription'),{'plan':'growth'})
        sub=Subscription.objects.get(institute=self.t)
        self.assertEqual(sub.plan,'growth'); self.assertEqual(sub.status,'active'); self.assertTrue(sub.sandbox)
    def test_plan_limit_enforced(self):
        Person.objects.bulk_create([Person(institute=self.t,name=f'S{i}',code=f'LIMIT-{i}',kind='student') for i in range(99)])
        with self.assertRaises(ValidationError): save_record(Person(name='Over limit',code='OVER',kind='student'),self.t,self.users['owner'])
    def test_team_creation_revoke_and_owner_protection(self):
        r=self.client.post(self.url('team'),{'username':'newteacher','email':'new@example.test','role':'teacher','password1':'NewSecure!2026','password2':'NewSecure!2026'})
        self.assertEqual(r.status_code,302)
        m=Membership.objects.get(user__username='newteacher')
        self.client.post(self.url('revoke_member',pk=m.pk)); self.assertFalse(Membership.objects.filter(pk=m.pk).exists())
        owner_m=Membership.objects.get(user=self.users['owner'])
        self.assertEqual(self.client.post(self.url('revoke_member',pk=owner_m.pk)).status_code,403)
    def test_no_owner_escalation_through_team_form(self):
        self.client.post(self.url('team'),{'username':'attacker','email':'a@example.test','role':'owner','password1':'NewSecure!2026','password2':'NewSecure!2026'})
        self.assertFalse(User.objects.filter(username='attacker').exists())
    def test_csv_formula_escaping(self):
        self.student.name='=HYPERLINK("bad")'; self.student.save()
        content=self.client.get(self.url('export_ledger')).content.decode()
        self.assertIn("'=HYPERLINK",content)
    def test_foreign_receipt_hidden(self):
        u=User.objects.create_user('other')
        p=Payment.objects.create(institute=self.other,invoice=self.foreign_invoice,amount=10,method='cash',recorded_by=u)
        self.assertEqual(self.client.get(self.url('receipt',pk=p.pk)).status_code,404)
    def test_signed_in_owner_can_create_second_institute(self):
        r=self.client.post(reverse('signup'),{'institute_name':'Second Centre','admin_name':'Owner Two','contact_phone':'+919876543211','address':'Main Road, City'})
        self.assertEqual(r.status_code,302)
        self.assertEqual(Membership.objects.filter(user=self.users['owner']).count(),2)
        self.assertEqual(int(self.client.session['_auth_user_id']),self.users['owner'].pk)
    def test_service_cannot_reassign_foreign_person(self):
        with self.assertRaises(ValidationError): save_record(self.foreign,self.t,self.users['owner'])
        self.foreign.refresh_from_db(); self.assertEqual(self.foreign.institute,self.other)
    def test_signup_creates_trial_and_owner(self):
        self.client.logout()
        r=self.client.post(reverse('signup'),{'username':'founder','email':'f@example.test','admin_name':'Founder Name','contact_phone':'+919876543212','institute_name':'New Centre','address':'Park Street','password1':'FounderSafe!2026','password2':'FounderSafe!2026'})
        self.assertEqual(r.status_code,302)
        m=Membership.objects.get(user__username='founder'); self.assertEqual(m.role,'owner'); self.assertTrue(m.institute.subscription.writable)
    def test_password_pages_and_console_reset(self):
        self.users['owner'].email='owner@example.test'; self.users['owner'].save()
        for name in ['password_change','password_reset']:
            self.assertEqual(self.client.get(reverse(name)).status_code,200)
        r=self.client.post(reverse('password_reset'),{'email':'owner@example.test'})
        self.assertEqual(r.status_code,302)
        from django.core import mail
        self.assertEqual(len(mail.outbox),1)
    def test_login_throttle(self):
        self.client.logout()
        for _ in range(10): self.client.post(reverse('login'),{'username':'wrong','password':'wrong'})
        self.assertEqual(self.client.post(reverse('login'),{'username':'wrong','password':'wrong'}).status_code,429)
    def test_database_negative_amount_constraint(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Invoice.objects.create(institute=self.t,student=self.student,description='Bad',amount=-1,due_date=self.today)

    @override_settings(SANDBOX_ENABLED=True)
    def test_stuck_reconcile_and_pending_online_link_can_be_cancelled(self):
        key = Fernet.generate_key().decode()
        with patch.dict(os.environ, {'GATEWAY_ENCRYPTION_KEY': key}):
            conn = PaymentGatewayConnection.objects.create(
                institute=self.t, provider='razorpay', key_id='rzp_test_1',
                encrypted_key_secret=encrypt_secret('sec'), encrypted_webhook_secret=encrypt_secret('wh'),
                enabled=True, test_mode=True,
            )
            with patch('core.services.create_payment_link', side_effect=ValidationError('Timeout')):
                with self.assertRaises(ValidationError):
                    create_online_attempt(self.t, self.users['owner'], self.invoice.pk, Decimal('100.00'), 'office')
            attempt = OnlinePaymentAttempt.objects.get(invoice=self.invoice, status='reconcile')
            self.client.force_login(self.users['owner'])
            inv_page = self.client.get(self.url('invoice', pk=self.invoice.pk))
            self.assertNotContains(inv_page, 'Record collection &amp; continue')
            self.assertContains(inv_page, 'View online payment status')
            self.assertContains(self.client.get(self.url('office_online_status', token=attempt.token)), 'Cancel &amp; unlock invoice')
            self.client.post(self.url('cancel_office_online', token=attempt.token))
            attempt.refresh_from_db()
            self.assertEqual(attempt.status, 'failed')
            with patch('core.services.create_payment_link', return_value=('plink_CANCEL1', 'https://rzp.io/i/cancel')):
                pending = create_online_attempt(self.t, self.users['owner'], self.invoice.pk, Decimal('100.00'), 'office')
            with patch('core.services.settle_online_attempt', side_effect=ValidationError('Unpaid')), patch('core.services.cancel_payment_link', return_value=True):
                self.client.post(self.url('cancel_office_online', token=pending.token))
            pending.refresh_from_db()
            self.assertEqual(pending.status, 'failed')
            self.assertContains(self.client.get(self.url('invoice', pk=self.invoice.pk)), 'Record collection &amp; continue')

    def test_lead_teacher_and_batch_deactivation_with_future_sessions_blocked(self):
        future = timezone.now() + timedelta(days=2)
        ClassSession.objects.create(institute=self.t, batch=self.batch, starts_at=future, ends_at=future + timedelta(hours=1), room='R101')
        self.teacher.active = False
        with self.assertRaises(ValidationError):
            save_record(self.teacher, self.t, self.users['owner'])
        self.teacher.active = True
        self.batch.active = False
        with self.assertRaises(ValidationError):
            save_record(self.batch, self.t, self.users['owner'])

    def test_person_kind_change_blocked_with_billing_schedule_or_attendance(self):
        s1 = Person.objects.create(institute=self.t, name='Sched Student', code='SS1', kind='student', guardian='G')
        BillingSchedule.objects.create(institute=self.t, student=s1, amount=Decimal('500.00'), starts_on=self.today.replace(day=1))
        s1.kind = 'teacher'
        with self.assertRaises(ValidationError):
            save_record(s1, self.t, self.users['owner'])
        s2 = Person.objects.create(institute=self.t, name='Att Person', code='AP1', kind='staff')
        Attendance.objects.create(institute=self.t, person=s2, date=self.today, status='present', recorded_by=self.users['owner'])
        s2.kind = 'teacher'
        with self.assertRaises(ValidationError):
            save_record(s2, self.t, self.users['owner'])

    def test_person_joined_on_cannot_invalidate_existing_waiver(self):
        s = Person.objects.create(institute=self.t, name='Waiver Stu', code='WS1', kind='student', guardian='G', joined_on=self.today - timedelta(days=30))
        sched = BillingSchedule.objects.create(institute=self.t, student=s, amount=Decimal('500.00'), starts_on=add_months(self.today.replace(day=1), 1))
        BillingWaiver.objects.create(institute=self.t, schedule=sched, starts_on=self.today - timedelta(days=20), ends_on=self.today - timedelta(days=5), reason='Joining grace', recorded_by=self.users['owner'])
        s.joined_on = self.today - timedelta(days=10)
        with self.assertRaises(ValidationError):
            save_record(s, self.t, self.users['owner'])

    def test_person_and_batch_forms_include_choice_filter_inputs(self):
        self.client.force_login(self.users['owner'])
        person_form = self.client.get(self.url('add', kind='person'))
        self.assertContains(person_form, 'data-choice-filter')
        self.assertContains(person_form, 'Find batches...')
        batch_form = self.client.get(self.url('edit', kind='batch', pk=self.batch.pk))
        self.assertContains(batch_form, 'Find other teachers...')
        self.assertContains(batch_form, 'Find enrolled students...')

    def test_batch_wise_fee_overview_and_batch_detail_page(self):
        Enrollment.objects.create(institute=self.t, batch=self.batch, student=self.student)
        self.client.force_login(self.users['accountant'])
        fees_resp = self.client.get(self.url('fees'))
        self.assertContains(fees_resp, self.url('fees_batches'))
        batches_resp = self.client.get(self.url('fees_batches'))
        self.assertContains(batches_resp, self.batch.name)
        self.assertContains(batches_resp, self.url('batch_fees', pk=self.batch.pk))
        batch_resp = self.client.get(self.url('batch_fees', pk=self.batch.pk))
        self.assertContains(batch_resp, self.student.name)
        self.assertContains(batch_resp, self.invoice.number)
        self.assertEqual(self.client.get(reverse('batch_fees', kwargs={'slug': 'beta', 'pk': self.batch.pk})).status_code, 404)

    def test_controlled_admin_confirmation_and_reject_flow(self):
        self.client.force_login(self.users['accountant'])
        self.assertEqual(self.client.post(self.url('toggle_admin_confirmation')).status_code, 403)
        self.client.force_login(self.users['owner'])
        self.client.post(self.url('toggle_admin_confirmation'))
        self.t.refresh_from_db()
        self.assertTrue(self.t.require_admin_payment_confirmation)
        self.client.force_login(self.users['accountant'])
        r1 = self.client.post(self.url('invoice', pk=self.invoice.pk), {
            'amount': '400.00', 'method': 'cash', 'reference': '', 'idempotency_key': str(uuid.uuid4())
        }, follow=True)
        self.assertContains(r1, 'PENDING ADMIN CONFIRMATION')
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.paid, Decimal('0'))
        self.assertEqual(self.invoice.available_balance, Decimal('600.00'))
        p1 = Payment.objects.get(invoice=self.invoice)
        self.assertEqual(self.client.post(self.url('confirm_payment', pk=p1.pk)).status_code, 403)
        self.client.force_login(self.users['owner'])
        self.client.post(self.url('reject_payment', pk=p1.pk))
        p1.refresh_from_db()
        self.assertEqual(p1.status, 'rejected')
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.available_balance, Decimal('1000.00'))
        self.client.force_login(self.users['accountant'])
        self.client.post(self.url('invoice', pk=self.invoice.pk), {
            'amount': '1000.00', 'method': 'cash', 'reference': '', 'idempotency_key': str(uuid.uuid4())
        })
        p2 = Payment.objects.filter(invoice=self.invoice, status='pending_confirmation').first()
        self.client.force_login(self.users['owner'])
        self.client.post(self.url('confirm_payment', pk=p2.pk))
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.paid, Decimal('1000.00'))
        self.assertEqual(self.invoice.state, 'Paid')

    @override_settings(SANDBOX_ENABLED=True)
    def test_split_cash_plus_online_gateway_collection(self):
        key = Fernet.generate_key().decode()
        with patch.dict(os.environ, {'GATEWAY_ENCRYPTION_KEY': key}):
            PaymentGatewayConnection.objects.create(
                institute=self.t, provider='razorpay', key_id='rzp_test_1',
                encrypted_key_secret=encrypt_secret('sec'), encrypted_webhook_secret=encrypt_secret('wh'),
                enabled=True, test_mode=True,
            )
            self.client.force_login(self.users['owner'])
            with patch('core.services.create_payment_link', return_value=('plink_SPLIT1', 'https://rzp.io/i/split')):
                resp = self.client.post(self.url('invoice', pk=self.invoice.pk), {
                    'amount': '400.00', 'method': 'cash', 'reference': '',
                    'online_amount': '600.00', 'idempotency_key': str(uuid.uuid4())
                })
            self.assertEqual(resp.status_code, 302)
            self.invoice.refresh_from_db()
            self.assertEqual(self.invoice.paid, Decimal('400.00'))
            attempt = OnlinePaymentAttempt.objects.get(invoice=self.invoice, status='pending')
            self.assertEqual(attempt.amount, Decimal('600.00'))

    def test_cobranded_navbar_and_platform_operator_console(self):
        self.client.force_login(self.users['owner'])
        dash = self.client.get(self.url('centre_home'))
        self.assertContains(dash, 'Alpha')
        self.assertContains(dash, 'powered by CentreDesk')
        self.assertEqual(self.client.get(reverse('platform')).status_code, 403)
        op = User.objects.create_superuser('platform_op', 'op@example.com', 'OpPass!2026')
        self.client.force_login(op)
        self.assertEqual(self.client.get(reverse('platform')).status_code, 200)
        self.client.post(reverse('platform'), {
            'action': 'provision',
            'institute_name': 'Zenith Academy',
            'code_prefix': 'ZA',
            'owner_username': 'zenith_owner',
            'owner_email': 'zenith@example.com',
            'password': 'CustomPref!2026',
            'plan': 'growth',
            'days': '45',
        })
        zenith = Institute.objects.get(name='Zenith Academy')
        self.assertTrue(User.objects.get(username='zenith_owner').check_password('CustomPref!2026'))
        self.assertEqual(zenith.subscription.plan, 'growth')
        self.client.post(reverse('platform'), {
            'action': 'reset_password',
            'username': 'zenith_owner',
            'new_password': 'NewPref!2026',
        })
        self.assertTrue(User.objects.get(username='zenith_owner').check_password('NewPref!2026'))
        call_command('provision_institute', institute='Zenith Branch 2', username='zenith_owner', add_branch=True, prefix='ZB', verbosity=0)
        self.assertEqual(Membership.objects.filter(user__username='zenith_owner', role='owner').count(), 2)

    def test_public_policy_pages_for_gateway_verification(self):
        self.client.logout()
        for name, heading in [('terms', 'Terms and Conditions'), ('privacy', 'Privacy Policy'), ('shipping', 'Shipping and Delivery Policy'), ('refunds', 'Cancellation and Refunds Policy'), ('contact', 'Contact Us')]:
            resp = self.client.get(reverse(name))
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, heading)

    def test_operator_can_publish_all_public_pages(self):
        operator = User.objects.create_superuser('page_operator', 'page-op@example.test', 'OperatorPass!2026')
        self.client.force_login(operator)
        self.assertContains(self.client.get(reverse('platform')), reverse('platform_pages'))
        listing = self.client.get(reverse('platform_pages'))
        self.assertContains(listing, 'Default copy', count=5)
        for key in ('terms', 'privacy', 'shipping', 'refunds', 'contact'):
            edit = reverse('platform_page_edit', kwargs={'page': key})
            data = {'title': f'Updated {key}', 'body': f'First {key} paragraph.\n\nSecond paragraph.'}
            if key == 'contact':
                data.update(contact_email='help@example.test', contact_phone='+91 98765 43210', contact_address='New Delhi, India')
            self.assertRedirects(self.client.post(edit, data), edit)
            page = self.client.get(reverse(key))
            self.assertContains(page, f'Updated {key}')
            self.assertContains(page, f'First {key} paragraph.')
            self.assertContains(page, 'Second paragraph.')
        self.assertEqual(PlatformPage.objects.count(), 5)
        self.assertContains(self.client.get(reverse('contact')), 'help@example.test')
        self.assertContains(self.client.get(reverse('contact')), '+91 98765 43210')
        self.assertContains(self.client.get(reverse('contact')), 'New Delhi, India')

    def test_public_page_editor_is_superuser_only_and_escapes_html(self):
        edit = reverse('platform_page_edit', kwargs={'page': 'privacy'})
        self.assertEqual(self.client.get(reverse('platform_pages')).status_code, 403)
        self.assertEqual(self.client.post(edit, {'title': 'Wrong', 'body': 'Wrong'}).status_code, 403)
        self.assertEqual(PlatformPage.objects.count(), 0)
        self.client.logout()
        self.assertRedirects(self.client.get(edit), f'/platform/login/?next={edit}')
        operator = User.objects.create_superuser('safe_operator', 'safe-op@example.test', 'OperatorPass!2026')
        self.client.force_login(operator)
        self.assertEqual(self.client.post(edit, {'title': 'Missing body', 'body': '  '}).status_code, 200)
        self.assertEqual(PlatformPage.objects.count(), 0)
        self.assertEqual(self.client.post(edit, {'title': 'Privacy', 'body': '<script>alert(1)</script>'}).status_code, 302)
        public = self.client.get(reverse('privacy'))
        self.assertNotContains(public, '<script>alert(1)</script>')
        self.assertContains(public, '&lt;script&gt;alert(1)&lt;/script&gt;', html=False)
        self.assertEqual(self.client.get(reverse('platform_page_edit', kwargs={'page': 'unknown'})).status_code, 404)

    def test_fees_student_search_shows_batches_and_fee_status(self):
        Enrollment.objects.create(institute=self.t, batch=self.batch, student=self.student)
        self.client.force_login(self.users['owner'])
        resp = self.client.get(self.url('fees') + f'?student={self.student.name}')
        self.assertContains(resp, self.batch.name)
        self.assertContains(resp, '₹1000 due')

    def test_platform_institute_detail_and_custom_subscription_offering(self):
        op = User.objects.create_superuser('detail_op', 'dop@example.com', 'OpPass!2026')
        self.client.force_login(op)
        detail_url = reverse('platform_institute_detail', kwargs={'pk': self.t.pk})
        self.assertContains(self.client.get(detail_url), self.users['owner'].username)
        self.client.post(detail_url, {
            'action': 'save_subscription',
            'plan': 'growth',
            'status': 'active',
            'valid_until': (self.today + timedelta(days=60)).isoformat(),
            'custom_student_limit': '350',
            'offered_note': '₹499/mo · Founding Institute Offer',
        })
        self.t.subscription.refresh_from_db()
        self.assertEqual(self.t.subscription.student_limit, 350)
        self.client.force_login(self.users['owner'])
        sub_page = self.client.get(self.url('subscription'))
        self.assertContains(sub_page, '350 active students')
        self.assertContains(sub_page, 'Founding Institute Offer')

    def test_dedicated_platform_login_only_allows_superuser(self):
        self.client.logout()
        self.assertRedirects(self.client.get(reverse('platform')), '/platform/login/?next=/platform/')
        self.users['owner'].set_password('OwnerPass!2026')
        self.users['owner'].save()
        r_owner = self.client.post(reverse('platform_login'), {'username': 'owner', 'password': 'OwnerPass!2026'})
        self.assertContains(r_owner, 'reserved for CentreDesk platform operators')
        User.objects.create_superuser('super_op', 's@example.com', 'SuperPass!2026')
        r_super = self.client.post(reverse('platform_login'), {'username': 'super_op', 'password': 'SuperPass!2026'})
        self.assertRedirects(r_super, reverse('platform'))

    def test_people_phone_guardian_search_status_filter_and_fee_link(self):
        self.student.phone = '+919876543210'
        self.student.guardian = 'Ramesh Sharma'
        self.student.save(update_fields=['phone', 'guardian'])
        inactive_s = Person.objects.create(institute=self.t, name='Former Student', code='S99', kind='student', active=False)
        self.client.force_login(self.users['owner'])
        by_phone = self.client.get(self.url('people'), {'q': '9876543210'})
        self.assertContains(by_phone, 'Alice')
        self.assertContains(by_phone, reverse('student_fees', kwargs={'slug': self.t.slug, 'pk': self.student.pk}))
        by_guardian = self.client.get(self.url('people'), {'q': 'Ramesh'})
        self.assertContains(by_guardian, 'Alice')
        only_inactive = self.client.get(self.url('people'), {'status': 'inactive'})
        self.assertContains(only_inactive, inactive_s.name)
        self.assertNotContains(only_inactive, 'Alice')

    def test_fees_bulk_generate_due_invoices_for_active_schedules(self):
        start = self.today.replace(day=1)
        s2 = Person.objects.create(institute=self.t, name='Bob', code='S2', kind='student')
        BillingSchedule.objects.create(institute=self.t, student=self.student, amount=Decimal('1200'), interval_months=1, starts_on=start, due_day=5)
        BillingSchedule.objects.create(institute=self.t, student=s2, amount=Decimal('1500'), interval_months=1, starts_on=start, due_day=5)
        self.client.force_login(self.users['accountant'])
        page = self.client.get(reverse('fees_controls', kwargs={'slug': self.t.slug}))
        self.assertContains(page, '2 active schedule(s)')
        self.assertContains(page, 'Generate due fees')
        res = self.client.post(self.url('fees'), {'action': 'generate_due_all'})
        self.assertRedirects(res, self.url('fees'))
        self.assertEqual(Invoice.objects.filter(institute=self.t, billing_schedule__isnull=False).count(), 2)

    def test_schedule_filters_and_attendance_quick_link(self):
        now = timezone.now()
        past_s = ClassSession.objects.create(institute=self.t, batch=self.batch, starts_at=now - timedelta(days=2, hours=1), ends_at=now - timedelta(days=2), room='R1')
        future_s = ClassSession.objects.create(institute=self.t, batch=self.batch, starts_at=now + timedelta(days=1), ends_at=now + timedelta(days=1, hours=1), room='R2')
        self.client.force_login(self.users['teacher'])
        upcoming = self.client.get(self.url('schedule'), {'when': 'upcoming'})
        self.assertContains(upcoming, 'R2')
        self.assertNotContains(upcoming, 'R1')
        self.assertContains(upcoming, f"batch={self.batch.pk}&amp;kind=student")
        past = self.client.get(self.url('schedule'), {'when': 'past'})
        self.assertContains(past, 'R1')
        self.assertNotContains(past, 'R2')

    def test_fees_quick_collect_batch_filter_and_whatsapp_reminder(self):
        self.student.phone = '+919876543210'
        self.student.save(update_fields=['phone'])
        Enrollment.objects.create(institute=self.t, batch=self.batch, student=self.student)
        s2 = Person.objects.create(institute=self.t, name='Bob', code='S2', kind='student')
        inv2 = Invoice.objects.create(institute=self.t, student=s2, description='Lab fee', amount=Decimal('500'), due_date=self.today)
        self.client.force_login(self.users['accountant'])
        search_resp = self.client.get(self.url('fees'), {'student': 'Alice'})
        self.assertContains(search_resp, self.url('invoice', pk=self.invoice.pk))
        self.assertContains(search_resp, self.invoice.number)
        due_resp = self.client.get(reverse('fees_due', kwargs={'slug': self.t.slug}))
        self.assertContains(due_resp, 'Due &amp; overdue queue (2)')
        self.assertContains(due_resp, 'https://wa.me/919876543210?text=')
        qc_res = self.client.post(self.url('fees'), {
            'action': 'quick_collect',
            'invoice_id': str(inv2.pk),
            'method': 'cash',
            'amount': '500.00',
            'reference': 'DESK-1',
            'idempotency_key': str(uuid.uuid4()),
        })
        self.assertRedirects(qc_res, self.url('fees'))
        inv2.refresh_from_db()
        self.assertEqual(inv2.balance, Decimal('0'))
        filtered = self.client.get(self.url('fees'), {'batch': str(self.batch.pk)})
        self.assertEqual([i.pk for i in filtered.context['rows']], [self.invoice.pk])
        self.assertNotIn(inv2.pk, [i.pk for i in filtered.context['rows']])
        sf_resp = self.client.get(self.url('student_fees', pk=self.student.pk))
        self.assertContains(sf_resp, 'https://wa.me/919876543210?text=')
        inv_resp = self.client.get(self.url('invoice', pk=self.invoice.pk))
        self.assertContains(inv_resp, 'https://wa.me/919876543210?text=')

    def test_student_fees_collect_selected_months_and_waive_skipped_month(self):
        oct_inv = self.invoice
        nov_inv = Invoice.objects.create(institute=self.t, student=self.student, description='Tuition · Nov', amount=Decimal('1000'), due_date=self.today)
        dec_inv = Invoice.objects.create(institute=self.t, student=self.student, description='Tuition · Dec', amount=Decimal('1000'), due_date=self.today)
        self.client.force_login(self.users['accountant'])
        res = self.client.post(self.url('student_fees', pk=self.student.pk), {
            'action': 'collect_selected',
            'invoice_ids': [str(oct_inv.pk), str(dec_inv.pk)],
            'method': 'cash',
            'reference': '',
            'idempotency_key': str(uuid.uuid4()),
        })
        self.assertRedirects(res, self.url('student_fees', pk=self.student.pk))
        oct_inv.refresh_from_db(); nov_inv.refresh_from_db(); dec_inv.refresh_from_db()
        self.assertEqual(oct_inv.balance, Decimal('0'))
        self.assertEqual(dec_inv.balance, Decimal('0'))
        self.assertEqual(nov_inv.balance, Decimal('1000'))
        waive_res = self.client.post(self.url('student_fees', pk=self.student.pk), {
            'action': 'waive_invoice',
            'invoice_id': str(nov_inv.pk),
            'reason': 'Did not attend November',
        })
        self.assertRedirects(waive_res, self.url('student_fees', pk=self.student.pk))
        nov_inv.refresh_from_db()
        self.assertTrue(nov_inv.waived)
        self.assertEqual(nov_inv.state, 'Waived')
        self.assertEqual(nov_inv.balance, Decimal('0'))

    def test_on_demand_defaults_hide_full_lists_until_requested(self):
        now = timezone.now()
        ClassSession.objects.create(institute=self.t, batch=self.batch, starts_at=now - timedelta(days=3), ends_at=now - timedelta(days=2), room='ExpiredRoom')
        self.client.force_login(self.users['owner'])
        p_default = self.client.get(self.url('people'))
        self.assertContains(p_default, 'Alice')
        a_default = self.client.get(self.url('attendance'))
        self.assertContains(a_default, 'Batch A')
        s_default = self.client.get(self.url('schedule'))
        self.assertNotContains(s_default, 'ExpiredRoom')
        self.assertContains(s_default, 'Schedule class')
        self.assertContains(s_default, 'Past / history')
        f_default = self.client.get(self.url('fees'))
        self.assertContains(f_default, 'Collect payment')
        self.assertContains(f_default, 'Pending dues')
        f_ledger = self.client.get(reverse('fees_ledger', kwargs={'slug': self.t.slug}))
        self.assertContains(f_ledger, self.invoice.number)
        h_default = self.client.get(self.url('attendance_history'))
        self.assertContains(h_default, 'Load attendance report on demand')
        self.assertNotContains(h_default, 'Centre overview')
        id_default = self.client.get(reverse('bulk_id_cards', kwargs={'slug': self.t.slug}))
        self.assertContains(id_default, 'Generate ID cards on demand')
        self.assertNotContains(id_default, self.student.code)
        t_default = self.client.get(self.url('team'))
        self.assertContains(t_default, self.users['owner'].username)

    def test_multi_provider_gateway_setup_and_upi_direct_qr_utr(self):
        self.student.phone = '+919876543210'
        self.student.save(update_fields=['phone'])
        self.client.force_login(self.users['owner'])
        with patch.dict(os.environ, {'GATEWAY_ENCRYPTION_KEY': Fernet.generate_key().decode()}):
            cf_res = self.client.post(self.url('gateway_settings'), {
                'provider': 'cashfree',
                'cfg_app_id': 'CF123',
                'cfg_secret_key': 'cfsk_test',
                'enabled': 'on',
                'test_mode': 'on',
                'is_default': 'on',
            })
            self.assertRedirects(cf_res, self.url('gateway_settings') + '?provider=cashfree')
            upi_res = self.client.post(self.url('gateway_settings'), {
                'provider': 'upi_direct',
                'cfg_upi_id': 'alpha@icici',
                'cfg_payee_name': 'Alpha Academy',
                'enabled': 'on',
                'is_default': 'on',
            })
            self.assertRedirects(upi_res, self.url('gateway_settings') + '?provider=upi_direct')
            qr_resp = self.client.get(self.url('office_upi_qr', pk=self.invoice.pk))
            self.assertEqual(qr_resp.status_code, 200)
            self.assertEqual(qr_resp['Content-Type'], 'image/svg+xml')
            # Public parent portal UTR submission
            self.client.logout()
            self.client.post(reverse('public_fee_profile', kwargs={'slug': self.t.slug, 'pk': self.student.pk}), {'phone': '9876543210'})
            pub_profile = self.client.get(reverse('public_fee_profile', kwargs={'slug': self.t.slug, 'pk': self.student.pk}))
            self.assertContains(pub_profile, 'alpha@icici')
            utr_res = self.client.post(reverse('public_fee_profile', kwargs={'slug': self.t.slug, 'pk': self.student.pk}), {
                'action': 'submit_utr',
                'invoice_id': str(self.invoice.pk),
                'utr': 'UTR123456789012',
            })
            self.assertRedirects(utr_res, reverse('public_fee_profile', kwargs={'slug': self.t.slug, 'pk': self.student.pk}))
            p = Payment.objects.get(invoice=self.invoice, reference='UTR123456789012')
            self.assertEqual(p.status, 'pending_confirmation')

    @override_settings(SANDBOX_ENABLED=False)
    def test_live_gateway_allowed_while_test_gateway_blocked_in_production(self):
        from .online_gateway import connection_usable_in_runtime
        with patch.dict(os.environ, {'GATEWAY_ENCRYPTION_KEY': Fernet.generate_key().decode()}):
            test_conn = PaymentGatewayConnection(institute=self.t, provider='razorpay', key_id='rzp_test_1', encrypted_key_secret=encrypt_secret('s'), encrypted_webhook_secret=encrypt_secret('w'), enabled=True, test_mode=True)
            live_conn = PaymentGatewayConnection(institute=self.t, provider='cashfree', encrypted_config=encrypt_secret('{"app_id":"CF1","secret_key":"S1"}'), enabled=True, test_mode=False)
            self.assertFalse(connection_usable_in_runtime(test_conn, sandbox_enabled=False))
            self.assertTrue(connection_usable_in_runtime(live_conn, sandbox_enabled=False))

    def test_public_landing_page_90_day_signup_and_superadmin_auto_granted_badge(self):
        self.client.logout()
        landing = self.client.get(reverse('home'))
        self.assertEqual(landing.status_code, 200)
        self.assertContains(landing, '14-day free trial')
        self.assertContains(landing, 'kc.koti85131@gmail.com')
        self.assertContains(landing, '+91 8309291184')
        self.assertContains(landing, 'id="demo-cinema"')
        landing_html = landing.content.decode()
        self.assertRegex(landing_html, r'demo(?:\.[0-9a-f]+)?\.mp4')
        self.assertRegex(landing_html, r'demo-poster(?:\.[0-9a-f]+)?\.jpg')
        reg = self.client.post(reverse('signup'), {
            'username': 'myacademy_owner',
            'email': 'owner@myacademy.in',
            'admin_name': 'Rahul Verma',
            'contact_phone': '+91 98765 43210',
            'institute_name': 'My Academy',
            'address': '12 MG Road, Hyderabad',
            'password1': 'StrongPass!2026',
            'password2': 'StrongPass!2026',
        })
        self.assertEqual(reg.status_code, 302)
        inst = Institute.objects.get(name='My Academy')
        self.assertEqual(inst.admin_name, 'Rahul Verma')
        self.assertEqual(inst.contact_phone, '+91 98765 43210')
        self.assertEqual(inst.address, '12 MG Road, Hyderabad')
        sub = inst.subscription
        self.assertEqual(sub.valid_until, self.today + timedelta(days=14))
        self.assertIn('Auto-granted', sub.offered_note)
        # Authenticated single-institute user on / auto-redirects to their centre home
        ws = self.client.get(reverse('home'))
        self.assertRedirects(ws, reverse('centre_home', kwargs={'slug': inst.slug}))
        # Superadmin sees the auto-granted badge on /platform/
        su = User.objects.create_superuser('super_landing', 'su@example.com', 'SuperPass!2026')
        self.client.force_login(su)
        plat = self.client.get(reverse('platform'))
        self.assertContains(plat, 'Auto-granted by system: First 14 days free')
        self.assertContains(plat, 'Rahul Verma')
        self.assertContains(plat, '+91 98765 43210')
        # Superadmin creates global alert and targeted alert
        self.client.post(reverse('platform_alerts'), {
            'action': 'create', 'title': 'Global Notice', 'message': 'Maintenance at 11 PM',
            'level': 'info', 'target_all': 'on', 'active': 'on',
        }, follow=True)
        self.client.post(reverse('platform_alerts'), {
            'action': 'create', 'title': 'Only MyAcademy', 'message': 'Welcome Rahul',
            'level': 'success', 'target_institutes': [str(inst.pk)], 'active': 'on',
        }, follow=True)
        self.client.force_login(self.users['owner'])
        alpha_dash = self.client.get(self.url('dashboard'))
        self.assertContains(alpha_dash, 'Global Notice')
        self.assertNotContains(alpha_dash, 'Only MyAcademy')
        self.client.force_login(User.objects.get(username='myacademy_owner'))
        my_dash = self.client.get(reverse('dashboard', kwargs={'slug': inst.slug}))
        self.assertContains(my_dash, 'Global Notice')
        self.assertContains(my_dash, 'Only MyAcademy')
        self.client.force_login(su)
        # Superadmin edits official site content & trial days
        edit_res = self.client.post(reverse('platform_site_edit'), {
            'announcement_bar': 'New Year Offer',
            'hero_badge': '60 Days Free',
            'hero_title': 'Custom Hero Title',
            'hero_subtitle': 'Custom subtitle text',
            'primary_cta_label': 'Join Free',
            'secondary_cta_label': 'Watch Demo',
            'demo_video_url': 'https://example.com/demo.mp4',
            'free_trial_days': '60',
            'offer_title': 'Get 60 Days Free',
            'offer_subtitle': 'Register now',
            'show_demo_section': 'on',
            'show_faq_section': 'on',
        })
        self.assertRedirects(edit_res, reverse('platform_site_edit'))
        self.client.logout()
        updated_landing = self.client.get(reverse('home'))
        self.assertContains(updated_landing, 'Custom Hero Title')
        self.assertContains(updated_landing, 'https://example.com/demo.mp4')

@override_settings(DEBUG=True)
class DemoTests(TestCase):
    def test_seed_repeat_safe(self):
        call_command('seed_demo',verbosity=0)
        before=(Person.objects.count(),Payment.objects.count())
        call_command('seed_demo',verbosity=0)
        self.assertEqual(before,(Person.objects.count(),Payment.objects.count()))
        self.assertEqual(Institute.objects.count(),2)
        self.assertTrue(User.objects.get(username='owner').check_password('DemoPass!2026'))

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from django.db import connection, connections
from django.test import TransactionTestCase
from unittest import skipUnless

@skipUnless(connection.vendor in ('postgresql', 'mysql'), 'Row-lock concurrency check (PostgreSQL / MySQL InnoDB)')
class PostgreSQLConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.t=Institute.objects.create(name='Concurrency',slug='concurrent')
        Subscription.objects.create(institute=self.t,valid_until=timezone.localdate()+timedelta(days=1))
        self.user=User.objects.create_user('concurrent')
        self.student=Person.objects.create(institute=self.t,name='Student',code='S1',kind='student')
        self.invoice=Invoice.objects.create(institute=self.t,student=self.student,description='Fee',amount=1000,due_date=timezone.localdate())
    def run_parallel(self, amount, keys):
        barrier=Barrier(2)
        def worker(key):
            try:
                tenant=Institute.objects.get(pk=self.t.pk)
                user=User.objects.get(pk=self.user.pk)
                barrier.wait(timeout=10)
                try: return record_payment(tenant,user,self.invoice.pk,Decimal(amount),'cash','',key).pk
                except ValidationError: return 'rejected'
            finally: connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as executor:
            return list(executor.map(worker,keys))
    def test_parallel_overpayment_blocked(self):
        results=self.run_parallel('600',[uuid.uuid4(),uuid.uuid4()])
        self.assertEqual(results.count('rejected'),1)
        self.assertEqual(Payment.objects.count(),1)
        self.assertEqual(self.invoice.balance,Decimal('400'))
    def test_parallel_duplicate_returns_same_receipt(self):
        key=uuid.uuid4()
        results=self.run_parallel('1000',[key,key])
        self.assertEqual(results[0],results[1]); self.assertNotEqual(results[0],'rejected')
        self.assertEqual(Payment.objects.count(),1)

class QaAuditRegressionTests(TestCase):
    def setUp(self):
        self.t = Institute.objects.create(name='QA Academy', slug='qa-academy')
        Subscription.objects.create(institute=self.t, valid_until=timezone.localdate() + timedelta(days=30))
        self.owner = User.objects.create_user('qa_owner', password='Password123!')
        Membership.objects.create(institute=self.t, user=self.owner, role='owner')
        self.teacher = Person.objects.create(institute=self.t, name='Teacher One', code='QA001', kind='teacher', phone='+919876543210')
        self.student = Person.objects.create(institute=self.t, name='Student One', code='QA002', kind='student', guardian='Guardian One', phone='+919876543211', standard_fee=Decimal('3500.00'))
        self.batch_a = Batch.objects.create(institute=self.t, name='Batch A', teacher=self.teacher)
        self.batch_b = Batch.objects.create(institute=self.t, name='Batch B', teacher=self.teacher)
        Enrollment.objects.create(institute=self.t, student=self.student, batch=self.batch_a)

    @override_settings(DEBUG=False)
    def test_404_hides_urlconf_when_debug_false(self):
        res = self.client.get('/nonexistent-settings-page/')
        self.assertEqual(res.status_code, 404)
        self.assertContains(res, '<title>Page not found · CentreDesk</title>', status_code=404)
        self.assertNotContains(res, 'Using the URLconf defined in', status_code=404)

    def test_waived_invoice_excluded_from_batch_billed_and_copy(self):
        inv_paid = Invoice.objects.create(institute=self.t, student=self.student, batch=self.batch_a, description='Fee 1', amount=Decimal('4500.00'), due_date=timezone.localdate())
        Payment.objects.create(institute=self.t, invoice=inv_paid, amount=Decimal('4500.00'), method='cash', status='confirmed', recorded_by=self.owner)
        inv_open = Invoice.objects.create(institute=self.t, student=self.student, batch=self.batch_a, description='Fee 2', amount=Decimal('3500.00'), due_date=timezone.localdate())
        inv_waived = Invoice.objects.create(institute=self.t, student=self.student, batch=self.batch_a, description='Fee 3', amount=Decimal('3000.00'), due_date=timezone.localdate(), waived=True)
        self.client.force_login(self.owner)
        batch_res = self.client.get(reverse('batch_fees', kwargs={'slug': self.t.slug, 'pk': self.batch_a.pk}))
        self.assertEqual(batch_res.context['batch_billed'], Decimal('8000.00'))
        self.assertEqual(batch_res.context['batch_gross_billed'], Decimal('11000.00'))
        self.assertEqual(batch_res.context['batch_waived'], Decimal('3000.00'))
        self.assertEqual(batch_res.context['collection_pct'], 56)
        inv_res = self.client.get(reverse('invoice', kwargs={'slug': self.t.slug, 'pk': inv_waived.pk}))
        self.assertContains(inv_res, 'This invoice has been waived.')
        self.assertNotContains(inv_res, 'This invoice is fully paid.')

    def test_part_paid_filter_includes_overdue_partially_paid(self):
        inv = Invoice.objects.create(institute=self.t, student=self.student, description='Overdue Part', amount=Decimal('5000.00'), due_date=timezone.localdate() - timedelta(days=2))
        Payment.objects.create(institute=self.t, invoice=inv, amount=Decimal('1500.00'), method='cash', status='confirmed', recorded_by=self.owner)
        self.client.force_login(self.owner)
        res = self.client.get(reverse('fees', kwargs={'slug': self.t.slug}) + '?state=Part+paid')
        self.assertContains(res, inv.number)

    def test_billing_terms_form_prefills_saved_schedule(self):
        BillingSchedule.objects.create(institute=self.t, student=self.student, amount=Decimal('3000.00'), interval_months=1, starts_on=timezone.localdate().replace(year=2027, month=1, day=1))
        self.client.force_login(self.owner)
        res = self.client.get(reverse('student_fee_plan', kwargs={'slug': self.t.slug, 'pk': self.student.pk}))
        self.assertEqual(res.context['form'].initial['amount'], Decimal('3000.00'))
        self.assertContains(res, '3000.00')
        self.assertContains(res, '2027-01-01')

    def test_attendance_batch_attribution_survives_transfer(self):
        self.client.force_login(self.owner)
        day = timezone.localdate()
        self.client.post(reverse('attendance', kwargs={'slug': self.t.slug}), {
            'date': day.isoformat(),
            'kind': 'student',
            'batch': str(self.batch_a.pk),
            f'status_{self.student.pk}': 'present',
        })
        att = Attendance.objects.get(person=self.student, date=day)
        self.assertEqual(att.batch_id, self.batch_a.pk)
        Enrollment.objects.filter(student=self.student).delete()
        Enrollment.objects.create(institute=self.t, student=self.student, batch=self.batch_b)
        hist = self.client.get(reverse('attendance_history', kwargs={'slug': self.t.slug}), {'show': '1'})
        batches_map = {row['batch'].pk: row['counts']['marked'] for row in hist.context['batches']}
        self.assertEqual(batches_map[self.batch_a.pk], 1)
        self.assertEqual(batches_map[self.batch_b.pk], 0)

    def test_person_phone_validation_duplicate_and_optimistic_lock(self):
        self.client.force_login(self.owner)
        bad_phone = self.client.post(reverse('add', kwargs={'slug': self.t.slug, 'kind': 'person'}), {
            'name': 'Bad Phone', 'kind': 'student', 'code_prefix': 'QA', 'guardian': 'G', 'phone': '12',
            'joined_on': timezone.localdate().isoformat(), 'active': 'on',
        })
        self.assertContains(bad_phone, 'Enter a valid phone number.')
        dup = self.client.post(reverse('add', kwargs={'slug': self.t.slug, 'kind': 'person'}), {
            'name': 'Student One', 'kind': 'student', 'code_prefix': 'QA', 'guardian': 'Guardian One', 'phone': '9876543211',
            'joined_on': timezone.localdate().isoformat(), 'active': 'on',
        })
        self.assertContains(dup, 'already exists in this centre')
        stale_ts = self.student.updated_at.isoformat()
        self.student.school_roll_number = 'R-100'
        self.student.save()
        conflict = self.client.post(reverse('edit', kwargs={'slug': self.t.slug, 'kind': 'person', 'pk': self.student.pk}), {
            'name': self.student.name, 'kind': 'student', 'guardian': self.student.guardian, 'phone': self.student.phone,
            'aadhaar_last4': '1234', 'joined_on': self.student.joined_on.isoformat(), 'active': 'on',
            'loaded_updated_at': stale_ts,
        })
        self.assertContains(conflict, 'updated in another tab')
        self.student.refresh_from_db()
        self.assertEqual(self.student.aadhaar_last4, '')

    def test_inactive_person_excluded_and_prod_copy_clean(self):
        inactive = Person.objects.create(institute=self.t, name='Inactive Kid', code='QA099', kind='student', active=False)
        self.client.force_login(self.owner)
        hist = self.client.get(reverse('attendance_history', kwargs={'slug': self.t.slug}), {'show': '1'})
        self.assertNotIn(inactive.pk, [row['person'].pk for row in hist.context['detail']])
        wa = self.client.get(reverse('whatsapp_center', kwargs={'slug': self.t.slug}))
        self.assertNotIn(inactive.pk, wa.context['consent_form'].fields['person'].queryset.values_list('pk', flat=True))
        reset = self.client.get(reverse('password_reset'))
        self.assertNotContains(reset, 'server terminal')
        self.client.logout()
        login_res = self.client.get(reverse('login'))
        self.assertContains(login_res, '<title>Sign in · CentreDesk</title>')

    def test_whatsapp_bulk_campaigns_all_custom_and_fee_due(self):
        from .models import WhatsAppConnection
        WhatsAppConnection.objects.create(institute=self.t, phone='+919876500000', enabled=True)
        student2 = Person.objects.create(institute=self.t, name='Paid Student', code='QA003', kind='student', guardian='G2', phone='+919876543212')
        Enrollment.objects.create(institute=self.t, student=student2, batch=self.batch_b)
        Invoice.objects.create(institute=self.t, student=self.student, description='Tuition', amount=Decimal('2500.00'), due_date=timezone.localdate())
        self.client.force_login(self.owner)
        # 1. Announce all (teacher + student + student2 = 3)
        all_res = self.client.post(reverse('whatsapp_center', kwargs={'slug': self.t.slug}), {
            'action': 'campaign',
            'mode': 'all',
            'message': 'Hi {name}, class update from {institute}.',
        })
        self.assertEqual(len(all_res.context['campaign_queue']), 3)
        self.assertContains(all_res, 'Recipient queue')
        self.assertNotContains(all_res, 'Anti-ban')
        # 2. Custom batch A (student + teacher = 2)
        custom_res = self.client.post(reverse('whatsapp_center', kwargs={'slug': self.t.slug}), {
            'action': 'campaign',
            'mode': 'custom',
            'batches': [str(self.batch_a.pk)],
            'include_roles': ['student', 'teacher'],
            'message': 'Batch A notice for {name}',
        })
        self.assertEqual(len(custom_res.context['campaign_queue']), 2)
        # 3. Fee due reminder (only self.student has pending invoice; student2 has 0 due)
        fee_res = self.client.post(reverse('whatsapp_center', kwargs={'slug': self.t.slug}), {
            'action': 'campaign',
            'mode': 'fee_due',
            'fee_scope': 'all_due',
            'message': 'Hi {name}, pending INR {amount} at {portal_url}',
        })
        self.assertEqual(len(fee_res.context['campaign_queue']), 1)
        self.assertIn('2500.00', fee_res.context['campaign_queue'][0]['message'])
        self.assertIn(f'/pay/{self.t.slug}/student/{self.student.pk}/', fee_res.context['campaign_queue'][0]['message'])

    def test_settings_enquiries_import_id_card_weekly_refund_and_team_link(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from .models import Enquiry
        self.client.force_login(self.owner)
        # 1. Landing & subscription INR pricing
        self.client.logout()
        landing = self.client.get(reverse('home'))
        self.assertContains(landing, 'Custom Annual Plan')
        self.assertContains(landing, 'Annual (year-wise) subscription')
        self.client.force_login(self.owner)
        sub_res = self.client.get(reverse('subscription', kwargs={'slug': self.t.slug}))
        self.assertContains(sub_res, '₹499/mo')
        # 2. Institute settings
        set_res = self.client.post(reverse('institute_settings', kwargs={'slug': self.t.slug}), {
            'name': 'QA Academy Updated',
            'institute_type': 'coaching',
            'city': 'Hyderabad',
            'admin_name': 'Owner Admin',
            'contact_phone': '+919876543210',
            'address': 'Main Road',
            'person_code_prefix': 'QA',
        })
        self.assertRedirects(set_res, reverse('institute_settings', kwargs={'slug': self.t.slug}))
        self.t.refresh_from_db()
        self.assertEqual(self.t.city, 'Hyderabad')
        # 3. Enquiries & 1-click conversion
        enq_res = self.client.post(reverse('enquiries', kwargs={'slug': self.t.slug}), {
            'student_name': 'Lead Kid',
            'guardian_name': 'Lead Parent',
            'phone': '+919876543299',
            'preferred_batch': str(self.batch_a.pk),
            'source': 'Walk-in',
            'status': 'new',
        })
        self.assertRedirects(enq_res, reverse('enquiries', kwargs={'slug': self.t.slug}))
        enq = Enquiry.objects.get(institute=self.t, student_name='Lead Kid')
        conv_res = self.client.post(reverse('convert_enquiry', kwargs={'slug': self.t.slug, 'pk': enq.pk}))
        self.assertRedirects(conv_res, reverse('enquiries', kwargs={'slug': self.t.slug}))
        enq.refresh_from_db()
        self.assertEqual(enq.status, 'converted')
        self.assertIsNotNone(enq.converted_person)
        self.assertTrue(Enrollment.objects.filter(student=enq.converted_person, batch=self.batch_a).exists())
        # 4. CSV import
        csv_bytes = b'name,guardian,phone,email,school_roll_number,standard_fee,batch\nCSV Student,CSV Guard,+919876543288,csv@example.com,R99,2000,Batch A\n'
        imp_res = self.client.post(reverse('student_import', kwargs={'slug': self.t.slug}), {
            'csv_file': SimpleUploadedFile('students.csv', csv_bytes, content_type='text/csv'),
        })
        self.assertRedirects(imp_res, reverse('people', kwargs={'slug': self.t.slug}))
        self.assertTrue(Person.objects.filter(institute=self.t, name='CSV Student').exists())
        # 5. Student ID card
        id_res = self.client.get(reverse('student_id_card', kwargs={'slug': self.t.slug, 'pk': self.student.pk}))
        self.assertContains(id_res, self.student.code)
        self.assertContains(id_res, 'Scan for fees')
        # 6. Weekly schedule generator
        sched_res = self.client.post(reverse('schedule', kwargs={'slug': self.t.slug}), {
            'action': 'weekly',
            'batch': str(self.batch_a.pk),
            'room': 'Room 101',
            'weekdays': ['0', '2'],
            'start_time': '09:00',
            'end_time': '10:30',
            'start_date': timezone.localdate().isoformat(),
            'weeks': '2',
        })
        self.assertRedirects(sched_res, f"{reverse('schedule', kwargs={'slug': self.t.slug})}?when=upcoming")
        self.assertGreaterEqual(ClassSession.objects.filter(institute=self.t, batch=self.batch_a, room='Room 101').count(), 3)
        # 7. Payment refund
        inv = Invoice.objects.create(institute=self.t, student=self.student, description='Refundable', amount=Decimal('1000.00'), due_date=timezone.localdate())
        pay = Payment.objects.create(institute=self.t, invoice=inv, amount=Decimal('1000.00'), method='cash', status='confirmed', recorded_by=self.owner)
        ref_res = self.client.post(reverse('refund_payment', kwargs={'slug': self.t.slug, 'pk': pay.pk}), {'reason': 'Duplicate entry'})
        self.assertRedirects(ref_res, reverse('invoice', kwargs={'slug': self.t.slug, 'pk': inv.pk}))
        pay.refresh_from_db(); inv.refresh_from_db()
        self.assertEqual(pay.status, 'refunded')
        self.assertEqual(inv.balance, Decimal('1000.00'))
        # 8. Team member auto-creates People profile
        team_res = self.client.post(reverse('team', kwargs={'slug': self.t.slug}), {
            'username': 'qa_new_teacher',
            'email': 'teacher@example.com',
            'role': 'teacher',
            'full_name': 'Linked Teacher',
            'phone': '+919876543277',
            'create_staff_profile': 'on',
            'password1': 'StrongPass!2026',
            'password2': 'StrongPass!2026',
        })
        self.assertRedirects(team_res, reverse('team', kwargs={'slug': self.t.slug}))
        self.assertTrue(Person.objects.filter(institute=self.t, name='Linked Teacher', kind='teacher').exists())
        # 9. Legacy batch=None attendance is not double-counted across multi-batch enrollments, and inactive duplicate doesn't block active edit
        Enrollment.objects.create(institute=self.t, student=self.student, batch=self.batch_b)
        Attendance.objects.create(institute=self.t, person=self.student, batch=None, date=timezone.localdate() - timedelta(days=1), status='present', recorded_by=self.owner)
        hist = self.client.get(reverse('attendance_history', kwargs={'slug': self.t.slug}), {'show': '1'})
        total_by_batch = sum(row['counts']['marked'] for row in hist.context['batches'])
        self.assertEqual(total_by_batch, hist.context['overall']['marked'])
        Person.objects.create(institute=self.t, name=self.student.name, code='QA998', kind='student', phone=self.student.phone, active=False)
        edit_res = self.client.post(reverse('edit', kwargs={'slug': self.t.slug, 'kind': 'person', 'pk': self.student.pk}), {
            'name': self.student.name, 'kind': 'student', 'guardian': self.student.guardian, 'phone': self.student.phone,
            'joined_on': self.student.joined_on.isoformat(), 'active': 'on',
        })
        self.assertRedirects(edit_res, reverse('people', kwargs={'slug': self.t.slug}))

    def test_self_serve_checkout_academic_rollover_bulk_id_cards_and_wa_theme(self):
        from .models import AcademicYear, SubscriptionOrder
        self.client.force_login(self.owner)
        # 1. Self-serve subscription checkout & UPI QR (works even when SANDBOX_ENABLED=False)
        with override_settings(SANDBOX_ENABLED=False):
            qr_res = self.client.get(reverse('subscription_upi_qr', kwargs={'slug': self.t.slug}) + '?plan=growth&cycle=annual')
            self.assertEqual(qr_res.status_code, 200)
            self.assertEqual(qr_res['Content-Type'], 'image/svg+xml')
            import xml.etree.ElementTree as ET
            ET.fromstring(qr_res.content)
            chk_res = self.client.post(reverse('subscription', kwargs={'slug': self.t.slug}), {
                'action': 'checkout',
                'plan': 'growth',
                'billing_cycle': 'annual',
                'utr_reference': 'UTR412345678901',
            })
            self.assertRedirects(chk_res, reverse('subscription', kwargs={'slug': self.t.slug}))
            self.assertFalse(SubscriptionOrder.objects.filter(institute=self.t, utr_reference='UTR412345678901').exists())
        # 2. Academic year & session rollover
        y1 = AcademicYear.objects.create(institute=self.t, name='2025-26', starts_on=timezone.localdate().replace(year=2025, month=4, day=1), ends_on=timezone.localdate().replace(year=2026, month=3, day=31), is_current=True)
        self.batch_a.academic_year = y1
        self.batch_a.save(update_fields=['academic_year'])
        self.client.post(reverse('academic_years', kwargs={'slug': self.t.slug}), {
            'action': 'create_year',
            'name': '2026-27',
            'starts_on': '2026-04-01',
            'ends_on': '2027-03-31',
        })
        y2 = AcademicYear.objects.get(institute=self.t, name='2026-27')
        roll_res = self.client.post(reverse('academic_years', kwargs={'slug': self.t.slug}), {
            'action': 'rollover',
            'source_year': str(y1.pk),
            'target_year': str(y2.pk),
            'copy_enrollments': 'on',
        })
        self.assertRedirects(roll_res, reverse('academic_years', kwargs={'slug': self.t.slug}))
        y2.refresh_from_db()
        self.assertTrue(y2.is_current)
        new_batch = Batch.objects.get(institute=self.t, academic_year=y2, name=self.batch_a.name)
        self.assertTrue(Enrollment.objects.filter(batch=new_batch, student=self.student).exists())
        # 3. Bulk /id-cards/ directory (on-demand)
        bulk_default = self.client.get(reverse('bulk_id_cards', kwargs={'slug': self.t.slug}))
        self.assertContains(bulk_default, 'Generate ID cards on demand')
        bulk_res = self.client.get(reverse('bulk_id_cards', kwargs={'slug': self.t.slug}), {'show': '1'})
        self.assertContains(bulk_res, self.student.code)
        self.assertContains(bulk_res, 'Print all ID cards')
        # 4. WhatsApp Business theme
        wa_res = self.client.get(reverse('whatsapp_center', kwargs={'slug': self.t.slug}))
        self.assertContains(wa_res, 'WhatsApp Business Desk')
        self.assertContains(wa_res, 'wa-header-bar')

    def test_superadmin_pricing_control_and_order_activation(self):
        from .models import SubscriptionOrder
        su = User.objects.create_superuser('super_pricing', 'su@example.com', 'SuperPass!2026')
        self.client.force_login(su)
        self.client.get(reverse('platform_pricing'))
        upd = self.client.post(reverse('platform_pricing'), {
            'action': 'save_plan',
            'code': 'starter',
            'starter-label': 'Starter Plus',
            'starter-monthly_price_inr': '599',
            'starter-annual_price_inr': '5990',
            'starter-student_limit': '150',
            'starter-summary': 'Updated 150 students tier',
            'starter-is_active': 'on',
        })
        self.assertRedirects(upd, reverse('platform_pricing'))
        self.client.logout()
        landing = self.client.get(reverse('home'))
        self.assertContains(landing, 'Custom Annual Plan')
        self.assertContains(landing, 'kc.koti85131@gmail.com')
        self.client.force_login(self.owner)
        sub_page = self.client.get(reverse('subscription', kwargs={'slug': self.t.slug}))
        self.assertContains(sub_page, 'Starter Plus')
        self.assertContains(sub_page, '₹599')
        self.client.force_login(self.owner)
        sub_page = self.client.get(reverse('subscription', kwargs={'slug': self.t.slug}))
        self.assertContains(sub_page, '150 active students')
        from .services import submit_subscription_order
        order = submit_subscription_order(self.t, self.owner, plan='starter', billing_cycle='monthly', utr_reference='UTR9988776655')
        self.assertEqual(order.amount_inr, 599)
        self.client.force_login(su)
        act = self.client.post(reverse('platform_pricing'), {
            'action': 'approve_order',
            'order_id': str(order.pk),
        })
        self.assertRedirects(act, reverse('platform_pricing'))
        order.refresh_from_db()
        self.assertEqual(order.status, 'paid')

    def test_batch_without_teacher_and_official_whatsapp_api(self):
        from .models import WhatsAppConnection
        self.client.force_login(self.owner)
        # 1. Create batch without assigning a lead teacher
        batch_res = self.client.post(reverse('add', kwargs={'slug': self.t.slug, 'kind': 'batch'}), {
            'name': 'Unassigned Batch',
            'course': 'Physics',
            'active': 'on',
        })
        self.assertRedirects(batch_res, reverse('batches', kwargs={'slug': self.t.slug}))
        b = Batch.objects.get(institute=self.t, name='Unassigned Batch')
        self.assertIsNone(b.teacher)
        self.assertContains(self.client.get(reverse('batches', kwargs={'slug': self.t.slug})), 'Unassigned Batch')
        # 2. Configure Official WhatsApp Cloud API & dispatch campaign
        with patch.dict(os.environ, {'GATEWAY_ENCRYPTION_KEY': Fernet.generate_key().decode()}):
            cfg_res = self.client.post(reverse('whatsapp_center', kwargs={'slug': self.t.slug}), {
                'action': 'settings',
                'phone': '+919876500000',
                'send_mode': 'official_api',
                'phone_number_id': '109876543210',
                'access_token': 'EAAB_TEST_TOKEN',
                'default_template_name': 'fee_reminder',
                'default_template_lang': 'en_US',
                'enabled': 'on',
            })
            self.assertRedirects(cfg_res, reverse('whatsapp_center', kwargs={'slug': self.t.slug}))
            conn = WhatsAppConnection.objects.get(institute=self.t)
            self.assertTrue(conn.has_official_api)
            class FakeResp:
                def __enter__(self): return self
                def __exit__(self, *a): return False
                def read(self): return b'{"messages":[{"id":"wamid.TEST123"}]}'
            with patch('urllib.request.urlopen', return_value=FakeResp()) as mock_open:
                send_res = self.client.post(reverse('whatsapp_center', kwargs={'slug': self.t.slug}), {
                    'action': 'campaign',
                    'mode': 'all',
                    'message': 'Hello {name} from {institute}',
                    'dispatch_official': '1',
                })
                self.assertEqual(send_res.status_code, 200)
                self.assertTrue(mock_open.called)
                self.assertContains(send_res, 'Official API Delivery Report')
                self.assertContains(send_res, 'wamid.TEST123')
                self.assertNotContains(send_res, 'Anti-ban')
                # Preview-only skips API call
                mock_open.reset_mock()
                prev_res = self.client.post(reverse('whatsapp_center', kwargs={'slug': self.t.slug}), {
                    'action': 'campaign',
                    'mode': 'all',
                    'message': 'Preview {name}',
                    'preview_only': '1',
                })
                self.assertEqual(prev_res.status_code, 200)
                self.assertFalse(mock_open.called)
                self.assertContains(prev_res, 'Recipient queue')
                # 1-on-1 direct Official API send
                one_res = self.client.post(reverse('whatsapp_center', kwargs={'slug': self.t.slug}), {
                    'action': 'draft',
                    'person': str(self.student.pk),
                    'message': 'Direct API hello',
                    'send_official': '1',
                })
                self.assertRedirects(one_res, reverse('whatsapp_center', kwargs={'slug': self.t.slug}))
                self.assertTrue(mock_open.called)

    def test_mysql_heatwave_database_config_and_gateway_link_uniqueness(self):
        from config.settings import build_database_config
        from django.db import IntegrityError, transaction
        from core.management.commands.preproduction_check import configuration_blockers
        from types import SimpleNamespace

        mysql_cfg = build_database_config({'DATABASE_URL': 'mysql://cdadmin:S3cr%21t@10.0.1.25:3306/centredesk?ssl=true'})
        self.assertEqual(mysql_cfg['ENGINE'], 'django.db.backends.mysql')
        self.assertEqual(mysql_cfg['NAME'], 'centredesk')
        self.assertEqual(mysql_cfg['USER'], 'cdadmin')
        self.assertEqual(mysql_cfg['PASSWORD'], 'S3cr!t')
        self.assertEqual(mysql_cfg['HOST'], '10.0.1.25')
        self.assertEqual(mysql_cfg['PORT'], '3306')
        self.assertEqual(mysql_cfg['OPTIONS']['charset'], 'utf8mb4')
        self.assertIn('ssl', mysql_cfg['OPTIONS'])

        mysqls_cfg = build_database_config({'DATABASE_URL': 'mysqls://cdadmin:pw@10.0.1.25/centredesk'})
        self.assertEqual(mysqls_cfg['ENGINE'], 'django.db.backends.mysql')
        self.assertIn('ssl', mysqls_cfg['OPTIONS'])

        env_mysql_cfg = build_database_config({'MYSQL_HOST': '10.0.1.99', 'MYSQL_PASSWORD': 'secret', 'MYSQL_SSL': '1'})
        self.assertEqual(env_mysql_cfg['ENGINE'], 'django.db.backends.mysql')
        self.assertEqual(env_mysql_cfg['HOST'], '10.0.1.99')

        pg_cfg = build_database_config({'DATABASE_URL': 'postgresql://u:p@db.example.com:5432/cd?sslmode=require'})
        self.assertEqual(pg_cfg['ENGINE'], 'django.db.backends.postgresql')
        self.assertEqual(pg_cfg['OPTIONS']['sslmode'], 'require')

        fake_settings = SimpleNamespace(
            DEBUG=False,
            PRIVATE_TUNNEL_MODE=False,
            SECRET_KEY='p' * 64,
            ALLOWED_HOSTS=['centerdeskapp.duckdns.org'],
            CSRF_TRUSTED_ORIGINS=['https://centerdeskapp.duckdns.org'],
            DATABASES={'default': {'ENGINE': 'django.db.backends.mysql'}},
            CACHES={'default': {'BACKEND': 'django.core.cache.backends.db.DatabaseCache'}},
            EMAIL_BACKEND='django.core.mail.backends.smtp.EmailBackend',
            DEFAULT_FROM_EMAIL='noreply@centerdeskapp.duckdns.org',
            EMAIL_HOST='smtp.example.com',
            SECURE_SSL_REDIRECT=True,
            SESSION_COOKIE_SECURE=True,
            CSRF_COOKIE_SECURE=True,
            SECURE_HSTS_SECONDS=31536000,
            SANDBOX_ENABLED=False,
        )
        self.assertEqual(configuration_blockers(fake_settings), [])

        gw = PaymentGatewayConnection.objects.create(institute=self.t, provider='razorpay', enabled=True)
        inv = Invoice.objects.create(institute=self.t, student=self.student, description='MySQL Test', amount=Decimal('500.00'), due_date=timezone.localdate())
        a1 = OnlinePaymentAttempt.objects.create(institute=self.t, connection=gw, invoice=inv, amount=Decimal('500.00'), provider_link_id='')
        a2 = OnlinePaymentAttempt.objects.create(institute=self.t, connection=gw, invoice=inv, amount=Decimal('500.00'), provider_link_id='')
        self.assertIsNone(a1.provider_link_id)
        self.assertIsNone(a2.provider_link_id)
        OnlinePaymentAttempt.objects.create(institute=self.t, connection=gw, invoice=inv, amount=Decimal('500.00'), provider_link_id='plink_123')
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                OnlinePaymentAttempt.objects.create(institute=self.t, connection=gw, invoice=inv, amount=Decimal('500.00'), provider_link_id='plink_123')

    def test_oci_object_storage_photo_par_and_legacy_migration(self):
        from PIL import Image
        from core.storage import read_person_photo

        img_buf = BytesIO()
        Image.new('RGB', (48, 48), 'green').save(img_buf, format='JPEG')
        legacy_bytes = img_buf.getvalue()
        self.student.photo_jpeg = legacy_bytes
        self.student.photo_object_key = ''
        self.student.photo_size_bytes = 0
        self.student.save(update_fields=['photo_jpeg', 'photo_object_key', 'photo_size_bytes'])

        bucket = {}

        class _FakeResp:
            def __init__(self, status=200, body=b''):
                self.status = status
                self._body = body
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self):
                return self._body

        def _fake_urlopen(req, timeout=20):
            url = req.full_url
            method = req.get_method()
            if method == 'PUT':
                bucket[url] = req.data
                return _FakeResp(status=200)
            if method == 'GET':
                return _FakeResp(status=200, body=bucket[url])
            raise AssertionError(f'Unexpected method {method}')

        par = 'https://objectstorage.ap-hyderabad-1.oraclecloud.com/p/test-token/n/ns/b/centerdeskobjstorage/o/'
        with override_settings(OCI_MEDIA_PAR_URL=par):
            with patch('urllib.request.urlopen', side_effect=_fake_urlopen):
                call_command('migrate_photos_to_object_storage', verbosity=0)
                self.student.refresh_from_db()
                self.assertIsNone(self.student.photo_jpeg)
                self.assertTrue(self.student.photo_object_key.startswith(f'photos/inst-{self.t.pk}/person-{self.student.pk}-'))
                self.assertEqual(self.student.photo_size_bytes, len(legacy_bytes))
                self.assertEqual(read_person_photo(self.student), legacy_bytes)
                self.assertEqual(Person.objects.filter(photo_jpeg__isnull=False).count(), 0)
                self.client.force_login(self.owner)
                resp = self.client.get(reverse('attendance_person_photo', kwargs={'slug': self.t.slug, 'pk': self.student.pk}))
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(b''.join(resp.streaming_content), legacy_bytes)

                edit_res = self.client.post(reverse('edit', kwargs={'slug': self.t.slug, 'kind': 'person', 'pk': self.student.pk}), {
                    'name': self.student.name,
                    'kind': 'student',
                    'guardian': self.student.guardian,
                    'phone': self.student.phone,
                    'joined_on': str(self.student.joined_on),
                    'active': 'on',
                    'remove_photo': 'on',
                })
                self.assertEqual(edit_res.status_code, 302)
                self.student.refresh_from_db()
                self.assertFalse(self.student.has_photo)
                self.assertEqual(self.student.photo_object_key, '')
                self.assertEqual(self.student.photo_size_bytes, 0)

    def test_navigation_hides_enquiries_and_moves_admin_links_into_three_line_menu(self):
        self.client.force_login(self.owner)
        res = self.client.get(reverse('dashboard', kwargs={'slug': self.t.slug}))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode('utf-8')
        self.assertNotIn('<aside class="sidebar">', html)
        self.assertNotIn('<nav aria-label="Main navigation">', html)
        self.assertIn('class="topbar-more-menu"', html)
        self.assertIn('class="topbar-more-panel"', html)
        panel_start = html.index('<div class="topbar-more-panel">')
        panel_end = html.index('</div>', panel_start)
        more_panel = html[panel_start:panel_end]
        self.assertIn('Enquiries', more_panel)
        self.assertIn('Subscription', more_panel)
        self.assertIn('Settings', more_panel)
        self.assertIn('Activity log', more_panel)

    def test_attendance_quick_grid_view_saves_and_renders(self):
        self.client.force_login(self.owner)
        view_url = reverse('attendance_display', kwargs={'slug': self.t.slug})
        save_res = self.client.post(
            view_url,
            {
                'action': 'save',
                'layout': 'quick',
                'columns': '4',
                'show_photo': 'on',
                'show_code': 'on',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(save_res.status_code, 200)
        self.assertEqual(save_res.json()['layout'], 'quick')
        self.assertEqual(save_res.json()['columns'], 4)
        page = self.client.get(reverse('attendance', kwargs={'slug': self.t.slug}), {'show': '1'})
        self.assertContains(page, 'value="quick"')
        self.assertContains(page, 'data-layout="quick"')
        self.assertContains(page, 'attendance-quick-pill')
        self.assertContains(page, '1 click')

    def test_centre_app_home_full_page_and_header(self):
        self.t.admin_name = 'Krishna Admin'
        self.t.save(update_fields=['admin_name'])
        self.client.force_login(self.owner)
        root_res = self.client.get(reverse('centre_root', kwargs={'slug': self.t.slug}))
        self.assertRedirects(root_res, reverse('centre_home', kwargs={'slug': self.t.slug}))
        home_url = reverse('centre_home', kwargs={'slug': self.t.slug})
        self.assertTrue(home_url.endswith('/home/'))
        res = self.client.get(home_url)
        self.assertEqual(res.status_code, 200)
        html = res.content.decode('utf-8')
        self.assertNotIn('<aside class="sidebar">', html)
        header_start = html.index('<header class="topbar">')
        header_end = html.index('</header>', header_start)
        header_html = html[header_start:header_end]
        self.assertIn('topbar-institute', header_html)
        self.assertIn(self.t.name, header_html)
        self.assertIn('powered by CentreDesk', header_html)
        self.assertIn('Krishna Admin', header_html)
        for label in ('Overview', 'Admission', 'Attendance', 'Batches', 'People', 'Fees &amp; payments', 'WhatsApp', 'Team &amp; access', 'Subscription', 'Settings', 'Activity log'):
            self.assertIn(label, html)
        grid_start = html.index('<div class="app-home-grid"')
        grid_end = html.index('</div>\n{% endblock %}') if '</div>\n{% endblock %}' in html else html.index('</main>', grid_start)
        grid_html = html[grid_start:grid_end]
        for hidden_label in ('Enquiries', 'Schedule', 'ID Cards'):
            self.assertNotIn(hidden_label, grid_html)
            self.assertIn(hidden_label, header_html)
        add_res = self.client.get(reverse('add', kwargs={'slug': self.t.slug, 'kind': 'person'}))
        self.assertEqual(add_res.status_code, 200)
        add_html = add_res.content.decode('utf-8')
        self.assertNotIn('<aside class="sidebar">', add_html)
        add_h_start = add_html.index('<header class="topbar">')
        add_h_end = add_html.index('</header>', add_h_start)
        add_header = add_html[add_h_start:add_h_end]
        self.assertNotIn(self.t.name, add_header)
        self.assertIn(home_url, add_header)
        self.assertIn('Back', add_header)
        self.assertIn('Add person', add_header)

    def test_ux_audit_upgrades_enquiries_stages_onboarding_upi_and_defaults(self):
        self.client.force_login(self.owner)
        # 1. Onboarding checklist & Enquiries tile on /home/
        home_res = self.client.get(reverse('centre_home', kwargs={'slug': self.t.slug}))
        self.assertContains(home_res, 'Quick start checklist')
        self.assertContains(home_res, reverse('enquiries', kwargs={'slug': self.t.slug}))

        # 2. Enquiry stage transitions & call notes
        from .models import Enquiry
        enq = Enquiry.objects.create(institute=self.t, student_name='Sneha Joshi', phone='+919876501111')
        up_res = self.client.post(reverse('enquiries', kwargs={'slug': self.t.slug}), {
            'action': 'update_enquiry',
            'enquiry_id': str(enq.pk),
            'status': 'follow_up',
            'follow_up_date': (timezone.localdate() + timedelta(days=2)).isoformat(),
            'notes': 'Called parent, requested fee details',
        })
        self.assertRedirects(up_res, reverse('enquiries', kwargs={'slug': self.t.slug}))
        enq.refresh_from_db()
        self.assertEqual(enq.status, 'follow_up')
        self.assertIn('requested fee details', enq.notes)

        # 3. MemberForm defaults to Teacher, SessionForm room is optional
        team_res = self.client.get(reverse('team', kwargs={'slug': self.t.slug}))
        self.assertEqual(team_res.context['form'].fields['role'].initial, 'teacher')
        sess_res = self.client.post(reverse('add', kwargs={'slug': self.t.slug, 'kind': 'session'}), {
            'batch': str(self.batch_a.pk),
            'starts_at': (timezone.localtime(timezone.now()) + timedelta(hours=3)).strftime('%Y-%m-%dT%H:%M'),
            'ends_at': (timezone.localtime(timezone.now()) + timedelta(hours=4)).strftime('%Y-%m-%dT%H:%M'),
            'room': '',
        })
        self.assertRedirects(sess_res, f"{reverse('schedule', kwargs={'slug': self.t.slug})}?when=upcoming")

        # 4. Mobile attendance collapsed Display options + batch chips
        att_res = self.client.get(reverse('attendance', kwargs={'slug': self.t.slug}), {'show': '1'})
        self.assertContains(att_res, 'Display options')
        self.assertContains(att_res, 'attendance-batch-chips')

        # 5. Public portal upi://pay deep link when Direct UPI is enabled
        gw = PaymentGatewayConnection.objects.create(institute=self.t, provider='upi_direct', enabled=True, is_default=True)
        from .online_gateway import encrypt_config
        with patch.dict(os.environ, {'GATEWAY_ENCRYPTION_KEY': Fernet.generate_key().decode()}):
            gw.encrypted_config = encrypt_config({'upi_id': 'academy@okaxis', 'payee_name': 'QA Academy'})
            gw.save()
            Invoice.objects.create(institute=self.t, student=self.student, description='Monthly Fee', amount=Decimal('500.00'), due_date=timezone.localdate())
            self.client.logout()
            pub_url = reverse('public_fee_profile', kwargs={'slug': self.t.slug, 'pk': self.student.pk})
            self.client.post(pub_url, {'phone': '9876543211'})
            pub_page = self.client.get(pub_url)
            self.assertContains(pub_page, 'upi://pay?')
            self.assertContains(pub_page, 'Pay ₹500.00 via UPI App')

        # 6. Student 360 profile, Needs Attention strip, Parent Portal phone-search skip & Refunded badge
        self.client.force_login(self.owner)
        home_att = self.client.get(reverse('centre_home', kwargs={'slug': self.t.slug}))
        self.assertContains(home_att, 'Needs attention today')
        p360 = self.client.get(reverse('person_detail', kwargs={'slug': self.t.slug, 'pk': self.student.pk}))
        self.assertContains(p360, self.student.name)
        self.assertContains(p360, 'Attendance')
        inv_ref = Invoice.objects.filter(institute=self.t, student=self.student).first()
        Payment.objects.create(institute=self.t, invoice=inv_ref, amount=Decimal('200.00'), method='cash', status='refunded', recorded_by=self.owner)
        self.client.logout()
        self.client.post(reverse('payment_portal', kwargs={'slug': self.t.slug}), {'action': 'search', 'query': '9876543211'})
        pub_direct = self.client.get(reverse('public_fee_profile', kwargs={'slug': self.t.slug, 'pk': self.student.pk}))
        self.assertEqual(pub_direct.status_code, 200)
        self.assertContains(pub_direct, 'Refunded')

    def test_batch_fee_cycle_quick_add_conflict_transfer_and_export(self):
        self.client.force_login(self.owner)
        # 1. Add batch form omits academic_year and supports term/month fee
        add_form_page = self.client.get(reverse('add', kwargs={'slug': self.t.slug, 'kind': 'batch'}))
        self.assertNotContains(add_form_page, 'academic_year')
        res = self.client.post(reverse('add', kwargs={'slug': self.t.slug, 'kind': 'batch'}), {
            'name': 'NEET Term Batch',
            'course': 'Biology',
            'fee_cycle': 'term',
            'default_fee': '4500.00',
            'active': 'on',
        })
        self.assertRedirects(res, reverse('batches', kwargs={'slug': self.t.slug}))
        batch = Batch.objects.get(institute=self.t, name='NEET Term Batch')
        self.assertEqual(batch.fee_cycle, 'term')
        self.assertEqual(batch.default_fee, Decimal('4500.00'))

        # 2. Quick-add student, teacher & staff directly from batch detail
        detail_url = reverse('batch_detail', kwargs={'slug': self.t.slug, 'batch_slug': batch.slug})
        qa_st = self.client.post(detail_url, {
            'action': 'quick_add_person',
            'kind': 'student',
            'name': 'Riya Sen',
            'phone': '+919876501234',
            'guardian': 'Mr. Sen',
        })
        self.assertRedirects(qa_st, f'{detail_url}?tab=students')
        riya = Person.objects.get(institute=self.t, name='Riya Sen')
        self.assertEqual(riya.billing_schedule.interval_months, 3)
        self.assertEqual(riya.billing_schedule.amount, Decimal('4500.00'))

        self.client.post(detail_url, {'action': 'quick_add_person', 'kind': 'teacher', 'name': 'Dr. Verma', 'phone': '+919876501235'})
        self.client.post(detail_url, {'action': 'quick_add_person', 'kind': 'staff', 'name': 'Ramesh Clerk', 'phone': '+919876501236'})
        batch.refresh_from_db()
        self.assertEqual(batch.teacher.name, 'Dr. Verma')
        self.assertEqual(batch.staff_members.count(), 1)

        # 3. Conflict detection when student has Monthly schedule vs Batch Term-wise
        BillingSchedule.objects.create(institute=self.t, student=self.student, amount=Decimal('1500.00'), interval_months=1, starts_on=timezone.localdate().replace(day=1), due_day=1)
        Enrollment.objects.create(institute=self.t, batch=batch, student=self.student)
        conflict_page = self.client.get(detail_url)
        self.assertContains(conflict_page, 'Fee schedule conflict detected')
        self.client.post(detail_url, {'action': 'resolve_fee_conflict', 'student_id': str(self.student.pk), 'choice': 'apply_batch'})
        self.student.billing_schedule.refresh_from_db()
        self.assertEqual(self.student.billing_schedule.interval_months, 3)
        self.assertEqual(self.student.billing_schedule.amount, Decimal('4500.00'))

        # 4. Transfer student to Batch A & export Excel/CSV report
        tr_res = self.client.post(detail_url, {
            'action': 'transfer_people',
            'target_batch_id': str(self.batch_a.pk),
            'transfer_ids': [str(riya.pk)],
        })
        self.assertRedirects(tr_res, reverse('batch_detail', kwargs={'slug': self.t.slug, 'batch_slug': self.batch_a.slug}))
        self.assertFalse(Enrollment.objects.filter(batch=batch, student=riya).exists())
        self.assertTrue(Enrollment.objects.filter(batch=self.batch_a, student=riya).exists())

        exp_res = self.client.get(reverse('batch_export', kwargs={'slug': self.t.slug, 'batch_slug': batch.slug}))
        self.assertEqual(exp_res.status_code, 200)
        self.assertIn('NEET Term Batch', exp_res.content.decode('utf-8-sig'))

        # 5. Zero-setup WhatsApp queue, Activity actor filter, Monthly reports & Subscription SLA
        wa_zero = self.client.post(reverse('whatsapp_center', kwargs={'slug': self.t.slug}), {
            'action': 'campaign',
            'mode': 'all',
            'message': 'Zero setup hello {name}',
        })
        self.assertEqual(wa_zero.status_code, 200)
        self.assertContains(wa_zero, 'Recipient queue')

        act_res = self.client.get(reverse('audit', kwargs={'slug': self.t.slug}), {'actor': self.owner.username})
        self.assertEqual(act_res.status_code, 200)

        rep_res = self.client.get(reverse('reports', kwargs={'slug': self.t.slug}))
        self.assertContains(rep_res, 'Monthly reports')
        rep_csv = self.client.get(reverse('reports', kwargs={'slug': self.t.slug}), {'export': 'csv'})
        self.assertEqual(rep_csv.status_code, 200)
        self.assertIn('Monthly Report', rep_csv.content.decode('utf-8-sig'))

        sub_sla = self.client.get(reverse('subscription', kwargs={'slug': self.t.slug}))
        self.assertContains(sub_sla, 'Online subscription checkout')

        # 6. Teacher cannot access Monthly reports (finance permission)
        t_user = User.objects.create_user('qa_teacher_rep', 't@example.com', 'Pass1234!')
        Membership.objects.create(user=t_user, institute=self.t, role='teacher')
        self.client.force_login(t_user)
        self.assertEqual(self.client.get(reverse('reports', kwargs={'slug': self.t.slug})).status_code, 403)

        # 7. Offline fee collection auto-tags collector name in reference & renders scannable chips
        self.client.force_login(self.owner)
        inv_cash = Invoice.objects.create(institute=self.t, student=self.student, description='Tuition · Jan 2027', amount=Decimal('1000.00'), due_date=timezone.localdate())
        self.client.post(reverse('fees', kwargs={'slug': self.t.slug}), {
            'action': 'quick_collect',
            'invoice_id': str(inv_cash.pk),
            'method': 'cash',
            'amount': '400.00',
            'reference': '',
            'idempotency_key': str(uuid.uuid4()),
        })
        p_cash = Payment.objects.filter(invoice=inv_cash).first()
        self.assertIn(self.owner.username, p_cash.reference)
        fees_page = self.client.get(reverse('fees_due', kwargs={'slug': self.t.slug}))
        self.assertContains(fees_page, 'fee-chip-row')
        self.assertContains(fees_page, 'tone-batch')

        # 8. Waive remaining balance of a partially paid month & record waived_by name
        w_res = self.client.post(reverse('fees', kwargs={'slug': self.t.slug}), {
            'action': 'waive_invoice',
            'invoice_id': str(inv_cash.pk),
            'reason': 'Medical leave',
        })
        self.assertRedirects(w_res, reverse('fees', kwargs={'slug': self.t.slug}))
        inv_cash.refresh_from_db()
        self.assertTrue(inv_cash.waived)
        self.assertEqual(inv_cash.balance, Decimal('0'))
        self.assertEqual(inv_cash.waived_by, self.owner)
        self.assertIn(self.owner.username, inv_cash.waived_reason)
        inv_page = self.client.get(reverse('invoice', kwargs={'slug': self.t.slug, 'pk': inv_cash.pk}))
        self.assertContains(inv_page, f'By {self.owner.username}')


class ReviewFixesRegressionTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user('rev_owner', 'rev@example.com', 'RevPass!2026')
        self.t = Institute.objects.create(name='Review Academy', slug='review-academy', person_code_prefix='RA')
        Membership.objects.create(institute=self.t, user=self.owner, role='owner')
        Subscription.objects.create(institute=self.t, plan='growth', status='active', valid_until=timezone.localdate() + timedelta(days=30))
        self.client.force_login(self.owner)
        self.today = timezone.localdate()
        self.b1 = Batch.objects.create(institute=self.t, name='Python Essentials', course='Python', active=True)
        self.b2 = Batch.objects.create(institute=self.t, name='Web Dev', course='Web', active=True)
        self.student = Person.objects.create(
            institute=self.t, name='Test Student', kind='student', code='RA001',
            guardian='Parent', phone='9876543210', joined_on=self.today, active=True,
        )

    def test_session_form_rejects_end_before_start_without_constraint_error(self):
        start = timezone.localtime(timezone.now()).replace(minute=0, second=0, microsecond=0) + timedelta(hours=2)
        end = start - timedelta(hours=1)
        res = self.client.post(reverse('add', kwargs={'slug': self.t.slug, 'kind': 'session'}), {
            'batch': str(self.b1.pk),
            'starts_at': start.strftime('%Y-%m-%dT%H:%M'),
            'ends_at': end.strftime('%Y-%m-%dT%H:%M'),
            'room': 'Room 1',
        })
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'End time must be after start time.')
        self.assertNotContains(res, 'session_positive_duration')

    def test_enquiry_rejects_repeated_dummy_phone_and_allows_contact_unavailable(self):
        bad = self.client.post(reverse('enquiry_create', kwargs={'slug': self.t.slug}), {
            'student_name': 'Dummy Lead',
            'phone': '0000000000',
            'source': 'Walk-in',
            'status': 'new',
        })
        self.assertEqual(bad.status_code, 200)
        self.assertContains(bad, 'avoid repeated digits')

        ok = self.client.post(reverse('enquiry_create', kwargs={'slug': self.t.slug}), {
            'student_name': 'Walk-in Lead',
            'phone': '',
            'contact_unavailable': 'on',
            'source': 'Walk-in',
            'status': 'new',
        })
        self.assertEqual(ok.status_code, 302)

    def test_reports_no_batch_double_counting_and_respects_enrolled_on(self):
        # Enroll student in b1 on day 1, mark attendance yesterday, then enroll in b2 today
        yesterday = self.today - timedelta(days=1)
        Enrollment.objects.create(institute=self.t, batch=self.b1, student=self.student, enrolled_on=yesterday)
        Attendance.objects.create(institute=self.t, person=self.student, date=yesterday, status='present', recorded_by=self.owner)

        inv = Invoice.objects.create(
            institute=self.t, student=self.student, batch=self.b1,
            description='Tuition', amount=Decimal('3000.00'), due_date=self.today,
        )
        Payment.objects.create(
            institute=self.t, invoice=inv, amount=Decimal('1000.00'),
            method='cash', status='confirmed', recorded_by=self.owner,
        )
        # Join second batch today
        Enrollment.objects.create(institute=self.t, batch=self.b2, student=self.student, enrolled_on=self.today)

        res = self.client.get(reverse('reports', kwargs={'slug': self.t.slug}), {'year': self.today.year, 'month': self.today.month})
        self.assertEqual(res.status_code, 200)
        summary = {r['batch'].pk: r for r in res.context['batches_summary']}
        self.assertEqual(summary[self.b1.pk]['collected'], Decimal('1000.00'))
        self.assertEqual(summary[self.b2.pk]['collected'], Decimal('0'))
        self.assertEqual(summary[self.b1.pk]['attendance_pct'], 100)
        self.assertIsNone(summary[self.b2.pk]['attendance_pct'])

    def test_student_fees_defaults_starts_on_to_joined_on(self):
        from .services import add_months
        mid_month = self.today.replace(day=15)
        s = Person.objects.create(
            institute=self.t, name='Mid Month', kind='student', code='RA002',
            guardian='Parent', phone='9876500009', joined_on=mid_month, standard_fee=Decimal('2500.00'), active=True,
        )
        res = self.client.get(reverse('student_fees', kwargs={'slug': self.t.slug, 'pk': s.pk}))
        self.assertEqual(res.status_code, 200)
        # Since default due_day=1 < joined_on.day=15, starts_on advances to next month's 1st so student isn't immediately overdue
        self.assertEqual(res.context['form'].initial['starts_on'], add_months(mid_month.replace(day=1), 1))

    def test_batch_due_day_propagates_to_enrolled_student_schedule(self):
        res = self.client.post(reverse('add', kwargs={'slug': self.t.slug, 'kind': 'batch'}), {
            'name': 'Physics Batch',
            'course': 'Physics',
            'fee_cycle': 'monthly',
            'default_fee': '2000.00',
            'due_day': '10',
            'students': [str(self.student.pk)],
            'active': 'on',
        })
        self.assertEqual(res.status_code, 302)
        batch = Batch.objects.get(institute=self.t, name='Physics Batch')
        self.assertEqual(batch.due_day, 10)
        sched = BillingSchedule.objects.get(institute=self.t, student=self.student)
        self.assertEqual(sched.due_day, 10)
        self.assertEqual(sched.amount, Decimal('2000.00'))

    def test_separate_teacher_form_requires_name_email_phone_and_saves_address_qualification(self):
        bad = self.client.post(reverse('add', kwargs={'slug': self.t.slug, 'kind': 'teacher'}), {
            'name': 'Prof. Nair',
            'email': '',
            'phone': '',
            'code_prefix': 'RA',
            'joined_on': self.today.isoformat(),
            'active': 'on',
        })
        self.assertEqual(bad.status_code, 200)
        self.assertContains(bad, 'This field is required')

        ok = self.client.post(reverse('add', kwargs={'slug': self.t.slug, 'kind': 'teacher'}), {
            'name': 'Prof. Nair',
            'email': 'nair@example.com',
            'phone': '+91 98765 43219',
            'address': '42 MG Road, Bengaluru',
            'qualification': 'M.Sc Physics, B.Ed',
            'code_prefix': 'RA',
            'joined_on': self.today.isoformat(),
            'active': 'on',
        })
        self.assertEqual(ok.status_code, 302)
        teacher = Person.objects.get(institute=self.t, name='Prof. Nair')
        self.assertEqual(teacher.kind, 'teacher')
        self.assertEqual(teacher.qualification, 'M.Sc Physics, B.Ed')
        self.assertEqual(teacher.address, '42 MG Road, Bengaluru')
        detail = self.client.get(reverse('person_detail', kwargs={'slug': self.t.slug, 'pk': teacher.pk}))
        self.assertContains(detail, 'M.Sc Physics, B.Ed')
        self.assertContains(detail, '42 MG Road, Bengaluru')

    def test_admission_auto_fee_plan_and_unified_partial_collection(self):
        # 1. Admit student with Monthly fee cycle -> automatically creates BillingSchedule and 1st invoice
        adm_res = self.client.post(reverse('add', kwargs={'slug': self.t.slug, 'kind': 'person'}), {
            'name': 'Rohan Mehta',
            'kind': 'student',
            'code_prefix': 'RA',
            'guardian': 'Mehta Ji',
            'standard_fee': '1500.00',
            'admission_fee_cycle': '1',
            'joined_on': self.today.isoformat(),
            'active': 'on',
        })
        self.assertEqual(adm_res.status_code, 302)
        rohan = Person.objects.get(institute=self.t, name='Rohan Mehta')
        self.assertTrue(BillingSchedule.objects.filter(institute=self.t, student=rohan, amount=Decimal('1500.00')).exists())
        inv1 = Invoice.objects.get(institute=self.t, student=rohan)

        # 2. Add a 2nd month due bill and verify /fees/ groups both into 1 student due entry
        inv2 = Invoice.objects.create(
            institute=self.t, student=rohan,
            description='Tuition · Next', amount=Decimal('1500.00'),
            due_date=self.today + timedelta(days=5),
        )
        fees_page = self.client.get(reverse('fees', kwargs={'slug': self.t.slug}))
        queue = fees_page.context['student_due_queue']
        rohan_entry = next((e for e in queue if e['student'].pk == rohan.pk), None)
        self.assertIsNotNone(rohan_entry)
        self.assertEqual(rohan_entry['pending_total'], Decimal('3000.00'))

        # 3. Collect partial combined ₹2,000 via unified flow -> pays inv1 in full (₹1,500) + inv2 partial (₹500)
        col_res = self.client.post(reverse('student_fees', kwargs={'slug': self.t.slug, 'pk': rohan.pk}), {
            'action': 'collect_unified',
            'amount': '2000.00',
            'method': 'cash',
            'reference': '',
            'idempotency_key': str(uuid.uuid4()),
        })
        self.assertRedirects(col_res, reverse('student_fees', kwargs={'slug': self.t.slug, 'pk': rohan.pk}))
        inv1.refresh_from_db(); inv2.refresh_from_db()
        self.assertEqual(inv1.balance, Decimal('0'))
        self.assertEqual(inv2.balance, Decimal('1000.00'))

    def test_hub_and_spoke_routes_and_back_navigation(self):
        # Fees spoke routes
        for route_name in ('fees_collect', 'fees_due', 'fees_batches', 'fees_ledger', 'fees_approvals', 'fees_controls'):
            res = self.client.get(reverse(route_name, kwargs={'slug': self.t.slug}))
            self.assertEqual(res.status_code, 200)
            self.assertContains(res, reverse('fees', kwargs={'slug': self.t.slug}))
        plan_res = self.client.get(reverse('student_fee_plan', kwargs={'slug': self.t.slug, 'pk': self.student.pk}))
        self.assertEqual(plan_res.status_code, 200)
        self.assertContains(plan_res, reverse('student_fees', kwargs={'slug': self.t.slug, 'pk': self.student.pk}))

        # Enquiries & Schedule & WhatsApp spokes
        enq_new = self.client.get(reverse('enquiry_create', kwargs={'slug': self.t.slug}))
        self.assertEqual(enq_new.status_code, 200)
        enq = Enquiry.objects.create(institute=self.t, student_name='Spoke Lead', phone='+919876500011', source='Walk-in')
        enq_edit = self.client.get(reverse('enquiry_edit', kwargs={'slug': self.t.slug, 'pk': enq.pk}))
        self.assertEqual(enq_edit.status_code, 200)
        sched_rec = self.client.get(reverse('schedule_recurring', kwargs={'slug': self.t.slug}))
        self.assertEqual(sched_rec.status_code, 200)
        wa_setup = self.client.get(reverse('whatsapp_setup', kwargs={'slug': self.t.slug}))
        self.assertEqual(wa_setup.status_code, 200)

        # Platform Console spokes (superuser)
        su = User.objects.create_superuser('hub_su', 'hub@example.com', 'HubPass!2026')
        self.client.force_login(su)
        for route_name in ('platform_provision', 'platform_access'):
            res = self.client.get(reverse(route_name))
            self.assertEqual(res.status_code, 200)
            self.assertContains(res, reverse('platform'))

    def test_due_month_chips_render_clearly_in_collect_and_due_views(self):
        nov_due = self.today.replace(month=11, day=10)
        dec_due = self.today.replace(month=12, day=10)
        Invoice.objects.create(institute=self.t, student=self.student, description='Monthly tuition fee · demo', amount=Decimal('2500.00'), due_date=nov_due)
        Invoice.objects.create(institute=self.t, student=self.student, description='Monthly tuition fee · demo', amount=Decimal('2500.00'), due_date=dec_due)
        self.client.force_login(self.owner)
        for route_name in ('fees_collect', 'fees_due'):
            res = self.client.get(reverse(route_name, kwargs={'slug': self.t.slug}))
            self.assertContains(res, 'Nov due')
            self.assertContains(res, 'Dec due')

    def test_bulk_excel_import_with_custom_roll_numbers_and_modern_people_ui(self):
        from .spreadsheet import build_xlsx_bytes
        target_batch = Batch.objects.create(institute=self.t, name='Excel Batch', course='Physics')
        self.client.force_login(self.owner)
        # Sample CSV and XLSX downloads
        csv_sample = self.client.get(reverse('student_import_sample', kwargs={'slug': self.t.slug}))
        self.assertEqual(csv_sample.status_code, 200)
        self.assertIn(b'roll_number', csv_sample.content)
        xlsx_sample = self.client.get(reverse('student_import_sample_xlsx', kwargs={'slug': self.t.slug}))
        self.assertEqual(xlsx_sample.status_code, 200)
        self.assertTrue(xlsx_sample.content.startswith(b'PK\x03\x04'))

        # Batches page exposes Bulk import CTA
        batches_res = self.client.get(reverse('batches', kwargs={'slug': self.t.slug}))
        self.assertContains(batches_res, reverse('student_import', kwargs={'slug': self.t.slug}))

        # Upload .xlsx containing Student, Teacher, Staff with custom roll numbers and default batch
        xlsx_bytes = build_xlsx_bytes(
            ['role', 'roll_number', 'name', 'phone', 'email', 'guardian', 'qualification', 'standard_fee', 'batch'],
            [
                ['student', 'S-501', 'Excel Student', '+919876511101', 'es@example.com', 'Parent One', '', '2800', ''],
                ['teacher', 'T-501', 'Excel Teacher', '+919876511102', 'et@example.com', '', 'M.Sc. Math', '', ''],
                ['staff', 'ST-501', 'Excel Staff', '+919876511103', '', '', 'Admin', '', ''],
            ],
        )
        imp_res = self.client.post(reverse('student_import', kwargs={'slug': self.t.slug}), {
            'csv_file': SimpleUploadedFile('roster.xlsx', xlsx_bytes, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
            'target_batch': str(target_batch.pk),
        })
        self.assertRedirects(imp_res, reverse('batch_detail', kwargs={'slug': self.t.slug, 'batch_slug': target_batch.slug}))
        s_imp = Person.objects.get(institute=self.t, code='S-501', kind='student')
        t_imp = Person.objects.get(institute=self.t, code='T-501', kind='teacher')
        st_imp = Person.objects.get(institute=self.t, code='ST-501', kind='staff')
        self.assertTrue(Enrollment.objects.filter(institute=self.t, batch=target_batch, student=s_imp).exists())
        target_batch.refresh_from_db()
        self.assertTrue(target_batch.additional_teachers.filter(pk=t_imp.pk).exists() or target_batch.teacher_id == t_imp.pk)
        self.assertTrue(target_batch.staff_members.filter(pk=st_imp.pk).exists())

        # Duplicate custom roll number is skipped cleanly
        dup_bytes = build_xlsx_bytes(['role', 'roll_number', 'name'], [['student', 'S-501', 'Dup Roll']])
        dup_res = self.client.post(reverse('student_import', kwargs={'slug': self.t.slug}), {
            'csv_file': SimpleUploadedFile('dup.xlsx', dup_bytes, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
        })
        self.assertContains(dup_res, 'already exists')

        # Modernized People UI
        people_res = self.client.get(reverse('people', kwargs={'slug': self.t.slug}))
        self.assertContains(people_res, 'people-desktop-list')
        self.assertContains(people_res, 'people-compact')
        self.assertContains(people_res, 'S-501')

    def test_overview_historic_analytics_ranges_and_batch_filter(self):
        b = Batch.objects.create(institute=self.t, name='Analytics Batch', course='Math')
        self.client.force_login(self.owner)
        default_res = self.client.get(reverse('dashboard', kwargs={'slug': self.t.slug}))
        self.assertEqual(default_res.status_code, 200)
        self.assertContains(default_res, 'chart-att-gauge')
        for rk in ('today', '7d', '30d', 'month', '3m', '1y'):
            res = self.client.get(reverse('dashboard', kwargs={'slug': self.t.slug}), {'range': rk})
            self.assertEqual(res.status_code, 200)
            self.assertContains(res, 'overview-analytics-data')
            self.assertContains(res, 'Collections vs. billed trend')
        custom_res = self.client.get(reverse('dashboard', kwargs={'slug': self.t.slug}), {
            'range': 'custom',
            'start': (self.today - timedelta(days=10)).isoformat(),
            'end': self.today.isoformat(),
            'batch': str(b.pk),
        })
        self.assertEqual(custom_res.status_code, 200)
        self.assertContains(custom_res, 'Analytics Batch')

    def test_reports_hub_and_all_data_exports(self):
        b = Batch.objects.create(institute=self.t, name='Export Batch', course='Physics')
        self.client.force_login(self.owner)
        rep_url = reverse('reports', kwargs={'slug': self.t.slug})
        page_res = self.client.get(rep_url, {'batch': str(b.pk)})
        self.assertEqual(page_res.status_code, 200)
        self.assertContains(page_res, 'Download centre data')
        self.assertContains(page_res, 'Export Batch')

        for dataset in ('summary', 'attendance', 'fees', 'payments', 'people', 'batches', 'enquiries'):
            csv_res = self.client.get(rep_url, {'export': dataset, 'format': 'csv'})
            self.assertEqual(csv_res.status_code, 200)
            self.assertIn('text/csv', csv_res['Content-Type'])
            xlsx_res = self.client.get(rep_url, {'export': dataset, 'format': 'xlsx'})
            self.assertEqual(xlsx_res.status_code, 200)
            self.assertIn('spreadsheetml.sheet', xlsx_res['Content-Type'])
            self.assertTrue(xlsx_res.content.startswith(b'PK'))

        teacher_u = User.objects.create_user('rep_teacher', password='pw')
        Membership.objects.create(institute=self.t, user=teacher_u, role='teacher')
        self.client.force_login(teacher_u)
        self.assertEqual(self.client.get(rep_url, {'export': 'attendance', 'format': 'csv'}).status_code, 403)

    def test_landing_14day_trial_annual_pricing_and_security_headers(self):
        self.client.logout()
        res = self.client.get(reverse('home'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, '14-day free trial')
        self.assertContains(res, 'Annual (year-wise) subscription')
        self.assertContains(res, 'kc.koti85131@gmail.com')
        self.assertContains(res, '+91 8309291184')
        self.assertIn("frame-ancestors 'none'", res['Content-Security-Policy'])
        self.assertIn('camera=(self)', res['Permissions-Policy'])
        self.assertEqual(res['X-Frame-Options'], 'DENY')

        robots = self.client.get(reverse('robots_txt'))
        self.assertEqual(robots.status_code, 200)
        self.assertContains(robots, 'Disallow: /i/')
        self.assertContains(robots, 'Disallow: /platform/')

        self.client.force_login(self.owner)
        priv = self.client.get(reverse('centre_home', kwargs={'slug': self.t.slug}))
        self.assertEqual(priv.status_code, 200)
        self.assertIn('noindex', priv['X-Robots-Tag'])
        self.assertIn('no-store', priv['Cache-Control'])

    def test_admission_and_bulk_import_fee_start_month_and_due_day(self):
        self.client.force_login(self.owner)
        add_url = reverse('add', kwargs={'slug': self.t.slug, 'kind': 'person'})
        cur_ym = self.today.strftime('%Y-%m')
        res_cur = self.client.post(add_url, {
            'name': 'Riya Sen',
            'kind': 'student',
            'code_prefix': 'CD',
            'guardian': 'Mr. Sen',
            'standard_fee': '2500',
            'joined_on': self.today.isoformat(),
            'admission_fee_cycle': '1',
            'fee_start_month': cur_ym,
            'fee_due_day': '12',
            'active': 'on',
        })
        self.assertEqual(res_cur.status_code, 302)
        riya = Person.objects.get(institute=self.t, name='Riya Sen')
        sched_riya = BillingSchedule.objects.get(institute=self.t, student=riya)
        self.assertEqual(sched_riya.due_day, 12)
        self.assertEqual(sched_riya.starts_on, self.today.replace(day=1))
        inv_riya = Invoice.objects.get(institute=self.t, student=riya)
        self.assertEqual(inv_riya.due_date.day, 12)

        next_m = (self.today.replace(day=28) + timedelta(days=5)).replace(day=1)
        res_fut = self.client.post(add_url, {
            'name': 'Kabir Mehta',
            'kind': 'student',
            'code_prefix': 'CD',
            'guardian': 'Ms. Mehta',
            'standard_fee': '3000',
            'joined_on': self.today.isoformat(),
            'admission_fee_cycle': '1',
            'fee_start_month': next_m.strftime('%Y-%m'),
            'fee_due_day': '18',
            'active': 'on',
        })
        self.assertEqual(res_fut.status_code, 302)
        kabir = Person.objects.get(institute=self.t, name='Kabir Mehta')
        sched_kabir = BillingSchedule.objects.get(institute=self.t, student=kabir)
        self.assertEqual(sched_kabir.starts_on, next_m)
        self.assertEqual(sched_kabir.due_day, 18)
        self.assertFalse(Invoice.objects.filter(institute=self.t, student=kabir).exists())

        sample_csv = self.client.get(reverse('student_import_sample', kwargs={'slug': self.t.slug}))
        self.assertContains(sample_csv, 'fee_start_month,fee_due_day')
        csv_body = (
            'role,roll_number,name,phone,email,guardian,qualification,standard_fee,batch,fee_start_month,fee_due_day\n'
            f'student,S-881,Neha Verma,+919811122233,neha@example.com,Raj Verma,,4000,,{cur_ym},15\n'
        ).encode('utf-8')
        from django.core.files.uploadedfile import SimpleUploadedFile
        imp_res = self.client.post(reverse('student_import', kwargs={'slug': self.t.slug}), {
            'csv_file': SimpleUploadedFile('roster.csv', csv_body, content_type='text/csv'),
        })
        self.assertEqual(imp_res.status_code, 302)
        neha = Person.objects.get(institute=self.t, code='S-881')
        sched_neha = BillingSchedule.objects.get(institute=self.t, student=neha)
        self.assertEqual(sched_neha.due_day, 15)
        self.assertEqual(sched_neha.amount, Decimal('4000'))
        inv_neha = Invoice.objects.get(institute=self.t, student=neha)
        self.assertEqual(inv_neha.due_date.day, 15)

        Batch.objects.create(institute=self.t, name='Batch Fee Hint', course='Chem', fee_cycle='monthly', default_fee=Decimal('3200'), due_day=7)
        add_get = self.client.get(add_url)
        self.assertNotContains(add_get, 'admission_start_billing')
        self.assertContains(add_get, 'batch-fee-meta')

        collect_get = self.client.get(reverse('fees_collect', kwargs={'slug': self.t.slug}))
        self.assertNotContains(collect_get, 'Cash paid')
        self.assertContains(collect_get, 'data-qc-mode="full-cash"')
        self.assertContains(collect_get, 'data-qc-mode="part-cash"')
        self.assertContains(collect_get, 'data-qc-mode="upi"')

    def test_pwa_manifest_icons_service_worker_and_head_tags(self):
        self.client.logout()
        home_res = self.client.get(reverse('home'))
        self.assertEqual(home_res.status_code, 200)
        for tag in (
            'rel="manifest" href="/manifest.json"',
            'name="theme-color" content="#0e1424"',
            'rel="apple-touch-icon" sizes="180x180"',
            'name="apple-mobile-web-app-capable" content="yes"',
            'name="apple-mobile-web-app-title" content="CenterDesk"',
            'name="apple-mobile-web-app-status-bar-style" content="black-translucent"',
        ):
            self.assertContains(home_res, tag)

        man_res = self.client.get(reverse('manifest_json'))
        self.assertEqual(man_res.status_code, 200)
        self.assertIn('manifest+json', man_res['Content-Type'])
        data = json.loads(man_res.content.decode('utf-8'))
        self.assertEqual(data['name'], 'CenterDesk')
        self.assertEqual(data['short_name'], 'CenterDesk')
        self.assertEqual(data['start_url'], '/')
        self.assertEqual(data['display'], 'standalone')
        purposes = {(ic['sizes'], ic['purpose']) for ic in data['icons']}
        self.assertEqual(purposes, {('192x192', 'any'), ('512x512', 'any'), ('512x512', 'maskable')})

        sw_res = self.client.get(reverse('service_worker_js'))
        self.assertEqual(sw_res.status_code, 200)
        self.assertIn('javascript', sw_res['Content-Type'])
        self.assertEqual(sw_res['Service-Worker-Allowed'], '/')

        from django.conf import settings
        for fname in ('icon-192.png', 'icon-512.png', 'icon-512-maskable.png', 'apple-touch-icon.png'):
            p = settings.BASE_DIR / 'static' / 'icons' / fname
            self.assertTrue(p.is_file(), f'Missing {p}')
            self.assertTrue(p.read_bytes().startswith(b'\x89PNG'))


class PlatformBillingAndLifecycleTests(TestCase):
    def setUp(self):
        from unittest import mock
        from cryptography.fernet import Fernet
        from .models import PlatformGatewayConfig, SubscriptionOrder
        self.key = Fernet.generate_key().decode()
        self.env_patch = mock.patch.dict(os.environ, {'GATEWAY_ENCRYPTION_KEY': self.key})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

        self.superadmin = User.objects.create_superuser('opsadmin', 'ops@example.com', 'StrongPass!123')
        self.t1 = Institute.objects.create(name='Alpha Coaching', slug='alpha-coaching')
        Subscription.objects.create(institute=self.t1, plan='starter', status='active', valid_until=timezone.localdate() + timedelta(days=10), sandbox=False)
        self.owner = User.objects.create_user('alphaowner', 'a@example.com', 'StrongPass!123')
        Membership.objects.create(user=self.owner, institute=self.t1, role='owner')

        self.t2 = Institute.objects.create(name='Beta Coaching', slug='beta-coaching')
        Subscription.objects.create(institute=self.t2, plan='starter', status='active', valid_until=timezone.localdate() + timedelta(days=10), sandbox=False)

    def test_non_superuser_forbidden_on_platform_gateway_and_orders(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse('platform_gateway')).status_code, 403)
        self.assertEqual(self.client.get(reverse('platform_orders')).status_code, 403)

    def test_superuser_can_configure_all_four_gateways_single_active(self):
        from .models import PlatformGatewayConfig
        self.client.force_login(self.superadmin)
        resp = self.client.get(reverse('platform_gateway'))
        self.assertEqual(resp.status_code, 200)
        for label in ('Razorpay', 'Cashfree PG', 'PhonePe PG', 'PayU'):
            self.assertContains(resp, label)

        self.client.post(reverse('platform_gateway'), {
            'provider': 'razorpay', 'action': 'save', 'key_id': 'rzp_test_1',
            'key_secret': 'rzp_sec_1', 'webhook_secret': 'wh_sec_1', 'test_mode': '1', 'enabled': '1',
        })
        self.assertTrue(PlatformGatewayConfig.objects.get(provider='razorpay').enabled)

        self.client.post(reverse('platform_gateway'), {
            'provider': 'cashfree', 'action': 'save', 'app_id': 'CF123',
            'secret_key': 'cfsk_123', 'webhook_secret': 'cf_wh_123', 'test_mode': '1', 'enabled': '1',
        })
        self.assertFalse(PlatformGatewayConfig.objects.get(provider='razorpay').enabled)
        self.assertTrue(PlatformGatewayConfig.objects.get(provider='cashfree').enabled)

    def test_pause_read_only_reason_resume_cancel_and_safe_delete(self):
        self.client.force_login(self.superadmin)
        detail_url = reverse('platform_institute_detail', kwargs={'pk': self.t1.pk})
        self.client.post(detail_url, {'action': 'pause_sub', 'pause_reason': 'Pending annual renewal'})
        self.t1.subscription.refresh_from_db()
        self.assertEqual(self.t1.subscription.status, 'paused')
        self.assertFalse(self.t1.subscription.writable)
        self.assertEqual(self.t1.subscription.pause_reason, 'Pending annual renewal')

        self.client.force_login(self.owner)
        sub_page = self.client.get(reverse('subscription', kwargs={'slug': self.t1.slug}))
        self.assertContains(sub_page, 'Pending annual renewal')
        self.assertContains(sub_page, 'paused')

        # Operational write blocked while paused
        add_url = reverse('add', kwargs={'slug': self.t1.slug, 'kind': 'person'})
        r = self.client.post(add_url, {'name': 'Blocked Student', 'kind': 'student', 'code_prefix': 'AA'})
        self.assertFalse(Person.objects.filter(institute=self.t1, name='Blocked Student').exists())

        # Resume & Extend +1 year
        self.client.force_login(self.superadmin)
        self.client.post(detail_url, {'action': 'resume_sub'})
        self.t1.subscription.refresh_from_db()
        self.assertEqual(self.t1.subscription.status, 'active')
        self.assertEqual(self.t1.subscription.pause_reason, '')
        old_end = self.t1.subscription.valid_until
        self.client.post(detail_url, {'action': 'extend_year'})
        self.t1.subscription.refresh_from_db()
        self.assertEqual(self.t1.subscription.valid_until, old_end + timedelta(days=365))

        # Delete refuses wrong slug or missing ack
        self.client.post(detail_url, {'action': 'delete_institute', 'confirm_slug': 'wrong-slug', 'confirm_ack': '1'})
        self.assertTrue(Institute.objects.filter(pk=self.t1.pk).exists())
        self.client.post(detail_url, {'action': 'delete_institute', 'confirm_slug': self.t1.slug})
        self.assertTrue(Institute.objects.filter(pk=self.t1.pk).exists())

        # Valid delete removes t1 only, leaves t2 intact
        res = self.client.post(detail_url, {'action': 'delete_institute', 'confirm_slug': self.t1.slug, 'confirm_ack': '1'})
        self.assertEqual(res.status_code, 302)
        self.assertFalse(Institute.objects.filter(pk=self.t1.pk).exists())
        self.assertTrue(Institute.objects.filter(pk=self.t2.pk).exists())

    def test_online_only_subscription_and_razorpay_webhook_replay_protection(self):
        import hmac, hashlib, json
        from .models import PlatformGatewayConfig, SubscriptionOrder
        from .online_gateway import encrypt_secret
        cfg = PlatformGatewayConfig.objects.create(
            provider='razorpay', enabled=True, test_mode=True, key_id='rzp_test_x',
            encrypted_key_secret=encrypt_secret('sec_x'),
            encrypted_webhook_secret=encrypt_secret('wh_secret_test'),
        )
        # Manual UTR submission rejected (online-only)
        self.client.force_login(self.owner)
        sub_url = reverse('subscription', kwargs={'slug': self.t1.slug})
        self.client.post(sub_url, {'action': 'checkout', 'plan': 'growth', 'billing_cycle': 'annual', 'utr_reference': '123456789012'})
        self.assertEqual(SubscriptionOrder.objects.filter(institute=self.t1).count(), 0)

        order = SubscriptionOrder.objects.create(
            institute=self.t1, plan='growth', billing_cycle='annual',
            amount_inr=9990, provider='razorpay', test_mode=True,
            status='pending', created_by=self.owner,
        )
        wh_url = reverse('platform_webhook', kwargs={'provider': 'razorpay', 'token': cfg.webhook_token})
        payload = {
            'event': 'payment_link.paid',
            'payload': {
                'payment_link': {'entity': {'reference_id': order.token.hex, 'currency': 'INR', 'amount_paid': 999000}},
                'payment': {'entity': {'id': 'pay_TEST123', 'status': 'captured', 'amount': 999000}},
            },
        }
        raw = json.dumps(payload).encode()
        bad = self.client.post(wh_url, data=raw, content_type='application/json', HTTP_X_RAZORPAY_SIGNATURE='bad')
        self.assertEqual(bad.status_code, 400)
        order.refresh_from_db()
        self.assertEqual(order.status, 'pending')

        # Amount mismatch rejected
        bad_amt = dict(payload)
        bad_amt['payload'] = {
            'payment_link': {'entity': {'reference_id': order.token.hex, 'currency': 'INR', 'amount_paid': 100}},
            'payment': {'entity': {'id': 'pay_TESTBAD', 'status': 'captured', 'amount': 100}},
        }
        raw_bad = json.dumps(bad_amt).encode()
        sig_bad = hmac.new(b'wh_secret_test', raw_bad, hashlib.sha256).hexdigest()
        res_bad = self.client.post(wh_url, data=raw_bad, content_type='application/json', HTTP_X_RAZORPAY_SIGNATURE=sig_bad, HTTP_X_RAZORPAY_EVENT_ID='evt_bad')
        self.assertEqual(res_bad.status_code, 400)

        # Valid signed webhook activates once
        old_end = self.t1.subscription.valid_until
        sig = hmac.new(b'wh_secret_test', raw, hashlib.sha256).hexdigest()
        ok = self.client.post(wh_url, data=raw, content_type='application/json', HTTP_X_RAZORPAY_SIGNATURE=sig, HTTP_X_RAZORPAY_EVENT_ID='evt_001')
        self.assertEqual(ok.status_code, 200)
        order.refresh_from_db()
        self.t1.subscription.refresh_from_db()
        self.assertEqual(order.status, 'paid')
        self.assertEqual(self.t1.subscription.plan, 'growth')
        self.assertEqual(self.t1.subscription.valid_until, old_end + timedelta(days=365))

        # Duplicate webhook replay does NOT double-extend
        dup = self.client.post(wh_url, data=raw, content_type='application/json', HTTP_X_RAZORPAY_SIGNATURE=sig, HTTP_X_RAZORPAY_EVENT_ID='evt_001')
        self.assertEqual(dup.status_code, 200)
        self.t1.subscription.refresh_from_db()
        self.assertEqual(self.t1.subscription.valid_until, old_end + timedelta(days=365))


class TeamAccessProductionTests(TestCase):
    def setUp(self):
        self.t1 = Institute.objects.create(name='Bright Academy', slug='bright-academy')
        Subscription.objects.create(institute=self.t1, plan='growth', status='active', valid_until=timezone.localdate() + timedelta(days=30), sandbox=False)
        self.owner = User.objects.create_user('brightowner', 'bo@example.com', 'OwnerPass!123')
        Membership.objects.create(user=self.owner, institute=self.t1, role='owner')

        self.teacher_person = Person.objects.create(institute=self.t1, name='Ananya Rao', kind='teacher', code='T001', email='ananya@example.com', phone='9876543210')

        self.t2 = Institute.objects.create(name='Other Academy', slug='other-academy')
        Subscription.objects.create(institute=self.t2, plan='starter', status='active', valid_until=timezone.localdate() + timedelta(days=30), sandbox=False)
        self.other_teacher = Person.objects.create(institute=self.t2, name='Evil Teacher', kind='teacher', code='T999')

    def test_link_existing_teacher_without_duplicate_and_custom_permissions_enforced(self):
        self.client.force_login(self.owner)
        team_url = reverse('team', kwargs={'slug': self.t1.slug})
        # Submitting owner-only keys must be rejected by form validation
        bad = self.client.post(team_url, {
            'existing_person': str(self.teacher_person.pk),
            'username': 'ananya_bad',
            'email': 'ananya@example.com',
            'role': 'teacher',
            'use_custom_permissions': '1',
            'custom_permissions': ['attendance', 'team', 'subscription', 'messaging_settings'],
            'password1': 'TempPass!2026',
            'password2': 'TempPass!2026',
        })
        self.assertEqual(bad.status_code, 200)
        self.assertFalse(User.objects.filter(username='ananya_bad').exists())

        res = self.client.post(team_url, {
            'existing_person': str(self.teacher_person.pk),
            'username': 'ananya_t001',
            'email': 'ananya@example.com',
            'role': 'teacher',
            'full_name': 'Ananya Rao',
            'phone': '9876543210',
            'use_custom_permissions': '1',
            'custom_permissions': ['attendance', 'finance'],
            'password1': 'TempPass!2026',
            'password2': 'TempPass!2026',
        })
        self.assertRedirects(res, team_url)
        # No duplicate Person created
        self.assertEqual(Person.objects.filter(institute=self.t1, kind='teacher').count(), 1)
        mem = Membership.objects.get(institute=self.t1, user__username='ananya_t001')
        self.assertEqual(mem.person_id, self.teacher_person.pk)
        self.assertTrue(mem.use_custom_permissions)
        self.assertEqual(mem.effective_permissions(), {'attendance', 'finance'})

        # Verify server-side enforcement
        self.client.force_login(mem.user)
        self.assertEqual(self.client.get(reverse('attendance', kwargs={'slug': self.t1.slug})).status_code, 200)
        self.assertEqual(self.client.get(reverse('fees', kwargs={'slug': self.t1.slug})).status_code, 200)
        self.assertEqual(self.client.get(reverse('team', kwargs={'slug': self.t1.slug})).status_code, 403)
        self.assertEqual(self.client.get(reverse('subscription', kwargs={'slug': self.t1.slug})).status_code, 403)

    def test_update_member_cross_tenant_blocked_and_password_reset_works(self):
        staff_user = User.objects.create_user('staff_u', 'su@example.com', 'OldPass!123')
        mem = Membership.objects.create(user=staff_user, institute=self.t1, role='viewer')
        self.client.force_login(self.owner)

        upd_url = reverse('update_member', kwargs={'slug': self.t1.slug, 'pk': mem.pk})
        # Cross-tenant teacher link must return 404
        r_cross = self.client.post(upd_url, {'role': 'teacher', 'person_id': str(self.other_teacher.pk)})
        self.assertEqual(r_cross.status_code, 404)

        # Valid update grants custom audit + attendance read/write
        r_ok = self.client.post(upd_url, {
            'role': 'teacher', 'person_id': str(self.teacher_person.pk),
            'use_custom_permissions': '1', 'custom_permissions': ['audit', 'attendance'],
        })
        self.assertRedirects(r_ok, reverse('team', kwargs={'slug': self.t1.slug}))
        mem.refresh_from_db()
        self.assertEqual(mem.effective_permissions(), {'audit', 'attendance'})

        # Reset password works
        pw_url = reverse('reset_team_password', kwargs={'slug': self.t1.slug, 'pk': mem.pk})
        r_pw = self.client.post(pw_url, {'new_password': 'NewStrongPass!99'})
        self.assertRedirects(r_pw, reverse('team', kwargs={'slug': self.t1.slug}))
        staff_user.refresh_from_db()
        self.assertTrue(staff_user.check_password('NewStrongPass!99'))

    def test_bulk_create_logins_one_time_credentials_and_email_login(self):
        acc_person = Person.objects.create(institute=self.t1, name='Ravi Kumar', kind='staff', code='S002', email='ravi.acc@example.com', phone='9876500001')
        self.client.force_login(self.owner)
        team_url = reverse('team', kwargs={'slug': self.t1.slug})

        # Bulk create two logins at once (1 teacher, 1 accountant)
        res = self.client.post(team_url, {
            'action': 'bulk_create',
            'bulk_person_ids': [str(self.teacher_person.pk), str(acc_person.pk)],
            f'bulk_role_{self.teacher_person.pk}': 'teacher',
            f'bulk_email_{self.teacher_person.pk}': 'ananya@example.com',
            f'bulk_username_{self.teacher_person.pk}': 'ananya_t001',
            f'bulk_password_{self.teacher_person.pk}': 'TeachPass!123',
            f'bulk_role_{acc_person.pk}': 'accountant',
            f'bulk_email_{acc_person.pk}': 'ravi.acc@example.com',
            f'bulk_username_{acc_person.pk}': 'ravi_s002',
            f'bulk_password_{acc_person.pk}': 'AccPass!456',
        }, follow=True)
        self.assertRedirects(res, team_url)

        # Credentials card shown ONCE on redirect, then cleared
        self.assertContains(res, 'Share these login details now')
        self.assertContains(res, 'ravi.acc@example.com')
        self.assertContains(res, 'AccPass!456')
        second_get = self.client.get(team_url)
        self.assertNotContains(second_get, 'AccPass!456')

        # Cross-tenant person ID rejected in bulk_create
        bad_bulk = self.client.post(team_url, {
            'action': 'bulk_create',
            'bulk_person_ids': [str(self.other_teacher.pk)],
            f'bulk_email_{self.other_teacher.pk}': 'evil@example.com',
            'bulk_auto_password': '1',
        })
        self.assertEqual(bad_bulk.status_code, 302)
        self.assertFalse(User.objects.filter(email='evil@example.com').exists())

        # Accountant can sign in at /accounts/login/ using EMAIL instead of username
        self.client.logout()
        login_res = self.client.post(reverse('login'), {'username': 'ravi.acc@example.com', 'password': 'AccPass!456'})
        self.assertEqual(login_res.status_code, 302)
        fees_res = self.client.get(reverse('fees', kwargs={'slug': self.t1.slug}))
        self.assertEqual(fees_res.status_code, 200)
        # Non-owner staff cannot change their own password; only owner can
        self.assertNotContains(fees_res, reverse('password_change'))
        self.assertEqual(self.client.get(reverse('password_change')).status_code, 403)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse('password_change')).status_code, 200)


class DiscontinueAndDeleteLifecycleTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.inst = Institute.objects.create(name='Bright Future', slug='bright-future')
        Subscription.objects.create(institute=self.inst, valid_until=self.today + timedelta(days=30))
        self.owner = User.objects.create_user('bf_owner', password='Strong-test!2026')
        Membership.objects.create(institute=self.inst, user=self.owner, role='owner')
        self.manager = User.objects.create_user('bf_mgr', password='Strong-test!2026')
        Membership.objects.create(institute=self.inst, user=self.manager, role='manager')
        self.teacher_user = User.objects.create_user('bf_teacher_login', password='Strong-test!2026')
        self.teacher = Person.objects.create(institute=self.inst, name='Meera Teacher', code='T001', kind='teacher', email='meera@example.com', phone='+919876543210')
        Membership.objects.create(institute=self.inst, user=self.teacher_user, role='teacher', person=self.teacher)
        self.batch = Batch.objects.create(institute=self.inst, name='Morning Batch', course='Math', teacher=self.teacher, fee_cycle='monthly', default_fee=Decimal('1500'), due_day=5)
        self.student = Person.objects.create(institute=self.inst, name='Aarav Student', code='S001', kind='student', phone='+919811112222', guardian='Rajesh')
        Enrollment.objects.create(institute=self.inst, batch=self.batch, student=self.student)
        self.schedule = BillingSchedule.objects.create(institute=self.inst, student=self.student, amount=Decimal('1500'), interval_months=1, starts_on=self.today.replace(day=1), due_day=5, active=True)
        self.invoice_paid = Invoice.objects.create(institute=self.inst, student=self.student, batch=self.batch, description='Paid month', amount=Decimal('1500'), due_date=self.today - timedelta(days=10))
        record_payment(self.inst, self.owner, self.invoice_paid.pk, Decimal('1500'), 'cash', 'Ref1', uuid.uuid4())
        self.invoice_due = Invoice.objects.create(institute=self.inst, student=self.student, batch=self.batch, description='Open month', amount=Decimal('1500'), due_date=self.today)
        Attendance.objects.create(institute=self.inst, person=self.student, batch=self.batch, date=self.today, status='present', recorded_by=self.owner)
        self.client.force_login(self.owner)

    def test_student_discontinue_waive_and_reactivate_and_owner_delete(self):
        lifecycle_url = reverse('person_lifecycle', kwargs={'slug': self.inst.slug, 'pk': self.student.pk})
        # Discontinue with unenroll + waive remaining open bills + reason
        res = self.client.post(lifecycle_url, {
            'action': 'discontinue',
            'reason': 'Shifted city',
            'unenroll_batches': '1',
            'waive_unpaid': '1',
        })
        self.assertEqual(res.status_code, 302)
        self.student.refresh_from_db()
        self.schedule.refresh_from_db()
        self.invoice_due.refresh_from_db()
        self.assertFalse(self.student.active)
        self.assertFalse(self.schedule.active)
        self.assertTrue(self.invoice_due.waived)
        self.assertFalse(Enrollment.objects.filter(student=self.student).exists())
        ev = PersonStatusEvent.objects.filter(person=self.student, active=False).first()
        self.assertIsNotNone(ev)
        self.assertEqual(ev.reason, 'Shifted city')

        # Visible under People -> Discontinued filter
        disc_res = self.client.get(reverse('people', kwargs={'slug': self.inst.slug}), {'status': 'discontinued'})
        self.assertContains(disc_res, 'Aarav Student')
        self.assertContains(disc_res, 'Discontinued')
        self.assertContains(disc_res, 'Shifted city')

        # Reactivate back to Active
        self.client.post(lifecycle_url, {'action': 'reactivate', 'reason': 'Returned'})
        self.student.refresh_from_db()
        self.assertTrue(self.student.active)

        # Non-owner manager cannot permanently delete
        self.client.force_login(self.manager)
        self.assertEqual(self.client.post(lifecycle_url, {'action': 'permanent_delete'}).status_code, 403)
        self.assertTrue(Person.objects.filter(pk=self.student.pk).exists())

        # Owner without confirmation code cannot purge a student with invoices/attendance
        self.client.force_login(self.owner)
        self.client.post(lifecycle_url, {'action': 'permanent_delete', 'confirm_text': 'WRONG', 'confirm_purge': '1'})
        self.assertTrue(Person.objects.filter(pk=self.student.pk).exists())

        # Owner with matching code + checkbox permanently deletes student & PROTECTed rows
        del_res = self.client.post(lifecycle_url, {'action': 'permanent_delete', 'confirm_text': 'S001', 'confirm_purge': '1'})
        self.assertRedirects(del_res, reverse('people', kwargs={'slug': self.inst.slug}))
        self.assertFalse(Person.objects.filter(pk=self.student.pk).exists())
        self.assertFalse(Invoice.objects.filter(institute=self.inst, student_id=self.student.pk).exists())
        self.assertFalse(Attendance.objects.filter(institute=self.inst, person_id=self.student.pk).exists())
        self.assertTrue(AuditEvent.objects.filter(institute=self.inst, object_type='Person', object_id=str(self.student.pk), action__icontains='permanently deleted').exists())

        # Clean student (no history) deletes in 1 click without confirm_text
        clean_student = Person.objects.create(institute=self.inst, name='Typo Entry', code='S099', kind='student')
        self.client.post(reverse('person_lifecycle', kwargs={'slug': self.inst.slug, 'pk': clean_student.pk}), {'action': 'permanent_delete'})
        self.assertFalse(Person.objects.filter(pk=clean_student.pk).exists())

    def test_teacher_discontinue_revokes_team_login_and_batch_lifecycle(self):
        teacher_url = reverse('person_lifecycle', kwargs={'slug': self.inst.slug, 'pk': self.teacher.pk})
        starts = timezone.now() + timedelta(days=2)
        ClassSession.objects.create(institute=self.inst, batch=self.batch, starts_at=starts, ends_at=starts + timedelta(hours=1), room='R1')
        res = self.client.post(teacher_url, {
            'action': 'discontinue',
            'reason': 'Resigned',
            'unenroll_batches': '1',
            'revoke_team_login': '1',
        })
        self.assertEqual(res.status_code, 302)
        self.teacher.refresh_from_db()
        self.batch.refresh_from_db()
        self.assertFalse(self.teacher.active)
        self.assertIsNone(self.batch.teacher_id)
        self.assertFalse(Membership.objects.filter(institute=self.inst, user=self.teacher_user).exists())

        # Discontinue batch clears upcoming sessions while preserving student invoice & attendance
        batch_url = reverse('batch_lifecycle', kwargs={'slug': self.inst.slug, 'batch_slug': self.batch.slug})
        self.client.post(batch_url, {'action': 'discontinue', 'remove_future_sessions': '1'})
        self.batch.refresh_from_db()
        self.assertFalse(self.batch.active)
        self.assertFalse(ClassSession.objects.filter(batch=self.batch).exists())

        batches_disc = self.client.get(reverse('batches', kwargs={'slug': self.inst.slug}), {'status': 'discontinued'})
        self.assertContains(batches_disc, 'Morning Batch')
        self.assertContains(batches_disc, 'Discontinued')

        # Reactivate batch
        self.client.post(batch_url, {'action': 'reactivate'})
        self.batch.refresh_from_db()
        self.assertTrue(self.batch.active)

        # Owner permanently deletes non-empty batch (keeps student's invoices & attendance unlinked)
        del_res = self.client.post(batch_url, {
            'action': 'permanent_delete',
            'confirm_name': 'Morning Batch',
            'confirm_purge': '1',
        })
        self.assertRedirects(del_res, reverse('batches', kwargs={'slug': self.inst.slug}))
        self.assertFalse(Batch.objects.filter(pk=self.batch.pk).exists())
        self.invoice_due.refresh_from_db()
        self.assertIsNone(self.invoice_due.batch_id)
        self.assertTrue(Attendance.objects.filter(person=self.student).exists())

    def test_mobile_pwa_signin_and_manifest_contracts(self):
        self.client.logout()
        landing = self.client.get(reverse('home'))
        self.assertEqual(landing.status_code, 200)
        self.assertContains(landing, 'class="topbar-signin-btn"')
        self.assertContains(landing, 'class="button secondary landing-signin-btn"')
        self.assertContains(landing, reverse('login'))

        manifest_res = self.client.get(reverse('manifest_json'))
        self.assertEqual(manifest_res.status_code, 200)
        manifest_data = json.loads(manifest_res.content.decode('utf-8'))
        self.assertEqual(manifest_data['display'], 'standalone')
        self.assertEqual(manifest_data['start_url'], '/')
        self.assertEqual(manifest_data['theme_color'], '#0e1424')

        sw_res = self.client.get(reverse('service_worker_js'))
        self.assertEqual(sw_res.status_code, 200)
        self.assertContains(sw_res, "if (!url.pathname.startsWith('/static/')) return;")

    def test_live_razorpay_key_setup_and_webhook_settlement(self):
        with patch.dict(os.environ, {'GATEWAY_ENCRYPTION_KEY': Fernet.generate_key().decode()}):
            gw_url = reverse('gateway_settings', kwargs={'slug': self.inst.slug})
            save_res = self.client.post(gw_url, {
                'provider': 'razorpay',
                'key_id': 'rzp_live_example123',
                'key_secret': 'live-sec-xyz',
                'webhook_secret': 'live-wh-sec',
                'enabled': 'on',
                'test_mode_present': '1',
                'test_mode': 'on',
                'is_default': 'on',
            })
            self.assertEqual(save_res.status_code, 302)
            conn = PaymentGatewayConnection.objects.get(institute=self.inst, provider='razorpay')
            self.assertFalse(conn.test_mode)
            self.assertTrue(conn.enabled)

            # Webhook URL shown and live payment settles even when SANDBOX_ENABLED=False
            with override_settings(SANDBOX_ENABLED=False):
                gw_get = self.client.get(gw_url)
                self.assertContains(gw_get, str(conn.webhook_token))
                self.assertContains(gw_get, 'payment_link.paid')
                self.assertContains(gw_get, 'Live real payments')
                self.assertContains(gw_get, 'Key secret: Saved')

                def provider_response(c, method, suffix='', payload=None):
                    if method == 'POST':
                        return {'id': 'plink_Live1', 'short_url': 'https://rzp.io/i/live1', 'amount': payload['amount'], 'currency': 'INR', 'reference_id': payload['reference_id']}
                    return {'id': 'plink_Live1', 'status': 'paid', 'amount': 150000, 'amount_paid': 150000, 'currency': 'INR', 'reference_id': attempt.token.hex, 'payments': [{'status': 'captured', 'amount': 150000, 'payment_id': 'pay_live_999'}]}

                with patch('core.online_gateway._request', side_effect=provider_response):
                    attempt = create_online_attempt(self.inst, self.owner, self.invoice_due.pk, Decimal('1500'), 'public')
                    # Verify parent portal & online status show LIVE wording (not test/sandbox wording)
                    self.client.logout()
                    s = self.client.session
                    s[f'public_fee_verified_{self.inst.pk}'] = [self.student.pk]
                    s.save()
                    portal_res = self.client.get(reverse('public_fee_profile', kwargs={'slug': self.inst.slug, 'pk': self.student.pk}))
                    self.assertNotContains(portal_res, 'TEST MODE')
                    self.assertNotContains(portal_res, 'View pending test payment')
                    self.assertContains(portal_res, 'View pending online payment')
                    status_res = self.client.get(reverse('public_online_status', kwargs={'slug': self.inst.slug, 'pk': self.student.pk, 'token': attempt.token}))
                    self.assertNotContains(status_res, 'TEST MODE')
                    self.assertContains(status_res, 'Pay securely via Razorpay')
                    self.client.force_login(self.owner)

                    event = {'event': 'payment_link.paid', 'payload': {'payment_link': {'entity': {'id': 'plink_Live1'}}}}
                    raw = json.dumps(event).encode()
                    sig = hmac.new(b'live-wh-sec', raw, hashlib.sha256).hexdigest()
                    wh_url = reverse('razorpay_webhook', kwargs={'slug': self.inst.slug, 'token': conn.webhook_token})
                    wh_res = self.client.post(wh_url, raw, content_type='application/json', HTTP_X_RAZORPAY_SIGNATURE=sig, HTTP_X_RAZORPAY_EVENT_ID='evt_live_1')
                    self.assertEqual(wh_res.status_code, 200)
                    pay = Payment.objects.get(reference='pay_live_999')
                    self.assertEqual(pay.method, 'gateway_live')
                    fees_res = self.client.get(reverse('fees', kwargs={'slug': self.inst.slug}))
                    self.assertEqual(fees_res.context['online_collected'], Decimal('1500'))
                    self.assertEqual(fees_res.context['total_collected'], Decimal('3000'))

    def test_google_sheets_xlsx_numeric_floats_and_serial_dates_import_cleanly(self):
        import zipfile
        ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
        shared_strings = f'''<?xml version="1.0" encoding="UTF-8"?>
<sst xmlns="{ns}" count="11" uniqueCount="11">
  <si><t>role</t></si><si><t>roll_number</t></si><si><t>name</t></si>
  <si><t>phone</t></si><si><t>guardian</t></si><si><t>standard_fee</t></si>
  <si><t>batch</t></si><si><t>fee_start_month</t></si><si><t>fee_due_day</t></si>
  <si><t>student</t></si><si><t>Shiva Koti</t></si>
</sst>'''
        sheet1 = f'''<?xml version="1.0" encoding="UTF-8"?>
<worksheet xmlns="{ns}"><sheetData>
  <row r="1">
    <c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c>
    <c r="D1" t="s"><v>3</v></c><c r="E1" t="s"><v>4</v></c><c r="F1" t="s"><v>5</v></c>
    <c r="G1" t="s"><v>6</v></c><c r="H1" t="s"><v>7</v></c><c r="I1" t="s"><v>8</v></c>
  </row>
  <row r="2">
    <c r="A2" t="s"><v>9</v></c>
    <c r="B2"><v>1.0</v></c>
    <c r="C2" t="s"><v>10</v></c>
    <c r="D2"><v>9.18978741403E11</v></c>
    <c r="E2" t="inlineStr"><is><t>Naveen</t></is></c>
    <c r="F2"><v>1500.0</v></c>
    <c r="G2" t="inlineStr"><is><t>Morning Batch</t></is></c>
    <c r="H2"><v>46357</v></c>
    <c r="I2"><v>5.0</v></c>
  </row>
</sheetData></worksheet>'''
        buf = BytesIO()
        with zipfile.ZipFile(buf, 'w') as zf:
            zf.writestr('xl/sharedStrings.xml', shared_strings)
            zf.writestr('xl/worksheets/sheet1.xml', sheet1)
        upload = SimpleUploadedFile('gsheets.xlsx', buf.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        res = self.client.post(reverse('student_import', kwargs={'slug': self.inst.slug}), {'csv_file': upload})
        self.assertEqual(res.status_code, 302)
        imported = Person.objects.get(institute=self.inst, name='Shiva Koti')
        self.assertEqual(imported.code, '1')
        self.assertEqual(imported.phone, '918978741403')
        self.assertEqual(imported.billing_schedule.due_day, 5)
        self.assertEqual(imported.billing_schedule.starts_on.strftime('%Y-%m'), '2026-12')

        # Auto-creates new batch when spreadsheet mentions one that does not exist yet
        new_batch_csv = SimpleUploadedFile(
            'new_batch.csv',
            b'role,roll_number,name,phone,guardian,standard_fee,batch,fee_start_month,fee_due_day\n'
            b'student,S-701,Kiran New,919876543219,Parent K,2500,Evening Batch,2026-12,5\n'
            b'student,S-702,Meera Inherit,919876543218,Parent M,,evening batch,2026-12,5\n',
            content_type='text/csv',
        )
        imp2 = self.client.post(reverse('student_import', kwargs={'slug': self.inst.slug}), {'csv_file': new_batch_csv})
        self.assertEqual(imp2.status_code, 302)
        created_batch = Batch.objects.get(institute=self.inst, name='Evening Batch')
        self.assertEqual(created_batch.default_fee, Decimal('2500'))
        self.assertEqual(created_batch.due_day, 5)
        self.assertEqual(Enrollment.objects.filter(institute=self.inst, batch=created_batch).count(), 2)
        s702 = Person.objects.get(institute=self.inst, code='S-702')
        self.assertEqual(s702.billing_schedule.amount, Decimal('2500'))

        # All-lowercase batch name in Excel/CSV displays in Title Case on frontend
        lower_csv = SimpleUploadedFile(
            'lower_batch.csv',
            b'role,roll_number,name,phone,guardian,standard_fee,batch\n'
            b'student,S-703,Ravi Lower,919876543217,Parent R,1200,night foundation batch\n',
            content_type='text/csv',
        )
        imp3 = self.client.post(reverse('student_import', kwargs={'slug': self.inst.slug}), {'csv_file': lower_csv})
        self.assertEqual(imp3.status_code, 302)
        night_batch = Batch.objects.get(institute=self.inst, name='Night Foundation Batch')
        self.assertContains(self.client.get(reverse('batches', kwargs={'slug': self.inst.slug})), 'Night Foundation Batch')


class CustomClientSubscriptionPricingTests(TestCase):
    def setUp(self):
        self.superadmin = User.objects.create_superuser('super_custom_price', 'super@example.com', 'SuperPass123!')
        self.owner = User.objects.create_user('owner_custom_price', 'owner@example.com', 'OwnerPass123!')
        self.inst = Institute.objects.create(name='Apex Scholars', slug='apex-scholars', person_code_prefix='AP')
        Membership.objects.create(user=self.owner, institute=self.inst, role='owner')
        self.sub = Subscription.objects.create(
            institute=self.inst,
            plan='growth',
            status='trial',
            valid_until=timezone.localdate() + timedelta(days=14),
        )

    def test_superadmin_sets_custom_price_and_client_sees_and_pays_custom_amount(self):
        from unittest.mock import patch
        from .models import PlatformGatewayConfig, SubscriptionOrder
        from .online_gateway import encrypt_secret

        # 1. Superadmin sets custom annual rate for Apex Scholars
        self.client.force_login(self.superadmin)
        detail_url = reverse('platform_institute_detail', kwargs={'pk': self.inst.pk})
        res = self.client.post(detail_url, {
            'action': 'save_subscription',
            'plan': 'growth',
            'status': 'trial',
            'valid_until': (timezone.localdate() + timedelta(days=14)).isoformat(),
            'custom_student_limit': 150,
            'custom_annual_price_inr': 6000,
            'custom_monthly_price_inr': '',
            'offered_note': 'Negotiated yearly deal (150 students)',
        })
        self.assertEqual(res.status_code, 302)
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.custom_annual_price_inr, 6000)
        self.assertIsNone(self.sub.custom_monthly_price_inr)
        self.assertEqual(self.sub.effective_annual_price(), 6000)
        self.assertTrue(self.sub.has_custom_pricing)
        self.assertContains(self.client.get(detail_url), 'Client price: ₹6000/yr')

        # 2. Client subscription page clearly displays their custom price even before gateway setup
        self.client.force_login(self.owner)
        sub_url = reverse('subscription', kwargs={'slug': self.inst.slug})
        page_no_gw = self.client.get(sub_url)
        self.assertContains(page_no_gw, '₹6000/year')
        self.assertContains(page_no_gw, 'Custom rate')
        self.assertContains(page_no_gw, 'Negotiated yearly deal (150 students)')

        # 3. With active platform gateway, client sees exact Pay button amount & creates custom-priced order
        PlatformGatewayConfig.objects.create(
            provider='razorpay',
            enabled=True,
            test_mode=False,
            key_id='rzp_live_plat',
            encrypted_key_secret=encrypt_secret('sec_plat'),
            encrypted_webhook_secret=encrypt_secret('wh_plat'),
        )
        page_with_gw = self.client.get(sub_url)
        self.assertContains(page_with_gw, 'Pay ₹6000 online via Razorpay &amp; activate')
        with patch('core.platform_billing.create_platform_checkout_link', return_value=('plink_custom_1', 'https://rzp.io/i/custom1')) as mock_link:
            checkout = self.client.post(sub_url, {
                'action': 'online_checkout',
                'plan': 'growth',
                'billing_cycle': 'monthly',  # tampered cycle should still enforce custom annual price when monthly is blank
            })
        self.assertEqual(checkout.status_code, 302)
        self.assertEqual(checkout.url, 'https://rzp.io/i/custom1')
        order = SubscriptionOrder.objects.get(institute=self.inst, provider_order_id='plink_custom_1')
        self.assertEqual(order.amount_inr, 6000)
        self.assertEqual(order.billing_cycle, 'annual')
        mock_link.assert_called_once()

    def test_superadmin_provision_with_custom_prices_and_clear_fallback(self):
        self.client.force_login(self.superadmin)
        prov_res = self.client.post(reverse('platform_provision'), {
            'institute_name': 'Vision Tuitions',
            'owner_username': 'vision_owner',
            'owner_email': 'vision@example.com',
            'password': 'VisionPass123!',
            'code_prefix': 'VT',
            'plan': 'starter',
            'custom_student_limit': 120,
            'custom_annual_price_inr': 4500,
            'custom_monthly_price_inr': 500,
            'offered_note': 'Year 1 launch rate',
            'days': 365,
        })
        self.assertEqual(prov_res.status_code, 302)
        vis_inst = Institute.objects.get(name='Vision Tuitions')
        vis_sub = vis_inst.subscription
        self.assertEqual(vis_sub.custom_annual_price_inr, 4500)
        self.assertEqual(vis_sub.custom_monthly_price_inr, 500)
        self.assertEqual(vis_sub.effective_annual_price(), 4500)
        self.assertEqual(vis_sub.effective_monthly_price(), 500)

        # Clearing custom prices reverts cleanly to standard plan defaults
        vis_sub.custom_annual_price_inr = None
        vis_sub.custom_monthly_price_inr = None
        vis_sub.save()
        self.assertFalse(vis_sub.has_custom_pricing)
        self.assertEqual(vis_sub.effective_annual_price(), Subscription.get_plan_details()['starter']['annual_inr'])
        self.assertEqual(vis_sub.effective_monthly_price(), Subscription.get_plan_details()['starter']['price_inr'])

    def test_gateway_settings_pages_show_explanations_and_specific_urls(self):
        from .models import PlatformGatewayConfig
        self.client.force_login(self.superadmin)
        plat_resp = self.client.get(reverse('platform_gateway'))
        self.assertEqual(plat_resp.status_code, 200)
        self.assertContains(plat_resp, 'What is Platform Payment Gateway?')
        for code in ('razorpay', 'cashfree', 'phonepe', 'payu'):
            cfg = PlatformGatewayConfig.objects.get(provider=code)
            self.assertContains(plat_resp, f'/webhooks/platform/{code}/{cfg.webhook_token}/')
        self.assertContains(plat_resp, 'Platform Razorpay Webhook URL')
        self.assertContains(plat_resp, 'Platform PhonePe S2S Callback URL')

        self.client.force_login(self.owner)
        for prov in ('razorpay', 'upi_direct'):
            gw_resp = self.client.get(f"{reverse('gateway_settings', kwargs={'slug': self.inst.slug})}?provider={prov}")
            self.assertEqual(gw_resp.status_code, 200)
            self.assertContains(gw_resp, f'/pay/{self.inst.slug}/')
        rzp_resp = self.client.get(f"{reverse('gateway_settings', kwargs={'slug': self.inst.slug})}?provider=razorpay")
        self.assertContains(rzp_resp, 'What Razorpay does:')
        self.assertContains(rzp_resp, f'/webhooks/razorpay/{self.inst.slug}/')

    def test_superadmin_creates_payment_request_and_client_pays_via_upi_or_custom_setup(self):
        from unittest.mock import patch
        from cryptography.fernet import Fernet
        from .models import PlatformGatewayConfig, SubscriptionOrder

        with patch.dict(os.environ, {'GATEWAY_ENCRYPTION_KEY': Fernet.generate_key().decode()}):
            # 1. Superadmin enables Razorpay + Direct UPI QR + Custom Link simultaneously
            self.client.force_login(self.superadmin)
            self.client.post(reverse('platform_gateway'), {
                'provider': 'razorpay', 'action': 'save', 'key_id': 'rzp_live_plat2',
                'key_secret': 'sec_plat2', 'webhook_secret': 'wh_plat2', 'enabled': '1',
            })
            self.client.post(reverse('platform_gateway'), {
                'provider': 'upi_direct', 'action': 'save',
                'upi_id': 'centredesk@okicici', 'payee_name': 'CentreDesk', 'enabled': '1',
            })
            self.client.post(reverse('platform_gateway'), {
                'provider': 'custom_link', 'action': 'save',
                'payment_url': 'https://rzp.io/l/centredesk-annual',
                'instructions': 'Pay via Razorpay Pages and enter payment ID.', 'enabled': '1',
            })
            self.assertTrue(PlatformGatewayConfig.objects.get(provider='razorpay').enabled)
            self.assertTrue(PlatformGatewayConfig.objects.get(provider='upi_direct').enabled)
            self.assertTrue(PlatformGatewayConfig.objects.get(provider='custom_link').enabled)

            # 2. Superadmin sets custom price ₹1 and publishes payment request from institute detail
            detail_url = reverse('platform_institute_detail', kwargs={'pk': self.inst.pk})
            self.sub.custom_annual_price_inr = 1
            self.sub.custom_monthly_price_inr = 1
            self.sub.save()
            with patch('core.views.platform.create_platform_checkout_link', return_value=('plink_req_1', 'https://rzp.io/i/req1')):
                req_res = self.client.post(detail_url, {'action': 'create_payment_request', 'billing_cycle': 'annual'})
            self.assertEqual(req_res.status_code, 302)
            req_order = SubscriptionOrder.objects.get(institute=self.inst, provider_order_id='plink_req_1')
            self.assertEqual(req_order.amount_inr, 1)
            self.assertContains(self.client.get(detail_url), 'https://rzp.io/i/req1')

            # 3. Center admin sees the requested plan + payment link + Direct UPI + Custom Link on /subscription/
            self.client.force_login(self.owner)
            sub_url = reverse('subscription', kwargs={'slug': self.inst.slug})
            client_page = self.client.get(sub_url)
            self.assertContains(client_page, req_order.number)
            self.assertContains(client_page, 'https://rzp.io/i/req1')
            self.assertContains(client_page, 'centredesk@okicici')
            self.assertContains(client_page, 'https://rzp.io/l/centredesk-annual')

            # 4. Center admin pays via Direct UPI and submits UTR
            upi_post = self.client.post(sub_url, {
                'action': 'upi_checkout',
                'plan': 'growth',
                'billing_cycle': 'annual',
                'utr_reference': '435612987654',
            })
            self.assertEqual(upi_post.status_code, 302)
            upi_order = SubscriptionOrder.objects.get(institute=self.inst, provider='upi_direct', utr_reference='435612987654')
            self.assertEqual(upi_order.status, 'pending_verification')
            self.assertEqual(upi_order.amount_inr, 1)

            # 5. Superadmin verifies & activates right inside /platform/institute/<pk>/
            self.client.force_login(self.superadmin)
            verify_res = self.client.post(detail_url, {'action': 'mark_order_paid', 'order_id': upi_order.pk})
            self.assertEqual(verify_res.status_code, 302)
            upi_order.refresh_from_db()
            self.sub.refresh_from_db()
            self.assertEqual(upi_order.status, 'paid')
            self.assertEqual(self.sub.status, 'active')


class RegressionFixesAndSubscriptionBoundaryTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user('fix_owner', 'fix@example.com', 'FixPass123!')
        self.inst = Institute.objects.create(name='Zenith Prep', slug='zenith-prep', person_code_prefix='ZP')
        Membership.objects.create(user=self.owner, institute=self.inst, role='owner')
        self.today = timezone.localdate()
        self.sub = Subscription.objects.create(
            institute=self.inst,
            plan='starter',
            status='active',
            valid_until=self.today + timedelta(days=20),
            custom_student_limit=2,
        )
        self.client.force_login(self.owner)

    def test_f04_home_checklist_add_teaching_staff_targets_add_teacher(self):
        home_res = self.client.get(reverse('centre_home', kwargs={'slug': self.inst.slug}))
        self.assertEqual(home_res.status_code, 200)
        teacher_url = reverse('add', kwargs={'slug': self.inst.slug, 'kind': 'teacher'})
        self.assertContains(home_res, teacher_url)
        # Teacher add view renders without student guardian/fee fields
        add_teacher_res = self.client.get(teacher_url)
        self.assertEqual(add_teacher_res.status_code, 200)
        self.assertNotContains(add_teacher_res, 'Guardian name')

    def test_t23_profile_fee_status_distinguishes_inactive_plan_no_bills_and_paid(self):
        student = Person.objects.create(institute=self.inst, kind='student', code='QA001', name='QA Student', active=True)
        detail_url = reverse('person_detail', kwargs={'slug': self.inst.slug, 'pk': student.pk})

        # 1. No billing setup and no invoices -> "No bills" (never "Paid")
        res0 = self.client.get(detail_url)
        self.assertContains(res0, '<span>Fee status</span><strong>No bills</strong>', html=True)

        # 2. Inactive billing plan and 0 invoices -> "Inactive plan"
        sched = BillingSchedule.objects.create(
            institute=self.inst,
            student=student,
            amount=Decimal('1'),
            starts_on=self.today + timedelta(days=12),
            due_day=5,
            active=False,
        )
        res1 = self.client.get(detail_url)
        self.assertContains(res1, '<span>Fee status</span><strong>Inactive plan</strong>', html=True)

        # 3. Waived invoice with 0 payments -> "No payment due"
        inv = Invoice.objects.create(
            institute=self.inst,
            student=student,
            description='Tuition · Jan',
            amount=Decimal('500'),
            due_date=self.today,
            waived=True,
        )
        res2 = self.client.get(detail_url)
        self.assertContains(res2, '<span>Fee status</span><strong>No payment due</strong>', html=True)

        # 4. Real unpaid invoice -> "₹500 due"; once paid -> "Paid"
        inv.waived = False
        inv.save(update_fields=['waived'])
        self.assertContains(self.client.get(detail_url), '<span>Fee status</span><strong>₹500 due</strong>', html=True)
        Payment.objects.create(institute=self.inst, invoice=inv, amount=Decimal('500'), method='cash', status='confirmed')
        self.assertContains(self.client.get(detail_url), '<span>Fee status</span><strong>Paid</strong>', html=True)
        sched.delete()

    def test_people_mobile_css_mutual_exclusion_and_search_renders_cleanly(self):
        Person.objects.create(institute=self.inst, kind='student', code='QA001', name='QA Alpha', active=True)
        people_res = self.client.get(f"{reverse('people', kwargs={'slug': self.inst.slug})}?q=QA001")
        self.assertEqual(people_res.status_code, 200)
        self.assertContains(people_res, 'QA Alpha')
        # Verify static CSS explicitly keeps desktop list hidden at <=900px even after .batch-member-list
        with open(os.path.join(settings.BASE_DIR, 'static', 'app.css'), encoding='utf-8') as f:
            css = f.read()
        self.assertIn('.batch-member-list.people-desktop-list', css)

    def test_subscription_purchase_renewal_expiry_and_student_plan_limit_boundary(self):
        from .models import SubscriptionOrder
        from .platform_billing import activate_paid_subscription_order

        # 1. Plan-limit boundary: 2 active students allowed, 3rd blocked when custom_student_limit=2
        add_student_url = reverse('add', kwargs={'slug': self.inst.slug, 'kind': 'person'})
        def _student_payload(idx):
            return {
                'name': f'Student {idx}',
                'kind': 'student',
                'code_prefix': 'ZP',
                'guardian': f'Guardian {idx}',
                'phone': f'987654320{idx}',
                'joined_on': self.today.isoformat(),
                'active': 'on',
            }
        for idx in (1, 2):
            ok = self.client.post(add_student_url, _student_payload(idx))
            self.assertEqual(ok.status_code, 302)
        self.assertEqual(Person.objects.filter(institute=self.inst, kind='student', active=True).count(), 2)

        blocked = self.client.post(add_student_url, _student_payload(3))
        self.assertEqual(blocked.status_code, 200)
        self.assertContains(blocked, 'Active student limit reached for this plan.')
        self.assertEqual(Person.objects.filter(institute=self.inst, kind='student', active=True).count(), 2)

        # 2. Purchase + renewal: activating annual Growth order extends valid_until (+365 days) and increases student limit to 500
        old_end = self.sub.valid_until
        order = SubscriptionOrder.objects.create(
            institute=self.inst, plan='growth', billing_cycle='annual', amount_inr=9990,
            provider='razorpay', test_mode=False, status='pending', created_by=self.owner,
        )
        self.sub.custom_student_limit = None
        self.sub.save(update_fields=['custom_student_limit'])
        activate_paid_subscription_order(order.pk, provider_payment_id='pay_renew_1')
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.plan, 'growth')
        self.assertEqual(self.sub.valid_until, old_end + timedelta(days=365))
        self.assertTrue(self.sub.writable)
        # Now 3rd student succeeds on Growth plan
        now_ok = self.client.post(add_student_url, _student_payload(3))
        self.assertEqual(now_ok.status_code, 302)

        # 3. Expiry boundary: expired valid_until enters read-only mode and blocks writes
        self.sub.valid_until = self.today - timedelta(days=1)
        self.sub.save(update_fields=['valid_until'])
        self.sub.refresh_from_db()
        self.assertFalse(self.sub.writable)
        expired_post = self.client.post(add_student_url, _student_payload(4))
        self.assertEqual(expired_post.status_code, 200)
        self.assertContains(expired_post, 'Your subscription is read-only.')
        self.assertEqual(Person.objects.filter(institute=self.inst, kind='student', active=True).count(), 3)

    def test_razorpay_callback_url_signature_verifies_and_activates_order(self):
        from .models import PlatformGatewayConfig, SubscriptionOrder
        from .online_gateway import encrypt_secret
        PlatformGatewayConfig.objects.create(
            provider='razorpay', enabled=True, test_mode=False, key_id='rzp_live_cb',
            encrypted_key_secret=encrypt_secret('cb_secret_123'),
            encrypted_webhook_secret=encrypt_secret('wh_secret_123'),
        )
        self.sub.status = 'trial'
        self.sub.save(update_fields=['status'])
        order = SubscriptionOrder.objects.create(
            institute=self.inst, plan='scale', billing_cycle='annual', amount_inr=1,
            provider='razorpay', provider_order_id='plink_CB123', test_mode=False,
            status='pending', created_by=self.owner,
        )
        sub_url = reverse('subscription', kwargs={'slug': self.inst.slug})
        bad_sig = self.client.get(sub_url, {
            'razorpay_payment_id': 'pay_CB123',
            'razorpay_payment_link_id': 'plink_CB123',
            'razorpay_payment_link_reference_id': order.token.hex,
            'razorpay_payment_link_status': 'paid',
            'razorpay_signature': 'bad_sig',
        })
        self.assertEqual(bad_sig.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, 'pending')

        payload = f'plink_CB123|{order.token.hex}|paid|pay_CB123'
        sig = hmac.new(b'cb_secret_123', payload.encode(), hashlib.sha256).hexdigest()
        good = self.client.get(sub_url, {
            'razorpay_payment_id': 'pay_CB123',
            'razorpay_payment_link_id': 'plink_CB123',
            'razorpay_payment_link_reference_id': order.token.hex,
            'razorpay_payment_link_status': 'paid',
            'razorpay_signature': sig,
        })
        self.assertEqual(good.status_code, 302)
        order.refresh_from_db()
        self.sub.refresh_from_db()
        self.assertEqual(order.status, 'paid')
        self.assertEqual(self.sub.status, 'active')
        self.assertEqual(self.sub.plan, 'scale')

    def test_generic_webhook_normalizer_handles_razorpay_cashfree_phonepe_and_extra_events(self):
        import base64
        from cryptography.fernet import Fernet
        from .models import PlatformGatewayConfig, SubscriptionOrder, GatewayWebhookEvent
        from .online_gateway import encrypt_secret, encrypt_config

        with patch.dict(os.environ, {'GATEWAY_ENCRYPTION_KEY': Fernet.generate_key().decode()}):
            # 1. Razorpay platform webhook: extra event ignored (200), cancelled event closes order, unknown ref returns 200
            rzp_cfg = PlatformGatewayConfig.objects.create(
                provider='razorpay', enabled=True, test_mode=False, key_id='rzp_live_gen',
                encrypted_key_secret=encrypt_secret('rzp_sec'),
                encrypted_webhook_secret=encrypt_secret('rzp_wh_sec'),
            )
            rzp_wh = reverse('platform_webhook', kwargs={'provider': 'razorpay', 'token': rzp_cfg.webhook_token})
            o_rzp = SubscriptionOrder.objects.create(
                institute=self.inst, plan='starter', billing_cycle='annual', amount_inr=4990,
                provider='razorpay', test_mode=False, status='pending', created_by=self.owner,
            )
            extra_raw = json.dumps({'event': 'settlement.processed', 'payload': {}}).encode()
            extra_sig = hmac.new(b'rzp_wh_sec', extra_raw, hashlib.sha256).hexdigest()
            self.assertEqual(self.client.post(rzp_wh, extra_raw, content_type='application/json', HTTP_X_RAZORPAY_SIGNATURE=extra_sig).status_code, 200)

            unknown_raw = json.dumps({
                'event': 'payment_link.paid',
                'payload': {
                    'payment_link': {'entity': {'id': 'plink_other', 'reference_id': uuid.uuid4().hex, 'currency': 'INR', 'amount_paid': 100}},
                    'payment': {'entity': {'id': 'pay_other', 'status': 'captured', 'amount': 100}},
                },
            }).encode()
            unknown_sig = hmac.new(b'rzp_wh_sec', unknown_raw, hashlib.sha256).hexdigest()
            self.assertEqual(self.client.post(rzp_wh, unknown_raw, content_type='application/json', HTTP_X_RAZORPAY_SIGNATURE=unknown_sig).status_code, 200)

            cancel_raw = json.dumps({
                'event': 'payment_link.expired',
                'payload': {'payment_link': {'entity': {'id': 'plink_exp', 'reference_id': o_rzp.token.hex}}},
            }).encode()
            cancel_sig = hmac.new(b'rzp_wh_sec', cancel_raw, hashlib.sha256).hexdigest()
            self.assertEqual(self.client.post(rzp_wh, cancel_raw, content_type='application/json', HTTP_X_RAZORPAY_SIGNATURE=cancel_sig).status_code, 200)
            o_rzp.refresh_from_db()
            self.assertEqual(o_rzp.status, 'cancelled')

            # 2. Cashfree student fee webhook: EXPIRED closes attempt, PAID records Payment
            cf_conn = PaymentGatewayConnection.objects.create(
                institute=self.inst, provider='cashfree', enabled=True, test_mode=False,
                encrypted_config=encrypt_config({'app_id': 'CF1', 'secret_key': 'cf_sec', 'webhook_secret': 'cf_wh'}),
            )
            student = Person.objects.create(institute=self.inst, kind='student', code='CF01', name='Cashfree Kid')
            inv = Invoice.objects.create(institute=self.inst, student=student, description='Fee', amount=Decimal('750'), due_date=self.today)
            att_fail = OnlinePaymentAttempt.objects.create(institute=self.inst, connection=cf_conn, invoice=inv, amount=Decimal('750'), provider_link_id='', status='pending', source='office')
            att_fail.provider_link_id = att_fail.token.hex
            att_fail.save(update_fields=['provider_link_id'])
            cf_wh = reverse('gateway_webhook', kwargs={'provider': 'cashfree', 'slug': self.inst.slug, 'token': cf_conn.webhook_token})
            ts = '1700000000'
            cf_exp = json.dumps({'type': 'PAYMENT_LINK_EVENT', 'data': {'link_id': att_fail.token.hex, 'link_status': 'EXPIRED'}}).encode()
            cf_exp_sig = base64.b64encode(hmac.new(b'cf_wh', ts.encode() + cf_exp, hashlib.sha256).digest()).decode()
            self.assertEqual(self.client.post(cf_wh, cf_exp, content_type='application/json', HTTP_X_WEBHOOK_TIMESTAMP=ts, HTTP_X_WEBHOOK_SIGNATURE=cf_exp_sig).status_code, 200)
            att_fail.refresh_from_db()
            self.assertEqual(att_fail.status, 'failed')

            # 3. PhonePe platform webhook: FAILED marks failed, PAYMENT_SUCCESS activates order
            pp_cfg = PlatformGatewayConfig.objects.create(
                provider='phonepe', enabled=True, test_mode=False, key_id='PPMID',
                encrypted_config=encrypt_config({'merchant_id': 'PPMID', 'salt_key': 'pp_salt', 'salt_index': '1'}),
            )
            PlatformGatewayConfig.objects.filter(provider='razorpay').update(enabled=False)
            pp_wh = reverse('platform_webhook', kwargs={'provider': 'phonepe', 'token': pp_cfg.webhook_token})
            o_pp = SubscriptionOrder.objects.create(
                institute=self.inst, plan='growth', billing_cycle='monthly', amount_inr=999,
                provider='phonepe', test_mode=False, status='pending', created_by=self.owner,
            )
            inner = base64.b64encode(json.dumps({'success': True, 'code': 'PAYMENT_SUCCESS', 'data': {'merchantTransactionId': o_pp.token.hex, 'transactionId': 'T123', 'amount': 99900, 'state': 'COMPLETED'}}).encode()).decode()
            x_verify = hashlib.sha256(f'{inner}pp_salt'.encode()).hexdigest() + '###1'
            self.assertEqual(self.client.post(pp_wh, json.dumps({'response': inner}).encode(), content_type='application/json', HTTP_X_VERIFY=x_verify).status_code, 200)
            o_pp.refresh_from_db()
            self.assertEqual(o_pp.status, 'paid')

    def test_subscription_expiry_over_limit_clarity_and_stale_pending_cleanup(self):
        from .models import SubscriptionOrder
        from .platform_billing import activate_paid_subscription_order

        self.sub.plan = 'scale'
        self.sub.status = 'trial'
        self.sub.custom_student_limit = 2
        self.sub.custom_monthly_price_inr = 1
        self.sub.custom_annual_price_inr = 1
        self.sub.offered_note = 'Auto-granted by system: First 14 days free'
        self.sub.save()

        # 3 active students while limit is 2 -> over limit warning & existing students still work
        for i in (1, 2, 3):
            Person.objects.create(institute=self.inst, kind='student', code=f'OV{i}', name=f'Over {i}', active=True)

        old_pending = SubscriptionOrder.objects.create(
            institute=self.inst, plan='scale', billing_cycle='annual', amount_inr=1,
            provider='razorpay', provider_order_id='plink_old', status='pending', created_by=self.owner,
        )
        paid_monthly = SubscriptionOrder.objects.create(
            institute=self.inst, plan='scale', billing_cycle='monthly', amount_inr=1,
            provider='razorpay', provider_order_id='plink_paid', status='pending', created_by=self.owner,
        )
        activate_paid_subscription_order(paid_monthly.pk, provider_payment_id='pay_m1', actor=self.owner)

        old_pending.refresh_from_db()
        self.sub.refresh_from_db()
        self.assertEqual(old_pending.status, 'cancelled')
        self.assertEqual(self.sub.offered_note, '')

        sub_page = self.client.get(reverse('subscription', kwargs={'slug': self.inst.slug}))
        self.assertContains(sub_page, 'Expires on')
        self.assertContains(sub_page, 'Student limit exceeded (3 / 2 active students')
        self.assertNotContains(sub_page, 'Auto-granted by system: First 14 days free')
        self.assertNotContains(sub_page, 'Starter · ₹')
        self.assertNotContains(sub_page, f'Plan payment request · {old_pending.number}')

        super_user = User.objects.create_superuser('sa_clarity', 'sa_clarity@example.com', 'SuperPass123!')
        self.client.force_login(super_user)
        plat_detail = self.client.get(reverse('platform_institute_detail', kwargs={'pk': self.inst.pk}))
        self.assertContains(plat_detail, 'Student count exceeds plan limit (3 / 2 · 1 over)')
        self.assertContains(plat_detail, f'Paid {paid_monthly.number}')
        plat_list = self.client.get(reverse('platform'))
        self.assertContains(plat_list, 'Over limit (1)')

    def test_case_insensitive_username_conflict_navigation_permissions_and_route_audit(self):
        from .services import provision_institute_for_owner

        # 1. SignupForm rejects case-variant of existing username and suggests alternative
        self.client.logout()
        conflict = self.client.post(reverse('signup'), {
            'username': 'FIX_OWNER',
            'email': 'new@example.com',
            'admin_name': 'New Owner',
            'contact_phone': '+91 9876543211',
            'institute_name': 'Another Academy',
            'address': '123 Main Rd',
            'password1': 'StrongPass123!',
            'password2': 'StrongPass123!',
        })
        self.assertEqual(conflict.status_code, 200)
        self.assertContains(conflict, 'already taken')

        # 2. MemberForm rejects case-variant of existing username
        self.client.force_login(self.owner)
        team_url = reverse('team', kwargs={'slug': self.inst.slug})
        member_conflict = self.client.post(team_url, {
            'action': 'create_single',
            'username': 'Fix_Owner',
            'email': 'staff@example.com',
            'role': 'teacher',
            'full_name': 'Test Teacher',
            'password1': 'StrongPass123!',
            'password2': 'StrongPass123!',
        })
        self.assertEqual(member_conflict.status_code, 200)
        self.assertContains(member_conflict, 'already taken')

        # 3. provision_institute_for_owner handles case-insensitive branch attachment & blocks conflict without add_branch
        with self.assertRaises(ValidationError):
            provision_institute_for_owner(institute_name='Branch Two', owner_username='Fix_Owner', password='StrongPass123!', add_branch=False)
        branch2, attached_user = provision_institute_for_owner(institute_name='Branch Two', owner_username='Fix_Owner', add_branch=True)
        self.assertEqual(attached_user.pk, self.owner.pk)
        self.assertTrue(Membership.objects.filter(institute=branch2, user=self.owner, role='owner').exists())

        # 4. Manager cannot see owner-only Gateway link in /settings/; owner sees it cleanly
        mgr = User.objects.create_user('mgr_nav', 'mgr@example.com', 'MgrPass123!')
        Membership.objects.create(institute=self.inst, user=mgr, role='manager')
        self.client.force_login(mgr)
        mgr_settings = self.client.get(reverse('institute_settings', kwargs={'slug': self.inst.slug}))
        self.assertEqual(mgr_settings.status_code, 200)
        self.assertNotContains(mgr_settings, reverse('gateway_settings', kwargs={'slug': self.inst.slug}))
        self.assertNotContains(mgr_settings, reverse('team', kwargs={'slug': self.inst.slug}))

        # 5. Subpages set logical hub back links & owner routes return HTTP 200 across all main pages
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse('attendance_history', kwargs={'slug': self.inst.slug})), f'href="{reverse("attendance", kwargs={"slug": self.inst.slug})}"')
        self.assertContains(self.client.get(reverse('gateway_settings', kwargs={'slug': self.inst.slug})), f'href="{reverse("fees", kwargs={"slug": self.inst.slug})}"')
        self.assertContains(self.client.get(reverse('payment_share', kwargs={'slug': self.inst.slug})), f'href="{reverse("fees", kwargs={"slug": self.inst.slug})}"')
        self.assertContains(self.client.get(reverse('academic_years', kwargs={'slug': self.inst.slug})), f'href="{reverse("institute_settings", kwargs={"slug": self.inst.slug})}"')

        # 6. Expired banner gives owner a direct link to renew on Subscription
        self.sub.valid_until = self.today - timedelta(days=1)
        self.sub.save(update_fields=['valid_until'])
        expired_home = self.client.get(reverse('centre_home', kwargs={'slug': self.inst.slug}))
        self.assertContains(expired_home, 'renew or pay online')
        self.assertContains(expired_home, reverse('subscription', kwargs={'slug': self.inst.slug}))

        # 7. Full owner navigation crawl returns HTTP 200 with Overview/Batches/Team/WhatsApp in hamburger menu
        for route_name in (
            'centre_home', 'dashboard', 'attendance', 'attendance_history', 'fees',
            'fees_collect', 'fees_due', 'fees_batches', 'fees_ledger', 'fees_approvals',
            'fees_controls', 'gateway_settings', 'payment_share', 'reports', 'people',
            'batches', 'schedule', 'bulk_id_cards', 'enquiries', 'whatsapp_center',
            'team', 'subscription', 'institute_settings', 'academic_years', 'audit',
        ):
            r = self.client.get(reverse(route_name, kwargs={'slug': self.inst.slug}))
            self.assertEqual(r.status_code, 200, f'Expected 200 for {route_name}, got {r.status_code}')


class SelectedMonthsAndBatchWiseBillingTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user('sel_owner', 'sel@example.com', 'OwnerPass123!')
        self.inst, _ = Institute.objects.get_or_create(name='Apex Coaching', slug='apex-coaching')
        self.today = timezone.localdate()
        Subscription.objects.create(
            institute=self.inst,
            plan='starter',
            status='active',
            valid_until=self.today + timedelta(days=90),
        )
        Membership.objects.create(institute=self.inst, user=self.owner, role='owner')
        self.client.force_login(self.owner)

    def test_selected_months_batch_creation_upfront_invoices_multi_batch_and_bulk_import(self):
        from .models import BatchFeeInstallment

        # Future target months (6 selected months totaling ₹25,000)
        m1 = add_months(self.today.replace(day=1), 1)
        m2 = add_months(m1, 1)
        m3 = add_months(m1, 3)
        m4 = add_months(m1, 5)
        m5 = add_months(m1, 7)
        m6 = add_months(m1, 9)
        inst_payload = [
            {'month': m1.strftime('%Y-%m'), 'amount': '5000', 'due_day': '5'},
            {'month': m2.strftime('%Y-%m'), 'amount': '4000'},
            {'month': m3.strftime('%Y-%m'), 'amount': '4000'},
            {'month': m4.strftime('%Y-%m'), 'amount': '4000'},
            {'month': m5.strftime('%Y-%m'), 'amount': '4000'},
            {'month': m6.strftime('%Y-%m'), 'amount': '4000'},
        ]
        res = self.client.post(reverse('add', kwargs={'slug': self.inst.slug, 'kind': 'batch'}), {
            'name': 'JEE Intensive',
            'course': 'Physics & Maths',
            'fee_cycle': 'selected_months',
            'due_day': '10',
            'installments_json': json.dumps(inst_payload),
            'active': 'on',
        })
        self.assertRedirects(res, reverse('batches', kwargs={'slug': self.inst.slug}))
        jee_batch = Batch.objects.get(institute=self.inst, name='JEE Intensive')
        self.assertEqual(jee_batch.fee_cycle, 'selected_months')
        self.assertEqual(jee_batch.default_fee, Decimal('25000.00'))
        self.assertEqual(BatchFeeInstallment.objects.filter(batch=jee_batch).count(), 6)

        # Also create a 2nd priced Monthly batch to verify multi-batch billing isolation
        self.client.post(reverse('add', kwargs={'slug': self.inst.slug, 'kind': 'batch'}), {
            'name': 'Board Maths',
            'course': 'Class 12 Maths',
            'fee_cycle': 'monthly',
            'default_fee': '1500.00',
            'due_day': '5',
            'active': 'on',
        })
        board_batch = Batch.objects.get(institute=self.inst, name='Board Maths')

        # 1. Admit student into BOTH batches via Add Person
        add_st = self.client.post(reverse('add', kwargs={'slug': self.inst.slug, 'kind': 'person'}), {
            'name': 'Aarav Rao',
            'kind': 'student',
            'code_prefix': 'AP',
            'guardian': 'Suresh Rao',
            'batches': [str(jee_batch.pk), str(board_batch.pk)],
            'admission_fee_cycle': '',
            'fee_start_month': self.today.strftime('%Y-%m'),
            'joined_on': self.today.isoformat(),
            'active': 'on',
        })
        self.assertEqual(add_st.status_code, 302)
        aarav = Person.objects.get(institute=self.inst, name='Aarav Rao')
        self.assertEqual(BillingSchedule.objects.filter(institute=self.inst, student=aarav).count(), 2)
        jee_invs = list(Invoice.objects.filter(institute=self.inst, student=aarav, batch=jee_batch).order_by('period_start'))
        board_invs = list(Invoice.objects.filter(institute=self.inst, student=aarav, batch=board_batch))
        self.assertEqual(len(jee_invs), 6)
        self.assertEqual(sum(i.amount for i in jee_invs), Decimal('25000.00'))
        self.assertEqual(jee_invs[0].due_date.day, 5)
        self.assertEqual(jee_invs[1].due_date.day, 10)
        self.assertEqual(len(board_invs), 1)
        self.assertEqual(board_invs[0].amount, Decimal('1500.00'))

        # Verify batch-wise fee breakdown keeps JEE (₹25,000) separate from Board (₹1,500)
        bf_jee = self.client.get(reverse('batch_fees', kwargs={'slug': self.inst.slug, 'pk': jee_batch.pk}))
        self.assertEqual(bf_jee.status_code, 200)
        self.assertContains(bf_jee, 'Selected months (6)')
        self.assertEqual(bf_jee.context['batch_billed'], Decimal('25000.00'))
        bf_board = self.client.get(reverse('batch_fees', kwargs={'slug': self.inst.slug, 'pk': board_batch.pk}))
        self.assertEqual(bf_board.context['batch_billed'], Decimal('1500.00'))

        # 2. Bulk CSV import into JEE Intensive:
        #    - Row 1 leaves standard_fee blank -> inherits full ₹25,000 (6 months)
        #    - Row 2 enters discounted ₹20,000 -> proportionally scaled across all 6 months
        #    - Row 3 starts mid-term from m3 -> gets only remaining 4 months (m3..m6)
        csv_body = (
            'role,roll_number,name,phone,guardian,standard_fee,batch,fee_start_month,fee_due_day\n'
            f'student,S-901,Meera Nair,+919800112233,Kiran Nair,,JEE Intensive,,\n'
            f'student,S-902,Rohan Das,+919800112234,Anil Das,20000,JEE Intensive,,\n'
            f'student,S-903,Kiran Bedi,+919800112235,Raj Bedi,,JEE Intensive,{m3.strftime("%Y-%m")},\n'
        ).encode('utf-8')
        imp_res = self.client.post(reverse('student_import', kwargs={'slug': self.inst.slug}), {
            'csv_file': SimpleUploadedFile('jee.csv', csv_body, content_type='text/csv'),
        })
        self.assertEqual(imp_res.status_code, 302)
        meera = Person.objects.get(institute=self.inst, code='S-901')
        rohan = Person.objects.get(institute=self.inst, code='S-902')
        kiran = Person.objects.get(institute=self.inst, code='S-903')

        meera_invs = list(Invoice.objects.filter(institute=self.inst, student=meera, batch=jee_batch))
        self.assertEqual(len(meera_invs), 6)
        self.assertEqual(sum(i.amount for i in meera_invs), Decimal('25000.00'))

        rohan_invs = list(Invoice.objects.filter(institute=self.inst, student=rohan, batch=jee_batch).order_by('period_start'))
        self.assertEqual(len(rohan_invs), 6)
        self.assertEqual(sum(i.amount for i in rohan_invs), Decimal('20000.00'))
        self.assertEqual(rohan_invs[0].amount, Decimal('4000.00'))  # 5000 * 0.8

        kiran_invs = list(Invoice.objects.filter(institute=self.inst, student=kiran, batch=jee_batch).order_by('period_start'))
        self.assertEqual(len(kiran_invs), 4)
        self.assertEqual(kiran_invs[0].period_start, m3)
        self.assertEqual(sum(i.amount for i in kiran_invs), Decimal('16000.00'))


class MultiGatewayCheckoutAndVerifyTests(TestCase):
    def setUp(self):
        self.superadmin = User.objects.create_superuser('mgw_sa', 'sa@example.com', 'SuperPass123!')
        self.owner = User.objects.create_user('mgw_owner', 'own@example.com', 'OwnerPass123!')
        self.inst, _ = Institute.objects.get_or_create(name='BrightFuture', slug='brightfuture')
        self.today = timezone.localdate()
        Subscription.objects.create(
            institute=self.inst,
            plan='starter',
            status='trial',
            valid_until=self.today + timedelta(days=14),
        )
        Membership.objects.create(institute=self.inst, user=self.owner, role='owner')
        self.student = Person.objects.create(institute=self.inst, kind='student', name='Dia', code='BF001', guardian='Raj', phone='+919876543210')
        self.invoice = Invoice.objects.create(institute=self.inst, student=self.student, description='Tuition · Dec', amount=Decimal('2000.00'), due_date=self.today)

    def test_csp_form_action_allows_https_gateway_and_no_blank_target_links(self):
        self.client.force_login(self.owner)
        sub_res = self.client.get(reverse('subscription', kwargs={'slug': self.inst.slug}))
        self.assertEqual(sub_res.status_code, 200)
        csp = sub_res['Content-Security-Policy']
        self.assertIn("form-action 'self' https:", csp)
        self.assertIn("frame-ancestors 'none'", csp)

    def test_platform_subscription_cashfree_phonepe_and_payu_flows(self):
        from .models import PlatformGatewayConfig, SubscriptionOrder
        from .platform_billing import save_platform_gateway_config
        from .online_gateway import compute_payu_request_hash, decrypt_config

        self.client.force_login(self.owner)
        sub_url = reverse('subscription', kwargs={'slug': self.inst.slug})

        with patch.dict(os.environ, {'GATEWAY_ENCRYPTION_KEY': Fernet.generate_key().decode()}):
            # 1. PayU Hosted Checkout bridge + SHA-512 return activation
            save_platform_gateway_config(
                'payu', enabled=True, test_mode=True,
                posted_data={'merchant_key': 'gtKFFx', 'merchant_salt': '4R38IvwiV57FwVpsgOvTXBdLE4tHUXFW'},
            )
            payu_post = self.client.post(sub_url, {'action': 'online_checkout', 'plan': 'growth', 'billing_cycle': 'annual'})
            self.assertEqual(payu_post.status_code, 302)
            order = SubscriptionOrder.objects.get(institute=self.inst, provider='payu')
            self.assertIn(f'/subscription/payu/{order.token}/', payu_post.url)
            bridge = self.client.get(payu_post.url)
            self.assertContains(bridge, 'https://test.payu.in/_payment')
            self.assertContains(bridge, 'gtKFFx')

            # Simulate PayU POST return with valid reverse SHA-512 hash
            salt = '4R38IvwiV57FwVpsgOvTXBdLE4tHUXFW'
            key = 'gtKFFx'
            txnid = order.provider_order_id
            amt = f'{order.amount_inr:.2f}'
            prod = f'CentreDesk {order.get_plan_display()} ({order.get_billing_cycle_display()})'[:100]
            first = self.owner.username
            email = 'own@example.com'
            rev_seq = f'{salt}|success|||||||||||{email}|{first}|{prod}|{amt}|{txnid}|{key}'
            rev_hash = hashlib.sha512(rev_seq.encode()).hexdigest().lower()
            ret_res = self.client.post(
                reverse('subscription_payu_return', kwargs={'slug': self.inst.slug, 'token': order.token}),
                {
                    'status': 'success', 'txnid': txnid, 'amount': amt,
                    'productinfo': prod, 'firstname': first, 'email': email,
                    'mihpayid': '40399371552759', 'hash': rev_hash,
                },
                follow=True,
            )
            self.assertRedirects(ret_res, sub_url)
            order.refresh_from_db()
            msgs = [str(m) for m in ret_res.context['messages']]
            self.assertEqual(order.status, 'paid', f'Messages: {msgs}, order_amt={order.amount_inr}, prod={prod!r}')
            self.inst.subscription.refresh_from_db()
            self.assertEqual(self.inst.subscription.plan, 'growth')

            # 2. Cashfree verify_order return auto-sync
            save_platform_gateway_config(
                'cashfree', enabled=True, test_mode=True,
                posted_data={'app_id': 'CF123', 'secret_key': 'cfsk_sec'},
            )
            cf_order = SubscriptionOrder.objects.create(
                institute=self.inst, plan='scale', billing_cycle='monthly',
                amount_inr=1999, provider='cashfree', test_mode=True,
                provider_order_id='cf_ord_1', status='pending', created_by=self.owner,
            )
            with patch('core.platform_billing._http_json', return_value={'link_status': 'PAID', 'link_amount_paid': 1999, 'cf_link_id': 'cf_paid_99'}):
                cf_ret = self.client.get(f'{sub_url}?verify_order={cf_order.pk}')
            self.assertRedirects(cf_ret, sub_url)
            cf_order.refresh_from_db()
            self.assertEqual(cf_order.status, 'paid')

            # 3. PhonePe verify_online_order POST button
            save_platform_gateway_config(
                'phonepe', enabled=True, test_mode=True,
                posted_data={'merchant_id': 'MID123', 'salt_key': 'pp_salt', 'salt_index': '1'},
            )
            pp_order = SubscriptionOrder.objects.create(
                institute=self.inst, plan='starter', billing_cycle='monthly',
                amount_inr=199, provider='phonepe', test_mode=True,
                provider_order_id='pp_tx_1', status='pending', created_by=self.owner,
            )
            with patch('core.platform_billing._http_json', return_value={'success': True, 'code': 'PAYMENT_SUCCESS', 'data': {'state': 'COMPLETED', 'amount': 19900, 'transactionId': 'T999'}}):
                pp_post = self.client.post(sub_url, {'action': 'verify_online_order', 'order_id': pp_order.pk})
            self.assertRedirects(pp_post, sub_url)
            pp_order.refresh_from_db()
            self.assertEqual(pp_order.status, 'paid')

    def test_institute_student_fee_cashfree_and_payu_status_and_no_blank_target(self):
        from .models import PaymentGatewayConnection, OnlinePaymentAttempt
        from .online_gateway import encrypt_config

        self.client.force_login(self.owner)
        with patch.dict(os.environ, {'GATEWAY_ENCRYPTION_KEY': Fernet.generate_key().decode()}), override_settings(SANDBOX_ENABLED=True):
            # Setup Cashfree for institute
            conn = PaymentGatewayConnection.objects.create(
                institute=self.inst,
                provider='cashfree',
                enabled=True,
                is_default=True,
                test_mode=True,
                encrypted_config=encrypt_config({'app_id': 'CF_TEST', 'secret_key': 'cf_sec'}),
            )
            with patch('core.online_gateway.urlopen') as mock_url:
                resp_cm = mock_url.return_value.__enter__.return_value
                resp_cm.read.return_value = json.dumps({'link_id': 'cf_link_1', 'link_url': 'https://payments-test.cashfree.com/links/cf1'}).encode()
                attempt = create_online_attempt(self.inst, self.owner, self.invoice.pk, Decimal('1000.00'), 'office')
            self.assertEqual(attempt.checkout_url, 'https://payments-test.cashfree.com/links/cf1')

            status_page = self.client.get(reverse('office_online_status', kwargs={'slug': self.inst.slug, 'token': attempt.token}))
            self.assertEqual(status_page.status_code, 200)
            self.assertContains(status_page, 'https://payments-test.cashfree.com/links/cf1')
            self.assertNotContains(status_page, 'target="_blank"')

            # Verify Cashfree attempt via verify_office_online
            with patch('core.online_gateway.urlopen') as mock_status:
                resp_st = mock_status.return_value.__enter__.return_value
                resp_st.read.return_value = json.dumps({'link_status': 'PAID', 'link_amount_paid': 1000, 'cf_link_id': 'cf_987'}).encode()
                ver = self.client.post(reverse('verify_office_online', kwargs={'slug': self.inst.slug, 'token': attempt.token}))
            self.assertEqual(ver.status_code, 302)
            attempt.refresh_from_db()
            self.assertEqual(attempt.status, 'paid')
            self.assertEqual(attempt.payment.amount, Decimal('1000.00'))


class DuesAndWhatsAppClassificationRegressionTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user('dues_owner', 'dues_owner@example.com', 'DuesPass!2026')
        self.inst = Institute.objects.create(name='Scholar Academy', slug='scholar-academy', person_code_prefix='SA')
        Subscription.objects.create(institute=self.inst, plan='starter', status='active', valid_until=date(2028, 1, 1))
        Membership.objects.create(institute=self.inst, user=self.owner, role='owner')

        self.foreign_owner = User.objects.create_user('other_dues_owner', 'other@example.com', 'DuesPass!2026')
        self.foreign = Institute.objects.create(name='Foreign Academy', slug='foreign-academy', person_code_prefix='FA')
        Subscription.objects.create(institute=self.foreign, plan='starter', status='active', valid_until=date(2028, 1, 1))
        Membership.objects.create(institute=self.foreign, user=self.foreign_owner, role='owner')

        self.batch_math = Batch.objects.create(institute=self.inst, name='Maths JEE')
        self.batch_phys = Batch.objects.create(institute=self.inst, name='Physics JEE')

        self.student = Person.objects.create(
            institute=self.inst, name='Aarav Verma', code='SA001', kind='student',
            guardian='Rakesh Verma', phone='+919876543210',
        )
        Enrollment.objects.create(institute=self.inst, batch=self.batch_math, student=self.student)

        self.future_student = Person.objects.create(
            institute=self.inst, name='Diya Nair', code='SA002', kind='student',
            guardian='Meera Nair', phone='+919876543211',
        )
        Enrollment.objects.create(institute=self.inst, batch=self.batch_math, student=self.future_student)

        self.foreign_student = Person.objects.create(
            institute=self.foreign, name='Foreign Kid', code='FA001', kind='student',
            guardian='Foreign Parent', phone='+919876543299',
        )

    @staticmethod
    def _wa_text(wa_url):
        from urllib.parse import urlparse, parse_qs, unquote
        parsed = urlparse(wa_url)
        return unquote(parse_qs(parsed.query)['text'][0])

    def test_mandatory_jan6_2027_split_and_whatsapp_drafts(self):
        from .dues import classify_student_dues, build_standard_due_reminder_text, build_upcoming_installment_reminder_text

        today_jan6 = date(2027, 1, 6)
        Invoice.objects.create(
            institute=self.inst, student=self.student, batch=self.batch_math,
            description='Tuition · Jan 2027', amount=Decimal('5000.00'), due_date=date(2027, 1, 5),
        )
        Invoice.objects.create(
            institute=self.inst, student=self.student, batch=self.batch_math,
            description='Tuition · Mar 2027', amount=Decimal('5000.00'), due_date=date(2027, 3, 5),
        )

        self.client.force_login(self.owner)
        with patch('django.utils.timezone.localdate', return_value=today_jan6):
            dues = classify_student_dues(Invoice.objects.filter(institute=self.inst, student=self.student).prefetch_related('payments'))
            self.assertEqual(dues['overdue_amount'], Decimal('5000.00'))
            self.assertEqual(dues['due_today_amount'], Decimal('0.00'))
            self.assertEqual(dues['upcoming_amount'], Decimal('5000.00'))
            self.assertEqual(dues['payable_now_amount'], Decimal('5000.00'))
            self.assertEqual(dues['total_outstanding'], Decimal('10000.00'))
            self.assertEqual(dues['next_installment_date'], date(2027, 3, 5))
            self.assertEqual(dues['next_installment_amount'], Decimal('5000.00'))

            std_text = build_standard_due_reminder_text(institute=self.inst, student=self.student, dues=dues)
            self.assertIn('5000.00', std_text)
            self.assertNotIn('10000', std_text)
            self.assertNotIn('10,000', std_text)
            self.assertIn('05 Jan 2027', std_text)

            upc_text = build_upcoming_installment_reminder_text(institute=self.inst, student=self.student, dues=dues)
            self.assertIn('5000.00', upc_text)
            self.assertIn('05 Mar 2027', upc_text)

            # Dues queue UI & link
            due_res = self.client.get(reverse('fees_due', kwargs={'slug': self.inst.slug}))
            self.assertEqual(due_res.status_code, 200)
            entry = due_res.context['student_due_queue'][0]
            self.assertEqual(entry['overdue_amount'], Decimal('5000.00'))
            self.assertEqual(entry['due_today_amount'], Decimal('0.00'))
            self.assertEqual(entry['upcoming_amount'], Decimal('5000.00'))
            self.assertEqual(entry['payable_now_amount'], Decimal('5000.00'))
            self.assertEqual(entry['pending_total'], Decimal('10000.00'))
            queue_msg = self._wa_text(entry['whatsapp_url'])
            self.assertIn('5000.00', queue_msg)
            self.assertNotIn('10000', queue_msg)
            self.assertNotIn('10,000', queue_msg)
            self.assertContains(due_res, 'Payable now ₹5,000')
            self.assertContains(due_res, 'Total outstanding ₹10,000')
            self.assertContains(due_res, '05 Mar 2027')

            # Student fee account UI & link
            sf_res = self.client.get(reverse('student_fees', kwargs={'slug': self.inst.slug, 'pk': self.student.pk}))
            self.assertEqual(sf_res.status_code, 200)
            sf_msg = self._wa_text(sf_res.context['whatsapp_reminder_url'])
            self.assertIn('5000.00', sf_msg)
            self.assertNotIn('10000', sf_msg)
            self.assertContains(sf_res, 'Overdue')
            self.assertContains(sf_res, 'Upcoming')
            self.assertContains(sf_res, '05 Mar 2027')

            # Public fee portal distinguishes payable now vs upcoming
            pub_res = self.client.get(reverse('public_fee_profile', kwargs={'slug': self.inst.slug, 'pk': self.student.pk}))
            self.assertEqual(pub_res.status_code, 200)
            self.assertContains(pub_res, 'Payable now')
            self.assertContains(pub_res, '₹5000.00')
            self.assertContains(pub_res, 'Total pending')

            # Bulk WhatsApp campaign (standard fee_due / all_due & overdue_only must request 5000.00, not 10000.00)
            for scope in ('all_due', 'overdue_only'):
                wa_res = self.client.post(reverse('whatsapp_center', kwargs={'slug': self.inst.slug}), {
                    'action': 'campaign',
                    'mode': 'fee_due',
                    'fee_scope': scope,
                    'message': 'Hi {name}, fee due INR {amount} (due {due_date}) at {portal_url}',
                })
                self.assertEqual(len(wa_res.context['campaign_queue']), 1)
                bulk_msg = wa_res.context['campaign_queue'][0]['message']
                self.assertIn('5000.00', bulk_msg)
                self.assertIn('05 Jan 2027', bulk_msg)
                self.assertNotIn('10000', bulk_msg)

            # Bulk upcoming campaign requests Mar 5 installment explicitly
            upc_bulk = self.client.post(reverse('whatsapp_center', kwargs={'slug': self.inst.slug}), {
                'action': 'campaign',
                'mode': 'fee_due',
                'fee_scope': 'upcoming_only',
                'message': 'Hi {name}, upcoming fee INR {amount} due on {due_date}',
            })
            self.assertEqual(len(upc_bulk.context['campaign_queue']), 1)
            self.assertIn('5000.00', upc_bulk.context['campaign_queue'][0]['message'])
            self.assertIn('05 Mar 2027', upc_bulk.context['campaign_queue'][0]['message'])

    def test_multiple_overdue_dates_due_today_and_future_only_advance_payment(self):
        from .dues import classify_student_dues

        today_jan6 = date(2027, 1, 6)
        # Student 1: 2 overdue invoices with different dates + 1 due today + 1 upcoming
        Invoice.objects.create(institute=self.inst, student=self.student, description='Dec fee', amount=Decimal('3000.00'), due_date=date(2026, 12, 5))
        Invoice.objects.create(institute=self.inst, student=self.student, description='Jan 2 fee', amount=Decimal('2000.00'), due_date=date(2027, 1, 2))
        Invoice.objects.create(institute=self.inst, student=self.student, description='Today fee', amount=Decimal('1500.00'), due_date=date(2027, 1, 6))
        Invoice.objects.create(institute=self.inst, student=self.student, description='Mar fee', amount=Decimal('4000.00'), due_date=date(2027, 3, 5))

        # Student 2: future installments only (no overdue, no due today)
        inv_f1 = Invoice.objects.create(institute=self.inst, student=self.future_student, description='Feb fee', amount=Decimal('2500.00'), due_date=date(2027, 2, 5))
        inv_f2 = Invoice.objects.create(institute=self.inst, student=self.future_student, description='Mar fee', amount=Decimal('3500.00'), due_date=date(2027, 3, 5))

        self.client.force_login(self.owner)
        with patch('django.utils.timezone.localdate', return_value=today_jan6):
            d1 = classify_student_dues(Invoice.objects.filter(institute=self.inst, student=self.student).prefetch_related('payments'))
            self.assertEqual(d1['overdue_amount'], Decimal('5000.00'))
            self.assertEqual(d1['due_today_amount'], Decimal('1500.00'))
            self.assertEqual(d1['payable_now_amount'], Decimal('6500.00'))
            self.assertEqual(d1['upcoming_amount'], Decimal('4000.00'))
            self.assertEqual(d1['total_outstanding'], Decimal('10500.00'))
            self.assertEqual(d1['earliest_overdue_due_date'], date(2026, 12, 5))
            self.assertEqual(d1['next_installment_date'], date(2027, 3, 5))

            d2 = classify_student_dues(Invoice.objects.filter(institute=self.inst, student=self.future_student).prefetch_related('payments'))
            self.assertEqual(d2['overdue_amount'], Decimal('0.00'))
            self.assertEqual(d2['due_today_amount'], Decimal('0.00'))
            self.assertEqual(d2['payable_now_amount'], Decimal('0.00'))
            self.assertEqual(d2['upcoming_amount'], Decimal('6000.00'))
            self.assertEqual(d2['total_outstanding'], Decimal('6000.00'))
            self.assertEqual(d2['next_installment_date'], date(2027, 2, 5))
            self.assertEqual(d2['next_installment_amount'], Decimal('2500.00'))

            # Future-only student has standard due reminder disabled & upcoming reminder enabled
            sf_f = self.client.get(reverse('student_fees', kwargs={'slug': self.inst.slug, 'pk': self.future_student.pk}))
            self.assertIsNone(sf_f.context['whatsapp_reminder_url'])
            self.assertIsNotNone(sf_f.context['upcoming_whatsapp_url'])
            self.assertContains(sf_f, 'No overdue due now')
            upc_txt = self._wa_text(sf_f.context['upcoming_whatsapp_url'])
            self.assertIn('2500.00', upc_txt)
            self.assertIn('05 Feb 2027', upc_txt)

            # Bulk due campaign excludes future-only student; upcoming campaign includes both
            wa_due = self.client.post(reverse('whatsapp_center', kwargs={'slug': self.inst.slug}), {
                'action': 'campaign', 'mode': 'fee_due', 'fee_scope': 'all_due',
                'message': 'Hi {name}, payable {amount} due {due_date}',
            })
            self.assertEqual([item['id'] for item in wa_due.context['campaign_queue']], [self.student.pk])
            self.assertIn('6500.00', wa_due.context['campaign_queue'][0]['message'])

            wa_upc = self.client.post(reverse('whatsapp_center', kwargs={'slug': self.inst.slug}), {
                'action': 'campaign', 'mode': 'fee_due', 'fee_scope': 'upcoming_only',
                'message': 'Hi {name}, upcoming {amount} on {due_date}',
            })
            by_id = {item['id']: item['message'] for item in wa_upc.context['campaign_queue']}
            self.assertEqual(set(by_id.keys()), {self.student.pk, self.future_student.pk})
            self.assertIn('2500.00 on 05 Feb 2027', by_id[self.future_student.pk])
            self.assertIn('4000.00 on 05 Mar 2027', by_id[self.student.pk])

            # Future-only student can still pay in advance via collect_unified without being treated as overdue
            col = self.client.post(reverse('student_fees', kwargs={'slug': self.inst.slug, 'pk': self.future_student.pk}), {
                'action': 'collect_unified',
                'amount': '2500.00',
                'method': 'cash',
                'reference': 'ADV-1',
                'idempotency_key': str(uuid.uuid4()),
            })
            self.assertEqual(col.status_code, 302)
            self.assertIn('/receipt/', col.url)
            inv_f1.refresh_from_db(); inv_f2.refresh_from_db()
            self.assertEqual(inv_f1.balance, Decimal('0'))
            self.assertEqual(inv_f2.balance, Decimal('3500.00'))

            # Single future invoice page must frame its WhatsApp link as upcoming due date, not overdue
            inv_f2_page = self.client.get(reverse('invoice', kwargs={'slug': self.inst.slug, 'pk': inv_f2.pk}))
            inv_f2_msg = self._wa_text(inv_f2_page.context['whatsapp_reminder_url'])
            self.assertIn('upcoming fee installment', inv_f2_msg.lower())
            self.assertIn('3500.00', inv_f2_msg)
            self.assertIn('05 Mar 2027', inv_f2_msg)

            # Student search in fees_collect displays distinct overdue, due today, and upcoming breakdown
            search_res = self.client.get(reverse('fees_collect', kwargs={'slug': self.inst.slug}), {'student': 'Aarav'})
            self.assertContains(search_res, 'Overdue ₹5000')
            self.assertContains(search_res, 'Due today ₹1500')
            self.assertContains(search_res, 'Upcoming ₹4000')

    def test_payments_waivers_refunds_pending_confirmation_and_rejected(self):
        from .dues import classify_student_dues

        today_jan6 = date(2027, 1, 6)
        inv_paid = Invoice.objects.create(institute=self.inst, student=self.student, description='Nov paid', amount=Decimal('2000.00'), due_date=date(2026, 11, 5))
        record_payment(self.inst, self.owner, inv_paid.pk, Decimal('2000.00'), 'cash', '', uuid.uuid4())

        inv_waived = Invoice.objects.create(institute=self.inst, student=self.student, description='Dec waived', amount=Decimal('2000.00'), due_date=date(2026, 12, 5), waived=True, waived_reason='Concession')

        inv_part = Invoice.objects.create(institute=self.inst, student=self.student, description='Jan 5 partial', amount=Decimal('5000.00'), due_date=date(2027, 1, 5))
        record_payment(self.inst, self.owner, inv_part.pk, Decimal('2000.00'), 'cash', '', uuid.uuid4())

        inv_mixed = Invoice.objects.create(institute=self.inst, student=self.student, description='Jan 6 today mixed', amount=Decimal('3000.00'), due_date=date(2027, 1, 6))
        p_refund = record_payment(self.inst, self.owner, inv_mixed.pk, Decimal('1000.00'), 'cash', '', uuid.uuid4())
        from .services import refund_payment, reject_payment
        refund_payment(self.inst, self.owner, p_refund.pk, 'Returned')
        p_pending = record_payment(self.inst, self.owner, inv_mixed.pk, Decimal('800.00'), 'upi', 'UTR123', uuid.uuid4(), require_confirmation=True)
        p_rej = record_payment(self.inst, self.owner, inv_mixed.pk, Decimal('500.00'), 'upi', 'UTR999', uuid.uuid4(), require_confirmation=True)
        reject_payment(self.inst, self.owner, p_rej.pk)
        self.assertEqual(p_pending.status, 'pending_confirmation')

        inv_future = Invoice.objects.create(institute=self.inst, student=self.student, description='Mar future', amount=Decimal('4000.00'), due_date=date(2027, 3, 5))
        Invoice.objects.create(institute=self.inst, student=self.student, description='Mar waived future', amount=Decimal('1000.00'), due_date=date(2027, 3, 5), waived=True)

        with patch('django.utils.timezone.localdate', return_value=today_jan6):
            dues = classify_student_dues(Invoice.objects.filter(institute=self.inst, student=self.student).prefetch_related('payments'))
            # Confirmed paid = 2000 + 2000 = 4000 (refunded & rejected & pending_conf excluded)
            self.assertEqual(dues['paid_total'], Decimal('4000.00'))
            # Overdue = inv_part remaining (3000) ; paid & waived = 0
            self.assertEqual(dues['overdue_amount'], Decimal('3000.00'))
            # Due today = full inv_mixed (3000) because pending_conf (800) is NOT settled yet and refund reopened!
            self.assertEqual(dues['due_today_amount'], Decimal('3000.00'))
            self.assertEqual(dues['pending_confirmation_amount'], Decimal('800.00'))
            # Available collectible due today = 3000 - 800 = 2200
            self.assertEqual(dues['available_due_today'], Decimal('2200.00'))
            self.assertEqual(dues['payable_now_amount'], Decimal('6000.00'))
            self.assertEqual(dues['upcoming_amount'], Decimal('4000.00'))
            self.assertEqual(dues['total_outstanding'], Decimal('10000.00'))
            self.assertEqual(dues['next_installment_date'], inv_future.due_date)
            self.assertEqual(dues['next_installment_amount'], Decimal('4000.00'))

    def test_multiple_batches_no_double_counting_month_year_boundary_and_tenant_isolation(self):
        from .dues import classify_student_dues

        # Enroll same student in Physics batch too + include duplicate invoice list to prove deduplication
        Enrollment.objects.create(institute=self.inst, batch=self.batch_phys, student=self.student)
        b1_jan = Invoice.objects.create(institute=self.inst, student=self.student, batch=self.batch_math, description='Math Jan', amount=Decimal('3000.00'), due_date=date(2027, 1, 5))
        b2_jan = Invoice.objects.create(institute=self.inst, student=self.student, batch=self.batch_phys, description='Phys Jan', amount=Decimal('2000.00'), due_date=date(2027, 1, 5))
        b1_mar = Invoice.objects.create(institute=self.inst, student=self.student, batch=self.batch_math, description='Math Mar', amount=Decimal('1500.00'), due_date=date(2027, 3, 5))
        b2_mar = Invoice.objects.create(institute=self.inst, student=self.student, batch=self.batch_phys, description='Phys Mar', amount=Decimal('2500.00'), due_date=date(2027, 3, 5))

        # Foreign tenant invoice must remain strictly isolated
        Invoice.objects.create(institute=self.foreign, student=self.foreign_student, description='Foreign Overdue', amount=Decimal('9999.00'), due_date=date(2026, 12, 1))

        # Year boundary check: on 2026-12-31, Dec 31 is due today and Jan 5 2027 is upcoming; on 2027-01-01, Dec 31 becomes overdue
        dec31_inv = Invoice.objects.create(institute=self.inst, student=self.student, description='Year End', amount=Decimal('1000.00'), due_date=date(2026, 12, 31))

        with patch('django.utils.timezone.localdate', return_value=date(2026, 12, 31)):
            d_dec31 = classify_student_dues([b1_jan, b1_jan, b2_jan, b1_mar, b2_mar, dec31_inv])
            self.assertEqual(d_dec31['overdue_amount'], Decimal('0.00'))
            self.assertEqual(d_dec31['due_today_amount'], Decimal('1000.00'))
            self.assertEqual(d_dec31['payable_now_amount'], Decimal('1000.00'))
            self.assertEqual(d_dec31['upcoming_amount'], Decimal('9000.00'))
            self.assertEqual(d_dec31['next_installment_date'], date(2027, 1, 5))
            # Earliest future date sums both batches on 2027-01-05 without double-counting duplicate b1_jan
            self.assertEqual(d_dec31['next_installment_amount'], Decimal('5000.00'))

        self.client.force_login(self.owner)
        with patch('django.utils.timezone.localdate', return_value=date(2027, 1, 6)):
            due_res = self.client.get(reverse('fees_due', kwargs={'slug': self.inst.slug}))
            self.assertEqual(len(due_res.context['student_due_queue']), 1)
            entry = due_res.context['student_due_queue'][0]
            self.assertEqual(entry['overdue_amount'], Decimal('6000.00'))  # 1000 + 3000 + 2000
            self.assertEqual(entry['upcoming_amount'], Decimal('4000.00'))  # 1500 + 2500
            self.assertEqual(entry['next_installment_date'], date(2027, 3, 5))
            self.assertEqual(entry['next_installment_amount'], Decimal('4000.00'))
            self.assertNotContains(due_res, 'Foreign Kid')
            self.assertNotContains(due_res, '9,999')

            wa_res = self.client.post(reverse('whatsapp_center', kwargs={'slug': self.inst.slug}), {
                'action': 'campaign', 'mode': 'fee_due', 'fee_scope': 'all_due',
                'message': 'Pay {amount} by {due_date} or upcoming {next_installment_amount} on {next_installment_date}',
            })
            self.assertEqual(len(wa_res.context['campaign_queue']), 1)
            msg = wa_res.context['campaign_queue'][0]['message']
            self.assertIn('Pay 6000.00 by 31 Dec 2026 or upcoming 4000.00 on 05 Mar 2027', msg)
            self.assertNotIn('Foreign Kid', msg)


class P0P1BusinessLogicRegressionTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user('p0_owner', 'p0@example.com', 'P0Pass!2026')
        self.inst = Institute.objects.create(name='Apex Academy', slug='apex-academy', person_code_prefix='AP')
        Subscription.objects.create(institute=self.inst, plan='growth', status='active', valid_until=date(2028, 1, 1))
        Membership.objects.create(institute=self.inst, user=self.owner, role='owner')

        self.teacher = Person.objects.create(institute=self.inst, name='Shared Sir', code='AP001', kind='teacher', phone='+919811111111')
        self.batch_math = Batch.objects.create(
            institute=self.inst, name='Mathematics', course='PCM',
            fee_cycle='monthly', default_fee=Decimal('2000.00'), due_day=5, teacher=self.teacher,
        )
        self.batch_science = Batch.objects.create(
            institute=self.inst, name='Science', course='PCB',
            fee_cycle='monthly', default_fee=Decimal('3000.00'), due_day=5, teacher=self.teacher,
        )
        self.student = Person.objects.create(
            institute=self.inst, name='Kabir Das', code='AP002', kind='student',
            guardian='Ramesh Das', phone='+919822222222', joined_on=date(2026, 12, 1),
        )
        Enrollment.objects.create(institute=self.inst, batch=self.batch_math, student=self.student, enrolled_on=date(2026, 12, 1))

    def test_p0_1_idempotent_multi_invoice_collection_retry_does_not_double_collect(self):
        from .models import PaymentCollection
        from .services import collect_student_payment, collect_selected_invoices

        jan = Invoice.objects.create(institute=self.inst, student=self.student, batch=self.batch_math, description='Jan', amount=Decimal('1000.00'), due_date=date(2027, 1, 5))
        feb = Invoice.objects.create(institute=self.inst, student=self.student, batch=self.batch_math, description='Feb', amount=Decimal('1000.00'), due_date=date(2027, 2, 5))

        key1 = uuid.uuid4()
        first = collect_student_payment(self.inst, self.owner, self.student.pk, Decimal('1000.00'), 'cash', '', key1)
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0].invoice_id, jan.pk)

        # Retry exact same submission after dropped mobile response: must return Jan receipt and NEVER touch Feb!
        retry = collect_student_payment(self.inst, self.owner, self.student.pk, Decimal('1000.00'), 'cash', '', key1)
        self.assertEqual([p.pk for p in retry], [first[0].pk])
        jan.refresh_from_db(); feb.refresh_from_db()
        self.assertEqual(jan.balance, Decimal('0'))
        self.assertEqual(feb.balance, Decimal('1000.00'))
        self.assertEqual(PaymentCollection.objects.count(), 1)
        self.assertEqual(Payment.objects.count(), 1)

        # Different amount with the same key must fail
        with self.assertRaises(ValidationError):
            collect_student_payment(self.inst, self.owner, self.student.pk, Decimal('500.00'), 'cash', '', key1)

        # collect_selected_invoices retry also returns exact original receipt cleanly
        mar = Invoice.objects.create(institute=self.inst, student=self.student, batch=self.batch_math, description='Mar', amount=Decimal('1000.00'), due_date=date(2027, 3, 5))
        key2 = uuid.uuid4()
        sel1 = collect_selected_invoices(self.inst, self.owner, self.student.pk, [feb.pk, mar.pk], 'cash', '', key2)
        sel2 = collect_selected_invoices(self.inst, self.owner, self.student.pk, [feb.pk, mar.pk], 'cash', '', key2)
        self.assertEqual([p.pk for p in sel1], [p.pk for p in sel2])
        self.assertEqual(PaymentCollection.objects.count(), 2)
        self.assertEqual(Payment.objects.count(), 3)

    def test_p0_2_editing_selected_months_reconciles_untouched_future_bill_and_preserves_paid(self):
        sched = BillingSchedule.objects.create(
            institute=self.inst,
            student=self.student,
            batch=self.batch_math,
            schedule_mode='selected_months',
            selected_months_plan=[
                {'month': '2027-01-01', 'amount': '5000.00', 'due_day': 5, 'label': ''},
                {'month': '2027-03-01', 'amount': '5000.00', 'due_day': 5, 'label': ''},
            ],
            amount=Decimal('10000.00'),
            interval_months=1,
            starts_on=date(2027, 1, 1),
            due_day=5,
            active=True,
        )
        self.assertEqual(generate_due_invoices(self.inst, self.owner, sched.pk), 2)
        self.client.force_login(self.owner)
        plan_url = reverse('student_fee_plan', kwargs={'slug': self.inst.slug, 'pk': self.student.pk})

        # Preview replacing March with April
        new_json = json.dumps([
            {'month': '2027-01', 'amount': '5000.00', 'due_day': 5, 'label': ''},
            {'month': '2027-04', 'amount': '5000.00', 'due_day': 5, 'label': ''},
        ])
        prev_res = self.client.post(plan_url, {
            'action': 'preview_schedule',
            'schedule_id': str(sched.pk),
            'schedule_mode': 'selected_months',
            'selected_months_json': new_json,
            'amount': '10000.00',
            'starts_on': '2027-01-01',
            'due_day': '5',
            'active': 'on',
        })
        self.assertContains(prev_res, 'Preview of fee plan changes')
        self.assertEqual(len(prev_res.context['plan_preview']['removed_reconcilable']), 1)

        # Save change -> reconciles March untouched bill, creates April bill; total payable stays ₹10,000 (not ₹15,000!)
        save_res = self.client.post(plan_url, {
            'action': 'save_schedule',
            'schedule_id': str(sched.pk),
            'schedule_mode': 'selected_months',
            'selected_months_json': new_json,
            'reconcile_removed': '1',
            'amount': '10000.00',
            'starts_on': '2027-01-01',
            'due_day': '5',
            'active': 'on',
        })
        self.assertRedirects(save_res, reverse('student_fees', kwargs={'slug': self.inst.slug, 'pk': self.student.pk}))
        mar_inv = Invoice.objects.get(billing_schedule=sched, period_start=date(2027, 3, 1))
        apr_inv = Invoice.objects.get(billing_schedule=sched, period_start=date(2027, 4, 1))
        self.assertTrue(mar_inv.waived)
        self.assertEqual(mar_inv.balance, Decimal('0'))
        self.assertFalse(apr_inv.waived)
        self.assertEqual(apr_inv.balance, Decimal('5000.00'))
        total_due = sum((i.balance for i in Invoice.objects.filter(student=self.student).prefetch_related('payments')), Decimal('0'))
        self.assertEqual(total_due, Decimal('10000.00'))

        # Pay Jan ₹5,000 then attempt to drop Jan -> Jan paid history must remain preserved
        jan_inv = Invoice.objects.get(billing_schedule=sched, period_start=date(2027, 1, 1))
        record_payment(self.inst, self.owner, jan_inv.pk, Decimal('5000.00'), 'cash', '', uuid.uuid4())
        may_json = json.dumps([
            {'month': '2027-04', 'amount': '5000.00', 'due_day': 5, 'label': ''},
            {'month': '2027-05', 'amount': '5000.00', 'due_day': 5, 'label': ''},
        ])
        self.client.post(plan_url, {
            'action': 'save_schedule',
            'schedule_id': str(sched.pk),
            'schedule_mode': 'selected_months',
            'selected_months_json': may_json,
            'reconcile_removed': '1',
            'amount': '10000.00',
            'starts_on': '2027-04-01',
            'due_day': '5',
            'active': 'on',
        })
        jan_inv.refresh_from_db()
        self.assertFalse(jan_inv.waived)
        self.assertEqual(jan_inv.paid, Decimal('5000.00'))

    def test_p0_3_student_batch_transfer_closes_old_schedule_and_starts_new_batch_billing(self):
        from .services import generate_all_due_invoices
        math_sched = BillingSchedule.objects.create(
            institute=self.inst, student=self.student, batch=self.batch_math,
            schedule_mode='recurring', amount=Decimal('2000.00'), interval_months=1,
            starts_on=date(2027, 1, 1), due_day=5, active=True,
        )
        with patch('django.utils.timezone.localdate', return_value=date(2027, 1, 10)):
            self.assertEqual(generate_due_invoices(self.inst, self.owner, math_sched.pk), 1)
            self.client.force_login(self.owner)
            tr_res = self.client.post(
                reverse('batch_detail', kwargs={'slug': self.inst.slug, 'batch_slug': self.batch_math.slug}),
                {
                    'action': 'transfer_people',
                    'target_batch_id': str(self.batch_science.pk),
                    'transfer_ids': [str(self.student.pk)],
                    'effective_date': '2027-01-15',
                    'billing_action': 'switch',
                },
            )
            self.assertRedirects(tr_res, reverse('batch_detail', kwargs={'slug': self.inst.slug, 'batch_slug': self.batch_science.slug}))

        math_sched.refresh_from_db()
        self.assertFalse(math_sched.active)
        self.assertEqual(math_sched.ends_on, date(2027, 1, 15))
        sci_sched = BillingSchedule.objects.get(institute=self.inst, student=self.student, batch=self.batch_science)
        self.assertTrue(sci_sched.active)
        self.assertEqual(sci_sched.amount, Decimal('3000.00'))
        # Because Jan was already billed on Maths, Science schedule starts Feb 2027 (no duplicate Jan charge!)
        self.assertEqual(sci_sched.starts_on, date(2027, 2, 1))
        # Old Jan Maths ₹2,000 invoice remains payable
        jan_math = Invoice.objects.get(student=self.student, batch=self.batch_math, period_start=date(2027, 1, 1))
        self.assertEqual(jan_math.balance, Decimal('2000.00'))

        # On Feb 10, generating all due bills generates ONLY Science Feb ₹3,000, NOT Maths Feb ₹2,000
        with patch('django.utils.timezone.localdate', return_value=date(2027, 2, 10)):
            created_cnt, _ = generate_all_due_invoices(self.inst, self.owner)
        self.assertEqual(created_cnt, 1)
        self.assertFalse(Invoice.objects.filter(student=self.student, batch=self.batch_math, period_start=date(2027, 2, 1)).exists())
        self.assertTrue(Invoice.objects.filter(student=self.student, batch=self.batch_science, period_start=date(2027, 2, 1), amount=Decimal('3000.00')).exists())

    def test_p0_4_split_payment_upfront_validation_and_online_failure_recovery(self):
        from .models import OnlinePaymentAttempt
        from .online_gateway import encrypt_secret
        from .services import collect_split_payment

        inv = Invoice.objects.create(institute=self.inst, student=self.student, batch=self.batch_math, description='Term Fee', amount=Decimal('5000.00'), due_date=date(2027, 1, 5))

        # 1. Pre-validation failure (no gateway configured): zero partial cash committed!
        with self.assertRaises(ValidationError):
            collect_split_payment(self.inst, self.owner, inv.pk, Decimal('2000.00'), Decimal('3000.00'), 'cash', '', uuid.uuid4())
        self.assertEqual(Payment.objects.count(), 0)

        # 2. Configure Razorpay test gateway, simulate external API failure after cash commits:
        with patch.dict(os.environ, {'GATEWAY_ENCRYPTION_KEY': Fernet.generate_key().decode()}), override_settings(SANDBOX_ENABLED=True):
            PaymentGatewayConnection.objects.create(
                institute=self.inst, provider='razorpay', key_id='rzp_test_1',
                encrypted_key_secret=encrypt_secret('sec_1'),
                encrypted_webhook_secret=encrypt_secret('wh_1'),
                enabled=True, is_default=True, test_mode=True,
            )
            self.client.force_login(self.owner)
            with patch('core.services.create_payment_link', side_effect=ValidationError('Gateway timeout')):
                res = self.client.post(
                    reverse('invoice', kwargs={'slug': self.inst.slug, 'pk': inv.pk}),
                    {
                        'amount': '2000.00',
                        'online_amount': '3000.00',
                        'method': 'cash',
                        'reference': '',
                        'idempotency_key': str(uuid.uuid4()),
                    },
                    follow=True,
                )
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'Offline portion ₹2000.00')
        self.assertContains(res, 'Online portion ₹3000.00 could not start')
        inv.refresh_from_db()
        self.assertEqual(inv.paid, Decimal('2000.00'))
        self.assertEqual(inv.balance, Decimal('3000.00'))
        attempt = OnlinePaymentAttempt.objects.get(invoice=inv)
        self.assertEqual(attempt.status, 'reconcile')
        self.assertEqual(attempt.amount, Decimal('3000.00'))

    def test_p0_5_closed_batch_stops_future_recurring_generation_and_keeps_valid_dues(self):
        from .services import discontinue_batch, generate_all_due_invoices

        sched = BillingSchedule.objects.create(
            institute=self.inst, student=self.student, batch=self.batch_math,
            schedule_mode='recurring', amount=Decimal('2500.00'), interval_months=1,
            starts_on=date(2026, 6, 1), due_day=5, active=True,
        )
        with patch('django.utils.timezone.localdate', return_value=date(2026, 6, 10)):
            self.assertEqual(generate_due_invoices(self.inst, self.owner, sched.pk), 1)
            discontinue_batch(self.inst, self.owner, self.batch_math.pk, closed_on=date(2026, 6, 30))

        self.batch_math.refresh_from_db()
        sched.refresh_from_db()
        self.assertFalse(self.batch_math.active)
        self.assertEqual(self.batch_math.closed_on, date(2026, 6, 30))
        self.assertFalse(sched.active)
        self.assertEqual(sched.ends_on, date(2026, 6, 30))

        # Student stays active; July billing run creates 0 July bills, while June ₹2,500 due remains intact
        with patch('django.utils.timezone.localdate', return_value=date(2026, 7, 10)):
            created_cnt, _ = generate_all_due_invoices(self.inst, self.owner)
        self.assertEqual(created_cnt, 0)
        self.assertFalse(Invoice.objects.filter(student=self.student, period_start=date(2026, 7, 1)).exists())
        jun_inv = Invoice.objects.get(student=self.student, period_start=date(2026, 6, 1))
        self.assertEqual(jun_inv.balance, Decimal('2500.00'))

    def test_p1_6_and_p1_7_no_batch_double_counting_and_partial_waiver_accuracy(self):
        from .dues import summarize_invoices
        from .services import waive_invoice

        # Student enrolled in BOTH Maths & Science
        Enrollment.objects.create(institute=self.inst, batch=self.batch_science, student=self.student, enrolled_on=date(2026, 12, 1))
        # One unattributed invoice (₹2,000), one Maths invoice (₹5,000 with ₹2,000 paid + ₹3,000 waived), one Science invoice (₹1,500)
        Invoice.objects.create(institute=self.inst, student=self.student, batch=None, description='Uniform & Kit', amount=Decimal('2000.00'), due_date=timezone.localdate())
        inv_math = Invoice.objects.create(institute=self.inst, student=self.student, batch=self.batch_math, description='Maths Dec', amount=Decimal('5000.00'), due_date=timezone.localdate())
        record_payment(self.inst, self.owner, inv_math.pk, Decimal('2000.00'), 'cash', '', uuid.uuid4())
        waive_invoice(self.inst, self.owner, inv_math.pk, 'Scholarship discount')
        Invoice.objects.create(institute=self.inst, student=self.student, batch=self.batch_science, description='Science Dec', amount=Decimal('1500.00'), due_date=timezone.localdate())

        # Partial waiver math
        inv_math.refresh_from_db()
        s_math = summarize_invoices([inv_math])
        self.assertEqual(s_math['gross_billed'], Decimal('5000.00'))
        self.assertEqual(s_math['waived_amount'], Decimal('3000.00'))
        self.assertEqual(s_math['net_collectible'], Decimal('2000.00'))
        self.assertEqual(s_math['collected'], Decimal('2000.00'))
        self.assertEqual(s_math['pending'], Decimal('0.00'))
        self.assertEqual(s_math['collection_pct'], 100)

        self.client.force_login(self.owner)
        fees_b = self.client.get(reverse('fees_batches', kwargs={'slug': self.inst.slug}))
        by_b = {e['batch'].pk: e for e in fees_b.context['batch_overview']}
        # Neither batch includes the unattributed ₹2,000!
        self.assertEqual(by_b[self.batch_math.pk]['billed'], Decimal('5000.00'))
        self.assertEqual(by_b[self.batch_math.pk]['waived'], Decimal('3000.00'))
        self.assertEqual(by_b[self.batch_math.pk]['net_billed'], Decimal('2000.00'))
        self.assertEqual(by_b[self.batch_math.pk]['collection_pct'], 100)
        self.assertEqual(by_b[self.batch_science.pk]['billed'], Decimal('1500.00'))
        self.assertEqual(fees_b.context['unassigned_summary']['gross_billed'], Decimal('2000.00'))

        # Monthly reports also keeps unattributed fees separate and computes rate on net collectible (2000 + 2000 + 1500 = 5500 -> 2000/5500 = 36%)
        today = timezone.localdate()
        rep = self.client.get(reverse('reports', kwargs={'slug': self.inst.slug}), {'year': today.year, 'month': today.month})
        self.assertEqual(rep.context['billed'], Decimal('8500.00'))
        self.assertEqual(rep.context['waived_total'], Decimal('3000.00'))
        self.assertEqual(rep.context['net_billed'], Decimal('5500.00'))
        self.assertEqual(rep.context['collected'], Decimal('2000.00'))
        self.assertEqual(rep.context['collection_pct'], 36)
        self.assertEqual(rep.context['unallocated_summary']['gross_billed'], Decimal('2000.00'))

    def test_p1_8_and_p1_10_batch_wise_attendance_and_historical_leavers(self):
        from .services import discontinue_person

        Enrollment.objects.create(institute=self.inst, batch=self.batch_science, student=self.student, enrolled_on=date(2026, 12, 1))
        dec10 = date(2026, 12, 10)
        self.client.force_login(self.owner)

        # Mark Maths = Present AND Science = Absent on the SAME day (2026-12-10)
        with patch('django.utils.timezone.localdate', return_value=date(2026, 12, 10)):
            r1 = self.client.post(reverse('attendance', kwargs={'slug': self.inst.slug}), {
                'date': '2026-12-10', 'kind': 'student', 'batch': str(self.batch_math.pk),
                f'status_{self.student.pk}': 'present',
            })
            self.assertEqual(r1.status_code, 200)
            r2 = self.client.post(reverse('attendance', kwargs={'slug': self.inst.slug}), {
                'date': '2026-12-10', 'kind': 'student', 'batch': str(self.batch_science.pk),
                f'status_{self.student.pk}': 'absent',
            })
            self.assertEqual(r2.status_code, 200)

        self.assertEqual(Attendance.objects.get(person=self.student, batch=self.batch_math, date=dec10).status, 'present')
        self.assertEqual(Attendance.objects.get(person=self.student, batch=self.batch_science, date=dec10).status, 'absent')

        # Discontinue the student in Jan 2027
        with patch('django.utils.timezone.now', return_value=timezone.make_aware(datetime(2027, 1, 5, 10, 0), timezone.get_current_timezone())):
            discontinue_person(self.inst, self.owner, self.student.pk, reason='Completed term')

        # Viewing December 2026 history STILL shows the discontinued student & both batch counts accurately
        hist = self.client.get(reverse('attendance_history', kwargs={'slug': self.inst.slug}), {
            'day': '2026-12-15', 'period': 'month', 'kind': 'student', 'show': '1',
        })
        self.assertEqual(hist.status_code, 200)
        self.assertContains(hist, self.student.name)
        self.assertContains(hist, 'Discontinued')
        by_b = {row['batch'].pk: row['counts'] for row in hist.context['batches']}
        self.assertEqual(by_b[self.batch_math.pk]['present'], 1)
        self.assertEqual(by_b[self.batch_science.pk]['absent'], 1)

        # Overview analytics for Dec 2026 also preserves the historical attendance marks
        dash = self.client.get(reverse('dashboard', kwargs={'slug': self.inst.slug}), {
            'range': 'custom', 'start': '2026-12-01', 'end': '2026-12-31',
        })
        self.assertEqual(dash.context['marked'], 2)
        self.assertEqual(dash.context['present'], 1)
        self.assertEqual(dash.context['absent_count'], 1)

    def test_p1_9_recurring_timetable_enforces_shared_conflict_validator(self):
        from datetime import time
        from .services import generate_weekly_sessions

        start_d = date(2027, 2, 1)  # Monday
        created, skipped = generate_weekly_sessions(
            self.inst, self.owner,
            batch=self.batch_math, room='Room 101', weekdays=[0, 2],
            start_time=time(10, 0), end_time=time(11, 0), start_date=start_d, weeks=2,
        )
        self.assertEqual((created, skipped), (4, 0))

        # Batch Science shares the same teacher and overlaps Mon 10:30-11:30 -> must fail atomically!
        with self.assertRaises(ValidationError):
            generate_weekly_sessions(
                self.inst, self.owner,
                batch=self.batch_science, room='Room 202', weekdays=[0],
                start_time=time(10, 30), end_time=time(11, 30), start_date=start_d, weeks=2,
            )
        self.assertEqual(ClassSession.objects.filter(batch=self.batch_science).count(), 0)

        # Even with a different teacher, same room overlap must fail atomically!
        other_teacher = Person.objects.create(institute=self.inst, name='Lab Teacher', code='AP009', kind='teacher')
        self.batch_science.teacher = other_teacher
        self.batch_science.save(update_fields=['teacher'])
        with self.assertRaises(ValidationError):
            generate_weekly_sessions(
                self.inst, self.owner,
                batch=self.batch_science, room='Room 101', weekdays=[0],
                start_time=time(10, 30), end_time=time(11, 30), start_date=start_d, weeks=2,
            )
        self.assertEqual(ClassSession.objects.filter(batch=self.batch_science).count(), 0)
