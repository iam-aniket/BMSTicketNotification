"""Any-theatre mode and the movie/theatre lists, against pages captured on 2026-12-26."""

import copy

import pytest

from monitor import bms, catalog, detector, district
from monitor.http import SiteBlocked
from monitor.models import CityPage, Show, SiteResult
from monitor.scanner import scan_city
from monitor.state import DEFAULT_STATE
from monitor.titles import title_matches
from monitor.watch import apply_watch

from .conftest import ist

D = "2026-12-27"
DOOMSDAY = {"id": "176735", "slug": "s-MV176735", "name": "Avengers: Doomsday", "bms_code": "ET00439706"}
JUMANJI = {"id": "207368", "slug": "s-MV207368", "name": "Jumanji: Open World", "bms_code": "ET00493813"}


def city_cfg(cfg, movie=DOOMSDAY, dates=(D,), venue_map=None):
    return apply_watch(cfg, {"movie": movie, "venue": None, "dates": list(dates), "priority": [],
                             "venue_map": venue_map or {}})


@pytest.mark.parametrize("a, b, same", [
    ("Anna from Mexico", "Anna From Mexico", True),
    ("Dune: Part Three", "Dune Part 3", True),
    ("Dune: Part Three", "Dune: Part Two", False),
    ("Lokah Chapter 1", "Lokah Chapter 1: Chandra", True),
    ("King", "King of Kotha", False),
    ("Toy Story", "Toy Story 5", False),
    ("Maatrubhumi", "", False),
])
def test_title_matching(a, b, same):
    assert title_matches(a, b) is same and title_matches(b, a) is same


def test_theatre_lists_are_paired_across_sites(fixture_html):
    merged = catalog.merge_theatres(
        catalog.parse_district_theatres(fixture_html("list_district_cinemas.html.gz")),
        catalog.parse_bms_theatres(fixture_html("list_bms_cinemas.html.gz")),
    )
    code = {t["district_id"]: t["bms_code"] for t in merged if t["district_id"]}
    assert code[1022297] == "PVFF"
    assert (code[56450], code[56451]) == ("CLGM", "CVLG")      # Lulu Mall and Lulu Mall VIP: same building
    assert (code[1022272], code[1022300]) == ("PVWW", "PPNX")  # VR and Phoenix are next door to each other
    assert code[1022303] == "PGWB"                             # nearest BMS venue is a different cinema
    assert sum(1 for c in code.values() if c) == 52
    assert len({t["key"] for t in merged}) == len(merged)


def test_district_movie_page(cfg, fixture_html):
    page = district.parse_city_page(fixture_html("district_movie_hindi_20261227.html.gz"), city_cfg(cfg), D)
    assert page.is_requested_open and page.open_dates[-1] == "2026-12-31"
    assert page.variant == "zdwDdFFDqQ" and len(page.variants) == 3
    assert len(page.shows) == 7 and len({s.cinema_key for s in page.shows}) == 4
    assert {s.language for s in page.shows} == {"Hindi"}


def test_bms_movie_page(cfg, fixture_html):
    c = city_cfg(cfg, venue_map={"CFBS": "7508"})
    page = bms.parse_city_page(fixture_html("bms_movie_2d_20261227.html.gz"), c, D)
    assert page.is_requested_open and page.open_dates[-1] == "2026-12-30"  # 31 Dec is shown but disabled
    assert len(page.variants) == 16
    assert len(page.shows) == 15 and "7508" in {s.cinema_key for s in page.shows}
    other = bms.parse_city_page(fixture_html("bms_movie_2d_20261227.html.gz"), c, "2027-01-08")
    assert not other.is_requested_open and other.shows == []


@pytest.mark.parametrize("mod, name", [(district, "district"), (bms, "bms")])
def test_movie_not_on_sale_yet_is_not_an_error(cfg, fixture_html, mod, name):
    page = mod.parse_city_page(fixture_html(f"{name}_movie_not_on_sale.html.gz"), city_cfg(cfg, JUMANJI), D)
    assert page.open_dates == [] and page.shows == [] and not page.is_requested_open


class FakeCity:
    name, max_requests = "district", 4

    def __init__(self, on_sale, fail=None):
        self.on_sale, self.fail, self.calls = on_sale, fail, []

    def fetch_city(self, d, variant=""):
        self.calls.append((variant, d))
        if self.fail:
            raise self.fail
        name = variant or "en"
        dates = self.on_sale.get(name, [])
        shows = [Show("district", d, "06:30 PM", "3D", name, cinema="PVR", cinema_key="1")] if d in dates else []
        return CityPage(requested=d, actual=d, open_dates=dates, shows=shows, variant=name, variants=["en", "hi"])


def test_city_scan_finds_new_dates_in_every_language_within_budget(cfg):
    c = city_cfg(cfg, dates=["2027-01-08", "2027-01-09"])
    site, mem = FakeCity({}), {}
    assert scan_city(site, c, mem, D).shows_by_date == {}
    assert site.calls == [("", "2027-01-08"), ("hi", "2027-01-08")]     # nothing on sale: one page per language

    site.on_sale, site.calls = {"hi": ["2027-01-09"]}, []
    r = scan_city(site, c, mem, D)
    assert r.ok and list(r.shows_by_date) == ["2027-01-09"]             # not the date that was asked for

    site.on_sale = {"en": ["2027-01-08", "2027-01-09"], "hi": ["2027-01-08", "2027-01-09"]}
    scan_city(site, c, mem, D)
    asked = []
    for _ in range(4):
        site.calls = []
        scan_city(site, c, mem, D)
        assert len(site.calls) <= site.max_requests
        asked += site.calls
    assert set(asked) == {(v, d) for v in ("en", "hi") for d in c.watch_dates}  # known dates are re-read in turn


def test_city_scan_reports_a_block_and_stops(cfg):
    site = FakeCity({}, fail=SiteBlocked("HTTP 403"))
    r = scan_city(site, city_cfg(cfg), {"variants": ["en", "hi"]}, D)
    assert not r.ok and r.error.startswith("blocked") and len(site.calls) == 1


def test_city_alerts_loud_once_then_silent_for_more_theatres(cfg):
    c, st, now = city_cfg(cfg), copy.deepcopy(DEFAULT_STATE), ist(2026, 12, 26)

    def show(key, name, fmt="3D", site="district"):
        return Show(site, D, "06:30 PM", fmt, "English", cinema=name, cinema_key=key)

    def detect(*shows):
        return detector.detect(c, st, {"district": SiteResult("district", True, [D], {D: list(shows)})}, now)

    first = detect(show("1", "PVR Orion"), show("2", "INOX Garuda"))
    assert [n.kind for n in first] == ["OPENED"] and not first[0].silent
    assert "2 theatres" in first[0].text and "PVR Orion" in first[0].text
    more = detect(show("1", "PVR Orion"), show("3", "Gopalan"), show("2", "INOX Garuda", fmt="IMAX 2D"))
    assert [n.kind for n in more] == ["MORE_THEATRES"] and more[0].silent
    assert "1 more theatre" in more[0].text and "2D IMAX" in more[0].text and "PVR Orion" not in more[0].text
    assert detect(show("3", "Gopalan: same place", site="bms")) == []
