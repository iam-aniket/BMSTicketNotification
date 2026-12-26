"""Turn scan results into notifications; escalation and acknowledgement handling."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from . import messages as msg
from .config import Config
from .models import Notification, SiteResult
from .state import date_state, parse_ts, site_state, ts


def _health(cfg: Config, state: dict, res: SiteResult, now: datetime) -> List[Notification]:
    ss = site_state(state, res.site)
    out: List[Notification] = []
    if not res.ok:
        ss["consecutive_failures"] += 1
        sig = (res.error or "unknown").split(":")[0]  # category: blocked / fetch / parse
        if ss["consecutive_failures"] >= cfg.fail_cycles_before_alert and (
            not ss["degraded_alerted"] or ss["last_error_sig"] != sig
        ):
            out.append(msg.degraded(res.site, res.error or "unknown", ss["consecutive_failures"],
                                    has_other=len(cfg.sites) > 1))
            ss["degraded_alerted"] = True
            ss["last_error_sig"] = sig
        return out
    if ss["degraded_alerted"]:
        out.append(msg.recovered(res.site))
    ss.update(consecutive_failures=0, degraded_alerted=False, last_error_sig=None, last_ok_at=ts(now))
    ss["open_dates"] = list(res.open_dates)
    return out


def detect(cfg: Config, state: dict, results: Dict[str, SiteResult], now: datetime) -> List[Notification]:
    out: List[Notification] = []
    for res in results.values():
        out += _health(cfg, state, res, now)

    today = now.strftime("%Y-%m-%d")
    for d in cfg.watch_dates:
        if d < today:
            continue
        checked = {s: r.shows_by_date[d] for s, r in results.items() if r.ok and d in r.shows_by_date}
        if not checked:
            continue
        found = {s: shows for s, shows in checked.items() if shows}
        ds = date_state(state, d)
        if not found:
            if cfg.any_theatre:
                continue
            if not ds["alerted"] and not ds["published_fyi"]:
                out.append(msg.date_published(cfg, d, checked.keys()))
                ds["published_fyi"] = True
            continue

        shows = [s for v in found.values() for s in v]
        keys = sorted({s.key for s in shows})
        if not ds["alerted"]:
            escalate = cfg.is_priority(d)
            out.append(msg.opened(cfg, d, found, escalate))
            ds.update(alerted=True, first_seen_at=ts(now), sites_confirmed=sorted(found), formats=keys)
            if cfg.any_theatre:
                ds["theatres"] = sorted({s.cinema_key for s in shows})
            if escalate:
                ds["escalation"] = {
                    "active": True, "started_at": ts(now), "last_sent_at": ts(now), "count": 1, "acked_at": None,
                }
            continue

        new_keys = [k for k in keys if k not in ds["formats"]]
        if cfg.any_theatre:
            # Theatres join one by one across the city: one silent message per date and cycle.
            known = set(ds.get("theatres") or [])
            fresh = [s for s in shows if s.cinema_key not in known or s.key in new_keys]
            if fresh:
                out.append(msg.more_theatres(cfg, d, fresh, new_keys, known))
                ds["theatres"] = sorted(known | {s.cinema_key for s in fresh})
                ds["formats"] = sorted(set(ds["formats"]) | set(new_keys))
            ds["sites_confirmed"] = sorted(set(ds["sites_confirmed"]) | set(found))
            continue
        if new_keys:
            out.append(msg.new_formats(cfg, d, new_keys, shows))
            ds["formats"] = sorted(set(ds["formats"]) | set(new_keys))
        for site in sorted(set(found) - set(ds["sites_confirmed"])):
            out.append(msg.also_live(cfg, d, site, len(found[site])))
            ds["sites_confirmed"] = sorted(set(ds["sites_confirmed"]) | {site})
    return out


def _active_escalations(state: dict) -> List[Tuple[str, dict]]:
    return [
        (d, ds["escalation"])
        for d, ds in sorted((state.get("dates") or {}).items())
        if (ds.get("escalation") or {}).get("active") and not ds["escalation"].get("acked_at")
    ]


def _interval(cfg: Config, esc: dict, now: datetime) -> float:
    started = parse_ts(esc.get("started_at")) or now
    fast = now - started < timedelta(minutes=cfg.escalation_fast_phase_min)
    return cfg.escalation_repeat_s if fast else cfg.escalation_slow_repeat_s


def due_reminders(cfg: Config, state: dict, now: datetime) -> List[Notification]:
    out: List[Notification] = []
    today = now.strftime("%Y-%m-%d")
    for d, esc in _active_escalations(state):
        if d < today:
            esc["active"] = False  # the show date is over
            continue
        last = parse_ts(esc.get("last_sent_at")) or now
        if (now - last).total_seconds() >= _interval(cfg, esc, now) - 5:
            esc["count"] = int(esc.get("count") or 0) + 1
            esc["last_sent_at"] = ts(now)
            out.append(msg.reminder(cfg, d, esc["count"], state["dates"][d].get("formats") or []))
    return out


def seconds_to_next_reminder(cfg: Config, state: dict, now: datetime) -> Optional[float]:
    waits = []
    for _, esc in _active_escalations(state):
        last = parse_ts(esc.get("last_sent_at")) or now
        waits.append(max(0.0, _interval(cfg, esc, now) - (now - last).total_seconds()))
    return min(waits) if waits else None


def _resolve_ack_dates(state: dict, arg: str) -> List[str]:
    active = [d for d, _ in _active_escalations(state)]
    arg = (arg or "").strip().lower()
    if not arg or arg == "all":
        return active
    return [d for d in active if d == arg or d.endswith(f"-{arg.zfill(2)}")]


COMMANDS = ("status", "check", "new", "pause", "resume", "stop", "cancel", "help")
BUTTON_COMMANDS = COMMANDS + ("stopnow",)  # the confirm button only: typing /stop always asks first


def _command(text: str) -> Tuple[str, str]:
    """'/check@AniBmsBot now' -> ('check', 'now'); non-commands -> ('', '')."""
    if not text.startswith("/"):
        return "", ""
    head, _, rest = text.partition(" ")
    return head[1:].split("@", 1)[0].lower(), rest.strip()


def apply_updates(
    state: dict, updates: List[dict], allowed_chats: List[str], now: datetime
) -> Tuple[List[Notification], List[str], List[str]]:
    """Process Telegram updates from allowed chats.

    Returns (immediate replies, callback_query_ids_to_answer, requested commands), where
    commands are unique names from BUTTON_COMMANDS for the runner to handle. Setup buttons ("w:...")
    and plain text are left to wizard.events().
    """
    replies: List[Notification] = []
    callbacks: List[str] = []
    commands: List[str] = []

    def want(cmd: str) -> None:
        if cmd not in commands:
            commands.append(cmd)

    tg = state.setdefault("telegram", {"offset": 0})
    allowed = {str(c).strip() for c in allowed_chats}
    for upd in updates:
        tg["offset"] = max(int(tg.get("offset") or 0), int(upd.get("update_id", 0)) + 1)
        cq = upd.get("callback_query")
        if cq:
            chat = str(((cq.get("message") or {}).get("chat") or {}).get("id", ""))
            if chat not in allowed:
                continue
            callbacks.append(str(cq.get("id")))
            data = str(cq.get("data") or "")
            if data.startswith("ack:"):
                dates = _resolve_ack_dates(state, data[4:])
                _ack(state, dates, now)
                replies.append(msg.ack_confirm(dates))
            elif data.startswith("cmd:") and data[4:] in BUTTON_COMMANDS:
                want(data[4:])
            continue
        message = upd.get("message") or {}
        chat = str((message.get("chat") or {}).get("id", ""))
        if chat not in allowed:
            continue
        cmd, arg = _command(str(message.get("text") or "").strip())
        if not cmd:
            continue
        if cmd == "ack":
            dates = _resolve_ack_dates(state, arg)
            _ack(state, dates, now)
            replies.append(msg.ack_confirm(dates))
        elif cmd in COMMANDS:
            want(cmd)
        else:  # /start or anything unknown
            want("help")
    return replies, callbacks, commands


def _ack(state: dict, dates: List[str], now: datetime) -> None:
    for d in dates:
        esc = state["dates"][d]["escalation"]
        esc["acked_at"] = ts(now)
        esc["active"] = False


def heartbeat_due(cfg: Config, state: dict, now: datetime) -> bool:
    return now.hour >= cfg.heartbeat_hour_ist and state.get("last_heartbeat_date") != now.strftime("%Y-%m-%d")
