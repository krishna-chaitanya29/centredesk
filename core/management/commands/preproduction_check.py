"""Read-only release gate. It reports blockers; it does not configure a deployment."""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.models import Count, Sum
from django.db.models.functions import Length


def configuration_blockers(config):
    issues = []
    if config.DEBUG:
        issues.append('DEBUG must be off.')
    if config.PRIVATE_TUNNEL_MODE:
        issues.append('PRIVATE_TUNNEL_MODE is for SSH-only staging, not public production.')
    if config.DATABASES['default']['ENGINE'] not in ('django.db.backends.postgresql', 'django.db.backends.mysql'):
        issues.append('Use MySQL HeatWave or PostgreSQL for a public deployment; SQLite is local-only.')
    if config.SECRET_KEY == 'local-development-only-change-before-deployment' or len(config.SECRET_KEY) < 50:
        issues.append('Set a unique SECRET_KEY of at least 50 characters.')
    hosts = [host.strip() for host in config.ALLOWED_HOSTS]
    if not hosts or any(host in ('', '*', 'testserver') for host in hosts) or all(host in ('localhost', '127.0.0.1', '[::1]') for host in hosts):
        issues.append('Set explicit public ALLOWED_HOSTS without wildcard, testserver, or only loopback names.')
    origins = config.CSRF_TRUSTED_ORIGINS
    if not origins or any(not origin.startswith('https://') for origin in origins):
        issues.append('Set HTTPS CSRF_TRUSTED_ORIGINS for the public origin.')
    if not (config.SESSION_COOKIE_SECURE and config.CSRF_COOKIE_SECURE and config.SECURE_SSL_REDIRECT):
        issues.append('Enable secure session/CSRF cookies and HTTPS redirect.')
    if config.SECURE_HSTS_SECONDS <= 0:
        issues.append('Enable HSTS after the HTTPS domain is confirmed.')
    if config.CACHES['default']['BACKEND'] == 'django.core.cache.backends.locmem.LocMemCache':
        issues.append('Configure a shared cache: per-process login and public lookup throttles are insufficient.')
    if 'console.EmailBackend' in config.EMAIL_BACKEND or config.DEFAULT_FROM_EMAIL.endswith('@localhost') or not config.EMAIL_HOST:
        issues.append('Configure real email delivery and a non-localhost sender.')
    if config.SANDBOX_ENABLED:
        issues.append('Disable sandbox payment and subscription actions.')
    return issues


class Command(BaseCommand):
    help = 'Read-only pre-production configuration, migration, and photo-storage checks.'

    def add_arguments(self, parser):
        parser.add_argument('--skip-database', action='store_true', help='Inspect settings without connecting to the database.')

    def handle(self, *args, **options):
        blockers = configuration_blockers(settings)
        if not options['skip_database']:
            try:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT 1')
                    cursor.fetchone()
                executor = MigrationExecutor(connection)
                if executor.migration_plan(executor.loader.graph.leaf_nodes()):
                    blockers.append('Database migrations are pending.')
                from core.models import Person
                obj_photos = Person.objects.exclude(photo_object_key='').aggregate(count=Count('id'), bytes=Sum('photo_size_bytes'))
                db_photos = Person.objects.filter(photo_jpeg__isnull=False).aggregate(count=Count('id'), bytes=Sum(Length('photo_jpeg')))
                self.stdout.write(
                    f"Database connection: OK; object-storage photos: {obj_photos['count']} ({obj_photos['bytes'] or 0} bytes); "
                    f"legacy DB-row photos: {db_photos['count']} ({db_photos['bytes'] or 0} bytes)."
                )
            except Exception as error:
                blockers.append(f'Database check failed: {type(error).__name__}.')
        self.stdout.write('Manual release gates: verify encrypted database backups and a separate restore; TLS/proxy headers; email delivery; real-device accessibility; load tests; and privacy/legal copy.')
        if blockers:
            for item in blockers:
                self.stderr.write(f'BLOCK: {item}')
            raise CommandError(f'{len(blockers)} pre-production blocker(s) remain.')
        self.stdout.write(self.style.SUCCESS('Automated configuration and database checks passed. Manual release gates remain.'))
