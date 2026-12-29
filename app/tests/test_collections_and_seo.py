"""Тесты подборок (manual / smart / hybrid), пользовательских коллекций, SEO-страниц, sitemap.xml и API v1."""
import json
import xml.etree.ElementTree as ET
from datetime import date

from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from catalog.models import Collection, CollectionItem, Meme, Tag, TagGroup
from catalog.services.collections import resolve_collection_memes, validate_collection_rules

User = get_user_model()


class CollectionsAndSeoTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("boss", "boss@example.com", "StrongPass123!")
        self.u1 = User.objects.create_user("alice", "alice@example.com", "StrongPass123!")
        self.u2 = User.objects.create_user("bob", "bob@example.com", "StrongPass123!")
        self.groups = TagGroup.ensure_defaults()

        self.m_dec_top = Meme.objects.create(
            rel_path="2026/12/Кот танцует.mp4",
            title="Кот танцует",
            kind=Meme.Kind.VIDEO,
            ext=".mp4",
            duration=3.0,
            thumb="cat1.jpg",
            views_count=500,
            rating_avg=4.8,
            rating_count=10,
            added_at=date(2026, 12, 10),
            source_url="https://youtube.com/watch?v=secret_col_1",
            status=Meme.Status.APPROVED,
        )
        self.m_dec_top.sync_tags(manual_tags=["кот", "радость"], auto_tags=["короткий"])
        Tag.objects.filter(name="радость").update(group=self.groups["mood"])

        self.m_dec_mid = Meme.objects.create(
            rel_path="2026/12/Кот грустит.mp4",
            title="Кот грустит",
            kind=Meme.Kind.VIDEO,
            ext=".mp4",
            duration=6.0,
            views_count=200,
            rating_avg=4.2,
            rating_count=5,
            added_at=date(2026, 12, 20),
            status=Meme.Status.APPROVED,
        )
        self.m_dec_mid.sync_tags(manual_tags=["кот", "грусть"], auto_tags=[])

        self.m_dec_mat = Meme.objects.create(
            rel_path="2026/12/Пиздец декабрь.mp4",
            title="Пиздец декабрь",
            kind=Meme.Kind.VIDEO,
            ext=".mp4",
            duration=5.0,
            views_count=999,
            added_at=date(2026, 12, 25),
            status=Meme.Status.APPROVED,
        )
        self.m_dec_mat.sync_tags(manual_tags=["шок"], auto_tags=["мат"])

        self.m_nov = Meme.objects.create(
            rel_path="2026/11/Ноябрьский мем.mp4",
            title="Ноябрьский мем",
            kind=Meme.Kind.VIDEO,
            ext=".mp4",
            duration=4.0,
            views_count=800,
            added_at=date(2026, 11, 15),
            status=Meme.Status.APPROVED,
        )
        self.m_nov.sync_tags(manual_tags=["смех"], auto_tags=[])

        self.m_pending = Meme.objects.create(
            rel_path="pending/dec_pending.mp4",
            is_in_uploads=True,
            title="Кот на модерации",
            kind=Meme.Kind.VIDEO,
            ext=".mp4",
            views_count=10000,
            added_at=date(2026, 12, 28),
            uploaded_by=self.u1,
            status=Meme.Status.PENDING,
        )
        self.m_pending.sync_tags(manual_tags=["кот"], auto_tags=[])

    def test_user_manual_collection_visibility_and_one_click_toggle(self):
        # Гость не может создать коллекцию -> 401
        r_guest = self.client.post(
            "/api/collections",
            data=json.dumps({"title": "Моя"}),
            content_type="application/json",
        )
        self.assertEqual(r_guest.status_code, 401)

        # Обычный юзер НЕ может создать editorial или smart подборку -> 403
        self.client.force_login(self.u1)
        r_forbid1 = self.client.post(
            "/api/collections",
            data=json.dumps({"title": "Хак", "is_editorial": True}),
            content_type="application/json",
        )
        self.assertEqual(r_forbid1.status_code, 403)
        r_forbid2 = self.client.post(
            "/api/collections",
            data=json.dumps({"title": "Хак 2", "mode": "smart"}),
            content_type="application/json",
        )
        self.assertEqual(r_forbid2.status_code, 403)

        # Создает личную приватную коллекцию
        r_create = self.client.post(
            "/api/collections",
            data=json.dumps({"title": "Для ролика про CoD", "visibility": "private"}),
            content_type="application/json",
        )
        self.assertEqual(r_create.status_code, 201)
        col = r_create.json()["collection"]
        col_id = col["id"]
        col_url = col["page_url"]

        # 1-клик добавление мема
        r_add = self.client.post(
            f"/api/collections/{col_id}/items",
            data=json.dumps({"meme_id": self.m_dec_top.id, "action": "toggle"}),
            content_type="application/json",
        )
        self.assertEqual(r_add.status_code, 200)
        self.assertTrue(r_add.json()["contains_meme"])
        self.assertEqual(r_add.json()["memes_count"], 1)

        # Проверка ?meme_id= в /api/collections
        mine_check = self.client.get(f"/api/collections?meme_id={self.m_dec_top.id}").json()["mine"]
        self.assertTrue(mine_check[0]["contains_meme"])

        # Приватная: владелец видит 200 (с noindex), чужой и гость -> 404
        r_owner = self.client.get(col_url)
        self.assertEqual(r_owner.status_code, 200)
        self.assertIn('content="noindex, nofollow"', r_owner.content.decode("utf-8"))

        self.client.force_login(self.u2)
        self.assertEqual(self.client.get(col_url).status_code, 404)
        self.assertEqual(self.client.get(f"/api/collections/{col_id}").status_code, 404)
        self.assertEqual(
            self.client.post(
                f"/api/collections/{col_id}/items",
                data=json.dumps({"meme_id": self.m_nov.id}),
                content_type="application/json",
            ).status_code,
            403,
        )

        # Переключаем в unlisted (по ссылке): гость видит 200 с noindex, но в /collections/ и /api/v1/collections ее нет
        self.client.force_login(self.u1)
        self.assertEqual(
            self.client.post(
                f"/api/collections/{col_id}",
                data=json.dumps({"visibility": "unlisted"}),
                content_type="application/json",
            ).status_code,
            200,
        )
        self.client.logout()
        r_unl = self.client.get(col_url)
        self.assertEqual(r_unl.status_code, 200)
        self.assertIn('content="noindex, nofollow"', r_unl.content.decode("utf-8"))
        self.assertNotIn("Для ролика про CoD", self.client.get("/collections/").content.decode("utf-8"))
        self.assertEqual(self.client.get(f"/api/v1/collections/{col['slug']}").status_code, 404)

        # Переключаем в public: появляется на /collections/ и в /api/v1/collections, индексируется (без noindex)
        self.client.force_login(self.u1)
        self.client.post(
            f"/api/collections/{col_id}",
            data=json.dumps({"visibility": "public"}),
            content_type="application/json",
        )
        self.client.logout()
        r_pub = self.client.get(col_url)
        self.assertEqual(r_pub.status_code, 200)
        self.assertNotIn("noindex", r_pub.content.decode("utf-8"))
        self.assertIn("Для ролика про CoD", self.client.get("/collections/").content.decode("utf-8"))

        # Повторный 1-клик toggle убирает мем из коллекции
        self.client.force_login(self.u1)
        r_rm = self.client.post(
            f"/api/collections/{col_id}/items",
            data=json.dumps({"meme_id": self.m_dec_top.id, "action": "toggle"}),
            content_type="application/json",
        )
        self.assertEqual(r_rm.status_code, 200)
        self.assertFalse(r_rm.json()["contains_meme"])
        self.assertEqual(r_rm.json()["memes_count"], 0)

    def test_smart_and_hybrid_collection_rules_and_seo_page(self):
        self.client.force_login(self.admin)

        # 1) Smart: "Топ мемы за декабрь 2026" (без мата, по просмотрам)
        r_smart = self.client.post(
            "/api/collections",
            data=json.dumps({
                "title": "Топ мемы за декабрь 2026",
                "slug": "top-december-2026",
                "mode": "smart",
                "visibility": "public",
                "is_editorial": True,
                "is_featured": True,
                "rules": {
                    "added_month": "2026-12",
                    "exclude_tags": ["мат"],
                    "sort": "popular",
                    "limit": 10,
                },
                "h1": "Лучшие мемы декабря 2026 для монтажа",
                "meta_title": "Топ мемов декабря 2026 - скачать без мата",
                "meta_description": "Подборка лучших декабрьских мемов без мата.",
                "intro_text": "Собрали главные мемы декабря 2026 года.",
                "bottom_text": "Подробный SEO-текст внизу страницы подборки.",
            }),
            content_type="application/json",
        )
        self.assertEqual(r_smart.status_code, 201)
        smart_col = Collection.objects.get(slug="top-december-2026")
        smart_memes = resolve_collection_memes(smart_col)
        # Только approved декабрьские без мата, отсортированные по views_count: m_dec_top (500), m_dec_mid (200)
        self.assertEqual([m.id for m in smart_memes], [self.m_dec_top.id, self.m_dec_mid.id])

        # Проверяем SSR SEO-страницу гостем
        self.client.logout()
        r_page = self.client.get("/collections/top-december-2026/")
        self.assertEqual(r_page.status_code, 200)
        html = r_page.content.decode("utf-8")
        self.assertIn("<title>Топ мемов декабря 2026 - скачать без мата</title>", html)
        self.assertIn("<h1>Лучшие мемы декабря 2026 для монтажа</h1>", html)
        self.assertIn("Собрали главные мемы декабря 2026 года.", html)
        self.assertIn("Подробный SEO-текст внизу страницы подборки.", html)
        self.assertIn('"@type": "CollectionPage"', html)
        self.assertIn('"@type": "BreadcrumbList"', html)
        self.assertIn("Кот танцует", html)
        self.assertNotIn("Пиздец декабрь", html)
        self.assertNotIn("Кот на модерации", html)
        self.assertNotIn("secret_col_1", html)

        # Проверяем витрину на главной (/api/collections -> featured)
        feat = self.client.get("/api/collections").json()["featured"]
        self.assertEqual([c["slug"] for c in feat], ["top-december-2026"])

        # 2) Hybrid: правила по тегу "кот", но закрепляем m_nov сверху и исключаем m_dec_mid
        hybrid_col = Collection.objects.create(
            title="Мемы про котов",
            slug="memy-pro-kotov",
            mode=Collection.Mode.HYBRID,
            visibility=Collection.Visibility.PUBLIC,
            is_editorial=True,
            rules={"include_tags": ["кот"], "sort": "popular"},
        )
        CollectionItem.objects.create(
            collection=hybrid_col, meme=self.m_nov, role=CollectionItem.Role.PINNED, position=0
        )
        CollectionItem.objects.create(
            collection=hybrid_col, meme=self.m_dec_mid, role=CollectionItem.Role.EXCLUDED, position=1
        )
        hybrid_memes = resolve_collection_memes(hybrid_col)
        # m_nov закреплен первым, затем m_dec_top по правилу; m_dec_mid исключен; m_pending никогда не попадает
        self.assertEqual([m.id for m in hybrid_memes], [self.m_nov.id, self.m_dec_top.id])

        # Валидация битых правил
        with self.assertRaises(ValueError):
            validate_collection_rules({"added_month": "2026-99"})
        with self.assertRaises(ValueError):
            validate_collection_rules({"sort": "hack"})
        with self.assertRaises(ValueError):
            validate_collection_rules({"limit": 9999})

    def test_sitemap_robots_api_v1_collections_and_django_admin(self):
        pub_ed = Collection.objects.create(
            title="Мемы с котами",
            slug="memy-s-kotami",
            mode=Collection.Mode.SMART,
            visibility=Collection.Visibility.PUBLIC,
            is_editorial=True,
            rules={"include_tags": ["кот"], "sort": "popular"},
        )
        Collection.objects.create(
            title="Секретная приватная",
            slug="secret-private",
            mode=Collection.Mode.MANUAL,
            visibility=Collection.Visibility.PRIVATE,
            owner=self.u1,
        )
        Collection.objects.create(
            title="Скрытая по ссылке",
            slug="hidden-unlisted",
            mode=Collection.Mode.MANUAL,
            visibility=Collection.Visibility.UNLISTED,
            owner=self.u1,
        )

        # sitemap.xml
        r_sm = self.client.get("/sitemap.xml")
        self.assertEqual(r_sm.status_code, 200)
        self.assertIn("application/xml", r_sm["Content-Type"])
        xml_text = r_sm.content.decode("utf-8")
        ET.fromstring(xml_text)  # валидный XML
        self.assertIn("/collections/memy-s-kotami/", xml_text)
        self.assertIn(self.m_dec_top.get_absolute_url(), xml_text)
        self.assertNotIn("secret-private", xml_text)
        self.assertNotIn("hidden-unlisted", xml_text)
        self.assertNotIn(self.m_pending.get_absolute_url(), xml_text)

        # robots.txt
        r_rob = self.client.get("/robots.txt")
        self.assertEqual(r_rob.status_code, 200)
        rob_txt = r_rob.content.decode("utf-8")
        self.assertIn("Disallow: /admin/", rob_txt)
        self.assertIn("Sitemap:", rob_txt)
        self.assertIn("/sitemap.xml", rob_txt)

        # Публичное read-only API v1 для подборок
        csrf_client = Client(enforce_csrf_checks=True)
        r_list = csrf_client.get("/api/v1/collections")
        self.assertEqual(r_list.status_code, 200)
        self.assertEqual(r_list["Access-Control-Allow-Origin"], "*")
        self.assertEqual([c["slug"] for c in r_list.json()["items"]], [pub_ed.slug])

        r_det = csrf_client.get(f"/api/v1/collections/{pub_ed.slug}")
        self.assertEqual(r_det.status_code, 200)
        det = r_det.json()
        self.assertEqual(det["count"], 2)
        for item in det["items"]:
            self.assertNotIn("source_url", item)
            self.assertNotIn("source", item)
            self.assertNotIn("rel_path", item)

        # Приватные и unlisted -> 404 в API v1; POST -> 405
        self.assertEqual(csrf_client.get("/api/v1/collections/secret-private").status_code, 404)
        self.assertEqual(csrf_client.get("/api/v1/collections/hidden-unlisted").status_code, 404)
        self.assertEqual(csrf_client.post("/api/v1/collections", data="{}", content_type="application/json").status_code, 405)

        # Django Admin для Collection открывается админу
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get("/admin/catalog/collection/").status_code, 200)
        self.assertEqual(self.client.get(f"/admin/catalog/collection/{pub_ed.id}/change/").status_code, 200)
