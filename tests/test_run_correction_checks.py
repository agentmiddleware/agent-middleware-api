"""The correction-check runner must not report an unevaluated Ruff run as clean.

Rules 1 and 3 are counted from ``ruff check --statistics``. A config ruff
cannot parse exits non-zero with an empty stdout. Treating that as zero
findings hides the failure. Colored statistics must still count.
"""

from __future__ import annotations

import importlib.util
import subprocess
import tomllib
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]
_SCRIPT = _REPO / "scripts" / "run_correction_checks.py"
_spec = importlib.util.spec_from_file_location("run_correction_checks", _SCRIPT)
assert _spec is not None and _spec.loader is not None
runner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(runner)

_COLORED_STATISTICS = (
    "\x1b[1m36\x1b[0m\t\x1b[1;31mBLE001\x1b[0m\tblind-except\n"
    "\x1b[1m 9\x1b[0m\t\x1b[1;31mS110  \x1b[0m\ttry-except-pass\n"
)


def _patch_ruff(
    monkeypatch: pytest.MonkeyPatch, proc: subprocess.CompletedProcess[str]
) -> None:
    monkeypatch.setattr(runner, "_ruff_cmd", lambda: ["ruff"])

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return proc

    monkeypatch.setattr(runner.subprocess, "run", fake_run)


def test_unreadable_ruff_config_is_not_a_clean_report(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch_ruff(
        monkeypatch,
        subprocess.CompletedProcess(
            args=["ruff"],
            returncode=2,
            stdout="",
            stderr="TOML parse error at line 1, column 37\ninvalid string\n",
        ),
    )

    with pytest.raises(runner.RuffInvocationError, match="TOML parse error at line 1"):
        runner.run_ruff_rules()

    assert runner.main([]) == 1
    captured = capsys.readouterr()
    assert "(no findings)" not in captured.out
    assert "(not checked)" in captured.out
    assert "Rules 1 and 3 were not checked because ruff failed." in captured.out


def test_colored_ruff_statistics_are_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_ruff(
        monkeypatch,
        subprocess.CompletedProcess(
            args=["ruff"],
            returncode=0,
            stdout=_COLORED_STATISTICS,
            stderr="",
        ),
    )

    assert runner.run_ruff_rules() == {"BLE001": 36, "S110": 9}


def test_plain_ruff_statistics_are_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_ruff(
        monkeypatch,
        subprocess.CompletedProcess(
            args=["ruff"],
            returncode=0,
            stdout="36\tBLE001\tblind-except\n 9\tS110  \ttry-except-pass\n",
            stderr="",
        ),
    )

    assert runner.run_ruff_rules() == {"BLE001": 36, "S110": 9}


def test_report_only_ruff_config_is_toml() -> None:
    text = (_REPO / "tools/correction_checks/ruff-report-only.toml").read_text(
        encoding="utf-8"
    )
    assert tomllib.loads(text) == {
        "lint": {"select": ["BLE001", "S110", "S112", "PGH003"]},
    }


def test_lint_job_runs_literal_tool_check_strict() -> None:
    workflow = (_REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "run: python scripts/check_literal_tool_names.py --strict" in workflow
