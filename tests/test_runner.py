"""Runner integration: one cycle end-to-end with fake sites/Telegram (no network)."""

import argparse
from datetime import timedelta
from types import SimpleNamespace

from monitor.main import Runner
from monitor.models import DatePage, Show
from monitor.state import StateStore, now_ist


class FakeSite:
    def __init__(self, name, d):
        self.name, self.d = name, d
        self.http = SimpleNamespace(requests=0)

    def fetch_date(self, req):
        self.http.requests += 1
        shows = [Show(site=self.name, date=req, time="06:30 PM", fmt="3D", language="English",
                      sort_key=f"{req}T18:30")] if req == self.d else []
        return DatePage(requested=req, actual=req if req == self.d else "2026-01-01",
                        open_dates=[self.d], shows=shows)


class FakeTelegram:
    chat_ids = ["42"]

    def __init__(self, fail_once=()):
        self.sent, self.fail_once = [], set(fail_once)

    def send(self, n):
        if n.kind in self.fail_once:
            self.fail_once.discard(n.kind)
            return False
        self.sent.append(n)
        return True

    def get_updates(self, offset, timeout):
        return []

    def answer_callback(self, *_):
        pass


def _runner(cfg, tmp_path, tg):
    d = (now_ist() + timedelta(days=3)).strftime("%Y-%m-%d")
    cfg.watch_dates, cfg.priority_dates = [d], [d]
    cfg.end_at = now_ist() + timedelta(days=30)
    args = argparse.Namespace(dry_run=False, once=True, duration=60.0)
    store = StateStore(tmp_path / "state.json")
    return Runner(cfg, store, tg, [FakeSite("district", d), FakeSite("bms", d)], args), d


def test_once_run_alerts_and_persists(cfg, tmp_path):
    tg = FakeTelegram()
    runner, d = _runner(cfg, tmp_path, tg)
    assert runner.run() == 0
    assert [n.kind for n in tg.sent] == ["INFO", "OPENED"]
    assert "District" in tg.sent[1].text and "BookMyShow" in tg.sent[1].text
    saved = StateStore(tmp_path / "state.json").load()
    assert saved["dates"][d]["alerted"] and saved["dates"][d]["escalation"]["active"]


def test_failed_opening_alert_is_retried_from_outbox(cfg, tmp_path):
    tg = FakeTelegram(fail_once={"OPENED"})
    runner, d = _runner(cfg, tmp_path, tg)
    runner.run()
    assert [n.kind for n in tg.sent] == ["INFO"]
    assert [o["kind"] for o in runner.state["outbox"]] == ["OPENED"]
    runner.flush_outbox()
    assert [n.kind for n in tg.sent] == ["INFO", "OPENED"] and runner.state["outbox"] == []
