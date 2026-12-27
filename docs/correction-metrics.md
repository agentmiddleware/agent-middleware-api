# Correction-to-check metrics

Generated 2026-12-14 by `python scripts/correction_metrics.py --github`. Baselines are the Phase 1 / Phase 2 measurements recorded in
`docs/correction-to-check-rules.md` (tree `291c521`, 2026-12-12) and
the graduation re-run on main. A count that could not be taken is
reported as "not measured", never as zero.

## Corrections

| Metric | Baseline | Current |
| --- | ---: | ---: |
| Corrections logged | 4 | 7 |
| Corrections converted to a check | 2 | 6 |

## Rule violations (report-only counts, `app/` unless noted)

| Rule | Baseline | Current |
| --- | ---: | ---: |
| Rule 1 — BLE001+S110+S112 | 97 | 45 |
| Rule 1 — bridge files only (exempt by per-file ignore) | 45 | 45 |
| Rule 2 — literal tool names | 0 | 0 |
| Rule 3 — PGH003 (uncoded type: ignore) | 0 | 0 |
| Rule 4 — noqa'd broad catch must log or re-raise | 28 | 0 |

Rule 4 graduated 2026-12-14 with Christopher's approval: CI runs
`scripts/check_noqa_log_or_raise.py --strict` beside the Rule 2
step, so a silent noqa'd catch blocks the merge. Its baseline is
the 2026-12-14 candidate census (28 silent of 98 in-scope
handlers, unrefined checker); the current count uses the
graduated checker, which also counts same-module logging
helpers, exception sinks, and metrics counters as observable,
and honors the [rule4-accepted] marker for the two sites whose
observability lives downstream (jev_guard's verdict, the
health payload).

The blocking configs are the law: on a clean tree the graduated
rules report zero *unexempted* findings (every remaining instance
carries a per-finding noqa reason or a bridge per-file ignore). The
report-only counts above are the trend signal — they should stay
flat or fall; a rise means new code is copying the old pattern.

## Pull requests

Window: trailing 30 days, via the GitHub
connector (`list_pull_requests`, state=closed, full
pagination
at 100 per page — 9 page(s) read,
exhausted: paging ran until an empty page, so the
counts below are exact, not a floor).
A revert is a merged PR whose title starts with "Revert".

| Metric | Current |
| --- | ---: |
| PRs merged in window | 18 |
| Revert PRs merged in window | 0 |
| Revert rate | 0.0% |

## Not yet measured

- Review findings per PR (review comments pointing at a pattern a
  check could catch): no reliable automated count yet — review
  threads mix bots, humans, and fixed findings. Needs a sampling
  method before it can be reported honestly.
- Verification-artifact share of PRs: measurable from the first PR
  that runs the `pr_verification` CI job (Phase 3, FR10); no PR
  has run it yet at this report's date.
