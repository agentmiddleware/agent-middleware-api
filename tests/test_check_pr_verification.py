"""Tests for scripts/check_pr_verification.py (correction-to-check FR10).

The check keeps pull requests honest about verification: a PR body must
carry a Verification section with real run output, not a missing section,
an empty one, or the untouched template placeholder. These tests pin all
four directions plus the file/stdin entry points.
"""

from __future__ import annotations

import importlib.util
import io
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_pr_verification.py"
_spec = importlib.util.spec_from_file_location("check_pr_verification", _SCRIPT)
assert _spec is not None and _spec.loader is not None
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

GOOD_BODY = """\
## Summary

Fix the thing.

## Verification

- [x] I ran the changed code (tests, linters, or a live run) — not just wrote it

```
pytest tests/test_permits.py -q
20 passed in 3.41s
ruff check . — All checks passed!
```
"""

MISSING_BODY = """\
## Summary

Fix the thing.

## Risk

- [x] low
"""

PLACEHOLDER_BODY = """\
## Summary

Fix the thing.

## Verification

- [ ] I ran the changed code (tests, linters, or a live run) — not just wrote it

Replace this line with the commands you ran and what they printed.
"""

EMPTY_BODY = """\
## Summary

Fix the thing.

## Verification

- [ ] I ran the changed code (tests, linters, or a live run) — not just wrote it

## Risk

- [x] low
"""


def test_body_with_real_evidence_passes() -> None:
    assert check.check_body(GOOD_BODY) == []


def test_body_without_verification_section_fails() -> None:
    assert check.check_body(MISSING_BODY) == [
        "the PR body has no '## Verification' section"
    ]


def test_body_with_placeholder_only_fails() -> None:
    assert check.check_body(PLACEHOLDER_BODY) == [
        "the Verification section still contains the template placeholder"
    ]


def test_body_with_empty_verification_section_fails() -> None:
    assert check.check_body(EMPTY_BODY) == ["the Verification section is empty"]


CHECKLIST_EVIDENCE_BODY = """\
## Summary

Fix the thing.

## Verification

- [x] pytest -q → 6 passed
- [x] ruff check . — All checks passed!
"""

BARE_CHECKBOX_BODY = """\
## Summary

Fix the thing.

## Verification

- [x]
"""

TEMPLATE_LABEL_ONLY_BODY = """\
## Summary

Fix the thing.

## Verification

- [x] I ran the changed code (tests, linters, or a live run) — not just wrote it
"""


def test_checklist_items_with_evidence_pass() -> None:
    assert check.check_body(CHECKLIST_EVIDENCE_BODY) == []


def test_bare_checkbox_only_fails() -> None:
    assert check.check_body(BARE_CHECKBOX_BODY) == ["the Verification section is empty"]


def test_template_label_only_fails() -> None:
    assert check.check_body(TEMPLATE_LABEL_ONLY_BODY) == [
        "the Verification section is empty"
    ]


def test_main_reads_body_from_file(tmp_path: Path) -> None:
    body_file = tmp_path / "body.md"
    body_file.write_text(GOOD_BODY, encoding="utf-8")
    assert check.main([str(body_file)]) == 0
    body_file.write_text(PLACEHOLDER_BODY, encoding="utf-8")
    assert check.main([str(body_file)]) == 1


def test_main_reads_body_from_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(MISSING_BODY))
    assert check.main([]) == 1
    monkeypatch.setattr("sys.stdin", io.StringIO(GOOD_BODY))
    assert check.main([]) == 0
