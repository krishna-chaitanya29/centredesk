"""Migrate legacy Person.photo_jpeg blobs out of SQL into OCI Object Storage."""
from django.core.management.base import BaseCommand
from django.db import transaction

from core.models import Person
from core.storage import download_photo_bytes, save_person_photo


class Command(BaseCommand):
    help = 'Upload legacy Person.photo_jpeg database blobs to object storage and clear photo_jpeg in SQL.'

    def handle(self, *args, **options):
        qs = Person.objects.filter(photo_jpeg__isnull=False).order_by('pk')
        total = qs.count()
        if total == 0:
            self.stdout.write(self.style.SUCCESS('No legacy DB-row photos remain.'))
            return

        migrated = 0
        total_bytes = 0
        for person in qs:
            raw = bytes(person.photo_jpeg)
            with transaction.atomic():
                key = save_person_photo(person, raw)
                fetched = download_photo_bytes(key)
                if fetched != raw:
                    raise RuntimeError(f'Verification mismatch for Person pk={person.pk} key={key}')
            migrated += 1
            total_bytes += len(raw)
            self.stdout.write(f'Migrated Person pk={person.pk} ({person.code}) -> {key} ({len(raw)} bytes)')

        remaining = Person.objects.filter(photo_jpeg__isnull=False).count()
        if remaining != 0:
            raise RuntimeError(f'{remaining} legacy DB-row photo(s) still remain.')
        self.stdout.write(self.style.SUCCESS(f'Migrated {migrated} photo(s) ({total_bytes} bytes) to object storage; 0 DB blobs remain.'))
