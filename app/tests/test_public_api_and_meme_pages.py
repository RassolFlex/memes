"""Тесты отдельных страниц мемов (/memes/<id>-<slug>/) и публичного read-only GET API (/api/v1/...)."""
import importlib
import json
from datetime import date, timedelta
from urllib.parse import urlparse

from django.apps import apps as django_apps
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.utils import timezone

from catalog.models import Folder, Meme, slugify_ru

User = get_user_model()

FORBIDDEN_PUBLIC_FIELDS = (
    "source",
    "source_url",
    "rel_path",
    "full_path",
    "audio_rel_path",
    "audio_name",
    "moderated_by",
    "moderated_at",
    "moderation_note",
    "is_in_uploads",
    "uploaded_by",
)


class PublicApiAndMemePagesTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("boss", "boss@example.com", "StrongPass123!")
        self.author = User.objects.create_user("author", "author@example.com", "StrongPass123!")
        self.other_user = User.objects.create_user("viewer", "viewer@example.com", "StrongPass123!")

        self.f_greet = Folder.get_or_create_by_name("Приветствия и начало")
        self.f_shock = Folder.get_or_create_by_name("Шок и пиздец")
        self.f_audio = Folder.get_or_create_by_name("Звуки")

        today = date.today()

        self.m1 = Meme.objects.create(
            rel_path=f"{self.f_greet.name}/Привет друг - Стрим.mp4",
            folder=self.f_greet,
            title="Привет друг - Стрим",
            kind=Meme.Kind.VIDEO,
            ext=".mp4",
            size=2_500_000,
            duration=2.4,
            width=1920,
            height=1080,
            orientation=Meme.Orientation.HORIZONTAL,
            thumb="m1_thumb.jpg",
            audio_rel_path=f"{self.f_greet.name}/Привет друг - Стрим.wav",
            transcript="здорова ёжик как дела",
            transcript_checked=True,
            source_url="https://youtube.com/watch?v=secret_admin_link_1",
            status=Meme.Status.APPROVED,
            added_at=today,
        )
        self.m1.sync_tags(manual_tags=["добро", "кот"], auto_tags=["короткий"])

        self.m2 = Meme.objects.create(
            rel_path=f"{self.f_shock.name}/Жесткий шок.mp4",
            folder=self.f_shock,
            title="Жесткий шок",
            kind=Meme.Kind.VIDEO,
            ext=".mp4",
            size=5_000_000,
            duration=14.5,
            width=720,
            height=1280,
            orientation=Meme.Orientation.VERTICAL,
            thumb="m2_thumb.jpg",
            transcript="вот это поворот",
            transcript_checked=True,
            source_url="https://youtube.com/watch?v=secret_admin_link_2",
            status=Meme.Status.APPROVED,
            added_at=today - timedelta(days=2),
        )
        self.m2.sync_tags(manual_tags=["шок"], auto_tags=["мат"])

        self.m3 = Meme.objects.create(
            rel_path=f"{self.f_greet.name}/Кот машет лапой.mp4",
            folder=self.f_greet,
            title="Кот машет лапой",
            kind=Meme.Kind.VIDEO,
            ext=".mp4",
            size=1_200_000,
            duration=6.0,
            width=1080,
            height=1080,
            orientation=Meme.Orientation.SQUARE,
            thumb="",
            transcript="",
            status=Meme.Status.APPROVED,
            added_at=today - timedelta(days=4),
        )
        self.m3.sync_tags(manual_tags=["кот", "мило"], auto_tags=[])

        self.m4_audio = Meme.objects.create(
            rel_path=f"{self.f_audio.name}/Барабанная дробь.mp3",
            folder=self.f_audio,
            title="Барабанная дробь",
            kind=Meme.Kind.AUDIO,
            ext=".mp3",
            size=320_000,
            duration=25.0,
            orientation=Meme.Orientation.UNKNOWN,
            transcript="",
            status=Meme.Status.APPROVED,
            added_at=today - timedelta(days=1),
        )
        self.m4_audio.sync_tags(manual_tags=["барабан"], auto_tags=["только звук", "длинный"])

        # Неодобренные мемы (НИКОГДА не должны попадать в /api/v1/ и чужим пользователям)
        self.m_pending = Meme.objects.create(
            rel_path="pending/secret_pending.mp4",
            is_in_uploads=True,
            folder=self.f_greet,
            title="Секретный черновик",
            kind=Meme.Kind.VIDEO,
            ext=".mp4",
            size=100_000,
            duration=3.0,
            uploaded_by=self.author,
            source_url="https://youtube.com/watch?v=pending_secret",
            status=Meme.Status.PENDING,
            added_at=today + timedelta(days=1),
        )
        self.m_pending.sync_tags(manual_tags=["секреттег"], auto_tags=["короткий"])

        self.m_rejected = Meme.objects.create(
            rel_path="pending/secret_rejected.mp4",
            is_in_uploads=True,
            folder=self.f_shock,
            title="Отклоненный ролик",
            kind=Meme.Kind.VIDEO,
            ext=".mp4",
            size=100_000,
            duration=8.0,
            uploaded_by=self.author,
            moderated_by=self.admin,
            moderated_at=timezone.now(),
            moderation_note="Не подходит",
            status=Meme.Status.REJECTED,
            added_at=today,
        )
        self.m_rejected.sync_tags(manual_tags=["отклонтег"], auto_tags=[])

    # ---------- Feature 1: Slugs, Redirects, Dedicated Meme Pages ----------

    def test_slug_generation_canonical_url_and_redirects(self):
        self.assertEqual(self.m1.slug, "privet-drug-strim")
        self.assertEqual(self.m1.get_absolute_url(), f"/memes/{self.m1.id}-privet-drug-strim/")

        # /memes/<id>/ -> 301 на канонический URL
        r_short = self.client.get(f"/memes/{self.m1.id}/")
        self.assertEqual(r_short.status_code, 301)
        self.assertEqual(r_short["Location"], self.m1.get_absolute_url())

        # Неверный/устаревший slug -> 301 на канонический URL
        r_wrong = self.client.get(f"/memes/{self.m1.id}-staryy-slug/")
        self.assertEqual(r_wrong.status_code, 301)
        self.assertEqual(r_wrong["Location"], self.m1.get_absolute_url())

        # Переименование обновляет slug, но старая ссылка все еще редиректит по ID
        old_url = self.m1.get_absolute_url()
        self.m1.title = "Новое имя мема"
        self.m1.save()
        self.m1.refresh_from_db()
        self.assertEqual(self.m1.slug, "novoe-imya-mema")
        r_old = self.client.get(old_url)
        self.assertEqual(r_old.status_code, 301)
        self.assertEqual(r_old["Location"], f"/memes/{self.m1.id}-novoe-imya-mema/")

        # Fallback для пустого/символьного имени
        self.assertEqual(slugify_ru("!!! ???", fallback="meme"), "meme")

        # Проверяем data-миграцию 0003_populate_meme_slugs на записях с пустым slug
        Meme.objects.filter(pk=self.m2.pk).update(slug="")
        self.m2.refresh_from_db()
        self.assertEqual(self.m2.slug, "")
        mig = importlib.import_module("catalog.migrations.0003_populate_meme_slugs")
        mig.populate_meme_slugs(django_apps, None)
        self.m2.refresh_from_db()
        self.assertEqual(self.m2.slug, "zhestkiy-shok")

    def test_meme_detail_page_ssr_seo_and_security(self):
        url = self.m1.get_absolute_url()
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200)
        html = r.content.decode("utf-8")

        # Заголовок, плеер, теги, речь, SEO, OpenGraph, JSON-LD, постоянный сайдбар без цифр и без кнопки JSON API
        self.assertIn("<h1>Привет друг - Стрим</h1>", html)
        self.assertIn("<video", html)
        self.assertIn(f'src="/media/memes/{self.m1.id}/stream"', html)
        self.assertIn(f'href="/media/memes/{self.m1.id}/download"', html)
        self.assertNotIn("JSON API", html)
        self.assertNotIn(f'href="/api/v1/memes/{self.m1.id}"', html)
        self.assertIn('<aside id="aside">', html)
        self.assertIn("<span>Приветствия и начало</span>", html)
        self.assertNotIn("<span>01 Приветствия и начало</span>", html)
        self.assertIn("Просмотры", html)
        self.assertIn("Скачивания", html)
        self.assertIn('id="detailRatingBox"', html)
        self.assertIn("здорова ёжик как дела", html)
        self.assertIn("добро", html)
        self.assertIn("короткий", html)
        self.assertIn("?tag=", html)
        self.assertIn("?folder=", html)
        self.assertIn('rel="canonical"', html)
        self.assertIn('property="og:title"', html)
        self.assertIn('property="og:description"', html)
        self.assertIn('property="og:image"', html)
        self.assertIn('property="og:url"', html)
        self.assertIn('"@type": "VideoObject"', html)
        # Похожие мемы (m3 из той же папки и с тегом "кот", но НЕ pending)
        self.assertIn("Похожие мемы", html)
        self.assertIn("Кот машет лапой", html)
        self.assertNotIn("Секретный черновик", html)

        # Строгая безопасность для гостя: НИКАКИХ админских данных
        self.assertNotIn("secret_admin_link_1", html)
        self.assertNotIn("Админ-данные", html)
        self.assertNotIn(f"/admin/catalog/meme/{self.m1.id}/change/", html)
        self.assertNotIn(self.m1.rel_path, html)

        # Аудио-мем рендерит AudioObject и <audio>
        r_audio = self.client.get(self.m4_audio.get_absolute_url())
        self.assertEqual(r_audio.status_code, 200)
        audio_html = r_audio.content.decode("utf-8")
        self.assertIn("<audio", audio_html)
        self.assertIn('"@type": "AudioObject"', audio_html)

        # Обычный пользователь тоже НЕ видит админские данные
        self.client.force_login(self.other_user)
        r_user = self.client.get(url)
        self.assertEqual(r_user.status_code, 200)
        user_html = r_user.content.decode("utf-8")
        self.assertNotIn("secret_admin_link_1", user_html)
        self.assertNotIn("Админ-данные", user_html)
        self.assertNotIn(f"/admin/catalog/meme/{self.m1.id}/change/", user_html)

        # Админ видит блок "Админ-данные", source_url и ссылку на Django Admin
        self.client.force_login(self.admin)
        r_admin = self.client.get(url)
        self.assertEqual(r_admin.status_code, 200)
        admin_html = r_admin.content.decode("utf-8")
        self.assertIn("Админ-данные", admin_html)
        self.assertIn("https://youtube.com/watch?v=secret_admin_link_1", admin_html)
        self.assertIn(f"/admin/catalog/meme/{self.m1.id}/change/", admin_html)

    def test_meme_detail_access_control_for_pending_and_rejected(self):
        for hidden_meme in (self.m_pending, self.m_rejected):
            short_url = f"/memes/{hidden_meme.id}/"
            canon_url = hidden_meme.get_absolute_url()

            # Гость -> 404
            self.client.logout()
            self.assertEqual(self.client.get(short_url).status_code, 404)
            self.assertEqual(self.client.get(canon_url).status_code, 404)

            # Другой обычный пользователь -> 404
            self.client.force_login(self.other_user)
            self.assertEqual(self.client.get(short_url).status_code, 404)
            self.assertEqual(self.client.get(canon_url).status_code, 404)

            # Автор -> 200 (и без утечки source_url!)
            self.client.force_login(self.author)
            self.assertEqual(self.client.get(short_url).status_code, 301)
            r_own = self.client.get(canon_url)
            self.assertEqual(r_own.status_code, 200)
            own_html = r_own.content.decode("utf-8")
            self.assertIn('content="noindex, nofollow"', own_html)
            self.assertNotIn("pending_secret", own_html)
            self.assertNotIn("Админ-данные", own_html)

            # Админ -> 200
            self.client.force_login(self.admin)
            r_adm = self.client.get(canon_url)
            self.assertEqual(r_adm.status_code, 200)
            self.assertIn("Админ-данные", r_adm.content.decode("utf-8"))

    def test_catalog_serializer_includes_slug_and_page_url(self):
        r = self.client.get("/api/catalog")
        self.assertEqual(r.status_code, 200)
        items = r.json()["items"]
        m1_item = next(x for x in items if x["id"] == self.m1.id)
        self.assertEqual(m1_item["slug"], self.m1.slug)
        self.assertEqual(m1_item["page_url"], self.m1.get_absolute_url())

        # Фильтрация каталога по slug папки тоже работает
        r_by_slug = self.client.get(f"/api/catalog?folder={self.f_shock.slug}").json()
        self.assertEqual([x["id"] for x in r_by_slug["items"]], [self.m2.id])
        self.assertEqual(r_by_slug["resolved_folder"], self.f_shock.name)

    # ---------- Feature 2: Public Read-Only GET API (/api/v1/...) ----------

    def test_api_v1_index_and_openapi(self):
        r_idx = self.client.get("/api/v1/")
        self.assertEqual(r_idx.status_code, 200)
        self.assertEqual(r_idx["Access-Control-Allow-Origin"], "*")
        idx = r_idx.json()
        self.assertTrue(idx["read_only"])
        self.assertIn("/api/v1/openapi.json", idx["openapi_url"])
        self.assertIn("memes", idx["endpoints"])
        self.assertIn("stats", idx["endpoints"])

        r_spec = self.client.get("/api/v1/openapi.json")
        self.assertEqual(r_spec.status_code, 200)
        self.assertEqual(r_spec["Access-Control-Allow-Origin"], "*")
        spec = r_spec.json()
        self.assertEqual(spec["openapi"], "3.0.3")
        for expected_path in (
            "/api/v1/",
            "/api/v1/openapi.json",
            "/api/v1/memes",
            "/api/v1/memes/random",
            "/api/v1/memes/{meme_id}",
            "/api/v1/categories",
            "/api/v1/folders",
            "/api/v1/tags",
            "/api/v1/stats",
        ):
            self.assertIn(expected_path, spec["paths"])
            # Только GET методы в спецификации
            self.assertEqual(list(spec["paths"][expected_path].keys()), ["get"])

    def test_api_v1_memes_filters_search_sort_and_pagination(self):
        # Базовый список: только 4 approved мема
        r_all = self.client.get("/api/v1/memes")
        self.assertEqual(r_all.status_code, 200)
        self.assertEqual(r_all["Access-Control-Allow-Origin"], "*")
        data = r_all.json()
        self.assertEqual(data["count"], 4)
        self.assertEqual(data["total_library"], 4)
        returned_ids = {x["id"] for x in data["items"]}
        self.assertNotIn(self.m_pending.id, returned_ids)
        self.assertNotIn(self.m_rejected.id, returned_ids)

        # Проверка структуры и прямых абсолютных URL (и что url открывается 200 OK!)
        item1 = next(x for x in data["items"] if x["id"] == self.m1.id)
        for key in ("url", "api_url", "media_url", "download_url", "thumb_url"):
            self.assertTrue(item1[key].startswith("http://"), f"{key} should be absolute URL: {item1[key]}")
        parsed_page = urlparse(item1["url"])
        r_page = self.client.get(parsed_page.path)
        self.assertEqual(r_page.status_code, 200)
        self.assertIn(self.m1.title, r_page.content.decode("utf-8"))

        # Поиск с нормализацией е/ё и автоисправлением раскладки EN->RU
        r_yo = self.client.get("/api/v1/memes?q=ежик").json()
        self.assertEqual([x["id"] for x in r_yo["items"]], [self.m1.id])

        r_fix = self.client.get("/api/v1/memes?q=ghbdtn").json()
        self.assertTrue(r_fix["layout_fixed"])
        # Папка "Приветствия и начало" тоже индексируется, поэтому "привет" находит m1 и m3
        self.assertEqual({x["id"] for x in r_fix["items"]}, {self.m1.id, self.m3.id})

        r_fix_exact = self.client.get("/api/v1/memes?q=ghbdtn+lheu").json()
        self.assertTrue(r_fix_exact["layout_fixed"])
        self.assertEqual([x["id"] for x in r_fix_exact["items"]], [self.m1.id])

        # Фильтр category/folder по slug и по name (case-insensitive)
        r_cat_slug = self.client.get(f"/api/v1/memes?category={self.f_shock.slug.upper()}").json()
        self.assertEqual([x["id"] for x in r_cat_slug["items"]], [self.m2.id])
        r_cat_name = self.client.get(f"/api/v1/memes?folder={self.f_shock.name.lower()}").json()
        self.assertEqual([x["id"] for x in r_cat_name["items"]], [self.m2.id])

        # Фильтр tag / include по имени и по slug (AND)
        r_tag_mix = self.client.get("/api/v1/memes?tags=dobro,кот").json()
        self.assertEqual([x["id"] for x in r_tag_mix["items"]], [self.m1.id])
        r_inc = self.client.get("/api/v1/memes?include=kot").json()
        self.assertEqual({x["id"] for x in r_inc["items"]}, {self.m1.id, self.m3.id})

        # Исключение тега по имени и по slug
        r_exc_ru = self.client.get("/api/v1/memes?exclude=мат").json()
        self.assertNotIn(self.m2.id, [x["id"] for x in r_exc_ru["items"]])
        self.assertEqual(r_exc_ru["count"], 3)
        r_exc_slug = self.client.get("/api/v1/memes?exclude=mat").json()
        self.assertNotIn(self.m2.id, [x["id"] for x in r_exc_slug["items"]])

        # Фильтр по kind, orient, dur, min_dur, max_dur
        self.assertEqual(
            [x["id"] for x in self.client.get("/api/v1/memes?kind=audio").json()["items"]],
            [self.m4_audio.id],
        )
        self.assertEqual(
            [x["id"] for x in self.client.get("/api/v1/memes?orient=v").json()["items"]],
            [self.m2.id],
        )
        self.assertEqual(
            [x["id"] for x in self.client.get("/api/v1/memes?orient=sq").json()["items"]],
            [self.m3.id],
        )
        self.assertEqual(
            [x["id"] for x in self.client.get("/api/v1/memes?dur=s").json()["items"]],
            [self.m1.id],
        )
        self.assertEqual(
            [x["id"] for x in self.client.get("/api/v1/memes?dur=m").json()["items"]],
            [self.m3.id],
        )
        self.assertEqual(
            [x["id"] for x in self.client.get("/api/v1/memes?dur=l").json()["items"]],
            [self.m2.id],
        )
        self.assertEqual(
            [x["id"] for x in self.client.get("/api/v1/memes?dur=xl").json()["items"]],
            [self.m4_audio.id],
        )
        self.assertEqual(
            [x["id"] for x in self.client.get("/api/v1/memes?min_dur=5&max_dur=15").json()["items"]],
            [self.m3.id, self.m2.id],
        )

        # Сортировки: short, long, new, name
        self.assertEqual(
            [x["id"] for x in self.client.get("/api/v1/memes?sort=short").json()["items"]],
            [self.m1.id, self.m3.id, self.m2.id, self.m4_audio.id],
        )
        self.assertEqual(
            [x["id"] for x in self.client.get("/api/v1/memes?sort=long").json()["items"]],
            [self.m4_audio.id, self.m2.id, self.m3.id, self.m1.id],
        )
        self.assertEqual(
            [x["id"] for x in self.client.get("/api/v1/memes?sort=new").json()["items"]],
            [self.m1.id, self.m4_audio.id, self.m2.id, self.m3.id],
        )

        # Пагинация и next_url / prev_url
        p1 = self.client.get("/api/v1/memes?page=1&page_size=2&sort=short").json()
        self.assertEqual(p1["page"], 1)
        self.assertEqual(p1["total_pages"], 2)
        self.assertTrue(p1["has_next"])
        self.assertIsNone(p1["prev_url"])
        self.assertIsNotNone(p1["next_url"])

        parsed_next = urlparse(p1["next_url"])
        p2 = self.client.get(f"{parsed_next.path}?{parsed_next.query}").json()
        self.assertEqual(p2["page"], 2)
        self.assertFalse(p2["has_next"])
        self.assertIsNone(p2["next_url"])
        self.assertIsNotNone(p2["prev_url"])
        self.assertEqual(
            [x["id"] for x in p1["items"]] + [x["id"] for x in p2["items"]],
            [self.m1.id, self.m3.id, self.m2.id, self.m4_audio.id],
        )

    def test_api_v1_meme_detail_and_random(self):
        # Детальная карточка approved мема
        r = self.client.get(f"/api/v1/memes/{self.m1.id}")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertEqual(d["id"], self.m1.id)
        self.assertEqual(d["slug"], self.m1.slug)
        self.assertEqual(d["tags"], ["добро", "кот"])
        self.assertEqual(d["auto_tags"], ["короткий"])
        self.assertEqual(d["all_tags"], ["добро", "короткий", "кот"])
        self.assertIn("related", d)
        related_ids = [x["id"] for x in d["related"]]
        self.assertIn(self.m3.id, related_ids)
        self.assertNotIn(self.m1.id, related_ids)
        self.assertNotIn(self.m_pending.id, related_ids)
        self.assertNotIn(self.m_rejected.id, related_ids)
        for rel in d["related"]:
            for key in ("id", "title", "slug", "url", "api_url", "thumb_url", "duration"):
                self.assertIn(key, rel)

        # Pending, rejected и несуществующий -> 404 (даже под админом!)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(f"/api/v1/memes/{self.m_pending.id}").status_code, 404)
        self.assertEqual(self.client.get(f"/api/v1/memes/{self.m_rejected.id}").status_code, 404)
        self.assertEqual(self.client.get("/api/v1/memes/999999").status_code, 404)

        # Random endpoint с фильтрами и 404 при пустой выборке
        self.client.logout()
        r_rand = self.client.get("/api/v1/memes/random?kind=audio")
        self.assertEqual(r_rand.status_code, 200)
        self.assertEqual(r_rand.json()["id"], self.m4_audio.id)

        r_rand_404 = self.client.get("/api/v1/memes/random?q=несуществующаяфраза999")
        self.assertEqual(r_rand_404.status_code, 404)

    def test_api_v1_categories_folders_tags_and_stats(self):
        # Categories & alias folders
        r_cats = self.client.get("/api/v1/categories")
        r_flds = self.client.get("/api/v1/folders")
        self.assertEqual(r_cats.status_code, 200)
        self.assertEqual(r_flds.status_code, 200)
        self.assertEqual(r_cats.json(), r_flds.json())

        cats = {c["slug"]: c for c in r_cats.json()["items"]}
        # В f_greet 2 approved (m1, m3) + 1 pending (не должен считаться!)
        self.assertEqual(cats[self.f_greet.slug]["memes_count"], 2)
        # В f_shock 1 approved (m2) + 1 rejected (не должен считаться!)
        self.assertEqual(cats[self.f_shock.slug]["memes_count"], 1)
        self.assertEqual(cats[self.f_audio.slug]["memes_count"], 1)
        self.assertIn("?category=", cats[self.f_greet.slug]["api_url"])
        self.assertIn("?folder=", cats[self.f_greet.slug]["url"])

        # Tags (исключает теги, существующие только на pending/rejected!)
        r_tags = self.client.get("/api/v1/tags").json()
        tag_map = {t["name"]: t for t in r_tags["items"]}
        self.assertNotIn("секреттег", tag_map)
        self.assertNotIn("отклонтег", tag_map)
        self.assertEqual(tag_map["кот"]["memes_count"], 2)
        self.assertTrue(tag_map["кот"]["is_manual"])
        self.assertFalse(tag_map["кот"]["is_auto"])
        self.assertEqual(tag_map["короткий"]["memes_count"], 1)  # pending не считается!
        self.assertTrue(tag_map["короткий"]["is_auto"])

        # ?type=manual и ?type=auto
        r_manual = self.client.get("/api/v1/tags?type=manual").json()
        self.assertTrue(all(t["is_manual"] for t in r_manual["items"]))
        self.assertNotIn("мат", [t["name"] for t in r_manual["items"]])

        r_auto = self.client.get("/api/v1/tags?type=auto").json()
        self.assertTrue(all(t["is_auto"] for t in r_auto["items"]))
        self.assertNotIn("добро", [t["name"] for t in r_auto["items"]])

        # Stats (только approved!)
        stats = self.client.get("/api/v1/stats").json()
        self.assertEqual(stats["total_memes"], 4)
        self.assertEqual(stats["videos_count"], 3)
        self.assertEqual(stats["audio_count"], 1)
        self.assertEqual(stats["categories_count"], 3)
        self.assertEqual(stats["tags_count"], len(tag_map))
        self.assertEqual(stats["with_transcript_count"], 2)
        self.assertEqual(stats["latest_added_at"], self.m1.added_at.isoformat())
        self.assertIn("/api/v1/", stats["api_docs_url"])
        self.assertIn("/api/v1/openapi.json", stats["openapi_url"])

    def test_api_v1_hides_admin_fields_even_for_logged_in_admin(self):
        self.client.force_login(self.admin)

        list_items = self.client.get("/api/v1/memes").json()["items"]
        self.assertEqual(len(list_items), 4)
        for item in list_items:
            for secret_key in FORBIDDEN_PUBLIC_FIELDS:
                self.assertNotIn(secret_key, item)

        detail = self.client.get(f"/api/v1/memes/{self.m1.id}").json()
        for secret_key in FORBIDDEN_PUBLIC_FIELDS:
            self.assertNotIn(secret_key, detail)

        rand = self.client.get("/api/v1/memes/random").json()
        for secret_key in FORBIDDEN_PUBLIC_FIELDS:
            self.assertNotIn(secret_key, rand)

    def test_api_v1_strictly_readonly_methods_and_cors(self):
        # Проверяем с enforce_csrf_checks=True, чтобы убедиться что возвращается именно 405, а не 403
        csrf_client = Client(enforce_csrf_checks=True)
        endpoints = [
            "/api/v1/",
            "/api/v1/openapi.json",
            "/api/v1/memes",
            "/api/v1/memes/random",
            f"/api/v1/memes/{self.m1.id}",
            "/api/v1/categories",
            "/api/v1/folders",
            "/api/v1/tags",
            "/api/v1/stats",
        ]
        for url in endpoints:
            # OPTIONS preflight -> 204 + CORS
            r_opt = csrf_client.options(url)
            self.assertEqual(r_opt.status_code, 204, f"OPTIONS {url}")
            self.assertEqual(r_opt["Access-Control-Allow-Origin"], "*")
            self.assertIn("GET", r_opt["Access-Control-Allow-Methods"])

            # HEAD -> 200 + CORS
            r_head = csrf_client.head(url)
            self.assertEqual(r_head.status_code, 200, f"HEAD {url}")
            self.assertEqual(r_head["Access-Control-Allow-Origin"], "*")

            # POST / PUT / PATCH / DELETE -> 405 Method Not Allowed
            for method_name in ("post", "put", "patch", "delete"):
                fn = getattr(csrf_client, method_name)
                resp = fn(url, data=json.dumps({"test": 1}), content_type="application/json")
                self.assertEqual(resp.status_code, 405, f"{method_name.upper()} {url}")
                self.assertEqual(resp["Access-Control-Allow-Origin"], "*")
                self.assertIn("GET", resp["Allow"])

    def test_views_and_downloads_counters(self):
        import tempfile
        from pathlib import Path
        from django.test import override_settings

        self.assertEqual(self.m1.views_count, 0)
        self.assertEqual(self.m1.downloads_count, 0)

        # Просмотр страницы мема увеличивает views_count
        r_page = self.client.get(self.m1.get_absolute_url())
        self.assertEqual(r_page.status_code, 200)
        self.m1.refresh_from_db()
        self.assertEqual(self.m1.views_count, 1)

        # Открытие в модалке через POST /api/memes/<id>/view тоже увеличивает views_count
        r_track = self.client.post(f"/api/memes/{self.m1.id}/view", data="{}", content_type="application/json")
        self.assertEqual(r_track.status_code, 200)
        self.assertEqual(r_track.json()["views_count"], 2)
        self.m1.refresh_from_db()
        self.assertEqual(self.m1.views_count, 2)

        # Скачивание реального файла увеличивает downloads_count
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / self.m1.rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"FAKE_VIDEO_BYTES")
            with override_settings(MEMES_MEDIA_ROOT=root):
                r_dl = self.client.get(f"/media/memes/{self.m1.id}/download")
                self.assertEqual(r_dl.status_code, 200)
                for closer in getattr(r_dl, "_resource_closers", ()):
                    closer()

        self.m1.refresh_from_db()
        self.assertEqual(self.m1.downloads_count, 1)

        # Проверяем отдачу счетчиков в /api/v1/memes/<id> и /api/v1/stats
        detail = self.client.get(f"/api/v1/memes/{self.m1.id}").json()
        self.assertEqual(detail["views_count"], 2)
        self.assertEqual(detail["downloads_count"], 1)

        stats = self.client.get("/api/v1/stats").json()
        self.assertEqual(stats["total_views"], 2)
        self.assertEqual(stats["total_downloads"], 1)

    def test_five_star_ratings_auth_only_and_aggregation(self):
        # Гость НЕ может оценивать и удалять оценки -> 401
        r_guest = self.client.post(
            f"/api/memes/{self.m1.id}/rate",
            data=json.dumps({"score": 5}),
            content_type="application/json",
        )
        self.assertEqual(r_guest.status_code, 401)
        self.assertEqual(self.client.delete(f"/api/memes/{self.m1.id}/rate").status_code, 401)

        # Авторизованный пользователь ставит целую оценку 5
        self.client.force_login(self.other_user)
        r1 = self.client.post(
            f"/api/memes/{self.m1.id}/rate",
            data=json.dumps({"score": 5}),
            content_type="application/json",
        )
        self.assertEqual(r1.status_code, 200)
        d1 = r1.json()
        self.assertEqual(d1["rating_avg"], 5.0)
        self.assertEqual(d1["rating_count"], 1)
        self.assertEqual(d1["user_rating"], 5)

        # Повторное голосование тем же пользователем без удаления -> 409, оценка не меняется!
        r_dup = self.client.post(
            f"/api/memes/{self.m1.id}/rate",
            data=json.dumps({"score": 1}),
            content_type="application/json",
        )
        self.assertEqual(r_dup.status_code, 409)
        self.assertTrue(r_dup.json()["already_rated"])
        self.assertEqual(r_dup.json()["rating_avg"], 5.0)
        self.assertEqual(r_dup.json()["user_rating"], 5)

        # Второй пользователь: невалидные оценки (включая float 4.7!) -> 400
        self.client.force_login(self.author)
        for bad in (0, 6, -1, 4.7, 3.5, "5", True, None):
            rb = self.client.post(
                f"/api/memes/{self.m1.id}/rate",
                data=json.dumps({"score": bad}),
                content_type="application/json",
            )
            self.assertEqual(rb.status_code, 400, f"bad score={bad!r}")

        # Оценка pending мема -> 404
        rp = self.client.post(
            f"/api/memes/{self.m_pending.id}/rate",
            data=json.dumps({"score": 4}),
            content_type="application/json",
        )
        self.assertEqual(rp.status_code, 404)

        # Второй пользователь ставит 4, третий (admin) ставит 5 -> (5 + 4 + 5) / 3 = 4.7 (float!)
        r2 = self.client.post(
            f"/api/memes/{self.m1.id}/rate",
            data=json.dumps({"score": 4}),
            content_type="application/json",
        )
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["rating_avg"], 4.5)
        self.assertEqual(r2.json()["rating_count"], 2)

        self.client.force_login(self.admin)
        r3 = self.client.post(
            f"/api/memes/{self.m1.id}/rate",
            data=json.dumps({"score": 5}),
            content_type="application/json",
        )
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.json()["rating_avg"], 4.7)
        self.assertEqual(r3.json()["rating_count"], 3)
        self.assertEqual(r3.json()["user_rating"], 5)

        # Удаление своей оценки (DELETE) -> пересчет (5 + 4) / 2 = 4.5, можно проголосовать заново
        r_del = self.client.delete(f"/api/memes/{self.m1.id}/rate")
        self.assertEqual(r_del.status_code, 200)
        self.assertEqual(r_del.json()["rating_avg"], 4.5)
        self.assertEqual(r_del.json()["rating_count"], 2)
        self.assertIsNone(r_del.json()["user_rating"])

        # Теперь admin снова голосует (ставит 3) -> (5 + 4 + 3) / 3 = 4.0
        r4 = self.client.post(
            f"/api/memes/{self.m1.id}/rate",
            data=json.dumps({"score": 3}),
            content_type="application/json",
        )
        self.assertEqual(r4.status_code, 200)
        self.assertEqual(r4.json()["rating_avg"], 4.0)
        self.assertEqual(r4.json()["rating_count"], 3)
        self.assertEqual(r4.json()["user_rating"], 3)

        # В /api/catalog видно целое user_rating и float rating_avg
        cat = self.client.get("/api/catalog?sort=rating").json()
        self.assertEqual(cat["items"][0]["id"], self.m1.id)
        self.assertEqual(cat["items"][0]["rating_avg"], 4.0)
        self.assertEqual(cat["items"][0]["rating_count"], 3)
        self.assertEqual(cat["items"][0]["user_rating"], 3)

        # В публичном /api/v1/ есть float rating, но нет user_rating
        pub = self.client.get(f"/api/v1/memes/{self.m1.id}").json()
        self.assertEqual(pub["rating"], {"average": 4.0, "count": 3})
        self.assertNotIn("user_rating", pub)

        # На странице мема data-avg с точкой (4.0) и data-user-rating="3", без ползунка
        r_html = self.client.get(self.m1.get_absolute_url())
        html = r_html.content.decode("utf-8")
        self.assertIn("AggregateRating", html)
        self.assertIn('data-avg="4.0"', html)
        self.assertIn('data-user-rating="3"', html)
        self.assertNotIn("detailRateRange", html)
