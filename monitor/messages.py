"""Telegram message builders (HTML parse mode)."""

from __future__ import annotations

from datetime import datetime
from html import escape
from typing import Dict, Iterable, List, Optional, Set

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
    rows = [[{"text": f"🎟 Book on {SITE_LABELS[s]}", "url": cfg.booking_url(s, d)} for s in cfg.sites]]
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


def render_theatres(shows: List[Show], limit: int = 25) -> str:
    """Any-theatre alerts: one line per theatre, most shows first."""
    by_cinema: Dict[str, List[Show]] = {}
    for s in shows:
        by_cinema.setdefault(s.cinema_key, []).append(s)
    rows = []
    for group in by_cinema.values():
        name = next((s.cinema for s in group if s.site == "district"), group[0].cinema)
        count = len({s.sort_key or s.time for s in group})
        labels = ", ".join(sorted({s.format_label for s in group}))
        rows.append((-count, name, f"• <b>{escape(name)}</b>: {escape(labels)} · {count} show{'s' if count != 1 else ''}"))
    lines = [line for _, _, line in sorted(rows)]
    if len(lines) > limit:
        lines = lines[:limit] + [f"…and {len(lines) - limit} more theatres"]
    return "\n".join(lines)


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def _sites(sites: Iterable[str]) -> str:
    return " + ".join(SITE_LABELS.get(s, s) for s in sorted(sites))


def opened(cfg: Config, d: str, shows_by_site: Dict[str, List[Show]], escalate: bool) -> Notification:
    shows = [s for v in shows_by_site.values() for s in v]
    star = " ⭐ PRIORITY" if cfg.is_priority(d) else ""
    where = escape(cfg.venue_name)
    if cfg.any_theatre:
        where = f"{_count(len({s.cinema_key for s in shows}), 'theatre')} in Bengaluru so far"
    text = (
        f"🎬🚨 <b>{escape(cfg.movie_name)} — TICKETS OPEN!</b>\n"
        f"📍 {where}\n"
        f"📅 <b>{fmt_date(d)}</b>{star}\n"
        f"🔎 Seen on: {_sites(shows_by_site)}\n\n"
        f"{render_theatres(shows) if cfg.any_theatre else render_shows(shows)}"
    )
    if escalate:
        text += "\n\n<i>Reminders repeat until you tap Acknowledge or send /ack.</i>"
    return Notification("OPENED", _trim(text), buttons=booking_buttons(cfg, d, escalate), date=d)


def more_theatres(cfg: Config, d: str, fresh: List[Show], new_keys: List[str], known: Set[str]) -> Notification:
    added = len({s.cinema_key for s in fresh} - known)
    what = [_count(added, "more theatre")] if added else []
    if new_keys:
        what.append("new formats: " + ", ".join(escape(k) for k in new_keys))
    text = f"➕ <b>{escape(cfg.movie_name)}</b>, {fmt_date(d)}: {'; '.join(what)}\n\n{render_theatres(fresh)}"
    return Notification("MORE_THEATRES", _trim(text), silent=True, buttons=booking_buttons(cfg, d, False), date=d)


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


