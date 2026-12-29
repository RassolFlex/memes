# Generated cleanly for typed tags (TagGroup + Tag.group)

import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("catalog", "0007_clear_legacy_folder_sort_order"),
    ]

    operations = [
        migrations.CreateModel(
            name="TagGroup",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=100, unique=True, verbose_name="Название группы")),
                (
                    "slug",
                    models.SlugField(
                        blank=True,
                        help_text="Заполнится автоматически из названия, если оставить пустым.",
                        max_length=120,
                        unique=True,
                        verbose_name="URL-слаг",
                    ),
                ),
                ("description", models.CharField(blank=True, default="", max_length=255, verbose_name="Описание")),
                (
                    "color",
                    models.CharField(
                        blank=True,
                        default="",
                        help_text="Например: #ffb020",
                        max_length=16,
                        verbose_name="Цвет (hex)",
                    ),
                ),
                ("sort_order", models.IntegerField(db_index=True, default=0, verbose_name="Порядок сортировки")),
                (
                    "is_system",
                    models.BooleanField(
                        default=False,
                        help_text="Группа для автоматических тегов (мат, гринскрин, длинный и т.п.).",
                        verbose_name="Служебная группа",
                    ),
                ),
                ("show_in_sidebar", models.BooleanField(default=True, verbose_name="Показывать в сайдбаре")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="Создана")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="Обновлена")),
            ],
            options={
                "verbose_name": "Группа тегов",
                "verbose_name_plural": "Группы тегов",
                "ordering": ["is_system", "sort_order", "name", "id"],
            },
        ),
        migrations.AddField(
            model_name="tag",
            name="created_at",
            field=models.DateTimeField(
                auto_now_add=True,
                default=django.utils.timezone.now,
                verbose_name="Создан",
            ),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="tag",
            name="updated_at",
            field=models.DateTimeField(auto_now=True, verbose_name="Обновлен"),
        ),
        migrations.AddField(
            model_name="tag",
            name="group",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="tags",
                to="catalog.taggroup",
                verbose_name="Группа",
            ),
        ),
        migrations.AlterField(
            model_name="tag",
            name="slug",
            field=models.SlugField(blank=True, max_length=100, unique=True, verbose_name="URL-слаг"),
        ),
        migrations.AlterModelOptions(
            name="tag",
            options={
                "ordering": ["group__is_system", "group__sort_order", "name"],
                "verbose_name": "Тег",
                "verbose_name_plural": "Теги",
            },
        ),
    ]
