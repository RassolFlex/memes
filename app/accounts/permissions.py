"""Декораторы проверки авторизации и ролей для JSON API."""
from functools import wraps

from django.conf import settings
from django.http import JsonResponse


def auth_required(view_func):
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({"error": "Требуется авторизация"}, status=401)
        return view_func(request, *args, **kwargs)

    return wrapper


def admin_required(view_func):
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({"error": "Требуется авторизация"}, status=401)
        if not getattr(request.user, "is_admin", False):
            return JsonResponse({"error": "Доступ разрешен только администраторам"}, status=403)
        return view_func(request, *args, **kwargs)

    return wrapper


def local_admin_required(view_func):
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not settings.LOCAL_MODE:
            return JsonResponse({"error": "Операция доступна только в локальном режиме"}, status=403)
        if not request.user.is_authenticated:
            return JsonResponse({"error": "Требуется авторизация"}, status=401)
        if not getattr(request.user, "is_admin", False):
            return JsonResponse({"error": "Доступ разрешен только администраторам"}, status=403)
        return view_func(request, *args, **kwargs)

    return wrapper
