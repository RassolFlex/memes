"""Медиа-инструменты: ffmpeg, превью, dHash, Whisper, авто-теги, безопасные пути."""
import hashlib
import ipaddress
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import uuid
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

from django.conf import settings

from catalog.models import Meme, UNSORTED_TAG_NAME

VIDEO_EXT = {".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi", ".gif"}
AUDIO_EXT = {".wav", ".mp3", ".m4a", ".ogg", ".flac", ".aac", ".opus"}
ALLOWED_MEDIA_EXT = VIDEO_EXT | AUDIO_EXT

SKIP_DIRS = {
    "_catalog",
    "_uploads",
    "_trash",
    "app",
    "staticfiles",
    "static",
    "media",
    ".venv",
    "venv",
    "env",
    ".git",
    "node_modules",
    "__pycache__",
}

_MAT_PREFIX = r"(?:на|по|о|об|от|за|не|до|вы|пере|про|при|рас|раз|разъ|въ|съ|отъ|объ|подъ|под|с|у|в|ни|долбо|мозго|хуе|пиздо)?"
MAT_RE = re.compile(
    rf"(?<!\w)(?:"
    rf"{_MAT_PREFIX}ху[йяеёию]"
    rf"|{_MAT_PREFIX}пизд"
    rf"|бля(?:д|т|х|ш|\b)"
    rf"|{_MAT_PREFIX}(?:ёб|еб(?:а[лтнвшс]|у[тчнщш]|ё[тмш]|л[аоиуя]|и[сьт]|н[уи]|нут|ош))"
    rf"|сук[аиуе]|сучк"
    rf"|пид[оа]р"
    rf"|нахер"
    rf"|(?:на|по|от|пере|за|вы)?дроч"
    rf"|говн|дерьм"
    rf"|(?:в|по|под|с|на)?жоп"
    rf"|залуп|обосра|писюн"
    rf")",
    re.I,
)

HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

JUNK_RE = re.compile(
    r"субтитр|корректор|музык|подписывайтесь|в комментариях|продолжение следует|^пою|^взрыв$|\.com"
    r"|thanks for watching|subscribe|subtitles by|amara\.org|^music$",
    re.I,
)

NOWIN = 0x08000000 if os.name == "nt" else 0

_WHISPER = None
_WHISPER_LOCK = threading.Lock()


def find_ffmpeg() -> str | None:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


def find_ytdlp() -> list[str] | None:
    exe = shutil.which("yt-dlp")
    if exe:
        return [exe]
    venv_exe = r"D:\Work\TikTok\.tools\venv\Scripts\yt-dlp.exe"
    if os.path.isfile(venv_exe):
        return [venv_exe]
    try:
        import yt_dlp  # noqa: F401
        return [sys.executable, "-m", "yt_dlp"]
    except Exception:
        return None


def find_node() -> str | None:
    exe = shutil.which("node")
    if exe:
        return exe
    for p in (r"C:\Program Files\nodejs\node.exe", r"C:\Program Files (x86)\nodejs\node.exe"):
        if os.path.isfile(p):
            return p
    return None


