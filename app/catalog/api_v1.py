"""Публичное read-only GET API v1 для людей, внешних скриптов и AI/LLM (/api/v1/...)."""
from functools import wraps
from urllib.parse import quote

from django.core.paginator import Paginator
from django.db.models import Count, Max, Q, Sum
from django.http import HttpResponse, JsonResponse
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt

from catalog.models import Folder, Meme, MemeTag, Tag, slugify_ru
from catalog.views import _apply_search, _apply_sort, get_related_memes

DEFAULT_API_PAGE_SIZE = 50
MAX_API_PAGE_SIZE = 200


def _add_cors_headers(response: HttpResponse) -> HttpResponse:
    response["Access-Control-Allow-Origin"] = "*"
    response["Access-Control-Allow-Methods"] = "GET, HEAD, OPTIONS"
    response["Access-Control-Allow-Headers"] = "Content-Type, Accept"
    return response


def _json(data: dict, *, status: int = 200) -> JsonResponse:
    return JsonResponse(data, status=status, json_dumps_params={"ensure_ascii": False})


def public_readonly_api(view_func):
    """Обеспечивает строго read-only GET/HEAD/OPTIONS API и CORS заголовки."""
    @csrf_exempt
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if request.method == "OPTIONS":
            resp = HttpResponse(status=204)
            return _add_cors_headers(resp)
        if request.method not in ("GET", "HEAD"):
            resp = _json(
                {"error": "Method not allowed. This public API is strictly read-only (GET/HEAD/OPTIONS)."},
                status=405,
            )
            resp["Allow"] = "GET, HEAD, OPTIONS"
            return _add_cors_headers(resp)
        resp = view_func(request, *args, **kwargs)
        return _add_cors_headers(resp)

    return _wrapped


def _parse_csv_params(request, *names: str) -> list[str]:
    values: list[str] = []
    for name in names:
        for raw in request.GET.getlist(name):
            for part in raw.split(","):
                clean = part.strip().lower()
                if clean and clean not in values:
                    values.append(clean)
    return values


def _parse_float(raw: str | None) -> float | None:
    if raw is None or not raw.strip():
        return None
    try:
        return float(raw.strip().replace(",", "."))
    except ValueError:
        return None


def _resolve_category_ids(raw_cat: str) -> list[int] | None:
    val = (raw_cat or "").strip()
    if not val:
        return None
    low = val.lower()
    matched = [
        f.id
        for f in Folder.objects.only("id", "name", "slug")
        if f.slug.lower() == low or f.name.lower() == low
    ]
    return matched


def _filter_approved_memes(request):
    """Применяет все поддерживаемые фильтры API v1 строго к approved мемам."""
    qs = Meme.objects.filter(status=Meme.Status.APPROVED)

    raw_cat = (request.GET.get("category") or request.GET.get("folder") or "").strip()
    if raw_cat:
        cat_ids = _resolve_category_ids(raw_cat)
        if not cat_ids:
            return qs.none(), False
        qs = qs.filter(folder_id__in=cat_ids)

    kind = (request.GET.get("kind") or "").strip().lower()
    if kind in (Meme.Kind.VIDEO, Meme.Kind.AUDIO):
        qs = qs.filter(kind=kind)

    orient = (request.GET.get("orient") or "").strip().lower()
    if orient in ("h", "v", "sq"):
        qs = qs.filter(orientation=orient)

    dur = (request.GET.get("dur") or "").strip().lower()
    if dur == "s":
        qs = qs.filter(duration__isnull=False, duration__lte=3.0)
    elif dur == "m":
        qs = qs.filter(duration__gt=3.0, duration__lte=10.0)
    elif dur == "l":
        qs = qs.filter(duration__gt=10.0, duration__lte=20.0)
    elif dur == "xl":
        qs = qs.filter(duration__gt=20.0)

    min_dur = _parse_float(request.GET.get("min_dur"))
    if min_dur is not None:
        qs = qs.filter(duration__isnull=False, duration__gte=min_dur)

    max_dur = _parse_float(request.GET.get("max_dur"))
    if max_dur is not None:
        qs = qs.filter(duration__isnull=False, duration__lte=max_dur)

    include_tokens = _parse_csv_params(request, "tag", "tags", "include")
    for tok in include_tokens:
        qs = qs.filter(Q(tags__name=tok) | Q(tags__slug=tok))
    if include_tokens:
        qs = qs.distinct()

    exclude_tokens = _parse_csv_params(request, "exclude")
    if exclude_tokens:
        qs = qs.exclude(Q(tags__name__in=exclude_tokens) | Q(tags__slug__in=exclude_tokens))

    raw_q = (request.GET.get("q") or "").strip()
    qs, layout_fixed = _apply_search(qs, raw_q)
    return qs, layout_fixed


