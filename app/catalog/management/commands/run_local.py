"""Локальный запуск каталога для монтажа (используется в Каталог мемов.bat)."""
import threading
import webbrowser

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import connection

from catalog.services.local_pg import ensure_local_postgres_running
from catalog.services.worker import ensure_local_worker_started


class Command(BaseCommand):
    help = "Запускает локальный сервер каталога мемов с фоновым воркером и открывает браузер."

    def add_arguments(self, parser):
        parser.add_argument("--host", default="127.0.0.1")
        parser.add_argument("--port", type=int, default=8765)
        parser.add_argument("--no-browser", action="store_true")

    def handle(self, *args, **options):
        host = options["host"]
        port = options["port"]

        ensure_local_postgres_running()

        try:
            connection.ensure_connection()
        except Exception as exc:
            self.stderr.write(
                self.style.ERROR(
                    f"Не удалось подключиться к БД ({settings.DATABASES['default']['ENGINE']}): {exc}\n"
                    "Проверь файл .env (скопируй .env.example -> .env и укажи параметры PostgreSQL), "
                    "затем выполни: python manage.py migrate"
                )
            )
            raise SystemExit(1)

        if settings.AUTO_START_WORKER or settings.LOCAL_MODE:
            ensure_local_worker_started()

        url = f"http://{host}:{port}/"
        if not options["no_browser"]:
            threading.Timer(1.2, lambda: webbrowser.open(url)).start()

        self.stdout.write(self.style.SUCCESS(f"Каталог мемов запущен: {url} (LOCAL_MODE={settings.LOCAL_MODE})"))
        call_command("runserver", f"{host}:{port}", use_reloader=False)
