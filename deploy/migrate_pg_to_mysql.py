#!/usr/bin/env python3
"""Migrate all CentreDesk data from PostgreSQL (SOURCE_DATABASE_URL) to MySQL HeatWave (TARGET_DATABASE_URL).

Usage:
    SOURCE_DATABASE_URL="postgresql://..." TARGET_DATABASE_URL="mysql://..." \
        .venv/bin/python deploy/migrate_pg_to_mysql.py
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import re
import sys

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def ensure_mysql_database_exists(target_cfg: dict) -> None:
    if target_cfg.get('ENGINE') != 'django.db.backends.mysql':
        return
    import pymysql

    db_name = target_cfg['NAME']
    if not re.fullmatch(r'[A-Za-z0-9_]+', db_name):
        raise ValueError(f'Unsafe MySQL database identifier: {db_name!r}')

    connect_kwargs = {
        'host': target_cfg['HOST'],
        'port': int(target_cfg.get('PORT') or 3306),
        'user': target_cfg['USER'],
        'password': target_cfg['PASSWORD'],
        'charset': 'utf8mb4',
        'autocommit': True,
    }
    opts = target_cfg.get('OPTIONS') or {}
    if 'ssl' in opts:
        connect_kwargs['ssl'] = opts['ssl']

    conn = pymysql.connect(**connect_kwargs)
    try:
        with conn.cursor() as cur:
            cur.execute(
                f'CREATE DATABASE IF NOT EXISTS `{db_name}` '
                'CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci'
            )
    finally:
        conn.close()


@contextmanager
def _preserve_auto_timestamps(model):
    saved = []
    for field in model._meta.local_concrete_fields:
        auto_now = getattr(field, 'auto_now', False)
        auto_now_add = getattr(field, 'auto_now_add', False)
        if auto_now or auto_now_add:
            saved.append((field, auto_now, auto_now_add))
            field.auto_now = False
            field.auto_now_add = False
    try:
        yield
    finally:
        for field, auto_now, auto_now_add in saved:
            field.auto_now = auto_now
            field.auto_now_add = auto_now_add


def get_ordered_models():
    from django.contrib.auth.models import Group, User
    from django.contrib.sessions.models import Session
    from core import models as core_models

    return [
        Group,
        User,
        core_models.Institute,
        core_models.PlatformPage,
        core_models.OfficialSiteConfig,
        core_models.PlatformAlert,
        core_models.PlatformPlanConfig,
        core_models.Membership,
        core_models.Subscription,
        core_models.SubscriptionOrder,
        core_models.Person,
        core_models.PersonStatusEvent,
        core_models.WhatsAppConnection,
        core_models.AcademicYear,
        core_models.Batch,
        core_models.Enrollment,
        core_models.ClassSession,
        core_models.Attendance,
        core_models.AttendanceDisplayPreference,
        core_models.PaymentGatewayConnection,
        core_models.BillingSchedule,
        core_models.BillingWaiver,
        core_models.Invoice,
        core_models.Payment,
        core_models.OnlinePaymentAttempt,
        core_models.GatewayWebhookEvent,
        core_models.Enquiry,
        core_models.AuditEvent,
        Session,
    ]


def _clone_instance(model, src_obj):
    from django.db import models

    attrs = {}
    for field in model._meta.local_concrete_fields:
        val = getattr(src_obj, field.attname)
        if isinstance(field, models.BinaryField) and val is not None:
            val = bytes(val)
        elif (
            model.__name__ == 'OnlinePaymentAttempt'
            and field.attname == 'provider_link_id'
            and val == ''
        ):
            val = None
        attrs[field.attname] = val
    return model(**attrs)


def _copy_through_table(through_model, source_alias: str, target_alias: str) -> tuple[int, int]:
    rows = list(through_model.objects.using(source_alias).all().order_by('pk'))
    if rows:
        clones = [_clone_instance(through_model, row) for row in rows]
        through_model.objects.using(target_alias).bulk_create(clones, batch_size=250)
    src_count = len(rows)
    dst_count = through_model.objects.using(target_alias).count()
    if src_count != dst_count:
        raise RuntimeError(
            f'M2M count mismatch on {through_model._meta.label}: source={src_count}, target={dst_count}'
        )
    return src_count, dst_count


def _copy_permission_m2m(owner_model, attr_name: str, source_alias: str, target_alias: str) -> tuple[int, int]:
    from django.contrib.auth.models import Permission

    target_perms = {
        (p.content_type.app_label, p.content_type.model, p.codename): p
        for p in Permission.objects.using(target_alias).select_related('content_type').all()
    }
    src_links = 0
    dst_links = 0
    for src_owner in owner_model.objects.using(source_alias).all().order_by('pk'):
        perms = list(getattr(src_owner, attr_name).select_related('content_type').all())
        if not perms:
            continue
        src_links += len(perms)
        mapped = []
        for perm in perms:
            key = (perm.content_type.app_label, perm.content_type.model, perm.codename)
            if key not in target_perms:
                raise RuntimeError(f'Missing target permission {key!r} for {owner_model.__name__} pk={src_owner.pk}')
            mapped.append(target_perms[key])
        dst_owner = owner_model.objects.using(target_alias).get(pk=src_owner.pk)
        getattr(dst_owner, attr_name).set(mapped)
        dst_links += getattr(dst_owner, attr_name).count()
    if src_links != dst_links:
        raise RuntimeError(
            f'Permission M2M mismatch on {owner_model.__name__}.{attr_name}: source={src_links}, target={dst_links}'
        )
    return src_links, dst_links


def _reset_mysql_auto_increment(target_alias: str, models_list) -> None:
    from django.db import connections, models

    conn = connections[target_alias]
    if conn.vendor != 'mysql':
        return
    with conn.cursor() as cur:
        for model in models_list:
            pk_field = model._meta.pk
            if not isinstance(pk_field, (models.AutoField, models.BigAutoField, models.SmallAutoField)):
                continue
            table = model._meta.db_table
            pk_col = pk_field.column
            cur.execute(f'SELECT COALESCE(MAX(`{pk_col}`), 0) FROM `{table}`')
            max_id = int(cur.fetchone()[0] or 0)
            next_id = max_id + 1
            cur.execute(f'ALTER TABLE `{table}` AUTO_INCREMENT = {next_id}')


def copy_database_records(
    source_alias: str,
    target_alias: str,
    *,
    flush_target: bool = False,
) -> dict[str, tuple[int, int]]:
    from django.contrib.auth.models import Group, User
    from django.db import transaction
    from django.db.models import Sum
    from django.db.models.functions import Length
    from core import models as core_models

    ordered_models = get_ordered_models()
    through_models = [
        User.groups.through,
        core_models.PlatformAlert.target_institutes.through,
        core_models.Batch.additional_teachers.through,
        core_models.Batch.staff_members.through,
    ]

    if not flush_target:
        if User.objects.using(target_alias).exists() or core_models.Institute.objects.using(target_alias).exists():
            raise RuntimeError(
                'Target database already contains User or Institute rows. '
                'Pass --reset-target only if you intend to replace target data.'
            )

    summary: dict[str, tuple[int, int]] = {}
    with transaction.atomic(using=target_alias):
        if flush_target:
            for through in reversed(through_models):
                through.objects.using(target_alias).all().delete()
            User.user_permissions.through.objects.using(target_alias).all().delete()
            Group.permissions.through.objects.using(target_alias).all().delete()
            for model in reversed(ordered_models):
                model.objects.using(target_alias).all().delete()

        for model in ordered_models:
            pk_name = model._meta.pk.attname
            src_rows = list(model.objects.using(source_alias).all().order_by(pk_name))
            if src_rows:
                clones = [_clone_instance(model, row) for row in src_rows]
                with _preserve_auto_timestamps(model):
                    model.objects.using(target_alias).bulk_create(clones, batch_size=200)
            src_count = len(src_rows)
            dst_count = model.objects.using(target_alias).count()
            if src_count != dst_count:
                raise RuntimeError(
                    f'Row count mismatch for {model._meta.label}: source={src_count}, target={dst_count}'
                )
            summary[model._meta.label] = (src_count, dst_count)

        for through in through_models:
            summary[through._meta.label] = _copy_through_table(through, source_alias, target_alias)

        summary['auth.Group.permissions'] = _copy_permission_m2m(Group, 'permissions', source_alias, target_alias)
        summary['auth.User.user_permissions'] = _copy_permission_m2m(User, 'user_permissions', source_alias, target_alias)

        src_photo_bytes = (
            core_models.Person.objects.using(source_alias)
            .filter(photo_jpeg__isnull=False)
            .aggregate(total=Sum(Length('photo_jpeg')))['total']
            or 0
        )
        dst_photo_bytes = (
            core_models.Person.objects.using(target_alias)
            .filter(photo_jpeg__isnull=False)
            .aggregate(total=Sum(Length('photo_jpeg')))['total']
            or 0
        )
        if src_photo_bytes != dst_photo_bytes:
            raise RuntimeError(
                f'Person.photo_jpeg byte total mismatch: source={src_photo_bytes}, target={dst_photo_bytes}'
            )
        summary['core.Person.photo_jpeg_bytes'] = (int(src_photo_bytes), int(dst_photo_bytes))

    _reset_mysql_auto_increment(target_alias, ordered_models + through_models)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description='Migrate CentreDesk PostgreSQL database to MySQL HeatWave.')
    parser.add_argument(
        '--reset-target',
        action='store_true',
        help='Clear existing application rows in TARGET_DATABASE_URL before copying.',
    )
    args = parser.parse_args()

    source_url = os.environ.get('SOURCE_DATABASE_URL', '').strip()
    target_url = os.environ.get('TARGET_DATABASE_URL', '').strip()
    if not source_url or not target_url:
        print('ERROR: Both SOURCE_DATABASE_URL and TARGET_DATABASE_URL must be set.', file=sys.stderr)
        return 2
    if source_url == target_url:
        print('ERROR: SOURCE_DATABASE_URL and TARGET_DATABASE_URL must differ.', file=sys.stderr)
        return 2

    os.environ['DATABASE_URL'] = target_url
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

    from config.settings import build_database_config

    target_cfg = build_database_config({'DATABASE_URL': target_url})
    source_cfg = build_database_config({'DATABASE_URL': source_url})

    print(
        f"Preparing target database ({target_cfg['ENGINE']} @ {target_cfg.get('HOST')}:{target_cfg.get('PORT')}/{target_cfg.get('NAME')})..."
    )
    ensure_mysql_database_exists(target_cfg)

    import django
    from django.conf import settings
    from django.core.management import call_command
    from django.db import connections

    django.setup()
    settings.DATABASES['default'] = target_cfg
    settings.DATABASES['source_pg'] = source_cfg
    connections._settings = connections.configure_settings(settings.DATABASES)

    print('Applying Django migrations on target database...')
    call_command('migrate', database='default', interactive=False, verbosity=1)
    print('Creating shared database cache table (centredesk_cache) on target database...')
    call_command('createcachetable', database='default', verbosity=1)

    print('Copying all records from source_pg -> default (MySQL HeatWave)...')
    summary = copy_database_records('source_pg', 'default', flush_target=args.reset_target)

    print('\nMigration Parity Report:')
    print(f"{'Model / Relation':<42} {'Source':>10} {'Target':>10}")
    print('-' * 64)
    for label, (src_c, dst_c) in summary.items():
        print(f'{label:<42} {src_c:>10} {dst_c:>10}')
    print('-' * 64)
    print('SUCCESS: 100% row-count and binary photo byte parity verified.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