def serialize_public_meme(meme: Meme, request) -> dict:
    """
    Строго публичный формат мема для /api/v1/.
    НИКОГДА не отдает админские поля (source_url, rel_path, full_path, moderated_by, uploaded_by и т.д.).
    """
    manual_tags: list[str] = []
    auto_tags: list[str] = []
    prefetched = getattr(meme, "_prefetched_objects_cache", {})
    if "meme_tags" in prefetched:
        for mt in meme.meme_tags.all():
            if mt.is_manual:
                manual_tags.append(mt.tag.name)
            if mt.is_auto:
                auto_tags.append(mt.tag.name)
        manual_tags.sort()
        auto_tags.sort()
    else:
        manual_tags = meme.get_manual_tag_names()
        auto_tags = meme.get_auto_tag_names()

    all_tags = sorted(set(manual_tags) | set(auto_tags))
    slug = meme.slug or slugify_ru(meme.title, fallback="meme", max_length=180)
    thumb_url = request.build_absolute_uri(reverse("catalog_thumb", args=[meme.id])) if meme.thumb else ""

    return {
        "id": meme.id,
        "slug": slug,
        "title": meme.title,
        "kind": meme.kind,
        "ext": meme.ext,
        "category": {
            "id": meme.folder_id,
            "name": meme.folder.name,
            "slug": meme.folder.slug,
            "label": meme.folder.label,
            "url": request.build_absolute_uri(f"/?folder={quote(meme.folder.name)}"),
        },
        "tags": manual_tags,
        "auto_tags": auto_tags,
        "all_tags": all_tags,
        "transcript": meme.transcript or "",
        "duration": meme.duration,
        "width": meme.width,
        "height": meme.height,
        "orientation": meme.orientation,
        "size": meme.size,
        "views_count": meme.views_count,
        "downloads_count": meme.downloads_count,
        "rating": {
            "average": round(float(meme.rating_avg or 0.0), 1),
            "count": meme.rating_count,
        },
        "added_at": meme.added_at.isoformat() if meme.added_at else "",
        "has_audio_track": bool(meme.audio_rel_path),
        "url": request.build_absolute_uri(meme.get_absolute_url()),
        "api_url": request.build_absolute_uri(reverse("api_v1_meme_detail", args=[meme.id])),
        "media_url": request.build_absolute_uri(reverse("catalog_media", args=[meme.id])),
        "download_url": request.build_absolute_uri(reverse("catalog_download_file", args=[meme.id])),
        "thumb_url": thumb_url,
    }


def _build_page_url(request, target_page: int, page_size: int) -> str:
    params = request.GET.copy()
    params["page"] = str(target_page)
    params["page_size"] = str(page_size)
    return request.build_absolute_uri(f"{request.path}?{params.urlencode()}")


# ---------- Endpoints ----------

