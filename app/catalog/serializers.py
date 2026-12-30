"""Сериализация объектов каталога с жестким разделением публичных и админских полей."""
import os
from pathlib import Path

from django.conf import settings
from django.urls import reverse

from .models import BackgroundTask, Collection, Meme, MemeTag, Tag, TagGroup, slugify_ru
from .services.media import sanitize_http_url


def serialize_tag_group(group: TagGroup, *, tags_count: int | None = None) -> dict:
    data = {
        "id": group.id,
        "name": group.name,
        "slug": group.slug,
        "description": group.description or "",
        "color": group.color or "",
        "sort_order": group.sort_order,
        "is_system": group.is_system,
        "show_in_sidebar": group.show_in_sidebar,
    }
    if tags_count is not None:
        data["tags_count"] = int(tags_count)
    return data


def serialize_tag(tag: Tag, *, usage_count: int | None = None) -> dict:
    grp = tag.group if tag.group_id else None
    data = {
        "id": tag.id,
        "name": tag.name,
        "slug": tag.slug,
        "group_id": grp.id if grp else None,
        "group_slug": grp.slug if grp else "",
        "group_name": grp.name if grp else "",
        "group_color": grp.color if grp else "",
        "is_system": bool(grp.is_system) if grp else False,
    }
    if usage_count is not None:
        data["count"] = int(usage_count)
    return data


def _extract_meme_tags(meme: Meme):
    prefetched = getattr(meme, "_prefetched_objects_cache", {})
    if "meme_tags" in prefetched:
        mts = list(meme.meme_tags.all())
    else:
        mts = list(
            MemeTag.objects.filter(meme=meme)
            .select_related("tag__group")
        )

    manual_tags: list[str] = []
    auto_tags: list[str] = []
    tag_items: list[dict] = []

    mts.sort(
        key=lambda mt: (
            mt.tag.group.is_system if mt.tag.group_id else False,
            mt.tag.group.sort_order if mt.tag.group_id else 999,
            mt.tag.name,
        )
    )
    for mt in mts:
        t = mt.tag
        grp = t.group if t.group_id else None
        if mt.is_manual:
            manual_tags.append(t.name)
        if mt.is_auto:
            auto_tags.append(t.name)
        tag_items.append({
            "id": t.id,
            "name": t.name,
            "slug": t.slug,
            "group_id": grp.id if grp else None,
            "group_slug": grp.slug if grp else "",
            "group_name": grp.name if grp else "",
            "group_color": grp.color if grp else "",
            "is_manual": mt.is_manual,
            "is_auto": mt.is_auto,
        })
    manual_tags.sort()
    auto_tags.sort()
    return manual_tags, auto_tags, tag_items


def serialize_meme(meme: Meme, *, for_admin: bool = False, include_owner_details: bool = False,
                   manual_tags: list[str] | None = None, auto_tags: list[str] | None = None,
                   user_rating: int | None = None) -> dict:
    """
    ВАЖНО: Поля `source`, `rel_path`, `full_path`, `audio_rel_path`, `dhash`, `moderated_by`
    НИКОГДА не отдаются обычным пользователям и гостям.
    """
    m_tags, a_tags, tag_items = _extract_meme_tags(meme)
    if manual_tags is not None:
        m_tags = manual_tags
    if auto_tags is not None:
        a_tags = auto_tags

    data = {
        "id": meme.id,
        "slug": meme.slug or slugify_ru(meme.title, fallback="meme", max_length=180),
        "page_url": meme.get_absolute_url(),
        "name": meme.title,
        "kind": meme.kind,
        "ext": meme.ext,
        "orient": meme.orientation,
        "tags": m_tags,
        "auto": a_tags,
        "tag_items": tag_items,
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
        data["source"] = sanitize_http_url(meme.source_url or "")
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


def serialize_collection(
    collection: Collection,
    *,
    memes_count: int | None = None,
    cover_thumb_url: str = "",
    for_owner_or_admin: bool = False,
    for_admin: bool = False,
    contains_meme: bool | None = None,
    item_role: str = "",
) -> dict:
    data = {
        "id": collection.id,
        "title": collection.title,
        "slug": collection.slug,
        "page_url": collection.get_absolute_url(),
        "mode": collection.mode,
        "mode_label": collection.get_mode_display(),
        "visibility": collection.visibility,
        "visibility_label": collection.get_visibility_display(),
        "is_editorial": collection.is_editorial,
        "is_featured": collection.is_featured,
        "sort_order": collection.sort_order,
        "h1": collection.effective_h1,
        "intro_text": collection.intro_text or "",
        "owner_username": collection.owner.username if collection.owner_id else "",
        "memes_count": int(memes_count) if memes_count is not None else 0,
        "cover_thumb_url": cover_thumb_url or "",
        "updated_at": collection.updated_at.isoformat() if collection.updated_at else "",
    }
    if contains_meme is not None:
        data["contains_meme"] = bool(contains_meme)
        data["item_role"] = item_role
    if for_owner_or_admin or for_admin:
        data["owner_id"] = collection.owner_id
    if for_admin:
        data["rules"] = collection.rules or {}
        data["raw_h1"] = collection.h1 or ""
        data["meta_title"] = collection.meta_title or ""
        data["meta_description"] = collection.meta_description or ""
        data["bottom_text"] = collection.bottom_text or ""
    return data