def safe_join(root: Path, rel: str) -> Path:
    raw = str(rel or "")
    if not raw.strip() or "\x00" in raw or "\r" in raw or "\n" in raw:
        raise ValueError("Некорректный путь к файлу")
    root_resolved = Path(root).resolve()
    rel_clean = raw.replace("\\", "/").lstrip("/")
    parts = [p for p in rel_clean.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise ValueError("Некорректный путь к файлу")
    target = (root_resolved / rel_clean).resolve()
    try:
        target.relative_to(root_resolved)
    except ValueError as exc:
        raise ValueError("Некорректный путь к файлу") from exc
    if target == root_resolved:
        raise ValueError("Некорректный путь к файлу")
    return target


def validate_hex_color(value: str) -> str:
    clean = (value or "").strip()
    if not clean:
        return ""
    if not HEX_COLOR_RE.match(clean):
        raise ValueError("Цвет должен быть в формате #RGB или #RRGGBB")
    return clean


def sanitize_http_url(url: str) -> str:
    clean = (url or "").strip()
    if not clean or "\r" in clean or "\n" in clean or "\x00" in clean:
        return ""
    parsed = urlparse(clean)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return ""
    return clean


def meme_abs_path(meme: Meme) -> Path:
    root = settings.MEMES_UPLOADS_ROOT if meme.is_in_uploads else settings.MEMES_MEDIA_ROOT
    return safe_join(root, meme.rel_path)


def thumb_abs_path(thumb_name: str) -> Path:
    if not thumb_name or "/" in thumb_name or "\\" in thumb_name or ".." in thumb_name:
        raise ValueError("Некорректное имя превью")
    return safe_join(settings.MEMES_THUMBS_ROOT, thumb_name)


def sanitize_filename(name: str, fallback: str = "meme") -> str:
    s = re.sub(r'[<>:"/\\|?*\r\n\t]+', " ", name or "")
    s = re.sub(r"\s+", " ", s).strip(" .")
    return s[:120] or fallback


def monthly_rel_dir(dt: date | None = None) -> str:
    d = dt or date.today()
    return f"{d.year:04d}/{d.month:02d}"


def allocate_monthly_path(media_root: Path, base_name: str, ext: str, dt: date | None = None) -> tuple[Path, str]:
    """Выделяет уникальный путь media_root/YYYY/MM/<name><ext> и создает папку при необходимости."""
    root = Path(media_root).resolve()
    ym_dir = monthly_rel_dir(dt)
    target_dir = safe_join(root, ym_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    clean_base = sanitize_filename(base_name, fallback="meme")
    clean_ext = (ext or "").lower()
    dst = safe_join(root, f"{ym_dir}/{clean_base}{clean_ext}")
    idx = 2
    while dst.exists():
        dst = safe_join(root, f"{ym_dir}/{clean_base} ({idx}){clean_ext}")
        idx += 1
    rel_path = dst.relative_to(root).as_posix()
    return dst, rel_path


def parse_date_from_rel_path(rel_path: str) -> date | None:
    parts = (rel_path or "").replace("\\", "/").strip("/").split("/")
    if len(parts) >= 3 and re.fullmatch(r"\d{4}", parts[0]) and re.fullmatch(r"\d{2}", parts[1]):
        year, month = int(parts[0]), int(parts[1])
        if 1990 <= year <= 2100 and 1 <= month <= 12:
            return date(year, month, 1)
    return None


def _is_ip_public(ip_obj) -> bool:
    mapped = getattr(ip_obj, "ipv4_mapped", None)
    if mapped is not None:
        ip_obj = mapped
    return bool(
        ip_obj.is_global
        and not ip_obj.is_private
        and not ip_obj.is_loopback
        and not ip_obj.is_link_local
        and not ip_obj.is_multicast
        and not ip_obj.is_reserved
        and not ip_obj.is_unspecified
    )


def validate_public_url(url: str) -> str:
    """Проверяет URL для yt-dlp и защищает сервер от SSRF на локальные и приватные адреса."""
    clean = (url or "").strip()
    if not clean or "\r" in clean or "\n" in clean or "\x00" in clean:
        raise ValueError("Некорректная ссылка")
    parsed = urlparse(clean)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError("Ссылка должна начинаться с http:// или https://")
    if parsed.username or parsed.password:
        raise ValueError("Учетные данные в ссылке запрещены")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Некорректный порт в ссылке") from exc
    if not settings.LOCAL_MODE and port not in (None, 80, 443):
        raise ValueError("На сервере разрешены только стандартные порты 80 и 443")

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or host in ("localhost", "localhost.localdomain") or host.endswith((".local", ".internal", ".localhost")):
        raise ValueError("Недопустимый хост в ссылке")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # Обычное доменное имя: на сервере (LOCAL_MODE=False) обязательно проверяем DNS от SSRF,
        # а локально разрешаем работу через TUN/VPN fake-ip прокси (198.18.0.0/15 и т.п.)
        if not settings.LOCAL_MODE:
            try:
                infos = socket.getaddrinfo(host, port or (443 if parsed.scheme.lower() == "https" else 80))
            except socket.gaierror as exc:
                raise ValueError("Не удалось разрешить домен из ссылки") from exc
            if not infos:
                raise ValueError("Не удалось разрешить домен из ссылки")
            for info in infos:
                addr = info[4][0]
                try:
                    resolved_ip = ipaddress.ip_address(addr)
                except ValueError:
                    raise ValueError("Некорректный IP-адрес домена")
                if not _is_ip_public(resolved_ip):
                    raise ValueError("Домен указывает на приватный/локальный адрес")
        return clean

    if not _is_ip_public(ip):
        raise ValueError("Запрещены локальные и приватные IP-адреса")
    return clean


def probe(path: str | Path, timeout: int = 30) -> dict:
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return {}
    r = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=NOWIN,
    )
    info = {}
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
    if m:
        info["dur"] = round(int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]), 2)
    m = re.search(r"Video: .*?(\d{2,5})x(\d{2,5})", r.stderr)
    if m:
        w, h = int(m[1]), int(m[2])
        rot_m = re.search(r"(?:displaymatrix:\s*rotation of|rotate\s*:)\s*([+-]?\d+(?:\.\d+)?)", r.stderr, re.I)
        if rot_m:
            try:
                rot = int(round(abs(float(rot_m.group(1))))) % 180
                if rot == 90:
                    w, h = h, w
            except ValueError:
                pass
        info["w"], info["h"] = w, h
    info["has_video"] = bool(re.search(r"Stream #\d+:\d+.*?: Video:", r.stderr))
    info["has_audio"] = bool(re.search(r"Stream #\d+:\d+.*?: Audio:", r.stderr))
    return info


