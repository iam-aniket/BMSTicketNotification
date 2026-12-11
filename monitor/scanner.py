"""Per-site scan: one request for the open-dates strip, then one per published watch date."""

from __future__ import annotations

from typing import Callable, List, Protocol

from .config import Config
from .http import FetchError, ParseError, SiteBlocked
from .models import DatePage, SiteResult


class SiteClient(Protocol):
    name: str

    def fetch_date(self, d: str) -> DatePage: ...


def pick_probe(cfg: Config, targets: List[str], known_open: List[str]) -> str:
    """Request the most-wanted unopened date: if it just opened we get its shows for free."""
    unopened = [d for d in targets if d not in set(known_open)]
    priority = [d for d in unopened if cfg.is_priority(d)]
    return (priority or unopened or targets)[0]


def scan_site(
    client: SiteClient, cfg: Config, known_open: List[str], today: str, log: Callable[[str], None] = print
) -> SiteResult:
    res = SiteResult(site=client.name, ok=False)
    targets = [d for d in cfg.watch_dates if d >= today]
    if not targets:
        res.ok = True
        return res
    probe = pick_probe(cfg, targets, known_open)
    try:
        page = client.fetch_date(probe)
    except (FetchError, ParseError) as exc:
        res.error = f"{exc.sig}: {exc}"
        return res
    res.ok = True
    res.open_dates = page.open_dates
    if page.is_requested_open:
        res.shows_by_date[probe] = page.shows
    for d in targets:
        if d not in page.open_dates or d in res.shows_by_date:
            continue
        try:
            p = client.fetch_date(d)
        except (FetchError, ParseError) as exc:
            res.partial_errors.append(f"{d}: {exc.sig}: {exc}")
            if isinstance(exc, SiteBlocked):
                break  # don't keep hammering a wall
            continue
        if p.is_requested_open:
            res.shows_by_date[d] = p.shows
        else:
            res.partial_errors.append(f"{d}: listed as open but page rendered {p.actual}")
    return res
