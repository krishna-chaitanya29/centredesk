"""Idempotently create fee invoices through today for all active student schedules."""
from django.core.management.base import BaseCommand
from django.core.exceptions import ValidationError
from core.models import BillingSchedule
from core.services import generate_due_invoices

class Command(BaseCommand):
    help = 'Generate due monthly, two-month and quarterly fee invoices (safe to repeat).'
    def handle(self, *args, **options):
        created = 0
        failed = 0
        for schedule in BillingSchedule.objects.filter(active=True, student__active=True).select_related('institute'):
            try: created += generate_due_invoices(schedule.institute, None, schedule.pk)
            except ValidationError as error:
                failed += 1
                self.stderr.write(f'Schedule {schedule.pk}: {"; ".join(error.messages)}')
        self.stdout.write(f'Created {created} due invoice(s); {failed} schedule(s) need attention.')
