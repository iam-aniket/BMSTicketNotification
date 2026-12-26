from types import SimpleNamespace

from monitor import github


def test_full_stop_disables_both_workflows_and_cancels_only_the_queued_run(monkeypatch):
    calls = []

    def fake_request(method, url, headers, timeout):
        assert headers["User-Agent"]                       # GitHub rejects requests without one
        calls.append((method, url.split("/actions/")[1]))
        runs = [{"id": 1, "status": "pending"}, {"id": 2, "status": "in_progress"}, {"id": 3, "status": "completed"}]
        return SimpleNamespace(status_code=200, json=lambda: {"workflow_runs": runs})

    monkeypatch.setattr(github.curl_requests, "request", fake_request)
    for key, value in {"GITHUB_TOKEN": "t", "GITHUB_REPOSITORY": "me/repo", "GITHUB_RUN_ID": "2"}.items():
        monkeypatch.setenv(key, value)
    assert github.stop_workflows(log=lambda _: None)
    assert calls[:2] == [("PUT", "workflows/monitor.yml/disable"), ("PUT", "workflows/watchdog.yml/disable")]
    assert [c for c in calls if c[0] == "POST"] == [("POST", "runs/1/cancel")]


def test_already_disabled_workflow_counts_as_disabled(monkeypatch):
    def fake_request(method, url, headers, timeout):
        return SimpleNamespace(status_code=403 if method == "PUT" else 200, json=lambda: {"state": "disabled_manually"})

    monkeypatch.setattr(github.curl_requests, "request", fake_request)
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setenv("GITHUB_REPOSITORY", "me/repo")
    assert github.set_workflow("watchdog.yml", False, lambda _: None)
    assert not github.set_workflow("watchdog.yml", True, lambda _: None)
