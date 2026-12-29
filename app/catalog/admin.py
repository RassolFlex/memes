from django import forms
from django.contrib import admin, messages
from django.core.exceptions import ValidationError
from django.db.models import Count
from django.utils.safestring import mark_safe

from .models import (
    BackgroundTask,
    Collection,
    CollectionItem,
    IgnoredDupePair,
    Meme,
    MemeRating,
    MemeTag,
    Tag,
    TagGroup,
)
from .services.collections import resolve_collection_memes, validate_collection_rules
from .services.uploads import approve_meme, reject_meme


@admin.register(TagGroup)
class TagGroupAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "color", "sort_order", "is_system", "show_in_sidebar", "tags_count")
    list_editable = ("color", "sort_order", "is_system", "show_in_sidebar")
    list_filter = ("is_system", "show_in_sidebar")
    search_fields = ("name", "slug", "description")
    readonly_fields = ("created_at", "updated_at")
    fields = ("name", "slug", "description", "color", "sort_order", "is_system", "show_in_sidebar", "created_at", "updated_at")

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_tags_count=Count("tags", distinct=True))

    @admin.display(description="Тегов", ordering="_tags_count")
    def tags_count(self, obj):
        return obj._tags_count


@admin.register(Tag)
class TagAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "group", "usage_count")
    list_editable = ("group",)
    list_filter = ("group",)
    search_fields = ("name", "slug", "group__name")
    readonly_fields = ("created_at", "updated_at")
    autocomplete_fields = ("group",)

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("group").annotate(_usage=Count("memes", distinct=True))

    @admin.display(description="Использований", ordering="_usage")
    def usage_count(self, obj):
        return obj._usage


class MemeTagInline(admin.TabularInline):
    model = MemeTag
    extra = 1
    autocomplete_fields = ("tag",)


@admin.register(Meme)
class MemeAdmin(admin.ModelAdmin):
    list_display = (
        "title", "kind", "status",
        "views_count", "downloads_count", "rating_avg", "rating_count",
        "added_at", "has_source",
    )
    list_filter = ("status", "kind", "orientation", "is_in_uploads", "added_at", "tags__group")
    search_fields = ("title", "slug", "rel_path", "transcript", "source_url", "uploaded_by__username")
    readonly_fields = (
        "views_count", "downloads_count", "rating_avg", "rating_count",
        "created_at", "updated_at", "moderated_by", "moderated_at", "search_text",
    )
    inlines = [MemeTagInline]
    actions = ["action_approve_selected", "action_reject_selected"]

    fieldsets = (
        ("Основное", {
            "fields": ("title", "slug", "kind", "ext", "rel_path", "is_in_uploads", "added_at"),
        }),
        ("Статистика и рейтинг", {
            "fields": ("views_count", "downloads_count", "rating_avg", "rating_count"),
        }),
        ("Медиа и речь", {
            "fields": ("duration", "width", "height", "orientation", "size", "thumb", "dhash", "audio_rel_path", "transcript", "transcript_checked"),
        }),
        ("Служебное (только для админов)", {
            "fields": ("source_url", "search_text"),
        }),
        ("Авторство и модерация", {
            "fields": ("status", "uploaded_by", "moderation_note", "moderated_by", "moderated_at", "created_at", "updated_at"),
        }),
    )

    @admin.display(boolean=True, description="Источник")
    def has_source(self, obj):
        return bool(obj.source_url)

    @admin.action(description="Одобрить выбранные загрузки и перенести в каталог")
    def action_approve_selected(self, request, queryset):
        ok = 0
        failed = 0
        for meme in queryset:
            try:
                approve_meme(meme, request.user)
                ok += 1
            except Exception as exc:
                failed += 1
                self.message_user(request, f"Ошибка для «{meme.title}»: {exc}", level=messages.ERROR)
        if ok:
            self.message_user(request, f"Одобрено мемов: {ok}", level=messages.SUCCESS)
        if failed and not ok:
            self.message_user(request, f"Не удалось одобрить: {failed}", level=messages.WARNING)

    @admin.action(description="Отклонить выбранные загрузки")
    def action_reject_selected(self, request, queryset):
        count = 0
        for meme in queryset:
            reject_meme(meme, request.user, note=meme.moderation_note or "Отклонено администратором")
            count += 1
        self.message_user(request, f"Отклонено мемов: {count}", level=messages.INFO)


@admin.register(MemeRating)
class MemeRatingAdmin(admin.ModelAdmin):
    list_display = ("meme", "user", "score", "updated_at")
    list_filter = ("score", "updated_at")
    search_fields = ("meme__title", "user__username")
    raw_id_fields = ("meme", "user")


@admin.register(IgnoredDupePair)
class IgnoredDupePairAdmin(admin.ModelAdmin):
    list_display = ("meme_a", "meme_b", "created_by", "created_at")
    raw_id_fields = ("meme_a", "meme_b", "created_by")


@admin.register(BackgroundTask)
class BackgroundTaskAdmin(admin.ModelAdmin):
    list_display = ("id", "task_type", "status", "phase", "percent", "created_by", "created_at", "finished_at")
    list_filter = ("task_type", "status")
    readonly_fields = ("created_at", "started_at", "finished_at", "logs", "result", "error")


class CollectionAdminForm(forms.ModelForm):
    class Meta:
        model = Collection
        fields = "__all__"

    def clean_rules(self):
        raw = self.cleaned_data.get("rules")
        try:
            return validate_collection_rules(raw)
        except ValueError as exc:
            raise ValidationError(str(exc))


class CollectionItemInline(admin.TabularInline):
    model = CollectionItem
    extra = 1
    autocomplete_fields = ("meme",)
    fields = ("meme", "role", "position")


