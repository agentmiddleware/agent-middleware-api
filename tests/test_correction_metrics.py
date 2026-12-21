"""Tests for scripts/correction_metrics.py GitHub metrics (FR11).

The GitHub counts come from the connector CLI via subprocess. These tests
mock that subprocess layer — no live GitHub calls — and pin the failure
behavior (a timeout or OS error reports "not measured" with the reason
instead of aborting the report) and the pagination behavior (pages are
read in full until an empty page — never stopping early on a page with
no in-window merge, since the listing is not ordered by merge time —
capped at MAX_PR_PAGES, which marks the counts as a floor).
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "correction_metrics.py"
_spec = importlib.util.spec_from_file_location("correction_metrics", _SCRIPT)
assert _spec is not None and _spec.loader is not None
metrics = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(metrics)


def _merged_at(days_ago: int) -> str:
    when = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def _pr(number: int, days_ago: int | None, title: str = "Some change") -> dict:
    return {
        "number": number,
        "title": title,
        "merged_at": None if days_ago is None else _merged_at(days_ago),
    }


class _Proc:
    def __init__(self, prs: list[dict]) -> None:
        self.returncode = 0
        self.stdout = json.dumps({"result": {"content": [{"text": json.dumps(prs)}]}})
        self.stderr = ""


def _install_fake_run(
    monkeypatch: pytest.MonkeyPatch,
    pages: dict[int, list[dict]],
    calls: list[int],
) -> None:
    def fake_run(cmd: list[str], **kwargs: object) -> _Proc:
        args = json.loads(cmd[cmd.index("--arguments-json") + 1])
        page = int(args["page"])
        calls.append(page)
        return _Proc(pages.get(page, []))

    monkeypatch.setattr(metrics.subprocess, "run", fake_run)
    monkeypatch.setattr(metrics, "GITHUB_CLI", Path(__file__))


def test_connector_timeout_reports_not_measured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def raising_run(cmd: list[str], **kwargs: object) -> _Proc:
        raise subprocess.TimeoutExpired(cmd="github", timeout=120)

    monkeypatch.setattr(metrics.subprocess, "run", raising_run)
    monkeypatch.setattr(metrics, "GITHUB_CLI", Path(__file__))
    assert metrics.github_pr_metrics() == {
        "error": "the GitHub connector call timed out after 120s (page 1)"
    }


def test_connector_oserror_reports_not_measured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def raising_run(cmd: list[str], **kwargs: object) -> _Proc:
        raise OSError("boom")

    monkeypatch.setattr(metrics.subprocess, "run", raising_run)
    monkeypatch.setattr(metrics, "GITHUB_CLI", Path(__file__))
    assert metrics.github_pr_metrics() == {
        "error": "the GitHub connector call could not run: boom"
    }


def test_pagination_continues_past_page_with_no_in_window_merge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []
    _install_fake_run(
        monkeypatch,
        {
            1: [_pr(11, 1), _pr(12, 2, title="Revert the thing")],
            2: [_pr(13, 60), _pr(14, None)],
            3: [_pr(15, 1)],
            4: [],
        },
        calls,
    )
    assert metrics.github_pr_metrics() == {
        "merged": 3,
        "reverts": 1,
        "window_days": 30,
        "pages": 4,
        "capped": False,
        "exhausted": True,
    }
    assert calls == [1, 2, 3, 4]


def test_pagination_stops_at_empty_page(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    _install_fake_run(
        monkeypatch,
        {
            1: [_pr(11, 1)],
            2: [],
            3: [_pr(12, 1)],
        },
        calls,
    )
    assert metrics.github_pr_metrics() == {
        "merged": 1,
        "reverts": 0,
        "window_days": 30,
        "pages": 2,
        "capped": False,
        "exhausted": True,
    }
    assert calls == [1, 2]


def test_pagination_stops_at_page_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    _install_fake_run(
        monkeypatch,
        {page: [_pr(100 + page, 1)] for page in range(1, 22)},
        calls,
    )
    assert metrics.github_pr_metrics() == {
        "merged": 20,
        "reverts": 0,
        "window_days": 30,
        "pages": 20,
        "capped": True,
        "exhausted": False,
    }
    assert calls == list(range(1, 21))


def test_pagination_empty_first_page(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    _install_fake_run(monkeypatch, {1: []}, calls)
    assert metrics.github_pr_metrics() == {
        "merged": 0,
        "reverts": 0,
        "window_days": 30,
        "pages": 1,
        "capped": False,
        "exhausted": True,
    }
    assert calls == [1]


def _install_noqa_scan(
    monkeypatch: pytest.MonkeyPatch,
    result: tuple[list, list, list],
) -> None:
    """Stub the Rule 4 checker at its scan_violations interface."""
    stub = SimpleNamespace(scan_violations=lambda root: result)
    monkeypatch.setitem(sys.modules, "check_noqa_log_or_raise", stub)


def test_rule4_count_is_not_measured_when_a_file_fails_to_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken = metrics.REPO_ROOT / "app" / "broken.py"
    _install_noqa_scan(monkeypatch, ([], [], [(broken, "SyntaxError: invalid syntax")]))
    count, reason = metrics.count_noqa_log_or_raise()
    assert count is None
    assert reason is not None
    assert "app/broken.py" in reason


def test_rule4_count_is_measured_on_a_complete_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_noqa_scan(monkeypatch, ([], [], []))
    assert metrics.count_noqa_log_or_raise() == (0, None)
