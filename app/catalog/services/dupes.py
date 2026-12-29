"""Поиск потенциальных дубликатов по базе данных (размер, dHash превью, название)."""
import re

from catalog.models import IgnoredDupePair, Meme
from catalog.serializers import serialize_meme
from catalog.services.media import thumb_dhash


def _norm_dupe_name(name: str) -> str:
    s = re.sub(r"\[[^\]]*\]", " ", (name or "").lower().replace("ё", "е"))
    s = re.sub(r"[^\w\s]+", " ", s, flags=re.U)
    return re.sub(r"\s+", " ", s).strip()


def find_duplicates() -> dict:
    memes = list(
        Meme.objects.filter(status=Meme.Status.APPROVED)
        .select_related("folder")
        .prefetch_related("meme_tags__tag")
        .order_by("id")
    )

    # Досчитываем dHash тем, у кого есть превью, но еще нет dhash
    for m in memes:
        if m.thumb and not m.dhash:
            dh = thumb_dhash(m.thumb)
            if dh:
                m.dhash = dh
                Meme.objects.filter(pk=m.pk).update(dhash=dh)

    ignored = set(IgnoredDupePair.objects.values_list("meme_a_id", "meme_b_id"))

    entries = []
    for m in memes:
        dh_int = None
        if m.dhash:
            try:
                dh_int = int(m.dhash, 16)
            except ValueError:
                dh_int = None
        entries.append({
            "meme": m,
            "id": m.id,
            "kind": m.kind,
            "size": m.size or 0,
            "dur": m.duration,
            "dhash": dh_int,
            "norm": _norm_dupe_name(m.title),
        })

    pairs = []
    n = len(entries)
    for i in range(n):
        a = entries[i]
        for j in range(i + 1, n):
            b = entries[j]
            if a["kind"] != b["kind"]:
                continue
            lo, hi = (a["id"], b["id"]) if a["id"] < b["id"] else (b["id"], a["id"])
            if (lo, hi) in ignored:
                continue

            dur_diff = abs(a["dur"] - b["dur"]) if (a["dur"] is not None and b["dur"] is not None) else None
            reason = None
            score = 99

            if a["size"] > 0 and a["size"] == b["size"] and (dur_diff is None or dur_diff <= 0.6):
                reason = "Одинаковый размер файла"
                score = 1
            elif (
                a["dhash"] is not None
                and b["dhash"] is not None
                and 6 <= a["dhash"].bit_count() <= 58
                and 6 <= b["dhash"].bit_count() <= 58
            ):
                dist = (a["dhash"] ^ b["dhash"]).bit_count()
                if dist <= 6 and (dur_diff is None or dur_diff <= 3.0):
                    reason = "Похожий кадр и длительность"
                    score = 2
                elif dist <= 10 and dur_diff is not None and dur_diff <= 1.0:
                    reason = "Похожий кадр и длительность"
                    score = 3

            if not reason and len(a["norm"]) >= 6 and len(b["norm"]) >= 6:
                if a["norm"] == b["norm"]:
                    reason = "Одинаковое название"
                    score = 4
                elif (
                    len(a["norm"]) >= 10
                    and len(b["norm"]) >= 10
                    and (a["norm"] in b["norm"] or b["norm"] in a["norm"])
                    and dur_diff is not None
                    and dur_diff <= 2.0
                ):
                    reason = "Похожее название и длительность"
                    score = 5

            if reason:
                ma = a["meme"] if a["id"] == lo else b["meme"]
                mb = b["meme"] if a["id"] == lo else a["meme"]
                pairs.append({
                    "a": serialize_meme(ma, for_admin=True),
                    "b": serialize_meme(mb, for_admin=True),
                    "reason": reason,
                    "_score": score,
                })

    pairs.sort(key=lambda x: (x["_score"], x["a"]["id"], x["b"]["id"]))
    for p in pairs:
        p.pop("_score", None)

    return {"pairs": pairs, "ignored_count": len(ignored)}
