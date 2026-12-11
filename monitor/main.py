"""Entry point: python -m monitor.main [--once] [--dry-run] [--duration 50m] ...

Runs a loop of ~1-minute ticks. Each tick long-polls Telegram (acks), runs a scrape cycle
when due (every cadence.scrape_every_s ± jitter), sends due escalation reminders and the
daily heartbeat, then persists state. The same code runs on GitHub Actions or locally.
"""

from __future__ import annotations

import argparse
import os
import random
import re
import signal
import sys
import time
from datetime import timedelta
from pathlib import Path
from typing import Dict, List, Optional

from curl_cffi import requests as curl_requests

from . import detector, messages as msg
from .bms import BmsSite
from .config import Config, expand_dates, load_config
from .district import DistrictSite
from .envfile import load_env_file
from .github import disable_current_workflow
from .http import SiteHttp
from .models import Notification, SiteResult
from .scanner import scan_site
from .state import StateStore, now_ist, parse_ts, site_state, ts
from .telegram import Telegram, chat_ids_from_env


def log(message: str) -> None:
    print(f"{now_ist().strftime('%H:%M:%S')} {message}", flush=True)


BOT_COMMANDS = [
    ("status", "Status of every watched date"),
    ("check", "Check District + BookMyShow now"),
    ("ack", "Stop reminders (e.g. /ack 25)"),
    ("help", "What the bot can do"),
]


def parse_duration(value: str) -> float:
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smh]?)\s*", value or "")
    if not m:
        raise argparse.ArgumentTypeError(f"bad duration: {value!r} (use e.g. 50m, 3600s, 2h)")
    n, unit = float(m.group(1)), m.group(2) or "s"
    return n * {"s": 1, "m": 60, "h": 3600}[unit]


def build_sites(cfg: Config) -> list:
    sites = []
    for name in cfg.sites:
        http = SiteHttp(name, gap_s=cfg.request_gap_s)
        sites.append(DistrictSite(cfg, http) if name == "district" else BmsSite(cfg, http))
    return sites


