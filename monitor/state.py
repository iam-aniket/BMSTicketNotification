"""Persistent state (state.json), optionally committed to a git branch after changes."""

from __future__ import annotations

import copy
import json
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from .config import IST

DEFAULT_STATE = {
    "version": 1,
    "started_at": None,
    "watch": None,          # chosen with /new; None = config.yaml
    "setup": None,          # /new in progress
    "paused_at": None,
    "idle_since": None,     # the watch window is over; waiting for /new
    "stopped_at": None,     # full stop: only a manual "Run workflow" starts it again
    "alive_at": None,       # heartbeat that also ticks while paused
    "last_scrape_at": None,
    "last_heartbeat_date": None,
    "telegram": {"offset": 0},
    "outbox": [],
    "dates": {},
    "sites": {},
}


def now_ist() -> datetime:
    return datetime.now(IST)


def ts(dt: datetime) -> str:
    return dt.astimezone(IST).isoformat(timespec="seconds")


def parse_ts(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=IST)


def date_state(state: dict, d: str) -> dict:
    ds = state.setdefault("dates", {}).setdefault(d, {})
    ds.setdefault("alerted", False)
    ds.setdefault("first_seen_at", None)
    ds.setdefault("sites_confirmed", [])
    ds.setdefault("formats", [])
    ds.setdefault("published_fyi", False)
    ds.setdefault("escalation", {})
    return ds


def site_state(state: dict, site: str) -> dict:
    ss = state.setdefault("sites", {}).setdefault(site, {})
    ss.setdefault("consecutive_failures", 0)
    ss.setdefault("last_error_sig", None)
    ss.setdefault("degraded_alerted", False)
    ss.setdefault("last_ok_at", None)
    ss.setdefault("open_dates", [])
    return ss


class StateStore:
    def __init__(self, path: Path, git_push: bool = False, log: Callable[[str], None] = print):
        self.path = Path(path)
        self.git_push = git_push
        self.log = log
        self._last_saved: Optional[str] = None

    def load(self) -> dict:
        state = copy.deepcopy(DEFAULT_STATE)
        if self.path.exists():
            try:
                state.update(json.loads(self.path.read_text(encoding="utf-8")))
            except json.JSONDecodeError as exc:
                self.log(f"state: unreadable {self.path} ({exc}); starting fresh")
        self._last_saved = self._dump(state)
        return state

    @staticmethod
    def _dump(state: dict) -> str:
        return json.dumps(state, indent=2, sort_keys=True, ensure_ascii=False) + "\n"

    def save(self, state: dict) -> bool:
        text = self._dump(state)
        if text == self._last_saved and self.path.exists():
            return False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(text, encoding="utf-8")
        self._last_saved = text
        return True

    def push(self, message: str) -> bool:
        """Commit state.json in its (worktree) dir and force-push it as the single commit of `state`.

        Amending keeps the state branch at one commit even with frequent heartbeat pushes.
        Only one writer (one monitor run) may be active at a time; `concurrency` guarantees it.
        """
        if not self.git_push:
            return False
        cwd = str(self.path.parent)

        def git(*args: str) -> subprocess.CompletedProcess:
            return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=60)

        git("add", self.path.name)
        if git("diff", "--cached", "--quiet").returncode == 0:
            return False
        has_head = git("rev-parse", "--verify", "-q", "HEAD").returncode == 0
        commit = git("commit", "-q", *(["--amend"] if has_head else []), "-m", message)
        if commit.returncode != 0:
            self.log(f"state: git commit failed: {commit.stderr.strip()[:200]}")
            return False
        for _ in range(2):
            pushed = git("push", "-q", "--force", "origin", "HEAD:refs/heads/state")
            if pushed.returncode == 0:
                return True
            self.log(f"state: git push failed: {pushed.stderr.strip()[:200]}")
        return False
