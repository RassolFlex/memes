"""Тесты очереди фоновых задач, SSRF-защиты, поиска дубликатов и трекинга переименований сканером."""
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from catalog.models import BackgroundTask, IgnoredDupePair, Meme
from catalog.services.dupes import find_duplicates
from catalog.services.media import validate_public_url
from catalog.services.scanner import scan_catalog
from catalog.services.worker import enqueue_task, recover_stale_tasks, run_worker_once


class WorkerDupesAndScannerTests(TestCase):
    def test_ssrf_url_validation(self):
        for bad in (
            "file:///etc/passwd",
            "ftp://example.com/a.mp4",
            "http://localhost:8000/secret",
            "http://127.0.0.1/admin",
            "http://192.168.1.5/video.mp4",
            "http://10.0.0.1/x",
            "http://metadata.internal/latest",
        ):
            with self.assertRaises(ValueError, msg=bad):
                validate_public_url(bad)

        # На сервере домен, резолвящийся в публичный IP, проходит
        with (
            override_settings(LOCAL_MODE=False),
            patch("catalog.services.media.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("142.250.74.206", 0))]),
        ):
            self.assertEqual(
                validate_public_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
                "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            )

        # На сервере домен, резолвящийся в 127.0.0.1, блокируется (DNS rebinding / SSRF)
        with (
            override_settings(LOCAL_MODE=False),
            patch("catalog.services.media.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 0))]),
        ):
            with self.assertRaises(ValueError):
                validate_public_url("https://evil.example.com/video")

        # В локальном режиме TUN/VPN fake-ip (198.18.x.x) не блокирует YouTube
        with (
            override_settings(LOCAL_MODE=True),
            patch("catalog.services.media.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("198.18.0.12", 0))]),
        ):
            self.assertEqual(
                validate_public_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
                "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            )

    def test_dupes_detection_and_ignore(self):
        m1 = Meme.objects.create(
            rel_path="2026/12/Мем один.mp4", title="Мем один",
            kind=Meme.Kind.VIDEO, ext=".mp4", size=50000, duration=5.0,
            dhash="0f0f0f0f0f0f0f0f", status=Meme.Status.APPROVED,
        )
        m2 = Meme.objects.create(
            rel_path="2026/12/Мем два.mp4", title="Мем два",
            kind=Meme.Kind.VIDEO, ext=".mp4", size=50000, duration=5.1,
            dhash="0f0f0f0f0f0f0f0e", status=Meme.Status.APPROVED,
        )
        res = find_duplicates()
        self.assertEqual(len(res["pairs"]), 1)
        self.assertEqual(res["pairs"][0]["reason"], "Одинаковый размер файла")

        IgnoredDupePair.add_pair(m1.id, m2.id)
        res2 = find_duplicates()
        self.assertEqual(len(res2["pairs"]), 0)
        self.assertEqual(res2["ignored_count"], 1)

    def test_worker_queue_and_stale_timeout_recovery(self):
        # Зависшая задача помечается failed
        stale = BackgroundTask.objects.create(
            task_type=BackgroundTask.TaskType.SCAN,
            status=BackgroundTask.Status.RUNNING,
            timeout_seconds=60,
            started_at=timezone.now() - timedelta(seconds=180),
        )
        self.assertEqual(recover_stale_tasks(), 1)
        stale.refresh_from_db()
        self.assertEqual(stale.status, BackgroundTask.Status.FAILED)

        # Выполнение задачи сканирования через воркер
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "2026" / "12").mkdir(parents=True)
            with override_settings(MEMES_MEDIA_ROOT=root, MEMES_THUMBS_ROOT=root / "_thumbs"):
                t = enqueue_task(BackgroundTask.TaskType.SCAN)
                done = run_worker_once()
                self.assertEqual(done.id, t.id)
                self.assertEqual(done.status, BackgroundTask.Status.DONE)
                self.assertEqual(done.percent, 100)

    def test_scanner_preserves_metadata_on_rename_and_move(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d1 = root / "2026" / "11"
            d2 = root / "2026" / "12"
            d1.mkdir(parents=True)
            d2.mkdir(parents=True)
            src = d1 / "Смешной ролик.mp4"
            src.write_bytes(b"UNIQUE_CONTENT_1234567890")

            with (
                override_settings(MEMES_MEDIA_ROOT=root, MEMES_THUMBS_ROOT=root / "_thumbs"),
                patch("catalog.services.scanner.probe", return_value={"dur": 4.0, "w": 1280, "h": 720}),
                patch("catalog.services.scanner.make_thumb", return_value=False),
            ):
                scan_catalog(run_whisper=False)
                meme = Meme.objects.get(title="Смешной ролик")
                self.assertEqual(meme.added_at.isoformat(), "2026-11-01")
                self.assertIn("не разобрано", meme.get_auto_tag_names())

                meme.source_url = "https://example.com/orig"
                meme.transcript = "привет мир"
                meme.save()
                meme.sync_tags(manual_tags=["смех"])
                self.assertNotIn("не разобрано", meme.get_auto_tag_names())

                # Переносим и переименовываем файл на диске
                dst = d2 / "Переименованный.mp4"
                src.rename(dst)

                res = scan_catalog(run_whisper=False)
                self.assertEqual(res["moved"], 1)
                self.assertEqual(Meme.objects.count(), 1)
                meme.refresh_from_db()
                self.assertEqual(meme.title, "Переименованный")
                self.assertEqual(meme.rel_path, "2026/12/Переименованный.mp4")
                self.assertEqual(meme.source_url, "https://example.com/orig")
                self.assertEqual(meme.transcript, "привет мир")
                self.assertEqual(meme.get_manual_tag_names(), ["смех"])
