"""Представления каталога, серверной фильтрации по типизированным тегам, Range-стриминга, загрузок и админ-API."""
import json
import mimetypes
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import quote

from django.conf import settings
from django.core.paginator import Paginator
from django.db import IntegrityError
from django.db.models import Count, F, Q
from django.http import FileResponse, Http404, HttpResponse, JsonResponse, StreamingHttpResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from accounts.permissions import admin_required, auth_required, local_admin_required
from accounts.views import serialize_user
from catalog.models import (
    BackgroundTask,
    IgnoredDupePair,
    Meme,
    MemeRating,
    MemeTag,
    Tag,
    TagGroup,
    fix_keyboard_layout,
    normalize_search_text,
    slugify_ru,
)
from catalog.serializers import serialize_meme, serialize_tag, serialize_tag_group, serialize_task
from catalog.services.downloader import validate_download_payload
from catalog.services.dupes import find_duplicates
from catalog.services.media import (
    ALLOWED_MEDIA_EXT,
    cleanup_orphan_thumb,
    compute_auto_tags,
    delete_files_safe,
    find_ytdlp,
    meme_abs_path,
    safe_join,
    sanitize_filename,
    sanitize_http_url,
    thumb_abs_path,
    validate_hex_color,
)
from catalog.services.uploads import approve_meme, create_user_upload, reject_meme
from catalog.services.worker import enqueue_task, ensure_local_worker_started


