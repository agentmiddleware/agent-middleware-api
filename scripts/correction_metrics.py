#!/usr/bin/env python3
"""
Correction-to-check Phase 3 (FR11): metrics report against the baseline.

Reads the correction log (docs/correction-log.md), measures the current
violation counts for the three graduated rules, and — with --github —
adds merged/revert PR counts from the GitHub connector. Output is a
Markdown report (stdout, or a file with --output) in the shape of
docs/correction-metrics.md.

Baselines are the Phase 1 / Phase 2 measurements recorded in
docs/correction-to-check-rules.md:

  - Corrections logged at Phase 1 (2026-12-12, tree 291c521): 4
  - Rule 1 report-only count at Phase 2 (same tree, app/): 97 findings
    (81 BLE001, 15 S110, 1 S112)
  - Rule 1 bridge-file count on main at graduation: 45 findings, all
    covered by the per-file ignores in ruff.toml
  - Rule 2 at baseline: 0 findings; Rule 3 at baseline: 0 findings
  - Rule 4 (graduated 2026-12-14): baseline 28 silent findings in the
    2026-12-14 candidate census on main (98 in-scope noqa-BLE001 broad
    handlers), measured with the unrefined checker; the graduated
    checker (same-module log-helper calls, exception sinks, and
    metrics counters count as observable; the [rule4-accepted] marker
    honors downstream observability) is what the Rule 4 count below
    uses.

A measurement that cannot be taken (ruff missing or erroring, connector
unreachable, a source file the Rule 4 checker cannot parse) is reported
as "not measured" with the reason — never as a zero. A config Ruff
cannot parse is an error, not a clean result.

Usage:
  python scripts/correction_metrics.py [--github] [--output PATH]
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
LOG_PATH = REPO_ROOT / "docs" / "correction-log.md"
RUFF_CONFIG = REPO_ROOT / "tools" / "correction_checks" / "ruff-report-only.toml"
GITHUB_CLI = Path("/opt/hatch/bin/github")
GITHUB_OWNER = "agentmiddleware"
GITHUB_REPO = "agent-middleware-api"
REVERT_WINDOW_DAYS = 30
PR_PAGE_SIZE = 100
MAX_PR_PAGES = 20

BRIDGE_FILES = (
    "app/services/awi_playwright_bridge.py",
    "app/services/behavioral_sandbox.py",
    "app/services/iot_bridge.py",
    "app/services/awi_rag_engine.py",
)

BASELINE = {
    "corrections_logged": 4,
    "rule1_total": 97,
    "rule1_bridge_on_main": 45,
    "rule2": 0,
    "rule3": 0,
    "rule4": 28,
}

RULE1_CODES = ("BLE001", "S110", "S112")


def parse_correction_log(path: Path) -> tuple[int, int]:
    """Return (rows logged, rows converted to a deterministic check)."""
    logged = 0
    converted = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("|") or "---" in line or "Date" in line:
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 5:
            continue
        logged += 1
        check_cell = cells[4].lower()
        if check_cell.startswith(("rule ", "invariant")):
            converted += 1
    return logged, converted


def _ruff_cmd() -> list[str] | None:
    exe = shutil.which("ruff")
    if exe:
        return [exe]
    venv_ruff = REPO_ROOT / ".venv" / "bin" / "ruff"
    if venv_ruff.exists():
        return [str(venv_ruff)]
    return None


def run_ruff_counts(targets: list[str]) -> dict[str, int] | None:
    """Run report-only Ruff over targets; None means measurement failed."""
    cmd = _ruff_cmd()
    if cmd is None:
        return None
    proc = subprocess.run(
        [
            *cmd,
            "check",
            "--config",
            str(RUFF_CONFIG),
            "--exit-zero",
            "--statistics",
            *targets,
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    # --exit-zero makes findings exit 0; anything else (or an error on
    # stderr, e.g. an unparseable config) is a failed measurement, and a
    # failed measurement must never be reported as zero findings.
    if proc.returncode != 0 or "error" in proc.stderr.lower():
        return None
    counts: dict[str, int] = {}
    for line in proc.stdout.splitlines():
        match = re.match(r"\s*(\d+)\s+([A-Z]+\d+)\s+", line)
        if match:
            counts[match.group(2)] = int(match.group(1))
    return counts


def count_literal_tool_names() -> int:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import check_literal_tool_names as literal_check

    return len(literal_check.find_violations(REPO_ROOT))


def count_noqa_log_or_raise() -> tuple[int | None, str | None]:
    """(Rule 4 count, scan-failure reason).

    The count is None — reported as "not measured", never as zero —
    when the checker could not scan every file under ``app/``: a
    partial scan's zero would be a false measurement, because the
    unparseable file's handlers were never examined (PR #886 review).
    """
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import check_noqa_log_or_raise as noqa_check

    findings, _bridge_findings, scan_errors = noqa_check.scan_violations(REPO_ROOT)
    if scan_errors:
        names = ", ".join(
            sorted(path.relative_to(REPO_ROOT).as_posix() for path, _ in scan_errors)
        )
        return None, (
            f"{len(scan_errors)} file(s) could not be scanned ({names}), "
            "so the Rule 4 scan is incomplete"
        )
    return len(findings), None


def _fetch_closed_pr_page(page: int) -> list[dict[str, object]] | str:
    """One page of closed PRs via the connector; a str return is the reason
    the measurement failed (timeout, OS error, bad payload) so the caller
    can report "not measured" instead of aborting the whole report."""
    args = json.dumps(
        {
            "owner": GITHUB_OWNER,
            "repo": GITHUB_REPO,
            "state": "closed",
            "perPage": PR_PAGE_SIZE,
            "page": page,
        }
    )
    try:
        proc = subprocess.run(
            [
                str(GITHUB_CLI),
                "call-read-tool",
                "--name",
                "list_pull_requests",
                "--arguments-json",
                args,
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        return f"the GitHub connector call timed out after 120s (page {page})"
    except OSError as exc:
        return f"the GitHub connector call could not run: {exc}"
    if proc.returncode != 0:
        return f"the GitHub connector call exited {proc.returncode} (page {page})"
    try:
        payload = json.loads(proc.stdout)
        prs = json.loads(payload["result"]["content"][0]["text"])
    except (ValueError, KeyError, IndexError, TypeError):
        return "the GitHub connector returned unusable data"
    if not isinstance(prs, list):
        return "the GitHub connector returned unusable data"
    return prs


def github_pr_metrics() -> dict[str, object]:
    """Merged and revert PR counts for the trailing window, via connector.

    Pages through ALL of the closed-PR listing (PR_PAGE_SIZE per page)
    until a page comes back empty, capped at MAX_PR_PAGES pages, and
    filters by merged_at within the window client-side. There is no
    content-based early stop: the listing is not ordered by merge time,
    so a page with no in-window merge says nothing about later pages.
    When an empty page is reached the scan is exhausted and the counts
    are exact; only hitting the page cap makes them a floor. On any
    failure the result is {"error": reason} so the report says
    "not measured" with the reason.
    """
    if not GITHUB_CLI.exists():
        return {"error": f"the GitHub connector CLI was not found at {GITHUB_CLI}"}
    cutoff = datetime.now(timezone.utc) - timedelta(days=REVERT_WINDOW_DAYS)
    merged = 0
    reverts = 0
    seen: set[int] = set()
    pages = 0
    capped = False
    exhausted = False
    for page in range(1, MAX_PR_PAGES + 1):
        result = _fetch_closed_pr_page(page)
        if isinstance(result, str):
            return {"error": result}
        pages = page
        if not result:
            exhausted = True
            break
        for pr in result:
            merged_at = pr.get("merged_at")
            if not isinstance(merged_at, str):
                continue
            merged_dt = datetime.fromisoformat(merged_at.replace("Z", "+00:00"))
            if merged_dt >= cutoff:
                number = pr.get("number")
                if isinstance(number, int) and number in seen:
                    continue
                if isinstance(number, int):
                    seen.add(number)
                merged += 1
                if str(pr.get("title", "")).startswith("Revert"):
                    reverts += 1
    else:
        capped = True
    return {
        "merged": merged,
        "reverts": reverts,
        "window_days": REVERT_WINDOW_DAYS,
        "pages": pages,
        "capped": capped,
        "exhausted": exhausted,
    }


def _count_cell(value: int | None) -> str:
    return str(value) if value is not None else "not measured"


def build_report(*, with_github: bool) -> str:
    today = datetime.now(timezone.utc).date().isoformat()
    logged, converted = parse_correction_log(LOG_PATH)
    app_counts = run_ruff_counts(["app/"])
    bridge_counts = run_ruff_counts(list(BRIDGE_FILES))
    rule2_now = count_literal_tool_names()
    rule4_now, rule4_scan_error = count_noqa_log_or_raise()
    rule4_note: list[str] = []
    if rule4_scan_error is not None:
        rule4_note = [
            f"Rule 4 count: not measured — {rule4_scan_error}.",
            "",
        ]

    rule1_now = None
    rule3_now = None
    if app_counts is not None:
        rule1_now = sum(app_counts.get(code, 0) for code in RULE1_CODES)
        rule3_now = app_counts.get("PGH003", 0)
    bridge_now = None
    if bridge_counts is not None:
        bridge_now = sum(bridge_counts.get(code, 0) for code in RULE1_CODES)

    lines = [
        "# Correction-to-check metrics",
        "",
        f"Generated {today} by `python scripts/correction_metrics.py"
        + (" --github" if with_github else "")
        + "`. Baselines are the Phase 1 / Phase 2 measurements recorded in",
        "`docs/correction-to-check-rules.md` (tree `291c521`, 2026-12-12) and",
        "the graduation re-run on main. A count that could not be taken is",
        'reported as "not measured", never as zero.',
        "",
        "## Corrections",
        "",
        "| Metric | Baseline | Current |",
        "| --- | ---: | ---: |",
        f"| Corrections logged | {BASELINE['corrections_logged']} | {logged} |",
        f"| Corrections converted to a check | 2 | {converted} |",
        "",
        "## Rule violations (report-only counts, `app/` unless noted)",
        "",
        "| Rule | Baseline | Current |",
        "| --- | ---: | ---: |",
        f"| Rule 1 — BLE001+S110+S112 | {BASELINE['rule1_total']} | "
        f"{_count_cell(rule1_now)} |",
        f"| Rule 1 — bridge files only (exempt by per-file ignore) | "
        f"{BASELINE['rule1_bridge_on_main']} | {_count_cell(bridge_now)} |",
        f"| Rule 2 — literal tool names | {BASELINE['rule2']} | {rule2_now} |",
        f"| Rule 3 — PGH003 (uncoded type: ignore) | {BASELINE['rule3']} | "
        f"{_count_cell(rule3_now)} |",
        f"| Rule 4 — noqa'd broad catch must log or re-raise | "
        f"{BASELINE['rule4']} | {_count_cell(rule4_now)} |",
        "",
        *rule4_note,
        "Rule 4 graduated 2026-12-14 with Christopher's approval: CI runs",
        "`scripts/check_noqa_log_or_raise.py --strict` beside the Rule 2",
        "step, so a silent noqa'd catch blocks the merge. Its baseline is",
        "the 2026-12-14 candidate census (28 silent of 98 in-scope",
        "handlers, unrefined checker); the current count uses the",
        "graduated checker, which also counts same-module logging",
        "helpers, exception sinks, and metrics counters as observable,",
        "and honors the [rule4-accepted] marker for the two sites whose",
        "observability lives downstream (jev_guard's verdict, the",
        "health payload).",
        "",
        "The blocking configs are the law: on a clean tree the graduated",
        "rules report zero *unexempted* findings (every remaining instance",
        "carries a per-finding noqa reason or a bridge per-file ignore). The",
        "report-only counts above are the trend signal — they should stay",
        "flat or fall; a rise means new code is copying the old pattern.",
        "",
        "## Pull requests",
        "",
    ]
    if with_github:
        pr_metrics = github_pr_metrics()
        if "error" in pr_metrics:
            lines.append(
                f"Merged / revert PR counts: not measured — {pr_metrics['error']}."
            )
        else:
            merged = int(pr_metrics["merged"])  # type: ignore[arg-type]
            reverts = int(pr_metrics["reverts"])  # type: ignore[arg-type]
            pages = int(pr_metrics["pages"])  # type: ignore[arg-type]
            rate = f"{reverts / merged:.1%}" if merged else "n/a (no merges)"
            if pr_metrics["capped"]:
                method = (
                    f"at {PR_PAGE_SIZE} per page — {pages} page(s) read; the",
                    f"{MAX_PR_PAGES}-page cap was hit before an empty page,",
                    "so pagination did not exhaust the listing).",
                )
            else:
                method = (
                    f"at {PR_PAGE_SIZE} per page — {pages} page(s) read,",
                    "exhausted: paging ran until an empty page, so the",
                    "counts below are exact, not a floor).",
                )
            lines += [
                f"Window: trailing {REVERT_WINDOW_DAYS} days, via the GitHub",
                "connector (`list_pull_requests`, state=closed, full",
                "pagination",
                *method,
                'A revert is a merged PR whose title starts with "Revert".',
            ]
            if pr_metrics["capped"]:
                lines += [
                    "",
                    "Note: the page cap was hit, so the counts below are a",
                    "floor — older in-window merges may be omitted.",
                ]
            lines += [
                "",
                "| Metric | Current |",
                "| --- | ---: |",
                f"| PRs merged in window | {merged} |",
                f"| Revert PRs merged in window | {reverts} |",
                f"| Revert rate | {rate} |",
            ]
    else:
        lines.append(
            "Merged / revert PR counts: not measured in this run — re-run "
            "with `--github` to include them."
        )
    lines += [
        "",
        "## Not yet measured",
        "",
        "- Review findings per PR (review comments pointing at a pattern a",
        "  check could catch): no reliable automated count yet — review",
        "  threads mix bots, humans, and fixed findings. Needs a sampling",
        "  method before it can be reported honestly.",
        "- Verification-artifact share of PRs: measurable from the first PR",
        "  that runs the `pr_verification` CI job (Phase 3, FR10); no PR",
        "  has run it yet at this report's date.",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--github",
        action="store_true",
        help="Include merged/revert PR counts via the GitHub connector.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Write the report to this path instead of stdout.",
    )
    args = parser.parse_args(argv)
    report = build_report(with_github=args.github)
    if args.output is not None:
        args.output.write_text(report, encoding="utf-8")
        print(f"wrote {args.output}")
    else:
        print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
