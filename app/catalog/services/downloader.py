"""Скачивание мема по URL через yt-dlp с отрезком, лимитами, SSRF-защитой и живым логом."""
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import date
from pathlib import Path

from django.conf import settings

from catalog.models import INBOX_FOLDER_NAME, BackgroundTask, Folder, Meme
from catalog.services.media import (
    ALLOWED_MEDIA_EXT,
    NOWIN,
    VIDEO_EXT,
    compute_auto_tags,
    compute_orientation,
    find_ffmpeg,
    find_node,
    find_ytdlp,
    make_thumb,
    probe,
    safe_join,
    sanitize_filename,
    thumb_dhash,
    thumb_filename_for,
    transcribe_info,
    validate_public_url,
)


def parse_timecode(s: str | None) -> float | None:
    s = (s or "").strip().replace(",", ".")
    if not s:
        return None
    parts = s.split(":")
    try:
        nums = [float(x) for x in parts]
    except ValueError as exc:
        raise ValueError(f"Неверный таймкод: {s}") from exc
    if len(nums) == 1:
        sec = nums[0]
    elif len(nums) == 2:
        sec = nums[0] * 60 + nums[1]
    elif len(nums) == 3:
        sec = nums[0] * 3600 + nums[1] * 60 + nums[2]
    else:
        raise ValueError(f"Неверный таймкод: {s}")
    if sec < 0:
        raise ValueError(f"Отрицательный таймкод: {s}")
    return sec


def validate_download_payload(url: str, folder: str, name: str = "", start: str = "", end: str = "",
                              audio_only: bool = False) -> dict:
    if not find_ytdlp():
        raise RuntimeError("yt-dlp не найден на сервере")
    clean_url = validate_public_url(url)
    clean_folder = (folder or "").strip() or INBOX_FOLDER_NAME
    if re.search(r'[<>:"/\\|?*]', clean_folder):
        raise ValueError("Недопустимые символы в имени папки")
    safe_join(settings.MEMES_MEDIA_ROOT, f"{clean_folder}/test.mp4")

    t_start = parse_timecode(start)
    t_end = parse_timecode(end)
    if t_start is not None and t_end is not None and (t_end - t_start) < 1.0:
        raise ValueError("Минимальная длина отрезка - 1 секунда")

    return {
        "url": clean_url,
        "folder": clean_folder,
        "name": (name or "").strip(),
        "start": t_start,
        "end": t_end,
        "audio_only": bool(audio_only),
    }


