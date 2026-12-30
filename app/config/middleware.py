"""Защитный middleware: ограничение размера тела JSON API-запросов."""
from django.conf import settings
from django.http import JsonResponse


class JsonBodyLimitMiddleware:
    """
    Ограничивает размер тела POST/PUT/PATCH запросов к JSON API (MAX_JSON_BODY_BYTES),
    не мешая multipart-загрузкам медиафайлов на /api/uploads.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method in ("POST", "PUT", "PATCH") and request.path.startswith("/api/"):
            content_type = (request.META.get("CONTENT_TYPE") or "").lower()
            is_file_upload = request.path.startswith("/api/uploads") and content_type.startswith("multipart/form-data")
            if not is_file_upload:
                max_bytes = int(getattr(settings, "MAX_JSON_BODY_BYTES", 256 * 1024))
                raw_len = request.META.get("CONTENT_LENGTH")
                if raw_len not in (None, ""):
                    try:
                        cl = int(raw_len)
                    except ValueError:
                        return JsonResponse({"error": "Некорректный заголовок Content-Length"}, status=400)
                    if cl < 0:
                        return JsonResponse({"error": "Некорректный заголовок Content-Length"}, status=400)
                    if cl > max_bytes:
                        return JsonResponse({"error": "Слишком большой размер JSON-запроса"}, status=413)
        return self.get_response(request)
