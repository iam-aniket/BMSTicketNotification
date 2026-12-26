"""Detector, scanner, escalation and acknowledgement behaviour."""

import copy
from datetime import timedelta

from monitor import detector
from monitor.http import SiteBlocked
from monitor.models import DatePage, Show, SiteResult
from monitor.scanner import scan_site
from monitor.state import DEFAULT_STATE

from .conftest import ist

NOW = ist(2026, 12, 22, 10, 0)


def show(site, d, t="06:30 PM", fmt="3D", screen="AUDI 7", attrs=""):
    return Show(site=site, date=d, time=t, fmt=fmt, language="English", screen=screen, attrs=attrs,
                sort_key=f"{d}T{t}")


def res(site, shows_by_date=None, open_dates=None, ok=True, error=None):
    return SiteResult(site=site, ok=ok, open_dates=open_dates or sorted(shows_by_date or {}),
                      shows_by_date=shows_by_date or {}, error=error)


def fresh():
    return copy.deepcopy(DEFAULT_STATE)


def kinds(notes):
    return [n.kind for n in notes]


def test_opened_alert_fires_once_across_sites(cfg):
    st = fresh()
    d = "2026-12-23"
    first = detector.detect(cfg, st, {"district": res("district", {d: [show("district", d)]})}, NOW)
    assert kinds(first) == ["OPENED"]
    assert first[0].buttons and not any("callback_data" in b for row in first[0].buttons for b in row)
    again = detector.detect(cfg, st, {"district": res("district", {d: [show("district", d)]}),
                                      "bms": res("bms", {d: [show("bms", d)]})}, NOW)
    assert kinds(again) == ["ALSO_LIVE"]
    assert again[0].silent
    assert detector.detect(cfg, st, {"bms": res("bms", {d: [show("bms", d)]})}, NOW) == []


def test_new_format_alert_when_4dx_added_later(cfg):
    st = fresh()
    d = "2026-12-24"
    detector.detect(cfg, st, {"district": res("district", {d: [show("district", d)]})}, NOW)
    later = [show("district", d), show("district", d, "08:20 AM", fmt="MS INFINITY VISION 4DX-3D", screen="AUDI 2 4DX")]
    notes = detector.detect(cfg, st, {"district": res("district", {d: later})}, NOW)
    assert kinds(notes) == ["NEW_FORMAT"]
    assert "3D 4DX" in notes[0].text
    # BMS naming of the same format must not re-trigger
    bms_same = [show("bms", d, "08:20 AM", fmt="MS - Inf Vsn 4DX 3D", screen="AUDI 2 4DX")]
    assert kinds(detector.detect(cfg, st, {"bms": res("bms", {d: bms_same})}, NOW)) == ["ALSO_LIVE"]


def test_date_published_without_doomsday_is_silent_fyi_once(cfg):
    st = fresh()
    d = "2026-12-25"
    notes = detector.detect(cfg, st, {"bms": res("bms", {d: []})}, NOW)
    assert kinds(notes) == ["DATE_PUBLISHED"] and notes[0].silent
    assert detector.detect(cfg, st, {"district": res("district", {d: []})}, NOW) == []


def test_past_dates_ignored(cfg):
    st = fresh()
    d = "2026-12-21"
    assert detector.detect(cfg, st, {"bms": res("bms", {d: [show("bms", d)]})}, NOW) == []


def test_site_degraded_after_threshold_then_recovered(cfg):
    st = fresh()
    bad = {"bms": res("bms", ok=False, error="blocked: HTTP 403")}
    assert detector.detect(cfg, st, bad, NOW) == []
    assert detector.detect(cfg, st, bad, NOW) == []
    assert kinds(detector.detect(cfg, st, bad, NOW)) == ["SITE_DEGRADED"]
    assert detector.detect(cfg, st, bad, NOW) == []  # same error category: no repeat
    assert kinds(detector.detect(cfg, st, {"bms": res("bms", open_dates=["2026-12-22"])}, NOW)) == ["SITE_RECOVERED"]


def _open_priority(cfg, st, d="2026-12-25", now=NOW):
    notes = detector.detect(cfg, st, {"district": res("district", {d: [show("district", d)]})}, now)
    assert kinds(notes) == ["OPENED"]
    assert any(b.get("callback_data") == f"ack:{d}" for row in notes[0].buttons for b in row)


def test_priority_escalation_schedule(cfg):
    st = fresh()
    _open_priority(cfg, st)
    assert detector.due_reminders(cfg, st, NOW + timedelta(seconds=60)) == []
    r1 = detector.due_reminders(cfg, st, NOW + timedelta(seconds=120))
    assert kinds(r1) == ["REMINDER"] and "#2" in r1[0].text
    # after the 60-minute fast phase the interval becomes 15 minutes
    t = NOW + timedelta(minutes=61)
    assert kinds(detector.due_reminders(cfg, st, t)) == ["REMINDER"]
    assert detector.due_reminders(cfg, st, t + timedelta(minutes=10)) == []
    assert kinds(detector.due_reminders(cfg, st, t + timedelta(minutes=15))) == ["REMINDER"]


