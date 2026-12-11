"""GitHub Actions helpers."""

from __future__ import annotations

import os
from typing import Callable

from curl_cffi import requests as curl_requests


def disable_current_workflow(log: Callable[[str], None] = print) -> bool:
    """Disable this workflow via the REST API (needs `permissions: actions: write`)."""
    token = os.environ.get("GITHUB_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY")
    ref = os.environ.get("GITHUB_WORKFLOW_REF")  # owner/repo/.github/workflows/monitor.yml@refs/heads/main
    if not (token and repo and ref):
        return False
    workflow = ref.split("@", 1)[0].rsplit("/", 1)[-1]
    try:
        resp = curl_requests.put(
            f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/disable",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=20,
        )
    except Exception as exc:
        log(f"github: disable workflow failed: {type(exc).__name__}")
        return False
    log(f"github: disable workflow {workflow} -> HTTP {resp.status_code}")
    return resp.status_code == 204
