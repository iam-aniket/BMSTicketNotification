"""District (by Zomato) cinema page parser.

The cinema page server-renders a Next.js payload (`__NEXT_DATA__`) with:
  props.pageProps.data.serverState["<cinemaId>[<date>]"] = {
      data.sessionDates   -> dates the cinema has published (the "open dates" strip)
      meta.movies         -> per-format movie ids (id, contentId, name, lang, scrnFmt)
      pageData.sessions   -> sessions for the requested date (?fromdate=YYYY-MM-DD)
      arrangedSessions    -> same sessions grouped by movie (entityCode == contentId)
  }
An unpublished ?fromdate returns zero sessions and the date is absent from sessionDates.
"""

from __future__ import annotations

import json
import re
from typing import Dict, List, Optional

from .config import Config
from .http import ParseError, SiteHttp
from .models import CityPage, DatePage, Show

_NEXT_RE = re.compile(r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def extract_next_data(html: str) -> dict:
    m = _NEXT_RE.search(html)
    if not m:
        raise ParseError("district: __NEXT_DATA__ not found")
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError as exc:
        raise ParseError(f"district: bad __NEXT_DATA__ JSON: {exc}") from exc


def _cinema_entry(nd: dict, cinema_id: int) -> tuple:
    page_props = (nd.get("props") or {}).get("pageProps") or {}
    candidates: Dict[str, dict] = {}
    candidates.update(((page_props.get("data") or {}).get("serverState")) or {})
    init = (((page_props.get("initialState") or {}).get("movies") or {}).get("cinemaSessions")) or {}
    for k, v in init.items():
        candidates.setdefault(k, v)
    for key, entry in candidates.items():
        if str(key).startswith(str(cinema_id)) and isinstance(entry, dict):
            return str(key), entry
    raise ParseError(f"district: cinema {cinema_id} not in page state (keys={list(candidates)[:5]})")


def _int(v) -> Optional[int]:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def parse_page(html: str, cfg: Config, requested: str) -> DatePage:
    nd = extract_next_data(html)
    key, entry = _cinema_entry(nd, cfg.district_cinema_id)
    data = entry.get("data") or {}
    if "sessionDates" not in data:
        raise ParseError("district: sessionDates missing")
    open_dates = sorted({d for d in (data.get("sessionDates") or []) if _DATE_RE.fullmatch(str(d))})

    movies = (entry.get("meta") or {}).get("movies") or []
    target_ids = {
        str(m.get("id"))
        for m in movies
        if (cfg.district_content_id and _int(m.get("contentId")) == cfg.district_content_id)
        or cfg.title_ok(m.get("name") or m.get("label"))
    }
    sessions: Dict[str, dict] = {}
    for s in ((entry.get("pageData") or {}).get("sessions") or []):
        if str(s.get("mid")) in target_ids:
            sessions[str(s.get("sid"))] = s
    for group in entry.get("arrangedSessions") or []:
        is_target = (cfg.district_content_id and _int(group.get("entityCode")) == cfg.district_content_id) or \
            cfg.title_ok(group.get("entityName"))
        for s in group.get("sessions") or []:
            if is_target or str(s.get("mid")) in target_ids:
                sessions.setdefault(str(s.get("sid")), s)

    all_dates = {
        str(s.get("showDate"))
        for s in ((entry.get("pageData") or {}).get("sessions") or [])
        if s.get("showDate")
    }
    suffix = key[len(str(cfg.district_cinema_id)):]
    if len(all_dates) == 1:
        actual = next(iter(all_dates))
    elif _DATE_RE.fullmatch(suffix):
        actual = suffix
    else:
        actual = None

    shows: List[Show] = []
    for s in sessions.values():
        show_date = str(s.get("showDate") or actual or "")
        if show_date != requested:
            continue
        lang = str(s.get("lang") or s.get("languageLabel") or "")
        if not cfg.language_ok(lang):
            continue
        shows.append(_show(s, show_date, lang))
    shows.sort(key=lambda x: x.sort_key)
    return DatePage(requested=requested, actual=actual, open_dates=open_dates, shows=shows)


def _show(s: dict, show_date: str, lang: str, cinema: str = "", cinema_key: str = "") -> Show:
    return Show(
        site="district",
        date=show_date,
        time=str(s.get("showTimeText") or s.get("showTimeLocal") or ""),
        fmt=str(s.get("scrnFmt") or ""),
        language=lang,
        screen=str(s.get("audi") or ""),
        session_id=str(s.get("sid") or ""),
        seats_avail=_int(s.get("avail")),
        seats_total=_int(s.get("total")),
        min_price=min((a.get("price") for a in s.get("areas") or [] if a.get("price")), default=None),
        sort_key=str(s.get("showTimeLocal") or "")[:16],
        cinema=cinema,
        cinema_key=cinema_key,
    )


def parse_city_page(html: str, cfg: Config, requested: str, variant: str = "") -> CityPage:
    """Movie page: one language group, every theatre and format in the city, for one date.

    serverState.movieSessions[...] = {entityCode (language group), searchDate, data.sessionDates,
    arrangedSessions[] = {data: cinema, sessions[]}}. A movie that isn't on sale yet has no
    movieSessions, only movieData.
    """
    page_props = (extract_next_data(html).get("props") or {}).get("pageProps") or {}
    data = page_props.get("data") or {}
    if str(data.get("contentId") or "") != str(cfg.district_content_id):
        raise ParseError(f"district: page is not movie {cfg.district_content_id}")
    state = data.get("serverState") or {}
    entry = next(iter((state.get("movieSessions") or {}).values()), None)
    if entry is None:
        if "movieData" not in state:
            raise ParseError(f"district: movieSessions missing (keys={list(state)[:5]})")
        return CityPage(requested=requested, actual=None, open_dates=[], variant=variant)
    if "sessionDates" not in (entry.get("data") or {}):
        raise ParseError("district: sessionDates missing on movie page")

    content = next(iter((state.get("movieContents") or {}).values()), None) or {}
    groups = [str(g.get("fmtGrpId")) for g in content.get("languageFormatGroups") or [] if g.get("fmtGrpId")]
    # Group ids are case-sensitive in URLs, but entityCode comes back lower-cased.
    rendered = str(entry.get("entityCode") or "").lower()
    variant = next((g for g in groups if g.lower() == rendered), variant)

    shows: List[Show] = []
    for group in entry.get("arrangedSessions") or []:
        cinema = group.get("data") or {}
        for s in group.get("sessions") or []:
            lang = str(s.get("lang") or "")
            if str(s.get("showDate") or "") == requested and cfg.language_ok(lang):
                shows.append(_show(s, requested, lang, str(cinema.get("name") or ""), str(cinema.get("id") or "")))
    shows.sort(key=lambda x: x.sort_key)
    return CityPage(
        requested=requested,
        actual=str(entry.get("searchDate") or "") or None,
        open_dates=sorted({str(d) for d in entry["data"]["sessionDates"] or [] if _DATE_RE.fullmatch(str(d))}),
        shows=shows,
        variant=variant,
        variants=groups,
    )


class DistrictSite:
    name = "district"

    def __init__(self, cfg: Config, http: SiteHttp):
        self.cfg = cfg
        self.http = http

    def fetch_date(self, d: str) -> DatePage:
        html = self.http.get(self.cfg.district_url(d))
        return parse_page(html, self.cfg, d)

    max_requests = 5  # any-theatre mode, per cycle (one page per language)

    def fetch_city(self, d: str, variant: str = "") -> CityPage:
        return parse_city_page(self.http.get(self.cfg.district_movie_url(d, variant)), self.cfg, d, variant)
