import json
import re

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.password_validation import validate_password
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.views.decorators.http import require_GET, require_POST

User = get_user_model()
USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,32}$")


class _JsonBodyTooLarge(ValueError):
    pass


def _client_ip(request) -> str:
    if getattr(settings, "TRUST_PROXY_HEADERS", False):
        xff = (request.META.get("HTTP_X_FORWARDED_FOR") or "").split(",")[0].strip()
        if xff:
            return xff
    return (request.META.get("REMOTE_ADDR") or "unknown").strip()


def _is_rate_limited(request, scope: str, *, limit: int | None = None, window_sec: int = 60) -> bool:
    if not getattr(settings, "ENABLE_RATE_LIMIT", False):
        return False
    max_req = int(limit or getattr(settings, "AUTH_RATE_LIMIT_PER_MIN", 20))
    key = f"rl:{scope}:{_client_ip(request)}"
    try:
        added = cache.add(key, 1, timeout=window_sec)
        if added:
            return False
        count = cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=window_sec)
        return False
    return count > max_req


def serialize_user(user) -> dict:
    if not user or not user.is_authenticated:
        return {
            "authenticated": False,
            "id": None,
            "username": "",
            "email": "",
            "role": "guest",
            "is_admin": False,
        }
    return {
        "authenticated": True,
        "id": user.id,
        "username": user.username,
        "email": user.email or "",
        "role": User.Role.ADMIN if user.is_admin else User.Role.USER,
        "is_admin": user.is_admin,
    }


def _parse_json(request) -> dict:
    raw = request.body or b""
    max_bytes = int(getattr(settings, "MAX_JSON_BODY_BYTES", 256 * 1024))
    if len(raw) > max_bytes:
        raise _JsonBodyTooLarge("Слишком большой размер JSON-запроса")
    try:
        parsed = json.loads(raw.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


@require_GET
def me_view(request):
    get_token(request)
    from catalog.models import Meme
    from catalog.services.media import find_ytdlp

    data = {
        "user": serialize_user(request.user),
        "local_mode": bool(settings.LOCAL_MODE),
        "max_upload_size_mb": settings.MAX_UPLOAD_SIZE_MB,
        "max_upload_duration_sec": settings.MAX_UPLOAD_DURATION_SEC,
        "has_admin_users": User.objects.filter(is_staff=True).exists(),
    }
    if request.user.is_authenticated and request.user.is_admin:
        data["ytdlp_available"] = bool(find_ytdlp())
        data["pending_moderation_count"] = Meme.objects.filter(status=Meme.Status.PENDING).count()
    return JsonResponse(data)


@require_POST
def login_view(request):
    if _is_rate_limited(request, "auth_login"):
        return JsonResponse({"error": "Слишком много попыток входа. Попробуй через минуту."}, status=429)
    try:
        body = _parse_json(request)
    except _JsonBodyTooLarge as exc:
        return JsonResponse({"error": str(exc)}, status=413)
    username = (body.get("username") or "").strip()
    password = body.get("password") or ""
    if not username or not password:
        return JsonResponse({"error": "Укажи логин и пароль"}, status=400)
    user = authenticate(request, username=username, password=password)
    if user is None:
        return JsonResponse({"error": "Неверный логин или пароль"}, status=401)
    if not user.is_active:
        return JsonResponse({"error": "Аккаунт отключен"}, status=403)
    login(request, user)
    get_token(request)
    return JsonResponse({"ok": True, "user": serialize_user(user)})


@require_POST
def register_view(request):
    if _is_rate_limited(request, "auth_register", limit=max(5, int(getattr(settings, "AUTH_RATE_LIMIT_PER_MIN", 20)) // 2)):
        return JsonResponse({"error": "Слишком много попыток регистрации. Попробуй через минуту."}, status=429)
    try:
        body = _parse_json(request)
    except _JsonBodyTooLarge as exc:
        return JsonResponse({"error": str(exc)}, status=413)
    username = (body.get("username") or "").strip()
    password = body.get("password") or ""
    email = (body.get("email") or "").strip()

    if not USERNAME_RE.match(username):
        return JsonResponse(
            {"error": "Логин должен содержать 3-32 символа: латиница, цифры, _, ., -"},
            status=400,
        )
    if email:
        if len(email) > 254:
            return JsonResponse({"error": "Email слишком длинный"}, status=400)
        try:
            validate_email(email)
        except ValidationError:
            return JsonResponse({"error": "Некорректный формат email"}, status=400)
    if User.objects.filter(username__iexact=username).exists():
        return JsonResponse({"error": "Пользователь с таким логином уже существует"}, status=400)
    if email and User.objects.filter(email__iexact=email).exists():
        return JsonResponse({"error": "Этот email уже используется"}, status=400)

    candidate = User(username=username, email=email, role=User.Role.USER)
    try:
        validate_password(password, user=candidate)
    except ValidationError as exc:
        return JsonResponse({"error": " ".join(exc.messages)}, status=400)

    user = User.objects.create_user(
        username=username,
        email=email,
        password=password,
        role=User.Role.USER,
    )
    login(request, user)
    get_token(request)
    return JsonResponse({"ok": True, "user": serialize_user(user)}, status=201)


@require_POST
def logout_view(request):
    logout(request)
    get_token(request)
    return JsonResponse({"ok": True, "user": serialize_user(None)})
