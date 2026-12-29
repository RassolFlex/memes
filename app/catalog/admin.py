from django.contrib import admin, messages
from django.db.models import Count

from .models import BackgroundTask, Folder, IgnoredDupePair, Meme, MemeRating, MemeTag, Tag
from .services.uploads import approve_meme, reject_meme


@admin.register(Folder)
class FolderAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "sort_order", "is_inbox", "memes_count")
    list_editable = ("sort_order",)
    search_fields = ("name", "slug")
    ordering = ("sort_order", "name")

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_memes_count=Count("memes"))

    @admin.display(description="Мемов", ordering="_memes_count")
    def memes_count(self, obj):
        return obj._memes_count


@admin.register(Tag)
class TagAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "usage_count")
    search_fields = ("name", "slug")

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_usage=Count("memes"))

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
        "title", "folder", "kind", "status",
        "views_count", "downloads_count", "rating_avg", "rating_count",
        "added_at", "has_source",
    )
    list_filter = ("status", "folder", "kind", "orientation", "is_in_uploads", "added_at")
    search_fields = ("title", "slug", "rel_path", "transcript", "source_url", "uploaded_by__username")
    readonly_fields = (
        "views_count", "downloads_count", "rating_avg", "rating_count",
        "created_at", "updated_at", "moderated_by", "moderated_at", "search_text",
    )
    inlines = [MemeTagInline]
    actions = ["action_approve_selected", "action_reject_selected"]

    fieldsets = (
        ("Основное", {
            "fields": ("title", "slug", "folder", "kind", "ext", "rel_path", "is_in_uploads", "added_at"),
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
        for meme in queryset.select_related("folder"):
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
    raw_id_fields = ("meme_a", "meme_b")


@admin.register(BackgroundTask)
class BackgroundTaskAdmin(admin.ModelAdmin):
    list_display = ("id", "task_type", "status", "phase", "percent", "created_by", "created_at", "finished_at")
    list_filter = ("task_type", "status", "created_at")
    search_fields = ("phase", "current_item", "error", "logs")
    readonly_fields = (
        "task_type", "status", "phase", "progress_done", "progress_total", "percent",
        "current_item", "payload", "result", "logs", "error", "timeout_seconds",
        "created_by", "created_at", "started_at", "finished_at",
    )
