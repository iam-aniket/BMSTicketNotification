import json
import subprocess
from datetime import timedelta

from monitor.state import StateStore, ts
from monitor.watchdog import evaluate

from .conftest import ist

NOW = ist(2026, 12, 20, 14, 0)
END = ist(2026, 12, 27, 23, 59)


def st(minutes_ago):
    return {"last_scrape_at": ts(NOW - timedelta(minutes=minutes_ago))}


def test_watchdog_healthy_and_window_over():
    assert evaluate(st(6), NOW, END) == (None, True)
    assert evaluate(st(600), END + timedelta(minutes=1), END) == (None, True)
    assert evaluate({**st(600), "idle_since": ts(NOW)}, NOW, END) == (None, True)
    assert evaluate({**st(600), "stopped_at": ts(NOW)}, NOW, END) == (None, True)


def test_watchdog_while_paused_only_checks_the_bot_is_alive():
    paused = {**st(600), "paused_at": ts(NOW - timedelta(hours=9))}
    assert evaluate({**paused, "alive_at": ts(NOW - timedelta(minutes=8))}, NOW, END) == (None, True)
    assert "paused" in evaluate({**paused, "alive_at": ts(NOW - timedelta(minutes=40))}, NOW, END)[0]


def test_watchdog_loud_then_quiet_reminders():
    problem, silent = evaluate(st(30), NOW, END)
    assert "30 min" in problem and not silent
    assert evaluate(st(75), NOW, END)[1] is True          # first quiet reminder window
    assert evaluate(st(100), NOW, END) == (None, True)     # between reminders
    assert evaluate(st(195), NOW, END)[1] is True          # next window, 2h later


def test_watchdog_never_reported():
    problem, silent = evaluate(None, NOW, END)
    assert "never reported" in problem and not silent


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout


def test_state_push_keeps_single_commit(tmp_path):
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    _git(work, "config", "user.name", "t")
    _git(work, "config", "user.email", "t@t")
    _git(work, "remote", "add", "origin", str(remote))
    store = StateStore(work / "state.json", git_push=True, log=lambda *_: None)
    for i in range(3):
        store.save({"n": i})
        assert store.push(f"state {i}")
    assert store.push("noop") is False                     # nothing changed
    bare = ["git", f"--git-dir={remote}"]
    count = subprocess.run([*bare, "rev-list", "--count", "state"], check=True, capture_output=True, text=True)
    assert count.stdout.strip() == "1"
    shown = subprocess.run([*bare, "show", "state:state.json"], check=True, capture_output=True, text=True)
    assert json.loads(shown.stdout) == {"n": 2}
