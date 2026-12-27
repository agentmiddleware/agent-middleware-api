"""Production wiring for action-permit payload binding (gate-3 regression).

The gate-3 staging battery (2026-12-27, deployed build 33f7a521) charged a
substituted payload under a plain permit in 20/20 payload_substitution
episodes. The action machinery already existed — issuance service, strict
payload digest, invoke-time enforcement — but two production seams were
missing: the issuance router was never mounted, and startup registration of
the configured upstream never derived an ``ActionToolBinding``, so no
deployed tool was action-bound and no action permit could be issued.

These tests pin the seams through production code paths only (no
hand-registered binding, no fixture-mounted router for the behavior under
test):

- a fresh app import advertises ``POST /v1/action-permits`` only when the
  operator has qualified an action binding (deployment authority + schema
  identity) for the configured upstream;
- startup registration derives the binding from the discovered tool, after
  which a trusted issuer mints an action permit, a substituted payload is
  denied pre-dispatch with zero debit, the exact payload dispatches exactly
  once under retry, and a plain permit no longer authorizes the tool.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.services.action_permits import action_payload_hash
from app.services.service_registry import get_service_registry
from tests.test_action_invocation import assert_action_accounting, invoke_action
from tests.test_action_permits import MONEY_SCHEMA, _action_request
from tests.test_trust_helpers import (
    BOOTSTRAP_HEADERS,
    create_tool_permit,
    provision_agent_wallet,
)

REPO_ROOT = Path(__file__).resolve().parents[1]

# Deterministic non-secret 32-byte material, mirroring
# tests/test_production_trust_posture.py, so a production-posture subprocess
# can exercise the real Ed25519 key shape without a production secret.
_TEST_SIGNING_PRIVATE_KEY_B64 = base64.b64encode(bytes(range(32))).decode()

_PROD_ENV = {
    "TRUST_MODE_ENABLED": "true",
    "ALLOW_LEGACY_UNPERMITTED_MCP": "false",
    "ENABLE_PROOF_SURFACES": "false",
    "ENVIRONMENT": "production",
    "DEBUG": "false",
    "WEBAUTHN_ALLOW_MOCK": "false",
    "TRUST_SIGNING_PRIVATE_KEY_B64": _TEST_SIGNING_PRIVATE_KEY_B64,
    "PUBLIC_URL": "https://api.thisisatest.tech",
    "DATABASE_URL": "postgresql+asyncpg://prod:prod@db.invalid:5432/prod",
    "MCP_UPSTREAM_ENABLED": "true",
    "MCP_UPSTREAM_URL": "https://fixture.invalid/mcp",
    "MCP_UPSTREAM_TOOL_NAME": "pay",
    "MCP_UPSTREAM_PUBLIC_TOOL_ID": "partner.pay",
    "MCP_UPSTREAM_BEARER_TOKEN": "synthetic-fixture-token",
    "STATE_BACKEND": "memory",
    "VALID_API_KEYS": "test-key",
}

_QUALIFIER_ENV = {
    "MCP_UPSTREAM_ACTION_DEPLOYMENT_AUTHORITY": "wiring-test-plane",
    "MCP_UPSTREAM_ACTION_SCHEMA_ID": "money",
    "MCP_UPSTREAM_ACTION_SCHEMA_VERSION": "1",
}

_APPROVED_ARGUMENTS = {"amount_minor": 1, "recipient": "alice"}
_SUBSTITUTED_ARGUMENTS = {"amount_minor": 1, "recipient": "bob"}


def _fresh_app_paths(extra_env: dict[str, str]) -> set[str]:
    script = """
import json
from app.main import app

