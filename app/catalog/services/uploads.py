"""Загрузка медиа пользователями, валидация лимитов, фоновая обработка и премодерация админом."""
import os
import shutil
import uuid
from datetime import date
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from catalog.models import INBOX_FOLDER_NAME, BackgroundTask, Folder, Meme, slugify_ru
from catalog.services.media import (
    ALLOWED_MEDIA_EXT,
    VIDEO_EXT,
    cleanup_orphan_thumb,
    compute_auto_tags,
    compute_orientation,
    delete_files_safe,
    find_ffmpeg,
    make_thumb,
    meme_abs_path,
    probe,
    safe_join,
    sanitize_filename,
    thumb_dhash,
    thumb_filename_for,
    transcribe_info,
)


def create_user_upload(uploaded_file, user, *, title: str = "", folder_name: str = "",
                       manual_tags: list[str] | None = None) -> tuple[Meme, BackgroundTask]:
    """
    Сохраняет загруженный файл пользователя в карантин (_uploads/pending/),
    проверяет лимиты размера, формата и длительности, создает Meme(status='pending')
    и ставит задачу обработки в фоновую очередь.
    """
    if not uploaded_file:
        raise ValueError("Файл не выбран")

    if uploaded_file.size <= 0:
        raise ValueError("Файл пустой")

    if uploaded_file.size > settings.MAX_UPLOAD_SIZE_BYTES:
        raise ValueError(f"Файл превышает лимит {settings.MAX_UPLOAD_SIZE_MB} МБ")

    orig_name = os.path.basename(uploaded_file.name or "")
    ext = os.path.splitext(orig_name)[1].lower()
    if ext not in ALLOWED_MEDIA_EXT:
        allowed_str = ", ".join(sorted(ALLOWED_MEDIA_EXT))
        raise ValueError(f"Неподдерживаемый формат файла ({ext or 'без расширения'}). Разрешены: {allowed_str}")

    clean_title = sanitize_filename(title or os.path.splitext(orig_name)[0], fallback="meme")
    kind = Meme.Kind.VIDEO if ext in VIDEO_EXT else Meme.Kind.AUDIO
    folder_obj = Folder.get_or_create_by_name(folder_name or INBOX_FOLDER_NAME)

    uploads_root = Path(settings.MEMES_UPLOADS_ROOT).resolve()
    pending_dir = uploads_root / "pending"
    pending_dir.mkdir(parents=True, exist_ok=True)

    unique_name = f"{uuid.uuid4().hex[:10]}_{clean_title[:60]}{ext}"
    rel_path = f"pending/{unique_name}"
    dst_path = safe_join(uploads_root, rel_path)

    written = 0
    try:
        with open(dst_path, "wb") as out:
            for chunk in uploaded_file.chunks():
                written += len(chunk)
                if written > settings.MAX_UPLOAD_SIZE_BYTES:
                    raise ValueError(f"Файл превышает лимит {settings.MAX_UPLOAD_SIZE_MB} МБ")
                out.write(chunk)

        # Проверяем медиафайл через ffmpeg (если доступен)
        info = {}
        if find_ffmpeg():
            info = probe(dst_path)
            if not info.get("has_video") and not info.get("has_audio"):
                raise ValueError("Файл не является корректным видео или аудио")
            if kind == Meme.Kind.VIDEO and not info.get("has_video"):
                raise ValueError("Видеофайл не содержит видеодорожки")
            dur = info.get("dur")
            if dur is not None and dur > settings.MAX_UPLOAD_DURATION_SEC:
                raise ValueError(
                    f"Слишком длинный ролик ({dur:.1f} с). Максимум - {settings.MAX_UPLOAD_DURATION_SEC} с"
                )
    except Exception:
        dst_path.unlink(missing_ok=True)
        raise

    st = dst_path.stat()
    meme = Meme.objects.create(
        rel_path=rel_path,
        is_in_uploads=True,
        folder=folder_obj,
        title=clean_title,
        kind=kind,
        ext=ext,
        size=st.st_size,
        mtime=int(st.st_mtime),
        duration=info.get("dur"),
        width=info.get("w"),
        height=info.get("h"),
        orientation=compute_orientation(info.get("w"), info.get("h"), kind),
        uploaded_by=user,
        status=Meme.Status.PENDING,
        added_at=date.today(),
    )
    clean_tags = sorted({t.strip().lower() for t in (manual_tags or []) if t.strip()})
    auto = compute_auto_tags(rel_path, clean_title, meme.duration, kind, "", False, folder_obj.name)
    meme.sync_tags(manual_tags=clean_tags, auto_tags=auto)

    task = BackgroundTask.objects.create(
        task_type=BackgroundTask.TaskType.PROCESS_UPLOAD,
        status=BackgroundTask.Status.QUEUED,
        phase="В очереди на обработку",
        payload={"meme_id": meme.id},
        timeout_seconds=settings.TASK_TIMEOUT_UPLOAD_SEC,
        created_by=user,
    )
    return meme, task


