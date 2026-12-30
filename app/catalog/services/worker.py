"""Очередь фоновых задач в БД и воркер (для ffmpeg, Whisper, yt-dlp, обработки загрузок)."""
import logging
import shutil
import threading
import time
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.db import close_old_connections, connection, transaction
from django.utils import timezone

from catalog.models import BackgroundTask, Meme
from catalog.services.downloader import run_download_task
from catalog.services.media import compute_auto_tags, meme_abs_path, transcribe
from catalog.services.scanner import scan_catalog
from catalog.services.uploads import run_process_upload_task

logger = logging.getLogger(__name__)

_WORKER_LOCK = threading.Lock()
_WORKER_THREAD: threading.Thread | None = None
_WORKER_STOP = threading.Event()


def enqueue_task(task_type: str, payload: dict | None = None, user=None,
                 timeout_seconds: int | None = None) -> BackgroundTask:
    default_timeouts = {
        BackgroundTask.TaskType.SCAN: settings.TASK_TIMEOUT_SCAN_SEC,
        BackgroundTask.TaskType.DOWNLOAD_URL: settings.TASK_TIMEOUT_DOWNLOAD_SEC,
        BackgroundTask.TaskType.TRANSCRIBE: settings.TASK_TIMEOUT_TRANSCRIBE_SEC,
        BackgroundTask.TaskType.PROCESS_UPLOAD: settings.TASK_TIMEOUT_UPLOAD_SEC,
    }
    task = BackgroundTask.objects.create(
        task_type=task_type,
        status=BackgroundTask.Status.QUEUED,
        phase="В очереди...",
        payload=payload or {},
        timeout_seconds=timeout_seconds or default_timeouts.get(task_type, 600),
        created_by=user if (user and user.is_authenticated) else None,
    )
    if settings.AUTO_START_WORKER:
        ensure_local_worker_started()
    return task


def cleanup_stale_download_dirs(max_age_sec: int = 7200) -> int:
    """Удаляет брошенные временные папки _dl_* в MEMES_UPLOADS_ROOT после аварийных остановок."""
    uploads_root = Path(settings.MEMES_UPLOADS_ROOT).resolve()
    if not uploads_root.is_dir():
        return 0
    cutoff = time.time() - max_age_sec
    removed = 0
    for child in uploads_root.iterdir():
        if not child.is_dir() or not child.name.startswith("_dl_"):
            continue
        try:
            if child.stat().st_mtime < cutoff:
                shutil.rmtree(child, ignore_errors=True)
                removed += 1
        except OSError:
            pass
    return removed


def recover_stale_tasks() -> int:
    """Помечает зависшие задачи (превысившие таймаут) как failed и чистит брошенные _dl_* папки."""
    now = timezone.now()
    recovered = 0
    for task in BackgroundTask.objects.filter(status=BackgroundTask.Status.RUNNING):
        started = task.started_at or task.created_at
        limit = timedelta(seconds=max(60, task.timeout_seconds or 600))
        if now - started > limit:
            task.status = BackgroundTask.Status.FAILED
            task.phase = "Превышен таймаут"
            task.error = f"Задача прервана по таймауту ({task.timeout_seconds} с)"
            task.finished_at = now
            task.save(update_fields=["status", "phase", "error", "finished_at"])
            recovered += 1
    cleanup_stale_download_dirs()
    return recovered


def claim_next_task() -> BackgroundTask | None:
    """Атомарно забирает следующую задачу из очереди (с SKIP LOCKED в PostgreSQL)."""
    with transaction.atomic():
        qs = BackgroundTask.objects.filter(status=BackgroundTask.Status.QUEUED).order_by("created_at", "id")
        if connection.vendor == "postgresql":
            qs = qs.select_for_update(skip_locked=True)
        task = qs.first()
        if not task:
            return None
        updated = BackgroundTask.objects.filter(
            pk=task.pk, status=BackgroundTask.Status.QUEUED
        ).update(
            status=BackgroundTask.Status.RUNNING,
            started_at=timezone.now(),
            phase="Запуск...",
        )
        if not updated:
            return None
        task.refresh_from_db()
        return task


