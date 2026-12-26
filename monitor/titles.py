"""Name matching for movies and theatres, whose spelling differs between District and BookMyShow."""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import List

_NUMBERS = {
    "ii": "2", "iii": "3", "iv": "4", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
}
# Words that say nothing about which theatre it is.
_THEATRE_NOISE = {
    "a", "c", "ac", "4k", "2k", "3d", "dolby", "atmos", "digital", "7", "1", "rgb", "laser", "dts", "the",
    "cinema", "cinemas", "theatre", "theater", "mall", "road", "bengaluru", "bangalore", "formerly",
}


def tokens(text: str) -> List[str]:
    plain = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    plain = plain.replace("&", " and ").replace("'", "")
    return [_NUMBERS.get(t, t) for t in re.findall(r"[a-z0-9]+", plain)]


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def title_matches(a: str, b: str) -> bool:
    """Same movie on both sites? Equal titles, or one adds a subtitle to a title of 2+ words.

    One-word titles must match exactly ('King' is not 'King of Kotha'), and a trailing number means
    a different movie ('Toy Story' is not 'Toy Story 5').
    """
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return False
    if ta == tb:
        return True
    short, long = sorted((ta, tb), key=len)
    return len(short) >= 2 and long[: len(short)] == short and not long[len(short)].isdigit()


def _alike(a: str, b: str) -> bool:
    return a == b or (min(len(a), len(b)) >= 4 and SequenceMatcher(None, a, b).ratio() >= 0.8)


def theatre_similarity(a: str, b: str) -> float:
    """0..1 share of distinctive words two theatre names have in common (typo-tolerant)."""
    ta, tb = set(tokens(a)) - _THEATRE_NOISE, set(tokens(b)) - _THEATRE_NOISE
    if not ta or not tb:
        return 0.0
    common = sum(1 for x in ta if any(_alike(x, y) for y in tb))
    return common / (len(ta) + len(tb) - common) if common else 0.0


def search_score(query: str, name: str) -> float:
    """0 = no match. Every query word must appear in the name (as a prefix, or nearly so)."""
    qs, ns = tokens(query), tokens(name)
    if not qs or not ns:
        return 0.0
    score = 0.0
    for q in qs:
        best = max(
            1.0 if q == n else 0.8 if n.startswith(q) else 0.6 if _alike(q, n) else 0.0 for n in ns
        )
        if not best:
            return 0.0
        score += best
    return score / len(qs) + 0.1 * len(qs) / len(ns)
