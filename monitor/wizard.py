"""The /new setup: movie -> theatre (optional) -> week -> days and Start, using buttons and text.

Progress lives in state["setup"], so it survives the hand-over between GitHub runs. The watch that
is already running isn't touched until Start is tapped.
"""

from __future__ import annotations

import re
from datetime import date
from html import escape
from typing import Callable, List, Optional, Tuple

from .http import FetchError, ParseError
from .models import SITE_LABELS, Notification
from .titles import slugify
from .watch import PRIORITY_CHOICES, monday_of, priority_dates, sites_for, week_choices, week_days

PAGE = 8
PRIORITY_LABELS = {"weekend": "Fri–Sun", "all": "all days", "none": "none"}
Button = dict


def events(updates: List[dict], allowed_chats: List[str]) -> List[dict]:
    """Setup button taps and plain-text messages from allowed chats, in order."""
    allowed = {str(c).strip() for c in allowed_chats}
    out = []
    for upd in updates:
        cq = upd.get("callback_query") or {}
        message = cq.get("message") or upd.get("message") or {}
        chat = str((message.get("chat") or {}).get("id", ""))
        if chat not in allowed:
            continue
        data = str(cq.get("data") or "")
        text = str(message.get("text") or "").strip()
        if data.startswith("w:"):
            out.append({"chat": chat, "message_id": message.get("message_id"), "action": data[2:]})
        elif not cq and text and not text.startswith("/"):
            out.append({"chat": chat, "text": text})
    return out


def _btn(text: str, action: str) -> Button:
    return {"text": text, "callback_data": f"w:{action}"}


def _day(d: str, fmt: str = "%a %d") -> str:
    return date.fromisoformat(d).strftime(fmt)


def _short(name: str, limit: int = 48) -> str:
    name = re.sub(r"(, (Bengaluru|Bangalore))+$", "", name)
    return name if len(name) <= limit else name[: limit - 1] + "…"


CANCEL = _btn("✖️ Cancel", "x")


