from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    class Role(models.TextChoices):
        USER = "user", "Пользователь"
        ADMIN = "admin", "Администратор"

    role = models.CharField(
        "Роль",
        max_length=16,
        choices=Role.choices,
        default=Role.USER,
        db_index=True,
    )

    class Meta:
        verbose_name = "Пользователь"
        verbose_name_plural = "Пользователи"

    @property
    def is_admin(self) -> bool:
        return bool(
            self.is_authenticated
            and (self.is_superuser or self.is_staff or self.role == self.Role.ADMIN)
        )

    def save(self, *args, **kwargs):
        if self.is_superuser or self.is_staff:
            self.role = self.Role.ADMIN
        elif self.role == self.Role.ADMIN:
            self.is_staff = True
        super().save(*args, **kwargs)
