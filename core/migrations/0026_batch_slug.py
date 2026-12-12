from django.db import migrations, models
from django.utils.text import slugify


def _backfill_batch_slugs(apps, schema_editor):
    alias = schema_editor.connection.alias
    Batch = apps.get_model('core', 'Batch')
    used_by_inst = {}
    for batch in Batch.objects.using(alias).all().order_by('institute_id', 'pk'):
        used = used_by_inst.setdefault(batch.institute_id, set())
        base = slugify(batch.name)[:100] or 'batch'
        candidate = base
        idx = 2
        while candidate in used:
            suffix = f'-{idx}'
            candidate = f'{base[:120 - len(suffix)]}{suffix}'
            idx += 1
        used.add(candidate)
        if batch.slug != candidate:
            Batch.objects.using(alias).filter(pk=batch.pk).update(slug=candidate)


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0025_attendance_quick_grid_layout'),
    ]

    operations = [
        migrations.AddField(
            model_name='batch',
            name='slug',
            field=models.SlugField(blank=True, default='', max_length=120),
        ),
        migrations.RunPython(_backfill_batch_slugs, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name='batch',
            constraint=models.UniqueConstraint(fields=('institute', 'slug'), name='unique_batch_slug'),
        ),
    ]
