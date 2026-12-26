"""GitHub Actions helpers: switch this repo's workflows off and on (needs `actions: write`)."""

from __future__ import annotations

import os
from typing import Callable, Optional

from curl_cffi import requests as curl_requests

MONITOR = "monitor.yml"
WATCHDOG = "watchdog.yml"


def on_actions() -> bool:
    return bool(os.environ.get("GITHUB_TOKEN") and os.environ.get("GITHUB_REPOSITORY"))


def _api(method: str, path: str, log: Callable[[str], None]) -> Optional[object]:
    """Response on 2xx, else None."""
    try:
        resp = curl_requests.request(
            method,
            f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/actions/{path}",
            headers={
                "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "ticket-monitor",  # GitHub answers 403 without one
            },
            timeout=20,
        )
    except Exception as exc:
        log(f"github: {method} {path} failed: {type(exc).__name__}")
        return None
    log(f"github: {method} {path} -> HTTP {resp.status_code}")
    return resp if 200 <= resp.status_code < 300 else None


def set_workflow(name: str, enabled: bool, log: Callable[[str], None] = print) -> bool:
    if not on_actions():
        return False
    if _api("PUT", f"workflows/{name}/{'enable' if enabled else 'disable'}", log):
        return True
    # GitHub also answers 403 when the workflow is already in that state.
    current = _api("GET", f"workflows/{name}", log)
    return bool(current) and (current.json().get("state") == "active") == enabled


def stop_workflows(log: Callable[[str], None] = print) -> bool:
    """Disable the monitor and the watchdog, and cancel the monitor run queued behind this one."""
    if not on_actions():
        return False
    ok = all([set_workflow(name, False, log) for name in (MONITOR, WATCHDOG)])
    resp = _api("GET", f"workflows/{MONITOR}/runs?per_page=20", log)
    me = os.environ.get("GITHUB_RUN_ID", "")
    for run in (resp.json().get("workflow_runs") or []) if resp else []:
        if run.get("status") != "completed" and str(run.get("id")) != me:
            _api("POST", f"runs/{run['id']}/cancel", log)
    return ok