def test_ack_button_stops_reminders(cfg):
    st = fresh()
    _open_priority(cfg, st)
    upd = [{"update_id": 7, "callback_query": {"id": "cb1", "data": "ack:2026-12-25",
                                                "message": {"chat": {"id": 42}}}}]
    replies, callbacks, commands = detector.apply_updates(st, upd, ["42"], NOW)
    assert callbacks == ["cb1"] and commands == [] and "Acknowledged" in replies[0].text
    assert st["telegram"]["offset"] == 8
    assert detector.due_reminders(cfg, st, NOW + timedelta(minutes=5)) == []


def test_ack_command_by_day_and_unauthorized_chat_ignored(cfg):
    st = fresh()
    _open_priority(cfg, st, "2026-12-25")
    _open_priority(cfg, st, "2026-12-26")
    stranger = [{"update_id": 1, "message": {"chat": {"id": 999}, "text": "/ack"}}]
    assert detector.apply_updates(st, stranger, ["42"], NOW) == ([], [], [])
    mine = [{"update_id": 2, "message": {"chat": {"id": 42}, "text": "/ack 26"}}]
    detector.apply_updates(st, mine, ["42"], NOW)
    later = detector.due_reminders(cfg, st, NOW + timedelta(minutes=3))
    assert [n.date for n in later] == ["2026-12-25"]


def _msg(uid, text, chat=42):
    return {"update_id": uid, "message": {"chat": {"id": chat}, "text": text}}


def test_commands_parsed_deduped_and_restricted():
    st = fresh()
    upds = [
        _msg(1, "/status"), _msg(2, "/check@AniBmsBot"), _msg(3, "/check"), _msg(4, "hello"),
        _msg(5, "/start"), _msg(6, "/status", chat=999),
        {"update_id": 7, "callback_query": {"id": "cb", "data": "cmd:check", "message": {"chat": {"id": 42}}}},
    ]
    replies, callbacks, commands = detector.apply_updates(st, upds, ["42"], NOW)
    assert replies == [] and callbacks == ["cb"]
    assert commands == ["status", "check", "help"]
    assert st["telegram"]["offset"] == 8


def test_status_message_lists_every_upcoming_date(cfg):
    from monitor import messages as msg

    st = fresh()
    _open_priority(cfg, st, "2026-12-25")
    st["last_scrape_at"] = "2026-12-22T09:57:00+05:30"
    st["sites"] = {"district": {"consecutive_failures": 0, "open_dates": ["2026-12-23", "2026-12-25"]},
                   "bms": {"consecutive_failures": 4, "open_dates": []}}
    n = msg.status(cfg, st, NOW, next_check=NOW + timedelta(minutes=3))
    text = n.text
    assert "Mon, 21 Dec" not in text                      # past date hidden
    assert "Tue, 22 Dec" in text and "not open yet" in text
    assert "Wed, 23 Dec" in text and "movie not listed yet" in text
    assert "Fri, 25 Dec</b> ⭐: OPEN" in text and "awaiting /ack" in text
    assert "3 min ago" in text and "Next check: ~10:03" in text
    assert "BookMyShow ⚠️ failing (4×)" in text
    assert n.silent and n.buttons[0][0]["callback_data"] == "cmd:check"


class FakeSite:
    name = "bms"

    def __init__(self, open_dates, shows=None, fail_on=()):
        self.open_dates, self.shows, self.fail_on, self.calls = open_dates, shows or {}, fail_on, []

    def fetch_date(self, d):
        self.calls.append(d)
        if d in self.fail_on:
            raise SiteBlocked("HTTP 429")
        actual = d if d in self.open_dates else self.open_dates[0]
        return DatePage(requested=d, actual=actual, open_dates=self.open_dates, shows=self.shows.get(d, []))


def test_scan_probes_priority_date_first_and_costs_one_request_when_closed(cfg):
    site = FakeSite(["2026-12-20"])
    r = scan_site(site, cfg, [], "2026-12-11")
    assert site.calls == ["2026-12-25"] and r.ok and r.shows_by_date == {}


def test_scan_fetches_each_published_watch_date(cfg):
    shows = {"2026-12-25": [show("bms", "2026-12-25")]}
    site = FakeSite(["2026-12-20", "2026-12-22", "2026-12-25"], shows)
    r = scan_site(site, cfg, [], "2026-12-11")
    assert site.calls == ["2026-12-25", "2026-12-22"]
    assert set(r.shows_by_date) == {"2026-12-22", "2026-12-25"}


def test_scan_stops_after_block_but_keeps_partial_data(cfg):
    site = FakeSite(["2026-12-22", "2026-12-23", "2026-12-24"], fail_on={"2026-12-22"})
    r = scan_site(site, cfg, [], "2026-12-11")
    assert r.ok and site.calls == ["2026-12-25", "2026-12-22"]
    assert r.partial_errors
