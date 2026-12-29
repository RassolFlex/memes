"""Тесты авторизации, ролей и строгого скрытия админских полей и операций."""
import json
from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from catalog.models import Meme, Tag, TagGroup

User = get_user_model()


class PermissionsAndAuthTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("boss", "boss@example.com", "StrongPass123!")
        self.regular = User.objects.create_user("viewer", "viewer@example.com", "StrongPass123!")
        self.groups = TagGroup.ensure_defaults()
        self.meme = Meme.objects.create(
            rel_path="2026/12/Test Meme.mp4",
            title="Test Meme",
            kind=Meme.Kind.VIDEO,
            ext=".mp4",
            size=1024,
            duration=4.2,
            width=1920,
            height=1080,
            orientation=Meme.Orientation.HORIZONTAL,
            audio_rel_path="2026/12/Test Meme.wav",
            source_url="https://www.youtube.com/watch?v=secret_admin_source",
            status=Meme.Status.APPROVED,
            added_at=date.today(),
        )
        self.meme.sync_tags(manual_tags=["шок"], auto_tags=[])
        self.tag_shock = Tag.objects.get(name="шок")

    def test_register_login_logout_flow(self):
        r = self.client.post(
            "/api/auth/register",
            data=json.dumps({"username": "new_user1", "password": "MyPassword99!", "email": "u@example.com"}),
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 201)
        data = r.json()
        self.assertTrue(data["user"]["authenticated"])
        self.assertFalse(data["user"]["is_admin"])
        self.assertEqual(data["user"]["role"], "user")

        me = self.client.get("/api/auth/me").json()
        self.assertEqual(me["user"]["username"], "new_user1")
        self.assertNotIn("pending_moderation_count", me)

        # Выход
        r = self.client.post("/api/auth/logout", data="{}", content_type="application/json")
        self.assertEqual(r.status_code, 200)
        me = self.client.get("/api/auth/me").json()
        self.assertFalse(me["user"]["authenticated"])

        # Вход
        r = self.client.post(
            "/api/auth/login",
            data=json.dumps({"username": "new_user1", "password": "MyPassword99!"}),
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["user"]["authenticated"])

    def test_admin_fields_hidden_from_guest_and_regular_user(self):
        # Гость
        item_guest = self.client.get("/api/catalog").json()["items"][0]
        for secret_key in ("source", "rel_path", "full_path", "audio_name", "moderated_by", "is_in_uploads"):
            self.assertNotIn(secret_key, item_guest)

        # Обычный пользователь
        self.client.force_login(self.regular)
        item_user = self.client.get("/api/catalog").json()["items"][0]
        for secret_key in ("source", "rel_path", "full_path", "audio_name", "moderated_by", "is_in_uploads"):
            self.assertNotIn(secret_key, item_user)
        rand_user = self.client.get("/api/catalog/random").json()["item"]
        self.assertNotIn("source", rand_user)
        self.assertNotIn("rel_path", rand_user)

        # Админ видит source и служебные пути
        self.client.force_login(self.admin)
        item_admin = self.client.get("/api/catalog").json()["items"][0]
        self.assertEqual(item_admin["source"], "https://www.youtube.com/watch?v=secret_admin_source")
        self.assertEqual(item_admin["rel_path"], "2026/12/Test Meme.mp4")
        self.assertEqual(item_admin["audio_name"], "Test Meme.wav")

    def test_admin_endpoints_reject_guests_and_regular_users(self):
        post_endpoints = [
            (f"/api/admin/memes/{self.meme.id}/tags", {"tags": ["a"]}),
            (f"/api/admin/memes/{self.meme.id}/text", {"text": "abc"}),
            (f"/api/admin/memes/{self.meme.id}/retranscribe", {}),
            (f"/api/admin/memes/{self.meme.id}/rename", {"name": "New"}),
            (f"/api/admin/memes/{self.meme.id}/delete", {}),
            ("/api/admin/tag-groups", {"name": "Хак"}),
            (f"/api/admin/tag-groups/{self.groups['mood'].id}", {"name": "Хак"}),
            (f"/api/admin/tag-groups/{self.groups['mood'].id}/delete", {}),
            ("/api/admin/tags", {"name": "новый"}),
            (f"/api/admin/tags/{self.tag_shock.id}", {"name": "другой"}),
            (f"/api/admin/tags/{self.tag_shock.id}/delete", {}),
            ("/api/admin/rescan", {}),
            ("/api/admin/download", {"url": "https://www.youtube.com/watch?v=123"}),
            ("/api/admin/dupes/ignore", {"a_id": 1, "b_id": 2}),
            (f"/api/admin/moderation/{self.meme.id}/approve", {}),
            (f"/api/admin/moderation/{self.meme.id}/reject", {"note": "no"}),
        ]
        get_endpoints = ["/api/admin/tasks", "/api/admin/dupes", "/api/admin/moderation", "/api/admin/tag-groups"]

        # Гость -> 401
        for url, payload in post_endpoints:
            r = self.client.post(url, data=json.dumps(payload), content_type="application/json")
            self.assertEqual(r.status_code, 401, f"Guest POST {url}")
        for url in get_endpoints:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 401, f"Guest GET {url}")

        # Обычный пользователь -> 403
        self.client.force_login(self.regular)
        for url, payload in post_endpoints:
            r = self.client.post(url, data=json.dumps(payload), content_type="application/json")
            self.assertEqual(r.status_code, 403, f"User POST {url}")
        for url in get_endpoints:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 403, f"User GET {url}")

    @override_settings(LOCAL_MODE=False)
    def test_local_os_endpoints_blocked_when_local_mode_false(self):
        self.client.force_login(self.admin)
        r1 = self.client.post(f"/api/admin/memes/{self.meme.id}/reveal", data="{}", content_type="application/json")
        r2 = self.client.post(f"/api/admin/memes/{self.meme.id}/open", data="{}", content_type="application/json")
        self.assertEqual(r1.status_code, 403)
        self.assertEqual(r2.status_code, 403)

    def test_index_and_django_admin_render(self):
        r_home = self.client.get("/")
        self.assertEqual(r_home.status_code, 200)
        self.assertContains(r_home, "Каталог")

        self.client.force_login(self.admin)
        r_admin = self.client.get("/admin/catalog/meme/")
        self.assertEqual(r_admin.status_code, 200)
        self.assertContains(r_admin, "Test Meme")

        r_tg_admin = self.client.get("/admin/catalog/taggroup/")
        self.assertEqual(r_tg_admin.status_code, 200)
        self.assertContains(r_tg_admin, "Настроение")

        r_t_admin = self.client.get("/admin/catalog/tag/")
        self.assertEqual(r_t_admin.status_code, 200)
        self.assertContains(r_t_admin, "шок")

        # Обычный пользователь не пускается в Django Admin
        self.client.force_login(self.regular)
        r_user_admin = self.client.get("/admin/catalog/meme/")
        self.assertEqual(r_user_admin.status_code, 302)
