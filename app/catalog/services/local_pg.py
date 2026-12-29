"""Автозапуск локального кластера PostgreSQL (.pgdata), если он используется локально."""
import os
import shutil
import socket
import subprocess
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


def ensure_local_postgres_running() -> bool:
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

    log_dir = Path(settings.BASE_DIR) / "_catalog"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "postgres.log"
    flags = (0x08000000 | 0x00000008) if os.name == "nt" else 0  # CREATE_NO_WINDOW | DETACHED_PROCESS
    r = subprocess.run(
        [pg_ctl, "-D", ".pgdata", "-l", str(log_file), "-w", "start"],
        cwd=str(settings.BASE_DIR),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=flags,
        timeout=20,
    )
    return r.returncode == 0 or _port_open(host, port)
