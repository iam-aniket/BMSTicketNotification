"""HTTP transport: browser TLS impersonation, request pacing and block detection."""

from __future__ import annotations

import os
import random
import time
from typing import Callable, Dict, List, Optional, Tuple

from curl_cffi import requests as curl_requests

# Cloudflare (BMS) scores the TLS/HTTP2 handshake, so plain clients get a 403 challenge.
# Safari passed for BMS and Chrome for District in live tests (2026-12-11).
IMPERSONATE = {"bms": "safari", "district": "chrome"}

_CHALLENGE_MARKERS = ("<title>Just a moment", "cf-chl-", "Attention Required! | Cloudflare", "Access Denied")


class FetchError(Exception):
    """Network failure or unexpected HTTP status."""

    sig = "fetch"


class SiteBlocked(FetchError):
    """Bot protection answered (403/429/challenge page)."""

    sig = "blocked"


class ParseError(Exception):
    """Page loaded but the expected embedded state was missing or malformed."""

    sig = "parse"


def proxies_from_env(value: Optional[str] = None) -> List[Optional[str]]:
    """SCRAPE_PROXIES='socks5h://127.0.0.1:40000,socks5h://127.0.0.1:9050' -> tried in order.

    GitHub-hosted runners (Microsoft IPs) get 403 from both sites, so on Actions all scraping goes
    through Cloudflare WARP (proxy mode) with Tor as a District-only fallback. Unset = direct.
    """
    raw = os.environ.get("SCRAPE_PROXIES", "") if value is None else value
    items = [p.strip() for p in raw.split(",") if p.strip()]
    return items or [None]


def _route_name(proxy: Optional[str]) -> str:
    if not proxy:
        return "direct"
    return {"40000": "warp", "9050": "tor"}.get(proxy.rsplit(":", 1)[-1], proxy.split("://")[0])


class SiteHttp:
    def __init__(
        self,
        site: str,
        gap_s: Tuple[float, float] = (3.0, 7.0),
        timeout: float = 25.0,
        sleep: Callable[[float], None] = time.sleep,
        impersonate: Optional[str] = None,
        proxies: Optional[List[Optional[str]]] = None,
    ):
        self.site = site
        self.gap_s = gap_s
        self.timeout = timeout
        self._sleep = sleep
        self.impersonate = impersonate or IMPERSONATE.get(site, "chrome")
        self.session = curl_requests.Session(impersonate=self.impersonate)
        self.proxies = proxies if proxies is not None else proxies_from_env()
        self.route = _route_name(self.proxies[0])
        self._last = 0.0
        self.requests = 0

    def _pace(self) -> None:
        if not self._last:
            return
        wait = random.uniform(*self.gap_s) - (time.monotonic() - self._last)
        if wait > 0:
            self._sleep(wait)

    def get(self, url: str, headers: Optional[Dict[str, str]] = None) -> str:
        """Fetch through each configured route in order until one isn't blocked or failing."""
        self._pace()
        hdrs = {"Accept-Language": "en-IN,en;q=0.9"}
        hdrs.update(headers or {})
        errors = []
        first_exc: Optional[FetchError] = None
        for proxy in self.proxies:
            try:
                text = self._get_once(url, hdrs, proxy)
                self.route = _route_name(proxy)
                return text
            except FetchError as exc:
                errors.append(f"{_route_name(proxy)}: {exc}")
                first_exc = first_exc or exc
        assert first_exc is not None
        # Classify by the primary route's failure; include every route's error for the health alert.
        raise type(first_exc)("; ".join(errors) if len(errors) > 1 else str(first_exc))

    def _get_once(self, url: str, hdrs: Dict[str, str], proxy: Optional[str]) -> str:
        kwargs = {"proxy": proxy} if proxy else {}
        try:
            resp = self.session.get(url, headers=hdrs, timeout=self.timeout, allow_redirects=True, **kwargs)
        except Exception as exc:  # transport-level failure (incl. proxy down)
            raise FetchError(f"{type(exc).__name__}: {str(exc)[:160]}") from exc
        finally:
            self._last = time.monotonic()
            self.requests += 1
        status = resp.status_code
        text = resp.text or ""
        if status in (403, 429) or (status == 503 and any(m in text for m in _CHALLENGE_MARKERS)):
            raise SiteBlocked(f"HTTP {status}")
        if status != 200:
            raise FetchError(f"HTTP {status}")
        if any(m in text[:4000] for m in _CHALLENGE_MARKERS):
            raise SiteBlocked("challenge page")
        return text
