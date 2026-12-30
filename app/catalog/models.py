import re
from datetime import date

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Avg, Count
from django.urls import reverse
from django.utils.text import slugify

_RU_TRANS = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
})

_EN_LAYOUT = "qwertyuiop[]asdfghjkl;'zxcvbnm,.`"
_RU_LAYOUT = "йцукенгшщзхъфывапролджэячсмитьбюё"

DEFAULT_TAG_GROUPS = [
    {
        "slug": "mood",
        "name": "Настроение",
        "description": "Эмоции и подача мема",
        "color": "#ffb020",
        "sort_order": 10,
        "is_system": False,
        "show_in_sidebar": True,
    },
    {
        "slug": "situation",
        "name": "Ситуация",
        "description": "Роль мема в монтаже и сценарии",
        "color": "#6d9eff",
        "sort_order": 20,
        "is_system": False,
        "show_in_sidebar": True,
    },
    {
        "slug": "source",
        "name": "Источник",
        "description": "Откуда взят ролик",
        "color": "#a78bfa",
        "sort_order": 30,
        "is_system": False,
        "show_in_sidebar": True,
    },
    {
        "slug": "topic",
        "name": "Темы",
        "description": "Свободные теги, персонажи и ключевые слова",
        "color": "#4cd18a",
        "sort_order": 40,
        "is_system": False,
        "show_in_sidebar": True,
    },
    {
        "slug": "tech",
        "name": "Формат и служебные",
        "description": "Автоматические и технические метки",
        "color": "#8d8f99",
        "sort_order": 90,
        "is_system": True,
        "show_in_sidebar": True,
    },
]

UNSORTED_TAG_NAME = "не разобрано"


def slugify_ru(value: str, fallback: str = "item", max_length: int = 140) -> str:
    trans = (value or "").lower().translate(_RU_TRANS)
    slug = slugify(trans)[:max_length].strip("-")
    return slug or fallback


def normalize_search_text(value: str) -> str:
    s = (value or "").lower().replace("ё", "е")
    s = re.sub(r"[^\w\s]+", " ", s, flags=re.U)
    return re.sub(r"\s+", " ", s).strip()


def fix_keyboard_layout(value: str) -> str:
    """Конвертирует раскладку клавиатуры: EN -> RU или RU -> EN в зависимости от преобладающих букв."""
    raw = (value or "").lower()
    has_en = bool(re.search(r"[a-z]", raw))
    has_ru = bool(re.search(r"[а-яё]", raw))
    if has_ru and not has_en:
        src, dst = _RU_LAYOUT, _EN_LAYOUT
    else:
        src, dst = _EN_LAYOUT, _RU_LAYOUT
    out = []
    for ch in raw:
        idx = src.find(ch)
        out.append(dst[idx] if idx >= 0 else ch)
    return "".join(out)


