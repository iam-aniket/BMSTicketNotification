"""Proxy-route fallback in SiteHttp (no network)."""

import pytest

from monitor.http import FetchError, SiteBlocked, SiteHttp, proxies_from_env

WARP, TOR = "socks5h://127.0.0.1:40000", "socks5h://127.0.0.1:9050"


class Resp:
    def __init__(self, status, text="<html>__NEXT_DATA__</html>"):
        self.status_code, self.text = status, text


class FakeSession:
    def __init__(self, by_proxy):
        self.by_proxy, self.calls = by_proxy, []

    def get(self, url, proxy=None, **_):
        self.calls.append(proxy)
        outcome = self.by_proxy[proxy]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def http_with(by_proxy, proxies):
    h = SiteHttp("district", proxies=proxies, sleep=lambda *_: None)
    h.session = FakeSession(by_proxy)
    return h


def test_env_parsing():
    assert proxies_from_env("") == [None]
    assert proxies_from_env(f" {WARP} , {TOR} ") == [WARP, TOR]


def test_primary_route_used_when_ok():
    h = http_with({WARP: Resp(200), TOR: Resp(200)}, [WARP, TOR])
    assert "__NEXT_DATA__" in h.get("https://x")
    assert h.session.calls == [WARP] and h.route == "warp"


def test_falls_back_to_tor_when_warp_down():
    h = http_with({WARP: OSError("proxy refused"), TOR: Resp(200)}, [WARP, TOR])
    h.get("https://x")
    assert h.session.calls == [WARP, TOR] and h.route == "tor" and h.requests == 2


def test_all_routes_fail_reports_primary_category_and_every_error():
    h = http_with({WARP: Resp(403), TOR: OSError("timeout")}, [WARP, TOR])
    with pytest.raises(SiteBlocked) as exc:
        h.get("https://x")
    assert "warp: HTTP 403" in str(exc.value) and "tor: OSError" in str(exc.value)


def test_direct_when_no_proxies():
    h = http_with({None: Resp(500)}, [None])
    with pytest.raises(FetchError):
        h.get("https://x")
    assert h.session.calls == [None]