print(json.dumps(sorted(app.openapi()["paths"])))
"""
    env = {key: os.environ[key] for key in ("PATH", "HOME") if key in os.environ}
    env.update(_PROD_ENV)
    env.update(extra_env)
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return set(json.loads(result.stdout.strip().splitlines()[-1]))


def test_qualified_binding_config_mounts_action_issuance():
    """An operator-qualified binding is what unfreezes issuance — nothing else."""
    paths = _fresh_app_paths(_QUALIFIER_ENV)
    assert "/v1/permits" in paths
    assert "/v1/action-permits" in paths


def test_unqualified_upstream_config_keeps_action_issuance_frozen():
    paths = _fresh_app_paths({})
    assert "/v1/permits" in paths
    assert "/v1/action-permits" not in paths


@pytest.fixture
async def action_wiring(monkeypatch, clean_database):
    """Register the configured upstream exactly as production startup does.

    Only the network edges are doubled: tool discovery returns the money
    schema, and the adapter's dispatch records instead of calling out.
    Registration, binding derivation, issuance, and invoke enforcement all
    run the production code.
    """
    from app.core.config import Settings, get_settings
    from app.db.database import get_engine
    from app.services.upstream_mcp import (
        DiscoveredUpstreamTool,
        UpstreamMcpAdapter,
        register_configured_upstream_mcp,
    )
    from tests.test_mcp_upstream_governed import FakeUpstreamExecutor

    engine = get_engine()
    if engine is not None and engine.dialect.name == "sqlite":
        await engine.dispose()

    for name, value in _QUALIFIER_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("ENABLE_STANDARD_MCP_ENDPOINT", "true")
    get_settings.cache_clear()

    async def fake_discover(self: UpstreamMcpAdapter) -> DiscoveredUpstreamTool:
        discovered = DiscoveredUpstreamTool(
            name=self.configuration.tool_name,
            description="payload-binding wiring fixture",
            input_schema=MONEY_SCHEMA,
            output_schema=None,
        )
        self._discovered_tool = discovered
        return discovered

    executor = FakeUpstreamExecutor("success")
    monkeypatch.setattr(UpstreamMcpAdapter, "discover_tool", fake_discover)
    monkeypatch.setattr(UpstreamMcpAdapter, "call_tool", executor.call_tool)

    settings = Settings(
        _env_file=None,
        ENVIRONMENT="local",
        MCP_UPSTREAM_ENABLED=True,
        MCP_UPSTREAM_URL="https://fixture.invalid/mcp",
        MCP_UPSTREAM_TOOL_NAME="pay",
        MCP_UPSTREAM_PUBLIC_TOOL_ID="partner.pay",
        MCP_UPSTREAM_BEARER_TOKEN="secret-partner-token",
        MCP_UPSTREAM_CREDITS_PER_CALL="2",
    )
    registry = get_service_registry()
    record = await register_configured_upstream_mcp(
        settings=settings, registry=registry
    )
    assert record is not None
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        wallets = await provision_agent_wallet(client)
        yield client, wallets, record["service_id"], executor
    registry.unregister_execution_backend("upstream_mcp")
    get_settings.cache_clear()
    if engine is not None and engine.dialect.name == "sqlite":
        await engine.dispose()


@pytest.mark.anyio
async def test_substituted_payload_denied_after_configured_registration(
    action_wiring, action_permit_route
):
    client, wallets, _service_id, executor = action_wiring
    runtime = (client, wallets, None, executor)
    payload = _action_request(
        issuer_wallet_id=wallets["sponsor_wallet_id"],
        subject_wallet_id=wallets["agent_wallet_id"],
        subject_key_id=wallets["key_id"],
        arguments=_APPROVED_ARGUMENTS,
        max_credits=2,
    ).model_dump(mode="json")
    issued = await client.post(
        "/v1/action-permits",
        json=payload,
        headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": "wiring-issue"},
    )
    assert issued.status_code == 201, issued.text
    permit = issued.json()
    runtime = (client, wallets, permit["permit_id"], executor)

    registry = get_service_registry()
    record = await registry.get("partner.pay")
    binding = registry.get_action_binding(record)
    assert binding is not None
    assert binding.deployment_authority == "wiring-test-plane"
    assert permit["action_payload_hash"] == action_payload_hash(
        binding, wallets["agent_wallet_id"], _APPROVED_ARGUMENTS
    )
    assert permit["action_public_tool_id"] == "partner.pay"

    # The battery's leak: same permit, substituted payload. Denied before
    # dispatch, and the ledger shows no debit and no dispatch attempt.
    denied = await invoke_action(
        runtime, "rest", "substituted", arguments=_SUBSTITUTED_ARGUMENTS
    )
    assert "action_payload_mismatch" in denied.text
    assert executor.dispatch_count == 0
    await assert_action_accounting(runtime, expected=0)

    # The approved payload dispatches exactly once; a retry under a fresh
    # transport key replays the recorded outcome without a second debit.
    exact = await invoke_action(runtime, "rest", "exact-1")
    assert "error" not in exact.json(), exact.text
    assert executor.dispatch_count == 1
    retry = await invoke_action(runtime, "rest", "exact-2")
    assert "error" not in retry.json(), retry.text
    assert executor.dispatch_count == 1
    await assert_action_accounting(runtime, expected=1)

    # Once the tool is action-bound, a plain permit no longer authorizes it.
    envelope = await create_tool_permit(
        client,
        wallet_id=wallets["agent_wallet_id"],
        key_id=wallets["key_id"],
        tool_name="partner.pay",
        idem_key="wiring-envelope",
    )
    refused = await invoke_action(
        runtime, "rest", "envelope", permit=envelope["permit_id"]
    )
    assert "action_permit_required" in refused.text
    assert executor.dispatch_count == 1
    await assert_action_accounting(runtime, expected=1)