class TagGroup(models.Model):
    name = models.CharField("Название группы", max_length=100, unique=True)
    slug = models.SlugField(
        "URL-слаг",
        max_length=120,
        unique=True,
        blank=True,
        help_text="Заполнится автоматически из названия, если оставить пустым.",
    )
    description = models.CharField("Описание", max_length=255, default="", blank=True)
    color = models.CharField(
        "Цвет (hex)",
        max_length=16,
        default="",
        blank=True,
        help_text="Например: #ffb020",
    )
    sort_order = models.IntegerField("Порядок сортировки", default=0, db_index=True)
    is_system = models.BooleanField(
        "Служебная группа",
        default=False,
        help_text="Группа для автоматических тегов (мат, гринскрин, длинный и т.п.).",
    )
    show_in_sidebar = models.BooleanField("Показывать в сайдбаре", default=True)
    created_at = models.DateTimeField("Создана", auto_now_add=True)
    updated_at = models.DateTimeField("Обновлена", auto_now=True)

    class Meta:
        ordering = ["is_system", "sort_order", "name", "id"]
        verbose_name = "Группа тегов"
        verbose_name_plural = "Группы тегов"

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs):
        self.name = (self.name or "").strip()
        color = (self.color or "").strip()
        if color and not re.fullmatch(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})", color):
            color = ""
        self.color = color
        if not self.slug:
            base = slugify_ru(self.name, fallback="group", max_length=110)
            slug = base
            idx = 2
            while TagGroup.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug = f"{base}-{idx}"
                idx += 1
            self.slug = slug
        super().save(*args, **kwargs)

    @classmethod
    def ensure_defaults(cls) -> dict[str, "TagGroup"]:
        groups: dict[str, TagGroup] = {}
        for item in DEFAULT_TAG_GROUPS:
            obj = cls.objects.filter(slug=item["slug"]).first()
            if not obj:
                obj = cls.objects.filter(name=item["name"]).first()
            if not obj:
                obj = cls.objects.create(**item)
            groups[item["slug"]] = obj
        return groups

    @classmethod
    def get_default_manual_group(cls) -> "TagGroup":
        obj = cls.objects.filter(slug="topic").first()
        if obj:
            return obj
        obj = cls.objects.filter(is_system=False).order_by("sort_order", "id").first()
        if obj:
            return obj
        return cls.ensure_defaults()["topic"]

    @classmethod
    def get_default_system_group(cls) -> "TagGroup":
        obj = cls.objects.filter(slug="tech").first()
        if obj:
            return obj
        obj = cls.objects.filter(is_system=True).order_by("sort_order", "id").first()
        if obj:
            return obj
        return cls.ensure_defaults()["tech"]


class Tag(models.Model):
    name = models.CharField("Тег", max_length=80, unique=True)
    slug = models.SlugField("URL-слаг", max_length=100, unique=True, blank=True)
    group = models.ForeignKey(
        TagGroup,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tags",
        verbose_name="Группа",
    )
    created_at = models.DateTimeField("Создан", auto_now_add=True)
    updated_at = models.DateTimeField("Обновлен", auto_now=True)

    class Meta:
        ordering = ["group__is_system", "group__sort_order", "name"]
        verbose_name = "Тег"
        verbose_name_plural = "Теги"

    def __str__(self) -> str:
        return self.name

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        instance._initial_name = values[field_names.index("name")] if "name" in field_names else None
        return instance

    def save(self, *args, **kwargs):
        self.name = (self.name or "").strip().lower()
        orig_name = getattr(self, "_initial_name", None)
        name_changed = bool(self.pk and orig_name is not None and orig_name != self.name)
        if not self.slug or name_changed:
            base = slugify_ru(self.name, fallback="tag", max_length=95)
            slug = base
            idx = 2
            while Tag.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug = f"{base}-{idx}"
                idx += 1
            self.slug = slug
        super().save(*args, **kwargs)
        self._initial_name = self.name

        if name_changed:
            for meme in self.memes.all():
                meme.rebuild_search_text(save=True)

    @classmethod
    def get_or_create_clean(cls, name: str, *, group: TagGroup | None = None, is_auto: bool = False) -> "Tag":
        clean = (name or "").strip().lower()
        tag = cls.objects.select_related("group").filter(name=clean).first()
        if tag:
            if tag.group_id is None:
                target_group = group or (
                    TagGroup.get_default_system_group() if is_auto else TagGroup.get_default_manual_group()
                )
                tag.group = target_group
                tag.save(update_fields=["group", "updated_at"])
            return tag
        target_group = group or (
            TagGroup.get_default_system_group() if is_auto else TagGroup.get_default_manual_group()
        )
        return cls.objects.create(name=clean, group=target_group)