@public_readonly_api
def api_v1_index_view(request):
    memes_url = request.build_absolute_uri(reverse("api_v1_memes"))
    random_url = request.build_absolute_uri(reverse("api_v1_meme_random"))
    categories_url = request.build_absolute_uri(reverse("api_v1_categories"))
    folders_url = request.build_absolute_uri(reverse("api_v1_folders"))
    tags_url = request.build_absolute_uri(reverse("api_v1_tags"))
    stats_url = request.build_absolute_uri(reverse("api_v1_stats"))
    openapi_url = request.build_absolute_uri(reverse("api_v1_openapi"))
    base_url = request.build_absolute_uri("/").rstrip("/")

    return _json({
        "name": "Memes Catalog Public API",
        "version": "1.0",
        "read_only": True,
        "description": (
            "Public read-only GET API for the meme video and audio catalog. "
            "Supports full-text search across titles, categories, tags, and Whisper speech transcripts "
            "(with Russian e/yo normalization and automatic EN-to-RU keyboard layout fix). "
            "Returns direct canonical page URLs and media URLs for approved public memes only."
        ),
        "catalog_url": request.build_absolute_uri("/"),
        "openapi_url": openapi_url,
        "endpoints": {
            "index": {
                "method": "GET",
                "url": request.build_absolute_uri(reverse("api_v1_index")),
                "description": "API index and documentation for humans and AI agents.",
            },
            "openapi": {
                "method": "GET",
                "url": openapi_url,
                "description": "OpenAPI 3.0.3 JSON specification for tools, LLMs, and clients.",
            },
            "memes": {
                "method": "GET",
                "url": memes_url,
                "description": "Paginated list of approved memes with search, filters, and sorting.",
                "query_params": {
                    "q": "Text search across title, category, tags, and speech transcript (with EN->RU layout fix).",
                    "category": "Category slug or name (case-insensitive). Alias: folder.",
                    "folder": "Alias for category.",
                    "tag": "Comma-separated required tag names or slugs (ALL must match). Aliases: tags, include.",
                    "tags": "Alias for tag.",
                    "include": "Alias for tag.",
                    "exclude": "Comma-separated excluded tag names or slugs (NONE may match, e.g. exclude=мат).",
                    "kind": "Media type: video or audio.",
                    "orient": "Orientation: h (horizontal), v (vertical), sq (square).",
                    "dur": "Duration bucket: s (<=3s), m (3-10s), l (10-20s), xl (>20s).",
                    "min_dur": "Minimum duration in seconds (float).",
                    "max_dur": "Maximum duration in seconds (float).",
                    "sort": "Sort order: cat (default), name, new, short, long, popular, downloads, rating.",
                    "page": "Page number (default 1).",
                    "page_size": f"Items per page (default {DEFAULT_API_PAGE_SIZE}, max {MAX_API_PAGE_SIZE}).",
                },
            },
            "meme_random": {
                "method": "GET",
                "url": random_url,
                "description": "Single random approved meme matching any of the meme list filters.",
            },
            "meme_detail": {
                "method": "GET",
                "url_template": f"{base_url}/api/v1/memes/{{meme_id}}",
                "description": "Full public details of one approved meme plus up to 6 related memes.",
            },
            "categories": {
                "method": "GET",
                "url": categories_url,
                "description": "All meme categories ordered by sort_order and name with approved meme counts.",
            },
            "folders": {
                "method": "GET",
                "url": folders_url,
                "description": "Alias for categories.",
            },
            "tags": {
                "method": "GET",
                "url": tags_url,
                "description": "All tags used on approved memes. Optional query param: type=manual|auto.",
            },
            "stats": {
                "method": "GET",
                "url": stats_url,
                "description": "Library overview counts and latest addition date.",
            },
        },
        "examples": [
            {
                "description": "Search memes by phrase and exclude profanity",
                "url": f"{memes_url}?q={quote('привет')}&exclude={quote('мат')}",
            },
            {
                "description": "Short vertical video memes up to 5 seconds",
                "url": f"{memes_url}?kind=video&orient=v&max_dur=5&sort=short",
            },
            {
                "description": "Random approved meme without profanity",
                "url": f"{random_url}?exclude={quote('мат')}",
            },
            {
                "description": "List all manual tags",
                "url": f"{tags_url}?type=manual",
            },
            {
                "description": "Library statistics",
                "url": stats_url,
            },
        ],
    })


