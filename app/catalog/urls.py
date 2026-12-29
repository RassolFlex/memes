from django.urls import path

from . import api_v1, views

urlpatterns = [
    path("", views.index_view, name="catalog_index"),

    # Отдельные страницы мемов
    path("memes/<int:meme_id>/", views.meme_detail_redirect_view, name="catalog_meme_detail_redirect"),
    path("memes/<int:meme_id>-<slug:slug>/", views.meme_detail_view, name="catalog_meme_detail"),

    # Публичное read-only GET API v1 (для людей, скриптов и AI/LLM)
    path("api/v1/", api_v1.api_v1_index_view, name="api_v1_index"),
    path("api/v1/openapi.json", api_v1.api_v1_openapi_view, name="api_v1_openapi"),
    path("api/v1/memes", api_v1.api_v1_memes_list_view, name="api_v1_memes"),
    path("api/v1/memes/", api_v1.api_v1_memes_list_view),
    path("api/v1/memes/random", api_v1.api_v1_meme_random_view, name="api_v1_meme_random"),
    path("api/v1/memes/random/", api_v1.api_v1_meme_random_view),
    path("api/v1/memes/<int:meme_id>", api_v1.api_v1_meme_detail_view, name="api_v1_meme_detail"),
    path("api/v1/memes/<int:meme_id>/", api_v1.api_v1_meme_detail_view),
    path("api/v1/categories", api_v1.api_v1_categories_view, name="api_v1_categories"),
    path("api/v1/categories/", api_v1.api_v1_categories_view),
    path("api/v1/folders", api_v1.api_v1_categories_view, name="api_v1_folders"),
    path("api/v1/folders/", api_v1.api_v1_categories_view),
    path("api/v1/tags", api_v1.api_v1_tags_view, name="api_v1_tags"),
    path("api/v1/tags/", api_v1.api_v1_tags_view),
    path("api/v1/stats", api_v1.api_v1_stats_view, name="api_v1_stats"),
    path("api/v1/stats/", api_v1.api_v1_stats_view),

    # Публичный каталог, счетчики, оценки и медиа
    path("api/catalog", views.catalog_list_view, name="catalog_list"),
    path("api/catalog/random", views.catalog_random_view, name="catalog_random"),
    path("api/memes/<int:meme_id>/view", views.meme_track_view, name="catalog_meme_track_view"),
    path("api/memes/<int:meme_id>/rate", views.meme_rate_view, name="catalog_meme_rate"),
    path("media/memes/<int:meme_id>/stream", views.media_stream_view, name="catalog_media"),
    path("media/memes/<int:meme_id>/download", views.media_download_view, name="catalog_download_file"),
    path("media/memes/<int:meme_id>/thumb", views.thumb_view, name="catalog_thumb"),

    # Загрузки авторизованных пользователей (Этап 3)
    path("api/uploads", views.upload_create_view, name="upload_create"),
    path("api/uploads/mine", views.my_uploads_view, name="uploads_mine"),
    path("api/uploads/<int:meme_id>/cancel", views.upload_cancel_view, name="upload_cancel"),

    # Админские операции
    path("api/admin/memes/<int:meme_id>/tags", views.admin_update_tags_view, name="admin_meme_tags"),
    path("api/admin/memes/<int:meme_id>/text", views.admin_update_text_view, name="admin_meme_text"),
    path("api/admin/memes/<int:meme_id>/retranscribe", views.admin_retranscribe_view, name="admin_meme_retranscribe"),
    path("api/admin/memes/<int:meme_id>/move", views.admin_move_meme_view, name="admin_meme_move"),
    path("api/admin/memes/<int:meme_id>/delete", views.admin_delete_meme_view, name="admin_meme_delete"),
    path("api/admin/memes/<int:meme_id>/reveal", views.local_reveal_view, name="local_meme_reveal"),
    path("api/admin/memes/<int:meme_id>/open", views.local_open_view, name="local_meme_open"),

    path("api/admin/rescan", views.admin_rescan_view, name="admin_rescan"),
    path("api/admin/download", views.admin_download_url_view, name="admin_download_url"),
    path("api/admin/tasks", views.admin_tasks_list_view, name="admin_tasks_list"),
    path("api/admin/tasks/<int:task_id>", views.admin_task_detail_view, name="admin_task_detail"),
    path("api/admin/dupes", views.admin_dupes_view, name="admin_dupes"),
    path("api/admin/dupes/ignore", views.admin_dupes_ignore_view, name="admin_dupes_ignore"),

    # Премодерация (Этап 3)
    path("api/admin/moderation", views.admin_moderation_list_view, name="admin_moderation_list"),
    path("api/admin/moderation/<int:meme_id>/approve", views.admin_moderation_approve_view, name="admin_moderation_approve"),
    path("api/admin/moderation/<int:meme_id>/reject", views.admin_moderation_reject_view, name="admin_moderation_reject"),
]
