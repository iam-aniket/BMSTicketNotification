"""Telegram message builders (HTML parse mode)."""

from __future__ import annotations

from datetime import datetime
from html import escape
from typing import Dict, Iterable, List, Optional

from .config import Config
from .models import SITE_LABELS, Notification, Show

MAX_LEN = 3900  # Telegram hard limit is 4096 chars


def fmt_date(d: str) -> str:
    return datetime.strptime(d, "%Y-%m-%d").strftime("%a, %d %b")


def compact_dates(dates: Iterable[str]) -> str:
    """['2026-12-11','2026-12-12','2026-12-13','2026-12-16'] -> '11–13, 16 Dec'."""
    ds = sorted({datetime.strptime(d, "%Y-%m-%d") for d in dates})
    if not ds:
        return "none"
    runs: List[List[datetime]] = [[ds[0]]]
    for d in ds[1:]:
        if (d - runs[-1][-1]).days == 1 and d.month == runs[-1][-1].month:
            runs[-1].append(d)
        else:
            runs.append([d])
    out = []
    for i, run in enumerate(runs):
        label = f"{run[0].day}" if len(run) == 1 else f"{run[0].day}–{run[-1].day}"
        nxt_month = runs[i + 1][0].month if i + 1 < len(runs) else None
        if nxt_month != run[-1].month:
            label += f" {run[-1].strftime('%b')}"
        out.append(label)
    return ", ".join(out)


def _trim(text: str) -> str:
    if len(text) <= MAX_LEN:
        return text
    cut = text.rfind("\n", 0, MAX_LEN - 20)  # cut on a line boundary so HTML tags stay balanced
    return text[: cut if cut > 0 else MAX_LEN - 20] + "\n…(truncated)"


def booking_buttons(cfg: Config, d: str, ack: bool) -> List[List[Dict[str, str]]]:
    rows = [[
        {"text": "🎟 Book on District", "url": cfg.district_url(d)},
        {"text": "🎟 Book on BookMyShow", "url": cfg.bms_url(d)},
    ]]
    if ack:
        rows.append([{"text": "✅ Acknowledge (stop reminders)", "callback_data": f"ack:{d}"}])
    return rows


def render_shows(shows: List[Show]) -> str:
    """Group shows by format key; merge the same session seen on both sites (prefer seat data)."""
    groups: Dict[str, Dict[str, Show]] = {}
    for s in shows:
        slot = groups.setdefault(s.key, {})
        cur = slot.get(s.sort_key or s.time)
        if cur is None or (cur.seats_total is None and s.seats_total is not None):
            slot[s.sort_key or s.time] = s
    lines = []
    for key in sorted(groups):
        items = [groups[key][k] for k in sorted(groups[key])]
        prices = [s.min_price for s in items if s.min_price]
        price = f" — from ₹{min(prices):,.0f}" if prices else ""
        times = []
        for s in items:
            seats = f" ({s.seats_avail}/{s.seats_total} left)" if s.seats_total else ""
            times.append(f"{escape(s.time)}{seats}")
        lines.append(f"• <b>{escape(key)}</b>{price}\n   " + " · ".join(times))
    return "\n".join(lines)


def _sites(sites: Iterable[str]) -> str:
    return " + ".join(SITE_LABELS.get(s, s) for s in sorted(sites))


def opened(cfg: Config, d: str, shows_by_site: Dict[str, List[Show]], escalate: bool) -> Notification:
    shows = [s for v in shows_by_site.values() for s in v]
    star = " ⭐ PRIORITY" if cfg.is_priority(d) else ""
    text = (
        f"🎬🚨 <b>{escape(cfg.movie_name)} — TICKETS OPEN!</b>\n"
        f"📍 {escape(cfg.venue_name)}\n"
        f"📅 <b>{fmt_date(d)}</b>{star}\n"
        f"🔎 Seen on: {_sites(shows_by_site)}\n\n"
        f"{render_shows(shows)}"
    )
    if escalate:
        text += "\n\n<i>Reminders repeat until you tap Acknowledge or send /ack.</i>"
    return Notification("OPENED", _trim(text), buttons=booking_buttons(cfg, d, escalate), date=d)


