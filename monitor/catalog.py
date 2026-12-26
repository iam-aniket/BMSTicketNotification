"""Movie and theatre lists for the /new setup, read from public listing pages (Bengaluru).

District: /movies/cinemas-in-bengaluru has every theatre plus the movies now showing, and
          /movies/upcoming-movies-in-bengaluru has the upcoming ones.
BMS:      /bengaluru/cinemas has every venue. Its movie pages server-render only the top 10 titles,
          so BookMyShow event codes are looked up on a best-effort basis.
"""

from __future__ import annotations

import json
import math
import re
import time
from datetime import datetime, timezone
from typing import Callable, Dict, Iterator, List, Optional

from .bms import extract_state
from .district import extract_next_data
from .http import FetchError, ParseError, SiteHttp
from .titles import search_score, slugify, theatre_similarity, title_matches

CITY = "bengaluru"
DISTRICT_CINEMAS = f"https://www.district.in/movies/cinemas-in-{CITY}"
DISTRICT_UPCOMING = f"https://www.district.in/movies/upcoming-movies-in-{CITY}"
BMS_CINEMAS = f"https://in.bookmyshow.com/{CITY}/cinemas"
BMS_MOVIES = [
    f"https://in.bookmyshow.com/explore/movies-{CITY}",
    f"https://in.bookmyshow.com/explore/upcoming-movies-{CITY}",
]
TTL_S = 6 * 3600
MATCH_KM = 0.6

