"""Тесты безопасности (P0) и критических исправлений стабильности (P1)."""
import json
import os
import socket
import tempfile
import time
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings

from catalog.models import Meme, TagGroup, fix_keyboard_layout
from catalog.serializers import serialize_meme
from catalog.services.downloader import parse_timecode
from catalog.services.media import (
    MAT_RE,
    delete_files_safe,
    probe,
    safe_join,
    sanitize_http_url,
    validate_hex_color,
    validate_public_url,
)
from catalog.services.scanner import scan_catalog
from catalog.services.worker import cleanup_stale_download_dirs

User = get_user_model()


class SecurityHardeningP0Tests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser("admin_sec", "admin@example.com", "StrongPass123!")
        self.groups = TagGroup.ensure_defaults()
        self.meme = Meme.objects.create(
            rel_path="2026/12/Clip.mp4",
            title="Clip",
            kind=Meme.Kind.VIDEO,
            ext=".mp4",
            size=100,
            duration=3.0,
            status=Meme.Status.APPROVED,
            added_at=date(2026, 12, 1),
        )
        self.meme.sync_tags(manual_tags=["тест"], auto_tags=[])

    def test_index_escapes_script_tag_in_initial_user_json(self):
        u = User.objects.create_user("xss_user", "x@example.com", "StrongPass123!")
        # Эмулируем поврежденное/невалидное поле email в БД с попыткой закрыть тег script
        User.objects.filter(pk=u.pk).update(email="</script><script>alert(1)</script>")
        self.client.force_login(u)
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        html = r.content.decode("utf-8")
        self.assertNotIn("</script><script>alert(1)</script>", html)
        self.assertIn("\\u003c/script\\u003e", html)

    def test_register_validates_email_and_rate_limit(self):
        r_bad = self.client.post(
            "/api/auth/register",
            data=json.dumps({"username": "gooduser", "password": "StrongPass123!", "email": "not-an-email</script>"}),
            content_type="application/json",
        )
        self.assertEqual(r_bad.status_code, 400)

        with override_settings(ENABLE_RATE_LIMIT=True, AUTH_RATE_LIMIT_PER_MIN=3):
            cache.clear()
            for _ in range(3):
                r = self.client.post(
                    "/api/auth/login",
                    data=json.dumps({"username": "nobody", "password": "wrong"}),
                    content_type="application/json",
                )
                self.assertEqual(r.status_code, 401)
            r_limited = self.client.post(
                "/api/auth/login",
                data=json.dumps({"username": "nobody", "password": "wrong"}),
                content_type="application/json",
            )
            self.assertEqual(r_limited.status_code, 429)

    def test_json_body_size_limit_and_non_dict_payload(self):
        self.client.force_login(self.admin)
        with override_settings(MAX_JSON_BODY_BYTES=128):
            big_payload = json.dumps({"text": "a" * 500})
            r = self.client.post(
                f"/api/admin/memes/{self.meme.id}/text",
                data=big_payload,
                content_type="application/json",
            )
            self.assertEqual(r.status_code, 413)

        # JSON-массив вместо объекта не должен вызывать 500
        r_arr = self.client.post(
            f"/api/admin/memes/{self.meme.id}/tags",
            data="[1, 2, 3]",
            content_type="application/json",
        )
        self.assertEqual(r_arr.status_code, 400)

        # Некорректные нечисловые ID в /api/admin/dupes/ignore -> 400, не 500
        r_dupe = self.client.post(
            "/api/admin/dupes/ignore",
            data=json.dumps({"a_id": "abc", "b_id": "def"}),
            content_type="application/json",
        )
        self.assertEqual(r_dupe.status_code, 400)

    def test_tag_group_color_validation_blocks_css_injection(self):
        self.client.force_login(self.admin)
        r_bad = self.client.post(
            "/api/admin/tag-groups",
            data=json.dumps({"name": "Плохая", "color": "red;width:0"}),
            content_type="application/json",
        )
        self.assertEqual(r_bad.status_code, 400)
        self.assertEqual(validate_hex_color("#ffb020"), "#ffb020")
        with self.assertRaises(ValueError):
            validate_hex_color("javascript:alert(1)")

    def test_source_url_sanitizes_javascript_scheme(self):
        self.meme.source_url = "javascript:alert(1)"
        self.meme.save(update_fields=["source_url"])
        self.assertEqual(sanitize_http_url("javascript:alert(1)"), "")
        self.assertEqual(sanitize_http_url("https://youtube.com/watch?v=1"), "https://youtube.com/watch?v=1")
        data = serialize_meme(self.meme, for_admin=True)
        self.assertEqual(data["source"], "")

    def test_safe_join_blocks_root_empty_null_and_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for bad in ("", ".", "..", "../outside.mp4", "a/../../outside.mp4", "a\x00b.mp4", "a\nb.mp4"):
                with self.assertRaises(ValueError, msg=bad):
                    safe_join(root, bad)
            ok = safe_join(root, "2026/12/ok.mp4")
            self.assertEqual(ok, (root / "2026/12/ok.mp4").resolve())

    def test_local_open_requires_bat_and_media_extension(self):
        self.client.force_login(self.admin)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bat = root / "2026" / "12" / "run.bat"
            bat.parent.mkdir(parents=True)
            bat.write_text("@echo off\n", encoding="utf-8")
            bad_meme = Meme.objects.create(
                rel_path="2026/12/run.bat",
                title="run",
                ext=".bat",
                status=Meme.Status.APPROVED,
            )
            with override_settings(MEMES_MEDIA_ROOT=root, LOCAL_MODE=True, LAUNCHED_VIA_BAT=False):
                r1 = self.client.post(f"/api/admin/memes/{bad_meme.id}/open", data="{}", content_type="application/json")
                self.assertEqual(r1.status_code, 403)
            with override_settings(MEMES_MEDIA_ROOT=root, LOCAL_MODE=True, LAUNCHED_VIA_BAT=True):
                r2 = self.client.post(f"/api/admin/memes/{bad_meme.id}/open", data="{}", content_type="application/json")
                self.assertEqual(r2.status_code, 403)

    def test_ssrf_blocks_dns_failure_nonstandard_port_creds_and_ipv4_mapped(self):
        with override_settings(LOCAL_MODE=False):
            # Учетные данные и нестандартные порты
            with self.assertRaises(ValueError):
                validate_public_url("https://user:pass@youtube.com/watch?v=1")
            with self.assertRaises(ValueError):
                validate_public_url("http://example.com:6379/")
            # 0.0.0.0 и IPv4-mapped IPv6
            with self.assertRaises(ValueError):
                validate_public_url("http://0.0.0.0/test")
            with self.assertRaises(ValueError):
                validate_public_url("http://[::ffff:127.0.0.1]/test")
            # Сбой DNS на сервере должен блокировать запрос
            with patch("catalog.services.media.socket.getaddrinfo", side_effect=socket.gaierror("fail")):
                with self.assertRaises(ValueError):
                    validate_public_url("https://nonexistent.invalid/video")

    def test_parse_timecode_rejects_infinity_and_nan(self):
        for bad in ("Infinity", "inf", "-inf", "NaN", "-5"):
            with self.assertRaises(ValueError, msg=bad):
                parse_timecode(bad)
        self.assertEqual(parse_timecode("1:30"), 90.0)

    def test_range_invalid_and_empty_file_and_nosniff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            f = root / "2026" / "12" / "Clip.mp4"
            f.parent.mkdir(parents=True)
            f.write_bytes(b"0123456789")
            with override_settings(MEMES_MEDIA_ROOT=root):
                r_ok = self.client.get(f"/media/memes/{self.meme.id}/stream")
                self.assertEqual(r_ok.status_code, 200)
                self.assertEqual(r_ok["X-Content-Type-Options"], "nosniff")
                self.assertEqual(r_ok["Accept-Ranges"], "bytes")
                for closer in getattr(r_ok, "_resource_closers", ()):
                    closer()

                # Суффикс больше размера файла -> 206 со start=0 (не краш!)
                r_suf = self.client.get(f"/media/memes/{self.meme.id}/stream", HTTP_RANGE="bytes=-999999")
                self.assertEqual(r_suf.status_code, 206)
                self.assertEqual(r_suf["Content-Range"], "bytes 0-9/10")
                self.assertEqual(b"".join(r_suf.streaming_content), b"0123456789")

                # Пустой диапазон bytes=- и bytes=-0 -> 416
                r_empty = self.client.get(f"/media/memes/{self.meme.id}/stream", HTTP_RANGE="bytes=-")
                self.assertEqual(r_empty.status_code, 416)
                r_zero = self.client.get(f"/media/memes/{self.meme.id}/stream", HTTP_RANGE="bytes=-0")
                self.assertEqual(r_zero.status_code, 416)


