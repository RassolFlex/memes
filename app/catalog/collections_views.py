"""SSR-страницы подборок (/collections/, /collections/<slug>/), SEO, sitemap.xml, robots.txt и внутреннее API."""
import json
from xml.sax.saxutils import escape as xml_escape

from django.conf import settings
from django.db import IntegrityError
from django.db.models import Max, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from accounts.permissions import auth_required
from accounts.views import serialize_user
from catalog.models import Collection, CollectionItem, Meme, MemeRating, Tag, TagGroup, slugify_ru
from catalog.serializers import serialize_collection, serialize_meme, serialize_tag, serialize_tag_group
from catalog.services.collections import (
    can_edit_collection,
    can_view_collection,
    get_collection_summary,
    resolve_collection_memes,
    validate_collection_rules,
)
from catalog.views import _build_sidebar_context, _fmt_duration, _is_admin, _parse_json


def _safe_json_ld(data: dict) -> str:
    return (
        json.dumps(data, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


# ---------- SSR-страницы подборок ----------

@require_GET
def collections_list_view(request):
    get_token(request)
    is_admin = _is_admin(request.user)

    editorial_qs = Collection.objects.filter(
        visibility=Collection.Visibility.PUBLIC,
        is_editorial=True,
    ).select_related("owner").order_by("sort_order", "-updated_at", "id")

    community_qs = Collection.objects.filter(
        visibility=Collection.Visibility.PUBLIC,
        is_editorial=False,
    ).select_related("owner").order_by("-updated_at", "id")[:60]

    def _pack(col: Collection) -> dict:
        summary = get_collection_summary(col)
        return {
            "id": col.id,
            "title": col.title,
            "h1": col.effective_h1,
            "slug": col.slug,
            "url": col.get_absolute_url(),
            "mode": col.mode,
            "mode_label": col.get_mode_display(),
            "is_editorial": col.is_editorial,
            "owner_username": col.owner.username if col.owner_id else "",
            "intro_text": (col.intro_text or "").strip(),
            "memes_count": summary["memes_count"],
            "cover_thumb_url": summary["cover_thumb_url"],
        }

    editorial_cards = [_pack(c) for c in editorial_qs]
    community_cards = [c for c in (_pack(col) for col in community_qs) if c["memes_count"] > 0]

    canonical_url = request.build_absolute_uri(reverse("catalog_collections_list"))
    meta_description = "Тематические подборки и коллекции мемов для монтажа: по настроению, темам, ключевым словам и месяцам."

    json_ld = {
        "@context": "https://schema.org",
        "@type": "CollectionPage",
        "name": "Подборки мемов - Каталог мемов",
        "description": meta_description,
        "url": canonical_url,
        "mainEntity": {
            "@type": "ItemList",
            "itemListElement": [
                {
                    "@type": "ListItem",
                    "position": idx,
                    "name": c["h1"],
                    "url": request.build_absolute_uri(c["url"]),
                }
                for idx, c in enumerate(editorial_cards[:30], 1)
            ],
        },
    }

    return render(request, "catalog/collections_list.html", {
        "editorial_cards": editorial_cards,
        "community_cards": community_cards,
        "sidebar": _build_sidebar_context(),
        "canonical_url": canonical_url,
        "meta_description": meta_description,
        "json_ld_safe": _safe_json_ld(json_ld),
        "user_authenticated": bool(request.user.is_authenticated),
        "user_username": request.user.username if request.user.is_authenticated else "",
        "is_admin": is_admin,
    })


@require_GET
def collection_detail_view(request, slug: str):
    collection = get_object_or_404(Collection.objects.select_related("owner"), slug=slug)
    if not can_view_collection(request.user, collection):
        raise Http404("Подборка не найдена")

    get_token(request)
    is_admin = _is_admin(request.user)
    can_edit = can_edit_collection(request.user, collection)

    memes = resolve_collection_memes(collection)
    user_ratings = {}
    if request.user.is_authenticated and memes:
        user_ratings = dict(
            MemeRating.objects.filter(
                user=request.user,
                meme_id__in=[m.id for m in memes],
            ).values_list("meme_id", "score")
        )

    serialized_items = [
        serialize_meme(m, for_admin=is_admin, user_rating=user_ratings.get(m.id))
        for m in memes
    ]

    meme_cards = []
    cover_abs_url = ""
    for m in memes:
        manual_tags = sorted(mt.tag.name for mt in m.meme_tags.all() if mt.is_manual)
        auto_tags = sorted(mt.tag.name for mt in m.meme_tags.all() if mt.is_auto)
        thumb_url = reverse("catalog_thumb", args=[m.id]) if m.thumb else ""
        if thumb_url and not cover_abs_url:
            cover_abs_url = request.build_absolute_uri(thumb_url)
        meme_cards.append({
            "id": m.id,
            "title": m.title,
            "kind": m.kind,
            "duration_str": _fmt_duration(m.duration),
            "thumb_url": thumb_url,
            "media_url": reverse("catalog_media", args=[m.id]),
            "download_url": reverse("catalog_download_file", args=[m.id]),
            "page_url": m.get_absolute_url(),
            "tags_str": ", ".join(manual_tags[:4]) or ", ".join(auto_tags[:3]),
            "is_gs": "гринскрин" in auto_tags,
            "views_count": m.views_count,
            "downloads_count": m.downloads_count,
            "rating_avg": f"{round(float(m.rating_avg or 0.0), 1):.1f}".replace(".", ","),
            "rating_count": m.rating_count,
        })

    canonical_url = request.build_absolute_uri(collection.get_absolute_url())
    collections_abs_url = request.build_absolute_uri(reverse("catalog_collections_list"))
    home_abs_url = request.build_absolute_uri("/")

    meta_description = (collection.meta_description or "").strip()
    if not meta_description:
        if collection.intro_text:
            snippet = " ".join(collection.intro_text.split())
            meta_description = snippet[:157].rstrip() + "..." if len(snippet) > 160 else snippet
        else:
            meta_description = f"{collection.effective_h1} - подборка из {len(meme_cards)} мемов для монтажа."

    is_indexable = collection.visibility == Collection.Visibility.PUBLIC

    json_ld = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": "Каталог мемов", "item": home_abs_url},
                    {"@type": "ListItem", "position": 2, "name": "Подборки", "item": collections_abs_url},
                    {"@type": "ListItem", "position": 3, "name": collection.effective_h1, "item": canonical_url},
                ],
            },
            {
                "@type": "CollectionPage",
                "name": collection.effective_h1,
                "description": meta_description,
                "url": canonical_url,
                "mainEntity": {
                    "@type": "ItemList",
                    "numberOfItems": len(meme_cards),
                    "itemListElement": [
                        {
                            "@type": "ListItem",
                            "position": idx,
                            "name": mc["title"],
                            "url": request.build_absolute_uri(mc["page_url"]),
                        }
                        for idx, mc in enumerate(meme_cards[:50], 1)
                    ],
                },
            },
        ],
    }

    all_tag_groups = [serialize_tag_group(g) for g in TagGroup.objects.all()] if is_admin else []
    all_tags = [serialize_tag(t) for t in Tag.objects.select_related("group").order_by("name")] if is_admin else []

    context = {
        "collection": collection,
        "h1": collection.effective_h1,
        "meta_title": collection.effective_meta_title,
        "meta_description": meta_description,
        "canonical_url": canonical_url,
        "cover_abs_url": cover_abs_url,
        "is_indexable": is_indexable,
        "meme_cards": meme_cards,
        "memes_count": len(meme_cards),
        "sidebar": _build_sidebar_context(),
        "json_ld_safe": _safe_json_ld(json_ld),
        "items_json_safe": _safe_json_ld(serialized_items),
        "initial_user_json_safe": _safe_json_ld(serialize_user(request.user)),
        "all_tag_groups_json_safe": _safe_json_ld(all_tag_groups),
        "all_tags_json_safe": _safe_json_ld(all_tags),
        "local_mode": settings.LOCAL_MODE,
        "can_reveal_in_explorer": bool(settings.LOCAL_MODE and settings.LAUNCHED_VIA_BAT),
        "user_authenticated": bool(request.user.is_authenticated),
        "user_username": request.user.username if request.user.is_authenticated else "",
        "is_admin": is_admin,
        "can_edit": can_edit,
    }
    if is_admin:
        context["admin_change_url"] = reverse("admin:catalog_collection_change", args=[collection.id])

    return render(request, "catalog/collection_detail.html", context)


