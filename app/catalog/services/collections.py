"""Сервис подборок (Collection): валидация JSON-правил, выборка мемов (manual/smart/hybrid) и проверка прав."""
import calendar
import re
from datetime import date

from django.db.models import F, Q
from django.urls import reverse

from catalog.models import Collection, CollectionItem, Meme, fix_keyboard_layout, normalize_search_text

ALLOWED_SORT_KEYS = {"new", "popular", "downloads", "rating", "name", "short", "long"}
ALLOWED_DURS = {"s", "m", "l", "xl"}
ALLOWED_ORIENTS = {"h", "v", "sq"}
ALLOWED_KINDS = {Meme.Kind.VIDEO, Meme.Kind.AUDIO}
MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")
MAX_RULE_LIMIT = 500


def _is_admin(user) -> bool:
    return bool(user and user.is_authenticated and getattr(user, "is_admin", False))


def can_view_collection(user, collection: Collection) -> bool:
    if collection.visibility in (Collection.Visibility.PUBLIC, Collection.Visibility.UNLISTED):
        return True
    if _is_admin(user):
        return True
    if user and user.is_authenticated and collection.owner_id == user.id:
        return True
    return False


def can_edit_collection(user, collection: Collection) -> bool:
    if not user or not user.is_authenticated:
        return False
    if _is_admin(user):
        return True
    if collection.is_editorial:
        return False
    return collection.owner_id == user.id


def _clean_tag_list(val) -> list[str]:
    if val is None:
        return []
    if isinstance(val, str):
        raw = val.split(",")
    elif isinstance(val, list):
        raw = val
    else:
        raise ValueError("Список тегов должен быть массивом строк или строкой через запятую")
    out: list[str] = []
    for item in raw:
        clean = str(item).strip().lower()
        if clean and clean not in out:
            out.append(clean)
    return out


def _parse_iso_date(val: str, field_name: str) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    try:
        d = date.fromisoformat(s[:10])
    except ValueError as exc:
        raise ValueError(f"Поле {field_name} должно быть датой YYYY-MM-DD") from exc
    return d.isoformat()


def validate_collection_rules(raw_rules) -> dict:
    """Нормализует и проверяет JSON-правила умной/гибридной подборки."""
    if raw_rules is None or raw_rules == "":
        return {}
    if not isinstance(raw_rules, dict):
        raise ValueError("Поле rules должно быть JSON-объектом")

    cleaned: dict = {}

    q = str(raw_rules.get("q") or "").strip()
    if q:
        cleaned["q"] = q[:200]

    inc = _clean_tag_list(raw_rules.get("include_tags"))
    if inc:
        cleaned["include_tags"] = inc

    inc_any = _clean_tag_list(raw_rules.get("include_tags_any"))
    if inc_any:
        cleaned["include_tags_any"] = inc_any

    exc = _clean_tag_list(raw_rules.get("exclude_tags"))
    if exc:
        cleaned["exclude_tags"] = exc

    group = str(raw_rules.get("group") or "").strip().lower()
    if group:
        cleaned["group"] = group[:120]

    kind = str(raw_rules.get("kind") or "").strip().lower()
    if kind:
        if kind not in ALLOWED_KINDS:
            raise ValueError("Поле kind должно быть video или audio")
        cleaned["kind"] = kind

    orient = str(raw_rules.get("orient") or "").strip().lower()
    if orient:
        if orient not in ALLOWED_ORIENTS:
            raise ValueError("Поле orient должно быть h, v или sq")
        cleaned["orient"] = orient

    dur = str(raw_rules.get("dur") or "").strip().lower()
    if dur:
        if dur not in ALLOWED_DURS:
            raise ValueError("Поле dur должно быть s, m, l или xl")
        cleaned["dur"] = dur

    for num_key in ("min_dur", "max_dur", "min_rating"):
        raw_num = raw_rules.get(num_key)
        if raw_num not in (None, ""):
            try:
                val = float(str(raw_num).replace(",", "."))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Поле {num_key} должно быть числом") from exc
            if val < 0:
                raise ValueError(f"Поле {num_key} не может быть отрицательным")
            cleaned[num_key] = val

    if raw_rules.get("min_views") not in (None, ""):
        try:
            mv = int(raw_rules["min_views"])
        except (TypeError, ValueError) as exc:
            raise ValueError("Поле min_views должно быть целым числом") from exc
        if mv > 0:
            cleaned["min_views"] = mv

    added_month = str(raw_rules.get("added_month") or "").strip()
    if added_month:
        m = MONTH_RE.match(added_month)
        if not m or not (1 <= int(m.group(2)) <= 12):
            raise ValueError("Поле added_month должно быть в формате YYYY-MM (например: 2026-12)")
        cleaned["added_month"] = added_month

    added_from = _parse_iso_date(raw_rules.get("added_from"), "added_from")
    if added_from:
        cleaned["added_from"] = added_from

    added_to = _parse_iso_date(raw_rules.get("added_to"), "added_to")
    if added_to:
        cleaned["added_to"] = added_to

    sort_key = str(raw_rules.get("sort") or "").strip().lower()
    if sort_key:
        if sort_key not in ALLOWED_SORT_KEYS:
            raise ValueError(f"Недопустимое значение sort: {sort_key}")
        cleaned["sort"] = sort_key

    if raw_rules.get("limit") not in (None, ""):
        try:
            lim = int(raw_rules["limit"])
        except (TypeError, ValueError) as exc:
            raise ValueError("Поле limit должно быть целым числом") from exc
        if not (1 <= lim <= MAX_RULE_LIMIT):
            raise ValueError(f"Поле limit должно быть от 1 до {MAX_RULE_LIMIT}")
        cleaned["limit"] = lim

    return cleaned


