"""Telegram message builders (HTML parse mode)."""

from __future__ import annotations

from datetime import datetime
from html import escape
from typing import Dict, Iterable, List, Optional

from .config import Config
from .models import SITE_LABELS, Notification, Show
from .state import parse_ts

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


def _ago(then: Optional[datetime], now: datetime) -> str:
    if then is None:
        return "never"
    secs = max(0, int((now - then).total_seconds()))
    rel = f"{secs}s ago" if secs < 90 else f"{secs // 60} min ago"
    return f"{then.strftime('%H:%M')} IST ({rel})"


def status(
    cfg: Config, state: dict, now: datetime, header: str = "📊 <b>Status</b>",
    next_check: Optional[datetime] = None, kind: str = "STATUS",
) -> Notification:
    """Per-date overview of the watch window plus site health (used by /status, /check, heartbeat)."""
    sites = state.get("sites") or {}
    dates = state.get("dates") or {}
    published = {d for site in cfg.sites for d in ((sites.get(site) or {}).get("open_dates") or [])}
    lines = [
        f"{header} — {escape(cfg.movie_name)} @ PVR Nexus",
        f"🕒 Last check: {_ago(parse_ts(state.get('last_scrape_at')), now)}",
    ]
    if next_check is not None:
        lines.append(f"⏭ Next check: ~{next_check.strftime('%H:%M')} IST")
    health = []
    for site in cfg.sites:
        ss = sites.get(site) or {}
        fails = int(ss.get("consecutive_failures") or 0)
        mark = "✅" if not fails else f"⚠️ failing ({fails}×)"
        health.append(f"{SITE_LABELS.get(site, site)} {mark}")
    lines.append("🌐 " + " · ".join(health))
    lines.append(f"🗓 Nexus has published: {compact_dates(published) if published else 'unknown yet'}")
    lines.append("")
    today = now.strftime("%Y-%m-%d")
    for d in cfg.watch_dates:
        if d < today:
            continue
        ds = dates.get(d) or {}
        esc = ds.get("escalation") or {}
        star = " ⭐" if cfg.is_priority(d) else ""
        if ds.get("alerted"):
            fmts = ", ".join(escape(f) for f in ds.get("formats") or []) or "on sale"
            bell = " 🔔 awaiting /ack" if esc.get("active") and not esc.get("acked_at") else ""
            lines.append(f"🎬 <b>{fmt_date(d)}</b>{star}: OPEN — {fmts}{bell}")
        elif d in published:
            lines.append(f"👀 {fmt_date(d)}{star}: date published, no Doomsday yet")
        else:
            lines.append(f"⏳ {fmt_date(d)}{star}: not open yet")
    buttons = [[{"text": "🔄 Check now", "callback_data": "cmd:check"}]]
    return Notification(kind, _trim("\n".join(lines)), silent=True, buttons=buttons)


def help_text() -> Notification:
    text = (
        "🤖 <b>Doomsday ticket monitor</b>\n"
        "/status — current status for every watched date (no new site check)\n"
        "/check — check District + BookMyShow right now (max once a minute)\n"
        "/ack — stop reminders for all dates · /ack 25 — just one date\n"
        "/help — this message\n\n"
        "Replies can take up to ~1 min (a bit longer when a GitHub run hands over to the next)."
    )
    return Notification("INFO", text, silent=True)


def checking() -> Notification:
    return Notification("INFO", "🔍 Checking District + BookMyShow now…", silent=True)


def heartbeat(cfg: Config, state: dict, now: datetime) -> Notification:
    return status(cfg, state, now, header=f"💓 <b>Daily status</b> {now.strftime('%d %b')}", kind="HEARTBEAT")
