"""Every evidence-bundle write must already be redacted before it hits disk.

CodeQL flags ``path.write_bytes(payload)`` in ``failure_lab.evidence``
(``py/clear-text-storage-sensitive-data``). The sink is generic; the question
is whether any caller can pass an unredacted secret. This test plants
credential-shaped values in every channel that feeds a ``write_bytes`` call
and asserts none of them appear in any written file.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from failure_lab.evidence import build_evidence_bundle


# Credential-shaped values that ``redact()`` / ``redact_text()`` must mask.
# Each is long enough to be scannable and matches the lab's credential patterns
# (``amw_`` / ``sk_`` / bearer / key-name rules).
API_KEY = "amw_live_SEL831_api_key_should_never_land_on_disk"
BEARER_TOKEN = "Bearer sk_live_SEL831_bearer_token_value_xyz"
TRUST_PRIVATE_KEY = "TRUST_SIGNING_PRIVATE_KEY_B64_SEL831_seed_value_abcdef"
CONFIG_TOKEN = "lab-admin-SEL831-config-token-abcdef12"
RESULT_SECRET = "amw_dev_SEL831_result_observation_secret99"
RECEIPT_SECRET = "amw_live_SEL831_receipt_payload_secret88"
REPRO_SECRET = "amw_live_SEL831_repro_command_secret77"
ENV_SECRET = "amw_live_SEL831_process_env_secret66"

ALL_SECRETS = (
    API_KEY,
    "sk_live_SEL831_bearer_token_value_xyz",  # bare token without Bearer prefix
    TRUST_PRIVATE_KEY,
    CONFIG_TOKEN,
    RESULT_SECRET,
    RECEIPT_SECRET,
    REPRO_SECRET,
    ENV_SECRET,
)


def _result_document(*, observation: str, event_detail: str) -> dict:
    return {
        "test_id": "T831",
        "title": "redaction coverage probe",
        "claim": "No written evidence-bundle file carries an unredacted secret.",
        "definition_version": "1",
        "definition_hash": "b" * 64,
        "started_at": "2026-12-16T00:00:00Z",
        "finished_at": "2026-12-16T00:00:01Z",
        "verdict": "PASS",
        "expected": {},
        "matches_expectation": True,
        "limitations": [],
        "events": [
            {
                "at": "2026-12-16T00:00:00Z",
                "kind": "invoke",
                "detail": event_detail,
            }
        ],
        "configurations": [
            {
                "configuration": "C_gateway_with_native_idempotency",
                "label": "Native controls + Agent Middleware",
                "verdict": "PASS",
                "expectation": "PASS",
                "observation": observation,
                "counters": {},
                "attempts": [],
                "downstream_effects": [
                    {
                        "effect_id": "fx-1",
                        "detail": f"tool saw Authorization: {BEARER_TOKEN}",
                    }
                ],
                "crossings": [],
                "gateway": {
                    "api_key_used": API_KEY,
                    "headers": {"Authorization": BEARER_TOKEN},
                },
                "receipts": [],
                "remaining_risks": [],
                "extra": {},
                "error": None,
            }
        ],
    }


def _bundle_bytes(directory: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(directory)).replace(os.sep, "/"): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


@pytest.fixture
def secret_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRUST_SIGNING_PRIVATE_KEY_B64", ENV_SECRET)
    monkeypatch.setenv("STATIC_DEV_API_KEYS", API_KEY)


def test_no_evidence_bundle_file_contains_an_unredacted_secret(
    tmp_path: Path, secret_env: None
) -> None:
    """Plant secrets in every write_bytes input channel; none may survive."""
    target = tmp_path / "bundle"
    document = _result_document(
        observation=f"invoke used {RESULT_SECRET} as the agent credential",
        event_detail=f"Authorization: {BEARER_TOKEN}",
    )

    result = build_evidence_bundle(
        target,
        [document],
        environment={
            "run_id": "sel-831-probe",
            "api_key": API_KEY,
            "admin_token": CONFIG_TOKEN,
            "traffic_source": "ci_run",
        },
        trust_keys={
            "issuer": "lab",
            "signing_private_key_b64": TRUST_PRIVATE_KEY,
            "public_key": "not-a-secret-public-material",
        },
        test_configuration={
            "gateway_url": "http://127.0.0.1:8000",
            "api_key": API_KEY,
            "control_token": CONFIG_TOKEN,
            "downstream_bearer_token": BEARER_TOKEN,
        },
        definitions=[
            {
                "test_id": "T831",
                "title": "redaction coverage probe",
                "api_key": API_KEY,
                "notes": f"definition must not keep {RESULT_SECRET}",
            }
        ],
        receipts={
            "rcpt_sel831": {
                "receipt_id": "rcpt_sel831",
                "api_key": API_KEY,
                "authorization": BEARER_TOKEN,
                "payload": {"token": RECEIPT_SECRET},
            }
        },
        verification_results=[
            {
                "receipt_id": "rcpt_sel831",
                "api_key": API_KEY,
                "claims": {"SIGNATURE_VALID": True},
            }
        ],
        fault_injection_points=[
            {
                "point": "after_debit",
                "token": CONFIG_TOKEN,
                "detail": f"injected with {RESULT_SECRET}",
            }
        ],
        reproduction_command=(
            f"FAILURE_LAB_API_KEY={REPRO_SECRET} python -m failure_lab.run T831"
        ),
        secret_values=ALL_SECRETS,
        include_environment_secrets=True,
        overwrite=True,
    )

    written = _bundle_bytes(result.directory)
    assert written, "bundle wrote no files"
    expected_paths = {
        "environment.json",
        "trust-keys.json",
        "test-definition.json",
        "event-log.jsonl",
        "downstream-effects.json",
        "gateway-events.json",
        "verification-results.json",
        "summary.html",
        "report.txt",
        "results.json",
        "manifest.json",
    }
    missing = expected_paths - set(written)
    assert not missing, f"expected bundle files missing: {sorted(missing)}"
    assert any(path.startswith("receipts/") for path in written)

    leaks: list[str] = []
    for relative, payload in written.items():
        text = payload.decode("utf-8", errors="replace")
        for secret in ALL_SECRETS:
            if secret in text:
                leaks.append(f"{relative}: raw secret of length {len(secret)}")
    assert not leaks, "unredacted secrets reached disk:\n" + "\n".join(leaks)

    # Spot-check that redaction markers actually replaced credential fields
    # rather than the write path simply omitting the documents.
    trust = json.loads(written["trust-keys.json"])
    assert "signing_private_key_b64" in trust
    assert trust["signing_private_key_b64"].startswith("<redacted:")
    assert TRUST_PRIVATE_KEY not in written["trust-keys.json"].decode()

    environment = json.loads(written["environment.json"])
    assert environment["run"]["api_key"].startswith("<redacted:")
    assert environment["test_configuration"]["api_key"].startswith("<redacted:")

    results = json.loads(written["results.json"])
    dumped = json.dumps(results)
    assert RESULT_SECRET not in dumped
    assert API_KEY not in dumped
