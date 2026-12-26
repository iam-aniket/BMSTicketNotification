"""Dead-man watchdog, run by GitHub Actions on its own cron.

Reads state.json from the `state` branch (pushed by the monitor workflow) and sends a Telegram
alert when the monitor has stopped reporting: scheduled runs dropped, workflow disabled, or jobs
crashing before their first check.

    python -m monitor.watchdog --state state.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple

from .config import load_config
from .envfile import load_env_file
from .models import Notification
from .state import now_ist, parse_ts
from .telegram import Telegram, chat_ids_from_env
from .watch import apply_watch

STALE_MIN = 25          # 5-min scrape cadence + 10-min heartbeat push + slack
LOUD_UNTIL_MIN = 70     # loud alerts while the outage is fresh, then quieter reminders
QUIET_EVERY_MIN = 120


def evaluate(state: Optional[dict], now: datetime, end_at: datetime) -> Tuple[Optional[str], bool]:
    """Return (problem text or None, silent?)."""
    if now > end_at:
        return None, True
    if state is None:
        return "has never reported (no state on the `state` branch)", False
    if state.get("stopped_at") or state.get("idle_since"):
        return None, True
    if state.get("paused_at"):
        # No checks while paused, but the bot must still be there to hear "Resume".
        last = parse_ts(state.get("alive_at") or state["paused_at"])
        text = "is paused and has stopped listening"
    else:
        last = parse_ts(state.get("last_scrape_at"))
        text = "has not checked the sites"
    if last is None:
        return "has not completed a single check yet", False
    stale = (now - last).total_seconds() / 60
    if stale < STALE_MIN:
        return None, True
    text += f" for {int(stale)} min (last seen {last.strftime('%d %b %H:%M')} IST)"
    if stale < LOUD_UNTIL_MIN:
        return text, False
    # Long outage: one quiet reminder per QUIET_EVERY_MIN window (cron runs every ~20 min).
    return (text, True) if (stale - LOUD_UNTIL_MIN) % QUIET_EVERY_MIN < 20 else (None, True)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Alert if the ticket monitor stopped reporting")
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--state", default="state.json", help="state.json fetched from the `state` branch")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--test-message", action="store_true", help="send a silent 'watchdog connected' message")
    args = p.parse_args(argv)

    path = Path(args.state)
    state = json.loads(path.read_text(encoding="utf-8")) if path.exists() and path.stat().st_size else None
    cfg = apply_watch(load_config(args.config), (state or {}).get("watch"))
    problem, silent = evaluate(state, now_ist(), cfg.end_at)
    load_env_file(Path(".env"), apply=True)
    tg = Telegram(
        os.environ.get("TELEGRAM_BOT_TOKEN", ""),
        chat_ids_from_env(os.environ.get("TELEGRAM_CHAT_ID", "")),
        dry_run=args.dry_run,
    )
    if args.test_message:
        last = (state or {}).get("last_scrape_at") or "never"
        ok = tg.send(Notification(
            "INFO", f"🐕 Watchdog connected. Monitor last checked: {last[11:16] or last} IST.", silent=True))
        print(f"watchdog: test message {'sent' if ok else 'FAILED'}")
        if not ok:
            return 1
    if not problem:
        print("watchdog: monitor is healthy (or window over)")
        return 0
    print(f"watchdog: monitor {problem}")
    tg.send(Notification(
        "WATCHDOG",
        f"🛑 <b>Ticket monitor is DOWN</b>: it {problem}.\n"
        "Open GitHub → Actions → “Doomsday ticket monitor”: check it is enabled and see the latest run's log.\n"
        "<i>To silence this, disable the “Watchdog” workflow on GitHub.</i>",
        silent=silent,
    ))
    return 0


if __name__ == "__main__":
    sys.exit(main())
