# Correction-to-check metrics

Generated 2026-12-13 by `python scripts/correction_metrics.py --github`. Baselines are the Phase 1 / Phase 2 measurements recorded in
`docs/correction-to-check-rules.md` (tree `291c521`, 2026-12-12) and
the graduation re-run on main. A count that could not be taken is
reported as "not measured", never as zero.

## Corrections

| Metric | Baseline | Current |
| --- | ---: | ---: |
| Corrections logged | 4 | 6 |
| Corrections converted to a check | 2 | 5 |

## Rule violations (report-only counts, `app/` unless noted)

| Rule | Baseline | Current |
| --- | ---: | ---: |
| Rule 1 — BLE001+S110+S112 | 97 | 45 |
| Rule 1 — bridge files only (exempt by per-file ignore) | 45 | 45 |
| Rule 2 — literal tool names | 0 | 0 |
| Rule 3 — PGH003 (uncoded type: ignore) | 0 | 0 |

The blocking configs are the law: on a clean tree the graduated
rules report zero *unexempted* findings (every remaining instance
carries a per-finding noqa reason or a bridge per-file ignore). The
report-only counts above are the trend signal — they should stay
flat or fall; a rise means new code is copying the old pattern.

## Pull requests

Window: trailing 30 days, via the GitHub
connector (`list_pull_requests`, state=closed, paginated
at 100 per page — 2 page(s) read; paging
stops at an empty page or a page whose merges all predate
the window, capped at 10 pages).
A revert is a merged PR whose title starts with "Revert".

| Metric | Current |
| --- | ---: |
| PRs merged in window | 13 |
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