def make_thumb(path: str | Path, dur: float | None, out: str | Path, timeout: int = 30) -> bool:
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return False
    out_path = Path(out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    t = min(max(dur * 0.3, 0), 4) if dur else 0.5
    for ss in (t, 0):
        subprocess.run(
            [
                ffmpeg, "-y", "-loglevel", "error", "-ss", f"{ss:.2f}",
                "-i", str(path), "-frames:v", "1", "-vf", "scale=400:-2", "-q:v", "5", str(out_path),
            ],
            capture_output=True,
            timeout=timeout,
            creationflags=NOWIN,
        )
        if out_path.is_file() and out_path.stat().st_size > 0:
            return True
    return False


def thumb_filename_for(rel_path: str, size: int) -> str:
    return hashlib.md5(f"{rel_path}|{size}".encode("utf-8")).hexdigest()[:16] + ".jpg"


def thumb_dhash(thumb_name: str) -> str:
    if not thumb_name:
        return ""
    try:
        full = thumb_abs_path(thumb_name)
    except ValueError:
        return ""
    if not full.is_file():
        return ""
    try:
        from PIL import Image
        with Image.open(full) as im:
            im = im.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
            px = list(im.getdata())
        bits = 0
        for row in range(8):
            off = row * 9
            for col in range(8):
                bits = (bits << 1) | (1 if px[off + col] > px[off + col + 1] else 0)
        return f"{bits:016x}"
    except Exception:
        return ""


def clean_segments(segs: list[dict]) -> str:
    out = []
    for s in segs:
        t = (s.get("t") or "").strip()
        if not t or s.get("nsp", 0) >= 0.5 or JUNK_RE.search(t):
            continue
        if re.fullmatch(r"(?:\W*\b(\w+)\b\W*)(?:\1\W*){4,}", t, re.I) and len(t) < 40:
            continue
        out.append(t)
    out = [t for t in out if len(t) > 6 or out.count(t) < 4]
    return " ".join(out)


def transcribe_info(full: str | Path, timeout: int = 300) -> tuple[str | None, str | None]:
    global _WHISPER
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return None, None
    try:
        import numpy as np
        from faster_whisper import WhisperModel
    except Exception:
        return None, None

    r = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(full), "-t", "120", "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
        capture_output=True,
        timeout=timeout,
        creationflags=NOWIN,
    )
    audio = np.frombuffer(r.stdout, np.float32)
    if len(audio) < 1600:
        return "", None

    with _WHISPER_LOCK:
        if _WHISPER is None:
            try:
                _WHISPER = WhisperModel("large-v3-turbo", device="cuda", compute_type="float16")
            except Exception:
                _WHISPER = WhisperModel("small", device="cpu", compute_type="int8")

        def run():
            segs, info = _WHISPER.transcribe(audio, beam_size=5, condition_on_previous_text=False)
            return [{"t": s.text, "nsp": s.no_speech_prob} for s in segs], getattr(info, "language", None)

        try:
            segs, lang = run()
        except Exception:
            _WHISPER = WhisperModel("small", device="cpu", compute_type="int8")
            segs, lang = run()
    return clean_segments(segs), lang


def transcribe(full: str | Path, timeout: int = 300) -> str | None:
    text, _ = transcribe_info(full, timeout=timeout)
    return text


