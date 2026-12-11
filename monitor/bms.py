"""BookMyShow venue page parser.

The venue "buytickets" page server-renders an RTK Query cache in `window.__INITIAL_STATE__`:
  venueShowtimesFunctionalApi.queries["getShowtimesByVenue-<VENUE>-<YYYYMMDD>"].data = {
      ShowDatesArray[]            -> published dates ({DateCode, isDisabled})
      showDetailsTransformed = {
          Date                    -> the date actually rendered
          Event[] = {EventTitle, EventGroup, ChildEvents[] = {EventDimension, EventLanguage,
                     ShowTimes[] = {ShowTime, ShowDateCode, Attributes, ScreenName, SessionId, ...}}}
      }
  }
Requesting an unpublished date silently renders the earliest open date instead.
"""

from __future__ import annotations

import json
from typing import List, Optional

from .config import Config
from .http import ParseError, SiteHttp
from .models import DatePage, Show

_STATE_MARKERS = ("window.__INITIAL_STATE__ = ", "window.__INITIAL_STATE__=", "__INITIAL_STATE__ = ")


def extract_state(html: str) -> dict:
    for marker in _STATE_MARKERS:
        i = html.find(marker)
        if i >= 0:
            start = html.find("{", i)
            try:
                obj, _ = json.JSONDecoder().raw_decode(html[start:])
                return obj
            except json.JSONDecodeError as exc:
                raise ParseError(f"bms: bad __INITIAL_STATE__ JSON: {exc}") from exc
    raise ParseError("bms: __INITIAL_STATE__ not found")


def _iso(code: str) -> Optional[str]:
    code = str(code or "")
    if len(code) >= 8 and code[:8].isdigit():
        return f"{code[:4]}-{code[4:6]}-{code[6:8]}"
    return None


def _float(v) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _sort_key(dt: str) -> str:
    """'202612170835' -> '2026-12-17T08:35' (same shape as District's keys)."""
    s = str(dt or "")
    if len(s) >= 12 and s[:12].isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}T{s[8:10]}:{s[10:12]}"
    return s


def parse_page(html: str, cfg: Config, requested: str) -> DatePage:
    state = extract_state(html)
    queries = ((state.get("venueShowtimesFunctionalApi") or {}).get("queries")) or {}
    prefix = f"getShowtimesByVenue-{cfg.bms_code}-"
    keys = [k for k in queries if k.startswith(prefix)]
    if not keys:
        raise ParseError(f"bms: no {prefix}* query in state (venue code changed?)")
    q = queries[keys[0]]
    data = q.get("data") or {}
    if "ShowDatesArray" not in data:
        raise ParseError(f"bms: query status={q.get('status')} without ShowDatesArray")
    open_dates = sorted(
        {d for d in (_iso(x.get("DateCode")) for x in data.get("ShowDatesArray") or [] if not x.get("isDisabled")) if d}
    )
    sdt = data.get("showDetailsTransformed") or {}
    actual = _iso(sdt.get("Date")) or _iso(keys[0][len(prefix):])

    shows: List[Show] = []
    for ev in sdt.get("Event") or []:
        is_target = (cfg.bms_event_group and ev.get("EventGroup") == cfg.bms_event_group) or \
            cfg.name_regex.search(str(ev.get("EventTitle") or ""))
        if not is_target:
            continue
        for child in ev.get("ChildEvents") or []:
            lang = str(child.get("EventLanguage") or "")
            if not cfg.language_ok(lang):
                continue
            for st in child.get("ShowTimes") or []:
                show_date = _iso(st.get("ShowDateCode")) or actual
                if show_date != requested:
                    continue
                shows.append(
                    Show(
                        site="bms",
                        date=show_date,
                        time=str(st.get("ShowTime") or ""),
                        fmt=str(child.get("EventDimension") or ""),
                        language=lang,
                        screen=str(st.get("ScreenName") or ""),
                        attrs=str(st.get("Attributes") or ""),
                        session_id=str(st.get("SessionId") or ""),
                        min_price=_float(st.get("MinPrice")),
                        sort_key=_sort_key(st.get("ShowDateTime")),
                    )
                )
    shows.sort(key=lambda x: x.sort_key)
    return DatePage(requested=requested, actual=actual, open_dates=open_dates, shows=shows)


class BmsSite:
    name = "bms"

    def __init__(self, cfg: Config, http: SiteHttp):
        self.cfg = cfg
        self.http = http

    def fetch_date(self, d: str) -> DatePage:
        html = self.http.get(self.cfg.bms_url(d))
        return parse_page(html, self.cfg, d)
