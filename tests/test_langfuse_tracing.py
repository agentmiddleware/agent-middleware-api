"""Langfuse invoke tracing: payload shape, fail-open emit, adapter hook.

The service tests pin the OTLP contract (one trace + one child span per
governed invoke, linkage metadata only, idempotency key sent only as a
SHA-256 hash) and the fail-open contract (unconfigured, unreachable, or
erroring Langfuse never raises into the invoke path). The adapter tests
prove the hook fires on real governed invoke outcomes — a receipted
success and a receipted denial — through the production pipeline.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from datetime import datetime, timezone

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from app.core.auth import get_auth_context
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services import langfuse_tracing
from app.services.agent_money import get_agent_money
from app.services.langfuse_tracing import (
    LangfuseConfig,
    build_invoke_payload,
    emit_invoke_trace,
    load_config,
    schedule_invoke_trace,
)
from app.routers.mcp import ToolPermissionDenied
from app.services.service_registry import get_service_registry
from app.trust.adapters import McpGovernedAdapter
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

_CONFIG = LangfuseConfig(
    public_key="pk-test", secret_key="sk-test", host="https://langfuse.example.test"
)
_STARTED = datetime(2027, 1, 11, 10, 0, 0, tzinfo=timezone.utc)
_ENDED = datetime(2027, 1, 11, 10, 0, 1, 250000, tzinfo=timezone.utc)


# Trace ids are canonical 32-hex (the OTLP form) everywhere: the scope
# mints them in this form, the receipt stores them unchanged, and the
# payload emits them unchanged.
_TRACE_ID = "12345678123456789abcdef012345678"
_OTLP_TRACE_ID = "12345678123456789abcdef012345678"


def _payload_kwargs(**overrides):
    kwargs = {
        "trace_id": _TRACE_ID,
        "tool_name": "finance.abc123",
        "permit_id": "permit-1",
        "receipt_id": "rcpt-1",
        "outcome": "succeeded",
        "latency_ms": 1250,
        "idempotency_key": "client-key-1",
        "started_at": _STARTED,
        "ended_at": _ENDED,
    }
    kwargs.update(overrides)
    return kwargs


def _spans(payload):
    return payload["resourceSpans"][0]["scopeSpans"][0]["spans"]


def _attributes(span):
    return {
        attribute["key"]: attribute["value"]["stringValue"]
        for attribute in span["attributes"]
    }


def test_load_config_requires_all_three_env_vars():
    assert load_config({}) is None
    assert load_config({"LANGFUSE_PUBLIC_KEY": "pk"}) is None
    assert (
        load_config({"LANGFUSE_PUBLIC_KEY": "pk", "LANGFUSE_SECRET_KEY": "sk"}) is None
    )
    assert (
        load_config(
            {
                "LANGFUSE_PUBLIC_KEY": "pk",
                "LANGFUSE_SECRET_KEY": "sk",
                "LANGFUSE_HOST": "  ",
            }
        )
        is None
    )
    config = load_config(
        {
            "LANGFUSE_PUBLIC_KEY": "pk",
            "LANGFUSE_SECRET_KEY": "sk",
            "LANGFUSE_HOST": "https://langfuse.example.test/",
        }
    )
    assert config is not None
    assert config.traces_url == (
        "https://langfuse.example.test/api/public/otel/v1/traces"
    )


def test_payload_shape_and_metadata():
    payload = build_invoke_payload(**_payload_kwargs())

    resource = payload["resourceSpans"][0]["resource"]
    assert _attributes({"attributes": resource["attributes"]}) == {
        "service.name": "amw-gateway"
    }
    scope = payload["resourceSpans"][0]["scopeSpans"][0]["scope"]
    assert scope == {"name": "amw.langfuse_tracing"}

    root_span, child_span = _spans(payload)
    assert root_span["traceId"] == _OTLP_TRACE_ID
    assert len(root_span["traceId"]) == 32
    assert root_span["name"] == "finance.abc123"
    assert root_span["kind"] == 1
    assert root_span["startTimeUnixNano"] == "1799661600000000000"
    assert root_span["endTimeUnixNano"] == "1799661601250000000"
    root_attributes = _attributes(root_span)
    assert root_attributes["langfuse.trace.name"] == "finance.abc123"
    assert root_attributes["langfuse.observation.type"] == "SPAN"
    assert root_attributes["langfuse.trace.public"] == "false"
    assert root_attributes["langfuse.trace.metadata.permit_id"] == "permit-1"
    assert root_attributes["langfuse.trace.metadata.receipt_id"] == "rcpt-1"
    assert root_attributes["langfuse.trace.metadata.outcome"] == "succeeded"
    assert root_attributes["langfuse.trace.metadata.latency_ms"] == "1250"
    assert (
        root_attributes["langfuse.trace.metadata.idempotency_key_hash"]
        == hashlib.sha256(b"client-key-1").hexdigest()
    )

    assert child_span["name"] == "governed_dispatch"
    assert child_span["traceId"] == _OTLP_TRACE_ID
    assert child_span["parentSpanId"] == root_span["spanId"]
    assert child_span["spanId"] != root_span["spanId"]
    assert len(child_span["spanId"]) == 16
    child_attributes = _attributes(child_span)
    assert child_attributes["langfuse.observation.type"] == "SPAN"
    assert child_attributes["langfuse.observation.metadata.outcome"] == "succeeded"

    # The raw idempotency key and the credentials never appear in the payload.
    serialized = json.dumps(payload)
    assert "client-key-1" not in serialized
    assert "pk-test" not in serialized
    assert "sk-test" not in serialized


def test_payload_omits_absent_linkage():
    payload = build_invoke_payload(
        **_payload_kwargs(permit_id=None, receipt_id=None, idempotency_key=None)
    )
    root_attributes = _attributes(_spans(payload)[0])
    metadata_attributes = {
        key: value
        for key, value in root_attributes.items()
        if key.startswith("langfuse.trace.metadata.")
    }
    assert metadata_attributes == {
        "langfuse.trace.metadata.outcome": "succeeded",
        "langfuse.trace.metadata.latency_ms": "1250",
    }


async def test_emit_posts_well_formed_otlp(monkeypatch):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers.get("authorization")
        captured["ingestion_version"] = request.headers.get(
            "x-langfuse-ingestion-version"
        )
        captured["content_type"] = request.headers.get("content-type")
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"successes": [], "errors": []})

    await emit_invoke_trace(
        _CONFIG,
        tool_name="finance.abc123",
        permit_id="permit-1",
        receipt_id="rcpt-1",
        outcome="succeeded",
        latency_ms=1250,
        idempotency_key="client-key-1",
        started_at=_STARTED,
        ended_at=_ENDED,
        transport=httpx.MockTransport(handler),
    )

    assert captured["url"] == (
        "https://langfuse.example.test/api/public/otel/v1/traces"
    )
    expected_auth = "Basic " + base64.b64encode(b"pk-test:sk-test").decode()
    assert captured["authorization"] == expected_auth
    assert captured["ingestion_version"] == "4"
    assert captured["content_type"] == "application/json"
    spans = _spans(captured["body"])
    assert [span["name"] for span in spans] == [
        "finance.abc123",
        "governed_dispatch",
    ]
    assert _attributes(spans[0])["langfuse.trace.metadata.receipt_id"] == "rcpt-1"


async def test_emit_swallows_transport_failure():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("unreachable", request=request)

    # Must return normally: a dead Langfuse cannot fail a governed invoke.
    await emit_invoke_trace(
        _CONFIG,
        tool_name="finance.abc123",
        permit_id="permit-1",
        receipt_id="rcpt-1",
        outcome="succeeded",
        latency_ms=10,
        idempotency_key="client-key-1",
        started_at=_STARTED,
        ended_at=_ENDED,
        transport=httpx.MockTransport(handler),
    )


async def test_emit_swallows_http_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    await emit_invoke_trace(
        _CONFIG,
        tool_name="finance.abc123",
        permit_id=None,
        receipt_id=None,
        outcome="denied",
        latency_ms=10,
        idempotency_key=None,
        started_at=_STARTED,
        ended_at=_ENDED,
        transport=httpx.MockTransport(handler),
    )


async def test_schedule_is_noop_when_unconfigured(monkeypatch):
    recorded: list = []

    async def fake_emit(config, **kwargs):
        recorded.append(kwargs)

    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)
    monkeypatch.setattr(langfuse_tracing, "emit_invoke_trace", fake_emit)

    schedule_invoke_trace(
        tool_name="finance.abc123",
        permit_id="permit-1",
        receipt_id="rcpt-1",
        outcome="succeeded",
        latency_ms=10,
        idempotency_key="client-key-1",
        started_at=_STARTED,
        ended_at=_ENDED,
    )
    await asyncio.sleep(0)
    assert recorded == []


async def test_schedule_emits_in_background_when_configured(monkeypatch):
    recorded: list = []

    async def fake_emit(config, **kwargs):
        recorded.append((config, kwargs))

    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-test")
    monkeypatch.setenv("LANGFUSE_HOST", "https://langfuse.example.test")
    monkeypatch.setattr(langfuse_tracing, "emit_invoke_trace", fake_emit)

    schedule_invoke_trace(
        tool_name="finance.abc123",
        permit_id="permit-1",
        receipt_id="rcpt-1",
        outcome="delivery_uncertain",
        latency_ms=10,
        idempotency_key="client-key-1",
        started_at=_STARTED,
        ended_at=_ENDED,
    )
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert len(recorded) == 1
    config, kwargs = recorded[0]
    assert config.public_key == "pk-test"
    assert kwargs["outcome"] == "delivery_uncertain"
    assert kwargs["receipt_id"] == "rcpt-1"


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.mark.anyio
async def test_adapter_hook_traces_success_and_denial(
    client, clean_database, monkeypatch
):
    recorded: list = []
    monkeypatch.setattr(
        langfuse_tracing,
        "schedule_invoke_trace",
        lambda **kwargs: recorded.append(kwargs),
    )

    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    api_key = provisioned["agent_headers"]["X-API-Key"]
    registry = get_service_registry()
    registry.register_local(
        service_id="langfuse-echo",
        name="Langfuse Echo",
        description="Governed tool for Langfuse hook tests",
        category=ServiceCategory.AGENT_COMMS,
        func=lambda message="ok": {"message": message},
        credits_per_unit=2.0,
        unit_name="call",
    )
    registry.register_local(
        service_id="langfuse-other",
        name="Langfuse Other",
        description="Second governed tool, outside the echo permit's scope",
        category=ServiceCategory.AGENT_COMMS,
        func=lambda message="ok": {"message": message},
        credits_per_unit=2.0,
        unit_name="call",
    )
    try:
        permit = await create_tool_permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name="langfuse-echo",
        )
        auth = await get_auth_context(api_key)
        money = get_agent_money()
        adapter = McpGovernedAdapter()

        raw = {
            "params": {
                "name": "langfuse-echo",
                "arguments": {"message": "hi"},
                "mcpContext": {
                    "wallet_id": wallet_id,
                    "permit_id": permit["permit_id"],
                    "idempotency_key": "langfuse-hook-1",
                },
            }
        }
        request = await adapter.normalize_request(raw, auth=auth, money=money)
        result = await adapter.invoke(request)

        assert result.receipt is not None
        assert len(recorded) == 1
        trace = recorded[0]
        assert trace["tool_name"] == "langfuse-echo"
        assert trace["permit_id"] == permit["permit_id"]
        assert trace["receipt_id"] == result.receipt["receipt_id"]
        assert trace["outcome"] == result.receipt["outcome"]
        assert trace["idempotency_key"] == "langfuse-hook-1"
        assert isinstance(trace["latency_ms"], int)
        assert trace.get("error_type") is None

        # A scope denial against a real permit raises through the adapter
        # carrying its signed denial receipt; the hook must still fire,
        # with the receipt's own outcome and id. (A nonexistent permit
        # deliberately gets no denial receipt — see
        # _action_request_denial_receipt — so the denial is exercised
        # against the verified permit instead.)
        recorded.clear()
        denied_raw = {
            "params": {
                "name": "langfuse-other",
                "arguments": {"message": "hi"},
                "mcpContext": {
                    "wallet_id": wallet_id,
                    "permit_id": permit["permit_id"],
                    "idempotency_key": "langfuse-hook-2",
                },
            }
        }
        denied_request = await adapter.normalize_request(
            denied_raw, auth=auth, money=money
        )
        with pytest.raises(ToolPermissionDenied):
            await adapter.invoke(denied_request)
        assert len(recorded) == 1
        denial_trace = recorded[0]
        assert denial_trace["tool_name"] == "langfuse-other"
        assert denial_trace["error_type"] == "ToolPermissionDenied"
        assert denial_trace["outcome"] == "denied"
        assert denial_trace["receipt_id"] is not None
        assert denial_trace["permit_id"] == permit["permit_id"]
    finally:
        registry.unregister_local("langfuse-echo")
        registry.unregister_local("langfuse-other")