class Meme(models.Model):
    class Kind(models.TextChoices):
        VIDEO = "video", "Видео"
        AUDIO = "audio", "Аудио"

    class Orientation(models.TextChoices):
        UNKNOWN = "", "Не определена"
        HORIZONTAL = "h", "Горизонтальный"
        VERTICAL = "v", "Вертикальный"
        SQUARE = "sq", "Квадратный"

    class Status(models.TextChoices):
        APPROVED = "approved", "Одобрен"
        PENDING = "pending", "На модерации"
        REJECTED = "rejected", "Отклонен"

    rel_path = models.CharField("Относительный путь", max_length=500, unique=True)
    is_in_uploads = models.BooleanField("В карантине загрузок", default=False, db_index=True)
    title = models.CharField("Название", max_length=255, db_index=True)
    slug = models.SlugField("URL-слаг", max_length=180, blank=True, db_index=True)
    kind = models.CharField("Тип", max_length=16, choices=Kind.choices, default=Kind.VIDEO, db_index=True)
    ext = models.CharField("Расширение", max_length=16, default="")
    size = models.BigIntegerField("Размер (байт)", default=0, db_index=True)
    mtime = models.BigIntegerField("Время изменения файла", default=0)

    duration = models.FloatField("Длительность (сек)", null=True, blank=True, db_index=True)
    width = models.IntegerField("Ширина", null=True, blank=True)
    height = models.IntegerField("Высота", null=True, blank=True)
    orientation = models.CharField(
        "Ориентация",
        max_length=4,
        choices=Orientation.choices,
        default=Orientation.UNKNOWN,
        blank=True,
        db_index=True,
    )
    thumb = models.CharField("Файл превью", max_length=120, default="", blank=True)
    dhash = models.CharField("dHash превью", max_length=16, default="", blank=True, db_index=True)
    audio_rel_path = models.CharField("Парная аудиодорожка", max_length=500, default="", blank=True)

    transcript = models.TextField("Текст речи (Whisper)", default="", blank=True)
    transcript_checked = models.BooleanField("Речь проверялась", default=False)
    search_text = models.TextField("Индекс поиска", default="", blank=True)

    # Служебное поле: видно ТОЛЬКО администраторам
    source_url = models.CharField("Ссылка-источник (админ)", max_length=1000, default="", blank=True)

    # Авторство и премодерация
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="uploaded_memes",
        verbose_name="Загрузил пользователь",
    )
    status = models.CharField(
        "Статус модерации",
        max_length=16,
        choices=Status.choices,
        default=Status.APPROVED,
        db_index=True,
    )
    moderation_note = models.TextField("Комментарий модерации", default="", blank=True)
    moderated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="moderated_memes",
        verbose_name="Проверил админ",
    )
    moderated_at = models.DateTimeField("Дата модерации", null=True, blank=True)

    added_at = models.DateField("Дата добавления", default=date.today, db_index=True)
    views_count = models.PositiveIntegerField("Просмотры", default=0, db_index=True)
    downloads_count = models.PositiveIntegerField("Скачивания", default=0, db_index=True)
    rating_avg = models.FloatField("Средний рейтинг", default=0.0, db_index=True)
    rating_count = models.PositiveIntegerField("Количество оценок", default=0, db_index=True)
    created_at = models.DateTimeField("Создан в БД", auto_now_add=True)
    updated_at = models.DateTimeField("Обновлен в БД", auto_now=True)

    tags = models.ManyToManyField(Tag, through="MemeTag", related_name="memes", blank=True, verbose_name="Теги")

    class Meta:
        ordering = ["-added_at", "-id"]
        verbose_name = "Мем"
        verbose_name_plural = "Мемы"
        indexes = [
            models.Index(fields=["status", "added_at"]),
            models.Index(fields=["status", "duration"]),
            models.Index(fields=["status", "views_count"]),
            models.Index(fields=["status", "rating_avg"]),
            models.Index(fields=["uploaded_by", "status"]),
        ]

    def __str__(self) -> str:
        return self.title

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        if "title" in field_names:
            instance._initial_title = values[field_names.index("title")]
        else:
            instance._initial_title = None
        return instance

    def save(self, *args, **kwargs):
        update_fields = kwargs.get("update_fields")
        if update_fields is None:
            orig_title = getattr(self, "_initial_title", None)
            if not self.slug or (orig_title is not None and self.title != orig_title):
                self.slug = slugify_ru(self.title, fallback="meme", max_length=180)
        else:
            uf = set(update_fields)
            if "title" in uf and "slug" not in uf:
                self.slug = slugify_ru(self.title, fallback="meme", max_length=180)
                uf.add("slug")
                kwargs["update_fields"] = list(uf)
            elif "slug" in uf and not self.slug:
                self.slug = slugify_ru(self.title, fallback="meme", max_length=180)
        super().save(*args, **kwargs)
        self._initial_title = self.title

    def get_absolute_url(self) -> str:
        return reverse(
            "catalog_meme_detail",
            kwargs={
                "meme_id": self.id,
                "slug": self.slug or slugify_ru(self.title, fallback="meme", max_length=180),
            },
        )

    def recompute_rating(self, save: bool = True) -> tuple[float, int]:
        agg = MemeRating.objects.filter(meme=self).aggregate(avg=Avg("score"), cnt=Count("id"))
        avg_val = round(float(agg["avg"] or 0.0), 1)
        cnt_val = int(agg["cnt"] or 0)
        self.rating_avg = avg_val
        self.rating_count = cnt_val
        if save and self.pk:
            Meme.objects.filter(pk=self.pk).update(rating_avg=avg_val, rating_count=cnt_val)
        return avg_val, cnt_val

    def get_manual_tag_names(self) -> list[str]:
        return list(
            MemeTag.objects.filter(meme=self, is_manual=True)
            .select_related("tag")
            .order_by("tag__name")
            .values_list("tag__name", flat=True)
        )

    def get_auto_tag_names(self) -> list[str]:
        return list(
            MemeTag.objects.filter(meme=self, is_auto=True)
            .select_related("tag")
            .order_by("tag__name")
            .values_list("tag__name", flat=True)
        )

    def rebuild_search_text(self, all_tag_names: list[str] | None = None, save: bool = True) -> str:
        if all_tag_names is None:
            all_tag_names = list(self.tags.values_list("name", flat=True))
        parts = [
            self.title,
            " ".join(all_tag_names),
            self.transcript or "",
        ]
        self.search_text = normalize_search_text(" ".join(parts))
        if save and self.pk:
            Meme.objects.filter(pk=self.pk).update(search_text=self.search_text)
        return self.search_text

    def sync_tags(
        self,
        manual_tags: list[str] | None = None,
        auto_tags: list[str] | None = None,
        new_manual_group: TagGroup | None = None,
    ):
        """Синхронизирует ручные и/или авто-теги в MemeTag и обновляет search_text."""
        existing = {mt.tag.name: mt for mt in MemeTag.objects.filter(meme=self).select_related("tag")}
        current_manual = {name for name, mt in existing.items() if mt.is_manual}
        current_auto = {name for name, mt in existing.items() if mt.is_auto}

        target_manual = (
            {t.strip().lower() for t in manual_tags if t.strip()}
            if manual_tags is not None
            else current_manual
        )
        target_auto = (
            {t.strip().lower() for t in auto_tags if t.strip()}
            if auto_tags is not None
            else set(current_auto)
        )
        # Авто-тег "не разобрано" синхронизируется с наличием ручных тегов
        if target_manual:
            target_auto.discard(UNSORTED_TAG_NAME)
        else:
            target_auto.add(UNSORTED_TAG_NAME)

        all_names = target_manual | target_auto

        # Удаляем ставшие ненужными связи
        to_delete = [mt.pk for name, mt in existing.items() if name not in all_names]
        if to_delete:
            MemeTag.objects.filter(pk__in=to_delete).delete()

        # Обновляем или создаем нужные
        for name in sorted(all_names):
            want_m = name in target_manual
            want_a = name in target_auto
            if name in existing:
                mt = existing[name]
                if mt.is_manual != want_m or mt.is_auto != want_a:
                    mt.is_manual = want_m
                    mt.is_auto = want_a
                    mt.save(update_fields=["is_manual", "is_auto"])
            else:
                tag = Tag.get_or_create_clean(
                    name,
                    group=new_manual_group if want_m else None,
                    is_auto=(want_a and not want_m),
                )
                MemeTag.objects.create(meme=self, tag=tag, is_manual=want_m, is_auto=want_a)

        self.rebuild_search_text(all_tag_names=sorted(all_names), save=True)


