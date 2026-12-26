"""The /new setup conversation."""

import json

from monitor.http import FetchError
from monitor.watch import apply_watch
from monitor.wizard import Wizard, events

VENUE = {"name": "PVR Nexus", "district_id": 1022297, "district_slug": "nexus", "bms_code": "PVFF", "bms_slug": "nexus"}
ORION = {"key": "1022299", "name": "PVR Orion Mall, Bengaluru", "district_id": 1022299, "district_slug": "orion",
         "bms_code": "PVOO", "bms_slug": "orion"}
JUMANJI = {"id": "207368", "name": "Jumanji: Open World", "slug": "jumanji-MV207368", "release": "2027-01-14", "kind": "soon"}


class FakeCatalog:
    down = False

    def movies(self, kind):
        if self.down:
            raise FetchError("HTTP 403")
        return [JUMANJI]

    def movie(self, movie_id):
        return JUMANJI if movie_id == JUMANJI["id"] else None

    def movie_named(self, name):
        return None

    def search_movies(self, text):
        return self.movies("now") if text.lower() in "jumanji: open world" else []

    def theatres(self):
        return [ORION, {**ORION, "key": "b:XX", "district_id": 0, "bms_code": "XX"}]

    def theatre(self, key):
        return ORION if key == ORION["key"] else None

    def search_theatres(self, text):
        return [ORION] if "orion" in text.lower() else []

    def bms_event(self, name):
        return {"code": "ET00493813", "slug": "jumanji"} if name == JUMANJI["name"] else None


class Chat:
    """Drives the wizard, reloading its state from JSON each step like a run hand-over does."""

    def __init__(self):
        self.state, self.catalog, self.watch = {}, FakeCatalog(), None
        self.screen = self._wizard().start()

    def _wizard(self):
        self.state = json.loads(json.dumps(self.state))
        return Wizard(self.state, self.catalog, VENUE, lambda: "2026-12-26")

    def _handle(self, event):
        self.screen, self.watch = self._wizard().handle(event)
        return self.screen

    def say(self, text):
        return self._handle({"chat": "42", "text": text})

    def tap(self, label):
        for row in self.screen.buttons:
            for b in row:
                if label in b["text"]:
                    assert len(b["callback_data"].encode()) <= 64
                    return self._handle({"chat": "42", "message_id": 1, "action": b["callback_data"][2:]})
        raise AssertionError(f"no button {label!r} in {self.screen.buttons}")


def test_full_setup_with_theatre_and_days(cfg):
    chat = Chat()
    chat.say("jumanji")
    chat.tap("Jumanji")
    chat.say("orion")
    chat.tap("PVR Orion")
    assert "11 Jan – 17 Jan · 🎬 release" in chat.screen.buttons[0][0]["text"]
    chat.tap("11 Jan")
    chat.tap("Mon 11")
    chat.tap("Tue 12")
    chat.tap("Start")
    assert chat.state["setup"] is None
    c = apply_watch(cfg, json.loads(json.dumps(chat.watch)))
    assert c.watch_dates == [f"2027-01-{d}" for d in (13, 14, 15, 16, 17)]
    assert c.priority_dates == ["2027-01-15", "2027-01-16", "2027-01-17"]
    assert (c.district_cinema_id, c.bms_code, c.sites) == (1022299, "PVOO", ["district", "bms"])
    assert c.end_at.isoformat() == "2027-01-17T23:59:59+05:30"
    assert c.language_ok("Kannada") and c.title_ok("JUMANJI Open World") and not c.any_theatre


def test_skipping_theatre_means_any_theatre(cfg):
    chat = Chat()
    chat.tap("Jumanji")
    chat.tap("any theatre")
    chat.tap("11 Jan")
    chat.tap("Start")
    c = apply_watch(cfg, chat.watch)
    assert c.any_theatre and c.sites == ["district", "bms"] and c.venue_map == {"PVOO": "1022299"}
    assert c.booking_url("bms", "2027-01-15").endswith("/jumanji/buytickets/ET00493813/20270115")


def test_typed_name_works_when_lists_are_down_but_needs_a_theatre(cfg):
    chat = Chat()
    chat.catalog.down = True
    chat.say("Some Future Film")
    chat.tap("as typed")
    assert not any("any theatre" in b["text"] for row in chat.screen.buttons for b in row)
    chat.tap("Keep PVR Nexus")
    chat.tap("This week")
    chat.tap("Start")
    c = apply_watch(cfg, chat.watch)
    assert c.title_ok("Some Future Film") and c.watch_dates == ["2026-12-26", "2026-12-27"]


def test_no_days_cancel_and_stale_buttons():
    chat = Chat()
    chat.tap("Jumanji")
    chat.tap("Keep")
    chat.tap("11 Jan")
    for day in range(11, 18):
        chat.tap(f" {day}")
    chat.tap("Start")
    assert chat.watch is None and "at least one day" in chat.screen.text
    chat.tap("Cancel")
    assert chat.state["setup"] is None
    assert "already finished" in chat._handle({"chat": "42", "message_id": 1, "action": "ok"}).text
    assert chat.say("hello") is None                      # chatting outside a setup is ignored


def test_events_only_from_allowed_chats():
    def tap(chat, data):
        return {"callback_query": {"data": data, "message": {"message_id": 9, "chat": {"id": chat}, "text": "old"}}}

    got = events([tap(42, "w:x"), tap(999, "w:x"), tap(42, "ack:2026-12-25"),
                  {"message": {"chat": {"id": 42}, "text": "orion"}}, {"message": {"chat": {"id": 42}, "text": "/new"}}],
                 ["42"])
    assert got == [{"chat": "42", "message_id": 9, "action": "x"}, {"chat": "42", "text": "orion"}]
