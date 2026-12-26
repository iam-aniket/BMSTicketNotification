"""Entry point: python -m monitor.main [--once] [--dry-run] [--duration 50m] ...

Runs a loop of ~1-minute ticks. Each tick long-polls Telegram (commands, setup, acks), runs a
scrape cycle when due (every cadence.scrape_every_s ± jitter), sends due escalation reminders and
the daily heartbeat, then persists state. The same code runs on GitHub Actions or locally.

What to watch comes from config.yaml until a watch is chosen with /new (saved in state.json).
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

from . import detector, github, messages as msg, wizard
from .bms import BmsSite
from .catalog import Catalog
from .config import Config, expand_dates, load_config
from .district import DistrictSite
from .envfile import load_env_file
from .http import SiteHttp
from .models import Notification, SiteResult
from .scanner import scan_city, scan_site
from .state import StateStore, now_ist, parse_ts, site_state, ts
from .telegram import Telegram, chat_ids_from_env
from .watch import apply_watch, current_venue, sites_for


def log(message: str) -> None:
    print(f"{now_ist().strftime('%H:%M:%S')} {message}", flush=True)


BOT_COMMANDS = [
    ("status", "Status of every watched date"),
    ("check", "Check District + BookMyShow now"),
    ("new", "Choose a movie, theatre and week"),
    ("pause", "Pause checks and alerts"),
    ("resume", "Resume checks and alerts"),
    ("stop", "Shut the bot down completely"),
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
        self.base_cfg = self.cfg = cfg
        self.store = store
        self.state = store.load()
        self.tg = tg
        self.sites = sites
        self.args = args
        self.catalog = Catalog(log=log)
        if self.state.get("watch") and not getattr(args, "target_dates", None):
            self.use_watch(self.state["watch"])
        self.meaningful = False  # state change worth an immediate git push
        self.unpushed = False
        self.last_push = float("-inf")  # first persist pushes right away (fresh runners have low uptime)
        self.next_scrape = now_ist()
        self.stop_requested = False

    def request_stop(self, signum=None, _frame=None) -> None:
        """Signal handler: only set a flag. Raising here can be swallowed inside curl callbacks."""
        self.stop_requested = True

    # -- what to watch -------------------------------------------------------
    def use_watch(self, watch: dict) -> None:
        self.cfg = apply_watch(self.base_cfg, watch)
        self.sites = build_sites(self.cfg)

    def start_watch(self, watch: dict) -> None:
        """Replace the current watch with one chosen in /new, and check it right away."""
        self.state.update(watch=watch, setup=None, dates={}, sites={}, outbox=[], last_scrape_at=None,
                          paused_at=None, idle_since=None)
        self.use_watch(watch)
        log(f"watch: {self.cfg.movie_name} @ {self.cfg.venue_name} {msg.compact_dates(self.cfg.watch_dates)} "
            f"sites={self.cfg.sites}")
        self.send([msg.started(self.cfg)])
        self.cycle()
        self.schedule_next_scrape()

    def link_bms(self) -> None:
        """Any-theatre watch without a BookMyShow code: see if BookMyShow lists the movie by now."""
        watch = self.state.get("watch")
        if not watch or watch.get("venue") or "bms" in sites_for(watch["movie"], None):
            return
        try:
            event = self.catalog.bms_event(watch["movie"]["name"])
        except Exception as exc:
            log(f"watch: BookMyShow lookup crashed: {type(exc).__name__}: {exc}")
            return
        if event:
            watch["movie"].update(bms_code=event["code"], bms_slug=event["slug"])
            self.use_watch(watch)
            log(f"watch: BookMyShow now lists it as {event['code']}")

    @property
    def active(self) -> bool:
        return not self.state.get("paused_at") and not self.state.get("idle_since")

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
        heartbeat_due = time.monotonic() - self.last_push >= getattr(self.args, "push_every", 600)
        if heartbeat_due or final:
            self.state["alive_at"] = ts(now_ist())
        if self.store.save(self.state):
            self.unpushed = True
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
            memory = site_state(self.state, site.name)
            before = site.http.requests
            try:
                if self.cfg.any_theatre:
                    res = scan_city(site, self.cfg, memory.setdefault("city", {}), today, log)
                else:
                    res = scan_site(site, self.cfg, memory.get("open_dates") or [], today, log)
            except Exception as exc:  # never let one site kill the loop
                res = SiteResult(site=site.name, ok=False, error=f"crash: {type(exc).__name__}: {exc}")
            res.requests = site.http.requests - before
            results[site.name] = res
            found = {d: len(v) for d, v in res.shows_by_date.items()}
            status = "ok" if res.ok else f"FAIL {res.error}"
            via = getattr(site.http, "route", "direct")
            log(
                f"{site.name}: {status} via={via} req={res.requests} open={msg.compact_dates(res.open_dates)} "
                f"shows={found or '-'}" + (f" partial={res.partial_errors}" if res.partial_errors else "")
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
            self.tg.answer_callback(cb, "Got it ✅" if replies else "")
        self.send(replies)
        # Setup taps alone don't need a state push each; the 10-minute and end-of-run pushes cover them.
        self.meaningful = self.meaningful or bool(replies or commands)
        self.handle_commands(commands)
        self.handle_setup(wizard.events(updates, self.tg.chat_ids))

    def wizard(self) -> wizard.Wizard:
        has_venue = self.cfg.any_theatre is False
        venue = current_venue(self.cfg if has_venue else self.base_cfg)
        return wizard.Wizard(self.state, self.catalog, venue, lambda: now_ist().strftime("%Y-%m-%d"))

    def handle_setup(self, events: List[dict]) -> None:
        for event in events:
            try:
                screen, watch = self.wizard().handle(event)
            except Exception as exc:  # a setup problem must never stop the ticket checks
                log(f"setup: crash: {type(exc).__name__}: {exc}")
                self.state["setup"] = None
                screen, watch = Notification("SETUP", "⚠️ Setup hit an error and was cancelled. Nothing was "
                                             "changed. Send /new to try again.", silent=True), None
            if screen:
                message_id = event.get("message_id")
                if not (message_id and self.tg.edit(screen, event["chat"], message_id)):
                    self.tg.send(screen, event["chat"])
            if watch:
                self.start_watch(watch)

    def handle_commands(self, commands: List[str]) -> None:
        if "stopnow" in commands:
            self.full_stop()
            return
        if "stop" in commands:
            self.send([msg.confirm_stop()])
        if "help" in commands:
            self.send([msg.help_text()])
        if "cancel" in commands:
            had_setup, self.state["setup"] = bool(self.state.get("setup")), None
            self.send([Notification("INFO", "Setup cancelled. Nothing was changed." if had_setup
                                    else "There's no setup to cancel.", silent=True)])
        if "new" in commands:
            self.send([msg.loading()])
            try:
                self.send([self.wizard().start()])
            except Exception as exc:
                log(f"setup: crash: {type(exc).__name__}: {exc}")
                self.send([Notification("INFO", "⚠️ Setup couldn't start. Please send /new again.", silent=True)])
        if {"pause", "resume", "check"} & set(commands) and self.state.get("idle_since"):
            self.send([msg.not_watching()])
            return
        if "pause" in commands:
            self.state["paused_at"] = self.state.get("paused_at") or ts(now_ist())
            self.send([msg.paused()])
        elif "resume" in commands:
            self.state["paused_at"] = None
            self.next_scrape = now_ist()
            self.send([msg.resumed()])
        if "check" in commands and self.state.get("paused_at"):
            self.send([msg.paused()])
        elif "check" in commands:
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
            next_check = self.next_scrape if self.active else None
            self.send([msg.status(self.cfg, self.state, now_ist(), next_check=next_check)])

    def schedule_next_scrape(self) -> None:
        jitter = random.uniform(-self.cfg.jitter_s, self.cfg.jitter_s)
        self.next_scrape = now_ist() + timedelta(seconds=self.cfg.scrape_every_s + jitter)

    def check_window(self) -> None:
        """Past the last date: ask what's next, and stop completely if nothing is picked for a while."""
        now = now_ist()
        if now <= self.cfg.end_at:
            self.state["idle_since"] = None
            return
        since = parse_ts(self.state.get("idle_since"))
        if since is None:
            log("watch window is over; waiting for /new")
            self.state["idle_since"] = ts(now)
            self.send([msg.ended(self.cfg)])
        elif now - since >= timedelta(hours=self.cfg.idle_stop_hours):
            self.full_stop(auto=True)

    def full_stop(self, auto: bool = False) -> None:
        """Save the stop first: every automatic run checks it and exits, even if disabling fails."""
        log(f"full stop ({'no new watch' if auto else 'requested'})")
        self.state.update(stopped_at=ts(now_ist()), setup=None)
        self.meaningful = True
        self.persist()
        disabled = False if self.args.dry_run else github.stop_workflows(log)
        self.send([msg.stopped(auto, disabled or not github.on_actions())])
        self.stop_requested = True

    # -- main loop ----------------------------------------------------------------
    def run(self) -> int:
        deadline = time.monotonic() + self.args.duration
        if self.state.get("stopped_at"):  # the workflow only lets a manual run get this far
            self.state.update(stopped_at=None, paused_at=None)
            if self.state.get("idle_since"):
                self.state["idle_since"] = ts(now_ist())  # a fresh wait before it stops itself again
            if not self.args.dry_run:
                github.set_workflow(github.WATCHDOG, True, log)
            self.send([msg.restarted()] + ([msg.not_watching()] if self.state.get("idle_since") else []))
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
            self.link_bms()
            self._loop(deadline)
        except (KeyboardInterrupt, SystemExit):
            log("run: interrupted (cancelled?) - saving state before exit")
        finally:
            self.persist(final=True)
        return 0

    def _loop(self, deadline: float) -> None:
        while True:
            if self.stop_requested:
                log("run: stop requested - saving state before exit")
                break
            self.check_window()
            if self.stop_requested:
                continue
            self.flush_outbox()
            if self.active:
                if now_ist() >= self.next_scrape:
                    self.cycle()
                    self.schedule_next_scrape()
                self.send(detector.due_reminders(self.cfg, self.state, now_ist()))
            if not self.state.get("idle_since") and detector.heartbeat_due(self.cfg, self.state, now_ist()) and not self.args.once:
                self.send([msg.heartbeat(self.cfg, self.state, now_ist())])
                self.state["last_heartbeat_date"] = now_ist().strftime("%Y-%m-%d")
            self.persist()

            remaining = deadline - time.monotonic()
            if self.args.once:
                self.poll_telegram(0)
                break
            if remaining <= 1:
                break
            waits = [self.cfg.tick_s, remaining]
            if self.active:
                waits.append((self.next_scrape - now_ist()).total_seconds())
                rem = detector.seconds_to_next_reminder(self.cfg, self.state, now_ist())
                if rem is not None:
                    waits.append(rem)
            self.poll_telegram(max(1.0, min(waits)))


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Movie ticket-drop monitor")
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