def run_process_upload_task(task: BackgroundTask) -> dict:
    meme_id = (task.payload or {}).get("meme_id")
    meme = Meme.objects.select_related("folder").filter(pk=meme_id).first()
    if not meme:
        raise ValueError("Загруженный мем не найден")

    full = meme_abs_path(meme)
    if not full.is_file():
        raise FileNotFoundError("Файл загрузки не найден на диске")

    task.update_progress(phase="Анализ медиа...", percent=20, current=meme.title)
    info = probe(full)
    if info:
        meme.duration = info.get("dur", meme.duration)
        meme.width = info.get("w", meme.width)
        meme.height = info.get("h", meme.height)
        meme.orientation = compute_orientation(meme.width, meme.height, meme.kind)

    if meme.kind == Meme.Kind.VIDEO:
        task.update_progress(phase="Генерация превью...", percent=50, current=meme.title)
        thumbs_root = Path(settings.MEMES_THUMBS_ROOT).resolve()
        thumbs_root.mkdir(parents=True, exist_ok=True)
        th = thumb_filename_for(meme.rel_path, meme.size)
        if make_thumb(full, meme.duration, thumbs_root / th):
            meme.thumb = th
            meme.dhash = thumb_dhash(th)
            task.append_log(f"[thumb] готово: {th}")

    if settings.ENABLE_WHISPER_ON_UPLOAD:
        task.update_progress(phase="Распознавание речи...", percent=80, current=meme.title)
        try:
            text, lang = transcribe_info(full, timeout=settings.TASK_TIMEOUT_TRANSCRIBE_SEC)
            if text is not None:
                meme.transcript = text
                meme.transcript_checked = True
                task.append_log(f"[whisper] язык: {lang or '-'} | текст: {text[:120] or '(без речи)'}")
        except Exception as exc:
            task.append_log(f"[whisper] ошибка: {exc}")

    meme.save()
    auto = compute_auto_tags(
        meme.rel_path, meme.title, meme.duration, meme.kind,
        meme.transcript, bool(meme.audio_rel_path), meme.folder.name,
    )
    meme.sync_tags(auto_tags=auto)
    task.update_progress(phase="Готово", percent=100, current=meme.title)
    return {"meme_id": meme.id, "title": meme.title, "status": meme.status}


def approve_meme(meme: Meme, admin_user, *, folder_name: str | None = None, title: str | None = None,
                 manual_tags: list[str] | None = None, transcript: str | None = None) -> Meme:
    """Одобряет загруженный мем и переносит файл из карантина _uploads в выбранную папку каталога."""
    folder_obj = Folder.get_or_create_by_name(folder_name) if folder_name else meme.folder
    new_title = sanitize_filename(title) if (title and title.strip()) else meme.title

    if meme.is_in_uploads:
        src_path = meme_abs_path(meme)
        if not src_path.is_file():
            raise FileNotFoundError("Исходный файл загрузки отсутствует на диске")
        media_root = Path(settings.MEMES_MEDIA_ROOT).resolve()
        target_dir = safe_join(media_root, folder_obj.name)
        target_dir.mkdir(parents=True, exist_ok=True)

        ext = meme.ext or src_path.suffix.lower()
        dst_path = safe_join(media_root, f"{folder_obj.name}/{new_title}{ext}")
        idx = 2
        while dst_path.exists():
            dst_path = safe_join(media_root, f"{folder_obj.name}/{new_title} ({idx}){ext}")
            idx += 1

        shutil.move(str(src_path), str(dst_path))
        meme.rel_path = dst_path.relative_to(media_root).as_posix()
        meme.is_in_uploads = False
        meme.title = dst_path.stem
        st = dst_path.stat()
        meme.size = st.st_size
        meme.mtime = int(st.st_mtime)
    else:
        meme.title = new_title

    meme.folder = folder_obj
    meme.slug = slugify_ru(meme.title, fallback="meme", max_length=180)
    if transcript is not None:
        meme.transcript = transcript.strip()
        meme.transcript_checked = True
    meme.status = Meme.Status.APPROVED
    meme.moderation_note = ""
    meme.moderated_by = admin_user
    meme.moderated_at = timezone.now()
    meme.save()

    auto = compute_auto_tags(
        meme.rel_path, meme.title, meme.duration, meme.kind,
        meme.transcript, bool(meme.audio_rel_path), folder_obj.name,
    )
    meme.sync_tags(manual_tags=manual_tags, auto_tags=auto)
    return meme


def reject_meme(meme: Meme, admin_user, *, note: str = "", delete_file: bool = False) -> Meme:
    """Отклоняет загруженный мем с указанием причины для автора."""
    meme.status = Meme.Status.REJECTED
    meme.moderation_note = (note or "").strip()
    meme.moderated_by = admin_user
    meme.moderated_at = timezone.now()

    if delete_file and meme.is_in_uploads:
        try:
            delete_files_safe([meme_abs_path(meme)])
        except Exception:
            pass
        old_thumb = meme.thumb
        meme.thumb = ""
        meme.save()
        if old_thumb:
            cleanup_orphan_thumb(old_thumb, exclude_meme_id=meme.pk)
    else:
        meme.save()
    return meme
