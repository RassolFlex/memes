"""Автозапуск локального кластера PostgreSQL (.pgdata), если он используется локально."""
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

from django.conf import settings


def _find_pg_ctl() -> str | None:
    exe = shutil.which("pg_ctl")
    if exe:
        return exe
    for ver in ("18", "17", "16", "15", "14"):
        cand = Path(rf"C:\Program Files\PostgreSQL\{ver}\bin\pg_ctl.exe")
        if cand.is_file():
            return str(cand)
    return None


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.6):
            return True
    except OSError:
        return False


def _is_pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
            return True
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _cleanup_stale_pid(pgdata: Path):
    """Удаляет зависший postmaster.pid, если процесс из него уже точно не существует."""
    pid_file = pgdata / "postmaster.pid"
    if not pid_file.is_file():
        return
    try:
        first_line = pid_file.read_text(encoding="utf-8", errors="ignore").splitlines()[0].strip()
        pid = int(first_line)
    except (IndexError, ValueError, OSError):
        return
    if not _is_pid_running(pid):
        try:
            pid_file.unlink(missing_ok=True)
        except OSError:
            pass


def ensure_local_postgres_running(timeout_sec: int = 90) -> bool:
    """Если проект настроен на локальный PostgreSQL и существует .pgdata - запускает его."""
    db = settings.DATABASES.get("default", {})
    if "postgresql" not in str(db.get("ENGINE", "")):
        return False
    host = db.get("HOST") or "127.0.0.1"
    if host not in ("127.0.0.1", "localhost"):
        return False
    port = int(db.get("PORT") or 5432)
    if _port_open(host, port):
        return True

    pgdata = Path(settings.BASE_DIR) / ".pgdata"
    if not (pgdata / "PG_VERSION").is_file():
        return False

    pg_ctl = _find_pg_ctl()
    if not pg_ctl:
        return False

    _cleanup_stale_pid(pgdata)

    log_dir = Path(settings.BASE_DIR) / "_catalog"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "postgres.log"

    # На Windows используем DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP (без CREATE_NO_WINDOW!),
    # чтобы Ctrl+C или закрытие окна батника НЕ убивало локальный PostgreSQL (0xC000013A).
    flags = (0x00000008 | 0x00000200) if os.name == "nt" else 0
    try:
        r = subprocess.run(
            [pg_ctl, "-D", ".pgdata", "-l", str(log_file), "-w", "-t", str(timeout_sec), "start"],
            cwd=str(settings.BASE_DIR),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=flags,
            timeout=timeout_sec + 5,
        )
        if r.returncode == 0 or _port_open(host, port):
            return True
    except subprocess.TimeoutExpired:
        # Даже если pg_ctl не успел вернуть статус, проверим, поднялся ли порт
        for _ in range(10):
            if _port_open(host, port):
                return True
            time.sleep(0.5)
    return _port_open(host, port)