def run_download_task(task: BackgroundTask) -> dict:
    payload = task.payload or {}
    ytdlp = find_ytdlp()
    if not ytdlp:
        raise RuntimeError("yt-dlp не найден на сервере")

    ffmpeg = find_ffmpeg()
    node = find_node()
    url = payload["url"]
    folder_name = payload["folder"]
    custom_name = payload.get("name", "")
    t_start = payload.get("start")
    t_end = payload.get("end")
    audio_only = bool(payload.get("audio_only", False))
    timeout_sec = int(task.timeout_seconds or settings.TASK_TIMEOUT_DOWNLOAD_SEC)

    media_root = Path(settings.MEMES_MEDIA_ROOT).resolve()
    thumbs_root = Path(settings.MEMES_THUMBS_ROOT).resolve()
    thumbs_root.mkdir(parents=True, exist_ok=True)
    tmp_parent = Path(settings.MEMES_UPLOADS_ROOT).resolve()
    tmp_parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix="_dl_", dir=str(tmp_parent)))

    try:
        cmd = list(ytdlp) + [
            "--no-playlist",
            "--newline",
            "--progress",
            "--windows-filenames",
            "--max-filesize", f"{settings.MAX_DOWNLOAD_FILESIZE_MB}M",
            "-o", str(tmp_dir / "%(title).100s.%(ext)s"),
        ]
        if ffmpeg:
            cmd += ["--ffmpeg-location", ffmpeg]
        if node:
            cmd += ["--js-runtimes", f"node:{node}"]
        if audio_only:
            cmd += ["-x", "--audio-format", "mp3", "--audio-quality", "0"]
        else:
            cmd += [
                "-f",
                "bv*[height<=1080][vcodec^=avc]+ba[ext=m4a]/bv*[height<=1080][ext=mp4]+ba[ext=m4a]"
                "/b[height<=1080][ext=mp4]/bv*[height<=1080]+ba/b[height<=1080]/b",
                "--merge-output-format", "mp4",
            ]
        if t_start is not None or t_end is not None:
            s_str = f"{t_start:.2f}" if t_start is not None else "0"
            e_str = f"{t_end:.2f}" if t_end is not None else "inf"
            cmd += ["--download-sections", f"*{s_str}-{e_str}", "--force-keyframes-at-cuts"]
        cmd.append(url)

        task.append_log(f"[init] yt-dlp: {' '.join(ytdlp)}")
        task.append_log(f"[init] папка: {folder_name} | режим: {'только звук (mp3)' if audio_only else 'видео (mp4)'}")
        if t_start is not None or t_end is not None:
            end_lbl = f"{t_end:.2f}s" if t_end is not None else "конец"
            task.append_log(f"[init] отрезок: {t_start if t_start is not None else 0:.2f}s - {end_lbl}")
        task.append_log(f"[init] URL: {url}")

        task.update_progress(phase="Скачивание...", percent=5, current=url)
        started = time.monotonic()
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=NOWIN,
        )
        last_lines: list[str] = []
        pct_re = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%")
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            if time.monotonic() - started > timeout_sec:
                proc.kill()
                raise TimeoutError(f"Превышен таймаут скачивания ({timeout_sec} сек)")
            line = raw_line.strip()
            if not line:
                continue
            task.append_log(line)
            last_lines.append(line)
            if len(last_lines) > 12:
                last_lines.pop(0)
            m = pct_re.search(line)
            if m:
                pct = min(94, int(float(m[1])))
                task.update_progress(phase=f"Скачивание: {pct}%", percent=pct, current=line)
            elif any(tok in line for tok in ("[Merger]", "[ExtractAudio]", "[Fixup")) or "[ffmpeg]" in line.lower():
                task.update_progress(phase="Обработка видео/аудио...", percent=95, current=line)

        rc = proc.wait(timeout=30)
        if rc != 0:
            err_msg = next(
                (l for l in reversed(last_lines) if "ERROR:" in l),
                last_lines[-1] if last_lines else f"код {rc}",
            )
            raise RuntimeError(err_msg)

        downloaded = [
            tmp_dir / fn
            for fn in os.listdir(tmp_dir)
            if os.path.splitext(fn)[1].lower() in ALLOWED_MEDIA_EXT
        ]
        if not downloaded:
            raise RuntimeError("Файл после загрузки не найден")
        downloaded.sort(key=lambda p: p.stat().st_size, reverse=True)
        src_file = downloaded[0]
        ext = src_file.suffix.lower()

        base_name = sanitize_filename(custom_name) if custom_name else sanitize_filename(src_file.stem)
        target_dir = safe_join(media_root, folder_name)
        target_dir.mkdir(parents=True, exist_ok=True)
        dst_file = safe_join(media_root, f"{folder_name}/{base_name}{ext}")
        idx = 2
        while dst_file.exists():
            dst_file = safe_join(media_root, f"{folder_name}/{base_name} ({idx}){ext}")
            idx += 1

        shutil.move(str(src_file), str(dst_file))
        rel_path = dst_file.relative_to(media_root).as_posix()
        task.append_log(f"[file] сохранен: {rel_path}")

        task.update_progress(phase="Превью и метаданные...", percent=96, current=dst_file.name)
        st = dst_file.stat()
        info = probe(dst_file)
        kind = Meme.Kind.VIDEO if ext in VIDEO_EXT else Meme.Kind.AUDIO
        res_s = f"{info.get('w')}x{info.get('h')}" if info.get("w") else "аудио"
        task.append_log(f"[probe] {res_s}, {info.get('dur', '?')} с, {st.st_size / 1048576:.2f} МБ")

        thumb_name = ""
        dhash_val = ""
        if kind == Meme.Kind.VIDEO:
            th = thumb_filename_for(rel_path, st.st_size)
            if make_thumb(dst_file, info.get("dur"), thumbs_root / th):
                thumb_name = th
                dhash_val = thumb_dhash(th)
                task.append_log(f"[thumb] готово: {th}")

        task.update_progress(phase="Распознавание речи...", percent=98, current=dst_file.name)
        text = None
        try:
            text, lang = transcribe_info(dst_file, timeout=settings.TASK_TIMEOUT_TRANSCRIBE_SEC)
            if text is not None:
                task.append_log(f"[whisper] язык: {lang or '-'} | текст: {text[:120] or '(без речи)'}")
            else:
                task.append_log("[whisper] пропущено (faster-whisper недоступен)")
        except Exception as exc:
            task.append_log(f"[whisper] ошибка: {exc}")

        folder_obj = Folder.get_or_create_by_name(folder_name)
        title = dst_file.stem
        meme = Meme.objects.create(
            rel_path=rel_path,
            is_in_uploads=False,
            folder=folder_obj,
            title=title,
            kind=kind,
            ext=ext,
            size=st.st_size,
            mtime=int(st.st_mtime),
            duration=info.get("dur"),
            width=info.get("w"),
            height=info.get("h"),
            orientation=compute_orientation(info.get("w"), info.get("h"), kind),
            thumb=thumb_name,
            dhash=dhash_val,
            transcript=text or "",
            transcript_checked=(text is not None),
            source_url=url,
            uploaded_by=task.created_by,
            status=Meme.Status.APPROVED,
            added_at=date.today(),
        )
        auto = compute_auto_tags(rel_path, title, meme.duration, kind, meme.transcript, False, folder_obj.name)
        meme.sync_tags(manual_tags=[], auto_tags=auto)

        task.append_log("[done] каталог обновлен")
        task.update_progress(phase="Готово", percent=100, current=dst_file.name)
        return {"meme_id": meme.id, "title": meme.title, "rel_path": meme.rel_path}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
