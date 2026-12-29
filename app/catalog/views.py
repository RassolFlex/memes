"""Представления каталога, серверной фильтрации, Range-стриминга медиа, загрузок и админ-API."""
import json
import mimetypes
import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import quote

from django.conf import settings
from django.core.paginator import Paginator
from django.db.models import Count, F, Q
from django.http import FileResponse, HttpResponse, JsonResponse, StreamingHttpResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_GET, require_POST

from accounts.permissions import admin_required, auth_required, local_admin_required
from accounts.views import serialize_user
from catalog.models import (
    BackgroundTask,
    Folder,
    IgnoredDupePair,
    Meme,
    MemeTag,
    fix_keyboard_layout,
    normalize_search_text,
)
from catalog.serializers import serialize_meme, serialize_task
from catalog.services.downloader import validate_download_payload
from catalog.services.dupes import find_duplicates
from catalog.services.media import (
    AUDIO_EXT,
    cleanup_orphan_thumb,
    compute_auto_tags,
    delete_files_safe,
    find_ytdlp,
    meme_abs_path,
    safe_join,
    sanitize_filename,
    thumb_abs_path,
)
from catalog.services.uploads import approve_meme, create_user_upload, reject_meme
from catalog.services.worker import enqueue_task, ensure_local_worker_started


