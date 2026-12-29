"""Отдельный процесс фонового воркера очереди задач (для запуска на сервере)."""
import signal
import threading

from django.core.management.base import BaseCommand

from catalog.services.worker import run_worker_once, worker_loop


class Command(BaseCommand):
    help = "Запускает фоновый воркер очереди задач (ffmpeg, Whisper, yt-dlp, обработки загрузок)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--once",
            action="store_true",
            help="Обработать одну задачу из очереди и выйти",
        )
        parser.add_argument(
            "--interval",
            type=float,
            default=1.0,
            help="Интервал опроса очереди в секундах (по умолчанию 1.0)",
        )

    def handle(self, *args, **options):
        if options["once"]:
            task = run_worker_once()
            if task:
                self.stdout.write(f"Задача #{task.id} завершена со статусом {task.status}")
            else:
                self.stdout.write("Очередь задач пуста")
            return

        stop_ev = threading.Event()

        def _stop(*_):
            self.stdout.write("Остановка воркера...")
            stop_ev.set()

        signal.signal(signal.SIGINT, _stop)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _stop)

        self.stdout.write(self.style.SUCCESS("Фоновый воркер запущен. Ctrl+C для остановки."))
        worker_loop(poll_interval=max(0.2, options["interval"]), stop_event=stop_ev)