# ---------- SEO: sitemap.xml и robots.txt ----------

@require_GET
def sitemap_xml_view(request):
    entries: list[tuple[str, str, str]] = []  # (loc, lastmod, priority)

    home_url = request.build_absolute_uri("/")
    collections_url = request.build_absolute_uri(reverse("catalog_collections_list"))
    latest_meme = Meme.objects.filter(status=Meme.Status.APPROVED).aggregate(m=Max("updated_at"))["m"]
    latest_str = latest_meme.date().isoformat() if latest_meme else ""

    entries.append((home_url, latest_str, "1.0"))
    entries.append((collections_url, latest_str, "0.9"))

    # Публичные подборки (редакционные + непустые пользовательские)
    pub_collections = Collection.objects.filter(visibility=Collection.Visibility.PUBLIC).order_by(
        "-is_editorial", "sort_order", "-updated_at"
    )
    for col in pub_collections:
        if not col.is_editorial and not resolve_collection_memes(col, max_items=1):
            continue
        loc = request.build_absolute_uri(col.get_absolute_url())
        lastmod = col.updated_at.date().isoformat() if col.updated_at else ""
        prio = "0.8" if col.is_editorial else "0.6"
        entries.append((loc, lastmod, prio))

    # Все одобренные страницы мемов
    approved_memes = Meme.objects.filter(status=Meme.Status.APPROVED).only("id", "title", "slug", "updated_at").order_by("-updated_at", "-id")
    for m in approved_memes:
        loc = request.build_absolute_uri(m.get_absolute_url())
        lastmod = m.updated_at.date().isoformat() if m.updated_at else ""
        entries.append((loc, lastmod, "0.7"))

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    for loc, lastmod, prio in entries:
        lines.append("  <url>")
        lines.append(f"    <loc>{xml_escape(loc)}</loc>")
        if lastmod:
            lines.append(f"    <lastmod>{xml_escape(lastmod)}</lastmod>")
        lines.append(f"    <priority>{prio}</priority>")
        lines.append("  </url>")
    lines.append("</urlset>")
    return HttpResponse("\n".join(lines), content_type="application/xml; charset=utf-8")