RULES_CHEATSHEET_HTML = mark_safe(
    """
<div style="background:var(--darkened-bg, #f8f8f8); border:1px solid var(--hairline-color, #ccc); border-radius:6px; padding:12px 14px; line-height:1.5; max-width:860px;">
  <p style="margin:0 0 8px;"><b>Памятка для SEO-специалиста и контент-менеджера (формат JSON - всегда в двойных кавычках <code>"..."</code>):</b></p>
  <ul style="margin:0 0 10px 18px; padding:0;">
    <li><code>"include_tags": ["кот", "смех"]</code> - у мема должны быть <b>все</b> перечисленные теги (И)</li>
    <li><code>"include_tags_any": ["смех", "шок", "радость"]</code> - достаточно <b>любого</b> тега из списка (ИЛИ)</li>
    <li><code>"exclude_tags": ["мат"]</code> - исключить мемы с любым из этих тегов</li>
    <li><code>"group": "mood"</code> - мемы, у которых есть тег из указанной группы (слаг группы из раздела «Группы тегов»)</li>
    <li><code>"q": "кот"</code> - текстовый поиск по названию, тегам и речи Whisper</li>
    <li><code>"added_month": "2026-12"</code> - мемы за конкретный месяц (<code>YYYY-MM</code>); либо диапазон <code>"added_from": "2026-12-01"</code>, <code>"added_to": "2026-12-31"</code></li>
    <li><code>"kind": "video"</code> или <code>"audio"</code>; <code>"orient": "h"</code> (гориз.) / <code>"v"</code> (верт.) / <code>"sq"</code> (квадрат)</li>
    <li><code>"dur": "s"</code> (&le;3с) / <code>"m"</code> (3-10с) / <code>"l"</code> (10-20с) / <code>"xl"</code> (&gt;20с), либо точно <code>"min_dur": 1</code>, <code>"max_dur": 5</code></li>
    <li><code>"min_rating": 4.0</code> - минимальный средний рейтинг; <code>"min_views": 10</code> - минимум просмотров</li>
    <li><code>"sort"</code> - сортировка: <code>"popular"</code> (просмотры), <code>"rating"</code> (рейтинг), <code>"downloads"</code> (скачивания), <code>"new"</code> (новые), <code>"short"</code> (короткие), <code>"long"</code> (длинные), <code>"name"</code> (по имени)</li>
    <li><code>"limit": 50</code> - максимум мемов в подборке (от 1 до 500, удобно для «Топ-50»)</li>
  </ul>
  <p style="margin:0 0 6px;"><b>Готовые примеры (можно копировать прямо в поле «Правила выборки»):</b></p>
  <pre style="margin:0 0 8px; padding:8px 10px; background:var(--body-bg, #fff); border:1px solid var(--hairline-color, #ddd); border-radius:4px; overflow-x:auto; font-size:12px;"># 1. Топ мемы за декабрь 2026 (до 50 штук по просмотрам)
{"added_month": "2026-12", "sort": "popular", "limit": 50}

# 2. Все мемы с гринскрином (сначала новые)
{"include_tags": ["гринскрин"], "sort": "new"}

# 3. Короткие реакции до 5 секунд без мата (ИЛИ по тегам)
{"include_tags_any": ["смех", "шок", "радость", "грусть"], "exclude_tags": ["мат"], "max_dur": 5, "sort": "short", "limit": 40}

# 4. Мемы про котов по слову и тегу без мата
{"q": "кот", "exclude_tags": ["мат"], "sort": "rating", "limit": 30}</pre>
  <p style="margin:0; font-size:12px; opacity:.85;">
    <b>Режимы:</b> <code>manual</code> - только мемы из таблицы «Элементы подборок» ниже;
    <code>smart</code> - только по JSON-правилам;
    <code>hybrid</code> - сверху идут закрепленные (<code>pinned</code>) из таблицы ниже, затем выдача по JSON-правилам за вычетом исключенных (<code>excluded</code>).
  </p>
</div>
"""
)


@admin.register(Collection)
class CollectionAdmin(admin.ModelAdmin):
    form = CollectionAdminForm
    list_display = (
        "title", "slug", "mode", "visibility",
        "is_editorial", "is_featured", "sort_order", "matched_memes_count", "owner", "updated_at",
    )
    list_editable = ("visibility", "is_editorial", "is_featured", "sort_order")
    list_filter = ("mode", "visibility", "is_editorial", "is_featured")
    search_fields = ("title", "slug", "h1", "meta_title", "intro_text", "owner__username")
    readonly_fields = ("matched_memes_count", "rules_cheatsheet", "created_at", "updated_at")
    inlines = [CollectionItemInline]
    raw_id_fields = ("owner",)

    fieldsets = (
        ("Основное", {
            "fields": (
                "title", "slug", "mode", "visibility", "owner",
                "is_editorial", "is_featured", "sort_order", "matched_memes_count",
            ),
        }),
        ("Умные правила выборки (для smart и hybrid)", {
            "fields": ("rules", "rules_cheatsheet"),
        }),
        ("SEO-блок", {
            "fields": ("h1", "meta_title", "meta_description", "intro_text", "bottom_text"),
        }),
        ("Служебное", {
            "fields": ("created_at", "updated_at"),
        }),
    )

    @admin.display(description="Мемов в подборке")
    def matched_memes_count(self, obj):
        if not obj or not obj.pk:
            return "-"
        return len(resolve_collection_memes(obj))

    @admin.display(description="Памятка по правилам")
    def rules_cheatsheet(self, obj):
        return RULES_CHEATSHEET_HTML