def new_formats(cfg: Config, d: str, new_keys: List[str], shows: List[Show]) -> Notification:
    fresh = [s for s in shows if s.key in set(new_keys)]
    text = (
        f"🆕 <b>New format for {escape(cfg.movie_name)}</b> on <b>{fmt_date(d)}</b>\n"
        f"📍 {escape(cfg.venue_name)}\n\n{render_shows(fresh)}"
    )
    return Notification("NEW_FORMAT", _trim(text), buttons=booking_buttons(cfg, d, False), date=d)


def also_live(cfg: Config, d: str, site: str, count: int) -> Notification:
    text = f"✔️ {fmt_date(d)}: also live on <b>{SITE_LABELS.get(site, site)}</b> ({count} shows)."
    return Notification("ALSO_LIVE", text, silent=True, buttons=booking_buttons(cfg, d, False), date=d)


def date_published(cfg: Config, d: str, sites: Iterable[str]) -> Notification:
    text = (
        f"👀 {escape(cfg.venue_name)} published <b>{fmt_date(d)}</b> on {_sites(sites)}, "
        f"but no {escape(cfg.movie_name)} shows yet. Still watching."
    )
    return Notification("DATE_PUBLISHED", text, silent=True, date=d)


def reminder(cfg: Config, d: str, count: int, formats: List[str]) -> Notification:
    fmts = ", ".join(escape(f) for f in formats) or "see site"
    text = (
        f"🚨 <b>REMINDER #{count}</b> — {escape(cfg.movie_name)} is OPEN for "
        f"<b>{fmt_date(d)}</b> ⭐ at {escape(cfg.venue_name)}\nFormats: {fmts}\n"
        f"Tap ✅ Acknowledge or send /ack to stop."
    )
    return Notification("REMINDER", text, buttons=booking_buttons(cfg, d, True), date=d)


def degraded(site: str, reason: str, failures: int) -> Notification:
    text = (
        f"⚠️ <b>{SITE_LABELS.get(site, site)} checks failing</b> ({failures} cycles in a row)\n"
        f"<code>{escape(reason[:300])}</code>\nThe other site is still being checked."
    )
    return Notification("SITE_DEGRADED", text)


def recovered(site: str) -> Notification:
    return Notification("SITE_RECOVERED", f"✅ {SITE_LABELS.get(site, site)} checks are working again.", silent=True)


def started(cfg: Config) -> Notification:
    pri = compact_dates(cfg.priority_dates)
    text = (
        f"🟢 <b>Monitor started</b>: {escape(cfg.movie_name)} at {escape(cfg.venue_name)}\n"
        f"Dates: {compact_dates(cfg.watch_dates)} (priority: {pri})\n"
        f"Sites: {_sites(cfg.sites)} · every {cfg.scrape_every_s // 60} min"
    )
    return Notification("INFO", text, silent=True)


def ended(cfg: Config, disabled: bool) -> Notification:
    tail = "Workflow disabled." if disabled else "Disable the workflow or stop the process."
    return Notification("INFO", f"🏁 Monitoring window is over. {tail}", silent=True)


def ack_confirm(dates: List[str]) -> Notification:
    if not dates:
        return Notification("INFO", "Nothing to acknowledge right now.", silent=True)
    return Notification("INFO", f"✅ Acknowledged {', '.join(fmt_date(d) for d in dates)} — reminders stopped.", silent=True)


def heartbeat(cfg: Config, state: dict, now: datetime) -> Notification:
    lines = [f"💓 <b>Monitor alive</b> — {now.strftime('%d %b %H:%M')} IST"]
    for site in cfg.sites:
        ss = (state.get("sites") or {}).get(site) or {}
        ok_at = ss.get("last_ok_at")
        status = "⚠️ failing" if ss.get("degraded_alerted") else "ok"
        last = ok_at[11:16] if ok_at else "never"
        lines.append(
            f"• {SITE_LABELS.get(site, site)}: {status}, last ok {last}, Nexus open dates: "
            f"{compact_dates(ss.get('open_dates') or [])}"
        )
    opened_dates = [d for d, ds in sorted((state.get("dates") or {}).items()) if ds.get("alerted")]
    pending = [
        d for d, ds in sorted((state.get("dates") or {}).items())
        if (ds.get("escalation") or {}).get("active") and not ds["escalation"].get("acked_at")
    ]
    lines.append(f"🎬 Opened so far: {compact_dates(opened_dates) if opened_dates else 'none yet'}")
    if pending:
        lines.append(f"🔔 Awaiting /ack: {compact_dates(pending)}")
    return Notification("HEARTBEAT", "\n".join(lines), silent=True)
