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

    def __init__(self, fail_once=(), updates=None):
        self.sent, self.fail_once = [], set(fail_once)
        self.updates = list(updates or [])
        self.commands_set = None

    def send(self, n):
        if n.kind in self.fail_once:
            self.fail_once.discard(n.kind)
            return False
        self.sent.append(n)
        return True

    def get_updates(self, offset, timeout):
        out, self.updates = self.updates, []
        return out

    def answer_callback(self, *_):
        pass

    def set_commands(self, commands):
        self.commands_set = [c for c, _ in commands]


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


def _cmd(uid, text):
    return {"update_id": uid, "message": {"chat": {"id": 42}, "text": text}}


def test_check_command_runs_a_fresh_cycle(cfg, tmp_path):
    tg = FakeTelegram()
    runner, d = _runner(cfg, tmp_path, tg)
    runner.run()
    assert tg.commands_set == ["status", "check", "ack", "help"]
    runner.state["last_scrape_at"] = (now_ist() - timedelta(minutes=3)).isoformat()
    calls_before = runner.sites[0].http.requests
    tg.sent.clear()
    tg.updates = [_cmd(1, "/check")]
    runner.poll_telegram(0)
    assert runner.sites[0].http.requests > calls_before          # really hit the site again
    assert [n.kind for n in tg.sent] == ["INFO", "STATUS"]        # "checking…" then the result
    assert "Fresh check done" in tg.sent[1].text and "OPEN" in tg.sent[1].text
    assert runner.next_scrape > now_ist() + timedelta(minutes=4)  # regular cycle pushed back


def test_check_command_rate_limited_and_status_does_not_scrape(cfg, tmp_path):
    tg = FakeTelegram()
    runner, d = _runner(cfg, tmp_path, tg)
    runner.run()                                                  # just scraped
    calls = runner.sites[0].http.requests
    tg.sent.clear()
    tg.updates = [_cmd(1, "/check")]
    runner.poll_telegram(0)
    tg.updates = [_cmd(2, "/status")]
    runner.poll_telegram(0)
    assert runner.sites[0].http.requests == calls
    assert [n.kind for n in tg.sent] == ["STATUS", "STATUS"]
    assert "s ago)" in tg.sent[0].text


def test_first_persist_pushes_immediately(cfg, tmp_path):
    runner, _ = _runner(cfg, tmp_path, FakeTelegram())
    pushed = []
    runner.store.push = lambda message: pushed.append(message) or True
    runner.state["last_scrape_at"] = now_ist().isoformat()
    runner.persist()                     # nothing "meaningful", but the run's first save must go out
    assert len(pushed) == 1
    runner.state["last_scrape_at"] = (now_ist() + timedelta(seconds=1)).isoformat()
    runner.persist()                     # later routine saves wait for the 10-min heartbeat
    assert len(pushed) == 1


def test_long_poll_is_chunked_for_prompt_cancellation(cfg, tmp_path, monkeypatch):
    tg = FakeTelegram()
    runner, _ = _runner(cfg, tmp_path, tg)
    clock = [1000.0]
    monkeypatch.setattr("monitor.main.time.monotonic", lambda: clock[0])
    waits = []

    def fake_get_updates(offset, timeout):
        waits.append(timeout)
        clock[0] += timeout
        return []

    tg.get_updates = fake_get_updates
    runner.poll_telegram(55)
    assert max(waits) <= runner.POLL_CHUNK_S and sum(waits) >= 54


def test_stop_request_ends_loop_and_saves(cfg, tmp_path):
    tg = FakeTelegram()
    runner, _ = _runner(cfg, tmp_path, tg)
    runner.args.once = False

    def stop_during_poll(offset, timeout):
        runner.request_stop()            # what the SIGINT/SIGTERM handler does
        return []

    tg.get_updates = stop_during_poll
    assert runner.run() == 0             # returns instead of looping for the full duration
    assert StateStore(tmp_path / "state.json").load()["last_scrape_at"]
