"""Tests for scripts/check_noqa_log_or_raise.py (correction-to-check
Rule 4, graduated 2026-12-14).

The script keeps the 2026-12-14 mistake — a broad catch hidden behind a
``# noqa: BLE001`` that swallows silently — from coming back. These
tests pin both directions: a silent noqa'd handler is flagged, and a
handler that logs (directly or via a same-module logging helper),
re-raises, returns a typed result, hands the exception to a readable
sink, bumps a metrics counter, or carries the `[rule4-accepted]`
marker is not.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_noqa_log_or_raise.py"
_spec = importlib.util.spec_from_file_location("check_noqa_log_or_raise", _SCRIPT)
assert _spec is not None and _spec.loader is not None
noqa_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(noqa_check)

_HEADER = "import logging\n\nlogger = logging.getLogger(__name__)\n\n\n"


def _write(root: Path, rel: str, source: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")


def _repo(tmp_path: Path, source: str, rel: str = "app/probe.py") -> Path:
    _write(tmp_path, rel, source)
    return tmp_path


def _handler(
    body: str, header: str = "except Exception:  # noqa: BLE001 -- probe"
) -> str:
    return (
        _HEADER
        + "def f():\n"
        + "    try:\n"
        + "        risky()\n"
        + f"    {header}\n"
        + body
    )


def test_assign_only_handler_is_flagged(tmp_path: Path) -> None:
    root = _repo(tmp_path, _handler("        fallback = None\n"))
    findings, bridge = noqa_check.find_violations(root)
    assert len(findings) == 1
    assert bridge == []
    _, line, _ = findings[0]
    assert line == 9


def test_pass_only_handler_with_bare_noqa_is_flagged(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        _handler("        pass\n", header="except Exception:  # noqa"),
    )
    findings, _ = noqa_check.find_violations(root)
    assert len(findings) == 1


def test_bare_return_is_flagged(tmp_path: Path) -> None:
    root = _repo(tmp_path, _handler("        return\n"))
    findings, _ = noqa_check.find_violations(root)
    assert len(findings) == 1


def test_return_none_is_flagged(tmp_path: Path) -> None:
    root = _repo(tmp_path, _handler("        return None\n"))
    findings, _ = noqa_check.find_violations(root)
    assert len(findings) == 1


def test_nested_def_only_handler_is_flagged(tmp_path: Path) -> None:
    body = (
        "        def _inner():\n"
        '            logger.warning("never called from the handler")\n'
    )
    root = _repo(tmp_path, _handler(body))
    findings, _ = noqa_check.find_violations(root)
    assert len(findings) == 1


def test_tuple_broad_handler_is_flagged(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        _handler(
            "        pass\n",
            header="except (Exception, ValueError):  # noqa: BLE001 -- probe",
        ),
    )
    findings, _ = noqa_check.find_violations(root)
    assert len(findings) == 1


def test_logging_handler_is_not_flagged(tmp_path: Path) -> None:
    root = _repo(
        tmp_path, _handler('        logger.warning("probe failed", exc_info=True)\n')
    )
    assert noqa_check.find_violations(root) == ([], [])


def test_reraise_is_not_flagged(tmp_path: Path) -> None:
    root = _repo(tmp_path, _handler("        raise\n"))
    assert noqa_check.find_violations(root) == ([], [])


def test_valued_return_is_not_flagged(tmp_path: Path) -> None:
    root = _repo(tmp_path, _handler("        return fallback_result\n"))
    assert noqa_check.find_violations(root) == ([], [])


def test_inline_getlogger_call_is_not_flagged(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        _handler('        logging.getLogger(__name__).error("probe failed")\n'),
    )
    assert noqa_check.find_violations(root) == ([], [])


def test_s110_only_noqa_is_out_of_scope(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        _handler("        pass\n", header="except Exception:  # noqa: S110 -- probe"),
    )
    assert noqa_check.find_violations(root) == ([], [])


def test_handler_without_noqa_is_out_of_scope(tmp_path: Path) -> None:
    root = _repo(tmp_path, _handler("        pass\n", header="except Exception:"))
    assert noqa_check.find_violations(root) == ([], [])


def test_bridge_file_handler_is_reported_separately(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        _handler("        pass\n"),
        rel="app/services/iot_bridge.py",
    )
    findings, bridge = noqa_check.find_violations(root)
    assert findings == []
    assert len(bridge) == 1


def test_log_helper_call_is_not_flagged(tmp_path: Path) -> None:
    source = (
        _HEADER
        + "def _log_failure_once():\n"
        + '    logger.debug("otel_tracing_failure")\n'
        + "\n\n"
        + "def f():\n"
        + "    try:\n"
        + "        risky()\n"
        + "    except Exception:  # noqa: BLE001 -- probe\n"
        + "        _log_failure_once()\n"
        + "        return\n"
    )
    root = _repo(tmp_path, source)
    assert noqa_check.find_violations(root) == ([], [])


def test_log_named_helper_that_does_not_log_is_flagged(tmp_path: Path) -> None:
    source = (
        _HEADER
        + "def _log_failure_once():\n"
        + "    pass\n"
        + "\n\n"
        + "def f():\n"
        + "    try:\n"
        + "        risky()\n"
        + "    except Exception:  # noqa: BLE001 -- probe\n"
        + "        _log_failure_once()\n"
    )
    root = _repo(tmp_path, source)
    findings, _ = noqa_check.find_violations(root)
    assert len(findings) == 1


def test_log_helper_returning_false_does_not_qualify(tmp_path: Path) -> None:
    source = (
        _HEADER
        + "def _log_failure_once():\n"
        + "    return False\n"
        + "\n\n"
        + "def f():\n"
        + "    try:\n"
        + "        risky()\n"
        + "    except Exception:  # noqa: BLE001 -- probe\n"
        + "        _log_failure_once()\n"
    )
    root = _repo(tmp_path, source)
    findings, _ = noqa_check.find_violations(root)
    assert len(findings) == 1


def test_log_helper_calling_another_helper_does_not_qualify(
    tmp_path: Path,
) -> None:
    source = (
        _HEADER
        + "def _emit_failure():\n"
        + '    logger.debug("emitted")\n'
        + "\n\n"
        + "def _log_failure_once():\n"
        + "    _emit_failure()\n"
        + "\n\n"
        + "def f():\n"
        + "    try:\n"
        + "        risky()\n"
        + "    except Exception:  # noqa: BLE001 -- probe\n"
        + "        _log_failure_once()\n"
    )
    root = _repo(tmp_path, source)
    findings, _ = noqa_check.find_violations(root)
    assert len(findings) == 1


def test_log_helper_with_logger_method_on_any_receiver_qualifies(
    tmp_path: Path,
) -> None:
    source = (
        _HEADER
        + "def _log_failure_once():\n"
        + '    telemetry.error("otel_tracing_failure")\n'
        + "\n\n"
        + "def f():\n"
        + "    try:\n"
        + "        risky()\n"
        + "    except Exception:  # noqa: BLE001 -- probe\n"
        + "        _log_failure_once()\n"
        + "        return\n"
    )
    root = _repo(tmp_path, source)
    assert noqa_check.find_violations(root) == ([], [])


def test_logging_helper_without_log_in_name_is_flagged(tmp_path: Path) -> None:
    source = (
        _HEADER
        + "def _record_failure():\n"
        + '    logger.debug("recorded")\n'
        + "\n\n"
        + "def f():\n"
        + "    try:\n"
        + "        risky()\n"
        + "    except Exception:  # noqa: BLE001 -- probe\n"
        + "        _record_failure()\n"
    )
    root = _repo(tmp_path, source)
    findings, _ = noqa_check.find_violations(root)
    assert len(findings) == 1


def test_main_exit_codes_report_only_and_strict(tmp_path: Path) -> None:
    root = _repo(tmp_path, _handler("        pass\n"))
    assert noqa_check.main(["--root", str(root)]) == 0
    assert noqa_check.main(["--root", str(root), "--strict"]) == 1


def test_fix_message_names_the_root_cause_fix() -> None:
    assert "never swallow silently" in noqa_check.FIX_MESSAGE


_AS_EXC = "except Exception as exc:  # noqa: BLE001 -- probe"


def test_set_exception_sink_is_not_flagged(tmp_path: Path) -> None:
    root = _repo(tmp_path, _handler("        future.set_exception(exc)\n", _AS_EXC))
    assert noqa_check.find_violations(root) == ([], [])


def test_set_exception_of_a_fresh_exception_is_flagged(tmp_path: Path) -> None:
    body = "        future.set_exception(RuntimeError('poisoned'))\n"
    root = _repo(tmp_path, _handler(body, _AS_EXC))
    findings, _ = noqa_check.find_violations(root)
    assert len(findings) == 1


def test_append_sink_referencing_the_exception_is_not_flagged(
    tmp_path: Path,
) -> None:
    body = '        errors.append({"index": i, "error": str(exc)})\n'
    root = _repo(tmp_path, _handler(body, _AS_EXC))
    assert noqa_check.find_violations(root) == ([], [])


def test_append_sink_with_fstring_exception_is_not_flagged(tmp_path: Path) -> None:
    body = '        warnings.append(f"registration failed: {str(exc)}")\n'
    root = _repo(tmp_path, _handler(body, _AS_EXC))
    assert noqa_check.find_violations(root) == ([], [])


def test_append_of_static_text_is_flagged(tmp_path: Path) -> None:
    body = '        errors.append({"error": "static text"})\n'
    root = _repo(tmp_path, _handler(body, _AS_EXC))
    findings, _ = noqa_check.find_violations(root)
    assert len(findings) == 1


def test_append_referencing_another_variable_is_flagged(tmp_path: Path) -> None:
    body = '        warnings.append(f"registration failed: {other}")\n'
    root = _repo(tmp_path, _handler(body, _AS_EXC))
    findings, _ = noqa_check.find_violations(root)
    assert len(findings) == 1


def test_metrics_counter_increment_is_not_flagged(tmp_path: Path) -> None:
    body = '        _delivery_metrics["failures"] += 1\n'
    root = _repo(tmp_path, _handler(body))
    assert noqa_check.find_violations(root) == ([], [])


def test_counter_increment_on_a_non_metrics_mapping_is_flagged(
    tmp_path: Path,
) -> None:
    body = '        _counters["failures"] += 1\n'
    root = _repo(tmp_path, _handler(body))
    findings, _ = noqa_check.find_violations(root)
    assert len(findings) == 1


def test_metrics_mapping_multiply_assign_is_flagged(tmp_path: Path) -> None:
    body = '        _delivery_metrics["failures"] *= 1\n'
    root = _repo(tmp_path, _handler(body))
    findings, _ = noqa_check.find_violations(root)
    assert len(findings) == 1


def test_acceptance_marker_in_noqa_reason_is_not_flagged(tmp_path: Path) -> None:
    header = (
        "except Exception:  # noqa: BLE001 -- the unavailable verdict "
        "returned below is the trace [rule4-accepted]"
    )
    root = _repo(tmp_path, _handler("        pass\n", header))
    assert noqa_check.find_violations(root) == ([], [])


def test_acceptance_marker_without_a_reason_is_flagged(tmp_path: Path) -> None:
    header = "except Exception:  # noqa: BLE001 -- [rule4-accepted]"
    root = _repo(tmp_path, _handler("        pass\n", header))
    findings, _ = noqa_check.find_violations(root)
    assert len(findings) == 1


def test_acceptance_marker_with_punctuation_only_is_flagged(
    tmp_path: Path,
) -> None:
    header = "except Exception:  # noqa: BLE001 -- [rule4-accepted] ---"
    root = _repo(tmp_path, _handler("        pass\n", header))
    findings, _ = noqa_check.find_violations(root)
    assert len(findings) == 1


def test_acceptance_marker_with_two_word_reason_is_flagged(
    tmp_path: Path,
) -> None:
    header = "except Exception:  # noqa: BLE001 -- verdict returned [rule4-accepted]"
    root = _repo(tmp_path, _handler("        pass\n", header))
    findings, _ = noqa_check.find_violations(root)
    assert len(findings) == 1


def test_marker_outside_the_noqa_comment_does_not_count(tmp_path: Path) -> None:
    source = _handler("        pass  # [rule4-accepted]\n")
    root = _repo(tmp_path, source)
    findings, _ = noqa_check.find_violations(root)
    assert len(findings) == 1


def test_unparseable_file_is_a_scan_error_not_a_silent_skip(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "app/broken.py", "def broken(:\n")
    findings, bridge, errors = noqa_check.scan_violations(tmp_path)
    assert findings == []
    assert bridge == []
    assert len(errors) == 1
    path, reason = errors[0]
    assert path.name == "broken.py"
    assert "SyntaxError" in reason


def test_find_violations_wrapper_still_counts_on_a_broken_tree(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "app/broken.py", "def broken(:\n")
    assert noqa_check.find_violations(tmp_path) == ([], [])


def test_main_strict_fails_on_an_incomplete_scan(tmp_path: Path) -> None:
    _write(tmp_path, "app/broken.py", "def broken(:\n")
    assert noqa_check.main(["--root", str(tmp_path), "--strict"]) == 1
    assert noqa_check.main(["--root", str(tmp_path)]) == 0