@require_GET
def robots_txt_view(request):
    sitemap_url = request.build_absolute_uri(reverse("catalog_sitemap_xml"))
    body = "\n".join([
        "User-agent: *",
        "Allow: /",
        "Disallow: /admin/",
        "Disallow: /api/admin/",
        "Disallow: /api/auth/",
        "Disallow: /api/uploads",
        f"Sitemap: {sitemap_url}",
    ])
    return HttpResponse(body + "\n", content_type="text/plain; charset=utf-8")


# ---------- Внутреннее API подборок ----------

@require_http_methods(["GET", "POST"])
def collections_api_view(request):
    if request.method == "GET":
        is_admin = _is_admin(request.user)
        raw_meme_id = (request.GET.get("meme_id") or "").strip()
        meme_id = int(raw_meme_id) if raw_meme_id.isdigit() else None

        featured_qs = Collection.objects.filter(
            visibility=Collection.Visibility.PUBLIC,
            is_editorial=True,
            is_featured=True,
        ).select_related("owner").order_by("sort_order", "-updated_at", "id")

        featured_out = []
        for col in featured_qs:
            summary = get_collection_summary(col)
            featured_out.append(serialize_collection(
                col,
                memes_count=summary["memes_count"],
                cover_thumb_url=summary["cover_thumb_url"],
                for_admin=is_admin,
            ))

        mine_out = []
        editorial_out = []

        if request.user.is_authenticated:
            item_map: dict[int, str] = {}
            if meme_id:
                item_map = dict(
                    CollectionItem.objects.filter(meme_id=meme_id)
                    .values_list("collection_id", "role")
                )

            mine_qs = Collection.objects.filter(
                owner=request.user,
                is_editorial=False,
            ).select_related("owner").order_by("-updated_at", "id")
            for col in mine_qs:
                summary = get_collection_summary(col)
                role = item_map.get(col.id, "")
                mine_out.append(serialize_collection(
                    col,
                    memes_count=summary["memes_count"],
                    cover_thumb_url=summary["cover_thumb_url"],
                    for_owner_or_admin=True,
                    for_admin=is_admin,
                    contains_meme=(bool(role) if meme_id else None),
                    item_role=role,
                ))

            if is_admin:
                ed_qs = Collection.objects.filter(is_editorial=True).select_related("owner").order_by(
                    "sort_order", "-updated_at", "id"
                )
                for col in ed_qs:
                    summary = get_collection_summary(col)
                    role = item_map.get(col.id, "")
                    editorial_out.append(serialize_collection(
                        col,
                        memes_count=summary["memes_count"],
                        cover_thumb_url=summary["cover_thumb_url"],
                        for_owner_or_admin=True,
                        for_admin=True,
                        contains_meme=(bool(role) if meme_id else None),
                        item_role=role,
                    ))

        return JsonResponse({
            "featured": featured_out,
            "mine": mine_out,
            "editorial": editorial_out,
        })

    # POST: создание новой подборки (auth required)
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Требуется авторизация"}, status=401)

    is_admin = _is_admin(request.user)
    body = _parse_json(request)
    title = (body.get("title") or "").strip()
    if not title:
        return JsonResponse({"error": "Укажи название подборки"}, status=400)
    if len(title) > 160:
        return JsonResponse({"error": "Название слишком длинное (максимум 160 символов)"}, status=400)

    visibility = (body.get("visibility") or Collection.Visibility.PRIVATE).strip().lower()
    if visibility not in (
        Collection.Visibility.PUBLIC,
        Collection.Visibility.UNLISTED,
        Collection.Visibility.PRIVATE,
    ):
        return JsonResponse({"error": "Некорректная видимость подборки"}, status=400)

    is_editorial = bool(body.get("is_editorial", False))
    mode = (body.get("mode") or Collection.Mode.MANUAL).strip().lower()
    if mode not in (Collection.Mode.MANUAL, Collection.Mode.SMART, Collection.Mode.HYBRID):
        return JsonResponse({"error": "Некорректный режим подборки"}, status=400)

    # Обычный пользователь может создавать только свои ручные (manual) не-редакционные коллекции
    if not is_admin:
        if is_editorial or mode != Collection.Mode.MANUAL:
            return JsonResponse(
                {"error": "Редакционные и умные подборки может создавать только администратор"},
                status=403,
            )

    rules = {}
    if is_admin and mode in (Collection.Mode.SMART, Collection.Mode.HYBRID):
        try:
            rules = validate_collection_rules(body.get("rules"))
        except ValueError as exc:
            return JsonResponse({"error": str(exc)}, status=400)

    slug = ""
    if is_admin and (body.get("slug") or "").strip():
        slug = slugify_ru(str(body.get("slug")), fallback="collection", max_length=165)

    try:
        sort_order = int(body.get("sort_order") or 0) if is_admin else 0
    except (TypeError, ValueError):
        sort_order = 0

    try:
        col = Collection.objects.create(
            title=title,
            slug=slug,
            mode=mode,
            visibility=visibility,
            owner=request.user,
            is_editorial=is_editorial if is_admin else False,
            is_featured=bool(body.get("is_featured", False)) if (is_admin and is_editorial) else False,
            sort_order=sort_order,
            rules=rules,
            h1=(body.get("h1") or "").strip()[:220] if is_admin else "",
            meta_title=(body.get("meta_title") or "").strip()[:220] if is_admin else "",
            meta_description=(body.get("meta_description") or "").strip()[:320] if is_admin else "",
            intro_text=(body.get("intro_text") or "").strip()[:4000],
            bottom_text=(body.get("bottom_text") or "").strip()[:20000] if is_admin else "",
        )
    except IntegrityError:
        return JsonResponse({"error": "Подборка с таким URL-слагом уже существует"}, status=409)

    summary = get_collection_summary(col)
    return JsonResponse(
        {
            "ok": True,
            "collection": serialize_collection(
                col,
                memes_count=summary["memes_count"],
                cover_thumb_url=summary["cover_thumb_url"],
                for_owner_or_admin=True,
                for_admin=is_admin,
            ),
        },
        status=201,
    )


