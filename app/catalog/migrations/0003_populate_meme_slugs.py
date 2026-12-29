from django.db import migrations
from django.utils.text import slugify

_RU_TRANS = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
})


def _slugify_ru(value: str, fallback: str = "meme", max_length: int = 180) -> str:
    trans = (value or "").lower().translate(_RU_TRANS)
    slug = slugify(trans)[:max_length].strip("-")
    return slug or fallback


def populate_meme_slugs(apps, schema_editor):
    Meme = apps.get_model("catalog", "Meme")
    batch = []
    for meme in Meme.objects.filter(slug="").only("id", "title", "slug").iterator(chunk_size=500):
        meme.slug = _slugify_ru(meme.title, fallback="meme", max_length=180)
        batch.append(meme)
        if len(batch) >= 500:
            Meme.objects.bulk_update(batch, ["slug"])
            batch.clear()
    if batch:
        Meme.objects.bulk_update(batch, ["slug"])


class Migration(migrations.Migration):

    dependencies = [
        ("catalog", "0002_meme_slug"),
    ]

    operations = [
        migrations.RunPython(populate_meme_slugs, migrations.RunPython.noop),
    ]
