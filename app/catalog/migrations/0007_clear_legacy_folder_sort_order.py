"""Сбрасывает устаревший жесткий порядок 0..15/999 у категорий в 0 (автосортировка по активности)."""
from django.db import migrations


def clear_legacy_sort_order(apps, schema_editor):
    Folder = apps.get_model("catalog", "Folder")
    Folder.objects.update(sort_order=0)


class Migration(migrations.Migration):

    dependencies = [
        ("catalog", "0006_alter_folder_options_alter_meme_options_and_more"),
    ]

    operations = [
        migrations.RunPython(clear_legacy_sort_order, migrations.RunPython.noop),
    ]
