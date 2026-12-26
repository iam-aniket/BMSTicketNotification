"""Shared data structures and format normalisation."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

SITE_LABELS = {"district": "District", "bms": "BookMyShow"}

# Premium experiences / screen classes worth distinguishing in alerts. Order matters for display.
_EXPERIENCES = [
    ("IMAX", r"\bimax\b"),
    ("4DX", r"\b4\s*dx\b"),
    ("SCREENX", r"\bscreen\s*x\b"),
    ("ICE", r"\bice\b"),
    ("MX4D", r"\bmx4d\b"),
    ("DOLBY CINEMA", r"\bdolby\s+cinema\b"),
    ("ONYX", r"\bonyx\b"),
    ("PXL", r"\bp\s*\[?\s*xl\s*\]?\b"),
    ("EPIQ", r"\bepiq\b"),
]
_CLASSES = [
    ("GOLD", r"\bgold\b"),
    ("LUXE", r"\bluxe\b"),
    ("INSIGNIA", r"\binsignia\b"),
    ("DIRECTOR'S CUT", r"\bdirector'?s\s*cut\b"),
    ("PLAYHOUSE", r"\bplayhouse\b"),
]


def canonical_format(fmt: str, screen: str = "", attrs: str = "") -> str:
    """Normalise site-specific format strings to a comparable label like '3D 4DX GOLD'."""
    blob = " ".join([fmt or "", screen or "", attrs or ""]).lower().replace("-", " ")
    dim = "3D" if re.search(r"\b3\s*d\b", blob) else "2D"
    parts = [dim]
    parts += [name for name, pat in _EXPERIENCES if re.search(pat, blob)]
    parts += [name for name, pat in _CLASSES if re.search(pat, blob)]
    return " ".join(parts)


@dataclass(frozen=True)
class Show:
    site: str
    date: str                 # YYYY-MM-DD
    time: str                 # "06:30 PM"
    fmt: str                  # raw site format, e.g. "MS INFINITY VISION 4DX-3D"
    language: str
    screen: str = ""          # e.g. "AUDI 11 GOLD"
    attrs: str = ""           # BMS attributes, e.g. "GOLD"
    session_id: str = ""
    seats_avail: Optional[int] = None
    seats_total: Optional[int] = None
    min_price: Optional[float] = None
    sort_key: str = ""        # e.g. "2026-12-25T18:10" for ordering
    cinema: str = ""          # any-theatre mode only: theatre name
    cinema_key: str = ""      # ... and an id that is the same on both sites

    @property
    def format_label(self) -> str:
        return canonical_format(self.fmt, self.screen, self.attrs)

    @property
    def key(self) -> str:
        """Comparable format+language key used for NEW_FORMAT detection across sites."""
        return f"{self.format_label} · {(self.language or '?').strip().title()}"


@dataclass
class DatePage:
    """One fetched cinema page: which date it actually shows, open dates, and Doomsday shows."""
    requested: str
    actual: Optional[str]
    open_dates: List[str]
    shows: List[Show] = field(default_factory=list)

    @property
    def is_requested_open(self) -> bool:
        return self.actual == self.requested and self.requested in self.open_dates


@dataclass
class CityPage(DatePage):
    """A movie's city-wide page for one language (District) or format (BMS)."""
    variant: str = ""                                    # the language group / event code rendered
    variants: List[str] = field(default_factory=list)    # every one the movie has


@dataclass
class SiteResult:
    site: str
    ok: bool
    open_dates: List[str] = field(default_factory=list)
    shows_by_date: Dict[str, List[Show]] = field(default_factory=dict)  # only dates actually checked
    error: Optional[str] = None          # fatal error (no usable data this cycle)
    partial_errors: List[str] = field(default_factory=list)
    requests: int = 0


@dataclass
class Notification:
    kind: str                 # OPENED, NEW_FORMAT, ALSO_LIVE, DATE_PUBLISHED, SITE_DEGRADED, SITE_RECOVERED, REMINDER, HEARTBEAT, INFO
    text: str                 # Telegram HTML
    silent: bool = False
    buttons: List[List[Dict[str, str]]] = field(default_factory=list)
    date: Optional[str] = None
