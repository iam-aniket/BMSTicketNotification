"""Load and validate config.yaml into a typed Config object."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

from .titles import title_matches

IST = timezone(timedelta(hours=5, minutes=30), name="IST")


@dataclass
class Config:
    movie_name: str
    name_regex: re.Pattern
    bms_event_group: str
    district_content_id: int
    venue_name: str
    bms_code: str
    bms_city: str
    bms_slug: str
    district_cinema_id: int
    district_slug: str
    watch_dates: List[str]
    priority_dates: List[str]
    languages: List[str]
    sites: List[str]
    scrape_every_s: int = 300
    jitter_s: int = 30
    request_gap_s: Tuple[float, float] = (3.0, 7.0)
    tick_s: int = 55
    escalation_repeat_s: int = 120
    escalation_fast_phase_min: int = 60
    escalation_slow_repeat_s: int = 900
    fail_cycles_before_alert: int = 3
    heartbeat_hour_ist: int = 9
    end_at: datetime = field(default_factory=lambda: datetime(2026, 12, 27, 23, 59, 59, tzinfo=IST))
    idle_stop_hours: int = 48
    # Set only for watches created with /new (see watch.py):
    match_title: str = ""              # exact-title matching instead of name_regex
    any_theatre: bool = False          # check the movie's city-wide pages instead of one theatre
    district_movie_slug: str = ""
    bms_event_code: str = ""
    bms_movie_slug: str = ""
    venue_map: Dict[str, str] = field(default_factory=dict)  # BMS venue code -> District cinema id

    def title_ok(self, title) -> bool:
        title = str(title or "")
        if self.match_title:
            return title_matches(self.match_title, title)
        return bool(self.name_regex.search(title))

    def is_priority(self, d: str) -> bool:
        return d in self.priority_dates

    def language_ok(self, lang: str) -> bool:
        if not self.languages:
            return True
        norm = (lang or "").strip().lower()
        # Unknown language: keep the show rather than risk missing an opening.
        return not norm or any(norm.startswith(l.lower()) for l in self.languages)

    def district_url(self, d: Optional[str] = None) -> str:
        base = f"https://www.district.in/movies/{self.district_slug}"
        return f"{base}?fromdate={d}" if d else base

    def bms_url(self, d: str) -> str:
        return (
            f"https://in.bookmyshow.com/cinemas/{self.bms_city}/{self.bms_slug}"
            f"/buytickets/{self.bms_code}/{d.replace('-', '')}"
        )

    def district_movie_url(self, d: str, language_group: str = "") -> str:
        group = f"frmtid={language_group}&" if language_group else ""
        return f"https://www.district.in/movies/{self.district_movie_slug}?{group}fromdate={d}"

    def bms_movie_url(self, d: str, event_code: str = "") -> str:
        return (
            f"https://in.bookmyshow.com/movies/{self.bms_city}/{self.bms_movie_slug or 'movie'}"
            f"/buytickets/{event_code or self.bms_event_code}/{d.replace('-', '')}"
        )

    def booking_url(self, site: str, d: str) -> str:
        if self.any_theatre:
            return self.district_movie_url(d) if site == "district" else self.bms_movie_url(d)
        return self.district_url(d) if site == "district" else self.bms_url(d)


def _iso(d) -> str:
    if isinstance(d, (date, datetime)):
        return d.strftime("%Y-%m-%d")
    s = str(d).strip()
    datetime.strptime(s, "%Y-%m-%d")  # validate
    return s


def parse_end_at(value) -> datetime:
    dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return dt if dt.tzinfo else dt.replace(tzinfo=IST)


def load_config(path: str | Path = "config.yaml") -> Config:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    movie, venue = raw["movie"], raw["venue"]
    cad, esc, health = raw.get("cadence", {}), raw.get("escalation", {}), raw.get("health", {})
    watch = sorted({_iso(d) for d in raw["dates"]["watch"]})
    priority = sorted({_iso(d) for d in raw["dates"].get("priority", [])})
    unknown = set(priority) - set(watch)
    if unknown:
        raise ValueError(f"priority dates not in watch list: {sorted(unknown)}")
    sites = [s.lower() for s in raw.get("sites", ["district", "bms"])]
    bad = set(sites) - {"district", "bms"}
    if bad:
        raise ValueError(f"unknown sites: {sorted(bad)}")
    gap = cad.get("request_gap_s", [3, 7])
    return Config(
        movie_name=movie["name"],
        name_regex=re.compile(movie.get("name_regex") or re.escape(movie["name"]), re.I),
        bms_event_group=str(movie.get("bms_event_group") or ""),
        district_content_id=int(movie.get("district_content_id") or 0),
        venue_name=venue["name"],
        bms_code=venue["bms"]["code"],
        bms_city=venue["bms"]["city"],
        bms_slug=venue["bms"]["slug"],
        district_cinema_id=int(venue["district"]["cinema_id"]),
        district_slug=venue["district"]["slug"],
        watch_dates=watch,
        priority_dates=priority,
        languages=list(raw.get("languages") or []),
        sites=sites,
        scrape_every_s=int(cad.get("scrape_every_s", 300)),
        jitter_s=int(cad.get("jitter_s", 30)),
        request_gap_s=(float(gap[0]), float(gap[1])),
        tick_s=int(cad.get("tick_s", 55)),
        escalation_repeat_s=int(esc.get("repeat_every_s", 120)),
        escalation_fast_phase_min=int(esc.get("fast_phase_min", 60)),
        escalation_slow_repeat_s=int(esc.get("slow_repeat_every_s", 900)),
        fail_cycles_before_alert=int(health.get("fail_cycles_before_alert", 3)),
        heartbeat_hour_ist=int(health.get("heartbeat_hour_ist", 9)),
        end_at=parse_end_at(raw.get("end_at", "2026-12-27T23:59:59+05:30")),
        idle_stop_hours=int(raw.get("idle_stop_hours", 48)),
    )


def expand_dates(spec: str) -> List[str]:
    """'2026-12-17..2026-12-20,2026-12-25' -> sorted list of ISO dates."""
    out: List[str] = []
    for part in [p.strip() for p in spec.split(",") if p.strip()]:
        if ".." in part:
            a, b = (datetime.strptime(x.strip(), "%Y-%m-%d").date() for x in part.split(".."))
            while a <= b:
                out.append(a.isoformat())
                a += timedelta(days=1)
        else:
            out.append(_iso(part))
    return sorted(set(out))
