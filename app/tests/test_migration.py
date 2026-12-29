"""Тесты миграции данных из старых JSON (_catalog/cache.json, tags.json, dupes_ignore.json)."""
import json
import tempfile
from pathlib import Path

from django.conf import settings
from django.test import TestCase

from catalog.management.commands.migrate_legacy_json import import_legacy_json
from catalog.models import Folder, IgnoredDupePair, Meme


class LegacyJsonMigrationTests(TestCase):
    def test_synthetic_migration_is_lossless_and_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = root / "_catalog"
            legacy.mkdir()
            (root / "00 Новые (разобрать)").mkdir()
            (root / "03 Шок и пиздец").mkdir()

            cache = {
                "03 Шок и пиздец/Охуеть [GS].mp4": {
                    "dur": 2.5, "w": 1920, "h": 1080, "size": 123456,
                    "mtime": 1700000000, "thumb": "abc.jpg", "dhash": "0011223344556677",
                },
                "03 Шок и пиздец/Охуеть [GS].wav": {
                    "dur": 2.5, "size": 22222, "mtime": 1700000000,
                },
                "00 Новые (разобрать)/Звук крика.mp3": {
                    "dur": 25.0, "size": 55555, "mtime": 1700000001,
                },
            }
            tags = {
                "03 Шок и пиздец/Охуеть [GS].mp4": {
                    "tags": ["реакция", "классика"],
                    "added": "2024-05-10",
                    "size": 123456,
                    "text": "вот это да",
                    "source": "https://www.youtube.com/watch?v=test123",
                },
                "00 Новые (разобрать)/Звук крика.mp3": {
                    "tags": ["крик"],
                    "added": "2025-01-15",
                    "size": 55555,
                    "text": "ну бля",
                },
            }
            dupes = [
                ["03 Шок и пиздец/Охуеть [GS].mp4", "00 Новые (разобрать)/Звук крика.mp3"],
            ]
            (legacy / "cache.json").write_text(json.dumps(cache), encoding="utf-8")
            (legacy / "tags.json").write_text(json.dumps(tags), encoding="utf-8")
            (legacy / "dupes_ignore.json").write_text(json.dumps(dupes), encoding="utf-8")

            res1 = import_legacy_json(legacy_dir=legacy, media_root=root)
            self.assertEqual(res1["memes_created"], 2)  # парный .wav прикреплен к видео
            self.assertEqual(res1["ignored_dupes_imported"], 1)

            vid = Meme.objects.get(rel_path="03 Шок и пиздец/Охуеть [GS].mp4")
            self.assertEqual(vid.audio_rel_path, "03 Шок и пиздец/Охуеть [GS].wav")
            self.assertEqual(vid.source_url, "https://www.youtube.com/watch?v=test123")
            self.assertEqual(vid.orientation, Meme.Orientation.HORIZONTAL)
            self.assertEqual(vid.added_at.isoformat(), "2024-05-10")
            self.assertEqual(vid.get_manual_tag_names(), ["классика", "реакция"])
            auto_v = set(vid.get_auto_tag_names())
            self.assertTrue({"мат", "гринскрин", "короткий", "есть аудиодорожка"}.issubset(auto_v))

            aud = Meme.objects.get(rel_path="00 Новые (разобрать)/Звук крика.mp3")
            self.assertEqual(aud.kind, Meme.Kind.AUDIO)
            auto_a = set(aud.get_auto_tag_names())
            self.assertTrue({"мат", "только звук", "длинный", "не разобрано"}.issubset(auto_a))
            self.assertEqual(IgnoredDupePair.objects.count(), 1)

            # Повторный запуск идемпотентен
            res2 = import_legacy_json(legacy_dir=legacy, media_root=root)
            self.assertEqual(res2["memes_created"], 0)
            self.assertEqual(Meme.objects.count(), 2)
            self.assertEqual(IgnoredDupePair.objects.count(), 1)

    def test_real_catalog_json_migration_succeeds(self):
        """Проверяет реальный перенос _catalog/cache.json и tags.json текущего проекта."""
        legacy = Path(settings.MEMES_LEGACY_DIR)
        if not (legacy / "tags.json").is_file():
            self.skipTest("Локальные JSON-файлы каталога отсутствуют")
        res = import_legacy_json(legacy_dir=legacy, media_root=Path(settings.MEMES_MEDIA_ROOT))
        self.assertGreater(res["memes_created"], 0)
        self.assertGreater(Folder.objects.count(), 0)
        self.assertTrue(Meme.objects.filter(source_url__startswith="http").exists())

    def test_strip_folder_number_prefixes_migration(self):
        import importlib
        from django.apps import apps as django_apps

        f = Folder.objects.create(name="03 Шок и пиздец", slug="03-shok-i-pizdets", sort_order=3, is_inbox=False)
        f_in = Folder.objects.create(name="00 Новые (разобрать)", slug="00-novye-razobrat", sort_order=0, is_inbox=False)
        m = Meme.objects.create(
            rel_path="03 Шок и пиздец/Ролик.mp4",
            audio_rel_path="03 Шок и пиздец/Ролик.wav",
            folder=f,
            title="Ролик",
            kind=Meme.Kind.VIDEO,
            ext=".mp4",
            status=Meme.Status.APPROVED,
        )

        mig = importlib.import_module("catalog.migrations.0005_strip_folder_number_prefixes")
        mig.strip_folder_prefixes(django_apps, None)

        f.refresh_from_db()
        f_in.refresh_from_db()
        m.refresh_from_db()
        self.assertEqual(f.name, "Шок и пиздец")
        self.assertEqual(f.slug, "shok-i-pizdets")
        self.assertEqual(f.sort_order, 3)
        self.assertEqual(f_in.name, "Новые (разобрать)")
        self.assertEqual(f_in.slug, "novye-razobrat")
        self.assertTrue(f_in.is_inbox)
        self.assertEqual(m.rel_path, "Шок и пиздец/Ролик.mp4")
        self.assertEqual(m.audio_rel_path, "Шок и пиздец/Ролик.wav")