def compute_orientation(w: int | None, h: int | None, kind: str) -> str:
    if kind != Meme.Kind.VIDEO or not w or not h:
        return Meme.Orientation.UNKNOWN
    ratio = w / h
    if ratio < 0.85:
        return Meme.Orientation.VERTICAL
    if ratio > 1.18:
        return Meme.Orientation.HORIZONTAL
    return Meme.Orientation.SQUARE


def compute_auto_tags(rel_path: str, title: str, duration: float | None, kind: str,
                      text: str = "", has_audio_track: bool = False,
                      has_manual_tags: bool = False) -> list[str]:
    tags = []
    if MAT_RE.search(title or "") or (text and MAT_RE.search(text)):
        tags.append("мат")
    low = (title or "").lower()
    if "[gs" in low or "гринскрин" in low:
        tags.append("гринскрин")
    if "фон" in low and "[" in low:
        tags.append("фон")
    if "футаж" in low:
        tags.append("футаж")
    if kind == Meme.Kind.AUDIO:
        tags.append("только звук")
    d = duration or 0
    if d > 20:
        tags.append("длинный")
    elif 0 < d <= 3:
        tags.append("короткий")
    if not has_manual_tags:
        tags.append(UNSORTED_TAG_NAME)
    if has_audio_track:
        tags.append("есть аудиодорожка")
    return tags


def walk_media(root: Path | None = None):
    media_root = Path(root or settings.MEMES_MEDIA_ROOT).resolve()
    if not media_root.is_dir():
        return
    for d, dirs, files in os.walk(media_root):
        rel_d = os.path.relpath(d, media_root)
        dirs[:] = sorted(
            x for x in dirs
            if x not in SKIP_DIRS and not x.startswith(".") and not x.startswith("_")
        )
        for f in sorted(files):
            ext = os.path.splitext(f)[1].lower()
            if ext in ALLOWED_MEDIA_EXT:
                rel = f if rel_d == "." else os.path.join(rel_d, f)
                yield rel.replace(os.sep, "/"), ext


def list_disk_folders(root: Path | None = None) -> list[str]:
    media_root = Path(root or settings.MEMES_MEDIA_ROOT).resolve()
    if not media_root.is_dir():
        return []
    return sorted(
        d for d in os.listdir(media_root)
        if os.path.isdir(media_root / d)
        and d not in SKIP_DIRS
        and not d.startswith(".")
        and not d.startswith("_")
    )


def to_recycle_bin(paths: list[str]):
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 4, 0x10, 0x40, 0x400
    op = SHFILEOPSTRUCTW(
        wFunc=FO_DELETE,
        pFrom="\0".join(paths) + "\0\0",
        fFlags=FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI,
    )
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc or op.fAnyOperationsAborted:
        raise OSError(f"Не удалось переместить в Корзину (код {rc})")


def _move_to_trash(paths: list[str]):
    trash_root = getattr(settings, "MEMES_TRASH_ROOT", None)
    if not trash_root:
        for p in paths:
            try:
                os.remove(p)
            except OSError:
                pass
        return
    day_dir = Path(trash_root).resolve() / date.today().isoformat()
    day_dir.mkdir(parents=True, exist_ok=True)
    for p in paths:
        src = Path(p)
        if not src.exists():
            continue
        dst = day_dir / f"{uuid.uuid4().hex[:8]}_{src.name}"
        try:
            shutil.move(str(src), str(dst))
        except OSError:
            try:
                os.remove(p)
            except OSError:
                pass


def delete_files_safe(paths: list[Path | str], *, permanent: bool = False):
    existing = [str(Path(p)) for p in paths if p and os.path.isfile(p)]
    if not existing:
        return
    if permanent:
        for p in existing:
            try:
                os.remove(p)
            except OSError:
                pass
        return
    if settings.LOCAL_MODE and os.name == "nt":
        to_recycle_bin(existing)
    else:
        _move_to_trash(existing)


def cleanup_orphan_thumb(thumb_name: str, exclude_meme_id: int | None = None):
    if not thumb_name:
        return
    qs = Meme.objects.filter(thumb=thumb_name)
    if exclude_meme_id is not None:
        qs = qs.exclude(pk=exclude_meme_id)
    if qs.exists():
        return
    try:
        th = thumb_abs_path(thumb_name)
        if th.is_file():
            th.unlink(missing_ok=True)
    except Exception:
        pass
