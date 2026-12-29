import re
from datetime import date

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Avg, Count
from django.urls import reverse
from django.utils.text import slugify

INBOX_FOLDER_NAME = "Новые (разобрать)"

DEFAULT_FOLDER_ORDER = {
    "Новые (разобрать)": 0,
    "Приветствия и начало": 1,
    "Концовки и прощания": 2,
    "Шок и пиздец": 3,
    "Непонимание и вопросы": 4,
    "Злость и раздражение": 5,
    "Одобрение и восторг": 6,
    "Хуйня и разочарование": 7,
    "Отказ и посыл": 8,
    "Смех и ирония": 9,
    "Грусть и фейлы": 10,
    "Экшен и движ": 11,
    "Игры и геймдев": 12,
    "Сценки и ситуации": 13,
    "Гринскрин, фоны, футажи": 14,
    "Звуки": 15,
}

_RU_TRANS = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
})

_EN_LAYOUT = "qwertyuiop[]asdfghjkl;'zxcvbnm,.`"
_RU_LAYOUT = "йцукенгшщзхъфывапролджэячсмитьбюё"


def slugify_ru(value: str, fallback: str = "item", max_length: int = 140) -> str:
    trans = (value or "").lower().translate(_RU_TRANS)
    slug = slugify(trans)[:max_length].strip("-")
    return slug or fallback


def normalize_search_text(value: str) -> str:
    s = (value or "").lower().replace("ё", "е")
    s = re.sub(r"[^\w\s]+", " ", s, flags=re.U)
    return re.sub(r"\s+", " ", s).strip()


def fix_keyboard_layout(value: str) -> str:
    out = []
    for ch in (value or "").lower():
        idx = _EN_LAYOUT.find(ch)
        out.append(_RU_LAYOUT[idx] if idx >= 0 else ch)
    return "".join(out)


def folder_label(name: str) -> str:
    return re.sub(r"^\d+\s+", "", name or "")


def parse_folder_order(name: str) -> int:
    clean = (name or "").strip()
    m = re.match(r"^(\d+)", clean)
    if m:
        return int(m.group(1))
    label = folder_label(clean)
    return DEFAULT_FOLDER_ORDER.get(label, 999)


class Folder(models.Model):
    name = models.CharField("Название папки", max_length=150, unique=True)
    slug = models.SlugField("URL-слаг", max_length=160, unique=True)
    sort_order = models.IntegerField("Порядок", default=999, db_index=True)
    is_inbox = models.BooleanField("Входящая (неразобранное)", default=False)
    created_at = models.DateTimeField("Создана", auto_now_add=True)

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name = "Папка"
        verbose_name_plural = "Папки"

    def __str__(self) -> str:
        return self.name

    @property
    def label(self) -> str:
        return folder_label(self.name)

    def save(self, *args, **kwargs):
        if self.sort_order == 999:
            self.sort_order = parse_folder_order(self.name)
        if not self.is_inbox and folder_label(self.name) == INBOX_FOLDER_NAME:
            self.is_inbox = True
        if not self.slug:
            base = slugify_ru(self.name, fallback="folder")
            slug = base
            idx = 2
            while Folder.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug = f"{base}-{idx}"
                idx += 1
            self.slug = slug
        super().save(*args, **kwargs)

    @classmethod
    def get_or_create_by_name(cls, name: str) -> "Folder":
        clean = (name or "").strip() or INBOX_FOLDER_NAME
        folder = cls.objects.filter(name=clean).first()
        if folder:
            return folder
        return cls.objects.create(
            name=clean,
            sort_order=parse_folder_order(clean),
            is_inbox=(folder_label(clean) == INBOX_FOLDER_NAME),
        )


class Tag(models.Model):
    name = models.CharField("Тег", max_length=80, unique=True)
    slug = models.SlugField("URL-слаг", max_length=100, unique=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Тег"
        verbose_name_plural = "Теги"

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs):
        self.name = (self.name or "").strip().lower()
        if not self.slug:
            base = slugify_ru(self.name, fallback="tag")
            slug = base
            idx = 2
            while Tag.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug = f"{base}-{idx}"
                idx += 1
            self.slug = slug
        super().save(*args, **kwargs)

    @classmethod
    def get_or_create_clean(cls, name: str) -> "Tag":
        clean = (name or "").strip().lower()
        tag = cls.objects.filter(name=clean).first()
        if tag:
            return tag
        return cls.objects.create(name=clean)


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
    folder = models.ForeignKey(Folder, on_delete=models.PROTECT, related_name="memes", verbose_name="Папка")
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

    # Этап 3: авторство и премодерация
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
        ordering = ["folder__sort_order", "folder__name", "title"]
        verbose_name = "Мем"
        verbose_name_plural = "Мемы"
        indexes = [
            models.Index(fields=["status", "added_at"]),
            models.Index(fields=["status", "folder"]),
            models.Index(fields=["status", "duration"]),
            models.Index(fields=["uploaded_by", "status"]),
        ]

    def __str__(self) -> str:
        return f"{self.title} ({self.folder.name})"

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
            folder_label(self.folder.name) if self.folder_id else "",
            " ".join(all_tag_names),
            self.transcript or "",
        ]
        self.search_text = normalize_search_text(" ".join(parts))
        if save and self.pk:
            Meme.objects.filter(pk=self.pk).update(search_text=self.search_text)
        return self.search_text

    def sync_tags(self, manual_tags: list[str] | None = None, auto_tags: list[str] | None = None):
        """Синхронизирует ручные и/или авто-теги в MemeTag и обновляет search_text."""
        existing = {mt.tag.name: mt for mt in MemeTag.objects.filter(meme=self).select_related("tag")}
        current_manual = {name for name, mt in existing.items() if mt.is_manual}
        current_auto = {name for name, mt in existing.items() if mt.is_auto}

        target_manual = {t.strip().lower() for t in manual_tags if t.strip()} if manual_tags is not None else current_manual
        target_auto = {t.strip().lower() for t in auto_tags if t.strip()} if auto_tags is not None else current_auto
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
                tag = Tag.get_or_create_clean(name)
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
