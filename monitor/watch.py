"""A watch chosen with /new: saved in state.json and applied on top of config.yaml."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import List, Optional

from .config import IST, Config

PRIORITY_CHOICES = ("weekend", "all", "none")


def monday_of(d: date) -> date:
    return d - timedelta(days=d.weekday())


def week_days(monday: str, today: str) -> List[str]:
    """The Monday-Sunday week as ISO dates, without the days already gone."""
    start = date.fromisoformat(monday)
    return [d for d in ((start + timedelta(days=i)).isoformat() for i in range(7)) if d >= today]


def week_choices(today: str, release: Optional[str], count: int = 6) -> List[str]:
    """Mondays to offer: this week onwards, or from the release week for a later release."""
    first = monday_of(date.fromisoformat(today))
    if release and release > today:
        first = max(first, monday_of(date.fromisoformat(release)))
    return [(first + timedelta(weeks=i)).isoformat() for i in range(count)]


def priority_dates(dates: List[str], choice: str) -> List[str]:
    if choice == "all":
        return list(dates)
    if choice == "none":
        return []
    return [d for d in dates if date.fromisoformat(d).weekday() >= 4]  # Fri, Sat, Sun


def sites_for(movie: dict, venue: Optional[dict]) -> List[str]:
    """Which sites can be checked for this choice (venue None = any theatre)."""
    if venue is None:
        able = {"district": movie.get("id") and movie.get("slug"), "bms": movie.get("bms_code")}
    else:
        able = {"district": venue.get("district_id"), "bms": venue.get("bms_code")}
    return [s for s in ("district", "bms") if able[s]]


def current_venue(cfg: Config) -> dict:
    return {
        "name": cfg.venue_name, "district_id": cfg.district_cinema_id, "district_slug": cfg.district_slug,
        "bms_code": cfg.bms_code, "bms_slug": cfg.bms_slug,
    }


def apply_watch(cfg: Config, watch: Optional[dict]) -> Config:
    if not watch:
        return cfg
    movie, venue, dates = watch["movie"], watch.get("venue"), sorted(watch["dates"])
    last_day = datetime.strptime(dates[-1], "%Y-%m-%d")
    changes = dict(
        movie_name=movie["name"],
        match_title=movie["name"],
        district_content_id=int(movie.get("id") or 0),
        district_movie_slug=movie.get("slug") or "",
        bms_event_group="",
        bms_event_code=movie.get("bms_code") or "",
        bms_movie_slug=movie.get("bms_slug") or "",
        watch_dates=dates,
        priority_dates=[d for d in sorted(watch.get("priority") or []) if d in dates],
        languages=[],
        sites=sites_for(movie, venue),
        end_at=last_day.replace(hour=23, minute=59, second=59, tzinfo=IST),
    )
    if venue is None:
        changes.update(any_theatre=True, venue_name="any theatre in Bengaluru", venue_map=watch.get("venue_map") or {})
    else:
        changes.update(
            venue_name=venue["name"], district_cinema_id=int(venue.get("district_id") or 0),
            district_slug=venue.get("district_slug") or "", bms_code=venue.get("bms_code") or "",
            bms_slug=venue.get("bms_slug") or "",
        )
    return replace(cfg, **changes)
