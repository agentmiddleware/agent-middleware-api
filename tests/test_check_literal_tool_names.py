"""Tests for scripts/check_literal_tool_names.py (correction-to-check rule 2).

The script keeps the 2026-12-12 mistake — minting permits with a literal
tool name instead of the registry public ID — from coming back. These tests
pin both directions: a literal in permit-minting code is flagged, and the
definition site / constant reference is not.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

_SCRIPT = (
    Path(__file__).resolve().parents[1] / "scripts" / "check_literal_tool_names.py"
)
_spec = importlib.util.spec_from_file_location("check_literal_tool_names", _SCRIPT)
assert _spec is not None and _spec.loader is not None
literal_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(literal_check)


def _write(root: Path, rel: str, source: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")


def _repo(tmp_path: Path, permit_source: str) -> Path:
    _write(
        tmp_path,
        "app/partner_mcp.py",
        'TOOL = register(name="partner.echo")\n',
    )
    _write(tmp_path, "app/services/permits.py", permit_source)
    return tmp_path


def test_literal_tool_name_in_permit_code_is_flagged(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        'async def make():\n    return await create_permit(allowed_tools=["partner.echo"])\n',
    )
    findings = literal_check.find_violations(root)
    assert len(findings) == 1
    _, _, literal = findings[0]
    assert literal == "partner.echo"


def test_registry_id_reference_is_not_flagged(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        "async def make(registry_id: str):\n"
        "    return await create_permit(allowed_tools=[registry_id])\n",
    )
    assert literal_check.find_violations(root) == []


def test_definition_site_is_not_flagged(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        "async def make(tool_id: str):\n"
        "    return await create_permit(allowed_tools=[tool_id])\n",
    )
    # The only literal lives in app/partner_mcp.py, the definition site,
    # which is not permit-minting code.
    assert literal_check.find_violations(root) == []


def test_fix_message_names_registry_public_id() -> None:
    assert "registry public ID" in literal_check.FIX_MESSAGE
