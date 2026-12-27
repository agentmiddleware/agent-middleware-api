# Correction-to-check rules (REQUIRED since 2026-12-12)

Origin: Lauren Tan, "All Code Is Slop (Except Mine)" — every correction of
an agent becomes a deterministic check, or the problem is designed away,
instead of becoming another line of prose in a rules file. Corrections are
logged in `docs/correction-log.md`; this document is the three rules built
from the first log entries.

**Status: all three rules are REQUIRED.** They were built report-only on
2026-12-12 and graduated the same day on Christopher's approval ("Graduate
all three, with the Rule 1 shape in the packet"): `BLE001`/`S110`/`S112`
and `PGH003` are in the blocking `ruff.toml` select, Rule 2 runs with
`--strict` in the `lint` job of `.github/workflows/ci.yml`, and `mypy.ini`
carries `enable_error_code = ignore-without-code`. The report-only config
and runner remain as a trend tool; the blocking configs are the law.
Per-file ignores for the four bridge files and per-finding
`# noqa: CODE -- <reason>` exemptions are declared in `ruff.toml` and at
each finding site — those are the ONLY exemptions, and each names its
reason. The one behavior fix that landed with graduation: the silent
reconciliation fall-through in `app/services/idempotency.py` now logs a
warning before falling through to the normal wait path.

Run everything:

```bash
python scripts/run_correction_checks.py           # rules 1–3 (Ruff + literal check)
python scripts/run_correction_checks.py --mypy    # + mypy cross-check for rule 3
```

Baseline on the Phase 1 tree (worktree at `291c521`, 2026-12-12):
Rule 1 → 97 findings (81 BLE001, 15 S110, 1 S112). Rule 2 → 0 findings.
Rule 3 → 0 findings (all 53 `type: ignore` in `app/` already carry codes).

## Rule 1 — No blind or silent excepts (Ruff BLE001, S110, S112)

Config: blocking select in `ruff.toml` (graduated 2026-12-12), with
per-file ignores there for the four bridge files
(`awi_playwright_bridge.py`, `behavioral_sandbox.py`, `iot_bridge.py`,
`awi_rag_engine.py` — boundary code whose broad catches are the design,
47 of the 97 baseline findings) and a per-finding
`# noqa: CODE -- <reason>` on every other baseline finding. New code gets
no exemption: narrow, log/re-raise, or add a noqa with a real reason.
The report-only config (`tools/correction_checks/ruff-report-only.toml`)
still exists for trend counts.

Why: `except Exception` is the established pattern in this codebase (182
grep hits in `app/`), so agents copy it. A blind catch hides the root cause;
a silent `except: pass` hides the failure entirely.

Root-cause fix (what the agent should do instead):

- Narrow the `except` to the specific exception you actually expect.
- If a broad catch is genuinely required (boundary/cleanup code), log the
  exception with context and re-raise or return an explicit failure —
  never swallow it silently.
- Do not "fix" a BLE001 by adding a comment explaining why the broad catch
  is justified. Comments are not enforceable; that is the failure mode this
  loop exists to remove.

Triage note (baseline): findings concentrate in integration bridges —
`app/services/awi_playwright_bridge.py` alone has 28 of 97. Triage those
files first; many bridge catches are deliberate boundary handling and will
need log-and-re-raise rather than narrowing. Count trend matters more than
the absolute number: new code should add zero.

Required since 2026-12-12: `BLE001`, `S110`, `S112` are in `ruff.toml`'s
select, so `ruff check .` in CI enforces this rule.

## Rule 2 — No literal tool names in permit-minting code

Script: `scripts/check_literal_tool_names.py` (standalone; `--strict`
exits 1 on findings). Modeled on `scripts/export_openapi.py` /
`scripts/generate_sim_inventory.py` (`--check`-style CI drift checks).

Why: on 2026-12-12 the permit kit minted/scoped/verified permits with the
literal name `partner.echo`; the staging registry knows tools only by
registry public ID, so the handoffs were rejected — twice in one day.

Root-cause fix (printed with every finding): name the tool by its registry
public ID (e.g. `finance.e89d...`), resolved from the registry at runtime,
in the mint body, scopes, invoke name, and receipt-claim check. Literals
belong only at the tool's definition site or in a `*_TOOL_ID` constant.

Scope: the script discovers tool names defined in `app/` and scans
permit-minting modules (path contains `permit`, or the module calls
`create_permit` / `issue_permit` / `mint_permit`). Baseline: 0 findings —
`partner.echo` appears in `app/` only at its definition
(`app/partner_mcp.py`) and in a comment example. Unit tests:
`tests/test_check_literal_tool_names.py`.

