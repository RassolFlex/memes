"""Тесты серверной фильтрации, поиска с автоисправлением раскладки, пагинации и Range-стриминга."""
import tempfile
from datetime import date, timedelta
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from catalog.models import Folder, Meme

User = get_user_model()


class CatalogSearchAndStreamingTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.media_root = Path(self.tmp.name)

        self.f1 = Folder.get_or_create_by_name("01 Приветствия и начало")
        self.f2 = Folder.get_or_create_by_name("03 Шок и пиздец")

        (self.media_root / self.f1.name).mkdir(parents=True)
        (self.media_root / self.f2.name).mkdir(parents=True)

        f1_path = self.media_root / self.f1.name / "Привет друг.mp4"
        f1_path.write_bytes(b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ")

        self.m1 = Meme.objects.create(
            rel_path=f"{self.f1.name}/Привет друг.mp4",
            folder=self.f1,
            title="Привет друг",
            kind=Meme.Kind.VIDEO,
            ext=".mp4",
            size=36,
            duration=2.0,
            width=1920,
            height=1080,
            orientation=Meme.Orientation.HORIZONTAL,
            transcript="здорова ёжик",
            status=Meme.Status.APPROVED,
            added_at=date.today(),
        )
        self.m1.sync_tags(manual_tags=["добро"], auto_tags=["короткий"])

        self.m2 = Meme.objects.create(
            rel_path=f"{self.f2.name}/Жесткий мат.mp4",
            folder=self.f2,
            title="Жесткий мат",
            kind=Meme.Kind.VIDEO,
            ext=".mp4",
            size=100,
            duration=15.0,
            width=720,
            height=1280,
            orientation=Meme.Orientation.VERTICAL,
            transcript="пиздец какой",
            status=Meme.Status.APPROVED,
            added_at=date.today() - timedelta(days=5),
        )
        self.m2.sync_tags(manual_tags=["эмоция"], auto_tags=["мат"])

        # Pending мем не должен попадать в публичный каталог
        self.user = User.objects.create_user("author", "a@example.com", "StrongPass123!")
        self.pending = Meme.objects.create(
            rel_path="pending/secret.mp4",
            is_in_uploads=True,
            folder=self.f1,
            title="Секретная загрузка",
            kind=Meme.Kind.VIDEO,
            ext=".mp4",
            size=10,
            uploaded_by=self.user,
            status=Meme.Status.PENDING,
        )
        self.pending.sync_tags(manual_tags=[], auto_tags=[])

    def test_search_normalization_and_layout_autofix(self):
        # Поиск по е/ё в расшифровке Whisper
        r = self.client.get("/api/catalog?q=ежик").json()
        self.assertEqual([x["id"] for x in r["items"]], [self.m1.id])

        # Поиск в неправильной английской раскладке: "ghbdtn" -> "привет"
        r2 = self.client.get("/api/catalog?q=ghbdtn").json()
        self.assertTrue(r2["layout_fixed"])
        self.assertEqual([x["id"] for x in r2["items"]], [self.m1.id])

    def test_filters_tristate_tags_and_pagination(self):
        # Исключить тег "мат"
        r = self.client.get("/api/catalog?exclude=мат").json()
        self.assertEqual([x["id"] for x in r["items"]], [self.m1.id])

        # Фильтр по ориентации и длительности
        r = self.client.get("/api/catalog?orient=v&dur=l").json()
        self.assertEqual([x["id"] for x in r["items"]], [self.m2.id])

        # Пагинация
        p1 = self.client.get("/api/catalog?page=1&page_size=1&sort=name").json()
        self.assertEqual(len(p1["items"]), 1)
        self.assertEqual(p1["total_filtered"], 2)
        self.assertEqual(p1["total_all"], 2)  # pending не учитывается
        self.assertTrue(p1["has_more"])

        p2 = self.client.get("/api/catalog?page=2&page_size=1&sort=name").json()
        self.assertEqual(len(p2["items"]), 1)
        self.assertFalse(p2["has_more"])
        self.assertNotEqual(p1["items"][0]["id"], p2["items"][0]["id"])

    def test_range_streaming_and_download_headers(self):
        with override_settings(MEMES_MEDIA_ROOT=self.media_root):
            # Полный ответ
            r_full = self.client.get(f"/media/memes/{self.m1.id}/stream")
            self.assertEqual(r_full.status_code, 200)
            self.assertEqual(r_full["Accept-Ranges"], "bytes")
            self.assertEqual(b"".join(r_full.streaming_content), b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ")
            for closer in getattr(r_full, "_resource_closers", ()):
                closer()

            # Частичный Range (206)
            r_part = self.client.get(f"/media/memes/{self.m1.id}/stream", HTTP_RANGE="bytes=10-15")
            self.assertEqual(r_part.status_code, 206)
            self.assertEqual(r_part["Content-Range"], "bytes 10-15/36")
            self.assertEqual(b"".join(r_part.streaming_content), b"ABCDEF")
            for closer in getattr(r_part, "_resource_closers", ()):
                closer()

            # Невалидный Range (416)
            r_bad = self.client.get(f"/media/memes/{self.m1.id}/stream", HTTP_RANGE="bytes=500-600")
            self.assertEqual(r_bad.status_code, 416)

            # Скачивание с Content-Disposition
            r_dl = self.client.get(f"/media/memes/{self.m1.id}/download")
            self.assertEqual(r_dl.status_code, 200)
            self.assertIn("attachment", r_dl["Content-Disposition"])
            for closer in getattr(r_dl, "_resource_closers", ()):
                closer()
