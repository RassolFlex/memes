"""Инкрементальное сканирование медиа-папок и синхронизация с БД."""
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from django.conf import settings
from django.db import transaction

from catalog.models import BackgroundTask, Folder, Meme, slugify_ru
from catalog.services.media import (
    AUDIO_EXT,
    VIDEO_EXT,
    cleanup_orphan_thumb,
    compute_auto_tags,
    compute_orientation,
    list_disk_folders,
    make_thumb,
    probe,
    thumb_dhash,
    thumb_filename_for,
    transcribe,
    walk_media,
)


def scan_catalog(task: BackgroundTask | None = None, log=None, run_whisper: bool = True) -> dict:
    """
    Сканирует MEMES_MEDIA_ROOT и синхронизирует папки/мемы с БД:
    - новые и изменившиеся файлы (по size/mtime) прогоняются через ffmpeg + thumb + dHash
    - переименованные/перенесенные файлы сохраняют свои теги, текст речи, дату и source_url
    - удаленные с диска файлы убираются из БД (не трогая pending/rejected загрузки в _uploads!)
    - для файлов без transcript_checked запускается Whisper (если установлен)
    """
    media_root = Path(settings.MEMES_MEDIA_ROOT).resolve()
    thumbs_root = Path(settings.MEMES_THUMBS_ROOT).resolve()
    thumbs_root.mkdir(parents=True, exist_ok=True)

    def _log(msg: str):
        if log:
            log(msg)
        if task:
            task.append_log(msg)

    def _prog(phase: str, done: int = 0, total: int = 0, current: str = ""):
        if task:
            task.update_progress(phase=phase, done=done, total=total, current=current)

    _prog("Сканирование папок", 0, 0, "")

    # 1) Синхронизируем папки с диска
    disk_folders = list_disk_folders(media_root)
    folder_map: dict[str, Folder] = {}
    for fname in disk_folders:
        folder_map[fname] = Folder.get_or_create_by_name(fname)

    raw_files = list(walk_media(media_root))
    by_stem: dict[str, list[tuple[str, str]]] = {}
    for rel, ext in raw_files:
        by_stem.setdefault(os.path.splitext(rel)[0].lower(), []).append((rel, ext))

    # Отфильтровываем парные аудиодорожки к видео (они хранятся в audio_rel_path видео)
    primary_files: list[tuple[str, str, str, str]] = []  # (rel, ext, kind, audio_rel)
    for rel, ext in raw_files:
        kind = Meme.Kind.VIDEO if ext in VIDEO_EXT else Meme.Kind.AUDIO
        siblings = by_stem[os.path.splitext(rel)[0].lower()]
        if kind == Meme.Kind.AUDIO and any(e in VIDEO_EXT for _, e in siblings):
            continue
        audio_siblings = [r for r, e in siblings if e in AUDIO_EXT and kind == Meme.Kind.VIDEO]
        primary_files.append((rel, ext, kind, audio_siblings[0] if audio_siblings else ""))

    present_rels = {rel for rel, _, _, _ in primary_files}
    existing_by_rel = {
        m.rel_path: m
        for m in Meme.objects.filter(is_in_uploads=False).select_related("folder")
    }

    # 2) Определяем, какие файлы нужно просканировать через ffmpeg
    stats: dict[str, os.stat_result] = {}
    todo: list[tuple[str, str, str]] = []
    for rel, ext, kind, _ in primary_files:
        full = media_root / rel
        st = full.stat()
        stats[rel] = st
        cur = existing_by_rel.get(rel)
        if not cur or cur.size != st.st_size or cur.mtime != int(st.st_mtime):
            todo.append((rel, ext, kind))

    probed: dict[str, dict] = {}

    def _work(item):
        rel, ext, kind = item
        full = media_root / rel
        st = stats[rel]
        info = probe(full)
        info["size"] = st.st_size
        info["mtime"] = int(st.st_mtime)
        if kind == Meme.Kind.VIDEO:
            th = thumb_filename_for(rel, st.st_size)
            if make_thumb(full, info.get("dur"), thumbs_root / th):
                info["thumb"] = th
                info["dhash"] = thumb_dhash(th)
        return rel, info

    if todo:
        _log(f"Новых или измененных файлов: {len(todo)}, делаю превью...")
        _prog("Превью и метаданные", 0, len(todo), "")
        with ThreadPoolExecutor(max_workers=4) as ex:
            for idx, (rel, info) in enumerate(ex.map(_work, todo), 1):
                probed[rel] = info
                _prog("Превью и метаданные", idx, len(todo), os.path.basename(rel))
                if idx % 20 == 0 or idx == len(todo):
                    _log(f"  {idx}/{len(todo)}")

    # 3) Переносим метаданные за переименованными/перенесенными файлами (orphans)
    orphans = {rel: m for rel, m in existing_by_rel.items() if rel not in present_rels}
    new_rels = [rel for rel, _, _, _ in primary_files if rel not in existing_by_rel]
    rel_to_item = {rel: (ext, kind, audio_rel) for rel, ext, kind, audio_rel in primary_files}

    added_count = 0
    moved_count = 0
    removed_count = 0
    today = date.today()

    with transaction.atomic():
        # Сначала пытаемся сопоставить новые пути с исчезнувшими (rename / move)
        matched_new: set[str] = set()
        for rel in new_rels:
            st = stats[rel]
            base = os.path.basename(rel)
            match_rel = None
            for orel in list(orphans.keys()):
                if os.path.basename(orel) == base:
                    match_rel = orel
                    break
            if not match_rel:
                same_size = [orel for orel, om in orphans.items() if om.size == st.st_size and st.st_size > 0]
                if len(same_size) == 1:
                    match_rel = same_size[0]
            if match_rel:
                meme = orphans.pop(match_rel)
                ext, kind, audio_rel = rel_to_item[rel]
                folder_name = rel.split("/")[0] if "/" in rel else "Без папки"
                folder = folder_map.get(folder_name) or Folder.get_or_create_by_name(folder_name)
                folder_map[folder_name] = folder
                info = probed.get(rel, {})
                old_thumb = meme.thumb

                meme.rel_path = rel
                meme.folder = folder
                meme.title = os.path.splitext(os.path.basename(rel))[0]
                meme.slug = slugify_ru(meme.title, fallback="meme", max_length=180)
                meme.ext = ext
                meme.kind = kind
                meme.audio_rel_path = audio_rel
                meme.size = st.st_size
                meme.mtime = int(st.st_mtime)
                if info:
                    meme.duration = info.get("dur", meme.duration)
                    meme.width = info.get("w", meme.width)
                    meme.height = info.get("h", meme.height)
                    meme.orientation = compute_orientation(meme.width, meme.height, kind)
                    if info.get("thumb"):
                        meme.thumb = info["thumb"]
                    if info.get("dhash"):
                        meme.dhash = info["dhash"]
                meme.save()
                if old_thumb and old_thumb != meme.thumb:
                    cleanup_orphan_thumb(old_thumb, exclude_meme_id=meme.pk)
                auto = compute_auto_tags(
                    rel, meme.title, meme.duration, kind, meme.transcript, bool(audio_rel), folder.name
                )
                meme.sync_tags(auto_tags=auto)
                existing_by_rel[rel] = meme
                matched_new.add(rel)
                moved_count += 1

        # Удаляем действительно исчезнувшие файлы из БД
        for orel, om in orphans.items():
            old_thumb = om.thumb
            om.delete()
            if old_thumb:
                cleanup_orphan_thumb(old_thumb)
            removed_count += 1

        # Создаем оставшиеся новые файлы и обновляем изменившиеся существующие
        for rel, ext, kind, audio_rel in primary_files:
            if rel in matched_new:
                continue
            folder_name = rel.split("/")[0] if "/" in rel else "Без папки"
            folder = folder_map.get(folder_name) or Folder.get_or_create_by_name(folder_name)
            folder_map[folder_name] = folder
            title = os.path.splitext(os.path.basename(rel))[0]
            st = stats[rel]
            info = probed.get(rel)

            if rel not in existing_by_rel:
                info = info or {}
                w = info.get("w")
                h = info.get("h")
                dur = info.get("dur")
                meme = Meme.objects.create(
                    rel_path=rel,
                    is_in_uploads=False,
                    folder=folder,
                    title=title,
                    kind=kind,
                    ext=ext,
                    size=st.st_size,
                    mtime=int(st.st_mtime),
                    duration=dur,
                    width=w,
                    height=h,
                    orientation=compute_orientation(w, h, kind),
                    thumb=info.get("thumb") or "",
                    dhash=info.get("dhash") or "",
                    audio_rel_path=audio_rel,
                    added_at=today,
                    status=Meme.Status.APPROVED,
                )
                auto = compute_auto_tags(rel, title, dur, kind, "", bool(audio_rel), folder.name)
                meme.sync_tags(manual_tags=[], auto_tags=auto)
                existing_by_rel[rel] = meme
                added_count += 1
            else:
                meme = existing_by_rel[rel]
                changed = False
                if meme.audio_rel_path != audio_rel:
                    meme.audio_rel_path = audio_rel
                    changed = True
                if info:
                    old_thumb = meme.thumb
                    meme.size = st.st_size
                    meme.mtime = int(st.st_mtime)
                    meme.duration = info.get("dur", meme.duration)
                    meme.width = info.get("w", meme.width)
                    meme.height = info.get("h", meme.height)
                    meme.orientation = compute_orientation(meme.width, meme.height, kind)
                    if info.get("thumb"):
                        meme.thumb = info["thumb"]
                    if info.get("dhash"):
                        meme.dhash = info["dhash"]
                    changed = True
                    if old_thumb and old_thumb != meme.thumb:
                        cleanup_orphan_thumb(old_thumb, exclude_meme_id=meme.pk)
                if changed:
                    meme.save()
                    auto = compute_auto_tags(
                        rel, meme.title, meme.duration, kind, meme.transcript, bool(audio_rel), folder.name
                    )
                    meme.sync_tags(auto_tags=auto)

    # 4) Распознавание речи Whisper для непроверенных файлов
    transcribed_count = 0
    if run_whisper:
        need = list(
            Meme.objects.filter(is_in_uploads=False, transcript_checked=False)
            .select_related("folder")
            .order_by("rel_path")
        )
        if need:
            _log(f"Распознаю речь в {len(need)} файлах...")
            _prog("Распознавание речи", 0, len(need), "")
            for idx, meme in enumerate(need, 1):
                _prog("Распознавание речи", idx - 1, len(need), os.path.basename(meme.rel_path))
                full = media_root / meme.rel_path
                if not full.is_file():
                    continue
                try:
                    text = transcribe(full, timeout=settings.TASK_TIMEOUT_TRANSCRIBE_SEC)
                except Exception as exc:
                    _log(f"  не вышло: {meme.rel_path} ({exc})")
                    text = None
                if text is None:
                    _log("  faster-whisper не установлен, пропускаю распознавание речи")
                    break
                meme.transcript = text
                meme.transcript_checked = True
                meme.save(update_fields=["transcript", "transcript_checked", "updated_at"])
                auto = compute_auto_tags(
                    meme.rel_path, meme.title, meme.duration, meme.kind,
                    text, bool(meme.audio_rel_path), meme.folder.name,
                )
                meme.sync_tags(auto_tags=auto)
                transcribed_count += 1
                _prog("Распознавание речи", idx, len(need), os.path.basename(meme.rel_path))
                _log(f"  {idx}/{len(need)} {os.path.basename(meme.rel_path)}: {text[:60] or '(без речи)'}")

    total_approved = Meme.objects.filter(status=Meme.Status.APPROVED).count()
    _prog("Готово", 1, 1, "")
    _log(
        f"Готово: всего {total_approved} мемов "
        f"(+{added_count} новых, ~{moved_count} перенесено, -{removed_count} удалено, речь: {transcribed_count})"
    )
    return {
        "total": total_approved,
        "added": added_count,
        "moved": moved_count,
        "removed": removed_count,
        "transcribed": transcribed_count,
    }