@public_readonly_api
def api_v1_openapi_view(request):
    server_url = request.build_absolute_uri("/").rstrip("/")

    filter_parameters = [
        {
            "name": "q",
            "in": "query",
            "description": "Text search across title, category, tags, and transcript (supports EN->RU layout autofix).",
            "schema": {"type": "string"},
        },
        {
            "name": "category",
            "in": "query",
            "description": "Filter by category slug or name (case-insensitive).",
            "schema": {"type": "string"},
        },
        {
            "name": "folder",
            "in": "query",
            "description": "Alias for category (slug or name, case-insensitive).",
            "schema": {"type": "string"},
        },
        {
            "name": "tag",
            "in": "query",
            "description": "Comma-separated tag names or slugs that must all match.",
            "schema": {"type": "string"},
        },
        {
            "name": "tags",
            "in": "query",
            "description": "Alias for tag.",
            "schema": {"type": "string"},
        },
        {
            "name": "include",
            "in": "query",
            "description": "Alias for tag.",
            "schema": {"type": "string"},
        },
        {
            "name": "exclude",
            "in": "query",
            "description": "Comma-separated tag names or slugs to exclude (e.g. exclude=мат).",
            "schema": {"type": "string"},
        },
        {
            "name": "kind",
            "in": "query",
            "description": "Media kind filter.",
            "schema": {"type": "string", "enum": ["video", "audio"]},
        },
        {
            "name": "orient",
            "in": "query",
            "description": "Video orientation filter.",
            "schema": {"type": "string", "enum": ["h", "v", "sq"]},
        },
        {
            "name": "dur",
            "in": "query",
            "description": "Duration preset: s (<=3s), m (3-10s), l (10-20s), xl (>20s).",
            "schema": {"type": "string", "enum": ["s", "m", "l", "xl"]},
        },
        {
            "name": "min_dur",
            "in": "query",
            "description": "Minimum duration in seconds.",
            "schema": {"type": "number", "minimum": 0},
        },
        {
            "name": "max_dur",
            "in": "query",
            "description": "Maximum duration in seconds.",
            "schema": {"type": "number", "minimum": 0},
        },
    ]

    list_parameters = filter_parameters + [
        {
            "name": "sort",
            "in": "query",
            "description": "Sort order.",
            "schema": {"type": "string", "enum": ["cat", "name", "new", "short", "long", "popular", "downloads", "rating"], "default": "cat"},
        },
        {
            "name": "page",
            "in": "query",
            "description": "Page number (1-based).",
            "schema": {"type": "integer", "minimum": 1, "default": 1},
        },
        {
            "name": "page_size",
            "in": "query",
            "description": f"Items per page (default {DEFAULT_API_PAGE_SIZE}, max {MAX_API_PAGE_SIZE}).",
            "schema": {"type": "integer", "minimum": 1, "maximum": MAX_API_PAGE_SIZE, "default": DEFAULT_API_PAGE_SIZE},
        },
    ]

    spec = {
        "openapi": "3.0.3",
        "info": {
            "title": "Memes Catalog Public API",
            "version": "1.0.0",
            "description": (
                "Read-only public GET API for searching and browsing approved memes, categories, "
                "tags, and statistics. Designed for humans, scripts, and AI/LLM agents."
            ),
        },
        "servers": [{"url": server_url}],
        "paths": {
            "/api/v1/": {
                "get": {
                    "operationId": "getApiIndex",
                    "summary": "API index and usage examples",
                    "responses": {
                        "200": {
                            "description": "API metadata and endpoint directory",
                            "content": {"application/json": {"schema": {"type": "object"}}},
                        }
                    },
                }
            },
            "/api/v1/openapi.json": {
                "get": {
                    "operationId": "getOpenApiSpec",
                    "summary": "OpenAPI 3.0.3 specification",
                    "responses": {
                        "200": {
                            "description": "OpenAPI 3.0.3 JSON document",
                            "content": {"application/json": {"schema": {"type": "object"}}},
                        }
                    },
                }
            },
            "/api/v1/memes": {
                "get": {
                    "operationId": "listMemes",
                    "summary": "Search and list approved memes",
                    "parameters": list_parameters,
                    "responses": {
                        "200": {
                            "description": "Paginated list of public memes",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/MemeListResponse"}
                                }
                            },
                        }
                    },
                }
            },
            "/api/v1/memes/random": {
                "get": {
                    "operationId": "getRandomMeme",
                    "summary": "Get a random approved meme matching optional filters",
                    "parameters": filter_parameters,
                    "responses": {
                        "200": {
                            "description": "Random public meme",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/Meme"}
                                }
                            },
                        },
                        "404": {
                            "description": "No matching meme found",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/ErrorResponse"}
                                }
                            },
                        },
                    },
                }
            },
            "/api/v1/memes/{meme_id}": {
                "get": {
                    "operationId": "getMemeDetail",
                    "summary": "Get full public details of one approved meme and related memes",
                    "parameters": [
                        {
                            "name": "meme_id",
                            "in": "path",
                            "required": True,
                            "description": "Numeric meme ID",
                            "schema": {"type": "integer"},
                        }
                    ],
                    "responses": {
                        "200": {
                            "description": "Public meme details with related memes",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/MemeDetail"}
                                }
                            },
                        },
                        "404": {
                            "description": "Meme not found or not approved",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/ErrorResponse"}
                                }
                            },
                        },
                    },
                }
            },
            "/api/v1/categories": {
                "get": {
                    "operationId": "listCategories",
                    "summary": "List all meme categories with approved meme counts",
                    "responses": {
                        "200": {
                            "description": "Category list",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/CategoryListResponse"}
                                }
                            },
                        }
                    },
                }
            },
            "/api/v1/folders": {
                "get": {
                    "operationId": "listFolders",
                    "summary": "Alias for listing all meme categories",
                    "responses": {
                        "200": {
                            "description": "Category list",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/CategoryListResponse"}
                                }
                            },
                        }
                    },
                }
            },
            "/api/v1/tags": {
                "get": {
                    "operationId": "listTags",
                    "summary": "List tags used on approved memes",
                    "parameters": [
                        {
                            "name": "type",
                            "in": "query",
                            "description": "Filter tags by manual or auto.",
                            "schema": {"type": "string", "enum": ["manual", "auto"]},
                        }
                    ],
                    "responses": {
                        "200": {
                            "description": "Tag list",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/TagListResponse"}
                                }
                            },
                        }
                    },
                }
            },
            "/api/v1/stats": {
                "get": {
                    "operationId": "getStats",
                    "summary": "Get public library statistics",
                    "responses": {
                        "200": {
                            "description": "Library statistics",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/StatsResponse"}
                                }
                            },
                        }
                    },
                }
            },
        },
        "components": {
            "schemas": {
                "CategoryBrief": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "name": {"type": "string"},
                        "slug": {"type": "string"},
                        "label": {"type": "string"},
                        "url": {"type": "string", "format": "uri"},
                    },
                    "required": ["id", "name", "slug", "label", "url"],
                },
                "Category": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "name": {"type": "string"},
                        "slug": {"type": "string"},
                        "label": {"type": "string"},
                        "sort_order": {"type": "integer"},
                        "memes_count": {"type": "integer"},
                        "url": {"type": "string", "format": "uri"},
                        "api_url": {"type": "string", "format": "uri"},
                    },
                    "required": ["id", "name", "slug", "label", "sort_order", "memes_count", "url", "api_url"],
                },
                "TagItem": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "name": {"type": "string"},
                        "slug": {"type": "string"},
                        "is_manual": {"type": "boolean"},
                        "is_auto": {"type": "boolean"},
                        "memes_count": {"type": "integer"},
                        "url": {"type": "string", "format": "uri"},
                        "api_url": {"type": "string", "format": "uri"},
                    },
                    "required": ["id", "name", "slug", "is_manual", "is_auto", "memes_count", "url", "api_url"],
                },
                "RelatedMeme": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "title": {"type": "string"},
                        "slug": {"type": "string"},
                        "url": {"type": "string", "format": "uri"},
                        "api_url": {"type": "string", "format": "uri"},
                        "thumb_url": {"type": "string"},
                        "duration": {"type": "number", "nullable": True},
                    },
                    "required": ["id", "title", "slug", "url", "api_url", "thumb_url", "duration"],
                },
                "Meme": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "slug": {"type": "string"},
                        "title": {"type": "string"},
                        "kind": {"type": "string", "enum": ["video", "audio"]},
                        "ext": {"type": "string"},
                        "category": {"$ref": "#/components/schemas/CategoryBrief"},
                        "tags": {"type": "array", "items": {"type": "string"}},
                        "auto_tags": {"type": "array", "items": {"type": "string"}},
                        "all_tags": {"type": "array", "items": {"type": "string"}},
                        "transcript": {"type": "string"},
                        "duration": {"type": "number", "nullable": True},
                        "width": {"type": "integer", "nullable": True},
                        "height": {"type": "integer", "nullable": True},
                        "orientation": {"type": "string"},
                        "size": {"type": "integer"},
                        "views_count": {"type": "integer"},
                        "downloads_count": {"type": "integer"},
                        "rating": {
                            "type": "object",
                            "properties": {
                                "average": {"type": "number"},
                                "count": {"type": "integer"},
                            },
                            "required": ["average", "count"],
                        },
                        "added_at": {"type": "string"},
                        "has_audio_track": {"type": "boolean"},
                        "url": {"type": "string", "format": "uri"},
                        "api_url": {"type": "string", "format": "uri"},
                        "media_url": {"type": "string", "format": "uri"},
                        "download_url": {"type": "string", "format": "uri"},
                        "thumb_url": {"type": "string"},
                    },
                    "required": [
                        "id", "slug", "title", "kind", "ext", "category",
                        "tags", "auto_tags", "all_tags", "transcript",
                        "duration", "width", "height", "orientation", "size",
                        "views_count", "downloads_count", "rating",
                        "added_at", "has_audio_track",
                        "url", "api_url", "media_url", "download_url", "thumb_url",
                    ],
                },
                "MemeDetail": {
                    "allOf": [
                        {"$ref": "#/components/schemas/Meme"},
                        {
                            "type": "object",
                            "properties": {
                                "related": {
                                    "type": "array",
                                    "items": {"$ref": "#/components/schemas/RelatedMeme"},
                                }
                            },
                            "required": ["related"],
                        },
                    ]
                },
                "MemeListResponse": {
                    "type": "object",
                    "properties": {
                        "count": {"type": "integer"},
                        "total_library": {"type": "integer"},
                        "page": {"type": "integer"},
                        "page_size": {"type": "integer"},
                        "total_pages": {"type": "integer"},
                        "has_next": {"type": "boolean"},
                        "next_url": {"type": "string", "nullable": True},
                        "prev_url": {"type": "string", "nullable": True},
                        "layout_fixed": {"type": "boolean"},
                        "items": {"type": "array", "items": {"$ref": "#/components/schemas/Meme"}},
                    },
                    "required": [
                        "count", "total_library", "page", "page_size",
                        "total_pages", "has_next", "next_url", "prev_url",
                        "layout_fixed", "items",
                    ],
                },
                "CategoryListResponse": {
                    "type": "object",
                    "properties": {
                        "count": {"type": "integer"},
                        "items": {"type": "array", "items": {"$ref": "#/components/schemas/Category"}},
                    },
                    "required": ["count", "items"],
                },
                "TagListResponse": {
                    "type": "object",
                    "properties": {
                        "count": {"type": "integer"},
                        "type": {"type": "string"},
                        "items": {"type": "array", "items": {"$ref": "#/components/schemas/TagItem"}},
                    },
                    "required": ["count", "type", "items"],
                },
                "StatsResponse": {
                    "type": "object",
                    "properties": {
                        "total_memes": {"type": "integer"},
                        "videos_count": {"type": "integer"},
                        "audio_count": {"type": "integer"},
                        "categories_count": {"type": "integer"},
                        "tags_count": {"type": "integer"},
                        "with_transcript_count": {"type": "integer"},
                        "total_views": {"type": "integer"},
                        "total_downloads": {"type": "integer"},
                        "total_ratings": {"type": "integer"},
                        "latest_added_at": {"type": "string"},
                        "api_docs_url": {"type": "string", "format": "uri"},
                        "openapi_url": {"type": "string", "format": "uri"},
                    },
                    "required": [
                        "total_memes", "videos_count", "audio_count",
                        "categories_count", "tags_count", "with_transcript_count",
                        "total_views", "total_downloads", "total_ratings",
                        "latest_added_at", "api_docs_url", "openapi_url",
                    ],
                },
                "ErrorResponse": {
                    "type": "object",
                    "properties": {
                        "error": {"type": "string"},
                    },
                    "required": ["error"],
                },
            }
        },
    }
    return _json(spec)