def _apply_rules_search(qs, raw_query: str):
    q = normalize_search_text((raw_query or "")[:200])
    if not q:
        return qs
    words = [w for w in q.split(" ") if w][:12]
    cond = Q()
    for w in words:
        cond &= Q(search_text__icontains=w)
    filtered = qs.filter(cond)
    if not filtered.exists() and re.search(r"[a-zа-яё]", q):
        fixed = normalize_search_text(fix_keyboard_layout((raw_query or "")[:200]))
        fixed_words = [w for w in fixed.split(" ") if w][:12]
        if fixed_words and fixed != q:
            f_cond = Q()
            for w in fixed_words:
                f_cond &= Q(search_text__icontains=w)
            alt = qs.filter(f_cond)
            if alt.exists():
                return alt
    return filtered


def _apply_rules_sort(qs, sort_key: str):
    if sort_key == "name":
        return qs.order_by("title", "id")
    if sort_key == "short":
        return qs.order_by(F("duration").asc(nulls_last=True), "title", "id")
    if sort_key == "long":
        return qs.order_by(F("duration").desc(nulls_last=True), "title", "id")
    if sort_key == "popular":
        return qs.order_by("-views_count", "-id")
    if sort_key == "downloads":
        return qs.order_by("-downloads_count", "-id")
    if sort_key == "rating":
        return qs.order_by("-rating_avg", "-rating_count", "-id")
    return qs.order_by("-added_at", "-id")


def build_rules_queryset(rules: dict):
    """Строит QuerySet одобренных мемов по JSON-правилам подборки."""
    qs = Meme.objects.filter(status=Meme.Status.APPROVED)
    r = rules or {}

    group = (r.get("group") or "").strip().lower()
    if group:
        qs = qs.filter(Q(tags__group__slug=group) | Q(tags__group__name__iexact=group))

    include_tags = r.get("include_tags") or []
    for tok in include_tags:
        clean = str(tok).strip().lower()
        if clean:
            qs = qs.filter(Q(tags__name=clean) | Q(tags__slug=clean))

    include_any = [str(t).strip().lower() for t in (r.get("include_tags_any") or []) if str(t).strip()]
    if include_any:
        qs = qs.filter(Q(tags__name__in=include_any) | Q(tags__slug__in=include_any))

    exclude_tags = [str(t).strip().lower() for t in (r.get("exclude_tags") or []) if str(t).strip()]
    if exclude_tags:
        qs = qs.exclude(Q(tags__name__in=exclude_tags) | Q(tags__slug__in=exclude_tags))

    kind = (r.get("kind") or "").strip().lower()
    if kind in ALLOWED_KINDS:
        qs = qs.filter(kind=kind)

    orient = (r.get("orient") or "").strip().lower()
    if orient in ALLOWED_ORIENTS:
        qs = qs.filter(orientation=orient)

    dur = (r.get("dur") or "").strip().lower()
    if dur == "s":
        qs = qs.filter(duration__isnull=False, duration__lte=3.0)
    elif dur == "m":
        qs = qs.filter(duration__gt=3.0, duration__lte=10.0)
    elif dur == "l":
        qs = qs.filter(duration__gt=10.0, duration__lte=20.0)
    elif dur == "xl":
        qs = qs.filter(duration__gt=20.0)

    if r.get("min_dur") is not None:
        qs = qs.filter(duration__isnull=False, duration__gte=float(r["min_dur"]))
    if r.get("max_dur") is not None:
        qs = qs.filter(duration__isnull=False, duration__lte=float(r["max_dur"]))

    if r.get("min_rating") is not None:
        qs = qs.filter(rating_count__gt=0, rating_avg__gte=float(r["min_rating"]))
    if r.get("min_views") is not None:
        qs = qs.filter(views_count__gte=int(r["min_views"]))

    added_month = (r.get("added_month") or "").strip()
    if added_month:
        m = MONTH_RE.match(added_month)
        if m:
            year, month = int(m.group(1)), int(m.group(2))
            if 1 <= month <= 12:
                last_day = calendar.monthrange(year, month)[1]
                qs = qs.filter(added_at__gte=date(year, month, 1), added_at__lte=date(year, month, last_day))

    if r.get("added_from"):
        try:
            qs = qs.filter(added_at__gte=date.fromisoformat(str(r["added_from"])[:10]))
        except ValueError:
            pass
    if r.get("added_to"):
        try:
            qs = qs.filter(added_at__lte=date.fromisoformat(str(r["added_to"])[:10]))
        except ValueError:
            pass

    if r.get("q"):
        qs = _apply_rules_search(qs, str(r["q"]))

    if group or include_tags or include_any:
        qs = qs.distinct()

    sort_key = (r.get("sort") or "new").strip().lower()
    return _apply_rules_sort(qs, sort_key)


