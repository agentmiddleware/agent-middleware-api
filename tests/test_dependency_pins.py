"""Pin floors for packages locked in requirements.lock."""

from __future__ import annotations

import re
from pathlib import Path

from packaging.version import Version

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCK_PATH = REPO_ROOT / "requirements.lock"

# PYSEC-2026-4320: certifi < 2026.10.18 is vulnerable.
CERTIFI_MINIMUM = Version("2026.10.18")

_PIN_RE = re.compile(r"^([A-Za-z0-9_.-]+)==([^\\\s#]+)")


def _pinned_versions(lock_text: str) -> dict[str, Version]:
    pins: dict[str, Version] = {}
    for line in lock_text.splitlines():
        match = _PIN_RE.match(line.strip())
        if match is None:
            continue
        name, version = match.group(1), match.group(2)
        pins[name.lower()] = Version(version)
    return pins


def test_certifi_lock_pin_meets_pysec_2026_4320_floor() -> None:
    pins = _pinned_versions(LOCK_PATH.read_text(encoding="utf-8"))
    assert "certifi" in pins
    assert pins["certifi"] >= CERTIFI_MINIMUM
