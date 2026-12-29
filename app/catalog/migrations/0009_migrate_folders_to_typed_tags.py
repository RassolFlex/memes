"""Заполняет базовые группы тегов и переносит смысл папок/категорий в типизированные теги."""
import re

from django.db import migrations
from django.utils.text import slugify

_RU_TRANS = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
})

DEFAULT_GROUPS = [
    ("mood", "Настроение", "Эмоции и подача мема", "#ffb020", 10, False),
    ("situation", "Ситуация", "Роль мема в монтаже и сценарии", "#6d9eff", 20, False),
    ("source", "Источник", "Откуда взят ролик", "#a78bfa", 30, False),
    ("topic", "Темы", "Свободные теги, персонажи и ключевые слова", "#4cd18a", 40, False),
    ("tech", "Формат и служебные", "Автоматические и технические метки", "#8d8f99", 90, True),
]

TAG_GROUP_MAP = {
    # Настроение
    "грусть": "mood",
    "злость": "mood",
    "издёвка": "mood",
    "ирония": "mood",
    "кринж": "mood",
    "напряжение": "mood",
    "непонимание": "mood",
    "плач/слёзы": "mood",
    "радость": "mood",
    "разочарование": "mood",
    "смех": "mood",
    "сомнение": "mood",
    "страх": "mood",
    "улыбка": "mood",
    "хуйня": "mood",
    "шок": "mood",
    "эмоция": "mood",
    # Ситуация
    "вопрос": "situation",
    "выигрыш": "situation",
    "концовка": "situation",
    "одобрение": "situation",
    "отказ": "situation",
    "переход": "situation",
    "посыл": "situation",
    "приветствие": "situation",
    "согласие": "situation",
    "сравнение": "situation",
    "сценка": "situation",
    "угроза": "situation",
    "узнал себя": "situation",
    "фейл": "situation",
    "экшен": "situation",
    # Источник
    "игры": "source",
    "мульт": "source",
    "фильм/сериал": "source",
    # Темы
    "без слов": "topic",
    "деньги": "topic",
    # Формат и служебные
    "гринскрин": "tech",
    "длинный": "tech",
    "есть аудиодорожка": "tech",
    "короткий": "tech",
    "мат": "tech",
    "не разобрано": "tech",
    "только звук": "tech",
    "фон": "tech",
    "футаж": "tech",
}

FOLDER_TO_TAGS = {
    "грусть и фейлы": [("грусть", "mood"), ("фейл", "situation")],
    "злость и раздражение": [("злость", "mood")],
    "игры и геймдев": [("игры", "source")],
    "концовки и прощания": [("концовка", "situation")],
    "непонимание и вопросы": [("вопрос", "situation"), ("непонимание", "mood")],
    "одобрение и восторг": [("одобрение", "situation"), ("радость", "mood")],
    "отказ и посыл": [("отказ", "situation"), ("посыл", "situation")],
    "приветствия и начало": [("приветствие", "situation")],
    "смех и ирония": [("смех", "mood"), ("ирония", "mood")],
    "сценки и ситуации": [("сценка", "situation")],
    "хуйня и разочарование": [("разочарование", "mood"), ("хуйня", "mood")],
    "шок и пиздец": [("шок", "mood")],
    "экшен и движ": [("экшен", "situation")],
    "гринскрин, фоны, футажи": [],
    "звуки": [],
    "новые (разобрать)": [],
}


def _slugify_ru(value: str, fallback: str = "tag", max_length: int = 95) -> str:
    trans = (value or "").lower().translate(_RU_TRANS)
    slug = slugify(trans)[:max_length].strip("-")
    return slug or fallback


def _norm_search(value: str) -> str:
    s = (value or "").lower().replace("ё", "е")
    s = re.sub(r"[^\w\s]+", " ", s, flags=re.U)
    return re.sub(r"\s+", " ", s).strip()


