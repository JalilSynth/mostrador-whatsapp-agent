"""Product search: accent-folded tokens weighted by rarity, with a trigram fallback for typos."""

from __future__ import annotations

import math
import re
import unicodedata

STOP = set("de del la las el los un una unos unas para con y o en por que hay tienen tiene tienes quiero "
           "necesito cuanto cuesta cuestan precio me da dame mas a al lo le si es son mi".split())


def fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def tokens(text: str) -> list[str]:
    out = []
    for t in re.findall(r"\d+/\d+|[a-z]+|\d+", fold(text)):
        if t in STOP:
            continue
        if len(t) > 4 and t.endswith("es") and t[-3] not in "aeiou":
            t = t[:-2]
        elif len(t) > 3 and t.endswith("s"):
            t = t[:-1]
        out.append(t)
    return out


def _grams(t: str) -> set[str]:
    t = f" {t} "
    return {t[i:i + 3] for i in range(len(t) - 2)}


def _near(a: str, b: str) -> float:
    if a == b:
        return 1.0
    if min(len(a), len(b)) < 4 or a.isdigit() or b.isdigit():
        return 0.0
    ga, gb = _grams(a), _grams(b)
    s = 2 * len(ga & gb) / (len(ga) + len(gb))
    return s if s >= 0.5 else 0.0


def search(products: list[dict], query: str, limit: int = 5) -> list[dict]:
    q = list(dict.fromkeys(tokens(query)))
    if not q:
        return []
    docs = [(p, set(tokens(p["name"])), set(tokens(p["keywords"] + " " + p["sku"] + " " + p["unit"])))
            for p in products]
    df: dict[str, int] = {}
    for _, name, extra in docs:
        for t in name | extra:
            df[t] = df.get(t, 0) + 1
    n = len(docs)
    scored = []
    for p, name, extra in docs:
        score = 0.0
        for t in q:
            best = 0.0
            for d in name | extra:
                s = _near(t, d)
                if s:
                    weight = math.log(1 + n / df[d]) * (1.0 if d in name else 0.7)
                    # Bare numbers (sizes, quantities) only break ties.
                    best = max(best, s * weight * (0.25 if t[0].isdigit() and "/" not in t else 1.0))
            score += best
        if score > 0.8:
            scored.append((score, p))
    scored.sort(key=lambda x: (-x[0], x[1]["sku"]))
    if not scored:
        return []
    top = scored[0][0]
    return [p for s, p in scored if s >= 0.45 * top][:limit]