Required since 2026-12-12: the `lint` job of `.github/workflows/ci.yml`
runs the script with `--strict`, so a finding blocks the merge. The
separate `correction-checks-report` workflow still runs everything
report-only as a trend signal.

## Rule 3 — `# type: ignore` must carry an error code (Ruff PGH003)

Config: `PGH003` in the blocking `ruff.toml` select, plus
`enable_error_code = ignore-without-code` in `mypy.ini` (both graduated
2026-12-12), so both blocking linters enforce it.

Why: an uncoded ignore suppresses the checker without saying what was
suppressed — the typing cousin of the justification comment.

Root-cause fix: write the code, e.g. `# type: ignore[attr-defined]` — or
better, fix the typing so the ignore can be deleted.

Triage note (baseline): already clean. All 53 `type: ignore` in `app/` (and
all 23 in `tests/`) carry codes; both Ruff PGH003 and mypy
ignore-without-code report 0. This rule is a guard against regression, not
a cleanup.

Required since 2026-12-12: both one-line changes landed — `PGH003` in
`ruff.toml` and `enable_error_code = ignore-without-code` in `mypy.ini`.

## Rule 4 — a `# noqa: BLE001` broad catch must log or re-raise

Required since 2026-12-14 (Christopher's approval): CI runs
`scripts/check_noqa_log_or_raise.py --strict` beside the Rule 2 step
in the lint job, so a silent noqa'd catch blocks the merge.

Check: `scripts/check_noqa_log_or_raise.py` (AST; tests in
`tests/test_check_noqa_log_or_raise.py`). A broad handler that Rule 1
has already exempted via `# noqa: BLE001` must still do something
observable: call the module logger (or a same-module logging helper),
re-raise, return a typed result, hand the exception to a readable
sink (`set_exception`, an errors/warnings list append), or bump a
metrics counter. A body that only assigns, passes, or continues is a
finding. Two sites whose observability lives downstream carry the
[rule4-accepted] marker in their noqa reason instead
(`app/policy/jev_guard.py`, `app/main.py`): the marker is valid only
when the reason says where the trace lives.

Why: Rule 1 enforces the breadth half of the standing "never swallow
silently" correction; the `noqa` makes a handler compliant regardless
of whether it logs. PR #874's `invoke_trace_scope()` was the proof:
fully `noqa`-compliant, body was two assignments, caught only by a
human read (fixed in that PR with a warning log).

Graduation census (post-#874 main, 2026-12-14): 98 in-scope handlers,
28 silent under the unrefined checker — 11 genuine (a warning log
added per site in the graduation PR), 11 observable elsewhere (9
recognized by the checker's sink-shape refinement, 2 accepted by the
marker), and 6 reclassified by the log-helper refinement
(`app/core/tracing.py`). The blocking count on a clean tree is zero.

## Phase 3 — feature map, verification artifacts, metrics (2026-12-13)

Phase 3 (PRD FR9–FR11) builds the layer that makes the rules cheap to
live with: shared vocabulary, evidence-based review, and a trend line.

### Feature map (FR9)

`docs/feature-map.md` names every caller-facing AMW feature the way
agents and Christopher should refer to it — the canonical loop
(discover → authenticate → authorize → invoke → meter → receipt →
audit → govern, with `delivery_uncertain` as a first-class state), what
each feature does, its endpoints, where it lives in the code, and the
invariant that must hold. It also records where other prose disagrees
with the code (the stale README archive banner; receipts-as-wedge
framing). When behavior changes, the map changes in the same PR; if the
map and the code disagree, the code wins and the map is the bug.

### Verification artifacts on PRs (FR10)

Review reads verification artifacts, not intentions. The PR template
(`.github/pull_request_template.md`) carries a **Verification** section:
the author checks the box confirming the changed code was run, and
pastes the commands and their output (or links the CI run/artifacts).
The `pr_verification` job in `.github/workflows/ci.yml` runs
`scripts/check_pr_verification.py` against the PR body on every
pull_request event and fails the PR when the section is missing, empty,
or still holds the template placeholder. Push events skip the job — no
PR body exists there. Unit tests: `tests/test_check_pr_verification.py`.

### Metrics (FR11)

`python scripts/correction_metrics.py [--github] [--output PATH]`
regenerates the metrics report: corrections logged and converted (from
`docs/correction-log.md`), current report-only violation counts per
rule against the Phase 1/Phase 2 baselines, and — with `--github` —
merged and revert PR counts for a trailing 30-day window via the GitHub
connector. A measurement that cannot be taken is reported as "not
measured" with the reason, never as zero; a Ruff run that errors (for
example an unparseable config) is a failed measurement, not a clean
result. The current snapshot lives in `docs/correction-metrics.md`;
regenerate it when a rule graduates or a correction is converted.
