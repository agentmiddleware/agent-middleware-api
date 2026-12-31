"""SEL-832: MCP client responses must not echo exception text.

CodeQL ``py/stack-trace-exposure`` (alerts #7–#13, #48) flags paths in
``app/routers/mcp.py`` where ``str(e)`` / tool exception text reaches the
JSON-RPC or HTTP error body. The client must get a canned public message plus
an opaque request id; the real exception stays in server logs under that id.

Also covers SEL-686: ``refund_failed`` must not carry the local tool's text.
"""

from __future__ import annotations

import logging
import re

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services.service_registry import get_service_registry
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}
SENTINEL = "INTERNAL_SECRET_/etc/db.sqlite"
REQUEST_ID = re.compile(r"^[0-9A-Za-z._-]{1,64}$")
LOGGER = "app.routers.mcp"


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def standard_mcp_enabled(monkeypatch):
    monkeypatch.setenv("ENABLE_STANDARD_MCP_ENDPOINT", "true")
    get_settings.cache_clear()
    yield
    monkeypatch.setenv("ENABLE_STANDARD_MCP_ENDPOINT", "false")
    get_settings.cache_clear()


def _assert_no_sentinel(wire: str) -> None:
    assert SENTINEL not in wire
    assert "INTERNAL_SECRET_" not in wire
    assert "/etc/db.sqlite" not in wire


def _assert_request_id(data: dict) -> str:
    request_id = data["request_id"]
    assert REQUEST_ID.match(request_id)
    return request_id


def _assert_logged_under(caplog, request_id: str) -> None:
    record = next(
        r
        for r in caplog.records
        if request_id in r.getMessage()
        and (
            "mcp_jsonrpc_error" in r.getMessage()
            or "mcp_invoke_error" in r.getMessage()
        )
    )
    assert record.name == LOGGER
    assert record.levelno >= logging.ERROR
    assert SENTINEL in record.getMessage() or (
        record.exc_info is not None and SENTINEL in str(record.exc_info[1])
    )


@pytest.mark.anyio
async def test_governed_tool_failure_hides_exception_text(
    client, clean_database, caplog
):
    """Refunded local tool failure: canned reason, no sentinel, request id."""
    provisioned = await provision_agent_wallet(client)
    registry = get_service_registry()

    def exploding_tool() -> dict:
        raise RuntimeError(SENTINEL)

    registry.register_local(
        service_id="sel832-fail-tool",
        name="SEL-832 Fail Tool",
        description="Raises a sentinel that must stay server-side",
        category=ServiceCategory.AGENT_COMMS,
        func=exploding_tool,
        credits_per_unit=2.0,
        unit_name="call",
    )
    try:
        permit = await create_tool_permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name="sel832-fail-tool",
            idem_key="sel832-fail-permit-1",
        )
        with caplog.at_level(logging.ERROR, logger=LOGGER):
            resp = await client.post(
                "/mcp/messages",
                json={
                    "jsonrpc": "2.0",
                    "id": "sel832-fail-1",
                    "method": "tools/call",
                    "params": {
                        "name": "sel832-fail-tool",
                        "arguments": {},
                        "mcpContext": {
                            "wallet_id": provisioned["agent_wallet_id"],
                            "permit_id": permit["permit_id"],
                            "idempotency_key": "sel832-fail-invoke-1",
                        },
                    },
                },
                headers=provisioned["agent_headers"],
            )
    finally:
        registry.unregister_local("sel832-fail-tool")

    assert resp.status_code == 200
    error = resp.json()["error"]
    assert error["code"] == -32603
    assert error["message"] == "tool_execution_failed"
    _assert_no_sentinel(resp.text)
    request_id = _assert_request_id(error["data"])
    assert error["data"]["receipt"]["outcome"] == "failed_refunded"
    _assert_logged_under(caplog, request_id)


