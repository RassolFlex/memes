"""Удаляет устаревшую модель Folder и поле Meme.folder, обновляет индексы и сортировку Meme."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("catalog", "0009_migrate_folders_to_typed_tags"),
    ]

    operations = [
        migrations.RemoveIndex(
            model_name="meme",
            name="catalog_mem_status_3af5a9_idx",
        ),
        migrations.RemoveField(
            model_name="meme",
            name="folder",
        ),
        migrations.AlterModelOptions(
            name="meme",
            options={
                "ordering": ["-added_at", "-id"],
                "verbose_name": "Мем",
                "verbose_name_plural": "Мемы",
            },
        ),
        migrations.AddIndex(
            model_name="meme",
            index=models.Index(fields=["status", "views_count"], name="catalog_mem_status_views_idx"),
        ),
        migrations.AddIndex(
            model_name="meme",
            index=models.Index(fields=["status", "rating_avg"], name="catalog_mem_status_rating_idx"),
        ),
        migrations.DeleteModel(
            name="Folder",
        ),
    ]