_MOVIE_URL = re.compile(rf"/movies/([a-z0-9\-]+-in-{CITY}-MV(\d+))")
_CINEMA_URL = re.compile(r"/movies/([a-z0-9\-]+-CD(\d+))")
_LD_JSON = re.compile(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', re.S)


def _dicts(obj) -> Iterator[dict]:
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _dicts(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _dicts(v)


def _release(epoch) -> Optional[str]:
    try:
        return datetime.fromtimestamp(int(epoch), tz=timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OverflowError):
        return None


def _float(v) -> Optional[float]:
    try:
        return float(v) or None
    except (TypeError, ValueError):
        return None


def parse_district_movies(html: str, kind: str) -> List[dict]:
    slugs = {mid: slug for slug, mid in _MOVIE_URL.findall(html)}  # a wrong slug is a 404
    out: Dict[str, dict] = {}
    for d in _dicts(extract_next_data(html)):
        mid, name = str(d.get("movie_id") or ""), d.get("name")
        if mid and name and mid not in out:
            out[mid] = {
                "id": mid, "name": str(name).strip(),
                "slug": slugs.get(mid) or f"{slugify(name)}-movie-tickets-in-{CITY}-MV{mid}",
                "release": _release(d.get("release_date")), "kind": kind,
            }
    if not out:
        raise ParseError("district: no movies on listing page")
    return list(out.values())


def parse_district_theatres(html: str) -> List[dict]:
    slugs = {cid: slug for slug, cid in _CINEMA_URL.findall(html)}
    out: Dict[str, dict] = {}
    for d in _dicts(extract_next_data(html)):
        cid, name = str(d.get("cinema_id") or ""), d.get("cinema_name")
        if cid and name and cid in slugs:
            out[cid] = {"id": cid, "name": str(name).strip(), "slug": slugs[cid],
                        "lat": _float(d.get("lat")), "lon": _float(d.get("lon"))}
    if not out:
        raise ParseError("district: no theatres on listing page")
    return list(out.values())


def parse_bms_theatres(html: str) -> List[dict]:
    queries = (extract_state(html).get("fetchVenuesListingApi") or {}).get("queries") or {}
    venues = next(((q.get("data") or {}).get("venues") for q in queries.values() if (q or {}).get("data")), None)
    out = [
        {"code": str(v["VenueCode"]), "name": str(v["VenueName"]).strip(), "slug": slugify(v["VenueName"]),
         "lat": _float(v.get("VenueLatitude")), "lon": _float(v.get("VenueLongitude"))}
        for v in venues or [] if v.get("VenueCode") and v.get("VenueName")
    ]
    if not out:
        raise ParseError("bms: no venues on listing page")
    return out


def parse_bms_movies(html: str) -> List[dict]:
    out = []
    for block in _LD_JSON.findall(html):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue
        for item in (data.get("itemListElement") or []) if isinstance(data, dict) else []:
            m = re.search(r"/movies/(?:[^/]+/)?([^/]+)/(ET\d{8})", str(item.get("url") or ""))
            if m and item.get("name"):
                out.append({"name": item["name"], "slug": m.group(1), "code": m.group(2)})
    return out


def _km(a: dict, b: dict) -> float:
    if None in (a["lat"], a["lon"], b["lat"], b["lon"]):
        return float("inf")
    x = math.radians(b["lon"] - a["lon"]) * math.cos(math.radians((a["lat"] + b["lat"]) / 2))
    return 6371 * math.hypot(x, math.radians(b["lat"] - a["lat"]))


def merge_theatres(district: List[dict], bms: List[dict]) -> List[dict]:
    """Pair each District theatre with its BookMyShow venue: close by, and similarly named."""
    pairs = []
    for i, d in enumerate(district):
        for j, b in enumerate(bms):
            sim = theatre_similarity(d["name"], b["name"])
            near = _km(d, b) <= MATCH_KM
            if (near and sim >= 0.2) or sim >= 0.75:
                pairs.append((sim + (0.5 if near else 0.0), i, j))
    d_to_b: Dict[int, int] = {}
    used = set()
    for _, i, j in sorted(pairs, reverse=True):
        if i not in d_to_b and j not in used:
            d_to_b[i] = j
            used.add(j)
    out = []
    for i, d in enumerate(district):
        b = bms[d_to_b[i]] if i in d_to_b else {}
        out.append({"key": d["id"], "name": d["name"], "district_id": int(d["id"]), "district_slug": d["slug"],
                    "bms_code": b.get("code", ""), "bms_slug": b.get("slug", "")})
    for j, b in enumerate(bms):
        if j not in used:
            out.append({"key": f"b:{b['code']}", "name": b["name"], "district_id": 0, "district_slug": "",
                        "bms_code": b["code"], "bms_slug": b["slug"]})
    return out


def _search(items: List[dict], text: str, limit: int) -> List[dict]:
    scored = [(search_score(text, it["name"]), -i, it) for i, it in enumerate(items)]
    return [it for s, _, it in sorted((x for x in scored if x[0]), key=lambda x: x[:2], reverse=True)][:limit]


class Catalog:
    """Fetches the lists on demand and keeps them in memory for a few hours."""

    def __init__(self, district: Optional[SiteHttp] = None, bms: Optional[SiteHttp] = None,
                 log: Callable[[str], None] = print):
        self.district = district or SiteHttp("district", gap_s=(1.0, 2.0))
        self.bms = bms or SiteHttp("bms", gap_s=(1.0, 2.0))
        self.log = log
        self._cache: Dict[str, tuple] = {}

    def _get(self, key: str, load: Callable[[], list]) -> list:
        """Cached list; on failure the last good copy, else FetchError/ParseError."""
        hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < TTL_S:
            return hit[1]
        try:
            value = load()
        except (FetchError, ParseError) as exc:
            self.log(f"catalog: {key} failed: {exc}")
            if hit:
                return hit[1]
            raise
        self._cache[key] = (time.monotonic(), value)
        self.log(f"catalog: {key} loaded ({len(value)})")
        return value

    def _load_showing(self) -> List[dict]:
        """The theatres page carries both lists; parse it once for each."""
        html = self.district.get(DISTRICT_CINEMAS)
        self._cache["district theatres"] = (time.monotonic(), parse_district_theatres(html))
        return parse_district_movies(html, "now")

    def movies(self, kind: str) -> List[dict]:
        """kind: 'now' (in the site's own order) or 'soon' (nearest release first)."""
        now = self._get("movies now", self._load_showing)
        if kind == "now":
            return now
        soon = self._get("movies soon", lambda: parse_district_movies(self.district.get(DISTRICT_UPCOMING), "soon"))
        showing = {m["id"] for m in now}
        return sorted((m for m in soon if m["id"] not in showing), key=lambda m: m["release"] or "9999")

    def all_movies(self) -> List[dict]:
        return self.movies("now") + self.movies("soon")

    def movie(self, movie_id: str) -> Optional[dict]:
        return next((m for m in self.all_movies() if m["id"] == movie_id), None)

    def search_movies(self, text: str, limit: int = 8) -> List[dict]:
        return _search(self.all_movies(), text, limit)

    def movie_named(self, name: str) -> Optional[dict]:
        return next((m for m in self.all_movies() if title_matches(m["name"], name)), None)

    def theatres(self) -> List[dict]:
        def load() -> List[dict]:
            self.movies("now")
            district = self._cache["district theatres"][1]
            try:
                bms = parse_bms_theatres(self.bms.get(BMS_CINEMAS))
            except (FetchError, ParseError) as exc:
                self.log(f"catalog: bms venues failed: {exc}")
                bms = []
            return merge_theatres(district, bms)

        return self._get("theatres", load)

    def theatre(self, key: str) -> Optional[dict]:
        return next((t for t in self.theatres() if t["key"] == key), None)

    def search_theatres(self, text: str, limit: int = 8) -> List[dict]:
        return _search(self.theatres(), text, limit)

    def bms_event(self, name: str) -> Optional[dict]:
        """BookMyShow's {code, slug} for a movie, or None if it isn't in the top lists."""
        def load() -> List[dict]:
            return [m for url in BMS_MOVIES for m in parse_bms_movies(self.bms.get(url))]

        try:
            return next((m for m in self._get("bms movies", load) if title_matches(m["name"], name)), None)
        except (FetchError, ParseError):
            return None