@require_http_methods(["GET", "POST"])
def collection_detail_api_view(request, collection_id: int):
    col = get_object_or_404(Collection.objects.select_related("owner"), pk=collection_id)
    is_admin = _is_admin(request.user)

    if request.method == "GET":
        if not can_view_collection(request.user, col):
            return JsonResponse({"error": "Подборка не найдена"}, status=404)
        memes = resolve_collection_memes(col)
        cover = ""
        for m in memes:
            if m.thumb:
                cover = reverse("catalog_thumb", args=[m.id])
                break
        return JsonResponse({
            "collection": serialize_collection(
                col,
                memes_count=len(memes),
                cover_thumb_url=cover,
                for_owner_or_admin=can_edit_collection(request.user, col),
                for_admin=is_admin,
            ),
            "items": [serialize_meme(m, for_admin=is_admin) for m in memes],
        })

    # POST: обновление подборки
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Требуется авторизация"}, status=401)
    if not can_edit_collection(request.user, col):
        return JsonResponse({"error": "Нет прав на редактирование этой подборки"}, status=403)

    body = _parse_json(request)
    if "title" in body:
        title = (body.get("title") or "").strip()
        if not title:
            return JsonResponse({"error": "Название не может быть пустым"}, status=400)
        col.title = title[:160]

    if "visibility" in body:
        vis = (body.get("visibility") or "").strip().lower()
        if vis not in (Collection.Visibility.PUBLIC, Collection.Visibility.UNLISTED, Collection.Visibility.PRIVATE):
            return JsonResponse({"error": "Некорректная видимость"}, status=400)
        col.visibility = vis

    if "intro_text" in body:
        col.intro_text = (body.get("intro_text") or "").strip()[:4000]

    if is_admin:
        if "slug" in body and (body.get("slug") or "").strip():
            col.slug = slugify_ru(str(body.get("slug")), fallback="collection", max_length=165)
        if "mode" in body:
            mode = (body.get("mode") or "").strip().lower()
            if mode not in (Collection.Mode.MANUAL, Collection.Mode.SMART, Collection.Mode.HYBRID):
                return JsonResponse({"error": "Некорректный режим"}, status=400)
            col.mode = mode
        if "is_editorial" in body:
            col.is_editorial = bool(body.get("is_editorial"))
        if "is_featured" in body:
            col.is_featured = bool(body.get("is_featured")) and col.is_editorial
        if "sort_order" in body:
            try:
                col.sort_order = int(body.get("sort_order") or 0)
            except (TypeError, ValueError):
                return JsonResponse({"error": "Некорректный порядок сортировки"}, status=400)
        if "rules" in body:
            try:
                col.rules = validate_collection_rules(body.get("rules"))
            except ValueError as exc:
                return JsonResponse({"error": str(exc)}, status=400)
        if "h1" in body:
            col.h1 = (body.get("h1") or "").strip()[:220]
        if "meta_title" in body:
            col.meta_title = (body.get("meta_title") or "").strip()[:220]
        if "meta_description" in body:
            col.meta_description = (body.get("meta_description") or "").strip()[:320]
        if "bottom_text" in body:
            col.bottom_text = (body.get("bottom_text") or "").strip()[:20000]

    try:
        col.save()
    except IntegrityError:
        return JsonResponse({"error": "Подборка с таким URL-слагом уже существует"}, status=409)

    summary = get_collection_summary(col)
    return JsonResponse({
        "ok": True,
        "collection": serialize_collection(
            col,
            memes_count=summary["memes_count"],
            cover_thumb_url=summary["cover_thumb_url"],
            for_owner_or_admin=True,
            for_admin=is_admin,
        ),
    })


