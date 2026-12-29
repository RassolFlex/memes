"""Data-миграция: убирает числовые префиксы (00 .. 15 ) из имен папок, слагов и rel_path мемов."""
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

_NUM_PREFIX_RE = re.compile(r"^(\d+)\s+")


def _slugify_ru(value: str, fallback: str = "folder") -> str:
    slug = slugify((value or "").lower().translate(_RU_TRANS))
    return slug[:140] or fallback


def _strip_rel_prefix(rel_path: str) -> str:
    if not rel_path or "/" not in rel_path:
        return rel_path
    first, rest = rel_path.split("/", 1)
    clean_first = _NUM_PREFIX_RE.sub("", first).strip()
    return f"{clean_first}/{rest}" if clean_first else rel_path


def strip_folder_prefixes(apps, schema_editor):
    Folder = apps.get_model("catalog", "Folder")
    Meme = apps.get_model("catalog", "Meme")

    used_slugs = set(Folder.objects.values_list("slug", flat=True))
    for folder in Folder.objects.all().order_by("sort_order", "id"):
        m = _NUM_PREFIX_RE.match(folder.name or "")
        if not m:
            continue
        old_num = int(m.group(1))
        new_name = _NUM_PREFIX_RE.sub("", folder.name).strip()
        if not new_name:
            continue
        if Folder.objects.filter(name=new_name).exclude(pk=folder.pk).exists():
            continue

        used_slugs.discard(folder.slug)
        base_slug = _slugify_ru(new_name, fallback="folder")
        new_slug = base_slug
        idx = 2
        while new_slug in used_slugs:
            new_slug = f"{base_slug}-{idx}"
            idx += 1
        used_slugs.add(new_slug)

        folder.name = new_name
        folder.slug = new_slug
        if folder.sort_order == 999:
            folder.sort_order = old_num
        folder.is_inbox = (new_name == "Новые (разобрать)")
        folder.save(update_fields=["name", "slug", "sort_order", "is_inbox"])

    for meme in Meme.objects.filter(is_in_uploads=False).order_by("id"):
        new_rel = _strip_rel_prefix(meme.rel_path)
        new_audio = _strip_rel_prefix(meme.audio_rel_path) if meme.audio_rel_path else ""
        changed = []
        if new_rel != meme.rel_path and not Meme.objects.filter(rel_path=new_rel).exclude(pk=meme.pk).exists():
            meme.rel_path = new_rel
            changed.append("rel_path")
        if new_audio != meme.audio_rel_path:
            meme.audio_rel_path = new_audio
            changed.append("audio_rel_path")
        if changed:
            meme.save(update_fields=changed)


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0004_meme_downloads_count_meme_rating_avg_and_more"),
    ]

    operations = [
        migrations.RunPython(strip_folder_prefixes, migrations.RunPython.noop),
    ]