def _run_transcribe_task(task: BackgroundTask) -> dict:
    meme_id = (task.payload or {}).get("meme_id")
    meme = Meme.objects.filter(pk=meme_id).first()
    if not meme:
        raise ValueError("Мем не найден")
    full = meme_abs_path(meme)
    if not full.is_file():
        raise FileNotFoundError("Медиафайл не найден на диске")
    task.update_progress(phase="Распознавание речи Whisper...", percent=25, current=meme.title)
    text = transcribe(full, timeout=task.timeout_seconds or settings.TASK_TIMEOUT_TRANSCRIBE_SEC)
    if text is None:
        raise RuntimeError("faster-whisper не установлен")
    meme.transcript = text
    meme.transcript_checked = True
    meme.save(update_fields=["transcript", "transcript_checked", "updated_at"])
    has_manual = bool(meme.get_manual_tag_names())
    auto = compute_auto_tags(
        meme.rel_path, meme.title, meme.duration, meme.kind,
        text, bool(meme.audio_rel_path), has_manual_tags=has_manual,
    )
    meme.sync_tags(auto_tags=auto)
    task.update_progress(phase="Готово", percent=100, current=meme.title)
    return {"meme_id": meme.id, "text": text}


def execute_task(task: BackgroundTask) -> BackgroundTask:
    """Выполняет уже взятую задачу (или переводит ее в running) и сохраняет результат/ошибку."""
    if task.status == BackgroundTask.Status.QUEUED:
        task.status = BackgroundTask.Status.RUNNING
        task.started_at = timezone.now()
        task.phase = "Запуск..."
        task.save(update_fields=["status", "started_at", "phase"])

    try:
        if task.task_type == BackgroundTask.TaskType.SCAN:
            result = scan_catalog(task=task)
        elif task.task_type == BackgroundTask.TaskType.DOWNLOAD_URL:
            result = run_download_task(task)
        elif task.task_type == BackgroundTask.TaskType.TRANSCRIBE:
            result = _run_transcribe_task(task)
        elif task.task_type == BackgroundTask.TaskType.PROCESS_UPLOAD:
            result = run_process_upload_task(task)
        else:
            raise ValueError(f"Неизвестный тип задачи: {task.task_type}")

        task.refresh_from_db()
        task.status = BackgroundTask.Status.DONE
        task.phase = "Готово"
        task.percent = 100
        task.result = result or {}
        task.error = ""
        task.finished_at = timezone.now()
        task.save(update_fields=["status", "phase", "percent", "result", "error", "finished_at"])
    except Exception as exc:
        logger.exception("BackgroundTask #%s failed", task.pk)
        task.refresh_from_db()
        task.append_log(f"[error] {exc}")
        task.status = BackgroundTask.Status.FAILED
        task.phase = "Ошибка"
        task.error = str(exc)
        task.finished_at = timezone.now()
        task.save(update_fields=["status", "phase", "error", "finished_at"])
    return task


def run_worker_once() -> BackgroundTask | None:
    recover_stale_tasks()
    task = claim_next_task()
    if not task:
        return None
    return execute_task(task)


def worker_loop(poll_interval: float = 0.8, stop_event: threading.Event | None = None):
    ev = stop_event or _WORKER_STOP
    while not ev.is_set():
        try:
            close_old_connections()
            task = run_worker_once()
            if task is None:
                ev.wait(poll_interval)
        except Exception:
            logger.exception("Ошибка цикла воркера")
            ev.wait(2.0)
        finally:
            close_old_connections()


def ensure_local_worker_started():
    global _WORKER_THREAD
    with _WORKER_LOCK:
        if _WORKER_THREAD and _WORKER_THREAD.is_alive():
            return
        _WORKER_STOP.clear()
        _WORKER_THREAD = threading.Thread(
            target=worker_loop,
            kwargs={"poll_interval": 0.6, "stop_event": _WORKER_STOP},
            name="memes-bg-worker",
            daemon=True,
        )
        _WORKER_THREAD.start()