@pytest.mark.anyio
async def test_governed_refund_failure_hides_tool_exception_text(
    client, clean_database, monkeypatch, caplog
):
    """SEL-686/SEL-832: refund_failed is bare; tool sentinel stays server-side."""
    provisioned = await provision_agent_wallet(client)
    registry = get_service_registry()

    def exploding_tool() -> dict:
        raise RuntimeError(SENTINEL)

    async def failing_refund(self, **_kwargs):
        raise RuntimeError("refund store unavailable")

    registry.register_local(
        service_id="sel832-refund-tool",
        name="SEL-832 Refund Tool",
        description="Fails, then refund fails",
        category=ServiceCategory.AGENT_COMMS,
        func=exploding_tool,
        credits_per_unit=2.0,
        unit_name="call",
    )
    monkeypatch.setattr(
        "app.services.agent_money.AgentMoney.refund_charge", failing_refund
    )
    try:
        permit = await create_tool_permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name="sel832-refund-tool",
            idem_key="sel832-refund-permit-1",
        )
        with caplog.at_level(logging.ERROR, logger=LOGGER):
            resp = await client.post(
                "/mcp/messages",
                json={
                    "jsonrpc": "2.0",
                    "id": "sel832-refund-1",
                    "method": "tools/call",
                    "params": {
                        "name": "sel832-refund-tool",
                        "arguments": {},
                        "mcpContext": {
                            "wallet_id": provisioned["agent_wallet_id"],
                            "permit_id": permit["permit_id"],
                            "idempotency_key": "sel832-refund-invoke-1",
                        },
                    },
                },
                headers=provisioned["agent_headers"],
            )
    finally:
        registry.unregister_local("sel832-refund-tool")

    assert resp.status_code == 200
    error = resp.json()["error"]
    assert error["code"] == -32603
    assert error["message"] == "refund_failed"
    _assert_no_sentinel(resp.text)
    request_id = _assert_request_id(error["data"])
    assert error["data"]["receipt"]["outcome"] == "failed_unrefunded"
    _assert_logged_under(caplog, request_id)


@pytest.mark.anyio
async def test_standard_mcp_refund_failure_hides_tool_exception_text(
    client,
    standard_mcp_enabled,
    clean_database,
    monkeypatch,
    caplog,
):
    """POST /mcp must match /mcp/messages: bare refund_failed, no tool text."""
    provisioned = await provision_agent_wallet(client)
    registry = get_service_registry()

    def exploding_tool() -> dict:
        raise RuntimeError(SENTINEL)

    async def failing_refund(self, **_kwargs):
        raise RuntimeError("refund store unavailable")

    registry.register_local(
        service_id="sel832-std-refund-tool",
        name="SEL-832 Standard Refund Tool",
        description="Fails, then refund fails, via POST /mcp",
        category=ServiceCategory.AGENT_COMMS,
        func=exploding_tool,
        credits_per_unit=2.0,
        unit_name="call",
    )
    monkeypatch.setattr(
        "app.services.agent_money.AgentMoney.refund_charge", failing_refund
    )
    try:
        permit = await create_tool_permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name="sel832-std-refund-tool",
            idem_key="sel832-std-refund-permit-1",
        )
        with caplog.at_level(logging.ERROR, logger=LOGGER):
            resp = await client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 42,
                    "method": "tools/call",
                    "params": {
                        "name": "sel832-std-refund-tool",
                        "arguments": {},
                        "mcpContext": {
                            "wallet_id": provisioned["agent_wallet_id"],
                            "permit_id": permit["permit_id"],
                        },
                    },
                },
                headers={
                    **provisioned["agent_headers"],
                    **MCP_HEADERS,
                    "Idempotency-Key": "sel832-std-refund-invoke-1",
                },
            )
    finally:
        registry.unregister_local("sel832-std-refund-tool")

    assert resp.status_code == 200
    error = resp.json()["error"]
    assert error["code"] == -32603
    assert error["message"] == "refund_failed"
    _assert_no_sentinel(resp.text)
    request_id = _assert_request_id(error.get("data") or {})
    _assert_logged_under(caplog, request_id)


@pytest.mark.anyio
async def test_http_invoke_tool_failure_hides_exception_text(
    client, clean_database, caplog
):
    """Legacy REST invoke must not echo the tool sentinel either."""
    provisioned = await provision_agent_wallet(client)
    registry = get_service_registry()

    def exploding_tool() -> dict:
        raise RuntimeError(SENTINEL)

    registry.register_local(
        service_id="sel832-http-fail-tool",
        name="SEL-832 HTTP Fail Tool",
        description="Raises a sentinel on the REST invoke path",
        category=ServiceCategory.AGENT_COMMS,
        func=exploding_tool,
        credits_per_unit=1.0,
        unit_name="call",
    )
    try:
        with caplog.at_level(logging.ERROR, logger=LOGGER):
            resp = await client.post(
                "/mcp/tools/sel832-http-fail-tool/invoke",
                json={
                    "name": "sel832-http-fail-tool",
                    "arguments": {},
                    "mcp_context": {
                        "wallet_id": provisioned["agent_wallet_id"],
                        "idempotency_key": "sel832-http-fail-1",
                    },
                },
                headers=provisioned["agent_headers"],
            )
    finally:
        registry.unregister_local("sel832-http-fail-tool")

    assert resp.status_code == 200
    body = resp.json()
    assert body["isError"] is True
    assert body["content"] == [{"type": "text", "text": "Error: tool_execution_failed"}]
    _assert_no_sentinel(resp.text)
    request_id = resp.headers.get("x-request-id")
    assert request_id is not None
    assert REQUEST_ID.match(request_id)
    _assert_logged_under(caplog, request_id)
