"""Тесты пользовательских загрузок, лимитов и цикла премодерации."""
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from catalog.models import BackgroundTask, Folder, Meme

User = get_user_model()


class UploadsAndModerationTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.media_root = self.root / "media"
        self.uploads_root = self.root / "uploads"
        self.thumbs_root = self.root / "thumbs"
        self.media_root.mkdir()
        self.uploads_root.mkdir()
        self.thumbs_root.mkdir()

        self.admin = User.objects.create_superuser("admin1", "a@example.com", "StrongPass123!")
        self.u1 = User.objects.create_user("user1", "u1@example.com", "StrongPass123!")
        self.u2 = User.objects.create_user("user2", "u2@example.com", "StrongPass123!")
        self.f_inbox = Folder.get_or_create_by_name("00 Новые (разобрать)")
        self.f_fun = Folder.get_or_create_by_name("09 Смех и ирония")

    def test_upload_validation_rejects_bad_ext_and_oversize(self):
        self.client.force_login(self.u1)
        with override_settings(
            MEMES_MEDIA_ROOT=self.media_root,
            MEMES_UPLOADS_ROOT=self.uploads_root,
            MAX_UPLOAD_SIZE_BYTES=100,
            MAX_UPLOAD_SIZE_MB=1,
        ):
            bad_ext = SimpleUploadedFile("virus.exe", b"MZ12345")
            r = self.client.post("/api/uploads", {"file": bad_ext})
            self.assertEqual(r.status_code, 400)

            too_big = SimpleUploadedFile("clip.mp4", b"x" * 200)
            r2 = self.client.post("/api/uploads", {"file": too_big})
            self.assertEqual(r2.status_code, 400)

    def test_full_premoderation_approve_and_access_control(self):
        fake_probe = {"dur": 4.5, "w": 1280, "h": 720, "has_video": True, "has_audio": True}
        with (
            override_settings(
                MEMES_MEDIA_ROOT=self.media_root,
                MEMES_UPLOADS_ROOT=self.uploads_root,
                MEMES_THUMBS_ROOT=self.thumbs_root,
            ),
            patch("catalog.services.uploads.find_ffmpeg", return_value="ffmpeg"),
            patch("catalog.services.uploads.probe", return_value=fake_probe),
        ):
            # 1) Пользователь загружает видео
            self.client.force_login(self.u1)
            f = SimpleUploadedFile("cat_laugh.mp4", b"FAKE_MP4_DATA_12345", content_type="video/mp4")
            r = self.client.post("/api/uploads", {
                "file": f,
                "title": "Кот смеется - Интернет",
                "folder": self.f_inbox.name,
                "tags": "кот, смех",
            })
            self.assertEqual(r.status_code, 201)
            meme_id = r.json()["item"]["id"]
            self.assertEqual(r.json()["item"]["status"], Meme.Status.PENDING)
            self.assertTrue(BackgroundTask.objects.filter(task_type=BackgroundTask.TaskType.PROCESS_UPLOAD).exists())

            # 2) В публичном каталоге pending НЕ виден
            self.assertEqual(self.client.get("/api/catalog").json()["total_all"], 0)

            # 3) Автор видит в "Моих загрузках" и может стримить свой pending-файл
            mine = self.client.get("/api/uploads/mine").json()["items"]
            self.assertEqual([x["id"] for x in mine], [meme_id])
            r_stream_owner = self.client.get(f"/media/memes/{meme_id}/stream")
            self.assertEqual(r_stream_owner.status_code, 200)
            for closer in getattr(r_stream_owner, "_resource_closers", ()):
                closer()

            # 4) Другой обычный пользователь НЕ может стримить чужой pending-файл и не может его удалить
            self.client.force_login(self.u2)
            self.assertEqual(self.client.get(f"/media/memes/{meme_id}/stream").status_code, 403)
            self.assertEqual(self.client.post(f"/api/uploads/{meme_id}/cancel").status_code, 403)

            # 5) Админ видит в очереди модерации и одобряет с переносом в "09 Смех и ирония"
            self.client.force_login(self.admin)
            mod_list = self.client.get("/api/admin/moderation").json()
            self.assertEqual(mod_list["pending_count"], 1)
            self.assertEqual(mod_list["items"][0]["uploaded_by"], "user1")

            r_app = self.client.post(
                f"/api/admin/moderation/{meme_id}/approve",
                data=json.dumps({
                    "folder": self.f_fun.name,
                    "name": "Смеющийся кот - Мем",
                    "tags": ["кот", "мем"],
                    "text": "хахаха",
                }),
                content_type="application/json",
            )
            self.assertEqual(r_app.status_code, 200)
            self.assertEqual(r_app.json()["pending_count"], 0)

            meme = Meme.objects.get(pk=meme_id)
            self.assertEqual(meme.status, Meme.Status.APPROVED)
            self.assertFalse(meme.is_in_uploads)
            self.assertEqual(meme.folder, self.f_fun)
            self.assertTrue((self.media_root / meme.rel_path).is_file())

            # 6) Теперь файл виден всем в публичном каталоге, и автор уже не может отменить одобренный мем
            self.client.force_login(self.u1)
            cat = self.client.get("/api/catalog").json()
            self.assertEqual([x["id"] for x in cat["items"]], [meme_id])
            self.assertEqual(self.client.post(f"/api/uploads/{meme_id}/cancel").status_code, 403)

    def test_reject_and_author_cancel(self):
        fake_probe = {"dur": 3.0, "w": 640, "h": 480, "has_video": True, "has_audio": False}
        with (
            override_settings(
                MEMES_MEDIA_ROOT=self.media_root,
                MEMES_UPLOADS_ROOT=self.uploads_root,
                MEMES_THUMBS_ROOT=self.thumbs_root,
            ),
            patch("catalog.services.uploads.find_ffmpeg", return_value="ffmpeg"),
            patch("catalog.services.uploads.probe", return_value=fake_probe),
        ):
            self.client.force_login(self.u1)
            f = SimpleUploadedFile("bad_clip.mp4", b"DATA", content_type="video/mp4")
            meme_id = self.client.post("/api/uploads", {"file": f}).json()["item"]["id"]

            # Админ отклоняет с комментарием
            self.client.force_login(self.admin)
            r_rej = self.client.post(
                f"/api/admin/moderation/{meme_id}/reject",
                data=json.dumps({"note": "Плохое качество видео"}),
                content_type="application/json",
            )
            self.assertEqual(r_rej.status_code, 200)

            # Автор видит причину и удаляет свою отклоненную заявку
            self.client.force_login(self.u1)
            mine = self.client.get("/api/uploads/mine").json()["items"]
            self.assertEqual(mine[0]["status"], Meme.Status.REJECTED)
            self.assertEqual(mine[0]["moderation_note"], "Плохое качество видео")

            r_cancel = self.client.post(f"/api/uploads/{meme_id}/cancel")
            self.assertEqual(r_cancel.status_code, 200)
            self.assertFalse(Meme.objects.filter(pk=meme_id).exists())
