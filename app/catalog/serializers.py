"""Сериализация объектов каталога с жестким разделением публичных и админских полей."""
import os
from pathlib import Path

from django.conf import settings
from django.urls import reverse

from .models import BackgroundTask, Meme, slugify_ru


def serialize_meme(meme: Meme, *, for_admin: bool = False, include_owner_details: bool = False,
                   manual_tags: list[str] | None = None, auto_tags: list[str] | None = None,
                   user_rating: int | None = None) -> dict:
    """
    ВАЖНО: Поля `source`, `rel_path`, `full_path`, `audio_rel_path`, `dhash`, `moderated_by`
    НИКОГДА не отдаются обычным пользователям и гостям.
    """
    if manual_tags is None or auto_tags is None:
        m_tags = []
        a_tags = []
        # Используем prefetched meme_tags если они подгружены
        prefetched = getattr(meme, "_prefetched_objects_cache", {})
        if "meme_tags" in prefetched:
            for mt in meme.meme_tags.all():
                if mt.is_manual:
                    m_tags.append(mt.tag.name)
                if mt.is_auto:
                    a_tags.append(mt.tag.name)
            m_tags.sort()
            a_tags.sort()
        else:
            m_tags = meme.get_manual_tag_names()
            a_tags = meme.get_auto_tag_names()
        manual_tags = m_tags
        auto_tags = a_tags

    data = {
        "id": meme.id,
        "slug": meme.slug or slugify_ru(meme.title, fallback="meme", max_length=180),
        "page_url": meme.get_absolute_url(),
        "name": meme.title,
        "cat": meme.folder.name,
        "cat_label": meme.folder.label,
        "cat_slug": meme.folder.slug,
        "kind": meme.kind,
        "ext": meme.ext,
        "orient": meme.orientation,
        "tags": manual_tags,
        "auto": auto_tags,
        "added": meme.added_at.isoformat() if meme.added_at else "",
        "text": meme.transcript or "",
        "dur": meme.duration,
        "w": meme.width,
        "h": meme.height,
        "size": meme.size,
        "views_count": meme.views_count,
        "downloads_count": meme.downloads_count,
        "rating_avg": round(float(meme.rating_avg or 0.0), 1),
        "rating_count": meme.rating_count,
        "user_rating": int(user_rating) if user_rating is not None else None,
        "status": meme.status,
        "media_url": reverse("catalog_media", args=[meme.id]),
        "download_url": reverse("catalog_download_file", args=[meme.id]),
        "thumb_url": reverse("catalog_thumb", args=[meme.id]) if meme.thumb else "",
        "has_audio_track": bool(meme.audio_rel_path),
    }

    if include_owner_details or for_admin:
        data["uploaded_by"] = meme.uploaded_by.username if meme.uploaded_by_id else ""
        data["moderation_note"] = meme.moderation_note or ""

    if for_admin:
        # Админские поля: ссылка-источник, технические пути, данные модерации
        data["source"] = meme.source_url or ""
        data["rel_path"] = meme.rel_path
        data["is_in_uploads"] = meme.is_in_uploads
        data["audio_name"] = os.path.basename(meme.audio_rel_path) if meme.audio_rel_path else ""
        data["moderated_by"] = meme.moderated_by.username if meme.moderated_by_id else ""
        data["moderated_at"] = meme.moderated_at.isoformat() if meme.moderated_at else ""
        if settings.LOCAL_MODE:
            base = Path(settings.MEMES_UPLOADS_ROOT if meme.is_in_uploads else settings.MEMES_MEDIA_ROOT)
            data["full_path"] = str((base / meme.rel_path).resolve())

    return data


def serialize_task(task: BackgroundTask, *, include_logs: bool = True) -> dict:
    data = {
        "id": task.id,
        "task_type": task.task_type,
        "task_type_label": task.get_task_type_display(),
        "status": task.status,
        "status_label": task.get_status_display(),
        "running": task.status in (BackgroundTask.Status.QUEUED, BackgroundTask.Status.RUNNING),
        "phase": task.phase,
        "done": task.progress_done,
        "total": task.progress_total,
        "percent": task.percent,
        "current": task.current_item,
        "result": task.result or {},
        "error": task.error or "",
        "created_by": task.created_by.username if task.created_by_id else "",
        "created_at": task.created_at.isoformat() if task.created_at else "",
        "started_at": task.started_at.isoformat() if task.started_at else "",
        "finished_at": task.finished_at.isoformat() if task.finished_at else "",
    }
    if include_logs:
        data["logs"] = task.logs.splitlines() if task.logs else []
    return data
