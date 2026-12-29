"""Корневая маршрутизация URL проекта Каталог мемов."""
from django.contrib import admin
from django.urls import include, path

admin.site.site_header = "Каталог мемов - Админка"
admin.site.site_title = "Каталог мемов"
admin.site.index_title = "Управление каталогом, пользователями и модерацией"

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/auth/", include("accounts.urls")),
    path("", include("catalog.urls")),
]
