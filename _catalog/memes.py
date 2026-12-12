"""Каталог мемов.

python memes.py          - пересканировать папки, сделать превью, обновить каталог
python memes.py serve    - то же самое + запустить локальный сервер и открыть каталог в браузере
                           (в этом режиме работают кнопки "показать в проводнике",
                           редактирование тегов, перенос в другую папку и пересканирование)
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.parse
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
THUMBS = os.path.join(HERE, "thumbs")
TAGS_FILE = os.path.join(HERE, "tags.json")
CACHE_FILE = os.path.join(HERE, "cache.json")
DUPES_IGNORE_FILE = os.path.join(HERE, "dupes_ignore.json")
DATA_FILE = os.path.join(HERE, "memes.js")
HTML_NAME = "Каталог мемов.html"
PORT = 8765

VIDEO_EXT = {".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi", ".gif"}
AUDIO_EXT = {".wav", ".mp3", ".m4a", ".ogg", ".flac", ".aac", ".opus"}
SKIP_DIRS = {"_catalog"}
INBOX = "00 Новые (разобрать)"

MAT = re.compile(r"ху[йяеёи]|пизд|бля|[её]б[аеуёлн]|ёб|сук[аи]|пид[оа]р|нахер|дроч|говн|дерьм|жоп|долбо|залуп|обосра|писюн", re.I)
LOCK = threading.Lock()
SCAN_LOCK = threading.Lock()
SCAN_STATE = {
    "running": False, "phase": "", "done": 0, "total": 0,
    "current": "", "result": None, "error": None,
}
DL_LOCK = threading.Lock()
DL_STATE = {
    "running": False, "phase": "", "percent": 0, "detail": "",
    "logs": [], "result": None, "added": None, "error": None,
}
NOWIN = 0x08000000 if os.name == "nt" else 0


def find_ffmpeg():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


def find_ytdlp():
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


def find_node():
    exe = shutil.which("node")
    if exe:
        return exe
    for p in (r"C:\Program Files\nodejs\node.exe", r"C:\Program Files (x86)\nodejs\node.exe"):
        if os.path.isfile(p):
            return p
    return None


FFMPEG = find_ffmpeg()
YTDLP = find_ytdlp()
NODE = find_node()


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def probe(path):
    if not FFMPEG:
        return {}
    r = subprocess.run([FFMPEG, "-hide_banner", "-i", path], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", creationflags=NOWIN)
    info = {}
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
    if m:
        info["dur"] = round(int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]), 2)
    m = re.search(r"Video: .*?(\d{2,5})x(\d{2,5})", r.stderr)
    if m:
        info["w"], info["h"] = int(m[1]), int(m[2])
    return info


def make_thumb(path, dur, out):
    if not FFMPEG:
        return False
    t = min(max(dur * 0.3, 0), 4) if dur else 0.5
    for ss in (t, 0):
        subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-ss", f"{ss:.2f}", "-i", path,
                        "-frames:v", "1", "-vf", "scale=400:-2", "-q:v", "5", out],
                       capture_output=True, creationflags=NOWIN)
        if os.path.exists(out) and os.path.getsize(out) > 0:
            return True
    return False


JUNK = re.compile(
    r"субтитр|корректор|музык|подписывайтесь|в комментариях|продолжение следует|^пою|^взрыв$|\.com"
    r"|thanks for watching|subscribe|subtitles by|amara\.org|^music$",
    re.I,
)


def clean_segments(segs):
    """Убирает типичные галлюцинации Whisper на тишине и музыке."""
    out = []
    for s in segs:
        t = (s.get("t") or "").strip()
        if not t or s.get("nsp", 0) >= 0.5 or JUNK.search(t):
            continue
        if re.fullmatch(r"(?:\W*\b(\w+)\b\W*)(?:\1\W*){4,}", t, re.I) and len(t) < 40:
            continue  # "if if if if"
        out.append(t)
    # один и тот же короткий кусок много раз подряд - тоже галлюцинация
    out = [t for t in out if len(t) > 6 or out.count(t) < 4]
    return " ".join(out)


_WHISPER = None


def transcribe_info(full):
    """Распознаёт речь, возвращает (text, lang) или (None, None), если faster-whisper недоступен."""
    global _WHISPER
    if not FFMPEG:
        return None, None
    try:
        import numpy as np
        from faster_whisper import WhisperModel
    except Exception:
        return None, None
    if _WHISPER is None:
        try:
            _WHISPER = WhisperModel("large-v3-turbo", device="cuda", compute_type="float16")
        except Exception:
            _WHISPER = WhisperModel("small", device="cpu", compute_type="int8")
    r = subprocess.run([FFMPEG, "-v", "error", "-i", full, "-t", "120", "-vn", "-ac", "1", "-ar", "16000",
                        "-f", "f32le", "-"], capture_output=True, creationflags=NOWIN)
    audio = np.frombuffer(r.stdout, np.float32)
    if len(audio) < 1600:
        return "", None
    def run():
        segs, info = _WHISPER.transcribe(audio, beam_size=5, condition_on_previous_text=False)
        return [{"t": s.text, "nsp": s.no_speech_prob} for s in segs], getattr(info, "language", None)
    try:
        segs, lang = run()
    except Exception:
        # видеокарта не завелась (нет библиотек CUDA) - считаем на процессоре
        _WHISPER = WhisperModel("small", device="cpu", compute_type="int8")
        segs, lang = run()
    return clean_segments(segs), lang


def transcribe(full):
    """Распознаёт речь, если установлен faster-whisper. Возвращает None, если распознавать нечем."""
    text, _ = transcribe_info(full)
    return text


def orientation(info, kind):
    if kind != "video":
        return ""
    w, h = info.get("w"), info.get("h")
    if not w or not h:
        return ""
    r = w / h
    if r < 0.85:
        return "v"
    if r > 1.18:
        return "h"
    return "sq"


def thumb_dhash(thumb_name):
    """64-битный dHash превью для поиска визуально похожих мемов."""
    if not thumb_name:
        return None
    full = os.path.join(THUMBS, thumb_name)
    if not os.path.isfile(full):
        return None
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
        return None


def auto_tags(rel, name, info, kind, text=""):
    tags = []
    if MAT.search(name) or (text and MAT.search(text)):
        tags.append("мат")
    low = name.lower()
    if "[gs" in low or "гринскрин" in low:
        tags.append("гринскрин")
    if "фон" in low and "[" in low:
        tags.append("фон")
    if "футаж" in low:
        tags.append("футаж")
    if kind == "audio":
        tags.append("только звук")
    d = info.get("dur") or 0
    if d > 20:
        tags.append("длинный")
    elif 0 < d <= 3:
        tags.append("короткий")
    if rel.startswith(INBOX):
        tags.append("не разобрано")
    return tags


def walk_media():
    for d, dirs, files in os.walk(ROOT):
        rel_d = os.path.relpath(d, ROOT)
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.startswith("."))
        for f in sorted(files):
            ext = os.path.splitext(f)[1].lower()
            if ext in VIDEO_EXT or ext in AUDIO_EXT:
                rel = f if rel_d == "." else os.path.join(rel_d, f)
                yield rel.replace(os.sep, "/"), ext


def build_data(cache=None, tags_db=None):
    """Быстрая пересборка memes.js из cache.json и tags.json без обхода диска и Whisper."""
    if cache is None:
        cache = load_json(CACHE_FILE, {})
    if tags_db is None:
        tags_db = load_json(TAGS_FILE, {})
    today = date.today().isoformat()

    files = []
    for rel in sorted(cache.keys()):
        ext = os.path.splitext(rel)[1].lower()
        if ext in VIDEO_EXT or ext in AUDIO_EXT:
            files.append((rel, ext))

    by_stem = {}
    for rel, ext in files:
        by_stem.setdefault(os.path.splitext(rel)[0].lower(), []).append((rel, ext))

    items = []
    for rel, ext in files:
        kind = "video" if ext in VIDEO_EXT else "audio"
        siblings = by_stem[os.path.splitext(rel)[0].lower()]
        if kind == "audio" and any(e in VIDEO_EXT for _, e in siblings):
            continue  # будет показан как дорожка к видео
        folder = rel.split("/")[0] if "/" in rel else "Без папки"
        name = os.path.splitext(os.path.basename(rel))[0]
        info = cache.get(rel, {})
        trec = tags_db.get(rel, {})
        text = trec.get("text", "")
        it = {
            "p": rel, "name": name, "cat": folder, "kind": kind,
            "orient": orientation(info, kind),
            "tags": trec.get("tags", []), "auto": auto_tags(rel, name, info, kind, text),
            "added": trec.get("added", today),
            "text": text,
            "dur": info.get("dur"), "w": info.get("w"), "h": info.get("h"),
            "thumb": info.get("thumb"), "size": info.get("size"),
        }
        if trec.get("source"):
            it["source"] = trec["source"]
        audio = [r for r, e in siblings if e in AUDIO_EXT and kind == "video"]
        if audio:
            it["audio"] = audio[0]
            it["auto"].append("есть аудиодорожка")
        items.append(it)

    folders = sorted({d for d in os.listdir(ROOT)
                      if os.path.isdir(os.path.join(ROOT, d)) and d not in SKIP_DIRS and not d.startswith(".")})
    data = {"generated": datetime.now().strftime("%Y-%m-%d %H:%M"), "root": ROOT,
            "folders": folders, "items": items}
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("window.MEMES = ")
        json.dump(data, fh, ensure_ascii=False)
        fh.write(";\n")
    os.replace(tmp, DATA_FILE)
    return data


def _norm_dupe_name(name):
    s = re.sub(r"\[[^\]]*\]", " ", name.lower().replace("ё", "е"))
    s = re.sub(r"[^\w\s]+", " ", s, flags=re.U)
    return re.sub(r"\s+", " ", s).strip()


def load_ignored_dupes():
    raw = load_json(DUPES_IGNORE_FILE, [])
    out = set()
    for pair in raw:
        if isinstance(pair, list) and len(pair) == 2:
            out.add(tuple(sorted((str(pair[0]), str(pair[1])))))
    return out


def save_ignored_dupes(pairs):
    save_json(DUPES_IGNORE_FILE, [list(p) for p in sorted(pairs)])


def find_dupes():
    cache = load_json(CACHE_FILE, {})
    tags_db = load_json(TAGS_FILE, {})
    ignored = load_ignored_dupes()

    # Убеждаемся, что для всех видео-превью посчитан dhash (кэшируем в cache.json)
    cache_dirty = False
    for rel, info in cache.items():
        if info.get("thumb") and not info.get("dhash"):
            dh = thumb_dhash(info["thumb"])
            if dh:
                info["dhash"] = dh
                cache_dirty = True
    if cache_dirty:
        save_json(CACHE_FILE, cache)

    # Строим список элементов (без аудио-компаньонов)
    files = []
    for rel in sorted(cache.keys()):
        ext = os.path.splitext(rel)[1].lower()
        if ext in VIDEO_EXT or ext in AUDIO_EXT:
            files.append((rel, ext))
    by_stem = {}
    for rel, ext in files:
        by_stem.setdefault(os.path.splitext(rel)[0].lower(), []).append((rel, ext))

    entries = []
    for rel, ext in files:
        kind = "video" if ext in VIDEO_EXT else "audio"
        siblings = by_stem[os.path.splitext(rel)[0].lower()]
        if kind == "audio" and any(e in VIDEO_EXT for _, e in siblings):
            continue
        info = cache.get(rel, {})
        name = os.path.splitext(os.path.basename(rel))[0]
        dh_hex = info.get("dhash")
        entries.append({
            "p": rel, "kind": kind, "size": info.get("size") or 0,
            "dur": info.get("dur"), "dhash": int(dh_hex, 16) if dh_hex else None,
            "norm": _norm_dupe_name(name),
        })

    pairs = []
    n = len(entries)
    for i in range(n):
        a = entries[i]
        for j in range(i + 1, n):
            b = entries[j]
            if a["kind"] != b["kind"]:
                continue
            key = tuple(sorted((a["p"], b["p"])))
            if key in ignored:
                continue

            dur_diff = abs(a["dur"] - b["dur"]) if (a["dur"] is not None and b["dur"] is not None) else None
            reason = None
            score = 99

            # 1) Точный размер файла (+ близкая длительность)
            if a["size"] > 0 and a["size"] == b["size"] and (dur_diff is None or dur_diff <= 0.6):
                reason = "Одинаковый размер файла"
                score = 1
            # 2) Визуально похожий кадр превью + близкая длительность (пропускаем почти однотонные/чёрные кадры)
            elif (a["dhash"] is not None and b["dhash"] is not None
                  and 6 <= a["dhash"].bit_count() <= 58 and 6 <= b["dhash"].bit_count() <= 58):
                dist = (a["dhash"] ^ b["dhash"]).bit_count()
                if dist <= 6 and (dur_diff is None or dur_diff <= 3.0):
                    reason = "Похожий кадр и длительность"
                    score = 2
                elif dist <= 10 and dur_diff is not None and dur_diff <= 1.0:
                    reason = "Похожий кадр и длительность"
                    score = 3
            # 3) Одинаковое/похожее название
            if not reason and len(a["norm"]) >= 6 and len(b["norm"]) >= 6:
                if a["norm"] == b["norm"]:
                    reason = "Одинаковое название"
                    score = 4
                elif (len(a["norm"]) >= 10 and len(b["norm"]) >= 10 and
                      (a["norm"] in b["norm"] or b["norm"] in a["norm"]) and
                      dur_diff is not None and dur_diff <= 2.0):
                    reason = "Похожее название и длительность"
                    score = 5

            if reason:
                pairs.append({"a": key[0], "b": key[1], "reason": reason, "_score": score})

    pairs.sort(key=lambda x: (x["_score"], x["a"], x["b"]))
    for p in pairs:
        p.pop("_score", None)
    return {"pairs": pairs, "ignored_count": len(ignored)}


def scan(log=print, progress=None):
    def prog(phase, done=0, total=0, current=""):
        if progress:
            progress(phase, done, total, current)

    os.makedirs(THUMBS, exist_ok=True)
    prog("Сканирование папок", 0, 0, "")
    cache = load_json(CACHE_FILE, {})
    tags_db = load_json(TAGS_FILE, {})
    files = list(walk_media())
    today = date.today().isoformat()

    # 1) метаданные + превью (с кэшем, параллельно)
    stats = {}
    todo = []
    for rel, ext in files:
        full = os.path.join(ROOT, rel)
        st = os.stat(full)
        stats[rel] = st
        c = cache.get(rel)
        if not c or c.get("size") != st.st_size or c.get("mtime") != int(st.st_mtime):
            todo.append((rel, ext))

    def work(item):
        rel, ext = item
        full = os.path.join(ROOT, rel)
        st = stats[rel]
        info = probe(full)
        info.update(size=st.st_size, mtime=int(st.st_mtime))
        if ext in VIDEO_EXT:
            th = hashlib.md5(f"{rel}|{st.st_size}".encode()).hexdigest()[:16] + ".jpg"
            if make_thumb(full, info.get("dur"), os.path.join(THUMBS, th)):
                info["thumb"] = th
                dh = thumb_dhash(th)
                if dh:
                    info["dhash"] = dh
        return rel, info

    if todo:
        log(f"Новых или изменённых файлов: {len(todo)}, делаю превью...")
        prog("Превью и метаданные", 0, len(todo), "")
        with ThreadPoolExecutor(max_workers=6) as ex:
            for i, (rel, info) in enumerate(ex.map(work, todo), 1):
                cache[rel] = info
                prog("Превью и метаданные", i, len(todo), os.path.basename(rel))
                if i % 20 == 0 or i == len(todo):
                    log(f"  {i}/{len(todo)}")
    present = {rel for rel, _ in files}
    for rel in list(cache):
        if rel not in present:
            del cache[rel]
    used_thumbs = {c.get("thumb") for c in cache.values()}
    for t in os.listdir(THUMBS):
        if t not in used_thumbs:
            os.remove(os.path.join(THUMBS, t))
    save_json(CACHE_FILE, cache)

    # чистим несуществующие файлы из игнора дубликатов
    ignored = load_ignored_dupes()
    cleaned_ignored = {p for p in ignored if p[0] in present and p[1] in present}
    if len(cleaned_ignored) != len(ignored):
        save_ignored_dupes(cleaned_ignored)

    # 2) теги: переносим их за файлом, если его переименовали или переместили
    orphans = {k: v for k, v in tags_db.items() if k not in present}
    new_files = [rel for rel in present if rel not in tags_db]
    added = []
    for rel in new_files:
        size = stats[rel].st_size
        base = os.path.basename(rel)
        match = None
        for k in orphans:
            if os.path.basename(k) == base:
                match = k
                break
        if not match:
            same_size = [k for k in orphans if orphans[k].get("size") == size]
            if len(same_size) == 1:
                match = same_size[0]
        if match:
            tags_db[rel] = orphans.pop(match)
        else:
            tags_db[rel] = {"tags": [], "added": today}
            added.append(rel)
    for k in orphans:
        tags_db.pop(k, None)
    for rel in present:
        tags_db[rel]["size"] = stats[rel].st_size
    save_json(TAGS_FILE, dict(sorted(tags_db.items())))

    # 2б) расшифровка речи для файлов, где её ещё нет
    need = sorted(rel for rel in present if "text" not in tags_db[rel])
    if need:
        log(f"Распознаю речь в {len(need)} файлах...")
        prog("Распознавание речи", 0, len(need), "")
        for i, rel in enumerate(need, 1):
            prog("Распознавание речи", i - 1, len(need), os.path.basename(rel))
            try:
                t = transcribe(os.path.join(ROOT, rel))
            except Exception as e:
                log(f"  не вышло: {rel} ({e})")
                t = None
            if t is None:
                log("  faster-whisper не установлен, пропускаю (python -m pip install faster-whisper)")
                break
            tags_db[rel]["text"] = t
            prog("Распознавание речи", i, len(need), os.path.basename(rel))
            log(f"  {i}/{len(need)} {os.path.basename(rel)}: {t[:60] or '(без речи)'}")
        save_json(TAGS_FILE, dict(sorted(tags_db.items())))

    prog("Сборка каталога", 1, 1, "")
    data = build_data(cache, tags_db)
    log(f"В каталоге: {len(data['items'])} мемов. Новых: {len(added)}")
    for a in added:
        log(f"  + {a}")
    return data


def start_rescan_bg():
    with SCAN_LOCK:
        if SCAN_STATE["running"]:
            return False
        SCAN_STATE.update(running=True, phase="Запуск...", done=0, total=0, current="", result=None, error=None)

    def _progress(phase, done, total, current):
        with SCAN_LOCK:
            SCAN_STATE.update(phase=phase, done=done, total=total, current=current)

    def _run():
        try:
            with LOCK:
                data = scan(log=lambda *_: None, progress=_progress)
            with SCAN_LOCK:
                SCAN_STATE.update(running=False, phase="Готово", result=data, error=None)
        except Exception as e:
            with SCAN_LOCK:
                SCAN_STATE.update(running=False, phase="Ошибка", result=None, error=str(e))

    threading.Thread(target=_run, daemon=True).start()
    return True


def _parse_tc(s):
    s = (s or "").strip().replace(",", ".")
    if not s:
        return None
    parts = s.split(":")
    try:
        nums = [float(x) for x in parts]
    except ValueError:
        raise ValueError(f"Неверный таймкод: {s}")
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


def _sanitize_name(s):
    s = re.sub(r'[<>:"/\\|?*\r\n\t]+', " ", s or "")
    s = re.sub(r"\s+", " ", s).strip(" .")
    return s[:120] or "meme"


def start_download_bg(url, folder, name="", start="", end="", audio_only=False):
    if not YTDLP:
        raise RuntimeError("yt-dlp не найден")
    url = (url or "").strip()
    if not re.match(r"^https?://", url, re.I):
        raise ValueError("Ссылка должна начинаться с http:// или https://")
    folder = (folder or "").strip() or INBOX
    if re.search(r'[<>:"/\\|?*]', folder):
        raise ValueError("Недопустимые символы в имени папки")
    safe_path(f"{folder}/test.mp4")

    t_start = _parse_tc(start)
    t_end = _parse_tc(end)
    if t_start is not None and t_end is not None and (t_end - t_start) < 1.0:
        raise ValueError("Минимальная длина отрезка - 1 секунда")

    with DL_LOCK:
        if DL_STATE["running"]:
            raise RuntimeError("Уже идёт загрузка, подожди завершения")
        DL_STATE.update(running=True, phase="Запуск yt-dlp...", percent=0, detail="", logs=[], result=None, added=None, error=None)

    def _set(**kw):
        with DL_LOCK:
            DL_STATE.update(**kw)

    def _log(line):
        with DL_LOCK:
            logs = DL_STATE["logs"]
            # обновляем последнюю строку, если это повторная строка прогресса [download]
            if line.startswith("[download]") and "%" in line and logs and logs[-1].startswith("[download]") and "%" in logs[-1]:
                logs[-1] = line
            else:
                logs.append(line)
                if len(logs) > 80:
                    del logs[:len(logs) - 80]

    def _run():
        import tempfile
        tmp_dir = tempfile.mkdtemp(prefix="_dl_", dir=HERE)
        try:
            cmd = list(YTDLP) + [
                "--no-playlist", "--newline", "--progress",
                "--windows-filenames",
                "-o", os.path.join(tmp_dir, "%(title).100s.%(ext)s"),
            ]
            if FFMPEG:
                cmd += ["--ffmpeg-location", FFMPEG]
            if NODE:
                cmd += ["--js-runtimes", f"node:{NODE}"]
            if audio_only:
                cmd += ["-x", "--audio-format", "mp3", "--audio-quality", "0"]
            else:
                cmd += [
                    "-f",
                    "bv*[height<=1080][vcodec^=avc]+ba[ext=m4a]/bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]/bv*[height<=1080]+ba/b[height<=1080]/b",
                    "--merge-output-format", "mp4",
                ]
            if t_start is not None or t_end is not None:
                s_str = f"{t_start:.2f}" if t_start is not None else "0"
                e_str = f"{t_end:.2f}" if t_end is not None else "inf"
                cmd += ["--download-sections", f"*{s_str}-{e_str}", "--force-keyframes-at-cuts"]
            cmd.append(url)

            _log(f"[init] yt-dlp: {' '.join(YTDLP)}")
            _log(f"[init] папка: {folder} | режим: {'только звук (mp3)' if audio_only else 'видео (mp4)'}")
            if t_start is not None or t_end is not None:
                _log(f"[init] отрезок: {t_start if t_start is not None else 0:.2f}s - {f'{t_end:.2f}s' if t_end is not None else 'конец'}")
            _log(f"[init] URL: {url}")

            _set(phase="Скачивание...", percent=5, detail=url)
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", creationflags=NOWIN,
            )
            last_lines = []
            pct_re = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%")
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                _log(line)
                last_lines.append(line)
                if len(last_lines) > 12:
                    last_lines.pop(0)
                m = pct_re.search(line)
                if m:
                    p = min(99, int(float(m[1])))
                    _set(phase=f"Скачивание: {p}%", percent=p, detail=line)
                elif "[Merger]" in line or "[ExtractAudio]" in line or "[Fixup" in line or "[ffmpeg]" in line.lower():
                    _set(phase="Обработка видео/аудио...", percent=95, detail=line)
            rc = proc.wait()
            if rc != 0:
                err_msg = next((l for l in reversed(last_lines) if "ERROR:" in l), last_lines[-1] if last_lines else f"код {rc}")
                raise RuntimeError(err_msg)

            # Находим скачанный медиафайл
            downloaded = []
            for fn in os.listdir(tmp_dir):
                ext = os.path.splitext(fn)[1].lower()
                if ext in VIDEO_EXT or ext in AUDIO_EXT:
                    downloaded.append(os.path.join(tmp_dir, fn))
            if not downloaded:
                raise RuntimeError("Файл после загрузки не найден")
            downloaded.sort(key=lambda p: os.path.getsize(p), reverse=True)
            src_file = downloaded[0]
            ext = os.path.splitext(src_file)[1].lower()

            base_name = _sanitize_name(name) if (name or "").strip() else _sanitize_name(os.path.splitext(os.path.basename(src_file))[0])
            target_dir = os.path.join(ROOT, folder)
            os.makedirs(target_dir, exist_ok=True)
            dst_file = safe_path(f"{folder}/{base_name}{ext}")
            idx = 2
            while os.path.exists(dst_file):
                dst_file = safe_path(f"{folder}/{base_name} ({idx}){ext}")
                idx += 1

            shutil.move(src_file, dst_file)
            rel = os.path.relpath(dst_file, ROOT).replace(os.sep, "/")
            _log(f"[file] сохранён: {rel}")

            _set(phase="Превью и метаданные...", percent=96, detail=os.path.basename(dst_file))
            st = os.stat(dst_file)
            info = probe(dst_file)
            info.update(size=st.st_size, mtime=int(st.st_mtime))
            res_s = f"{info.get('w')}x{info.get('h')}" if info.get("w") else "аудио"
            _log(f"[probe] {res_s}, {info.get('dur', '?')} с, {st.st_size / 1048576:.2f} МБ")
            if ext in VIDEO_EXT:
                os.makedirs(THUMBS, exist_ok=True)
                th = hashlib.md5(f"{rel}|{st.st_size}".encode()).hexdigest()[:16] + ".jpg"
                if make_thumb(dst_file, info.get("dur"), os.path.join(THUMBS, th)):
                    info["thumb"] = th
                    dh = thumb_dhash(th)
                    if dh:
                        info["dhash"] = dh
                    _log(f"[thumb] готово: {th}")

            _set(phase="Распознавание речи...", percent=98, detail=os.path.basename(dst_file))
            try:
                text, lang = transcribe_info(dst_file)
                if text is not None:
                    _log(f"[whisper] язык: {lang or '-'} | текст: {text[:120] or '(без речи)'}")
                else:
                    _log("[whisper] пропущено (faster-whisper недоступен)")
            except Exception as we:
                text = None
                _log(f"[whisper] ошибка: {we}")

            with LOCK:
                cache = load_json(CACHE_FILE, {})
                db = load_json(TAGS_FILE, {})
                cache[rel] = info
                rec = {"tags": [], "added": date.today().isoformat(), "size": st.st_size, "source": url}
                if text is not None:
                    rec["text"] = text
                db[rel] = rec
                save_json(CACHE_FILE, cache)
                save_json(TAGS_FILE, dict(sorted(db.items())))
                data = build_data(cache, db)

            _log("[done] каталог обновлён")
            _set(running=False, phase="Готово", percent=100, detail=os.path.basename(dst_file), result=data, added=rel, error=None)
        except Exception as e:
            _log(f"[error] {e}")
            _set(running=False, phase="Ошибка", percent=0, detail="", result=None, added=None, error=str(e))
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    threading.Thread(target=_run, daemon=True).start()
    return True


def to_recycle_bin(paths):
    """Перемещает файлы в Корзину Windows (их можно восстановить)."""
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
                    ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
                    ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]
    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 4, 0x10, 0x40, 0x400
    op = SHFILEOPSTRUCTW(wFunc=FO_DELETE, pFrom="\0".join(paths) + "\0\0",
                         fFlags=FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI)
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc or op.fAnyOperationsAborted:
        raise OSError(f"Не удалось удалить (код {rc})")


def safe_path(rel):
    full = os.path.normpath(os.path.join(ROOT, rel))
    if not full.startswith(os.path.normpath(ROOT) + os.sep):
        raise ValueError("bad path")
    return full


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=ROOT, **kw)

    def log_message(self, *a):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store" if self.path.startswith(("/api", "/_catalog/memes.js")) else "max-age=60")
        super().end_headers()

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self.send_response(302)
            self.send_header("Location", "/" + urllib.parse.quote(HTML_NAME))
            self.end_headers()
            return
        if self.path == "/api/ping":
            return self.send_json({"ok": True, "ytdlp": bool(YTDLP)})
        if self.path == "/api/rescan/status":
            with SCAN_LOCK:
                return self.send_json(dict(SCAN_STATE))
        if self.path == "/api/download/status":
            with DL_LOCK:
                st = dict(DL_STATE)
                st["available"] = bool(YTDLP)
                return self.send_json(st)
        if self.path == "/api/dupes":
            with LOCK:
                return self.send_json(find_dupes())
        rng = self.headers.get("Range")
        if not rng:
            return super().do_GET()
        # поддержка Range, чтобы в плеере работала перемотка
        path = self.translate_path(self.path)
        if not os.path.isfile(path):
            return self.send_error(404)
        size = os.path.getsize(path)
        m = re.match(r"bytes=(\d*)-(\d*)", rng)
        start = int(m[1]) if m and m[1] else 0
        end = int(m[2]) if m and m[2] else size - 1
        if m and not m[1] and m[2]:
            start, end = size - int(m[2]), size - 1
        end = min(end, size - 1)
        if start > end:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.end_headers()
            return
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        try:
            with open(path, "rb") as fh:
                fh.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = fh.read(min(1 << 20, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            pass

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            req = json.loads(self.rfile.read(n) or b"{}")
            if self.path == "/api/rescan":
                started = start_rescan_bg()
                return self.send_json({"started": started, "running": True})
            if self.path == "/api/download":
                try:
                    start_download_bg(
                        url=req.get("url", ""),
                        folder=req.get("folder", INBOX),
                        name=req.get("name", ""),
                        start=req.get("start", ""),
                        end=req.get("end", ""),
                        audio_only=bool(req.get("audio_only", False)),
                    )
                    return self.send_json({"started": True, "running": True})
                except ValueError as ve:
                    return self.send_json({"error": str(ve)}, 400)
                except RuntimeError as re_err:
                    return self.send_json({"error": str(re_err)}, 409)
            with LOCK:
                if self.path == "/api/reveal":
                    full = safe_path(req["p"])
                    subprocess.Popen(["explorer", "/select,", full])
                    return self.send_json({"ok": True})
                if self.path == "/api/open":
                    os.startfile(safe_path(req["p"]))
                    return self.send_json({"ok": True})
                if self.path == "/api/tags":
                    db = load_json(TAGS_FILE, {})
                    tags = sorted({t.strip().lower() for t in req["tags"] if t.strip()})
                    db.setdefault(req["p"], {"added": date.today().isoformat()})["tags"] = tags
                    save_json(TAGS_FILE, dict(sorted(db.items())))
                    return self.send_json(build_data(tags_db=db))
                if self.path == "/api/text":
                    db = load_json(TAGS_FILE, {})
                    db.setdefault(req["p"], {"added": date.today().isoformat()})["text"] = (req.get("text") or "").strip()
                    save_json(TAGS_FILE, dict(sorted(db.items())))
                    return self.send_json(build_data(tags_db=db))
                if self.path == "/api/retranscribe":
                    full = safe_path(req["p"])
                    t = transcribe(full)
                    if t is None:
                        return self.send_json({"error": "faster-whisper не установлен"}, 500)
                    db = load_json(TAGS_FILE, {})
                    db.setdefault(req["p"], {"added": date.today().isoformat()})["text"] = t
                    save_json(TAGS_FILE, dict(sorted(db.items())))
                    return self.send_json(build_data(tags_db=db))
                if self.path == "/api/dupes/ignore":
                    a, b = req.get("a", ""), req.get("b", "")
                    if not a or not b or a == b:
                        return self.send_json({"error": "Некорректная пара"}, 400)
                    ignored = load_ignored_dupes()
                    ignored.add(tuple(sorted((a, b))))
                    save_ignored_dupes(ignored)
                    return self.send_json({"ok": True, "ignored_count": len(ignored)})
                if self.path == "/api/delete":
                    src = safe_path(req["p"])
                    paths = [src] + [os.path.splitext(src)[0] + e for e in AUDIO_EXT
                                     if os.path.exists(os.path.splitext(src)[0] + e)
                                     and os.path.normcase(os.path.splitext(src)[0] + e) != os.path.normcase(src)]
                    to_recycle_bin(paths)
                    cache = load_json(CACHE_FILE, {})
                    db = load_json(TAGS_FILE, {})
                    removed_rels = {os.path.relpath(p, ROOT).replace(os.sep, "/") for p in paths}
                    for r in removed_rels:
                        info = cache.pop(r, None)
                        db.pop(r, None)
                        if info and info.get("thumb"):
                            still_used = any(c.get("thumb") == info["thumb"] for c in cache.values())
                            th_path = os.path.join(THUMBS, info["thumb"])
                            if not still_used and os.path.isfile(th_path):
                                try:
                                    os.remove(th_path)
                                except OSError:
                                    pass
                    save_json(CACHE_FILE, cache)
                    save_json(TAGS_FILE, dict(sorted(db.items())))
                    ignored = load_ignored_dupes()
                    cleaned = {p for p in ignored if p[0] not in removed_rels and p[1] not in removed_rels}
                    if len(cleaned) != len(ignored):
                        save_ignored_dupes(cleaned)
                    return self.send_json(build_data(cache, db))
                if self.path == "/api/move":
                    src = safe_path(req["p"])
                    folder = req["folder"].strip()
                    name = req.get("name", "").strip() or os.path.splitext(os.path.basename(src))[0]
                    if re.search(r'[<>:"/\\|?*]', folder + name) or not folder:
                        return self.send_json({"error": "Недопустимые символы в имени"}, 400)
                    ext = os.path.splitext(src)[1]
                    dst = safe_path(f"{folder}/{name}{ext}")
                    if os.path.exists(dst) and os.path.normcase(dst) != os.path.normcase(src):
                        return self.send_json({"error": "Файл с таким именем уже есть"}, 400)
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    pairs = [(src, dst)]
                    for e in AUDIO_EXT:  # тащим за видео его аудиодорожку
                        a = os.path.splitext(src)[0] + e
                        if os.path.exists(a) and os.path.normcase(a) != os.path.normcase(src):
                            pairs.append((a, os.path.splitext(dst)[0] + e))
                    cache = load_json(CACHE_FILE, {})
                    db = load_json(TAGS_FILE, {})
                    renames = {}
                    for s, d in pairs:
                        os.replace(s, d)
                        rs = os.path.relpath(s, ROOT).replace(os.sep, "/")
                        rd = os.path.relpath(d, ROOT).replace(os.sep, "/")
                        renames[rs] = rd
                        if rs in db:
                            db[rd] = db.pop(rs)
                        if rs in cache:
                            cache[rd] = cache.pop(rs)
                    save_json(CACHE_FILE, cache)
                    save_json(TAGS_FILE, dict(sorted(db.items())))
                    ignored = load_ignored_dupes()
                    updated_ignored = {tuple(sorted((renames.get(p[0], p[0]), renames.get(p[1], p[1])))) for p in ignored}
                    if updated_ignored != ignored:
                        save_ignored_dupes(updated_ignored)
                    data = build_data(cache, db)
                    data["moved"] = os.path.relpath(dst, ROOT).replace(os.sep, "/")
                    return self.send_json(data)
            self.send_json({"error": "unknown"}, 404)
        except Exception as e:
            self.send_json({"error": str(e)}, 500)


def serve():
    url = f"http://127.0.0.1:{PORT}/"
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        print("Каталог уже запущен, открываю его в браузере.")
        webbrowser.open(url)
        return
    print(f"Каталог открыт: {url}")
    print("Не закрывай это окно, пока пользуешься каталогом (Ctrl+C - выход).")
    webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not FFMPEG:
        print("ffmpeg не найден: превью и длительности не будут созданы.")
        print("Установи его командой:  python -m pip install imageio-ffmpeg")
    scan()
    if len(sys.argv) > 1 and sys.argv[1] == "serve":
        serve()