@public_readonly_api
def api_v1_memes_list_view(request):
    sort_key = (request.GET.get("sort") or "cat").strip().lower()
    try:
        page_num = max(1, int(request.GET.get("page") or 1))
    except ValueError:
        page_num = 1
    try:
        page_size = int(request.GET.get("page_size") or DEFAULT_API_PAGE_SIZE)
    except ValueError:
        page_size = DEFAULT_API_PAGE_SIZE
    page_size = max(1, min(MAX_API_PAGE_SIZE, page_size))

    total_library = Meme.objects.filter(status=Meme.Status.APPROVED).count()
    qs, layout_fixed = _filter_approved_memes(request)
    qs = _apply_sort(qs, sort_key).select_related("folder").prefetch_related("meme_tags__tag")

    paginator = Paginator(qs, page_size)
    page_obj = paginator.get_page(page_num)
    items = [serialize_public_meme(m, request) for m in page_obj.object_list]

    next_url = _build_page_url(request, page_obj.next_page_number(), page_size) if page_obj.has_next() else None
    prev_url = _build_page_url(request, page_obj.previous_page_number(), page_size) if page_obj.has_previous() else None

    return _json({
        "count": paginator.count,
        "total_library": total_library,
        "page": page_obj.number,
        "page_size": page_size,
        "total_pages": paginator.num_pages,
        "has_next": page_obj.has_next(),
        "next_url": next_url,
        "prev_url": prev_url,
        "layout_fixed": layout_fixed,
        "items": items,
    })


