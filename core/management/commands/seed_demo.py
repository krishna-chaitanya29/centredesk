from datetime import timedelta
from decimal import Decimal
from django.conf import settings
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from core.models import Institute, Membership, Subscription, Person, PersonStatusEvent, Batch, Enrollment, ClassSession, Invoice, Attendance
from core.services import record_payment
import uuid

class Command(BaseCommand):
    help = 'Create an isolated local demo once. Never resets existing users or data.'
    @transaction.atomic
    def handle(self, *args, **options):
        if not settings.DEBUG: raise CommandError('Demo seed is disabled when DEBUG=0.')
        if Institute.objects.filter(slug='brightpath').exists():
            self.stdout.write('Demo already exists; no records or passwords changed.')
            return
        names = ['owner', 'manager', 'teacher', 'accountant', 'viewer', 'otherowner']
        if User.objects.filter(username__in=names).exists(): raise CommandError('Demo usernames conflict with existing accounts. Use a fresh local database.')
        today = timezone.localdate()
        t = Institute.objects.create(name='BrightPath Academy', slug='brightpath')
        Subscription.objects.create(institute=t, plan='growth', valid_until=today + timedelta(days=14))
        users = {}
        for role in names[:-1]:
            user = User.objects.create_user(role, email=f'{role}@example.test', password='DemoPass!2026')
            Membership.objects.create(user=user, institute=t, role=role)
            users[role] = user
        teachers = [Person.objects.create(institute=t, name=name, code=f'T-{i+1:03}', kind='teacher', email=f'teacher{i+1}@example.test') for i,name in enumerate(['Ananya Rao', 'Vikram Shah', 'Meera Nair'])]
        staff = Person.objects.create(institute=t, name='Kiran Das', code='ST-001', kind='staff')
        students = [Person.objects.create(institute=t, name=name, code=f'S-{i+1:03}', kind='student', guardian='Demo guardian', school_roll_number=f'SCH-{i+1:03}', standard_fee=Decimal('4500'), phone='9876543210' if i == 0 else '', email=f'student{i+1}@example.test', joined_on=today-timedelta(days=14+i)) for i,name in enumerate(['Aarav Kumar', 'Diya Sharma', 'Ishaan Patel', 'Kavya Reddy', 'Rohan Mehta', 'Sana Ali', 'Aditya Verma', 'Nisha Iyer', 'Arjun Sen', 'Tara Joseph', 'Dev Kapoor', 'Maya Menon'])]
        for idx,(name,course) in enumerate([('JEE Foundation · A', 'Mathematics & physics'), ('Spoken English · B', 'Communication skills'), ('Python Essentials', 'Programming fundamentals')]):
            b = Batch.objects.create(institute=t, name=name, course=course, teacher=teachers[idx])
            if idx == 0:
                b.additional_teachers.add(teachers[1])
                b.staff_members.add(staff)
            for student in students[idx*4:idx*4+4]: Enrollment.objects.create(institute=t, batch=b, student=student)
            start = timezone.now().replace(minute=0, second=0, microsecond=0) + timedelta(hours=idx+2)
            ClassSession.objects.create(institute=t, batch=b, starts_at=start, ends_at=start+timedelta(hours=1), room=f'Room {idx+1}')
        for idx,s in enumerate(students):
            inv = Invoice.objects.create(institute=t, student=s, description='Monthly tuition fee · demo', amount=Decimal('4500'), due_date=today+timedelta(days=5) if idx>4 else today-timedelta(days=3))
            if idx % 3 != 0:
                record_payment(t, users['owner'], inv.pk, Decimal('4500') if idx%3==1 else Decimal('2000'), 'cash', 'Demo cash collection', uuid.uuid4())
            if idx<9: Attendance.objects.create(institute=t, person=s, date=today, status='present' if idx<7 else 'absent', recorded_by=users['teacher'])
        other = Institute.objects.create(name='Northstar Training', slug='northstar')
        Subscription.objects.create(institute=other, valid_until=today+timedelta(days=14))
        user = User.objects.create_user('otherowner', password='DemoPass!2026')
        Membership.objects.create(institute=other, user=user, role='owner')
        Person.objects.create(institute=other, name='Isolated demo student', code='NS-001', kind='student')
        PersonStatusEvent.objects.bulk_create([PersonStatusEvent(institute_id=p.institute_id, person=p, active=p.active) for p in Person.objects.filter(institute__in=[t, other])])
        self.stdout.write(self.style.SUCCESS('Created BrightPath and isolated Northstar demo institutes. Local usernames: owner, manager, teacher, accountant, viewer, otherowner. Password: DemoPass!2026'))
