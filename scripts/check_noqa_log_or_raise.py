#!/usr/bin/env python3
"""
Correction-to-check Rule 4: a ``# noqa: BLE001`` broad catch
must still log, re-raise, or return a typed result — never swallow
silently.

Why this exists (2026-12-14, finding C1 of the correction sweep): the
standing correction behind Rule 1 reads "Narrow to the expected
exception, or log/re-raise with context; never swallow silently."
Graduated Rule 1 (Ruff BLE001) enforces the *breadth* half: a broad
``except Exception`` must narrow or carry a ``# noqa: BLE001 -- <reason>``.
It cannot see the *silence* half. New tracing code proved the gap:
``app/services/langfuse_tracing.py`` (since moved to
``app/core/langfuse_tracing.py``) grew a handler whose body only
assigned fallback variables (``trace_id = None``) — fully noqa-compliant,
CI-green, and exactly the silent swallow the correction already forbids.
Its sibling handlers in the same file both log a warning; this one was
the odd one out, and only a human read caught it. The Phase 2 precedent
agrees: the one silent fall-through found at ``idempotency.py:319`` got
a warning log despite its best-effort justification.

This check closes that gap for the handlers Rule 1 has already seen. It:

  1. Finds broad handlers under ``app/`` — ``except Exception``,
     ``except BaseException``, a bare `except:`, or a tuple containing
     one of those — whose `except` line carries a ``# noqa`` that
     exempts BLE001 (a coded ``noqa: BLE001`` or a bare `noqa`).
     Handlers without the noqa are Rule 1's blocking problem, not this
     check's; handlers in the ruff.toml bridge files (per-file-ignores)
     are reported in a separate section, not counted.
  2. Walks the handler body (pruning nested function/class definitions,
     whose bodies do not run in the handler's flow) and calls the handler
     observable if it does at least one of:
       - call the module logger (``logger.warning`` / ``.error`` /
         ``.exception`` / ``.info`` / ``.debug`` / ``.critical`` /
         ``.log``, on ``logger``-named receivers, ``self.logger``-style
         attributes, ``logging.<method>``, or a ``getLogger(...)`` call),
         or call a same-module logging helper — a module-level function
         whose name contains ``log`` and whose own body contains one of
         those logger calls (e.g. ``_log_tracing_failure_once()`` in
         ``app/core/tracing.py``). Both conditions are required, so a
         ``log_*`` function that does not actually log does not count;
       - ``raise`` (a bare re-raise or a new exception);
       - ``return`` a value (a typed/fallback result — a bare ``return``
         or ``return None`` does not count);
       - hand the caught exception itself to a sink the caller reads:
         ``future.set_exception(exc)``, or an ``.append(...)`` call whose
         argument references the exception (an errors/warnings list the
         caller receives) — the failure leaves the handler as data, so
         it is not silent;
       - increment a counter in a ``*metrics*`` mapping (e.g.
         ``_delivery_metrics["failures"] += 1``) that a metrics reader
         exposes — the failure is counted where operators look.
  3. Accepts a handler outright when its `noqa` reason carries the
     `[rule4-accepted]` marker: the site's observability lives
     downstream of the handler (a verdict, a health payload) in a way
     no sound local rule should try to prove, and the reason must say
     where the trace lives. This mirrors Rule 1's per-finding reason
     discipline — the marker without the explanation is not acceptance.
     The requirement is mechanical: after the marker, the noqa
     keyword, the rule code, and punctuation are stripped from the
     comment, at least three words of explanation must remain.
  4. Flags every remaining in-scope handler: its body only assigns
     variables, passes, or continues — the failure leaves no trace
     anywhere.
  5. Reports every file it could not read or parse as a scan error,
     by name. A scan with errors is incomplete — its counts are a
     floor, never a measurement — so ``--strict`` exits non-zero when
     any scan error exists, even with zero findings: a scan that
     could not measure cannot pass. correction_metrics likewise
     renders the Rule 4 count as "not measured" in that state.

Graduated 2026-12-14 with Christopher's approval, after the triaged
census (98 in-scope handlers: 11 genuine sites given warning logs, 9
sink-shape sites, 6 log-helper sites, 2 `[rule4-accepted]` sites).
CI runs this script with ``--strict`` beside the Rule 2 step; the
default remains report-only for local runs.

Usage:
  python scripts/check_noqa_log_or_raise.py [--root DIR] [--strict]
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path

FIX_MESSAGE = (
    "A '# noqa: BLE001 -- <reason>' explains why this catch is broad; it "
    "does not make a silent swallow observable. The standing correction "
    "is: narrow to the expected exception, or log/re-raise with context "
    "— never swallow silently. Root-cause fix: give the failure a trace "
    "at this boundary — logger.warning(..., exc_info=True) (the shape "
    "the sibling handlers in this codebase use), re-raise, or "
    "return/raise a typed result the caller can see. If the broad catch "
    "itself is unnecessary, narrow it and delete the noqa. If the "
    "failure is observable downstream by design (a returned verdict, a "
    "health payload) and logging it here would be wrong, mark the site "
    "accepted instead: put '[rule4-accepted]' in the noqa reason and "
    "say where the trace lives."
)

_LOG_METHODS = {
    "debug",
    "info",
    "warning",
    "warn",
    "error",
    "exception",
    "critical",
    "log",
}
_BROAD_NAMES = {"Exception", "BaseException"}
_NOQA_RE = re.compile(r"#\s*noqa(?::\s*([^#]*))?")
_PRUNE = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
# Method names that deliver the caught exception to a sink the caller
# reads: a future's exception slot, or an errors/warnings list append.
_SINK_ATTRS = {"append", "set_exception"}
# Per-site acceptance marker for the two downstream-observability sites
# (graduation triage, 2026-12-14): the noqa reason carries this token
# and says where the trace lives instead.
_ACCEPTED_MARKER = "[rule4-accepted]"

# Fallback if ruff.toml cannot be read: the four Rule 1 bridge files as
# graduated 2026-12-12 (see ruff.toml [lint.per-file-ignores]).
_FALLBACK_BRIDGE_FILES = {
    "app/services/awi_playwright_bridge.py",
    "app/services/behavioral_sandbox.py",
    "app/services/iot_bridge.py",
    "app/services/awi_rag_engine.py",
}


def bridge_files(root: Path) -> set[str]:
    """Repo-relative paths exempt from Rule 1 via ruff.toml per-file-ignores."""
    try:
        import tomllib

        data = tomllib.loads((root / "ruff.toml").read_text(encoding="utf-8"))
        ignores = data.get("lint", {}).get("per-file-ignores", {})
        paths = {path for path, codes in ignores.items() if "BLE001" in codes}
        return paths or set(_FALLBACK_BRIDGE_FILES)
    except (OSError, ValueError, ImportError):
        return set(_FALLBACK_BRIDGE_FILES)


def _is_broad_handler(handler: ast.ExceptHandler) -> bool:
    exc = handler.type
    if exc is None:  # bare `except:` — BLE001 covers it too
        return True
    if isinstance(exc, ast.Name):
        return exc.id in _BROAD_NAMES
    if isinstance(exc, ast.Tuple):
        return any(
            isinstance(elt, ast.Name) and elt.id in _BROAD_NAMES for elt in exc.elts
        )
    return False


def _noqa_exempts_ble001(lines: list[str], handler: ast.ExceptHandler) -> bool:
    """True when the except header carries a noqa that suppresses BLE001."""
    first = handler.lineno
    last = handler.type.end_lineno if handler.type is not None else handler.lineno
    for lineno in range(first, (last or first) + 1):
        if not 1 <= lineno <= len(lines):
            continue
        match = _NOQA_RE.search(lines[lineno - 1])
        if match is None:
            continue
        codes_text = match.group(1)
        if codes_text is None:  # bare `# noqa` suppresses every rule
            return True
        codes = re.split(r"[\s,]+", codes_text.split("--")[0].strip())
        if "BLE001" in codes:
            return True
    return False


def _marker_reason_words(comment: str) -> list[str]:
    """Words left in a noqa comment once the acceptance scaffolding goes.

    Strips the marker itself, the noqa keyword, the BLE001 code,
    and dashes/colons/punctuation, so what remains is the explanation
    the marker is required to accompany.
    """
    text = comment.replace(_ACCEPTED_MARKER, " ")
    text = re.sub(r"\bnoqa\b", " ", text, flags=re.IGNORECASE)
    text = text.replace("BLE001", " ")
    text = re.sub(r"[#\-:,;]", " ", text)
    return text.split()


def _has_acceptance_marker(lines: list[str], handler: ast.ExceptHandler) -> bool:
    """True when the except header's noqa comment carries the marker
    AND at least three words of explanatory reason beside it.

    The marker alone is not acceptance: a comment containing only
    ``[rule4-accepted]`` (plus codes and punctuation) leaves the site
    flagged, because the acceptance is the stated reason — where the
    trace lives instead — not the token.
    """
    first = handler.lineno
    last = handler.type.end_lineno if handler.type is not None else handler.lineno
    for lineno in range(first, (last or first) + 1):
        if not 1 <= lineno <= len(lines):
            continue
        line = lines[lineno - 1]
        comment_at = line.find("#")
        if comment_at < 0:
            continue
        comment = line[comment_at:]
        if _ACCEPTED_MARKER in comment and len(_marker_reason_words(comment)) >= 3:
            return True
    return False


def _receiver_is_logger(expr: ast.expr) -> bool:
    """Heuristic: does this expression denote a logger object?"""
    if isinstance(expr, ast.Name):
        name = expr.id.lower()
        return name in {"log", "logging"} or "logger" in name or name.endswith("_log")
    if isinstance(expr, ast.Attribute):
        attr = expr.attr.lower()
        return "logger" in attr or attr in {"log", "logging"}
    if isinstance(expr, ast.Call):
        func = expr.func
        if isinstance(func, ast.Attribute):
            return func.attr == "getLogger"
        if isinstance(func, ast.Name):
            return func.id == "getLogger"
    return False


def _is_logger_call(node: ast.Call) -> bool:
    func = node.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr in _LOG_METHODS
        and _receiver_is_logger(func.value)
    )


def _references_name(node: ast.AST, name: str) -> bool:
    return any(
        isinstance(child, ast.Name) and child.id == name for child in ast.walk(node)
    )


def _is_sink_call(node: ast.Call, exc_name: str | None) -> bool:
    """True when the call hands the caught exception to a readable sink.

    Only the two mechanical shapes from the graduation triage count,
    and only when an argument references the exception variable itself:
    ``future.set_exception(exc)`` and ``errors.append(... str(exc) ...)``.
    An append of static text, or a set_exception of a fresh exception,
    does not reference the caught failure and stays silent.
    """
    if exc_name is None:
        return False
    func = node.func
    if not (isinstance(func, ast.Attribute) and func.attr in _SINK_ATTRS):
        return False
    args = list(node.args) + [keyword.value for keyword in node.keywords]
    return any(_references_name(arg, exc_name) for arg in args)


def _is_metrics_increment(node: ast.AugAssign) -> bool:
    """True for ``<name containing 'metrics'>[...] += ...`` counter bumps.

    Only ``+=`` counts: it is the increment shape. Any other augmented
    assignment (``*=``, ``-=``) on a metrics mapping is not the counted
    failure signal the triage accepted and stays flagged.
    """
    target = node.target
    return (
        isinstance(node.op, ast.Add)
        and isinstance(target, ast.Subscript)
        and isinstance(target.value, ast.Name)
        and "metrics" in target.value.id.lower()
    )


def _body_is_observable(
    body: list[ast.stmt],
    log_helpers: frozenset[str] = frozenset(),
    exc_name: str | None = None,
) -> bool:
    """Walk handler statements, pruning nested def/class/lambda bodies."""

    def visit(node: ast.AST) -> bool:
        if isinstance(node, _PRUNE):
            return False
        if isinstance(node, ast.Raise):
            return True
        if isinstance(node, ast.Return):
            value = node.value
            if value is not None and not (
                isinstance(value, ast.Constant) and value.value is None
            ):
                return True
        if isinstance(node, ast.AugAssign) and _is_metrics_increment(node):
            return True
        if isinstance(node, ast.Call):
            if _is_logger_call(node):
                return True
            if _is_sink_call(node, exc_name):
                return True
            # A call to a same-module logging helper (see
            # _module_log_helpers) leaves the same trace as a direct
            # logger call in the handler.
            if isinstance(node.func, ast.Name) and node.func.id in log_helpers:
                return True
        return any(visit(child) for child in ast.iter_child_nodes(node))

    return any(visit(stmt) for stmt in body)


def _body_contains_logger_call(body: list[ast.stmt]) -> bool:
    """True when the body calls a logging method, pruning nested defs.

    The helper-discovery standard: an attribute call whose method is a
    logging method (debug / info / warning / error / exception /
    critical / log) on any receiver. A body that merely returns a
    value, raises, or calls some other function does not log, however
    it is named.
    """

    def visit(node: ast.AST) -> bool:
        if isinstance(node, _PRUNE):
            return False
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr in _LOG_METHODS:
                return True
        return any(visit(child) for child in ast.iter_child_nodes(node))

    return any(visit(stmt) for stmt in body)


def _module_log_helpers(tree: ast.Module) -> frozenset[str]:
    """Names of module-level functions that log when called.

    Both conditions are required: the name contains ``log`` (the
    codebase's naming convention for logging helpers, e.g.
    ``_log_tracing_failure_once``) and the function's own body contains
    an actual logging-method call (see _body_contains_logger_call) —
    so a ``log_*`` function that only returns a value, or only calls
    another function, cannot make a handler "observable". One level
    only: a helper that merely calls another helper does not count.
    """
    helpers = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if "log" in node.name.lower() and _body_contains_logger_call(node.body):
                helpers.add(node.name)
    return frozenset(helpers)


def _describe_body(body: list[ast.stmt]) -> str:
    kinds = [type(stmt).__name__ for stmt in body]
    if all(isinstance(stmt, ast.Pass) for stmt in body):
        return "body is only `pass`"
    if all(isinstance(stmt, ast.Continue) for stmt in body):
        return "body is only `continue`"
    if all(isinstance(stmt, ast.Return) for stmt in body):
        return "body is only a bare `return` (no value returned)"
    return "body only assigns/continues silently (statements: " + ", ".join(kinds) + ")"


def scan_violations(
    root: Path,
) -> tuple[
    list[tuple[Path, int, str]],
    list[tuple[Path, int, str]],
    list[tuple[Path, str]],
]:
    """Return (findings, bridge_findings, scan_errors).

    Findings are (path, line, descriptor). A file that cannot be read
    or parsed lands in scan_errors as (path, reason) instead of being
    silently skipped: its handlers were not measured, so every count
    from the scan is a floor, and a caller that needs a complete
    measurement (CI ``--strict``, the Rule 4 metric) must treat a
    non-empty scan_errors as failure — never as a clean zero.
    """
    app_root = root / "app"
    bridges = bridge_files(root)
    findings: list[tuple[Path, int, str]] = []
    bridge_findings: list[tuple[Path, int, str]] = []
    scan_errors: list[tuple[Path, str]] = []
    for path in sorted(app_root.rglob("*.py")):
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
        except (SyntaxError, UnicodeDecodeError, OSError) as exc:
            scan_errors.append((path, f"{type(exc).__name__}: {exc}"))
            continue
        lines = source.splitlines()
        rel = path.relative_to(root).as_posix()
        log_helpers = _module_log_helpers(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ExceptHandler):
                continue
            if not _is_broad_handler(node):
                continue
            if not _noqa_exempts_ble001(lines, node):
                continue
            if _has_acceptance_marker(lines, node):
                continue
            if _body_is_observable(node.body, log_helpers, node.name):
                continue
            entry = (path, node.lineno, _describe_body(node.body))
            if rel in bridges:
                bridge_findings.append(entry)
            else:
                findings.append(entry)
    return findings, bridge_findings, scan_errors


def find_violations(
    root: Path,
) -> tuple[list[tuple[Path, int, str]], list[tuple[Path, int, str]]]:
    """Return (findings, bridge_findings) as (path, line, descriptor).

    Compatibility wrapper over scan_violations for callers that only
    count findings. Callers that must know whether the scan covered
    every file use scan_violations and its scan_errors instead.
    """
    findings, bridge_findings, _scan_errors = scan_violations(root)
    return findings, bridge_findings


def _print_finding(root: Path, entry: tuple[Path, int, str]) -> None:
    path, line, descriptor = entry
    rel = path.relative_to(root) if path.is_relative_to(root) else path
    print(
        f"{rel}:{line}: NOQA-SILENT-CATCH: broad except handler exempted "
        f"by # noqa: BLE001 does nothing observable — {descriptor}"
    )
    print(f"  FIX: {FIX_MESSAGE}")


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
    findings, bridge_findings, scan_errors = scan_violations(args.root)
    for entry in findings:
        _print_finding(args.root, entry)
    if bridge_findings:
        print(
            "bridge-exempt files (ruff.toml per-file-ignores) — reported "
            "separately, not counted as findings:"
        )
        for entry in bridge_findings:
            _print_finding(args.root, entry)
    for path, reason in scan_errors:
        rel = path.relative_to(args.root) if path.is_relative_to(args.root) else path
        print(
            f"{rel}: SCAN-ERROR: file could not be scanned — {reason}; "
            "its handlers were not measured"
        )
    incomplete = bool(scan_errors)
    if args.strict and (findings or incomplete):
        suffix = " — BLOCKING"
    elif args.strict:
        suffix = " — clean"
    else:
        suffix = " — report-only, not blocking"
    print(
        f"noqa-log-or-raise check ({mode}): {len(findings)} finding(s), "
        f"{len(bridge_findings)} in bridge-exempt files, "
        f"{len(scan_errors)} scan error(s)" + suffix
    )
    return 1 if args.strict and (findings or incomplete) else 0


if __name__ == "__main__":
    sys.exit(main())