@public_readonly_api
def api_v1_meme_random_view(request):
    qs, _ = _filter_approved_memes(request)
    meme = qs.select_related("folder").prefetch_related("meme_tags__tag").order_by("?").first()
    if not meme:
        return _json({"error": "No matching memes found"}, status=404)
    return _json(serialize_public_meme(meme, request))


@public_readonly_api
def api_v1_meme_detail_view(request, meme_id: int):
    meme = (
        Meme.objects.filter(pk=meme_id, status=Meme.Status.APPROVED)
        .select_related("folder")
        .prefetch_related("meme_tags__tag")
        .first()
    )
    if not meme:
        return _json({"error": "Meme not found"}, status=404)

    data = serialize_public_meme(meme, request)
    related_objs = get_related_memes(meme, limit=6)
    data["related"] = [
        {
            "id": rel.id,
            "title": rel.title,
            "slug": rel.slug or slugify_ru(rel.title, fallback="meme", max_length=180),
            "url": request.build_absolute_uri(rel.get_absolute_url()),
            "api_url": request.build_absolute_uri(reverse("api_v1_meme_detail", args=[rel.id])),
            "thumb_url": request.build_absolute_uri(reverse("catalog_thumb", args=[rel.id])) if rel.thumb else "",
            "duration": rel.duration,
        }
        for rel in related_objs
    ]
    return _json(data)


