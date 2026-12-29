"""Переносит медиафайлы из старых папок-категорий в помесячное хранилище media/YYYY/MM/."""
import os
import re
import shutil
from datetime import date
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from catalog.models import Meme
from catalog.services.local_pg import ensure_local_postgres_running
from catalog.services.media import SKIP_DIRS, allocate_monthly_path, safe_join

MONTHLY_REL_RE = re.compile(r"^\d{4}/\d{2}/")


class Command(BaseCommand):
    help = "Переносит медиафайлы из старых папок в корне проекта в media/YYYY/MM/ по дате added_at и обновляет rel_path в БД."

    def add_arguments(self, parser):
        parser.add_argument(
            "--source-root",
            default="",
            help="Корневая папка, где лежали старые папки-категории (по умолчанию BASE_DIR).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Только показать план переноса без изменения файлов и БД.",
        )
        parser.add_argument(
            "--keep-empty-dirs",
            action="store_true",
            help="Не удалять опустевшие старые папки после переноса.",
        )

    def handle(self, *args, **options):
        ensure_local_postgres_running()
        source_root = Path(options["source_root"] or settings.BASE_DIR).resolve()
        media_root = Path(settings.MEMES_MEDIA_ROOT).resolve()
        dry_run = bool(options["dry_run"])
        keep_empty = bool(options["keep_empty_dirs"])

        if not dry_run:
            media_root.mkdir(parents=True, exist_ok=True)

        memes = list(Meme.objects.filter(is_in_uploads=False).order_by("added_at", "id"))
        moved = 0
        skipped = 0
        missing = 0
        moved_audio = 0
        touched_old_dirs: set[Path] = set()

        for meme in memes:
            rel = (meme.rel_path or "").replace("\\", "/").lstrip("/")
            if MONTHLY_REL_RE.match(rel) and (media_root / rel).is_file():
                skipped += 1
                continue

            # Ищем исходный файл сначала в source_root, затем в media_root
            src_candidates = [source_root / rel, media_root / rel]
            src_file = next((p for p in src_candidates if p.is_file()), None)
            if not src_file:
                self.stderr.write(self.style.WARNING(f"[missing] #{meme.id} {rel}"))
                missing += 1
                continue

            dt = meme.added_at or date.today()
            ext = meme.ext or src_file.suffix.lower()
            stem = src_file.stem

            if dry_run:
                target_preview = f"{dt.year:04d}/{dt.month:02d}/{stem}{ext}"
                self.stdout.write(f"[plan] {rel} -> media/{target_preview}")
                moved += 1
                continue

            dst_file, new_rel = allocate_monthly_path(media_root, stem, ext, dt=dt)
            old_parent = src_file.parent
            shutil.move(str(src_file), str(dst_file))
            touched_old_dirs.add(old_parent)

            # Если есть парная аудиодорожка - переносим рядом с видео с тем же stem
            new_audio_rel = meme.audio_rel_path
            if meme.audio_rel_path:
                a_rel = meme.audio_rel_path.replace("\\", "/").lstrip("/")
                a_src = next((p for p in (source_root / a_rel, media_root / a_rel) if p.is_file()), None)
                if a_src:
                    a_dst = dst_file.with_suffix(a_src.suffix.lower())
                    if a_dst.exists():
                        a_dst, new_audio_rel = allocate_monthly_path(
                            media_root, dst_file.stem, a_src.suffix.lower(), dt=dt
                        )
                    else:
                        new_audio_rel = a_dst.relative_to(media_root).as_posix()
                    shutil.move(str(a_src), str(a_dst))
                    touched_old_dirs.add(a_src.parent)
                    moved_audio += 1

            st = dst_file.stat()
            Meme.objects.filter(pk=meme.pk).update(
                rel_path=new_rel,
                audio_rel_path=new_audio_rel,
                size=st.st_size,
                mtime=int(st.st_mtime),
            )
            moved += 1

        removed_dirs = []
        if not dry_run and not keep_empty:
            for d in sorted(touched_old_dirs, key=lambda p: len(p.parts), reverse=True):
                if d == source_root or d == media_root:
                    continue
                if d.name in SKIP_DIRS or d.name.startswith(".") or d.name.startswith("_"):
                    continue
                try:
                    d.relative_to(source_root)
                except ValueError:
                    continue
                if d.is_dir() and not any(d.iterdir()):
                    d.rmdir()
                    removed_dirs.append(d.name)

        self.stdout.write(
            self.style.SUCCESS(
                f"Готово ({'DRY RUN' if dry_run else 'APPLIED'}): "
                f"перенесено мемов: {moved}, парных аудио: {moved_audio}, "
                f"уже на месте: {skipped}, не найдено: {missing}, "
                f"удалено пустых старых папок: {len(removed_dirs)}"
            )
        )
        if removed_dirs:
            self.stdout.write("Удалены пустые папки: " + ", ".join(sorted(removed_dirs)))
