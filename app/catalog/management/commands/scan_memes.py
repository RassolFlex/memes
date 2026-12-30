"""CLI-команда сканирования каталога (используется в Обновить каталог.bat и cron)."""
from django.core.management.base import BaseCommand

from catalog.services.local_pg import ensure_local_postgres_running
from catalog.services.scanner import scan_catalog


class Command(BaseCommand):
    help = "Пересканировать медиа-папки, обновить превью, метаданные и речь Whisper в БД."

    def add_arguments(self, parser):
        parser.add_argument(
            "--no-whisper",
            action="store_true",
            help="Пропустить распознавание речи Whisper",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Разрешить массовое удаление записей при пустом/изменившемся каталоге media/",
        )

    def handle(self, *args, **options):
        ensure_local_postgres_running()
        scan_catalog(
            log=self.stdout.write,
            run_whisper=not options["no_whisper"],
            force_wipe=options["force"],
        )
