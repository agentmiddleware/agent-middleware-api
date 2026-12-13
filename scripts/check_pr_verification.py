#!/usr/bin/env python3
"""
Correction-to-check Phase 3 (FR10): a pull request must carry verification
evidence, not just a claim that the code works.

Why this exists: the correction-to-check loop (docs/correction-log.md,
docs/correction-to-check-rules.md) moves review from reading every diff to
reading verification artifacts — the commands the author actually ran and
their output. That only works if the PR body has a Verification section
with real content. This check fails a PR body whose Verification section
is missing, empty, or still holds the template placeholder.

Usage:
  python scripts/check_pr_verification.py [BODY_FILE]

BODY_FILE is a Markdown file containing the PR body. With no argument (or
"-"), the body is read from stdin — the CI job passes the PR body through
a temp file so nothing about the body can break the shell command.

Exit code is 0 when the Verification section carries substantive content
and 1 otherwise, with a root-cause message saying exactly what to add.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

# The exact placeholder line shipped in .github/pull_request_template.md.
# If this text is still in the body, the author did not paste evidence.
PLACEHOLDER = "Replace this line with the commands you ran and what they printed."

# The exact checkbox label shipped in .github/pull_request_template.md.
# The label alone is boilerplate; text after it on the same line (for
# example "- [x] pytest -q → 6 passed") is evidence and counts.
TEMPLATE_CHECKBOX_LABEL = (
    "I ran the changed code (tests, linters, or a live run) — not just wrote it"
)

_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_CHECKBOX = re.compile(r"^\s*[-*]\s*\[[ xX]\]\s*(.*?)\s*$")
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)

FIX_MESSAGE = (
    "Add a '## Verification' section to the PR body and paste the actual "
    "evidence: the commands you ran (tests, linters, a live run of the "
    "changed code) and what they printed — pass/fail counts, exit codes, "
    "or a link to the CI run or artifact. Review in this repo reads "
    "verification artifacts, not intentions: code that was only written, "
    "never run, is not verified. See docs/correction-to-check-rules.md "
    "(Phase 3, FR10)."
)


def find_verification_section(body: str) -> str | None:
    """Return the text under the Verification heading, or None if absent."""
    lines = body.splitlines()
    start: int | None = None
    start_level = 0
    for index, line in enumerate(lines):
        match = _HEADING.match(line)
        if match is None:
            continue
        level = len(match.group(1))
        title = match.group(2).strip().strip("#").strip().lower()
        if start is None:
            if title == "verification":
                start = index + 1
                start_level = level
        elif level <= start_level:
            return "\n".join(lines[start:index])
    if start is None:
        return None
    return "\n".join(lines[start:])


def substantive_content(section: str) -> str:
    """Strip boilerplate from a section, keeping real evidence text.

    HTML comments go. A task-list line contributes whatever text follows
    the checkbox marker — except a bare marker, or the PR template's own
    checkbox label on its own, which are boilerplate, not evidence.
    """
    without_comments = _HTML_COMMENT.sub("", section)
    kept = []
    for line in without_comments.splitlines():
        match = _CHECKBOX.match(line)
        if match is not None:
            remainder = match.group(1)
            if remainder in ("", TEMPLATE_CHECKBOX_LABEL, PLACEHOLDER):
                continue
            kept.append(remainder)
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def check_body(body: str) -> list[str]:
    """Return the list of problems with a PR body (empty means it passes)."""
    section = find_verification_section(body)
    if section is None:
        return ["the PR body has no '## Verification' section"]
    if PLACEHOLDER in section:
        return ["the Verification section still contains the template placeholder"]
    if not substantive_content(section):
        return ["the Verification section is empty"]
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "body_file",
        nargs="?",
        default="-",
        help="Markdown file with the PR body (default: read stdin).",
    )
    args = parser.parse_args(argv)

    if args.body_file == "-":
        body = sys.stdin.read()
    else:
        body = Path(args.body_file).read_text(encoding="utf-8")

    problems = check_body(body)
    if problems:
        for problem in problems:
            print(f"PR verification check FAILED: {problem}.")
        print(f"FIX: {FIX_MESSAGE}")
        return 1
    print("PR verification check passed: Verification section carries evidence.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
