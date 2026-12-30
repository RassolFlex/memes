"""Инкрементальное сканирование помесячного хранилища (media/YYYY/MM/) и синхронизация с БД."""
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from django.conf import settings
from django.db import transaction

from catalog.models import BackgroundTask, Meme, TagGroup, slugify_ru
from catalog.services.media import (
    AUDIO_EXT,
    VIDEO_EXT,
    cleanup_orphan_thumb,
    compute_auto_tags,
    compute_orientation,
    make_thumb,
    parse_date_from_rel_path,
    probe,
    thumb_dhash,
    thumb_filename_for,
    transcribe,
    walk_media,
)


def scan_catalog(task: BackgroundTask | None = None, log=None, run_whisper: bool = True,
                 force_wipe: bool = False) -> dict:
    """
    Сканирует MEMES_MEDIA_ROOT (media/YYYY/MM/...) и синхронизирует мемы с БД:
    - новые и изменившиеся файлы (по size/mtime) прогоняются через ffmpeg + thumb + dHash
    - переименованные/перенесенные файлы сохраняют свои теги, текст речи, дату и source_url
    - защищает БД от случайного массового удаления при недоступном/пустом каталоге media/
    - удаленные с диска файлы убираются из БД (не трогая pending/rejected загрузки в _uploads!)
    - для файлов без transcript_checked запускается Whisper (если установлен)
    """
    media_root = Path(settings.MEMES_MEDIA_ROOT).resolve()
    thumbs_root = Path(settings.MEMES_THUMBS_ROOT).resolve()
    media_root.mkdir(parents=True, exist_ok=True)
    thumbs_root.mkdir(parents=True, exist_ok=True)
    TagGroup.ensure_defaults()

    def _log(msg: str):
        if log:
            log(msg)
        if task:
            task.append_log(msg)

    def _prog(phase: str, done: int = 0, total: int = 0, current: str = ""):
        if task:
            task.update_progress(phase=phase, done=done, total=total, current=current)

    _prog("Сканирование хранилища", 0, 0, "")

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
        for m in Meme.objects.filter(is_in_uploads=False)
    }

    # Предохранитель от случайного обнуления базы при отвалившемся диске/пустом worktree
    existing_count = len(existing_by_rel)
    if not force_wipe and existing_count >= 10:
        missing_count = sum(1 for rel in existing_by_rel if rel not in present_rels)
        if len(present_rels) == 0:
            raise RuntimeError(
                f"Сканирование остановлено: в {media_root} не найдено ни одного медиафайла, "
                f"хотя в БД числится {existing_count} мемов. Проверь путь MEMES_MEDIA_ROOT "
                f"или запусти scan_memes --force, если очистка намеренная."
            )
        if existing_count >= 20 and missing_count > existing_count * 0.5 and len(present_rels) < existing_count * 0.5:
            raise RuntimeError(
                f"Сканирование остановлено: пропало {missing_count} из {existing_count} файлов (>50%). "
                f"Проверь доступность диска {media_root} или запусти scan_memes --force."
            )

    # Определяем, какие файлы нужно просканировать через ffmpeg
    stats: dict[str, os.stat_result] = {}
    valid_primary: list[tuple[str, str, str, str]] = []
    todo: list[tuple[str, str, str]] = []
    for item in primary_files:
        rel, ext, kind, audio_rel = item
        full = media_root / rel
        try:
            st = full.stat()
        except OSError as exc:
            _log(f"  пропуск (нет доступа): {rel} ({exc})")
            continue
        stats[rel] = st
        valid_primary.append(item)
        cur = existing_by_rel.get(rel)
        if not cur or cur.size != st.st_size or cur.mtime != int(st.st_mtime):
            todo.append((rel, ext, kind))
    primary_files = valid_primary
    present_rels = {rel for rel, _, _, _ in primary_files}

    probed: dict[str, dict] = {}

    def _work(item):
        rel, ext, kind = item
        full = media_root / rel
        st = stats[rel]
        try:
            info = probe(full)
        except Exception as exc:
            return rel, {"size": st.st_size, "mtime": int(st.st_mtime), "_error": str(exc)}
        info["size"] = st.st_size
        info["mtime"] = int(st.st_mtime)
        if kind == Meme.Kind.VIDEO:
            th = thumb_filename_for(rel, st.st_size)
            try:
                if make_thumb(full, info.get("dur"), thumbs_root / th):
                    info["thumb"] = th
                    info["dhash"] = thumb_dhash(th)
            except Exception as exc:
                info["_thumb_error"] = str(exc)
        return rel, info

    if todo:
        _log(f"Новых или измененных файлов: {len(todo)}, делаю превью...")
        _prog("Превью и метаданные", 0, len(todo), "")
        with ThreadPoolExecutor(max_workers=4) as ex:
            for idx, (rel, info) in enumerate(ex.map(_work, todo), 1):
                if info.get("_error"):
                    _log(f"  ошибка анализа {rel}: {info.pop('_error')}")
                if info.get("_thumb_error"):
                    _log(f"  ошибка превью {rel}: {info.pop('_thumb_error')}")
                probed[rel] = info
                _prog("Превью и метаданные", idx, len(todo), os.path.basename(rel))
                if idx % 20 == 0 or idx == len(todo):
                    _log(f"  {idx}/{len(todo)}")

    # Переносим метаданные за переименованными/перенесенными файлами (orphans)
    orphans = {rel: m for rel, m in existing_by_rel.items() if rel not in present_rels}
    new_rels = [rel for rel, _, _, _ in primary_files if rel not in existing_by_rel]
    rel_to_item = {rel: (ext, kind, audio_rel) for rel, ext, kind, audio_rel in primary_files}

    added_count = 0
    moved_count = 0
    removed_count = 0
    today = date.today()

    with transaction.atomic():
        matched_new: set[str] = set()
        for rel in new_rels:
            st = stats[rel]
            _, kind, _ = rel_to_item[rel]
            base = os.path.basename(rel)
            match_rel = None
            # 1) Точное совпадение имени + размера + типа
            for orel, om in orphans.items():
                if om.kind == kind and os.path.basename(orel) == base and om.size == st.st_size:
                    match_rel = orel
                    break
            # 2) Уникальное совпадение по имени и типу
            if not match_rel:
                same_base = [orel for orel, om in orphans.items() if om.kind == kind and os.path.basename(orel) == base]
                if len(same_base) == 1:
                    match_rel = same_base[0]
            # 3) Уникальное совпадение по размеру и типу (переименованный файл)
            if not match_rel and st.st_size > 0:
                same_size = [orel for orel, om in orphans.items() if om.kind == kind and om.size == st.st_size]
                if len(same_size) == 1:
                    match_rel = same_size[0]
            if match_rel:
                meme = orphans.pop(match_rel)
                ext, kind, audio_rel = rel_to_item[rel]
                info = probed.get(rel, {})
                old_thumb = meme.thumb

                meme.rel_path = rel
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
                has_manual = bool(meme.get_manual_tag_names())
                auto = compute_auto_tags(
                    rel, meme.title, meme.duration, kind, meme.transcript,
                    bool(audio_rel), has_manual_tags=has_manual,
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
                    added_at=parse_date_from_rel_path(rel) or today,
                    status=Meme.Status.APPROVED,
                )
                auto = compute_auto_tags(
                    rel, title, dur, kind, "", bool(audio_rel), has_manual_tags=False
                )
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
                    has_manual = bool(meme.get_manual_tag_names())
                    auto = compute_auto_tags(
                        rel, meme.title, meme.duration, kind, meme.transcript,
                        bool(audio_rel), has_manual_tags=has_manual,
                    )
                    meme.sync_tags(auto_tags=auto)

    # Распознавание речи Whisper для непроверенных файлов
    transcribed_count = 0
    if run_whisper:
        need = list(
            Meme.objects.filter(is_in_uploads=False, transcript_checked=False)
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
                    continue
                if text is None:
                    _log("  faster-whisper не установлен, пропускаю распознавание речи")
                    break
                meme.transcript = text
                meme.transcript_checked = True
                meme.save(update_fields=["transcript", "transcript_checked", "updated_at"])
                has_manual = bool(meme.get_manual_tag_names())
                auto = compute_auto_tags(
                    meme.rel_path, meme.title, meme.duration, meme.kind,
                    text, bool(meme.audio_rel_path), has_manual_tags=has_manual,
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