def migrate_folders_to_typed_tags(apps, schema_editor):
    TagGroup = apps.get_model("catalog", "TagGroup")
    Tag = apps.get_model("catalog", "Tag")
    Meme = apps.get_model("catalog", "Meme")
    MemeTag = apps.get_model("catalog", "MemeTag")

    # 1) Создаем 5 базовых групп тегов
    groups = {}
    for slug, name, desc, color, order, is_sys in DEFAULT_GROUPS:
        grp, _ = TagGroup.objects.get_or_create(
            slug=slug,
            defaults={
                "name": name,
                "description": desc,
                "color": color,
                "sort_order": order,
                "is_system": is_sys,
                "show_in_sidebar": True,
            },
        )
        groups[slug] = grp

    def get_or_create_tag(name: str, group_slug: str):
        clean = (name or "").strip().lower()
        tag = Tag.objects.filter(name=clean).first()
        if tag:
            if tag.group_id is None:
                tag.group = groups[group_slug]
                tag.save(update_fields=["group"])
            return tag
        base = _slugify_ru(clean, fallback="tag", max_length=95)
        slug = base
        idx = 2
        while Tag.objects.filter(slug=slug).exists():
            slug = f"{base}-{idx}"
            idx += 1
        return Tag.objects.create(name=clean, slug=slug, group=groups[group_slug])

    # 2) Классифицируем все существующие теги
    auto_tag_ids = set(
        MemeTag.objects.filter(is_auto=True, is_manual=False).values_list("tag_id", flat=True)
    )
    for tag in Tag.objects.all():
        target_slug = TAG_GROUP_MAP.get(tag.name)
        if not target_slug:
            target_slug = "tech" if tag.id in auto_tag_ids else "topic"
        tag.group = groups[target_slug]
        tag.save(update_fields=["group"])

    unsorted_tag = get_or_create_tag("не разобрано", "tech")

    # 3) Переносим смысл папок в ручные теги и пересобираем search_text
    for meme in Meme.objects.select_related("folder").all():
        fname_raw = (meme.folder.name or "").strip() if meme.folder_id else ""
        fname_key = re.sub(r"^\d+\s+", "", fname_raw).strip().lower()

        extra_tags = FOLDER_TO_TAGS.get(fname_key)
        if extra_tags is None and fname_key and not getattr(meme.folder, "is_inbox", False):
            # Нестандартная пользовательская папка -> переносим как тег в группу "Темы"
            extra_tags = [(fname_key, "topic")]

        for t_name, g_slug in (extra_tags or []):
            tag_obj = get_or_create_tag(t_name, g_slug)
            mt, created = MemeTag.objects.get_or_create(
                meme=meme,
                tag=tag_obj,
                defaults={"is_manual": True, "is_auto": False},
            )
            if not created and not mt.is_manual:
                mt.is_manual = True
                mt.save(update_fields=["is_manual"])

        # Синхронизируем авто-тег "не разобрано"
        has_manual = MemeTag.objects.filter(meme=meme, is_manual=True).exists()
        if has_manual:
            mt_uns = MemeTag.objects.filter(meme=meme, tag=unsorted_tag).first()
            if mt_uns:
                if mt_uns.is_manual:
                    mt_uns.is_auto = False
                    mt_uns.save(update_fields=["is_auto"])
                else:
                    mt_uns.delete()
        else:
            mt_uns, created = MemeTag.objects.get_or_create(
                meme=meme,
                tag=unsorted_tag,
                defaults={"is_manual": False, "is_auto": True},
            )
            if not created and not mt_uns.is_auto:
                mt_uns.is_auto = True
                mt_uns.save(update_fields=["is_auto"])

        # Пересобираем search_text без старого имени папки
        all_names = list(
            MemeTag.objects.filter(meme=meme).values_list("tag__name", flat=True)
        )
        meme.search_text = _norm_search(" ".join([meme.title or "", " ".join(all_names), meme.transcript or ""]))
        meme.save(update_fields=["search_text"])


class Migration(migrations.Migration):

    dependencies = [
        ("catalog", "0008_taggroup_and_typed_tags"),
    ]

    operations = [
        migrations.RunPython(migrate_folders_to_typed_tags, migrations.RunPython.noop),
    ]
