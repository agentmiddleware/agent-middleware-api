#!/usr/bin/env python3
"""
Run all AMW correction-to-check rules in REPORT-ONLY mode.

These rules began as repeated human corrections of coding agents (see
docs/correction-log.md). Per Lauren Tan's "All Code Is Slop (Except Mine)"
principle, each correction becomes a deterministic check instead of another
line of prose — but a check only becomes *required* on Christopher's
individual approval. Until then every rule here reports and exits 0.

Rules:
  1. Blind / silent excepts (Ruff BLE001 + S110 + S112, report-only config
     in tools/correction_checks/ruff-report-only.toml).
     Root-cause fix: narrow the except to the exception you expect, or
     log/re-raise with context. Never catch `Exception` just to move on,
     and never swallow a failure with `except ...: pass`.
  2. Literal tool names in permit-minting code
     (scripts/check_literal_tool_names.py).
     Root-cause fix: name tools by registry public ID, resolved from the
     registry — never by a literal display name.
  3. `# type: ignore` must carry an error code (Ruff PGH003, same
     report-only config; optionally cross-checked with mypy
     --enable-error-code ignore-without-code via --mypy).
     Root-cause fix: write `# type: ignore[some-code]` and, better, fix
     the typing so the ignore can go away.

Usage:
  python scripts/run_correction_checks.py [--mypy] [--strict]

--strict exits 1 if any rule reports findings. That is the future required
mode; do not use it in CI without Christopher's approval for each rule.
A ruff process that exits non-zero did not evaluate Rules 1 and 3, and the
runner exits 1. ``--exit-zero`` covers lint findings only. An unreadable
config is a failed check.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RUFF_CONFIG = REPO_ROOT / "tools" / "correction_checks" / "ruff-report-only.toml"
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*m")


class RuffInvocationError(RuntimeError):
    """Ruff did not evaluate Rules 1 and 3."""


def _strip_ansi(text: str) -> str:
    return _ANSI_ESCAPE.sub("", text)


GUIDANCE = {
    "BLE001": (
        "blind except: narrow to the expected exception, or log/re-raise "
        "with context — do not catch Exception to move on"
    ),
    "S110": "silent except: pass — log, re-raise, or handle; never swallow",
    "S112": "silent except: continue — log, re-raise, or handle; never swallow",
    "PGH003": (
        "uncoded type: ignore — add the error code, e.g. "
        "# type: ignore[attr-defined], or fix the typing and drop the ignore"
    ),
}


def _ruff_cmd() -> list[str] | None:
    exe = shutil.which("ruff")
    if exe:
        return [exe]
    venv_ruff = REPO_ROOT / ".venv" / "bin" / "ruff"
    if venv_ruff.exists():
        return [str(venv_ruff)]
    return None


def run_ruff_rules() -> dict[str, int]:
    cmd = _ruff_cmd()
    if cmd is None:
        print("ruff: NOT FOUND (install ruff or use the repo .venv) — skipped")
        return {}
    proc = subprocess.run(
        [
            *cmd,
            "check",
            "--config",
            str(RUFF_CONFIG),
            "--exit-zero",
            "--statistics",
            "app/",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    # --exit-zero forces lint findings to exit 0. Any other status means the
    # rules were not evaluated (unreadable config, bad invocation). An empty
    # report is not a clean tree.
    if proc.returncode != 0:
        detail = _strip_ansi(proc.stderr or proc.stdout or "").strip()
        print(f"ruff: exited {proc.returncode}; Rules 1 and 3 were not evaluated")
        if detail:
            print(detail)
        raise RuffInvocationError(detail or f"ruff exited {proc.returncode}")
    counts: dict[str, int] = {}
    for line in _strip_ansi(proc.stdout).splitlines():
        match = re.match(r"\s*(\d+)\s+([A-Z]+\d+)\s+", line)
        if match:
            counts[match.group(2)] = int(match.group(1))
    return counts


def run_literal_check(strict: bool) -> int:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import check_literal_tool_names as literal_check

    findings = literal_check.find_violations(REPO_ROOT)
    for path, line, literal in findings:
        rel = path.relative_to(REPO_ROOT)
        print(f"{rel}:{line}: LITERAL-TOOL-NAME: {literal!r}")
        print(f"  FIX: {literal_check.FIX_MESSAGE}")
    print(f"literal-tool-name findings: {len(findings)}")
    return len(findings)


def run_mypy_rule() -> int | None:
    exe = shutil.which("mypy")
    if not exe:
        venv_mypy = REPO_ROOT / ".venv" / "bin" / "mypy"
        exe = str(venv_mypy) if venv_mypy.exists() else None
    if not exe:
        print("mypy: NOT FOUND — skipped")
        return None
    proc = subprocess.run(
        [exe, "app/", "--enable-error-code", "ignore-without-code"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    hits = [
        line
        for line in (proc.stdout + proc.stderr).splitlines()
        if "ignore-without-code" in line
    ]
    for line in hits:
        print(line)
    print(f"mypy ignore-without-code findings: {len(hits)}")
    return len(hits)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mypy", action="store_true", help="Also cross-check rule 3 with mypy."
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit 1 on any finding (future required mode; needs approval).",
    )
    args = parser.parse_args(argv)

    print("=== Correction-to-check rules — REPORT-ONLY (nothing blocks) ===\n")
    print("Rule 1 + Rule 3 (Ruff, report-only config):")
    ruff_failed = False
    try:
        counts = run_ruff_rules()
    except RuffInvocationError:
        ruff_failed = True
        counts = {}
    total_ruff = 0
    if ruff_failed:
        print("  (not checked)")
    else:
        for code in sorted(counts):
            print(f"  {code}: {counts[code]}  — {GUIDANCE.get(code, '')}")
            total_ruff += counts[code]
        if not counts:
            print("  (no findings)")
    print("\nRule 2 (literal tool names in permit-minting code):")
    literal_findings = run_literal_check(args.strict)
    mypy_findings = None
    if args.mypy:
        print("\nRule 3 cross-check (mypy):")
        mypy_findings = run_mypy_rule()

    total = total_ruff + literal_findings + (mypy_findings or 0)
    if ruff_failed:
        print(
            "\nSummary: Rules 1 and 3 were not checked because ruff failed. "
            f"Literal-tool-name findings: {literal_findings}. Exit code is 1."
        )
        return 1
    print(
        f"\nSummary (report-only): {total} finding(s) across all rules. "
        "Exit code stays 0 unless --strict was passed."
    )
    return 1 if (args.strict and total > 0) else 0


if __name__ == "__main__":
    sys.exit(main())