def degraded(site: str, reason: str, failures: int, has_other: bool = True) -> Notification:
    text = (
        f"⚠️ <b>{SITE_LABELS.get(site, site)} checks failing</b> ({failures} cycles in a row)\n"
        f"<code>{escape(reason[:300])}</code>\n"
        + ("The other site is still being checked." if has_other else "I'll keep retrying.")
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


NEW = {"text": "🎬 New watch", "callback_data": "cmd:new"}
PAUSE = {"text": "⏸ Pause", "callback_data": "cmd:pause"}
RESUME = {"text": "▶️ Resume", "callback_data": "cmd:resume"}
STOP = {"text": "⏹ Stop completely", "callback_data": "cmd:stop"}
RESTART_HELP = (
    "To start again, open GitHub → Actions → “Doomsday ticket monitor”, tap <b>Enable workflow</b>, "
    "then <b>Run workflow</b>."
)


def ended(cfg: Config) -> Notification:
    text = (
        f"🏁 The watch for <b>{escape(cfg.movie_name)}</b> is over: its last date has passed. What next?\n"
        f"<i>If you don't pick anything, the bot stops itself in {cfg.idle_stop_hours} hours.</i>"
    )
    return Notification("INFO", text, silent=True, buttons=[[NEW], [STOP]])


def paused() -> Notification:
    return Notification("INFO", "⏸ <b>Paused.</b> No checks and no alerts until you resume.", silent=True,
                        buttons=[[RESUME], [STOP]])


def resumed() -> Notification:
    return Notification("INFO", "▶️ <b>Resumed.</b> Checking again now.", silent=True)


def not_watching() -> Notification:
    return Notification("INFO", "There's no active watch right now.", silent=True, buttons=[[NEW], [STOP]])


def confirm_stop() -> Notification:
    text = (
        "⏹ <b>Stop completely?</b>\nThis shuts down the monitor and the watchdog. The bot can't hear you after "
        f"that. {RESTART_HELP}\n\nTo stop only the checks and alerts, use Pause."
    )
    return Notification("INFO", text, silent=True, buttons=[
        [{"text": "⏹ Yes, stop completely", "callback_data": "cmd:stopnow"}], [PAUSE],
    ])


def stopped(auto: bool, disabled: bool) -> Notification:
    why = " because no new watch was picked" if auto else ""
    warn = "" if disabled else (
        "\n⚠️ GitHub didn't confirm switching the workflows off. They won't check anything, but please disable "
        "“Doomsday ticket monitor” and “Watchdog” under GitHub → Actions."
    )
    return Notification("INFO", f"⏹ <b>Stopped</b>{why}. {RESTART_HELP}{warn}", silent=True)


def restarted() -> Notification:
    return Notification("INFO", "🟢 <b>The bot is running again.</b>", silent=True)


def loading() -> Notification:
    return Notification("INFO", "⏳ Loading the movie list…", silent=True)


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
    paused_at = parse_ts(state.get("paused_at"))
    lines = [
        f"{header} — {escape(cfg.movie_name)}",
        f"📍 {escape(cfg.venue_name)}",
        f"🕒 Last check: {_ago(parse_ts(state.get('last_scrape_at')), now)}",
    ]
    if paused_at:
        lines.insert(0, f"⏸ <b>PAUSED</b> since {paused_at.strftime('%d %b %H:%M')} IST: no checks, no alerts\n")
    elif next_check is not None:
        lines.append(f"⏭ Next check: ~{next_check.strftime('%H:%M')} IST")
    health = []
    for site in cfg.sites:
        ss = sites.get(site) or {}
        fails = int(ss.get("consecutive_failures") or 0)
        mark = "✅" if not fails else f"⚠️ failing ({fails}×)"
        health.append(f"{SITE_LABELS.get(site, site)} {mark}")
    lines.append("🌐 " + " · ".join(health))
    lines.append(f"🗓 Dates on sale: {compact_dates(published) if published else 'none yet'}"
                 if cfg.any_theatre else
                 f"🗓 Theatre has published: {compact_dates(published) if published else 'unknown yet'}")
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
            if ds.get("theatres"):
                fmts = f"{_count(len(ds['theatres']), 'theatre')}, {_count(len(ds.get('formats') or []), 'format')}"
            bell = " 🔔 awaiting /ack" if esc.get("active") and not esc.get("acked_at") else ""
            lines.append(f"🎬 <b>{fmt_date(d)}</b>{star}: OPEN — {fmts}{bell}")
        elif d in published:
            lines.append(f"👀 {fmt_date(d)}{star}: date published, movie not listed yet")
        else:
            lines.append(f"⏳ {fmt_date(d)}{star}: not open yet")
    buttons = [[RESUME] if paused_at else [{"text": "🔄 Check now", "callback_data": "cmd:check"}, PAUSE], [NEW, STOP]]
    return Notification(kind, _trim("\n".join(lines)), silent=True, buttons=buttons)


def help_text() -> Notification:
    text = (
        "🤖 <b>Ticket monitor</b>\n"
        "/new — choose another movie, theatre and week\n"
        "/status — current status for every watched date (no new site check)\n"
        "/check — check District + BookMyShow right now (max once a minute)\n"
        "/ack — stop reminders for all dates · /ack 25 — just one date\n"
        "/pause and /resume — stop and restart checks and alerts\n"
        "/stop — shut the bot down completely (asks first)\n"
        "/help — this message\n\n"
        "Replies usually take a few seconds, or a few minutes while one GitHub run hands over to the next."
    )
    return Notification("INFO", text, silent=True, buttons=[[NEW, PAUSE], [STOP]])


def checking() -> Notification:
    return Notification("INFO", "🔍 Checking District + BookMyShow now…", silent=True)


def heartbeat(cfg: Config, state: dict, now: datetime) -> Notification:
    return status(cfg, state, now, header=f"💓 <b>Daily status</b> {now.strftime('%d %b')}", kind="HEARTBEAT")