class MemeTag(models.Model):
    meme = models.ForeignKey(Meme, on_delete=models.CASCADE, related_name="meme_tags")
    tag = models.ForeignKey(Tag, on_delete=models.CASCADE, related_name="meme_tags")
    is_manual = models.BooleanField("Ручной", default=False)
    is_auto = models.BooleanField("Автоматический", default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["meme", "tag"], name="uniq_meme_tag"),
        ]
        indexes = [
            models.Index(fields=["tag", "is_manual", "is_auto"]),
        ]
        verbose_name = "Связь мем-тег"
        verbose_name_plural = "Связи мем-тег"


class MemeRating(models.Model):
    meme = models.ForeignKey(Meme, on_delete=models.CASCADE, related_name="ratings", verbose_name="Мем")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="meme_ratings",
        verbose_name="Пользователь",
    )
    score = models.PositiveSmallIntegerField(
        "Оценка (1-5)",
        validators=[MinValueValidator(1), MaxValueValidator(5)],
    )
    created_at = models.DateTimeField("Создана", auto_now_add=True)
    updated_at = models.DateTimeField("Обновлена", auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["meme", "user"], name="uniq_meme_user_rating"),
        ]
        indexes = [
            models.Index(fields=["meme", "score"]),
        ]
        verbose_name = "Оценка мема"
        verbose_name_plural = "Оценки мемов"

    def __str__(self) -> str:
        return f"{self.meme.title} - {self.user.username}: {self.score}/5"


