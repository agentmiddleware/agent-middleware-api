#!/usr/bin/env python3
"""
Correction-to-check Rule 2: no literal tool names in permit-minting code.

Why this exists (2026-12-12, twice in one day): the permit kit minted,
scoped, and verified permits using the literal tool name ``partner.echo``.
The staging tool registry knows tools only by their registry public ID
(e.g. ``finance.e89d...``), so every handoff built on the literal name was
rejected. The fix was to resolve the registry public ID and use that
everywhere a permit is minted, scoped, invoked, or receipt-checked.

This check keeps that mistake from coming back. It:

  1. Discovers the tool names this repo defines (constants named ``*_TOOL`` /
     ``*_TOOL_ID`` / ``*_TOOL_NAME`` and ``name=`` on tool registrations).
  2. Scans permit-minting code: any ``app/`` module whose path contains
     ``permit``, plus any ``app/`` module that calls ``create_permit`` /
     ``issue_permit`` / ``mint_permit``.
  3. Flags a known tool name used as a string literal in that code, outside
     the module that defines it, and any dotted literal passed straight into
     an ``allowed_tools=`` argument.

REPORT-ONLY by default: findings are printed and the exit code is 0.
Pass ``--strict`` to exit 1 on findings. Graduated 2026-12-12 on
Christopher's approval: the lint job in .github/workflows/ci.yml
runs this script with ``--strict``, so findings block merges.

Usage:
  python scripts/check_literal_tool_names.py [--root DIR] [--strict]
"""

from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

FIX_MESSAGE = (
    "Do not hard-code a literal tool name in permit-minting code. A permit "
    "must name the tool by its registry public ID (e.g. 'finance.e89d...'), "
    "resolved from the tool registry at runtime — literal names like "
    "'partner.echo' are not registry IDs and the registry rejects them. "
    "Root-cause fix: look the tool up in the registry, take its public ID, "
    "and use that ID for the mint body, scopes, invoke name, and "
    "receipt-claim check. If this is the tool's definition site, move the "
    "literal there (or into a *_TOOL_ID constant) and reference the constant."
)

_DOTTED_NAME = None  # compiled lazily in _is_dotted_tool_name

_PERMIT_CALLS = {"create_permit", "issue_permit", "mint_permit"}
_DEFINITION_SUFFIXES = ("_TOOL", "_TOOL_ID", "_TOOL_NAME", "_TOOL_NAMES")


def _is_dotted_tool_name(value: str) -> bool:
    global _DOTTED_NAME
    if _DOTTED_NAME is None:
        import re

        _DOTTED_NAME = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")
    return bool(_DOTTED_NAME.match(value))


def _string_constant(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def discover_tool_names(app_root: Path) -> dict[str, Path]:
    """Map each tool name defined under app_root to its defining module."""
    names: dict[str, Path] = {}
    for path in sorted(app_root.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            # Constant definitions: ACP_CHECKOUT_TOOL = "acp.checkout"
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target = node.targets[0]
                value = _string_constant(node.value)
                if (
                    isinstance(target, ast.Name)
                    and target.id.endswith(_DEFINITION_SUFFIXES)
                    and value
                    and _is_dotted_tool_name(value)
                ):
                    names.setdefault(value, path)
            # Tool registrations: @server.tool(name="partner.echo", ...)
            if isinstance(node, ast.Call):
                for keyword in node.keywords:
                    if keyword.arg == "name":
                        value = _string_constant(keyword.value)
                        if value and _is_dotted_tool_name(value):
                            names.setdefault(value, path)
    return names


def _calls_permit_api(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            called = None
            if isinstance(func, ast.Attribute):
                called = func.attr
            elif isinstance(func, ast.Name):
                called = func.id
            if called in _PERMIT_CALLS:
                return True
    return False


def permit_scope_files(app_root: Path) -> list[Path]:
    """Modules that mint/scope permits: path says permit, or they call one."""
    scoped: list[Path] = []
    for path in sorted(app_root.rglob("*.py")):
        if "permit" in path.name:
            scoped.append(path)
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        if _calls_permit_api(tree):
            scoped.append(path)
    return scoped


def find_violations(root: Path) -> list[tuple[Path, int, str]]:
    """Return (path, line, literal) findings under root/app."""
    app_root = root / "app"
    known = discover_tool_names(app_root)
    findings: list[tuple[Path, int, str]] = []
    for path in permit_scope_files(app_root):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            value = _string_constant(node)
            if value is not None:
                defining = known.get(value)
                if defining is not None and defining != path:
                    findings.append((path, getattr(node, "lineno", 0), value))
                continue
            # Any dotted literal fed straight into allowed_tools= is suspect
            # even if it is not a name this repo defines: the registry, not
            # the caller, owns tool identity.
            if isinstance(node, ast.Call):
                for keyword in node.keywords:
                    if keyword.arg != "allowed_tools":
                        continue
                    for sub in ast.walk(keyword.value):
                        literal = _string_constant(sub)
                        if literal and _is_dotted_tool_name(literal):
                            findings.append((path, getattr(sub, "lineno", 0), literal))
    # De-duplicate while keeping order.
    seen: set[tuple[Path, int, str]] = set()
    unique: list[tuple[Path, int, str]] = []
    for item in findings:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Repo root (default: this script's repo).",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit 1 when findings exist. Default is report-only (exit 0).",
    )
    args = parser.parse_args(argv)

    mode = "strict" if args.strict else "report-only"
    findings = find_violations(args.root)
    if not findings:
        print(f"literal-tool-name check ({mode}): 0 findings")
        return 0
    for path, line, literal in findings:
        rel = path.relative_to(args.root) if path.is_relative_to(args.root) else path
        print(f"{rel}:{line}: LITERAL-TOOL-NAME: {literal!r} used as a literal")
        print(f"  FIX: {FIX_MESSAGE}")
    print(
        f"literal-tool-name check ({mode}): {len(findings)} finding(s)"
        + (" — BLOCKING" if args.strict else " — report-only, not blocking")
    )
    return 1 if args.strict else 0


if __name__ == "__main__":
    sys.exit(main())
