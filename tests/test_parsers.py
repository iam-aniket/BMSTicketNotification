"""Parser tests against real pages captured on 2026-12-11 (Doomsday on sale at Nexus for Dec 17-20)."""

import pytest

from monitor import bms, district
from monitor.http import ParseError

OPEN = ["2026-12-11", "2026-12-12", "2026-12-13", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-19", "2026-12-20"]
KEYS = {"3D · English", "3D GOLD · English", "3D 4DX · English"}


def test_bms_open_date_lists_all_formats(cfg, fixture_html):
    page = bms.parse_page(fixture_html("bms_PVFF_20261217.html.gz"), cfg, "2026-12-17")
    assert page.is_requested_open
    assert page.open_dates == OPEN
    assert len(page.shows) == 15
    assert {s.key for s in page.shows} == KEYS
    gold = [s for s in page.shows if "GOLD" in s.key]
    assert gold and all(s.screen == "AUDI 11 GOLD" for s in gold)


def test_bms_unopened_date_falls_back_without_shows(cfg, fixture_html):
    page = bms.parse_page(fixture_html("bms_PVFF_req20261221_fallback.html.gz"), cfg, "2026-12-21")
    assert page.actual == "2026-12-11"
    assert not page.is_requested_open
    assert page.shows == []
    assert "2026-12-21" not in page.open_dates


def test_district_open_date_has_seats(cfg, fixture_html):
    page = district.parse_page(fixture_html("district_CD1022297_20261217.html.gz"), cfg, "2026-12-17")
    assert page.is_requested_open
    assert page.open_dates == OPEN
    assert len(page.shows) == 15
    assert {s.key for s in page.shows} == KEYS
    assert all(s.seats_total and s.seats_avail is not None for s in page.shows)


def test_district_unopened_date(cfg, fixture_html):
    page = district.parse_page(fixture_html("district_CD1022297_req20261225_unopened.html.gz"), cfg, "2026-12-25")
    assert not page.is_requested_open
    assert page.shows == []


def test_both_sites_report_same_sessions(cfg, fixture_html):
    b = bms.parse_page(fixture_html("bms_PVFF_20261217.html.gz"), cfg, "2026-12-17")
    d = district.parse_page(fixture_html("district_CD1022297_20261217.html.gz"), cfg, "2026-12-17")
    assert {(s.session_id, s.key) for s in b.shows} == {(s.session_id, s.key) for s in d.shows}


def test_name_regex_fallback_when_ids_change(cfg, fixture_html):
    cfg.bms_event_group = "EG_UNKNOWN"
    cfg.district_content_id = 1
    assert len(bms.parse_page(fixture_html("bms_PVFF_20261217.html.gz"), cfg, "2026-12-17").shows) == 15
    assert len(district.parse_page(fixture_html("district_CD1022297_20261217.html.gz"), cfg, "2026-12-17").shows) == 15


def test_language_filter(cfg, fixture_html):
    cfg.languages = ["Hindi"]
    assert bms.parse_page(fixture_html("bms_PVFF_20261217.html.gz"), cfg, "2026-12-17").shows == []
    assert district.parse_page(fixture_html("district_CD1022297_20261217.html.gz"), cfg, "2026-12-17").shows == []


@pytest.mark.parametrize("mod", [bms, district])
def test_garbage_page_raises_parse_error(cfg, mod):
    with pytest.raises(ParseError):
        mod.parse_page("<html><body>maintenance</body></html>", cfg, "2026-12-25")