@require_POST
@auth_required
def collection_delete_api_view(request, collection_id: int):
    col = get_object_or_404(Collection, pk=collection_id)
    if not can_edit_collection(request.user, col):
        return JsonResponse({"error": "Нет прав на удаление этой подборки"}, status=403)
    col.delete()
    return JsonResponse({"ok": True})


@require_POST
@auth_required
def collection_item_mutate_api_view(request, collection_id: int):
    """
    Добавление / удаление / переключение мема в подборке в 1 клик.
    POST {meme_id: int, action: "toggle"|"add"|"remove", role: "manual"|"pinned"|"excluded"}
    """
    col = get_object_or_404(Collection, pk=collection_id)
    if not can_edit_collection(request.user, col):
        return JsonResponse({"error": "Нет прав на изменение этой подборки"}, status=403)

    if col.mode == Collection.Mode.SMART:
        return JsonResponse(
            {"error": "Умная подборка формируется по правилам. Переключи режим на hybrid, чтобы закреплять или исключать мемы."},
            status=400,
        )

    body = _parse_json(request)
    try:
        meme_id = int(body.get("meme_id"))
    except (TypeError, ValueError):
        return JsonResponse({"error": "Некорректный meme_id"}, status=400)

    meme = get_object_or_404(Meme, pk=meme_id, status=Meme.Status.APPROVED)
    action = (body.get("action") or "toggle").strip().lower()
    if action not in ("toggle", "add", "remove"):
        return JsonResponse({"error": "Некорректное действие (toggle/add/remove)"}, status=400)

    default_role = (
        CollectionItem.Role.PINNED if col.mode == Collection.Mode.HYBRID else CollectionItem.Role.MANUAL
    )
    role = (body.get("role") or default_role).strip().lower()
    if role not in (CollectionItem.Role.MANUAL, CollectionItem.Role.PINNED, CollectionItem.Role.EXCLUDED):
        return JsonResponse({"error": "Некорректная роль элемента"}, status=400)
    if col.mode == Collection.Mode.MANUAL and role == CollectionItem.Role.EXCLUDED:
        return JsonResponse({"error": "Исключение доступно только для гибридных подборок"}, status=400)

    existing = CollectionItem.objects.filter(collection=col, meme=meme).first()
    in_collection = False
    current_role = ""

    if action == "remove":
        if existing:
            existing.delete()
    elif action == "toggle":
        if existing and existing.role == role:
            existing.delete()
        elif existing:
            existing.role = role
            existing.save(update_fields=["role"])
            in_collection = True
            current_role = role
        else:
            max_pos = CollectionItem.objects.filter(collection=col).aggregate(m=Max("position"))["m"]
            next_pos = (max_pos + 1) if max_pos is not None else 0
            CollectionItem.objects.create(
                collection=col,
                meme=meme,
                role=role,
                position=next_pos,
                added_by=request.user,
            )
            in_collection = True
            current_role = role
    else:  # add
        if existing:
            if existing.role != role:
                existing.role = role
                existing.save(update_fields=["role"])
            in_collection = True
            current_role = role
        else:
            max_pos = CollectionItem.objects.filter(collection=col).aggregate(m=Max("position"))["m"]
            next_pos = (max_pos + 1) if max_pos is not None else 0
            CollectionItem.objects.create(
                collection=col,
                meme=meme,
                role=role,
                position=next_pos,
                added_by=request.user,
            )
            in_collection = True
            current_role = role

    col.save(update_fields=["updated_at"])
    summary = get_collection_summary(col)
    return JsonResponse({
        "ok": True,
        "collection_id": col.id,
        "meme_id": meme.id,
        "contains_meme": in_collection,
        "item_role": current_role,
        "memes_count": summary["memes_count"],
    })