def _safe_json_for_script(obj) -> str:
    return (
        json.dumps(obj, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def _parse_json(request) -> dict:
    raw = request.body or b""
    max_bytes = int(getattr(settings, "MAX_JSON_BODY_BYTES", 256 * 1024))
    if len(raw) > max_bytes:
        return {}
    try:
        parsed = json.loads(raw.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _is_admin(user) -> bool:
    return bool(user and user.is_authenticated and getattr(user, "is_admin", False))


def _can_access_meme(user, meme: Meme) -> bool:
    if meme.status == Meme.Status.APPROVED:
        return True
    if _is_admin(user):
        return True
    if user and user.is_authenticated and meme.uploaded_by_id == user.id:
        return True
    return False


# ---------- Фильтрация и поиск каталога ----------

def _apply_filters(qs, *, dur: str = "", orient: str = "", group: str = "",
                   include_tags: list[str] | None = None, exclude_tags: list[str] | None = None,
                   skip: str = ""):
    if skip != "dur" and dur:
        if dur == "s":
            qs = qs.filter(duration__isnull=False, duration__lte=3.0)
        elif dur == "m":
            qs = qs.filter(duration__gt=3.0, duration__lte=10.0)
        elif dur == "l":
            qs = qs.filter(duration__gt=10.0, duration__lte=20.0)
        elif dur == "xl":
            qs = qs.filter(duration__gt=20.0)
    if skip != "orient" and orient in ("h", "v", "sq"):
        qs = qs.filter(orientation=orient)
    if skip != "tags":
        if group:
            qs = qs.filter(Q(tags__group__slug=group) | Q(tags__group__name__iexact=group)).distinct()
        for tag_name in (include_tags or []):
            qs = qs.filter(Q(tags__name=tag_name) | Q(tags__slug=tag_name))
        if exclude_tags:
            qs = qs.exclude(Q(tags__name__in=exclude_tags) | Q(tags__slug__in=exclude_tags))
        if include_tags:
            qs = qs.distinct()
    return qs


def get_related_memes(meme: Meme, limit: int = 8) -> list[Meme]:
    """Возвращает до `limit` похожих одобренных мемов по общим ручным (и служебным) тегам."""
    manual_tag_ids = list(
        MemeTag.objects.filter(meme=meme, is_manual=True).values_list("tag_id", flat=True)
    )
    base_qs = Meme.objects.filter(status=Meme.Status.APPROVED).exclude(pk=meme.pk)
    if manual_tag_ids:
        qs = (
            base_qs.filter(meme_tags__tag_id__in=manual_tag_ids, meme_tags__is_manual=True)
            .annotate(
                shared_tags=Count(
                    "meme_tags",
                    filter=Q(meme_tags__tag_id__in=manual_tag_ids, meme_tags__is_manual=True),
                    distinct=True,
                ),
            )
            .order_by("-shared_tags", "-views_count", "-added_at", "-id")
        )
        return list(qs.prefetch_related("meme_tags__tag__group")[:limit])

    all_tag_ids = list(MemeTag.objects.filter(meme=meme).values_list("tag_id", flat=True))
    if all_tag_ids:
        qs = (
            base_qs.filter(meme_tags__tag_id__in=all_tag_ids)
            .annotate(shared_tags=Count("meme_tags", filter=Q(meme_tags__tag_id__in=all_tag_ids), distinct=True))
            .order_by("-shared_tags", "-added_at", "-id")
        )
        return list(qs.prefetch_related("meme_tags__tag__group")[:limit])

    return list(base_qs.order_by("-added_at", "-id").prefetch_related("meme_tags__tag__group")[:limit])


def _fmt_duration(dur: float | None) -> str:
    if dur is None:
        return ""
    sec = max(0, int(round(dur)))
    return f"{sec // 60}:{sec % 60:02d}"


def _fmt_iso_duration(dur: float | None) -> str:
    if dur is None:
        return ""
    sec = max(1, int(round(dur)))
    mins, rem = divmod(sec, 60)
    hrs, mins = divmod(mins, 60)
    if hrs:
        return f"PT{hrs}H{mins}M{rem}S"
    if mins:
        return f"PT{mins}M{rem}S"
    return f"PT{rem}S"


def _fmt_filesize(size: int | None) -> str:
    if not size:
        return ""
    if size >= 1024 * 1024:
        return f"{size / 1048576:.1f} МБ"
    if size >= 1024:
        return f"{size / 1024:.0f} КБ"
    return f"{size} Б"


def _apply_search(qs, raw_query: str):
    q = normalize_search_text((raw_query or "")[:200])
    if not q:
        return qs, False
    words = [w for w in q.split(" ") if w][:12]
    cond = Q()
    for w in words:
        cond &= Q(search_text__icontains=w)
    filtered = qs.filter(cond)
    if not filtered.exists() and re.search(r"[a-zа-яё]", q):
        fixed = normalize_search_text(fix_keyboard_layout((raw_query or "")[:200]))
        fixed_words = [w for w in fixed.split(" ") if w][:12]
        if fixed_words and fixed != q:
            f_cond = Q()
            for w in fixed_words:
                f_cond &= Q(search_text__icontains=w)
            alt = qs.filter(f_cond)
            if alt.exists():
                return alt, True
    return filtered, False


def _apply_sort(qs, sort_key: str):
    if sort_key == "name":
        return qs.order_by("title", "id")
    if sort_key == "short":
        return qs.order_by(F("duration").asc(nulls_last=True), "title", "id")
    if sort_key == "long":
        return qs.order_by(F("duration").desc(nulls_last=True), "title", "id")
    if sort_key == "popular":
        return qs.order_by("-views_count", "-id")
    if sort_key == "downloads":
        return qs.order_by("-downloads_count", "-id")
    if sort_key == "rating":
        return qs.order_by("-rating_avg", "-rating_count", "-id")
    # По умолчанию ("new" и legacy "cat") - сначала свежие
    return qs.order_by("-added_at", "-id")


def _build_grouped_tags_payload(pool_ids=None, *, active_tags: set[str] | None = None):
    """
    Собирает типизированные теги, разложенные по группам TagGroup, с контекстными счетчиками.
    """
    active_tags = active_tags or set()
    all_groups = list(TagGroup.objects.all())

    # Все теги, встречающиеся на одобренных мемах (плюс активные из фильтра)
    approved_tag_ids = set(
        MemeTag.objects.filter(meme__status=Meme.Status.APPROVED)
        .values_list("tag_id", flat=True)
        .distinct()
    )
    auto_only_tag_ids = set(
        MemeTag.objects.filter(meme__status=Meme.Status.APPROVED, is_auto=True)
        .values_list("tag_id", flat=True)
        .distinct()
    ) - set(
        MemeTag.objects.filter(meme__status=Meme.Status.APPROVED, is_manual=True)
        .values_list("tag_id", flat=True)
        .distinct()
    )

    if pool_ids is not None:
        pool_counts = dict(
            MemeTag.objects.filter(meme_id__in=pool_ids)
            .values("tag_id")
            .annotate(c=Count("meme_id", distinct=True))
            .values_list("tag_id", "c")
        )
    else:
        pool_counts = dict(
            MemeTag.objects.filter(meme__status=Meme.Status.APPROVED)
            .values("tag_id")
            .annotate(c=Count("meme_id", distinct=True))
            .values_list("tag_id", "c")
        )

    tags_qs = (
        Tag.objects.select_related("group")
        .filter(Q(id__in=approved_tag_ids) | Q(name__in=active_tags))
        .distinct()
    )
    by_group_id: dict[int | None, list[dict]] = {}
    for t in tags_qs:
        is_auto_only = t.id in auto_only_tag_ids or bool(t.group_id and t.group.is_system)
        by_group_id.setdefault(t.group_id, []).append({
            "id": t.id,
            "name": t.name,
            "slug": t.slug,
            "count": pool_counts.get(t.id, 0),
            "is_auto": is_auto_only,
            "group_id": t.group_id,
            "group_slug": t.group.slug if t.group_id else "",
            "group_color": t.group.color if t.group_id else "",
            "url": f"/?tag={quote(t.name)}",
        })

    sidebar_groups = []
    for grp in all_groups:
        if not grp.show_in_sidebar:
            continue
        grp_tags = by_group_id.get(grp.id, [])
        if not grp_tags:
            continue
        grp_tags.sort(key=lambda x: (-x["count"], x["name"]))
        sidebar_groups.append({
            "id": grp.id,
            "name": grp.name,
            "slug": grp.slug,
            "description": grp.description or "",
            "color": grp.color or "",
            "sort_order": grp.sort_order,
            "is_system": grp.is_system,
            "tags": grp_tags,
        })

    # Если вдруг остались теги без группы (group=None)
    ungrouped = by_group_id.get(None, [])
    if ungrouped:
        ungrouped.sort(key=lambda x: (-x["count"], x["name"]))
        sidebar_groups.append({
            "id": None,
            "name": "Без группы",
            "slug": "ungrouped",
            "description": "",
            "color": "#8d8f99",
            "sort_order": 999,
            "is_system": False,
            "tags": ungrouped,
        })

    all_tags_flat = [
        serialize_tag(t)
        for t in Tag.objects.select_related("group").order_by("name")
    ]
    all_groups_flat = [serialize_tag_group(g) for g in all_groups]
    return sidebar_groups, all_groups_flat, all_tags_flat


def _build_sidebar_context() -> dict:
    approved_total = Meme.objects.filter(status=Meme.Status.APPROVED).count()
    tag_groups, _, _ = _build_grouped_tags_payload()
    return {
        "total_memes": approved_total,
        "tag_groups": tag_groups,
        "durs": [
            {"label": "до 3 с", "url": "/?dur=s"},
            {"label": "3-10 с", "url": "/?dur=m"},
            {"label": "10-20 с", "url": "/?dur=l"},
            {"label": "больше 20 с", "url": "/?dur=xl"},
        ],
        "orients": [
            {"label": "горизонтальный", "url": "/?orient=h"},
            {"label": "вертикальный", "url": "/?orient=v"},
            {"label": "квадратный", "url": "/?orient=sq"},
        ],
    }


# ---------- Страница каталога ----------

@require_GET
def index_view(request):
    get_token(request)
    return render(request, "catalog/index.html", {
        "local_mode": settings.LOCAL_MODE,
        "can_reveal_in_explorer": bool(settings.LOCAL_MODE and settings.LAUNCHED_VIA_BAT),
        "max_upload_size_mb": settings.MAX_UPLOAD_SIZE_MB,
        "max_upload_duration_sec": settings.MAX_UPLOAD_DURATION_SEC,
        "initial_user_json": _safe_json_for_script(serialize_user(request.user)),
    })


# ---------- Отдельная страница мема (/memes/<id>-<slug>/) ----------

@require_GET
def meme_detail_redirect_view(request, meme_id: int):
    meme = get_object_or_404(Meme.objects.select_related("uploaded_by"), pk=meme_id)
    if not _can_access_meme(request.user, meme):
        raise Http404("Мем не найден")
    return redirect(meme.get_absolute_url(), permanent=True)


@require_GET
def meme_detail_view(request, meme_id: int, slug: str):
    meme = get_object_or_404(
        Meme.objects.select_related("uploaded_by").prefetch_related("meme_tags__tag__group"),
        pk=meme_id,
    )
    if not _can_access_meme(request.user, meme):
        raise Http404("Мем не найден")

    canonical_slug = meme.slug or slugify_ru(meme.title, fallback="meme", max_length=180)
    canonical_path = meme.get_absolute_url()
    if slug != canonical_slug:
        return redirect(canonical_path, permanent=True)

    get_token(request)

    views_count = meme.views_count
    if request.method == "GET" and meme.status == Meme.Status.APPROVED:
        Meme.objects.filter(pk=meme.pk).update(views_count=F("views_count") + 1)
        views_count += 1

    user_rating = None
    if request.user.is_authenticated:
        user_rating = (
            MemeRating.objects.filter(meme=meme, user=request.user)
            .values_list("score", flat=True)
            .first()
        )

    is_admin = _is_admin(request.user)
    manual_tags = []
    auto_tags = []
    for mt in sorted(
        meme.meme_tags.all(),
        key=lambda x: (
            x.tag.group.is_system if x.tag.group_id else False,
            x.tag.group.sort_order if x.tag.group_id else 999,
            x.tag.name,
        ),
    ):
        t = mt.tag
        grp = t.group if t.group_id else None
        item = {
            "name": t.name,
            "slug": t.slug,
            "url": f"/?tag={quote(t.name)}",
            "group_name": grp.name if grp else "",
            "group_color": grp.color if grp else "",
        }
        if mt.is_manual:
            manual_tags.append(item)
        if mt.is_auto:
            auto_tags.append(item)

    all_tag_names = sorted({t["name"] for t in manual_tags} | {t["name"] for t in auto_tags})

    canonical_url = request.build_absolute_uri(canonical_path)
    media_url = reverse("catalog_media", args=[meme.id])
    media_abs_url = request.build_absolute_uri(media_url)
    download_url = reverse("catalog_download_file", args=[meme.id])
    thumb_url = reverse("catalog_thumb", args=[meme.id]) if meme.thumb else ""
    thumb_abs_url = request.build_absolute_uri(thumb_url) if thumb_url else ""
    api_url = reverse("api_v1_meme_detail", args=[meme.id])

    desc_parts = [f"{meme.title} - мем для монтажа."]
    if meme.transcript:
        snippet = " ".join(meme.transcript.split())
        if len(snippet) > 130:
            snippet = snippet[:127].rstrip() + "..."
        desc_parts.append(f"Речь: {snippet}")
    elif manual_tags:
        desc_parts.append(f"Теги: {', '.join(t['name'] for t in manual_tags[:6])}.")
    meta_description = " ".join(desc_parts)

    json_ld = {
        "@context": "https://schema.org",
        "@type": "VideoObject" if meme.kind == Meme.Kind.VIDEO else "AudioObject",
        "name": meme.title,
        "description": meta_description,
        "url": canonical_url,
        "contentUrl": media_abs_url,
    }
    if meme.added_at:
        json_ld["uploadDate"] = meme.added_at.isoformat()
    if thumb_abs_url:
        json_ld["thumbnailUrl"] = thumb_abs_url
    iso_dur = _fmt_iso_duration(meme.duration)
    if iso_dur:
        json_ld["duration"] = iso_dur
    if meme.width and meme.height:
        json_ld["width"] = meme.width
        json_ld["height"] = meme.height
    if all_tag_names:
        json_ld["keywords"] = ", ".join(all_tag_names)
    if meme.transcript:
        json_ld["transcript"] = meme.transcript
    if meme.rating_count > 0:
        json_ld["aggregateRating"] = {
            "@type": "AggregateRating",
            "ratingValue": round(float(meme.rating_avg), 1),
            "ratingCount": meme.rating_count,
            "bestRating": 5,
            "worstRating": 1,
        }

    json_ld_safe = (
        json.dumps(json_ld, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )

    related_raw = get_related_memes(meme, limit=8)
    related_memes = []
    for rel in related_raw:
        rel_manual = sorted(mt.tag.name for mt in rel.meme_tags.all() if mt.is_manual)
        related_memes.append({
            "id": rel.id,
            "title": rel.title,
            "kind": rel.kind,
            "tags_str": ", ".join(rel_manual[:4]),
            "duration_str": _fmt_duration(rel.duration),
            "thumb_url": reverse("catalog_thumb", args=[rel.id]) if rel.thumb else "",
            "media_url": reverse("catalog_media", args=[rel.id]),
            "page_url": rel.get_absolute_url(),
        })

    context = {
        "meme_id": meme.id,
        "title": meme.title,
        "kind": meme.kind,
        "kind_label": meme.get_kind_display(),
        "ext": meme.ext,
        "status": meme.status,
        "status_label": meme.get_status_display(),
        "is_approved": meme.status == Meme.Status.APPROVED,
        "duration_str": _fmt_duration(meme.duration),
        "resolution_str": f"{meme.width}x{meme.height}" if (meme.width and meme.height) else "",
        "orientation_label": meme.get_orientation_display() if meme.orientation else "",
        "size_str": _fmt_filesize(meme.size),
        "added_at": meme.added_at,
        "views_count": views_count,
        "downloads_count": meme.downloads_count,
        "rating_avg": round(float(meme.rating_avg or 0.0), 1),
        "rating_avg_raw": f"{round(float(meme.rating_avg or 0.0), 1):.1f}",
        "rating_count": meme.rating_count,
        "user_rating": int(user_rating) if user_rating is not None else None,
        "user_rating_raw": str(int(user_rating)) if user_rating is not None else "",
        "user_authenticated": bool(request.user.is_authenticated),
        "user_username": request.user.username if request.user.is_authenticated else "",
        "sidebar": _build_sidebar_context(),
        "transcript": meme.transcript or "",
        "manual_tags": manual_tags,
        "auto_tags": auto_tags,
        "media_url": media_url,
        "download_url": download_url,
        "thumb_url": thumb_url,
        "thumb_abs_url": thumb_abs_url,
        "canonical_url": canonical_url,
        "api_url": api_url,
        "meta_description": meta_description,
        "json_ld_safe": json_ld_safe,
        "related_memes": related_memes,
        "is_admin": is_admin,
    }
    if is_admin:
        context["admin_source_url"] = sanitize_http_url(meme.source_url or "")
        context["admin_change_url"] = reverse("admin:catalog_meme_change", args=[meme.id])

    return render(request, "catalog/meme_detail.html", context)


# ---------- Публичное API каталога ----------

@require_GET
def catalog_list_view(request):
    is_admin = _is_admin(request.user)

    raw_q = (request.GET.get("q") or "").strip()[:200]
    dur = (request.GET.get("dur") or "").strip()
    orient = (request.GET.get("orient") or "").strip()
    group = (request.GET.get("group") or "").strip()[:120]
    sort_key = (request.GET.get("sort") or "new").strip()
    include_tags = [t.strip().lower() for t in (request.GET.get("include") or "").split(",") if t.strip()][:20]
    exclude_tags = [t.strip().lower() for t in (request.GET.get("exclude") or "").split(",") if t.strip()][:20]

    try:
        page_num = max(1, int(request.GET.get("page") or 1))
    except ValueError:
        page_num = 1
    try:
        page_size = int(request.GET.get("page_size") or settings.DEFAULT_PAGE_SIZE)
    except ValueError:
        page_size = settings.DEFAULT_PAGE_SIZE
    page_size = max(1, min(settings.MAX_PAGE_SIZE, page_size))

    approved_qs = Meme.objects.filter(status=Meme.Status.APPROVED)
    total_all = approved_qs.count()

    filtered_qs = _apply_filters(
        approved_qs,
        dur=dur, orient=orient, group=group,
        include_tags=include_tags, exclude_tags=exclude_tags,
    )
    filtered_qs, layout_fixed = _apply_search(filtered_qs, raw_q)
    filtered_qs = (
        _apply_sort(filtered_qs, sort_key)
        .select_related("uploaded_by", "moderated_by")
        .prefetch_related("meme_tags__tag__group")
    )

    paginator = Paginator(filtered_qs, page_size)
    page_obj = paginator.get_page(page_num)
    page_memes = list(page_obj.object_list)
    user_ratings = {}
    if request.user.is_authenticated and page_memes:
        user_ratings = dict(
            MemeRating.objects.filter(
                user=request.user,
                meme_id__in=[m.id for m in page_memes],
            ).values_list("meme_id", "score")
        )
    items = [
        serialize_meme(m, for_admin=is_admin, user_rating=user_ratings.get(m.id))
        for m in page_memes
    ]

    # Контекстные счетчики по тегам (без фильтра по тегам)
    tag_pool = _apply_filters(approved_qs, dur=dur, orient=orient, skip="tags")
    tag_pool, _ = _apply_search(tag_pool, raw_q)
    pool_ids = tag_pool.values_list("id", flat=True)

    tag_groups, all_tag_groups, all_tags = _build_grouped_tags_payload(
        pool_ids,
        active_tags=set(include_tags) | set(exclude_tags),
    )

    return JsonResponse({
        "items": items,
        "page": page_obj.number,
        "page_size": page_size,
        "total_filtered": paginator.count,
        "total_all": total_all,
        "total_pages": paginator.num_pages,
        "has_more": page_obj.has_next(),
        "layout_fixed": layout_fixed,
        "tag_groups": tag_groups,
        "all_tag_groups": all_tag_groups,
        "all_tags": all_tags,
    })


@require_GET
def catalog_random_view(request):
    is_admin = _is_admin(request.user)
    raw_q = (request.GET.get("q") or "").strip()[:200]
    dur = (request.GET.get("dur") or "").strip()
    orient = (request.GET.get("orient") or "").strip()
    group = (request.GET.get("group") or "").strip()[:120]
    include_tags = [t.strip().lower() for t in (request.GET.get("include") or "").split(",") if t.strip()][:20]
    exclude_tags = [t.strip().lower() for t in (request.GET.get("exclude") or "").split(",") if t.strip()][:20]

    qs = _apply_filters(
        Meme.objects.filter(status=Meme.Status.APPROVED),
        dur=dur, orient=orient, group=group,
        include_tags=include_tags, exclude_tags=exclude_tags,
    )
    qs, _ = _apply_search(qs, raw_q)
    meme = (
        qs.select_related("uploaded_by", "moderated_by")
        .prefetch_related("meme_tags__tag__group")
        .order_by("?")
        .first()
    )
    if not meme:
        return JsonResponse({"error": "Нет подходящих мемов"}, status=404)
    u_rating = None
    if request.user.is_authenticated:
        u_rating = (
            MemeRating.objects.filter(meme=meme, user=request.user)
            .values_list("score", flat=True)
            .first()
        )
    return JsonResponse({"item": serialize_meme(meme, for_admin=is_admin, user_rating=u_rating)})


@require_POST
def meme_track_view(request, meme_id: int):
    """Увеличивает счетчик просмотров мема (вызывается при открытии в модальном окне)."""
    meme = get_object_or_404(Meme, pk=meme_id)
    if not _can_access_meme(request.user, meme):
        return JsonResponse({"error": "Доступ запрещен"}, status=403)
    if meme.status == Meme.Status.APPROVED:
        Meme.objects.filter(pk=meme.pk).update(views_count=F("views_count") + 1)
        meme.refresh_from_db(fields=["views_count"])
    return JsonResponse({"ok": True, "views_count": meme.views_count})


@require_http_methods(["POST", "DELETE"])
@auth_required
def meme_rate_view(request, meme_id: int):
    """
    Пятизвездочная оценка мема (только авторизованные):
    - POST {score: 1..5}: ставит целую оценку 1-5; если юзер уже голосовал, возвращает 409.
    - DELETE: удаляет прошлую оценку текущего юзера, после чего можно проголосовать заново.
    """
    meme = get_object_or_404(Meme, pk=meme_id, status=Meme.Status.APPROVED)

    if request.method == "DELETE":
        MemeRating.objects.filter(meme=meme, user=request.user).delete()
        avg_val, cnt_val = meme.recompute_rating(save=True)
        return JsonResponse({
            "ok": True,
            "rating_avg": avg_val,
            "rating_count": cnt_val,
            "user_rating": None,
        })

    existing = MemeRating.objects.filter(meme=meme, user=request.user).first()
    if existing is not None:
        return JsonResponse(
            {
                "error": "Ты уже оценил этот мем",
                "already_rated": True,
                "rating_avg": round(float(meme.rating_avg or 0.0), 1),
                "rating_count": meme.rating_count,
                "user_rating": int(existing.score),
            },
            status=409,
        )

    body = _parse_json(request)
    raw_score = body.get("score")
    if isinstance(raw_score, bool) or not isinstance(raw_score, int) or not (1 <= raw_score <= 5):
        return JsonResponse({"error": "Оценка должна быть целым числом от 1 до 5"}, status=400)

    MemeRating.objects.create(meme=meme, user=request.user, score=raw_score)
    avg_val, cnt_val = meme.recompute_rating(save=True)
    return JsonResponse({
        "ok": True,
        "rating_avg": avg_val,
        "rating_count": cnt_val,
        "user_rating": raw_score,
    })


# ---------- Стриминг медиа с Range и проверкой доступа ----------

def _file_range_iterator(path: Path, start: int, length: int, chunk_size: int = 1 << 19):
    with open(path, "rb") as fh:
        fh.seek(start)
        remaining = length
        while remaining > 0:
            data = fh.read(min(chunk_size, remaining))
            if not data:
                break
            remaining -= len(data)
            yield data


def _serve_file_with_range(request, path: Path, *, download_name: str = "", accel_url: str = ""):
    if not path.is_file():
        return HttpResponse("Файл не найден", status=404)

    content_type, _ = mimetypes.guess_type(str(path))
    content_type = content_type or "application/octet-stream"

    if accel_url:
        resp = HttpResponse(status=200)
        resp["X-Accel-Redirect"] = accel_url
        resp["Content-Type"] = content_type
        resp["X-Content-Type-Options"] = "nosniff"
        if download_name:
            resp["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(download_name)}"
        return resp

    size = path.stat().st_size
    range_header = (request.headers.get("Range") or request.META.get("HTTP_RANGE", "")).strip()

    if not range_header or download_name:
        resp = FileResponse(open(path, "rb"), content_type=content_type)
        resp["Content-Length"] = str(size)
        resp["Accept-Ranges"] = "bytes"
        resp["X-Content-Type-Options"] = "nosniff"
        if download_name:
            resp["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(download_name)}"
        else:
            resp["Cache-Control"] = "private, max-age=300"
        return resp

    if size <= 0:
        resp = HttpResponse(status=416)
        resp["Content-Range"] = "bytes */0"
        return resp

    m = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header)
    if not m or (not m.group(1) and not m.group(2)):
        resp = HttpResponse(status=416)
        resp["Content-Range"] = f"bytes */{size}"
        return resp
    start_s, end_s = m.group(1), m.group(2)
    if not start_s and end_s:
        suffix = int(end_s)
        if suffix <= 0:
            resp = HttpResponse(status=416)
            resp["Content-Range"] = f"bytes */{size}"
            return resp
        start = max(0, size - suffix)
        end = size - 1
    else:
        start = int(start_s) if start_s else 0
        end = int(end_s) if end_s else size - 1
    end = min(end, size - 1)
    if start > end or start >= size:
        resp = HttpResponse(status=416)
        resp["Content-Range"] = f"bytes */{size}"
        return resp

    length = end - start + 1
    resp = StreamingHttpResponse(
        _file_range_iterator(path, start, length),
        status=206,
        content_type=content_type,
    )
    resp["Accept-Ranges"] = "bytes"
    resp["Content-Range"] = f"bytes {start}-{end}/{size}"
    resp["Content-Length"] = str(length)
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Cache-Control"] = "private, max-age=300"
    return resp


@require_GET
def media_stream_view(request, meme_id: int):
    meme = get_object_or_404(Meme, pk=meme_id)
    if not _can_access_meme(request.user, meme):
        return HttpResponse("Доступ запрещен", status=403)
    try:
        full = meme_abs_path(meme)
    except ValueError:
        return HttpResponse("Некорректный путь", status=400)
    prefix = settings.NGINX_UPLOADS_ACCEL_PREFIX if meme.is_in_uploads else settings.NGINX_MEDIA_ACCEL_PREFIX
    accel = f"{prefix}/{quote(meme.rel_path)}" if prefix else ""
    return _serve_file_with_range(request, full, accel_url=accel)


@require_GET
def media_download_view(request, meme_id: int):
    meme = get_object_or_404(Meme, pk=meme_id)
    if not _can_access_meme(request.user, meme):
        return HttpResponse("Доступ запрещен", status=403)
    try:
        full = meme_abs_path(meme)
    except ValueError:
        return HttpResponse("Некорректный путь", status=400)
    dl_name = f"{sanitize_filename(meme.title)}{meme.ext or full.suffix}"
    prefix = settings.NGINX_UPLOADS_ACCEL_PREFIX if meme.is_in_uploads else settings.NGINX_MEDIA_ACCEL_PREFIX
    accel = f"{prefix}/{quote(meme.rel_path)}" if prefix else ""
    resp = _serve_file_with_range(request, full, download_name=dl_name, accel_url=accel)
    if request.method == "GET" and resp.status_code in (200, 206) and meme.status == Meme.Status.APPROVED:
        Meme.objects.filter(pk=meme.pk).update(downloads_count=F("downloads_count") + 1)
    return resp


@require_GET
def thumb_view(request, meme_id: int):
    meme = get_object_or_404(Meme, pk=meme_id)
    if not _can_access_meme(request.user, meme):
        return HttpResponse("Доступ запрещен", status=403)
    if not meme.thumb:
        return HttpResponse(status=404)
    try:
        full = thumb_abs_path(meme.thumb)
    except ValueError:
        return HttpResponse(status=400)
    if not full.is_file():
        return HttpResponse(status=404)
    if settings.NGINX_THUMBS_ACCEL_PREFIX:
        resp = HttpResponse(status=200)
        resp["X-Accel-Redirect"] = f"{settings.NGINX_THUMBS_ACCEL_PREFIX}/{quote(meme.thumb)}"
        resp["Content-Type"] = "image/jpeg"
        resp["X-Content-Type-Options"] = "nosniff"
        resp["Cache-Control"] = "public, max-age=86400" if meme.status == Meme.Status.APPROVED else "private, max-age=60"
        return resp
    resp = FileResponse(open(full, "rb"), content_type="image/jpeg")
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Cache-Control"] = "public, max-age=86400" if meme.status == Meme.Status.APPROVED else "private, max-age=60"
    return resp


# ---------- Пользовательские загрузки ----------

@require_GET
@auth_required
def my_uploads_view(request):
    memes = list(
        Meme.objects.filter(uploaded_by=request.user)
        .select_related("uploaded_by", "moderated_by")
        .prefetch_related("meme_tags__tag__group")
        .order_by("-created_at")[:100]
    )
    items = [serialize_meme(m, for_admin=_is_admin(request.user), include_owner_details=True) for m in memes]
    return JsonResponse({"items": items})


@require_POST
@auth_required
def upload_create_view(request):
    uploaded = request.FILES.get("file")
    title = (request.POST.get("title") or "").strip()
    raw_tags = (request.POST.get("tags") or "").strip()
    tags = [t.strip() for t in raw_tags.split(",") if t.strip()]

    try:
        meme, task = create_user_upload(
            uploaded,
            request.user,
            title=title,
            manual_tags=tags,
        )
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)

    if settings.AUTO_START_WORKER:
        ensure_local_worker_started()

    return JsonResponse(
        {
            "ok": True,
            "item": serialize_meme(meme, for_admin=_is_admin(request.user), include_owner_details=True),
            "task": serialize_task(task, include_logs=False),
        },
        status=201,
    )


@require_POST
@auth_required
def upload_cancel_view(request, meme_id: int):
    meme = get_object_or_404(Meme, pk=meme_id)
    if meme.uploaded_by_id != request.user.id:
        return JsonResponse({"error": "Нельзя удалить чужую загрузку"}, status=403)
    if meme.status == Meme.Status.APPROVED:
        return JsonResponse({"error": "Уже опубликованный мем может удалить только администратор"}, status=403)

    old_thumb = meme.thumb
    if meme.is_in_uploads:
        try:
            delete_files_safe([meme_abs_path(meme)])
        except Exception:
            pass
    meme.delete()
    if old_thumb:
        cleanup_orphan_thumb(old_thumb)
    return JsonResponse({"ok": True})


# ---------- Админ-API каталога (ТОЛЬКО admin / is_staff) ----------

@require_POST
@admin_required
def admin_update_tags_view(request, meme_id: int):
    meme = get_object_or_404(Meme, pk=meme_id)
    body = _parse_json(request)
    raw_tags = body.get("tags")
    if not isinstance(raw_tags, list):
        return JsonResponse({"error": "Поле tags должно быть списком"}, status=400)
    if len(raw_tags) > 50:
        return JsonResponse({"error": "Слишком много тегов (максимум 50)"}, status=400)
    clean_tags = sorted({str(t).strip().lower()[:80] for t in raw_tags if str(t).strip()})

    new_group = None
    raw_gid = body.get("new_tag_group_id")
    if raw_gid not in (None, "", 0, "0"):
        try:
            new_group = TagGroup.objects.filter(pk=int(raw_gid)).first()
        except (TypeError, ValueError):
            new_group = None

    meme.sync_tags(manual_tags=clean_tags, new_manual_group=new_group)
    Meme.objects.filter(pk=meme.pk).update(updated_at=timezone.now())
    return JsonResponse({"ok": True, "item": serialize_meme(meme, for_admin=True)})


@require_POST
@admin_required
def admin_update_text_view(request, meme_id: int):
    meme = get_object_or_404(Meme, pk=meme_id)
    body = _parse_json(request)
    text = (body.get("text") or "").strip()
    if len(text) > 20000:
        return JsonResponse({"error": "Текст слишком длинный (максимум 20000 символов)"}, status=400)
    meme.transcript = text
    meme.transcript_checked = True
    meme.save(update_fields=["transcript", "transcript_checked", "updated_at"])
    has_manual = bool(meme.get_manual_tag_names())
    auto = compute_auto_tags(
        meme.rel_path, meme.title, meme.duration, meme.kind,
        text, bool(meme.audio_rel_path), has_manual_tags=has_manual,
    )
    meme.sync_tags(auto_tags=auto)
    return JsonResponse({"ok": True, "item": serialize_meme(meme, for_admin=True)})


@require_POST
@admin_required
def admin_retranscribe_view(request, meme_id: int):
    meme = get_object_or_404(Meme, pk=meme_id)
    task = enqueue_task(
        BackgroundTask.TaskType.TRANSCRIBE,
        payload={"meme_id": meme.id},
        user=request.user,
    )
    return JsonResponse({"ok": True, "task": serialize_task(task)})


@require_POST
@admin_required
def admin_rename_meme_view(request, meme_id: int):
    """Меняет название мема в БД (физический файл в media/YYYY/MM/ остается на месте)."""
    meme = get_object_or_404(Meme, pk=meme_id)
    if meme.is_in_uploads:
        return JsonResponse({"error": "Сначала одобри загрузку в очереди модерации"}, status=400)

    body = _parse_json(request)
    new_name = (body.get("name") or "").strip()
    if not new_name:
        return JsonResponse({"error": "Укажи название мема"}, status=400)
    if len(new_name) > 255:
        return JsonResponse({"error": "Название слишком длинное (максимум 255 символов)"}, status=400)

    meme.title = new_name
    meme.slug = slugify_ru(meme.title, fallback="meme", max_length=180)
    meme.save()

    has_manual = bool(meme.get_manual_tag_names())
    auto = compute_auto_tags(
        meme.rel_path, meme.title, meme.duration, meme.kind,
        meme.transcript, bool(meme.audio_rel_path), has_manual_tags=has_manual,
    )
    meme.sync_tags(auto_tags=auto)
    return JsonResponse({"ok": True, "item": serialize_meme(meme, for_admin=True)})


@require_POST
@admin_required
def admin_delete_meme_view(request, meme_id: int):
    meme = get_object_or_404(Meme, pk=meme_id)
    paths = []
    try:
        src = meme_abs_path(meme)
        paths.append(src)
        if not meme.is_in_uploads and meme.audio_rel_path:
            paths.append(safe_join(settings.MEMES_MEDIA_ROOT, meme.audio_rel_path))
    except ValueError:
        pass

    delete_files_safe(paths)
    old_thumb = meme.thumb
    meme.delete()
    if old_thumb:
        cleanup_orphan_thumb(old_thumb)
    return JsonResponse({"ok": True, "recycle_bin": bool(settings.LOCAL_MODE and os.name == "nt")})


# ---------- Админское управление группами тегов и тегами прямо на сайте ----------

@require_http_methods(["GET", "POST"])
@admin_required
def admin_tag_groups_view(request):
    if request.method == "GET":
        groups_qs = TagGroup.objects.annotate(_tags_count=Count("tags", distinct=True))
        tags_qs = (
            Tag.objects.select_related("group")
            .annotate(_usage=Count("memes", distinct=True))
            .order_by("group__is_system", "group__sort_order", "-_usage", "name")
        )
        return JsonResponse({
            "groups": [serialize_tag_group(g, tags_count=g._tags_count) for g in groups_qs],
            "tags": [serialize_tag(t, usage_count=t._usage) for t in tags_qs],
        })

    body = _parse_json(request)
    name = (body.get("name") or "").strip()
    if not name:
        return JsonResponse({"error": "Укажи название группы"}, status=400)
    if len(name) > 100:
        return JsonResponse({"error": "Название группы слишком длинное"}, status=400)

    slug = (body.get("slug") or "").strip()
    description = (body.get("description") or "").strip()[:255]
    try:
        color = validate_hex_color(body.get("color") or "")
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    try:
        sort_order = int(body.get("sort_order") or 0)
    except (TypeError, ValueError):
        sort_order = 0
    is_system = bool(body.get("is_system", False))
    show_in_sidebar = bool(body.get("show_in_sidebar", True))

    try:
        grp = TagGroup.objects.create(
            name=name,
            slug=slug,
            description=description,
            color=color,
            sort_order=sort_order,
            is_system=is_system,
            show_in_sidebar=show_in_sidebar,
        )
    except IntegrityError:
        return JsonResponse({"error": "Группа с таким названием или слагом уже существует"}, status=409)
    return JsonResponse({"ok": True, "group": serialize_tag_group(grp, tags_count=0)}, status=201)


@require_POST
@admin_required
def admin_tag_group_update_view(request, group_id: int):
    grp = get_object_or_404(TagGroup, pk=group_id)
    body = _parse_json(request)

    if "name" in body:
        name = (body.get("name") or "").strip()
        if not name:
            return JsonResponse({"error": "Название группы не может быть пустым"}, status=400)
        grp.name = name[:100]
    if "slug" in body and (body.get("slug") or "").strip():
        grp.slug = slugify_ru(str(body.get("slug")), fallback="group", max_length=110)
    if "description" in body:
        grp.description = (body.get("description") or "").strip()[:255]
    if "color" in body:
        try:
            grp.color = validate_hex_color(body.get("color") or "")
        except ValueError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
    if "sort_order" in body:
        try:
            grp.sort_order = int(body.get("sort_order") or 0)
        except (TypeError, ValueError):
            return JsonResponse({"error": "Некорректный порядок сортировки"}, status=400)
    if "is_system" in body:
        grp.is_system = bool(body.get("is_system"))
    if "show_in_sidebar" in body:
        grp.show_in_sidebar = bool(body.get("show_in_sidebar"))

    try:
        grp.save()
    except IntegrityError:
        return JsonResponse({"error": "Группа с таким названием или слагом уже существует"}, status=409)

    tags_count = grp.tags.count()
    return JsonResponse({"ok": True, "group": serialize_tag_group(grp, tags_count=tags_count)})


@require_POST
@admin_required
def admin_tag_group_delete_view(request, group_id: int):
    grp = get_object_or_404(TagGroup, pk=group_id)
    fallback = TagGroup.objects.exclude(pk=grp.pk).filter(slug="topic").first()
    if fallback:
        Tag.objects.filter(group=grp).update(group=fallback)
    grp.delete()
    return JsonResponse({"ok": True})


@require_POST
@admin_required
def admin_tag_create_view(request):
    body = _parse_json(request)
    name = (body.get("name") or "").strip().lower()
    if not name:
        return JsonResponse({"error": "Укажи название тега"}, status=400)
    if len(name) > 80:
        return JsonResponse({"error": "Название тега слишком длинное"}, status=400)
    if Tag.objects.filter(name=name).exists():
        return JsonResponse({"error": f"Тег «{name}» уже существует"}, status=409)

    group = None
    raw_gid = body.get("group_id")
    if raw_gid not in (None, "", 0, "0"):
        try:
            group = TagGroup.objects.filter(pk=int(raw_gid)).first()
        except (TypeError, ValueError):
            return JsonResponse({"error": "Некорректный ID группы"}, status=400)
    if group is None:
        group = TagGroup.get_default_manual_group()

    tag = Tag.objects.create(name=name, group=group)
    return JsonResponse({"ok": True, "tag": serialize_tag(tag, usage_count=0)}, status=201)


@require_POST
@admin_required
def admin_tag_update_view(request, tag_id: int):
    tag = get_object_or_404(Tag.objects.select_related("group"), pk=tag_id)
    body = _parse_json(request)

    if "name" in body:
        new_name = (body.get("name") or "").strip().lower()
        if not new_name:
            return JsonResponse({"error": "Название тега не может быть пустым"}, status=400)
        if len(new_name) > 80:
            return JsonResponse({"error": "Название тега слишком длинное"}, status=400)
        if Tag.objects.filter(name=new_name).exclude(pk=tag.pk).exists():
            return JsonResponse({"error": f"Тег «{new_name}» уже существует"}, status=409)
        tag.name = new_name

    if "group_id" in body:
        raw_gid = body.get("group_id")
        if raw_gid in (None, "", 0, "0"):
            tag.group = None
        else:
            try:
                grp = TagGroup.objects.filter(pk=int(raw_gid)).first()
            except (TypeError, ValueError):
                return JsonResponse({"error": "Некорректный ID группы"}, status=400)
            if not grp:
                return JsonResponse({"error": "Группа тегов не найдена"}, status=404)
            tag.group = grp

    tag.save()
    usage_count = tag.memes.count()
    return JsonResponse({"ok": True, "tag": serialize_tag(tag, usage_count=usage_count)})


@require_POST
@admin_required
def admin_tag_delete_view(request, tag_id: int):
    tag = get_object_or_404(Tag, pk=tag_id)
    affected_memes = list(tag.memes.all())
    tag.delete()
    for meme in affected_memes:
        meme.rebuild_search_text(save=True)
    return JsonResponse({"ok": True})


# ---------- Фоновые задачи, скачивание и дубликаты ----------

@require_POST
@admin_required
def admin_rescan_view(request):
    active = BackgroundTask.objects.filter(
        task_type=BackgroundTask.TaskType.SCAN,
        status__in=[BackgroundTask.Status.QUEUED, BackgroundTask.Status.RUNNING],
    ).first()
    if active:
        return JsonResponse({"started": False, "task": serialize_task(active)})
    task = enqueue_task(BackgroundTask.TaskType.SCAN, payload={}, user=request.user)
    return JsonResponse({"started": True, "task": serialize_task(task)})


@require_POST
@admin_required
def admin_download_url_view(request):
    body = _parse_json(request)
    raw_tags = body.get("tags")
    if isinstance(raw_tags, str):
        tags = [t.strip() for t in raw_tags.split(",") if t.strip()]
    elif isinstance(raw_tags, list):
        tags = [str(t).strip() for t in raw_tags if str(t).strip()]
    else:
        tags = []

    try:
        payload = validate_download_payload(
            url=body.get("url", ""),
            name=body.get("name", ""),
            start=body.get("start", ""),
            end=body.get("end", ""),
            audio_only=bool(body.get("audio_only", False)),
            tags=tags,
        )
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except RuntimeError as exc:
        return JsonResponse({"error": str(exc)}, status=503)

    task = enqueue_task(
        BackgroundTask.TaskType.DOWNLOAD_URL,
        payload=payload,
        user=request.user,
    )
    return JsonResponse({"started": True, "task": serialize_task(task)})


@require_GET
@admin_required
def admin_tasks_list_view(request):
    task_type = (request.GET.get("type") or "").strip()
    qs = BackgroundTask.objects.select_related("created_by").order_by("-created_at")
    if task_type:
        qs = qs.filter(task_type=task_type)
    tasks = list(qs[:30])
    return JsonResponse({
        "tasks": [serialize_task(t, include_logs=(idx < 5)) for idx, t in enumerate(tasks)],
        "ytdlp_available": bool(find_ytdlp()),
    })


@require_GET
@admin_required
def admin_task_detail_view(request, task_id: int):
    task = get_object_or_404(BackgroundTask.objects.select_related("created_by"), pk=task_id)
    return JsonResponse({"task": serialize_task(task, include_logs=True)})


@require_GET
@admin_required
def admin_dupes_view(request):
    return JsonResponse(find_duplicates())


@require_POST
@admin_required
def admin_dupes_ignore_view(request):
    body = _parse_json(request)
    try:
        a_id = int(body.get("a_id"))
        b_id = int(body.get("b_id"))
    except (TypeError, ValueError):
        return JsonResponse({"error": "Некорректная пара дубликатов"}, status=400)
    if a_id <= 0 or b_id <= 0 or a_id == b_id:
        return JsonResponse({"error": "Некорректная пара дубликатов"}, status=400)
    try:
        IgnoredDupePair.add_pair(a_id, b_id, user=request.user)
    except Exception as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse({"ok": True, "ignored_count": IgnoredDupePair.objects.count()})


# ---------- Модерация пользовательских загрузок ----------

@require_GET
@admin_required
def admin_moderation_list_view(request):
    status_filter = (request.GET.get("status") or Meme.Status.PENDING).strip()
    if status_filter not in (Meme.Status.PENDING, Meme.Status.REJECTED, "all"):
        status_filter = Meme.Status.PENDING

    qs = Meme.objects.select_related("uploaded_by", "moderated_by").prefetch_related("meme_tags__tag__group")
    if status_filter == "all":
        qs = qs.filter(status__in=[Meme.Status.PENDING, Meme.Status.REJECTED])
    else:
        qs = qs.filter(status=status_filter)

    items = [serialize_meme(m, for_admin=True, include_owner_details=True) for m in qs.order_by("created_at")[:100]]
    pending_count = Meme.objects.filter(status=Meme.Status.PENDING).count()
    return JsonResponse({
        "items": items,
        "pending_count": pending_count,
    })


@require_POST
@admin_required
def admin_moderation_approve_view(request, meme_id: int):
    meme = get_object_or_404(Meme, pk=meme_id)
    body = _parse_json(request)
    title = (body.get("name") or "").strip() or None
    tags = body.get("tags") if isinstance(body.get("tags"), list) else None
    transcript = body.get("text") if "text" in body else None
    try:
        approved = approve_meme(
            meme,
            request.user,
            title=title,
            manual_tags=tags,
            transcript=transcript,
        )
    except Exception as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse({
        "ok": True,
        "item": serialize_meme(approved, for_admin=True),
        "pending_count": Meme.objects.filter(status=Meme.Status.PENDING).count(),
    })


@require_POST
@admin_required
def admin_moderation_reject_view(request, meme_id: int):
    meme = get_object_or_404(Meme, pk=meme_id)
    body = _parse_json(request)
    note = (body.get("note") or "").strip()
    delete_file = bool(body.get("delete_file", False))
    rejected = reject_meme(meme, request.user, note=note, delete_file=delete_file)
    return JsonResponse({
        "ok": True,
        "item": serialize_meme(rejected, for_admin=True),
        "pending_count": Meme.objects.filter(status=Meme.Status.PENDING).count(),
    })


# ---------- Локальные ОС-операции (ТОЛЬКО admin + LOCAL_MODE=True) ----------

@require_POST
@local_admin_required
def local_reveal_view(request, meme_id: int):
    if not settings.LAUNCHED_VIA_BAT:
        return JsonResponse({"error": "Доступно только при локальном запуске через батник"}, status=403)
    meme = get_object_or_404(Meme, pk=meme_id)
    try:
        full = meme_abs_path(meme)
    except ValueError:
        return JsonResponse({"error": "Некорректный путь"}, status=400)
    if not full.is_file():
        return JsonResponse({"error": "Файл не найден на диске"}, status=404)
    if os.name == "nt":
        subprocess.Popen(["explorer", "/select,", str(full)])
    return JsonResponse({"ok": True})


@require_POST
@local_admin_required
def local_open_view(request, meme_id: int):
    if not settings.LAUNCHED_VIA_BAT:
        return JsonResponse({"error": "Доступно только при локальном запуске через батник"}, status=403)
    meme = get_object_or_404(Meme, pk=meme_id)
    try:
        full = meme_abs_path(meme)
    except ValueError:
        return JsonResponse({"error": "Некорректный путь"}, status=400)
    if not full.is_file():
        return JsonResponse({"error": "Файл не найден на диске"}, status=404)
    if full.suffix.lower() not in ALLOWED_MEDIA_EXT:
        return JsonResponse({"error": "Открытие не-медиа файлов запрещено"}, status=403)
    if os.name == "nt":
        os.startfile(str(full))
    return JsonResponse({"ok": True})
