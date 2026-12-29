"""Тесты типизированных тегов (TagGroup), управления тегами/группами на сайте и помесячного хранилища media/YYYY/MM/."""
import io
import json
import tempfile
from datetime import date
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings

from catalog.models import Meme, Tag, TagGroup
from catalog.services.media import allocate_monthly_path

User = get_user_model()


class TypedTagsAndMonthlyStorageTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("boss", "boss@example.com", "StrongPass123!")
        self.staff = User.objects.create_user("mod", "mod@example.com", "StrongPass123!", is_staff=True)
        self.groups = TagGroup.ensure_defaults()
        self.meme = Meme.objects.create(
            rel_path="2026/12/Тестовый мем.mp4",
            title="Тестовый мем",
            kind=Meme.Kind.VIDEO,
            ext=".mp4",
            size=1024,
            status=Meme.Status.APPROVED,
            added_at=date(2026, 12, 15),
        )
        self.meme.sync_tags(manual_tags=[], auto_tags=[])

    def test_unsorted_auto_tag_syncs_with_manual_tags(self):
        # Без ручных тегов автоматически висит "не разобрано"
        self.assertIn("не разобрано", self.meme.get_auto_tag_names())

        # Добавили ручной тег с выбором группы -> "не разобрано" исчезло, тег попал в выбранную группу
        self.client.force_login(self.staff)
        r = self.client.post(
            f"/api/admin/memes/{self.meme.id}/tags",
            data=json.dumps({
                "tags": ["коты"],
                "new_tag_group_id": self.groups["mood"].id,
            }),
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("не разобрано", self.meme.get_auto_tag_names())
        tag_cats = Tag.objects.get(name="коты")
        self.assertEqual(tag_cats.group_id, self.groups["mood"].id)

        # Убрали все ручные теги -> "не разобрано" вернулось
        r2 = self.client.post(
            f"/api/admin/memes/{self.meme.id}/tags",
            data=json.dumps({"tags": []}),
            content_type="application/json",
        )
        self.assertEqual(r2.status_code, 200)
        self.assertIn("не разобрано", self.meme.get_auto_tag_names())

    def test_staff_can_manage_tag_groups_and_tags_inline(self):
        self.client.force_login(self.staff)

        # 1) Создаем новую группу тегов
        r_grp = self.client.post(
            "/api/admin/tag-groups",
            data=json.dumps({
                "name": "Персонажи",
                "color": "#ff66cc",
                "sort_order": 25,
                "show_in_sidebar": True,
                "is_system": False,
            }),
            content_type="application/json",
        )
        self.assertEqual(r_grp.status_code, 201)
        grp_id = r_grp.json()["group"]["id"]
        self.assertEqual(r_grp.json()["group"]["slug"], "personazhi")

        # 2) Создаем тег в новой группе и привязываем к мему
        r_tag = self.client.post(
            "/api/admin/tags",
            data=json.dumps({"name": "траволта", "group_id": grp_id}),
            content_type="application/json",
        )
        self.assertEqual(r_tag.status_code, 201)
        tag_id = r_tag.json()["tag"]["id"]
        self.meme.sync_tags(manual_tags=["траволта"])

        # 3) Переименовываем тег и перекидываем его в другую группу -> search_text обновляется
        r_upd = self.client.post(
            f"/api/admin/tags/{tag_id}",
            data=json.dumps({"name": "джон траволта", "group_id": self.groups["source"].id}),
            content_type="application/json",
        )
        self.assertEqual(r_upd.status_code, 200)
        self.assertEqual(r_upd.json()["tag"]["group_slug"], "source")

        # Поиск сразу находит мем по новому имени тега
        search = self.client.get("/api/catalog?q=джон").json()
        self.assertEqual([x["id"] for x in search["items"]], [self.meme.id])

        # 4) Обновляем группу (переименовываем)
        r_gupd = self.client.post(
            f"/api/admin/tag-groups/{grp_id}",
            data=json.dumps({"name": "Герои", "sort_order": 15}),
            content_type="application/json",
        )
        self.assertEqual(r_gupd.status_code, 200)
        self.assertEqual(r_gupd.json()["group"]["name"], "Герои")

        # 5) Удаляем группу -> теги внутри не удаляются, а переносятся в "topic"
        t2 = Tag.objects.create(name="шрек", group_id=grp_id)
        r_gdel = self.client.post(f"/api/admin/tag-groups/{grp_id}/delete", data="{}", content_type="application/json")
        self.assertEqual(r_gdel.status_code, 200)
        t2.refresh_from_db()
        self.assertEqual(t2.group.slug, "topic")

        # 6) Удаляем тег -> search_text мема пересобирается
        r_tdel = self.client.post(f"/api/admin/tags/{tag_id}/delete", data="{}", content_type="application/json")
        self.assertEqual(r_tdel.status_code, 200)
        self.assertFalse(Tag.objects.filter(pk=tag_id).exists())
        search_after = self.client.get("/api/catalog?q=джон").json()
        self.assertEqual(search_after["items"], [])

    def test_monthly_path_allocation_and_storage_migration_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media_root = root / "media"

            # Проверяем генерацию уникальных имен при коллизии в одном месяце
            p1, rel1 = allocate_monthly_path(media_root, "Кот", ".mp4", dt=date(2026, 12, 1))
            p1.write_bytes(b"1")
            p2, rel2 = allocate_monthly_path(media_root, "Кот", ".mp4", dt=date(2026, 12, 2))
            self.assertEqual(rel1, "2026/12/Кот.mp4")
            self.assertEqual(rel2, "2026/12/Кот (2).mp4")

            # Проверяем перенос старых папок в media/YYYY/MM/ вместе с парным .m4a и удалением пустой папки
            old_dir = root / "Смех и ирония"
            old_dir.mkdir()
            (old_dir / "Клип.mp4").write_bytes(b"VIDEO_BYTES")
            (old_dir / "Клип.m4a").write_bytes(b"AUDIO_BYTES")

            legacy_meme = Meme.objects.create(
                rel_path="Смех и ирония/Клип.mp4",
                audio_rel_path="Смех и ирония/Клип.m4a",
                title="Клип",
                kind=Meme.Kind.VIDEO,
                ext=".mp4",
                added_at=date(2023, 6, 1),
                status=Meme.Status.APPROVED,
            )

            out = io.StringIO()
            with (
                override_settings(MEMES_MEDIA_ROOT=media_root),
                patch("catalog.management.commands.migrate_to_monthly_storage.ensure_local_postgres_running"),
            ):
                call_command("migrate_to_monthly_storage", source_root=str(root), stdout=out)

            legacy_meme.refresh_from_db()
            self.assertEqual(legacy_meme.rel_path, "2023/06/Клип.mp4")
            self.assertEqual(legacy_meme.audio_rel_path, "2023/06/Клип.m4a")
            self.assertTrue((media_root / "2023/06/Клип.mp4").is_file())
            self.assertTrue((media_root / "2023/06/Клип.m4a").is_file())
            self.assertFalse(old_dir.exists())
