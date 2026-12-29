from django.urls import path

from . import views

urlpatterns = [
    path("me", views.me_view, name="auth_me"),
    path("login", views.login_view, name="auth_login"),
    path("register", views.register_view, name="auth_register"),
    path("logout", views.logout_view, name="auth_logout"),
]