@public_readonly_api
def api_v1_categories_view(request):
    memes_api_path = reverse("api_v1_memes")
    folders = (
        Folder.objects.annotate(
            approved_count=Count("memes", filter=Q(memes__status=Meme.Status.APPROVED), distinct=True)
        )
        .order_by("sort_order", "name")
    )
    items = [
        {
            "id": f.id,
            "name": f.name,
            "slug": f.slug,
            "label": f.label,
            "sort_order": f.sort_order,
            "memes_count": f.approved_count,
            "url": request.build_absolute_uri(f"/?folder={quote(f.name)}"),
            "api_url": request.build_absolute_uri(f"{memes_api_path}?category={quote(f.slug)}"),
        }
        for f in folders
    ]
    return _json({"count": len(items), "items": items})


@public_readonly_api
def api_v1_tags_view(request):
    tag_type = (request.GET.get("type") or "").strip().lower()
    if tag_type not in ("manual", "auto"):
        tag_type = ""

    memes_api_path = reverse("api_v1_memes")
    qs = Tag.objects.annotate(
        approved_total=Count(
            "meme_tags__meme_id",
            filter=Q(meme_tags__meme__status=Meme.Status.APPROVED),
            distinct=True,
        ),
        approved_manual=Count(
            "meme_tags__meme_id",
            filter=Q(meme_tags__meme__status=Meme.Status.APPROVED, meme_tags__is_manual=True),
            distinct=True,
        ),
        approved_auto=Count(
            "meme_tags__meme_id",
            filter=Q(meme_tags__meme__status=Meme.Status.APPROVED, meme_tags__is_auto=True),
            distinct=True,
        ),
    )

    if tag_type == "manual":
        qs = qs.filter(approved_manual__gt=0).order_by("-approved_manual", "name")
    elif tag_type == "auto":
        qs = qs.filter(approved_auto__gt=0).order_by("-approved_auto", "name")
    else:
        qs = qs.filter(approved_total__gt=0).order_by("-approved_total", "name")

    items = []
    for tag in qs:
        count_val = (
            tag.approved_manual
            if tag_type == "manual"
            else tag.approved_auto
            if tag_type == "auto"
            else tag.approved_total
        )
        items.append({
            "id": tag.id,
            "name": tag.name,
            "slug": tag.slug,
            "is_manual": tag.approved_manual > 0,
            "is_auto": tag.approved_auto > 0,
            "memes_count": count_val,
            "url": request.build_absolute_uri(f"/?tag={quote(tag.name)}"),
            "api_url": request.build_absolute_uri(f"{memes_api_path}?tag={quote(tag.name)}"),
        })

    return _json({
        "count": len(items),
        "type": tag_type or "all",
        "items": items,
    })


