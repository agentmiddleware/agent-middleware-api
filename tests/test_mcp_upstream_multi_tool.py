"""Multi-tool routing for one governed upstream MCP server.

The gateway historically governed exactly one tool on its configured
upstream. These tests prove the multi-tool slice: several tools exposed by
the SAME upstream server are each registered under their own public tool
id and dispatched by the tool name in the invoke request, while the
single-tool configuration keeps behaving identically.

Layers covered:
- configuration parsing/validation for MCP_UPSTREAM_TOOLS,
- startup registration (one adapter per tool, all-or-nothing),
- adapter dispatch (each adapter calls its own upstream tool name),
- governed router behavior end to end (exactly-once per tool, replay per
  tool, cross-tool idempotency-key reuse rejected, unknown tool fails
  closed with no dispatch and no debit).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool
from sqlalchemy import func, select

from app.core.config import Settings
from app.db.database import get_session_factory
from app.db.models import LedgerEntryModel, McpDispatchAttemptModel
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services.service_registry import ServiceRegistry, get_service_registry
from app.services.upstream_mcp import (
    DiscoveredUpstreamTool,
    UpstreamMcpAdapter,
    UpstreamMcpConfiguration,
    UpstreamMcpConfigurationError,
    UpstreamMcpResult,
    register_configured_upstream_mcp,
)
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

TOOLS_JSON = json.dumps(
    [
        {"tool_name": "partner.charge", "public_tool_id": "partner-payments-charge"},
        {"tool_name": "partner.refund", "public_tool_id": "partner-payments-refund"},
    ]
)


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "ENVIRONMENT": "local",
        "MCP_UPSTREAM_ENABLED": True,
        "MCP_UPSTREAM_URL": "http://localhost:9000/mcp",
        "MCP_UPSTREAM_TOOL_NAME": "partner.echo",
        "MCP_UPSTREAM_PUBLIC_TOOL_ID": "partner-echo",
        "MCP_UPSTREAM_BEARER_TOKEN": "secret-partner-token",
        "MCP_UPSTREAM_CREDITS_PER_CALL": "7.5",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def test_configurations_default_to_single_primary_tool() -> None:
    configurations = UpstreamMcpConfiguration.configurations_from_settings(_settings())
    assert len(configurations) == 1
    assert configurations[0].tool_name == "partner.echo"
    assert configurations[0].public_tool_id == "partner-echo"


def test_configurations_expand_additional_tools_sharing_upstream() -> None:
    configurations = UpstreamMcpConfiguration.configurations_from_settings(
        _settings(MCP_UPSTREAM_TOOLS=TOOLS_JSON)
    )
    assert [c.tool_name for c in configurations] == [
        "partner.echo",
        "partner.charge",
        "partner.refund",
    ]
    assert [c.public_tool_id for c in configurations] == [
        "partner-echo",
        "partner-payments-charge",
        "partner-payments-refund",
    ]
    primary = configurations[0]
    for extra in configurations[1:]:
        assert extra.url == primary.url
        assert extra.origin == primary.origin
        assert extra.credits_per_call == primary.credits_per_call
        assert extra.bearer_token.get_secret_value() == (
            primary.bearer_token.get_secret_value()
        )


@pytest.mark.parametrize(
    "tools_value",
    [
        "not-json",
        '{"tool_name": "partner.charge"}',
        '[{"tool_name": "partner.charge"}]',
        '[{"tool_name": "partner.charge", "public_tool_id": "x", "extra": 1}]',
        '[{"tool_name": "partner.echo", "public_tool_id": "other-id"}]',
        '[{"tool_name": "other.tool", "public_tool_id": "partner-echo"}]',
        '[{"tool_name": "bad name!", "public_tool_id": "ok-id"}]',
        '[{"tool_name": "dup.tool", "public_tool_id": "dup-id"},'
        ' {"tool_name": "dup.tool", "public_tool_id": "dup-id-2"}]',
        '[{"tool_name": 42, "public_tool_id": "ok-id"}]',
    ],
)
def test_configurations_reject_invalid_additional_tools(tools_value: str) -> None:
    with pytest.raises(UpstreamMcpConfigurationError):
        UpstreamMcpConfiguration.configurations_from_settings(
            _settings(MCP_UPSTREAM_TOOLS=tools_value)
        )


# ---------------------------------------------------------------------------
# Startup registration
# ---------------------------------------------------------------------------


async def _fake_discover(self: UpstreamMcpAdapter) -> DiscoveredUpstreamTool:
    discovered = DiscoveredUpstreamTool(
        name=self.configuration.tool_name,
        description="multi-tool test double",
        input_schema={"type": "object"},
        output_schema=None,
    )
    self._discovered_tool = discovered
    return discovered


@pytest.mark.anyio
async def test_registration_registers_every_configured_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(UpstreamMcpAdapter, "discover_tool", _fake_discover)
    registry = ServiceRegistry()
    registered = await register_configured_upstream_mcp(
        settings=_settings(MCP_UPSTREAM_TOOLS=TOOLS_JSON),
        registry=registry,
    )

    assert registered is not None
    assert registered["service_id"] == "partner-echo"
    for public_id, tool_name in (
        ("partner-echo", "partner.echo"),
        ("partner-payments-charge", "partner.charge"),
        ("partner-payments-refund", "partner.refund"),
    ):
        service = registry.get_local(public_id)
        assert service is not None
        assert service["execution_backend"] == "upstream_mcp"
        assert service["upstream_tool_name"] == tool_name
        executor = registry.get_executor(public_id)
        assert isinstance(executor, UpstreamMcpAdapter)
        assert executor.configuration.tool_name == tool_name
        assert executor.configuration.public_tool_id == public_id


@pytest.mark.anyio
async def test_registration_is_all_or_nothing_when_discovery_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def flaky_discover(self: UpstreamMcpAdapter) -> DiscoveredUpstreamTool:
        if self.configuration.tool_name == "partner.refund":
            raise UpstreamMcpConfigurationError("tool missing upstream")
        return await _fake_discover(self)

    monkeypatch.setattr(UpstreamMcpAdapter, "discover_tool", flaky_discover)
    registry = ServiceRegistry()
    with pytest.raises(UpstreamMcpConfigurationError):
        await register_configured_upstream_mcp(
            settings=_settings(MCP_UPSTREAM_TOOLS=TOOLS_JSON),
            registry=registry,
        )
    assert registry.get_local("partner-echo") is None
    assert registry.get_local("partner-payments-charge") is None
    assert registry.get_local("partner-payments-refund") is None


# ---------------------------------------------------------------------------
# Adapter dispatch: each adapter calls its own upstream tool name
# ---------------------------------------------------------------------------


class _RecordingSession:
    def __init__(self, tools: list[Tool]) -> None:
        self.tools = tools
        self.called_names: list[str] = []

    async def initialize(self) -> None:
        return None

    async def list_tools(self, cursor: str | None = None) -> ListToolsResult:
        del cursor
        return ListToolsResult(tools=self.tools)

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        read_timeout_seconds: Any | None = None,
        *,
        meta: dict[str, Any] | None = None,
    ) -> CallToolResult:
        del arguments, read_timeout_seconds, meta
        self.called_names.append(name)
        return CallToolResult(
            content=[TextContent(type="text", text=f"ran {name}")],
            isError=False,
        )


def _bind_session(adapter: UpstreamMcpAdapter, session: _RecordingSession) -> None:
    @asynccontextmanager
    async def session_context(**_kwargs: Any) -> AsyncIterator[_RecordingSession]:
        yield session

    adapter._session = session_context  # type: ignore[method-assign]


@pytest.mark.anyio
async def test_adapters_dispatch_their_own_upstream_tool_name() -> None:
    session = _RecordingSession(
        tools=[
            Tool(name="partner.echo", inputSchema={"type": "object"}),
            Tool(name="partner.charge", inputSchema={"type": "object"}),
        ]
    )
    configurations = UpstreamMcpConfiguration.configurations_from_settings(
        _settings(
            MCP_UPSTREAM_TOOLS=(
                '[{"tool_name": "partner.charge",'
                ' "public_tool_id": "partner-payments-charge"}]'
            )
        )
    )
    adapters = []
    for configuration in configurations:
        adapter = UpstreamMcpAdapter(configuration)
        _bind_session(adapter, session)
        discovered = await adapter.discover_tool()
        assert discovered.name == configuration.tool_name
        adapters.append(adapter)

    async def _before_dispatch() -> None:
        return None

    await adapters[0].call_tool(
        {"message": "hi"},
        invocation_id="inv-1",
        idempotency_key="key-1",
        before_dispatch=_before_dispatch,
    )
    await adapters[1].call_tool(
        {"amount": 5},
        invocation_id="inv-2",
        idempotency_key="key-2",
        before_dispatch=_before_dispatch,
    )
    assert session.called_names == ["partner.echo", "partner.charge"]


# ---------------------------------------------------------------------------
# Governed router behavior with two tools on one upstream
# ---------------------------------------------------------------------------


@pytest.fixture
async def client() -> AsyncClient:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as value:
        yield value


def _upstream_result(payload: dict[str, Any]) -> UpstreamMcpResult:
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return UpstreamMcpResult(
        payload=payload,
        canonical_json=canonical,
        response_hash=hashlib.sha256(canonical.encode()).hexdigest(),
        size_bytes=len(canonical.encode()),
        is_error=bool(payload.get("isError")),
    )


@dataclass
class FakeUpstreamExecutor:
    calls: list[dict[str, Any]] = field(default_factory=list)
    dispatch_count: int = 0

    async def call_tool(
        self,
        arguments: dict[str, Any],
        *,
        invocation_id: str,
        idempotency_key: str,
        before_dispatch: Callable[[], Awaitable[None]],
    ) -> UpstreamMcpResult:
        self.calls.append(
            {
                "arguments": arguments,
                "invocation_id": invocation_id,
                "idempotency_key": idempotency_key,
            }
        )
        await before_dispatch()
        self.dispatch_count += 1
        return _upstream_result(
            {
                "content": [{"type": "text", "text": "partner response"}],
                "structuredContent": {"echo": arguments},
                "isError": False,
            }
        )


TOOL_A = "multi-tool-a"
TOOL_B = "multi-tool-b"
UPSTREAM_A = "partner.echo"
UPSTREAM_B = "partner.charge"


def _register(
    tool_name: str, upstream_name: str, executor: FakeUpstreamExecutor
) -> None:
    get_service_registry().register_upstream(
        service_id=tool_name,
        name="Multi Tool Test",
        description="Controlled remote MCP test tool",
        category=ServiceCategory.AGENT_COMMS,
        executor=executor,
        input_schema={
            "type": "object",
            "properties": {"message": {"type": "string"}},
            "required": ["message"],
            "additionalProperties": False,
        },
        output_schema={"type": "object"},
        credits_per_unit=2.0,
        upstream_tool_name=upstream_name,
        upstream_origin="https://partner.example",
    )


def _call_body(
    *,
    tool_name: str,
    wallet_id: str,
    permit_id: str,
    idempotency_key: str,
    message: str = "hello",
) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": f"call-{idempotency_key}",
        "method": "tools/call",
        "params": {
            "name": tool_name,
            "arguments": {"message": message},
            "mcpContext": {
                "wallet_id": wallet_id,
                "permit_id": permit_id,
                "idempotency_key": idempotency_key,
            },
        },
    }


async def _debit_count(wallet_id: str) -> int:
    factory = get_session_factory()
    async with factory() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(LedgerEntryModel)
            .where(
                LedgerEntryModel.wallet_id == wallet_id,
                LedgerEntryModel.action == "debit",
            )
        )
    return int(count or 0)


async def _attempt_upstream_tool_names(wallet_id: str) -> list[str]:
    factory = get_session_factory()
    async with factory() as session:
        rows = (
            await session.execute(
                select(McpDispatchAttemptModel.upstream_tool_name)
                .join(
                    LedgerEntryModel,
                    LedgerEntryModel.entry_id
                    == McpDispatchAttemptModel.ledger_entry_id,
                )
                .where(LedgerEntryModel.wallet_id == wallet_id)
            )
        ).scalars()
    return sorted(rows.all())


@dataclass
class _TwoToolSetup:
    provisioned: dict[str, Any]
    permit_a: dict[str, Any]
    permit_b: dict[str, Any]
    executor_a: FakeUpstreamExecutor
    executor_b: FakeUpstreamExecutor


async def _setup_two_tools(client: AsyncClient) -> _TwoToolSetup:
    provisioned = await provision_agent_wallet(client)
    executor_a = FakeUpstreamExecutor()
    executor_b = FakeUpstreamExecutor()
    _register(TOOL_A, UPSTREAM_A, executor_a)
    _register(TOOL_B, UPSTREAM_B, executor_b)
    permit_a = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name=TOOL_A,
        idem_key="multi-tool-permit-a",
    )
    permit_b = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name=TOOL_B,
        idem_key="multi-tool-permit-b",
    )
    return _TwoToolSetup(provisioned, permit_a, permit_b, executor_a, executor_b)


def _teardown_two_tools() -> None:
    registry = get_service_registry()
    registry.unregister_local(TOOL_A)
    registry.unregister_local(TOOL_B)


@pytest.mark.anyio
async def test_two_tools_on_one_upstream_each_dispatch_exactly_once(
    client: AsyncClient,
    clean_database: None,
) -> None:
    setup = await _setup_two_tools(client)
    wallet_id = setup.provisioned["agent_wallet_id"]
    try:
        first_a = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=TOOL_A,
                wallet_id=wallet_id,
                permit_id=setup.permit_a["permit_id"],
                idempotency_key="multi-tool-key-a",
            ),
            headers=setup.provisioned["agent_headers"],
        )
        first_b = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=TOOL_B,
                wallet_id=wallet_id,
                permit_id=setup.permit_b["permit_id"],
                idempotency_key="multi-tool-key-b",
            ),
            headers=setup.provisioned["agent_headers"],
        )

        assert first_a.status_code == 200
        assert first_b.status_code == 200
        assert first_a.json()["result"]["isError"] is False
        assert first_b.json()["result"]["isError"] is False
        assert setup.executor_a.dispatch_count == 1
        assert setup.executor_b.dispatch_count == 1
        assert await _debit_count(wallet_id) == 2
        # Each dispatch attempt is bound to its own upstream tool name.
        assert await _attempt_upstream_tool_names(wallet_id) == sorted(
            [UPSTREAM_A, UPSTREAM_B]
        )
    finally:
        _teardown_two_tools()


@pytest.mark.anyio
async def test_replay_per_tool_returns_same_receipt_without_second_dispatch(
    client: AsyncClient,
    clean_database: None,
) -> None:
    setup = await _setup_two_tools(client)
    wallet_id = setup.provisioned["agent_wallet_id"]
    try:
        results: dict[str, Any] = {}
        for label, tool_name, permit in (
            ("a", TOOL_A, setup.permit_a),
            ("b", TOOL_B, setup.permit_b),
        ):
            body = _call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit["permit_id"],
                idempotency_key=f"multi-tool-replay-{label}",
            )
            first = await client.post(
                "/mcp/messages",
                json=body,
                headers=setup.provisioned["agent_headers"],
            )
            replay = await client.post(
                "/mcp/messages",
                json=body,
                headers=setup.provisioned["agent_headers"],
            )
            assert first.status_code == 200
            assert replay.status_code == 200
            assert replay.json()["result"] == first.json()["result"]
            results[label] = first.json()["result"]

        # Distinct tools produce distinct receipts.
        assert (
            results["a"]["receipt"]["receipt_id"]
            != results["b"]["receipt"]["receipt_id"]
        )
        assert setup.executor_a.dispatch_count == 1
        assert setup.executor_b.dispatch_count == 1
        assert await _debit_count(wallet_id) == 2
    finally:
        _teardown_two_tools()


@pytest.mark.anyio
async def test_same_idempotency_key_across_different_tools_is_rejected(
    client: AsyncClient,
    clean_database: None,
) -> None:
    setup = await _setup_two_tools(client)
    wallet_id = setup.provisioned["agent_wallet_id"]
    shared_key = "multi-tool-shared-key"
    try:
        first = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=TOOL_A,
                wallet_id=wallet_id,
                permit_id=setup.permit_a["permit_id"],
                idempotency_key=shared_key,
            ),
            headers=setup.provisioned["agent_headers"],
        )
        cross_tool = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=TOOL_B,
                wallet_id=wallet_id,
                permit_id=setup.permit_b["permit_id"],
                idempotency_key=shared_key,
            ),
            headers=setup.provisioned["agent_headers"],
        )

        assert first.status_code == 200
        assert "result" in first.json()
        assert cross_tool.json()["error"]["message"] == "idempotency_key_reused"
        assert setup.executor_a.dispatch_count == 1
        assert setup.executor_b.dispatch_count == 0
        assert setup.executor_b.calls == []
        assert await _debit_count(wallet_id) == 1
    finally:
        _teardown_two_tools()


@pytest.mark.anyio
async def test_unknown_tool_fails_closed_without_dispatch_or_debit(
    client: AsyncClient,
    clean_database: None,
) -> None:
    setup = await _setup_two_tools(client)
    wallet_id = setup.provisioned["agent_wallet_id"]
    try:
        response = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name="partner-unknown-tool",
                wallet_id=wallet_id,
                permit_id=setup.permit_a["permit_id"],
                idempotency_key="multi-tool-unknown-key",
            ),
            headers=setup.provisioned["agent_headers"],
        )

        assert (
            "Tool not found: partner-unknown-tool"
            in (response.json()["error"]["message"])
        )
        assert setup.executor_a.dispatch_count == 0
        assert setup.executor_b.dispatch_count == 0
        assert await _debit_count(wallet_id) == 0
    finally:
        _teardown_two_tools()
