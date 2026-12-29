"""Добавляет модели Collection (manual/smart/hybrid + SEO) и CollectionItem."""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("catalog", "0010_remove_folder_model"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Collection",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("title", models.CharField(max_length=160, verbose_name="Название подборки")),
                (
                    "slug",
                    models.SlugField(
                        blank=True,
                        help_text="Заполнится автоматически из названия, если оставить пустым.",
                        max_length=180,
                        unique=True,
                        verbose_name="URL-слаг",
                    ),
                ),
                (
                    "mode",
                    models.CharField(
                        choices=[
                            ("manual", "Ручная"),
                            ("smart", "Умная (по правилам)"),
                            ("hybrid", "Гибридная (правила + закреп/исключение)"),
                        ],
                        db_index=True,
                        default="manual",
                        max_length=16,
                        verbose_name="Режим наполнения",
                    ),
                ),
                (
                    "visibility",
                    models.CharField(
                        choices=[
                            ("public", "Публичная"),
                            ("unlisted", "По ссылке"),
                            ("private", "Приватная"),
                        ],
                        db_index=True,
                        default="private",
                        max_length=16,
                        verbose_name="Видимость",
                    ),
                ),
                (
                    "is_editorial",
                    models.BooleanField(
                        db_index=True,
                        default=False,
                        help_text="Витринная / SEO-подборка от редакции сайта (доступна только администраторам).",
                        verbose_name="Редакционная подборка",
                    ),
                ),
                (
                    "is_featured",
                    models.BooleanField(
                        db_index=True,
                        default=False,
                        help_text="Выводить в витринной полоске подборок на главной странице (для публичных редакционных).",
                        verbose_name="Показывать на главной",
                    ),
                ),
                ("sort_order", models.IntegerField(db_index=True, default=0, verbose_name="Порядок сортировки")),
                (
                    "rules",
                    models.JSONField(
                        blank=True,
                        default=dict,
                        help_text=(
                            "Для smart/hybrid. Ключи: q, include_tags (список), include_tags_any (список), "
                            "exclude_tags (список), group, kind (video/audio), orient (h/v/sq), dur (s/m/l/xl), "
                            "min_dur, max_dur, added_from (YYYY-MM-DD), added_to (YYYY-MM-DD), added_month (YYYY-MM), "
                            "min_rating, min_views, sort (new/popular/downloads/rating/name/short/long), limit (1..500)."
                        ),
                        verbose_name="Правила выборки (JSON)",
                    ),
                ),
                (
                    "h1",
                    models.CharField(
                        blank=True,
                        default="",
                        help_text="Если пусто - используется название подборки.",
                        max_length=220,
                        verbose_name="SEO H1",
                    ),
                ),
                (
                    "meta_title",
                    models.CharField(
                        blank=True,
                        default="",
                        help_text="Если пусто - «Название - Каталог мемов».",
                        max_length=220,
                        verbose_name="SEO Title",
                    ),
                ),
                (
                    "meta_description",
                    models.CharField(blank=True, default="", max_length=320, verbose_name="SEO Meta Description"),
                ),
                (
                    "intro_text",
                    models.TextField(
                        blank=True,
                        default="",
                        help_text="Выводится под заголовком H1 над сеткой мемов.",
                        verbose_name="Описание / верхний SEO-текст",
                    ),
                ),
                (
                    "bottom_text",
                    models.TextField(
                        blank=True,
                        default="",
                        help_text="Выводится под сеткой мемов (для длинных SEO-описаний).",
                        verbose_name="Нижний SEO-текст",
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="Создана")),
                ("updated_at", models.DateTimeField(auto_now=True, db_index=True, verbose_name="Обновлена")),
                (
                    "owner",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="collections",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="Владелец",
                    ),
                ),
            ],
            options={
                "verbose_name": "Подборка",
                "verbose_name_plural": "Подборки",
                "ordering": ["-is_editorial", "sort_order", "-updated_at", "id"],
                "indexes": [
                    models.Index(fields=["visibility", "is_editorial", "sort_order"], name="catalog_col_vis_ed_ord_idx"),
                    models.Index(fields=["owner", "updated_at"], name="catalog_col_owner_upd_idx"),
                ],
            },
        ),
        migrations.CreateModel(
            name="CollectionItem",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "role",
                    models.CharField(
                        choices=[
                            ("manual", "Добавлен вручную"),
                            ("pinned", "Закреплен сверху (hybrid)"),
                            ("excluded", "Исключен из правил (hybrid)"),
                        ],
                        db_index=True,
                        default="manual",
                        max_length=16,
                        verbose_name="Роль в подборке",
                    ),
                ),
                ("position", models.IntegerField(db_index=True, default=0, verbose_name="Порядок")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="Добавлен")),
                (
                    "added_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="added_collection_items",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="Добавил",
                    ),
                ),
                (
                    "collection",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="items",
                        to="catalog.collection",
                        verbose_name="Подборка",
                    ),
                ),
                (
                    "meme",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="collection_items",
                        to="catalog.meme",
                        verbose_name="Мем",
                    ),
                ),
            ],
            options={
                "verbose_name": "Элемент подборки",
                "verbose_name_plural": "Элементы подборок",
                "ordering": ["position", "created_at", "id"],
                "indexes": [
                    models.Index(fields=["collection", "role", "position"], name="catalog_ci_col_role_pos_idx"),
                ],
                "constraints": [
                    models.UniqueConstraint(fields=("collection", "meme"), name="uniq_collection_meme"),
                ],
            },
        ),
    ]