class IgnoredDupePair(models.Model):
    meme_a = models.ForeignKey(Meme, on_delete=models.CASCADE, related_name="ignored_dupe_a")
    meme_b = models.ForeignKey(Meme, on_delete=models.CASCADE, related_name="ignored_dupe_b")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ignored_dupes",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["meme_a", "meme_b"], name="uniq_ignored_dupe_pair"),
        ]
        verbose_name = "Игнорируемая пара дубликатов"
        verbose_name_plural = "Игнорируемые пары дубликатов"

    @classmethod
    def add_pair(cls, meme_a_id: int, meme_b_id: int, user=None):
        lo, hi = sorted((int(meme_a_id), int(meme_b_id)))
        if lo == hi:
            raise ValueError("Нельзя игнорировать дубликат файла с самим собой")
        obj, _ = cls.objects.get_or_create(
            meme_a_id=lo,
            meme_b_id=hi,
            defaults={"created_by": user if (user and user.is_authenticated) else None},
        )
        return obj


class BackgroundTask(models.Model):
    class TaskType(models.TextChoices):
        SCAN = "scan", "Сканирование каталога"
        DOWNLOAD_URL = "download_url", "Скачивание по ссылке"
        TRANSCRIBE = "transcribe", "Распознавание речи"
        PROCESS_UPLOAD = "process_upload", "Обработка загрузки пользователя"

    class Status(models.TextChoices):
        QUEUED = "queued", "В очереди"
        RUNNING = "running", "Выполняется"
        DONE = "done", "Готово"
        FAILED = "failed", "Ошибка"
        CANCELLED = "cancelled", "Отменена"

    task_type = models.CharField("Тип задачи", max_length=32, choices=TaskType.choices, db_index=True)
    status = models.CharField("Статус", max_length=16, choices=Status.choices, default=Status.QUEUED, db_index=True)
    phase = models.CharField("Этап", max_length=160, default="", blank=True)
    progress_done = models.IntegerField("Выполнено", default=0)
    progress_total = models.IntegerField("Всего", default=0)
    percent = models.IntegerField("Процент", default=0)
    current_item = models.CharField("Текущий файл", max_length=255, default="", blank=True)

    payload = models.JSONField("Параметры", default=dict, blank=True)
    result = models.JSONField("Результат", default=dict, blank=True)
    logs = models.TextField("Лог выполнения", default="", blank=True)
    error = models.TextField("Ошибка", default="", blank=True)

    timeout_seconds = models.IntegerField("Таймаут (сек)", default=600)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="background_tasks",
        verbose_name="Инициатор",
    )
    created_at = models.DateTimeField("Создана", auto_now_add=True, db_index=True)
    started_at = models.DateTimeField("Запущена", null=True, blank=True)
    finished_at = models.DateTimeField("Завершена", null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Фоновая задача"
        verbose_name_plural = "Фоновые задачи"
        indexes = [
            models.Index(fields=["status", "created_at"]),
            models.Index(fields=["task_type", "status"]),
        ]

    def __str__(self) -> str:
        return f"#{self.pk} [{self.get_task_type_display()}] {self.get_status_display()}"

    def append_log(self, line: str, max_lines: int = 120):
        clean = (line or "").strip()
        if not clean:
            return
        lines = self.logs.splitlines() if self.logs else []
        if (
            clean.startswith("[download]")
            and "%" in clean
            and lines
            and lines[-1].startswith("[download]")
            and "%" in lines[-1]
        ):
            lines[-1] = clean
        else:
            lines.append(clean)
            if len(lines) > max_lines:
                lines = lines[-max_lines:]
        self.logs = "\n".join(lines)
        BackgroundTask.objects.filter(pk=self.pk).update(logs=self.logs)

    def update_progress(self, phase: str = "", done: int | None = None, total: int | None = None,
                        percent: int | None = None, current: str | None = None):
        updates = {}
        if phase:
            self.phase = phase[:160]
            updates["phase"] = self.phase
        if done is not None:
            self.progress_done = done
            updates["progress_done"] = done
        if total is not None:
            self.progress_total = total
            updates["progress_total"] = total
        if percent is not None:
            self.percent = max(0, min(100, int(percent)))
            updates["percent"] = self.percent
        elif self.progress_total > 0:
            self.percent = max(0, min(100, int(self.progress_done / self.progress_total * 100)))
            updates["percent"] = self.percent
        if current is not None:
            self.current_item = current[:255]
            updates["current_item"] = self.current_item
        if updates:
            BackgroundTask.objects.filter(pk=self.pk).update(**updates)


class Collection(models.Model):
    class Mode(models.TextChoices):
        MANUAL = "manual", "Ручная"
        SMART = "smart", "Умная (по правилам)"
        HYBRID = "hybrid", "Гибридная (правила + закреп/исключение)"

    class Visibility(models.TextChoices):
        PUBLIC = "public", "Публичная"
        UNLISTED = "unlisted", "По ссылке"
        PRIVATE = "private", "Приватная"

    title = models.CharField("Название подборки", max_length=160)
    slug = models.SlugField(
        "URL-слаг",
        max_length=180,
        unique=True,
        blank=True,
        help_text="Заполнится автоматически из названия, если оставить пустым.",
    )
    mode = models.CharField(
        "Режим наполнения",
        max_length=16,
        choices=Mode.choices,
        default=Mode.MANUAL,
        db_index=True,
    )
    visibility = models.CharField(
        "Видимость",
        max_length=16,
        choices=Visibility.choices,
        default=Visibility.PRIVATE,
        db_index=True,
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="collections",
        verbose_name="Владелец",
    )
    is_editorial = models.BooleanField(
        "Редакционная подборка",
        default=False,
        db_index=True,
        help_text="Витринная / SEO-подборка от редакции сайта (доступна только администраторам).",
    )
    is_featured = models.BooleanField(
        "Показывать на главной",
        default=False,
        db_index=True,
        help_text="Выводить в витринной полоске подборок на главной странице (для публичных редакционных).",
    )
    sort_order = models.IntegerField("Порядок сортировки", default=0, db_index=True)

    rules = models.JSONField(
        "Правила выборки (JSON)",
        default=dict,
        blank=True,
        help_text=(
            'Для smart/hybrid. Ключи: q, include_tags (список), include_tags_any (список), '
            'exclude_tags (список), group, kind (video/audio), orient (h/v/sq), dur (s/m/l/xl), '
            'min_dur, max_dur, added_from (YYYY-MM-DD), added_to (YYYY-MM-DD), added_month (YYYY-MM), '
            'min_rating, min_views, sort (new/popular/downloads/rating/name/short/long), limit (1..500).'
        ),
    )

    # SEO-блок (для редакционных и тематических страниц)
    h1 = models.CharField(
        "SEO H1",
        max_length=220,
        blank=True,
        default="",
        help_text="Если пусто - используется название подборки.",
    )
    meta_title = models.CharField(
        "SEO Title",
        max_length=220,
        blank=True,
        default="",
        help_text="Если пусто - «Название - Каталог мемов».",
    )
    meta_description = models.CharField(
        "SEO Meta Description",
        max_length=320,
        blank=True,
        default="",
    )
    intro_text = models.TextField(
        "Описание / верхний SEO-текст",
        blank=True,
        default="",
        help_text="Выводится под заголовком H1 над сеткой мемов.",
    )
    bottom_text = models.TextField(
        "Нижний SEO-текст",
        blank=True,
        default="",
        help_text="Выводится под сеткой мемов (для длинных SEO-описаний).",
    )

    created_at = models.DateTimeField("Создана", auto_now_add=True)
    updated_at = models.DateTimeField("Обновлена", auto_now=True, db_index=True)

    class Meta:
        ordering = ["-is_editorial", "sort_order", "-updated_at", "id"]
        verbose_name = "Подборка"
        verbose_name_plural = "Подборки"
        indexes = [
            models.Index(fields=["visibility", "is_editorial", "sort_order"]),
            models.Index(fields=["owner", "updated_at"]),
        ]

    def __str__(self) -> str:
        return self.title

    @property
    def effective_h1(self) -> str:
        return (self.h1 or "").strip() or self.title

    @property
    def effective_meta_title(self) -> str:
        return (self.meta_title or "").strip() or f"{self.title} - Каталог мемов"

    def get_absolute_url(self) -> str:
        return reverse("catalog_collection_detail", kwargs={"slug": self.slug})

    def save(self, *args, **kwargs):
        self.title = (self.title or "").strip()
        if not self.slug:
            base = slugify_ru(self.title, fallback="collection", max_length=165)
            slug = base
            idx = 2
            while Collection.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug = f"{base}-{idx}"
                idx += 1
            self.slug = slug
        if self.rules is None:
            self.rules = {}
        super().save(*args, **kwargs)


class CollectionItem(models.Model):
    class Role(models.TextChoices):
        MANUAL = "manual", "Добавлен вручную"
        PINNED = "pinned", "Закреплен сверху (hybrid)"
        EXCLUDED = "excluded", "Исключен из правил (hybrid)"

    collection = models.ForeignKey(
        Collection,
        on_delete=models.CASCADE,
        related_name="items",
        verbose_name="Подборка",
    )
    meme = models.ForeignKey(
        Meme,
        on_delete=models.CASCADE,
        related_name="collection_items",
        verbose_name="Мем",
    )
    role = models.CharField(
        "Роль в подборке",
        max_length=16,
        choices=Role.choices,
        default=Role.MANUAL,
        db_index=True,
    )
    position = models.IntegerField("Порядок", default=0, db_index=True)
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="added_collection_items",
        verbose_name="Добавил",
    )
    created_at = models.DateTimeField("Добавлен", auto_now_add=True)

    class Meta:
        ordering = ["position", "created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["collection", "meme"], name="uniq_collection_meme"),
        ]
        indexes = [
            models.Index(fields=["collection", "role", "position"]),
        ]
        verbose_name = "Элемент подборки"
        verbose_name_plural = "Элементы подборок"

    def __str__(self) -> str:
        return f"{self.collection.title}: {self.meme.title} ({self.role})"