@public_readonly_api
def api_v1_stats_view(request):
    approved = Meme.objects.filter(status=Meme.Status.APPROVED)
    agg = approved.aggregate(
        latest=Max("added_at"),
        total_views=Sum("views_count"),
        total_downloads=Sum("downloads_count"),
        total_ratings=Sum("rating_count"),
    )
    latest = agg["latest"]
    tags_count = (
        MemeTag.objects.filter(meme__status=Meme.Status.APPROVED)
        .values("tag_id")
        .distinct()
        .count()
    )
    return _json({
        "total_memes": approved.count(),
        "videos_count": approved.filter(kind=Meme.Kind.VIDEO).count(),
        "audio_count": approved.filter(kind=Meme.Kind.AUDIO).count(),
        "categories_count": Folder.objects.count(),
        "tags_count": tags_count,
        "with_transcript_count": approved.exclude(transcript="").count(),
        "total_views": int(agg["total_views"] or 0),
        "total_downloads": int(agg["total_downloads"] or 0),
        "total_ratings": int(agg["total_ratings"] or 0),
        "latest_added_at": latest.isoformat() if latest else "",
        "api_docs_url": request.build_absolute_uri(reverse("api_v1_index")),
        "openapi_url": request.build_absolute_uri(reverse("api_v1_openapi")),
    })