class Runner:
    def __init__(self, cfg: Config, store: StateStore, tg: Telegram, sites: list, args: argparse.Namespace):
        self.cfg = cfg
        self.store = store
        self.state = store.load()
        self.tg = tg
        self.sites = sites
        self.args = args
        self.meaningful = False  # state change worth an immediate git push
        self.unpushed = False
        self.last_push = float("-inf")  # first persist pushes right away (fresh runners have low uptime)
        self.next_scrape = now_ist()
        self.stop_requested = False

    def request_stop(self, signum=None, _frame=None) -> None:
        """Signal handler: only set a flag. Raising here can be swallowed inside curl callbacks."""
        self.stop_requested = True

    # -- helpers -----------------------------------------------------------
    RETRY_KINDS = {"OPENED", "NEW_FORMAT", "SITE_DEGRADED"}

    def send(self, notes: List[Notification]) -> None:
        for n in notes:
            self.meaningful = True
            if not self.tg.send(n) and n.kind in self.RETRY_KINDS:
                # Never lose an opening alert to a Telegram/network hiccup: retry every tick.
                self.state.setdefault("outbox", []).append(
                    {"kind": n.kind, "text": n.text, "silent": n.silent, "buttons": n.buttons, "date": n.date}
                )
                log(f"telegram: queued {n.kind} for retry")

    def flush_outbox(self) -> None:
        box = list(self.state.get("outbox") or [])
        if not box:
            return
        delivered = 0
        while box and self.tg.send(Notification(**box[0])):  # stop at first failure: Telegram is likely down
            box.pop(0)
            delivered += 1
        if delivered:
            self.meaningful = True
            log(f"telegram: outbox delivered {delivered}, pending {len(box)}")
        self.state["outbox"] = box[-30:]

    def persist(self, final: bool = False) -> None:
        if self.store.save(self.state):
            self.unpushed = True
        heartbeat_due = time.monotonic() - self.last_push >= getattr(self.args, "push_every", 600)
        if self.unpushed and (self.meaningful or final or heartbeat_due):
            if self.store.push(f"state: {ts(now_ist())}"):
                log("state: pushed")
            self.last_push = time.monotonic()
            self.unpushed = False
            self.meaningful = False

    # -- one scrape cycle ----------------------------------------------------
    def cycle(self) -> None:
        now = now_ist()
        today = now.strftime("%Y-%m-%d")
        results: Dict[str, SiteResult] = {}
        for site in self.sites:
            if self.stop_requested:
                break
            known = site_state(self.state, site.name).get("open_dates") or []
            before = site.http.requests
            try:
                res = scan_site(site, self.cfg, known, today, log)
            except Exception as exc:  # never let one site kill the loop
                res = SiteResult(site=site.name, ok=False, error=f"crash: {type(exc).__name__}: {exc}")
            res.requests = site.http.requests - before
            results[site.name] = res
            found = {d: len(v) for d, v in res.shows_by_date.items()}
            status = "ok" if res.ok else f"FAIL {res.error}"
            via = getattr(site.http, "route", "direct")
            log(
                f"{site.name}: {status} via={via} req={res.requests} open={msg.compact_dates(res.open_dates)} "
                f"doomsday={found or '-'}" + (f" partial={res.partial_errors}" if res.partial_errors else "")
            )
        notes = detector.detect(self.cfg, self.state, results, now_ist())
        self.state["last_scrape_at"] = ts(now_ist())
        self.send(notes)
        self.ping_healthcheck(all_failed=not any(r.ok for r in results.values()))

    def ping_healthcheck(self, all_failed: bool) -> None:
        """Optional dead-man switch (e.g. healthchecks.io): alerts you if pings stop arriving."""
        url = os.environ.get("HEALTHCHECK_URL", "").strip()
        if not url or self.args.dry_run:
            return
        try:
            curl_requests.get(url.rstrip("/") + ("/fail" if all_failed else ""), timeout=10)
        except Exception as exc:
            log(f"healthcheck: ping failed ({type(exc).__name__})")

    MIN_MANUAL_GAP_S = 60  # /check never hits the sites more than once a minute
    POLL_CHUNK_S = 3       # Python only handles signals between C calls: keep each long-poll short so a
                           # GitHub cancel (SIGINT, then kill ~10 s later) still saves state

    def poll_telegram(self, wait: float) -> None:
        deadline = time.monotonic() + wait
        while True:
            offset = int((self.state.get("telegram") or {}).get("offset") or 0)
            chunk = max(0.0, min(self.POLL_CHUNK_S, deadline - time.monotonic()))
            updates = self.tg.get_updates(offset, chunk)
            if updates or self.stop_requested or deadline - time.monotonic() < 1:
                break
        if not updates:
            return
        replies, callbacks, commands = detector.apply_updates(self.state, updates, self.tg.chat_ids, now_ist())
        for cb in callbacks:
            self.tg.answer_callback(cb, "Got it ✅")
        self.send(replies)
        self.meaningful = True
        self.handle_commands(commands)

    def handle_commands(self, commands: List[str]) -> None:
        if "help" in commands:
            self.send([msg.help_text()])
        if "check" in commands:
            last = parse_ts(self.state.get("last_scrape_at"))
            age = (now_ist() - last).total_seconds() if last else None
            if age is not None and age < self.MIN_MANUAL_GAP_S:
                header = f"📊 <b>Status</b> (checked {int(age)}s ago)"
            else:
                log("command: /check -> running a cycle now")
                self.send([msg.checking()])
                self.cycle()
                self.schedule_next_scrape()
                header = "🔍 <b>Fresh check done</b>"
            self.send([msg.status(self.cfg, self.state, now_ist(), header=header, next_check=self.next_scrape)])
        elif "status" in commands:
            self.send([msg.status(self.cfg, self.state, now_ist(), next_check=self.next_scrape)])

    def schedule_next_scrape(self) -> None:
        jitter = random.uniform(-self.cfg.jitter_s, self.cfg.jitter_s)
        self.next_scrape = now_ist() + timedelta(seconds=self.cfg.scrape_every_s + jitter)

    def finish_window(self) -> None:
        if not self.state.get("ended"):
            disabled = False if self.args.dry_run else disable_current_workflow(log)
            self.send([msg.ended(self.cfg, disabled)])
            self.state["ended"] = True
        log("monitoring window is over; exiting")

    # -- main loop ----------------------------------------------------------------
    def run(self) -> int:
        deadline = time.monotonic() + self.args.duration
        if now_ist() > self.cfg.end_at:
            self.finish_window()
            self.persist(final=True)
            return 0
        if not self.state.get("started_at"):
            self.send([msg.started(self.cfg)])
            self.state["started_at"] = ts(now_ist())
        if not self.args.dry_run:
            self.tg.set_commands(BOT_COMMANDS)

        last = parse_ts(self.state.get("last_scrape_at"))
        self.next_scrape = (
            now_ist() if (self.args.once or not last) else last + timedelta(seconds=self.cfg.scrape_every_s)
        )
        log(f"run: sites={self.cfg.sites} dates={msg.compact_dates(self.cfg.watch_dates)} "
            f"next scrape {self.next_scrape.strftime('%H:%M:%S')} dry_run={self.args.dry_run}")
        try:
            self._loop(deadline)
        except (KeyboardInterrupt, SystemExit):
            log("run: interrupted (cancelled?) - saving state before exit")
        finally:
            self.persist(final=True)
        return 0

    def _loop(self, deadline: float) -> None:
        while True:
            if self.stop_requested:
                log("run: stop requested (cancelled) - saving state before exit")
                break
            now = now_ist()
            if now > self.cfg.end_at:
                self.finish_window()
                break
            self.flush_outbox()
            if now >= self.next_scrape:
                self.cycle()
                self.schedule_next_scrape()
            self.send(detector.due_reminders(self.cfg, self.state, now_ist()))
            if detector.heartbeat_due(self.cfg, self.state, now_ist()) and not self.args.once:
                self.send([msg.heartbeat(self.cfg, self.state, now_ist())])
                self.state["last_heartbeat_date"] = now_ist().strftime("%Y-%m-%d")
            self.persist()

            remaining = deadline - time.monotonic()
            if self.args.once:
                self.poll_telegram(0)
                break
            if remaining <= 1:
                break
            waits = [self.cfg.tick_s, remaining, (self.next_scrape - now_ist()).total_seconds()]
            rem = detector.seconds_to_next_reminder(self.cfg, self.state, now_ist())
            if rem is not None:
                waits.append(rem)
            self.poll_telegram(max(1.0, min(waits)))


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Avengers: Doomsday ticket-drop monitor")
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--state", default=None,
                   help="path to state.json (default: state.json, or state.dryrun.json with --dry-run)")
    p.add_argument("--duration", type=parse_duration, default=parse_duration("50m"), help="loop length, e.g. 50m")
    p.add_argument("--once", action="store_true", help="run a single scrape cycle and exit")
    p.add_argument("--dry-run", action="store_true", help="print notifications instead of sending")
    p.add_argument("--git-push", action="store_true", help="commit+push state.json to the `state` branch")
    p.add_argument("--push-every", type=parse_duration, default=parse_duration("10m"),
                   help="heartbeat push interval with --git-push (watchdog reads it), e.g. 10m")
    p.add_argument("--target-dates", help="override watch dates, e.g. 2026-12-17..2026-12-20")
    p.add_argument("--priority-dates", help="override priority dates (subset of watch dates)")
    p.add_argument("--sites", help="comma list: district,bms")
    args = p.parse_args(argv)

    cfg = load_config(args.config)
    if args.target_dates:
        cfg.watch_dates = expand_dates(args.target_dates)
        cfg.priority_dates = [d for d in cfg.priority_dates if d in cfg.watch_dates]
    if args.priority_dates:
        cfg.priority_dates = [d for d in expand_dates(args.priority_dates) if d in cfg.watch_dates]
    if args.sites:
        cfg.sites = [s.strip().lower() for s in args.sites.split(",") if s.strip()]

    load_env_file(Path(".env"), apply=True)  # local runs; on GitHub Actions secrets come from env
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chats = chat_ids_from_env(os.environ.get("TELEGRAM_CHAT_ID", ""))
    if not args.dry_run and not (token and chats):
        print("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required (or use --dry-run)", file=sys.stderr)
        return 2

    tg = Telegram(token, chats, dry_run=args.dry_run, log=log)
    state_path = Path(args.state or ("state.dryrun.json" if args.dry_run else "state.json"))
    store = StateStore(state_path, git_push=args.git_push and not args.dry_run, log=log)
    runner = Runner(cfg, store, tg, build_sites(cfg), args)
    # GitHub cancels a run with SIGINT, then SIGTERM, then SIGKILL ~10 s later. The handler only sets
    # a flag; the loop notices within a few seconds and saves state before exiting.
    signal.signal(signal.SIGINT, runner.request_stop)
    signal.signal(signal.SIGTERM, runner.request_stop)
    return runner.run()


if __name__ == "__main__":
    sys.exit(main())