def resolve_collection_memes(collection: Collection, *, max_items: int | None = None) -> list[Meme]:
    """
    Возвращает упорядоченный список одобренных мемов подборки с учетом режима:
    - manual: только элементы CollectionItem (manual / pinned) в порядке position
    - smart: динамическая выборка по rules JSON
    - hybrid: сначала pinned из CollectionItem, затем выборка по rules за вычетом pinned и excluded
    """
    rule_limit = None
    raw_lim = (collection.rules or {}).get("limit")
    if raw_lim not in (None, ""):
        try:
            rule_limit = max(1, min(MAX_RULE_LIMIT, int(raw_lim)))
        except (TypeError, ValueError):
            rule_limit = None

    effective_limit = rule_limit
    if max_items is not None:
        effective_limit = min(effective_limit, max_items) if effective_limit is not None else max_items

    if collection.mode == Collection.Mode.MANUAL:
        items_qs = (
            CollectionItem.objects.filter(
                collection=collection,
                role__in=[CollectionItem.Role.MANUAL, CollectionItem.Role.PINNED],
                meme__status=Meme.Status.APPROVED,
            )
            .select_related("meme__uploaded_by", "meme__moderated_by")
            .prefetch_related("meme__meme_tags__tag__group")
            .order_by("position", "created_at", "id")
        )
        if effective_limit is not None:
            items_qs = items_qs[:effective_limit]
        return [ci.meme for ci in items_qs]

    if collection.mode == Collection.Mode.SMART:
        qs = (
            build_rules_queryset(collection.rules or {})
            .select_related("uploaded_by", "moderated_by")
            .prefetch_related("meme_tags__tag__group")
        )
        if effective_limit is not None:
            qs = qs[:effective_limit]
        return list(qs)

    # HYBRID: pinned сначала, затем rules без pinned и excluded
    pinned_items = list(
        CollectionItem.objects.filter(
            collection=collection,
            role__in=[CollectionItem.Role.PINNED, CollectionItem.Role.MANUAL],
            meme__status=Meme.Status.APPROVED,
        )
        .select_related("meme__uploaded_by", "meme__moderated_by")
        .prefetch_related("meme__meme_tags__tag__group")
        .order_by("position", "created_at", "id")
    )
    pinned_memes = [ci.meme for ci in pinned_items]
    pinned_ids = {m.id for m in pinned_memes}

    excluded_ids = set(
        CollectionItem.objects.filter(
            collection=collection,
            role=CollectionItem.Role.EXCLUDED,
        ).values_list("meme_id", flat=True)
    )
    skip_ids = pinned_ids | excluded_ids

    if effective_limit is not None and len(pinned_memes) >= effective_limit:
        return pinned_memes[:effective_limit]

    rule_qs = build_rules_queryset(collection.rules or {})
    if skip_ids:
        rule_qs = rule_qs.exclude(pk__in=skip_ids)
    rule_qs = rule_qs.select_related("uploaded_by", "moderated_by").prefetch_related("meme_tags__tag__group")

    if effective_limit is not None:
        remaining = max(0, effective_limit - len(pinned_memes))
        rule_memes = list(rule_qs[:remaining])
    else:
        rule_memes = list(rule_qs)

    return pinned_memes + rule_memes


def get_collection_summary(collection: Collection, *, request=None) -> dict:
    """Вычисляет количество мемов и обложку (превью первого видео-мема) для карточки подборки."""
    memes = resolve_collection_memes(collection)
    cover_thumb = ""
    for m in memes:
        if m.thumb:
            path = reverse("catalog_thumb", args=[m.id])
            cover_thumb = request.build_absolute_uri(path) if request else path
            break
    return {
        "memes_count": len(memes),
        "cover_thumb_url": cover_thumb,
    }