class CriticalBugsP1Tests(TestCase):
    def test_mat_regex_no_false_positives_and_catches_profanity(self):
        clean_phrases = [
            "Гнев - Головоломка, он себе не хозяин",
            "Бать, тебе нормально - Нормааально",
            "Неблагодари за это, неблагодарят",
            "Нажмёшь пробел, и тебе получше будет",
            "Ребёнок смотрит в небе на корабля и сабля",
            "Учебник про мебель и хлеба, не психуй и страхуй",
            "Нельзя оскорблять и употреблять",
        ]
        for phrase in clean_phrases:
            self.assertIsNone(MAT_RE.search(phrase), f"Ложное срабатывание MAT_RE на: {phrase!r}")

        profane_phrases = [
            "Ну чё, народ, погнали нахуй",
            "Это просто пиздец",
            "Тьфу, блядь",
            "Вот же тупая пизда",
            "Ёбаный в рот, да как так-то",
            "Колдун ебучий",
            "Сказочный долбоёб",
            "Адский сука треш",
            "Хватит мне пиздеть, заебало",
            "Испугались - обосрался",
            "В жопу науку",
        ]
        for phrase in profane_phrases:
            self.assertIsNotNone(MAT_RE.search(phrase), f"MAT_RE не поймал: {phrase!r}")

    def test_probe_handles_rotation_metadata(self):
        fake_proc = MagicMock(
            stderr=(
                "Duration: 00:00:05.50, start: 0.000000\n"
                "Stream #0:0(und): Video: h264, yuv420p, 1920x1080, 30 fps\n"
                "  Side data:\n"
                "    displaymatrix: rotation of -90.00 degrees\n"
                "Stream #0:1(und): Audio: aac, 48000 Hz\n"
            )
        )
        with (
            patch("catalog.services.media.find_ffmpeg", return_value="ffmpeg"),
            patch("catalog.services.media.subprocess.run", return_value=fake_proc),
        ):
            info = probe("vertical_phone.mp4")
        self.assertEqual(info["w"], 1080)
        self.assertEqual(info["h"], 1920)
        self.assertEqual(info["dur"], 5.5)

    def test_scanner_mass_wipe_safety_guard_and_force_override(self):
        for i in range(12):
            Meme.objects.create(
                rel_path=f"2026/12/meme_{i}.mp4",
                title=f"meme_{i}",
                kind=Meme.Kind.VIDEO,
                ext=".mp4",
                status=Meme.Status.APPROVED,
            )
        with tempfile.TemporaryDirectory() as tmp:
            empty_root = Path(tmp) / "media"
            empty_root.mkdir()
            with override_settings(MEMES_MEDIA_ROOT=empty_root, MEMES_THUMBS_ROOT=Path(tmp) / "thumbs"):
                with self.assertRaises(RuntimeError):
                    scan_catalog(run_whisper=False)
                self.assertEqual(Meme.objects.count(), 12)

                # При явном force_wipe=True очистка выполняется
                res = scan_catalog(run_whisper=False, force_wipe=True)
                self.assertEqual(res["removed"], 12)
                self.assertEqual(Meme.objects.count(), 0)

    def test_scanner_whisper_single_file_error_continues_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "media"
            d = root / "2026" / "12"
            d.mkdir(parents=True)
            (d / "a_broken.mp4").write_bytes(b"AAA")
            (d / "b_good.mp4").write_bytes(b"BBB")

            def fake_transcribe(full, timeout=300):
                if "a_broken" in str(full):
                    raise RuntimeError("corrupt audio stream")
                return "привет мир"

            with (
                override_settings(MEMES_MEDIA_ROOT=root, MEMES_THUMBS_ROOT=Path(tmp) / "thumbs"),
                patch("catalog.services.scanner.probe", return_value={"dur": 2.0, "w": 640, "h": 360}),
                patch("catalog.services.scanner.make_thumb", return_value=False),
                patch("catalog.services.scanner.transcribe", side_effect=fake_transcribe),
            ):
                res = scan_catalog(run_whisper=True)
            self.assertEqual(res["transcribed"], 1)
            m_good = Meme.objects.get(title="b_good")
            self.assertEqual(m_good.transcript, "привет мир")
            self.assertTrue(m_good.transcript_checked)
            m_bad = Meme.objects.get(title="a_broken")
            self.assertFalse(m_bad.transcript_checked)

    def test_delete_files_safe_moves_to_trash_on_server_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media_file = root / "sample.mp4"
            media_file.write_bytes(b"VIDEO")
            trash_root = root / "_trash"
            with override_settings(LOCAL_MODE=False, MEMES_TRASH_ROOT=trash_root):
                delete_files_safe([media_file])
            self.assertFalse(media_file.exists())
            trashed = list(trash_root.rglob("*sample.mp4"))
            self.assertEqual(len(trashed), 1)
            self.assertEqual(trashed[0].read_bytes(), b"VIDEO")

    def test_bidirectional_keyboard_layout_search(self):
        self.assertEqual(fix_keyboard_layout("ghbdtn"), "привет")
        self.assertEqual(fix_keyboard_layout("ьфкшщ"), "mario")

        m = Meme.objects.create(
            rel_path="2026/12/Mario.mp4",
            title="It's me, Mario",
            kind=Meme.Kind.VIDEO,
            ext=".mp4",
            status=Meme.Status.APPROVED,
        )
        m.sync_tags(manual_tags=[], auto_tags=[])

        r = self.client.get("/api/catalog?q=ьфкшщ")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertTrue(data["layout_fixed"])
        self.assertEqual([x["id"] for x in data["items"]], [m.id])

    def test_cleanup_stale_download_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            uploads = Path(tmp)
            old_dir = uploads / "_dl_old"
            fresh_dir = uploads / "_dl_fresh"
            other_dir = uploads / "pending"
            for d in (old_dir, fresh_dir, other_dir):
                d.mkdir()
            old_ts = time.time() - 10000
            os.utime(old_dir, (old_ts, old_ts))
            with override_settings(MEMES_UPLOADS_ROOT=uploads):
                removed = cleanup_stale_download_dirs(max_age_sec=3600)
            self.assertEqual(removed, 1)
            self.assertFalse(old_dir.exists())
            self.assertTrue(fresh_dir.exists())
            self.assertTrue(other_dir.exists())