class Wizard:
    def __init__(self, state: dict, catalog, venue: dict, today: Callable[[], str]):
        self.state = state
        self.catalog = catalog
        self.venue = venue  # offered as "Keep ..."
        self.today = today

    @property
    def setup(self) -> Optional[dict]:
        return self.state.get("setup")

    def start(self) -> Notification:
        self.state["setup"] = {"step": "movie"}
        return self._movies("now", 0)

    def handle(self, event: dict) -> Tuple[Optional[Notification], Optional[dict]]:
        """Returns (screen to show, finished watch). Both None = the text wasn't meant for us."""
        if not self.setup:
            if "action" not in event:
                return None, None
            return self._screen("That setup is already finished. Send /new to start another one."), None
        try:
            if "text" in event:
                return self._text(event["text"]), None
            return self._action(event["action"])
        except (FetchError, ParseError):
            return self._screen(
                "⚠️ I couldn't load that list just now. Please try again in a minute"
                + (", or type the movie's full name." if self.setup["step"] == "movie" else "."),
                [[CANCEL]],
            ), None

    # -- input ---------------------------------------------------------------
    def _text(self, text: str) -> Notification:
        step = self.setup["step"]
        if step == "movie":
            return self._movie_text(text)
        if step == "theatre":
            found = self.catalog.search_theatres(text)
            if not found:
                return self._theatres(f"No Bengaluru theatre matches “{escape(text[:60])}”. Try another word.")
            return self._screen(
                "📍 <b>Which theatre?</b>\nTap one, or type another name.",
                [[_btn(_short(t["name"]), f"th:{t['key']}")] for t in found] + [[_btn("⬅️ Back", "back:theatre"), CANCEL]],
            )
        return self._weeks() if step == "week" else self._confirm()

    def _movie_text(self, text: str) -> Notification:
        link = re.search(r"/([a-z0-9\-]+)-MV(\d+)", text)
        if link:
            movie = self.catalog.movie(link.group(2))
            if not movie:
                name = re.sub(r"-movie-tickets.*$", "", link.group(1)).replace("-", " ").title()
                movie = {"id": link.group(2), "name": name,
                         "slug": f"{slugify(name)}-movie-tickets-in-bengaluru-MV{link.group(2)}"}
            return self._pick_movie(movie)
        link = re.search(r"/([a-z0-9\-]+)(?:/buytickets)?/(ET\d{8})", text)
        if link:
            name = link.group(1).replace("-", " ").title()
            movie = dict(self.catalog.movie_named(name) or {"name": name})
            return self._pick_movie({**movie, "bms_code": link.group(2), "bms_slug": link.group(1)})
        if "://" in text:
            return self._screen("I can only read movie links from District or BookMyShow. You can also type the name.",
                                [[CANCEL]])
        self.setup["typed"] = " ".join(text.split())[:80]
        as_typed = [_btn(f"✏️ Use “{_short(self.setup['typed'], 30)}” as typed", "typed")]
        note = "Not in the list? Use the name as typed (spell it exactly as the sites do)."
        try:
            found = self.catalog.search_movies(text)
        except (FetchError, ParseError):
            found, note = [], "The movie list isn't loading, but you can use the name as typed."
        rows = [[self._movie_button(m)] for m in found]
        return self._screen(f"🎬 <b>Which movie?</b>\n{note}", rows + [as_typed, [_btn("⬅️ Back", "pg:now:0"), CANCEL]])

    def _action(self, action: str) -> Tuple[Optional[Notification], Optional[dict]]:
        name, _, arg = action.partition(":")
        s = self.setup
        if name == "x":
            self.state["setup"] = None
            return self._screen("Setup cancelled. Nothing was changed."), None
        if name == "pg":
            s["step"] = "movie"
            kind, _, page = arg.partition(":")
            return self._movies(kind, int(page or 0)), None
        if name == "mv":
            movie = self.catalog.movie(arg)
            return (self._pick_movie(movie) if movie else self._movies("now", 0)), None
        if name == "typed" and s.get("typed"):
            return self._pick_movie({"name": s["typed"]}), None
        if not s.get("movie"):
            return self._movies("now", 0), None

        if name == "keep":
            return self._pick_theatre(self.venue), None
        if name == "th":
            theatre = self.catalog.theatre(arg)
            return (self._pick_theatre(theatre) if theatre else self._theatres()), None
        if name == "any":
            return self._pick_any(), None
        if name == "back" and arg == "theatre" or "venue" not in s:
            return self._theatres(), None

        if name == "wk":
            s.update(step="days", monday=arg, days=week_days(arg, self.today()), pri=s.get("pri") or "weekend")
        elif name == "back" and arg == "week" or not s.get("monday"):
            return self._weeks(), None
        elif name == "day" and arg in week_days(s["monday"], self.today()):
            s["days"] = sorted(set(s["days"]) ^ {arg})
        elif name == "pri":
            s["pri"] = PRIORITY_CHOICES[(PRIORITY_CHOICES.index(s["pri"]) + 1) % len(PRIORITY_CHOICES)]
        elif name == "ok":
            return self._finish()
        return self._confirm(), None

    # -- choices -------------------------------------------------------------
    def _pick_movie(self, movie: dict) -> Notification:
        self.state["setup"] = {
            "step": "theatre",
            "movie": {k: movie[k] for k in ("id", "name", "slug", "release", "bms_code", "bms_slug") if movie.get(k)},
        }
        return self._theatres()

    def _pick_theatre(self, theatre: dict) -> Notification:
        self.setup["venue"] = {k: v for k, v in theatre.items() if k != "key"}
        return self._weeks()

    def _pick_any(self) -> Notification:
        movie = self.setup["movie"]
        if not movie.get("bms_code"):
            event = self.catalog.bms_event(movie["name"])
            if event:
                movie.update(bms_code=event["code"], bms_slug=event["slug"])
        if not sites_for(movie, None):
            return self._theatres("Neither site lists this movie yet, so I can't check every theatre. Please pick one.")
        self.setup["venue"] = None
        return self._weeks()

    def _finish(self) -> Tuple[Notification, Optional[dict]]:
        s, today = self.setup, self.today()
        days = [d for d in s["days"] if d >= today]
        if not days:
            return self._confirm("⚠️ Pick at least one day first."), None
        watch = {"movie": s["movie"], "venue": s["venue"], "dates": days, "priority": priority_dates(days, s["pri"])}
        if s["venue"] is None:
            watch["venue_map"] = {
                t["bms_code"]: t["key"] for t in self.catalog.theatres() if t["bms_code"] and t["district_id"]
            }
        self.state["setup"] = None
        return self._screen(f"✅ <b>Saved.</b>\n{self._summary(s, days)}"), watch

    # -- screens -------------------------------------------------------------
    @staticmethod
    def _screen(text: str, buttons: Optional[List[List[Button]]] = None) -> Notification:
        return Notification("SETUP", text, silent=True, buttons=buttons or [])

    @staticmethod
    def _movie_button(m: dict) -> Button:
        when = f" · {_day(m['release'], '%d %b')}" if m.get("kind") == "soon" and m.get("release") else ""
        return _btn(_short(m["name"], 40) + when, f"mv:{m['id']}")

    def _movies(self, kind: str, page: int) -> Notification:
        kind = "soon" if kind == "soon" else "now"
        try:
            movies = self.catalog.movies(kind)
        except (FetchError, ParseError):
            return self._screen("🎬 <b>New watch: which movie?</b>\nThe movie list isn't loading right now. "
                                "Type the movie's full name instead.", [[CANCEL]])
        page = max(0, min(page, (len(movies) - 1) // PAGE))
        rows = [[self._movie_button(m)] for m in movies[page * PAGE:(page + 1) * PAGE]]
        nav = []
        if page:
            nav.append(_btn("◀️ Previous", f"pg:{kind}:{page - 1}"))
        if (page + 1) * PAGE < len(movies):
            nav.append(_btn("More ▶️", f"pg:{kind}:{page + 1}"))
        other = _btn("🔜 Upcoming", "pg:soon:0") if kind == "now" else _btn("🎬 Now showing", "pg:now:0")
        title = "Now showing" if kind == "now" else "Upcoming"
        return self._screen(
            f"🎬 <b>New watch: which movie?</b>\n{title} in Bengaluru. Tap one, type part of its name, "
            "or paste a District or BookMyShow link.",
            rows + ([nav] if nav else []) + [[other, CANCEL]],
        )

    def _theatres(self, note: str = "") -> Notification:
        self.setup["step"] = "theatre"
        movie = self.setup["movie"]
        rows = [[_btn(f"📍 Keep {_short(self.venue['name'], 40)}", "keep")]]
        if movie.get("id") or movie.get("bms_code"):
            rows.append([_btn("🌆 Skip: any theatre in Bengaluru", "any")])
        return self._screen(
            (f"{note}\n\n" if note else "")
            + f"🎬 {escape(movie['name'])}\n\n📍 <b>Which theatre?</b>\nTap a button, or type part of a name "
            "such as “orion”.",
            rows + [[_btn("⬅️ Movie", "pg:now:0"), CANCEL]],
        )

    def _weeks(self) -> Notification:
        self.setup["step"] = "week"
        today, release = self.today(), self.setup["movie"].get("release")
        this_week = monday_of(date.fromisoformat(today)).isoformat()
        rows = []
        for monday in week_choices(today, release):
            days = week_days(monday, today)
            label = f"{_day(days[0], '%d %b')} – {_day(days[-1], '%d %b')}" if len(days) > 1 else _day(days[0], "%d %b")
            if monday == this_week:
                label = f"This week · {label}"
            if release in days:
                label += " · 🎬 release"
            rows.append([_btn(label, f"wk:{monday}")])
        return self._screen(
            f"{self._summary(self.setup)}\n\n📅 <b>Which week?</b> (Monday–Sunday)",
            rows + [[_btn("⬅️ Theatre", "back:theatre"), CANCEL]],
        )

    def _confirm(self, note: str = "") -> Notification:
        s = self.setup
        s["step"] = "days"
        buttons = [_btn(f"{'✅' if d in s['days'] else '▫️'} {_day(d)}", f"day:{d}")
                   for d in week_days(s["monday"], self.today())]
        rows = [buttons[i:i + 4] for i in range(0, len(buttons), 4)]
        rows += [
            [_btn(f"⭐ Priority: {PRIORITY_LABELS[s['pri']]}", "pri")],
            [_btn("▶️ Start watching", "ok")],
            [_btn("⬅️ Week", "back:week"), CANCEL],
        ]
        return self._screen(
            (f"{note}\n\n" if note else "")
            + f"{self._summary(s, s['days'])}\n\nTap days to switch them on or off. Priority days (⭐) repeat the "
            "alert until you acknowledge it. Starting replaces the current watch.",
            rows,
        )

    @staticmethod
    def _summary(s: dict, days: Optional[List[str]] = None) -> str:
        venue = s["venue"]
        lines = [f"🎬 {escape(s['movie']['name'])}",
                 f"📍 {escape(_short(venue['name'], 80)) if venue else 'Any theatre in Bengaluru'}"]
        if days is not None:
            star = set(priority_dates(days, s["pri"]))
            lines.append("📅 " + (", ".join(_day(d, "%a %d %b") + (" ⭐" if d in star else "") for d in days) or "no days"))
        sites = sites_for(s["movie"], venue)
        lines.append("🌐 Checks " + " + ".join(SITE_LABELS[x] for x in sites)
                     + (" only" if len(sites) == 1 else ""))
        return "\n".join(lines)
