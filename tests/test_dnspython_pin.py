"""Regression pin for dnspython advisory GHSA-vvf4-9x63-8xvv (SEL-824)."""

from __future__ import annotations

from pathlib import Path

from packaging.requirements import Requirement
from packaging.version import Version

REPO_ROOT = Path(__file__).resolve().parent.parent
DNSPYTHON_FLOOR = Version("2.9.2")


def _pinned_versions(lock_text: str) -> dict[str, Version]:
    versions: dict[str, Version] = {}
    for line in lock_text.splitlines():
        value = line.partition("#")[0].strip()
        if not value or value.startswith("-"):
            continue
        requirement = Requirement(value)
        equals = [
            Version(specifier.version)
            for specifier in requirement.specifier
            if specifier.operator == "=="
        ]
        if equals:
            versions[requirement.name.lower()] = equals[0]
    return versions


def test_requirements_lock_pins_dnspython_at_advisory_floor() -> None:
    lock_path = REPO_ROOT / "requirements.lock"
    versions = _pinned_versions(lock_path.read_text(encoding="utf-8"))
    assert "dnspython" in versions
    assert versions["dnspython"] >= DNSPYTHON_FLOOR