def _parse_json(request) -> dict:
    try:
        return json.loads(request.body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return {}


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

def _apply_filters(qs, *, folder: str = "", dur: str = "", orient: str = "",
                   include_tags: list[str] | None = None, exclude_tags: list[str] | None = None,
                   skip: str = ""):
    if skip != "folder" and folder:
        qs = qs.filter(folder__name=folder)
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
        for tag_name in (include_tags or []):
            qs = qs.filter(tags__name=tag_name)
        if exclude_tags:
            qs = qs.exclude(tags__name__in=exclude_tags)
        if include_tags:
            qs = qs.distinct()
    return qs


def _apply_search(qs, raw_query: str):
    q = normalize_search_text(raw_query)
    if not q:
        return qs, False
    words = [w for w in q.split(" ") if w]
    cond = Q()
    for w in words:
        cond &= Q(search_text__icontains=w)
    filtered = qs.filter(cond)
    if not filtered.exists() and re.search(r"[a-z]", q):
        fixed = normalize_search_text(fix_keyboard_layout(raw_query))
        fixed_words = [w for w in fixed.split(" ") if w]
        if fixed_words:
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
    if sort_key == "new":
        return qs.order_by("-added_at", "-id")
    if sort_key == "short":
        return qs.order_by(F("duration").asc(nulls_last=True), "title", "id")
    if sort_key == "long":
        return qs.order_by(F("duration").desc(nulls_last=True), "title", "id")
    return qs.order_by("folder__sort_order", "folder__name", "title", "id")


# ---------- Страница каталога ----------

@require_GET
def index_view(request):
    get_token(request)
    return render(request, "catalog/index.html", {
        "local_mode": settings.LOCAL_MODE,
        "max_upload_size_mb": settings.MAX_UPLOAD_SIZE_MB,
        "max_upload_duration_sec": settings.MAX_UPLOAD_DURATION_SEC,
        "initial_user_json": json.dumps(serialize_user(request.user), ensure_ascii=False),
    })


# ---------- Публичное API каталога ----------

@require_GET
def catalog_list_view(request):
    is_admin = _is_admin(request.user)

    raw_q = (request.GET.get("q") or "").strip()
    folder = (request.GET.get("folder") or "").strip()
    dur = (request.GET.get("dur") or "").strip()
    orient = (request.GET.get("orient") or "").strip()
    sort_key = (request.GET.get("sort") or "cat").strip()
    include_tags = [t.strip().lower() for t in (request.GET.get("include") or "").split(",") if t.strip()]
    exclude_tags = [t.strip().lower() for t in (request.GET.get("exclude") or "").split(",") if t.strip()]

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

    # Основной отфильтрованный список
    filtered_qs = _apply_filters(
        approved_qs,
        folder=folder, dur=dur, orient=orient,
        include_tags=include_tags, exclude_tags=exclude_tags,
    )
    filtered_qs, layout_fixed = _apply_search(filtered_qs, raw_q)
    filtered_qs = _apply_sort(filtered_qs, sort_key).select_related("folder", "uploaded_by", "moderated_by").prefetch_related("meme_tags__tag")

    paginator = Paginator(filtered_qs, page_size)
    page_obj = paginator.get_page(page_num)
    items = [serialize_meme(m, for_admin=is_admin) for m in page_obj.object_list]

    # Контекстные счетчики по папкам (без фильтра по папке)
    folder_pool = _apply_filters(
        approved_qs,
        folder="", dur=dur, orient=orient,
        include_tags=include_tags, exclude_tags=exclude_tags, skip="folder",
    )
    folder_pool, _ = _apply_search(folder_pool, raw_q)
    folder_counts = dict(
        folder_pool.values("folder__name").annotate(c=Count("id", distinct=True)).values_list("folder__name", "c")
    )
    all_folders_objs = list(Folder.objects.all().order_by("sort_order", "name"))
    folders_out = [
        {"name": f.name, "slug": f.slug, "label": f.label, "count": folder_counts.get(f.name, 0)}
        for f in all_folders_objs
    ]
    folder_total = sum(folder_counts.values())

    # Контекстные счетчики по тегам (без фильтра по тегам)
    tag_pool = _apply_filters(
        approved_qs,
        folder=folder, dur=dur, orient=orient, skip="tags",
    )
    tag_pool, _ = _apply_search(tag_pool, raw_q)
    pool_ids = tag_pool.values_list("id", flat=True)

    # Все существующие авто- и ручные теги среди одобренных мемов
    all_auto_set = set(
        MemeTag.objects.filter(meme__status=Meme.Status.APPROVED, is_auto=True)
        .values_list("tag__name", flat=True)
        .distinct()
    )
    all_manual_set = set(
        MemeTag.objects.filter(meme__status=Meme.Status.APPROVED, is_manual=True)
        .values_list("tag__name", flat=True)
        .distinct()
    )
    for t in include_tags + exclude_tags:
        if t not in all_auto_set:
            all_manual_set.add(t)

    manual_counts = dict(
        MemeTag.objects.filter(meme_id__in=pool_ids, is_manual=True)
        .values("tag__name")
        .annotate(c=Count("meme_id", distinct=True))
        .values_list("tag__name", "c")
    )
    auto_counts = dict(
        MemeTag.objects.filter(meme_id__in=pool_ids, is_auto=True)
        .values("tag__name")
        .annotate(c=Count("meme_id", distinct=True))
        .values_list("tag__name", "c")
    )

    manual_tags_out = [
        {"name": name, "count": manual_counts.get(name, 0)}
        for name in sorted(all_manual_set - all_auto_set, key=lambda n: (-manual_counts.get(n, 0), n))
    ]
    auto_tags_out = [
        {"name": name, "count": auto_counts.get(name, 0)}
        for name in sorted(all_auto_set)
    ]

    return JsonResponse({
        "items": items,
        "page": page_obj.number,
        "page_size": page_size,
        "total_filtered": paginator.count,
        "total_all": total_all,
        "total_pages": paginator.num_pages,
        "has_more": page_obj.has_next(),
        "layout_fixed": layout_fixed,
        "folder_total": folder_total,
        "folders": folders_out,
        "all_folders": [f.name for f in all_folders_objs],
        "manual_tags": manual_tags_out,
        "auto_tags": auto_tags_out,
    })


@require_GET
def catalog_random_view(request):
    is_admin = _is_admin(request.user)
    raw_q = (request.GET.get("q") or "").strip()
    folder = (request.GET.get("folder") or "").strip()
    dur = (request.GET.get("dur") or "").strip()
    orient = (request.GET.get("orient") or "").strip()
    include_tags = [t.strip().lower() for t in (request.GET.get("include") or "").split(",") if t.strip()]
    exclude_tags = [t.strip().lower() for t in (request.GET.get("exclude") or "").split(",") if t.strip()]

    qs = _apply_filters(
        Meme.objects.filter(status=Meme.Status.APPROVED),
        folder=folder, dur=dur, orient=orient,
        include_tags=include_tags, exclude_tags=exclude_tags,
    )
    qs, _ = _apply_search(qs, raw_q)
    meme = qs.select_related("folder", "uploaded_by", "moderated_by").prefetch_related("meme_tags__tag").order_by("?").first()
    if not meme:
        return JsonResponse({"error": "Нет подходящих мемов"}, status=404)
    return JsonResponse({"item": serialize_meme(meme, for_admin=is_admin)})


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

    # Поддержка Nginx X-Accel-Redirect на продакшене
    if accel_url:
        resp = HttpResponse(status=200)
        resp["X-Accel-Redirect"] = accel_url
        resp["Content-Type"] = content_type
        if download_name:
            resp["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(download_name)}"
        return resp

    size = path.stat().st_size
    range_header = request.headers.get("Range") or request.META.get("HTTP_RANGE", "")

    if not range_header or download_name:
        resp = FileResponse(open(path, "rb"), content_type=content_type)
        resp["Content-Length"] = str(size)
        resp["Accept-Ranges"] = "bytes"
        if download_name:
            resp["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(download_name)}"
        else:
            resp["Cache-Control"] = "private, max-age=300"
        return resp

    m = re.match(r"bytes=(\d*)-(\d*)", range_header)
    if not m:
        return HttpResponse(status=416)
    start_s, end_s = m.group(1), m.group(2)
    if not start_s and end_s:
        suffix = int(end_s)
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
    dl_name = f"{meme.title}{meme.ext or full.suffix}"
    prefix = settings.NGINX_UPLOADS_ACCEL_PREFIX if meme.is_in_uploads else settings.NGINX_MEDIA_ACCEL_PREFIX
    accel = f"{prefix}/{quote(meme.rel_path)}" if prefix else ""
    return _serve_file_with_range(request, full, download_name=dl_name, accel_url=accel)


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
        resp["Cache-Control"] = "public, max-age=86400" if meme.status == Meme.Status.APPROVED else "private, max-age=60"
        return resp
    resp = FileResponse(open(full, "rb"), content_type="image/jpeg")
    resp["Cache-Control"] = "public, max-age=86400" if meme.status == Meme.Status.APPROVED else "private, max-age=60"
    return resp


# ---------- Пользовательские загрузки (Этап 3) ----------

@require_GET
@auth_required
def my_uploads_view(request):
    memes = list(
        Meme.objects.filter(uploaded_by=request.user)
        .select_related("folder", "uploaded_by", "moderated_by")
        .prefetch_related("meme_tags__tag")
        .order_by("-created_at")[:100]
    )
    items = [serialize_meme(m, for_admin=_is_admin(request.user), include_owner_details=True) for m in memes]
    return JsonResponse({"items": items})


@require_POST
@auth_required
def upload_create_view(request):
    uploaded = request.FILES.get("file")
    title = (request.POST.get("title") or "").strip()
    folder = (request.POST.get("folder") or "").strip()
    raw_tags = (request.POST.get("tags") or "").strip()
    tags = [t.strip() for t in raw_tags.split(",") if t.strip()]

    try:
        meme, task = create_user_upload(
            uploaded,
            request.user,
            title=title,
            folder_name=folder,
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


# ---------- Админ-API каталога (ТОЛЬКО admin) ----------

@require_POST
@admin_required
def admin_update_tags_view(request, meme_id: int):
    meme = get_object_or_404(Meme.objects.select_related("folder"), pk=meme_id)
    body = _parse_json(request)
    raw_tags = body.get("tags")
    if not isinstance(raw_tags, list):
        return JsonResponse({"error": "Поле tags должно быть списком"}, status=400)
    clean_tags = sorted({str(t).strip().lower() for t in raw_tags if str(t).strip()})
    meme.sync_tags(manual_tags=clean_tags)
    return JsonResponse({"ok": True, "item": serialize_meme(meme, for_admin=True)})


@require_POST
@admin_required
def admin_update_text_view(request, meme_id: int):
    meme = get_object_or_404(Meme.objects.select_related("folder"), pk=meme_id)
    body = _parse_json(request)
    text = (body.get("text") or "").strip()
    meme.transcript = text
    meme.transcript_checked = True
    meme.save(update_fields=["transcript", "transcript_checked", "updated_at"])
    auto = compute_auto_tags(
        meme.rel_path, meme.title, meme.duration, meme.kind,
        text, bool(meme.audio_rel_path), meme.folder.name,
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
def admin_move_meme_view(request, meme_id: int):
    meme = get_object_or_404(Meme.objects.select_related("folder"), pk=meme_id)
    if meme.is_in_uploads:
        return JsonResponse({"error": "Сначала одобри загрузку в очереди модерации"}, status=400)

    body = _parse_json(request)
    folder_name = (body.get("folder") or "").strip()
    new_name = (body.get("name") or "").strip() or meme.title
    if not folder_name or re.search(r'[<>:"/\\|?*]', folder_name + new_name):
        return JsonResponse({"error": "Недопустимые символы в имени папки или файла"}, status=400)

    media_root = Path(settings.MEMES_MEDIA_ROOT).resolve()
    src = meme_abs_path(meme)
    if not src.is_file():
        return JsonResponse({"error": "Исходный файл не найден на диске"}, status=404)

    ext = meme.ext or src.suffix
    dst = safe_join(media_root, f"{folder_name}/{new_name}{ext}")
    if dst.exists() and os.path.normcase(str(dst)) != os.path.normcase(str(src)):
        return JsonResponse({"error": "Файл с таким именем уже существует"}, status=400)

    dst.parent.mkdir(parents=True, exist_ok=True)
    pairs = [(src, dst)]
    new_audio_rel = ""
    if meme.audio_rel_path:
        src_audio = safe_join(media_root, meme.audio_rel_path)
        if src_audio.is_file():
            dst_audio = safe_join(media_root, f"{folder_name}/{new_name}{src_audio.suffix}")
            pairs.append((src_audio, dst_audio))
            new_audio_rel = dst_audio.relative_to(media_root).as_posix()
    else:
        for aext in AUDIO_EXT:
            cand = src.with_suffix(aext)
            if cand.is_file() and os.path.normcase(str(cand)) != os.path.normcase(str(src)):
                dst_audio = safe_join(media_root, f"{folder_name}/{new_name}{aext}")
                pairs.append((cand, dst_audio))
                new_audio_rel = dst_audio.relative_to(media_root).as_posix()
                break

    for s_path, d_path in pairs:
        if os.path.normcase(str(s_path)) != os.path.normcase(str(d_path)):
            shutil.move(str(s_path), str(d_path))

    folder_obj = Folder.get_or_create_by_name(folder_name)
    meme.folder = folder_obj
    meme.title = sanitize_filename(new_name)
    meme.rel_path = dst.relative_to(media_root).as_posix()
    meme.audio_rel_path = new_audio_rel
    meme.save()

    auto = compute_auto_tags(
        meme.rel_path, meme.title, meme.duration, meme.kind,
        meme.transcript, bool(meme.audio_rel_path), folder_obj.name,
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
    try:
        payload = validate_download_payload(
            url=body.get("url", ""),
            folder=body.get("folder", ""),
            name=body.get("name", ""),
            start=body.get("start", ""),
            end=body.get("end", ""),
            audio_only=bool(body.get("audio_only", False)),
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
    a_id = body.get("a_id")
    b_id = body.get("b_id")
    if not a_id or not b_id or int(a_id) == int(b_id):
        return JsonResponse({"error": "Некорректная пара дубликатов"}, status=400)
    try:
        IgnoredDupePair.add_pair(int(a_id), int(b_id), user=request.user)
    except Exception as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse({"ok": True, "ignored_count": IgnoredDupePair.objects.count()})


# ---------- Модерация пользовательских загрузок (Этап 3, ТОЛЬКО admin) ----------

@require_GET
@admin_required
def admin_moderation_list_view(request):
    status_filter = (request.GET.get("status") or Meme.Status.PENDING).strip()
    if status_filter not in (Meme.Status.PENDING, Meme.Status.REJECTED, "all"):
        status_filter = Meme.Status.PENDING

    qs = Meme.objects.select_related("folder", "uploaded_by", "moderated_by").prefetch_related("meme_tags__tag")
    if status_filter == "all":
        qs = qs.filter(status__in=[Meme.Status.PENDING, Meme.Status.REJECTED])
    else:
        qs = qs.filter(status=status_filter)

    items = [serialize_meme(m, for_admin=True, include_owner_details=True) for m in qs.order_by("created_at")[:100]]
    pending_count = Meme.objects.filter(status=Meme.Status.PENDING).count()
    return JsonResponse({
        "items": items,
        "pending_count": pending_count,
        "folders": list(Folder.objects.values_list("name", flat=True).order_by("sort_order", "name")),
    })


@require_POST
@admin_required
def admin_moderation_approve_view(request, meme_id: int):
    meme = get_object_or_404(Meme.objects.select_related("folder"), pk=meme_id)
    body = _parse_json(request)
    folder_name = (body.get("folder") or "").strip() or None
    title = (body.get("name") or "").strip() or None
    tags = body.get("tags") if isinstance(body.get("tags"), list) else None
    transcript = body.get("text") if "text" in body else None
    try:
        approved = approve_meme(
            meme,
            request.user,
            folder_name=folder_name,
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
    meme = get_object_or_404(Meme, pk=meme_id)
    full = meme_abs_path(meme)
    if not full.is_file():
        return JsonResponse({"error": "Файл не найден на диске"}, status=404)
    if os.name == "nt":
        subprocess.Popen(["explorer", "/select,", str(full)])
    return JsonResponse({"ok": True})


@require_POST
@local_admin_required
def local_open_view(request, meme_id: int):
    meme = get_object_or_404(Meme, pk=meme_id)
    full = meme_abs_path(meme)
    if not full.is_file():
        return JsonResponse({"error": "Файл не найден на диске"}, status=404)
    if os.name == "nt":
        os.startfile(str(full))
    return JsonResponse({"ok": True})
