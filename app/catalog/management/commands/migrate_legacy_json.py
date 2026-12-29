"""Миграция существующих JSON-данных (_catalog/cache.json, tags.json, dupes_ignore.json) в БД без потери данных."""
import json
import os
from datetime import date
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from catalog.models import Folder, IgnoredDupePair, Meme
from catalog.services.media import (
    ALLOWED_MEDIA_EXT,
    AUDIO_EXT,
    VIDEO_EXT,
    compute_auto_tags,
    compute_orientation,
    list_disk_folders,
    thumb_dhash,
)


def _load_json(path: Path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def _parse_date(val) -> date:
    if isinstance(val, str) and val:
        try:
            return date.fromisoformat(val[:10])
        except ValueError:
            pass
    return date.today()


def import_legacy_json(legacy_dir: Path | None = None, media_root: Path | None = None, stdout=None) -> dict:
    """Импортирует папки, мемы, теги, расшифровки Whisper, ссылки source и игнор дубликатов."""
    src_dir = Path(legacy_dir or settings.MEMES_LEGACY_DIR).resolve()
    root_dir = Path(media_root or settings.MEMES_MEDIA_ROOT).resolve()

    cache = _load_json(src_dir / "cache.json", {})
    tags_db = _load_json(src_dir / "tags.json", {})
    dupes_ignore = _load_json(src_dir / "dupes_ignore.json", [])

    def log(msg: str):
        if stdout is not None:
            stdout.write(msg)

    created_folders = 0
    created_memes = 0
    updated_memes = 0
    imported_dupes = 0

    with transaction.atomic():
        # 1) Создаем папки с диска и из JSON
        folder_names = set(list_disk_folders(root_dir))
        all_rels = sorted(set(cache.keys()) | set(tags_db.keys()))
        for rel in all_rels:
            if "/" in rel:
                folder_names.add(rel.split("/")[0])

        folder_map: dict[str, Folder] = {}
        for fname in sorted(folder_names):
            existed = Folder.objects.filter(name=fname).exists()
            folder_map[fname] = Folder.get_or_create_by_name(fname)
            if not existed:
                created_folders += 1

        # 2) Собираем все медиа и находим парные аудиодорожки к видео
        files = []
        for rel in all_rels:
            ext = os.path.splitext(rel)[1].lower()
            if ext in ALLOWED_MEDIA_EXT:
                files.append((rel, ext))

        by_stem: dict[str, list[tuple[str, str]]] = {}
        for rel, ext in files:
            by_stem.setdefault(os.path.splitext(rel)[0].lower(), []).append((rel, ext))

        rel_to_meme: dict[str, Meme] = {}
        for rel, ext in files:
            kind = Meme.Kind.VIDEO if ext in VIDEO_EXT else Meme.Kind.AUDIO
            siblings = by_stem[os.path.splitext(rel)[0].lower()]
            if kind == Meme.Kind.AUDIO and any(e in VIDEO_EXT for _, e in siblings):
                continue  # прикрепим как audio_rel_path к видео

            folder_name = rel.split("/")[0] if "/" in rel else "Без папки"
            folder = folder_map.get(folder_name) or Folder.get_or_create_by_name(folder_name)
            folder_map[folder_name] = folder

            title = os.path.splitext(os.path.basename(rel))[0]
            info = cache.get(rel, {})
            trec = tags_db.get(rel, {})

            audio_siblings = [r for r, e in siblings if e in AUDIO_EXT and kind == Meme.Kind.VIDEO]
            audio_rel = audio_siblings[0] if audio_siblings else ""

            dur = info.get("dur")
            w = info.get("w")
            h = info.get("h")
            thumb = info.get("thumb") or ""
            dhash = info.get("dhash") or (thumb_dhash(thumb) if thumb else "")
            transcript = trec.get("text", "") if isinstance(trec.get("text"), str) else ""
            transcript_checked = "text" in trec

            defaults = {
                "folder": folder,
                "title": title,
                "kind": kind,
                "ext": ext,
                "size": info.get("size") or trec.get("size") or 0,
                "mtime": info.get("mtime") or 0,
                "duration": dur,
                "width": w,
                "height": h,
                "orientation": compute_orientation(w, h, kind),
                "thumb": thumb,
                "dhash": dhash,
                "audio_rel_path": audio_rel,
                "transcript": transcript,
                "transcript_checked": transcript_checked,
                "source_url": trec.get("source") or "",
                "added_at": _parse_date(trec.get("added")),
                "status": Meme.Status.APPROVED,
                "is_in_uploads": False,
            }

            meme, created = Meme.objects.update_or_create(rel_path=rel, defaults=defaults)
            if created:
                created_memes += 1
            else:
                updated_memes += 1

            manual_tags = trec.get("tags") or []
            auto_tags = compute_auto_tags(
                rel_path=rel,
                title=title,
                duration=dur,
                kind=kind,
                text=transcript,
                has_audio_track=bool(audio_rel),
                folder_name=folder.name,
            )
            meme.sync_tags(manual_tags=manual_tags, auto_tags=auto_tags)
            rel_to_meme[rel] = meme

        # 3) Переносим игнорируемые пары дубликатов
        if isinstance(dupes_ignore, list):
            for pair in dupes_ignore:
                if not isinstance(pair, list) or len(pair) != 2:
                    continue
                m_a = rel_to_meme.get(str(pair[0])) or Meme.objects.filter(rel_path=str(pair[0])).first()
                m_b = rel_to_meme.get(str(pair[1])) or Meme.objects.filter(rel_path=str(pair[1])).first()
                if m_a and m_b and m_a.pk != m_b.pk:
                    lo, hi = sorted((m_a.pk, m_b.pk))
                    _, was_created = IgnoredDupePair.objects.get_or_create(meme_a_id=lo, meme_b_id=hi)
                    if was_created:
                        imported_dupes += 1

    summary = {
        "folders_created": created_folders,
        "memes_created": created_memes,
        "memes_updated": updated_memes,
        "ignored_dupes_imported": imported_dupes,
    }
    log(
        f"Миграция завершена: папок +{created_folders}, мемов создано {created_memes}, "
        f"обновлено {updated_memes}, игнор дубликатов +{imported_dupes}."
    )
    return summary


class Command(BaseCommand):
    help = "Мигрирует данные из старых JSON (_catalog/cache.json, tags.json, dupes_ignore.json) в БД."

    def add_arguments(self, parser):
        parser.add_argument(
            "--legacy-dir",
            default="",
            help="Путь к папке с cache.json, tags.json, dupes_ignore.json (по умолчанию _catalog)",
        )

    def handle(self, *args, **options):
        legacy_dir = Path(options["legacy_dir"]) if options.get("legacy_dir") else None
        import_legacy_json(legacy_dir=legacy_dir, stdout=self.stdout)
