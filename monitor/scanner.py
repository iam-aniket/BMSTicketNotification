"""Per-site scan.

One theatre: one request for the open-dates strip, then one per published watch date.
Any theatre: a page covers one language (District) or format (BMS) on one date, so scan_city works
within a request budget and remembers what it has already seen.
"""

from __future__ import annotations

from typing import Callable, List, Optional, Protocol, Tuple

from .config import Config
from .http import FetchError, ParseError, SiteBlocked
from .models import CityPage, DatePage, SiteResult


class SiteClient(Protocol):
    name: str

    max_requests: int

    def fetch_date(self, d: str) -> DatePage: ...

    def fetch_city(self, d: str, variant: str = "") -> CityPage: ...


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


class _Blocked(Exception):
    pass


def scan_city(
    client: SiteClient, cfg: Config, mem: dict, today: str, log: Callable[[str], None] = print
) -> SiteResult:
    """Any-theatre scan. `mem` persists {variants, seen: {variant: [dates on sale]}, turn, refresh}.

    Each cycle: 1) look for new dates in the main variant plus a rotating few of the others,
    2) fetch every watch date that just went on sale, 3) spend what is left of the budget
    re-reading known dates in turn, to notice theatres added later.
    """
    res = SiteResult(site=client.name, ok=False)
    targets = [d for d in cfg.watch_dates if d >= today]
    if not targets:
        res.ok = True
        return res
    seen = mem.setdefault("seen", {})
    turn = mem["turn"] = int(mem.get("turn") or 0) + 1
    budget = client.max_requests
    calls = 0
    done = set()
    on_sale = set()

    def fetch(variant: str, d: str) -> Optional[CityPage]:
        nonlocal calls
        calls += 1
        done.add((variant, d))
        try:
            page = client.fetch_city(d, variant)
        except (FetchError, ParseError) as exc:
            blocked = isinstance(exc, SiteBlocked)
            if not res.ok:
                res.error = f"{exc.sig}: {exc}"
            else:
                res.partial_errors.append(f"{variant or 'main'} {d}: {exc.sig}: {exc}")
            if blocked:
                raise _Blocked from exc  # don't keep hammering a wall
            return None
        res.ok, res.error = True, None
        if page.variants:
            mem["variants"] = page.variants
        on_sale.update(page.open_dates)
        name = page.variant or variant
        done.add((name, d))
        if page.is_requested_open:
            res.shows_by_date.setdefault(d, []).extend(page.shows)
            if d not in seen.setdefault(name, []):
                seen[name].append(d)
        return page

    try:
        first = (mem.get("variants") or [""])[0]
        others = list(mem.get("variants") or [])[1:]
        step = max(1, budget - 2)
        if others:
            shift = (turn * step) % len(others) if len(others) > step else 0
            others = (others[shift:] + others[:shift])[:step]
        fresh: List[Tuple[str, str]] = []
        for i, variant in enumerate([first] + others):
            known = seen.get(variant, [])
            if i and all(d in known for d in targets):
                continue
            page = fetch(variant, pick_probe(cfg, targets, known))
            if page is None:
                if not res.ok:
                    return res
                continue
            name = page.variant or variant
            fresh += [(name, d) for d in page.open_dates if d in targets and d not in seen.get(name, [])]
            if not variant:  # very first cycle: now we know the other languages/formats
                for extra in [v for v in page.variants if v != name][:step]:
                    p = fetch(extra, pick_probe(cfg, targets, []))
                    fresh += [(extra, d) for d in (p.open_dates if p else []) if d in targets and d not in seen.get(extra, [])]

        # Whole dates first (all languages together), most wanted dates first.
        for variant, d in sorted(fresh, key=lambda x: (not cfg.is_priority(x[1]), x[1])):
            if calls >= budget * 3:
                break  # the rest is picked up next cycle
            if (variant, d) not in done:
                fetch(variant, d)

        known_pairs = [(v, d) for v in sorted(seen) for d in sorted(seen[v]) if d in targets and (v, d) not in done]
        spare = min(max(0, budget - calls), len(known_pairs))
        at = int(mem.get("refresh") or 0)
        mem["refresh"] = at + spare
        for i in range(spare):
            fetch(*known_pairs[(at + i) % len(known_pairs)])
    except _Blocked:
        pass
    res.open_dates = sorted(on_sale | {d for dates in seen.values() for d in dates if d >= today})
    return res
