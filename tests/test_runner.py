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

    def edit(self, n, chat_id, message_id):
        self.sent.append(n)
        return True

    def send(self, n, chat_id=None):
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
    assert {"status", "check", "new", "pause", "resume", "stop"} <= set(tg.commands_set)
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


def _tap(uid, data):
    return {"update_id": uid, "callback_query": {"id": str(uid), "data": data,
                                                  "message": {"message_id": 5, "chat": {"id": 42}}}}


def _send(runner, *updates):
    runner.tg.sent.clear()
    runner.tg.updates = list(updates)
    runner.poll_telegram(0)
    return runner.tg.sent


def _requests(runner):
    return sum(s.http.requests for s in runner.sites)


def test_pause_stops_checks_and_reminders_until_resume(cfg, tmp_path):
    runner, d = _runner(cfg, tmp_path, FakeTelegram())
    runner.run()
    _send(runner, _cmd(1, "/pause"))
    esc = runner.state["dates"][d]["escalation"]
    esc["last_sent_at"] = (now_ist() - timedelta(hours=1)).isoformat()   # a reminder is overdue
    before = _requests(runner)
    runner.tg.sent.clear()
    runner.run()                                                          # survives into the next run
    assert _requests(runner) == before and "REMINDER" not in [n.kind for n in runner.tg.sent]
    assert "Paused" in _send(runner, _cmd(2, "/check"))[0].text and _requests(runner) == before
    _send(runner, _tap(3, "cmd:resume"))
    runner.tg.sent.clear()
    runner.run()
    assert _requests(runner) > before and "REMINDER" in [n.kind for n in runner.tg.sent]


def test_stop_asks_first_then_saves_before_switching_off(cfg, tmp_path, monkeypatch):
    runner, _ = _runner(cfg, tmp_path, FakeTelegram())
    runner.args.once = False
    saved_when_disabled = []

    def fake_stop(log):
        saved_when_disabled.append(StateStore(tmp_path / "state.json").load()["stopped_at"])
        return True

    monkeypatch.setattr("monitor.main.github.stop_workflows", fake_stop)
    sent = _send(runner, _cmd(1, "/stop"))
    assert "Stop completely?" in sent[0].text and not runner.stop_requested
    runner.tg.updates = [_tap(2, "cmd:stopnow")]
    assert runner.run() == 0                                              # the loop ends by itself
    assert saved_when_disabled and saved_when_disabled[0]
    assert "Run workflow" in runner.tg.sent[-1].text

    enabled = []
    monkeypatch.setattr("monitor.main.github.set_workflow", lambda name, on, log: enabled.append((name, on)))
    again, _ = _runner(cfg, tmp_path, FakeTelegram())                     # "Run workflow" on GitHub
    again.run()
    assert again.state["stopped_at"] is None and enabled == [("watchdog.yml", True)]


def test_after_the_window_it_waits_for_a_new_watch_then_stops(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr("monitor.main.github.stop_workflows", lambda log: True)
    runner, _ = _runner(cfg, tmp_path, FakeTelegram())
    cfg.end_at = now_ist() - timedelta(minutes=1)
    runner.run()
    runner.run()
    assert _requests(runner) == 0 and runner.state["stopped_at"] is None
    assert sum("is over" in n.text for n in runner.tg.sent) == 1          # asked once
    runner.state["idle_since"] = (now_ist() - timedelta(hours=49)).isoformat()
    runner.run()
    assert runner.state["stopped_at"] and "no new watch" in runner.tg.sent[-1].text


def test_new_watch_replaces_the_old_one_and_is_checked_at_once(cfg, tmp_path, monkeypatch):
    runner, d = _runner(cfg, tmp_path, FakeTelegram())
    runner.run()
    assert runner.state["dates"][d]["alerted"]
    new_day = (now_ist() + timedelta(days=1)).strftime("%Y-%m-%d")
    built = []

    def fake_build(new_cfg):
        built.append(new_cfg)
        return [FakeSite("district", new_day)]

    monkeypatch.setattr("monitor.main.build_sites", fake_build)
    runner.state["setup"] = {
        "step": "days", "movie": {"id": "7", "name": "King", "slug": "king-MV7"}, "monday": "2000-01-03",
        "venue": {"name": "PVR Orion", "district_id": 5, "district_slug": "orion"}, "days": [new_day], "pri": "none",
    }
    sent = _send(runner, _tap(9, "w:ok"))
    assert [n.kind for n in sent] == ["SETUP", "INFO", "OPENED"]
    assert "King" in sent[2].text and "PVR Orion" in sent[2].text
    assert list(runner.state["dates"]) == [new_day] and runner.next_scrape > now_ist()
    runner.persist()
    resumed = Runner(cfg, StateStore(tmp_path / "state.json"), FakeTelegram(), [], runner.args)
    assert resumed.cfg.movie_name == "King" and built[-1].watch_dates == [new_day]
