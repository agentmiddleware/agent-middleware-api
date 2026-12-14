"""Receipt → Langfuse trace reverse link (migration 051).

The trace metadata has always carried the receipt id; these tests prove
the reverse direction: the receipt row persisted for a governed invoke
stores the trace id minted for that invoke, outside the signed payload,
so a receipt can be followed back to its agent-side trace. Untraced
invokes store NULL, and storing the link never changes whether a
receipt's signature verifies.
"""

from __future__ import annotations

import logging
import uuid

import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, inspect, text

from app.core import langfuse_tracing
from app.core.auth import get_auth_context
from app.core.langfuse_tracing import (
    current_invoke_trace_id,
    invoke_trace_scope,
)
from app.db.database import REQUIRED_TRUST_COLUMNS
from app.db.models import ReceiptModel
from app.main import app
from app.routers.mcp import ToolPermissionDenied
from app.schemas.billing import ServiceCategory
from app.services.agent_money import get_agent_money
from app.services.receipts import get_receipt_service
from app.services.service_registry import get_service_registry
from app.trust.adapters import McpGovernedAdapter
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet


# --- migration 051 -----------------------------------------------------------


def test_model_and_boot_check_cover_langfuse_trace_id():
    table = ReceiptModel.__table__
    assert "langfuse_trace_id" in table.c
    assert table.c.langfuse_trace_id.type.length == 64
    assert table.c.langfuse_trace_id.nullable is True
    assert "langfuse_trace_id" in REQUIRED_TRUST_COLUMNS["receipts"]


def test_051_upgrade_preserves_receipts_and_downgrade_drops_column(
    tmp_path, monkeypatch
):
    db_path = tmp_path / "receipt-langfuse-migration.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    sync_url = f"sqlite:///{db_path}"
    config = Config("alembic.ini")
    logging.getLogger("tests.receipt_langfuse_migration").disabled = False

    command.upgrade(config, "050_demo_key_first_used")
    engine = create_engine(sync_url)
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO receipts (
                    receipt_id, permit_id, wallet_id, tool, request_hash,
                    credits_authorized, credits_charged, outcome,
                    signature, signature_key_id
                ) VALUES (
                    'rcpt-legacy-051', 'permit-legacy', 'agt-legacy',
                    'partner-tool', :request_hash, 1, 0, 'denied',
                    'signature', 'sig-legacy'
                )
                """
            ),
            {"request_hash": "b" * 64},
        )
    engine.dispose()

    command.upgrade(config, "051_receipt_langfuse_trace_id")
    engine = create_engine(sync_url)
    columns = {
        column["name"]: column for column in inspect(engine).get_columns("receipts")
    }
    assert "langfuse_trace_id" in columns
    assert columns["langfuse_trace_id"]["nullable"] is True
    with engine.begin() as connection:
        stored = connection.execute(
            text(
                "SELECT langfuse_trace_id FROM receipts "
                "WHERE receipt_id = 'rcpt-legacy-051'"
            )
        ).scalar_one()
    assert stored is None
    engine.dispose()

    command.downgrade(config, "050_demo_key_first_used")
    engine = create_engine(sync_url)
    columns = {column["name"] for column in inspect(engine).get_columns("receipts")}
    assert "langfuse_trace_id" not in columns
    engine.dispose()


# --- invoke trace scope ------------------------------------------------------


def test_scope_publishes_trace_id_only_while_open(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-test")
    monkeypatch.setenv("LANGFUSE_HOST", "https://langfuse.example.test")

    assert current_invoke_trace_id() is None
    with invoke_trace_scope() as trace_id:
        assert trace_id is not None
        # The yielded id uses the canonical 32-hex OTLP form.
        assert uuid.UUID(trace_id).hex == trace_id
        assert current_invoke_trace_id() == trace_id
    assert current_invoke_trace_id() is None


def test_scope_is_inert_when_unconfigured(monkeypatch):
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)

    with invoke_trace_scope() as trace_id:
        assert trace_id is None
        assert current_invoke_trace_id() is None


def test_scope_logs_a_warning_when_setup_fails(monkeypatch, caplog):
    # The scope still degrades to None (best-effort boundary), but the
    # failure is logged — a broad catch at this boundary must not be
    # silent (correction log, 2026-12-14).
    def failing_load_config(env=None):
        raise RuntimeError("config boom")

    monkeypatch.setattr(langfuse_tracing, "load_config", failing_load_config)
    with caplog.at_level(logging.WARNING, logger="app.core.langfuse_tracing"):
        with invoke_trace_scope() as trace_id:
            assert trace_id is None
    assert current_invoke_trace_id() is None
    warnings = [
        record for record in caplog.records if record.levelno == logging.WARNING
    ]
    assert len(warnings) == 1
    assert warnings[0].getMessage() == (
        "langfuse trace scope setup failed; invoke will proceed untraced"
    )
    assert warnings[0].exc_info is not None
    assert warnings[0].exc_info[0] is RuntimeError


# --- stored link through the governed pipeline -------------------------------


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _register_tools(registry) -> None:
    registry.register_local(
        service_id="langfuse-link-echo",
        name="Langfuse Link Echo",
        description="Governed tool for receipt/trace link tests",
        category=ServiceCategory.AGENT_COMMS,
        func=lambda message="ok": {"message": message},
        credits_per_unit=2.0,
        unit_name="call",
    )
    registry.register_local(
        service_id="langfuse-link-other",
        name="Langfuse Link Other",
        description="Second governed tool, outside the echo permit's scope",
        category=ServiceCategory.AGENT_COMMS,
        func=lambda message="ok": {"message": message},
        credits_per_unit=2.0,
        unit_name="call",
    )


def _raw_request(*, tool_name, wallet_id, permit_id, idempotency_key):
    return {
        "params": {
            "name": tool_name,
            "arguments": {"message": "hi"},
            "mcpContext": {
                "wallet_id": wallet_id,
                "permit_id": permit_id,
                "idempotency_key": idempotency_key,
            },
        }
    }


@pytest.mark.anyio
async def test_traced_invokes_store_the_trace_id_on_their_receipts(
    client, clean_database, monkeypatch
):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-test")
    monkeypatch.setenv("LANGFUSE_HOST", "https://langfuse.example.test")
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
    _register_tools(registry)
    try:
        permit = await create_tool_permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name="langfuse-link-echo",
        )
        auth = await get_auth_context(api_key)
        money = get_agent_money()
        adapter = McpGovernedAdapter()
        receipts = get_receipt_service()

        raw = _raw_request(
            tool_name="langfuse-link-echo",
            wallet_id=wallet_id,
            permit_id=permit["permit_id"],
            idempotency_key="langfuse-link-1",
        )
        request = await adapter.normalize_request(raw, auth=auth, money=money)
        result = await adapter.invoke(request)

        assert result.receipt is not None
        assert len(recorded) == 1
        trace_id = recorded[0]["trace_id"]
        assert trace_id is not None
        assert len(trace_id) == 32
        assert all(char in "0123456789abcdef" for char in trace_id)
        payload = langfuse_tracing.build_invoke_payload(**recorded[0])
        spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
        assert all(span["traceId"] == trace_id for span in spans)
        stored = await receipts.get_receipt(result.receipt["receipt_id"])
        assert stored is not None
        assert stored.langfuse_trace_id == trace_id
        # The link is outside the signed payload: the receipt still verifies.
        ok, error, _ = await receipts.verify_receipt(result.receipt["receipt_id"])
        assert error is None
        assert ok is True

        # A receipted denial stores its own invoke's trace id the same way.
        recorded.clear()
        denied_raw = _raw_request(
            tool_name="langfuse-link-other",
            wallet_id=wallet_id,
            permit_id=permit["permit_id"],
            idempotency_key="langfuse-link-2",
        )
        denied_request = await adapter.normalize_request(
            denied_raw, auth=auth, money=money
        )
        with pytest.raises(ToolPermissionDenied):
            await adapter.invoke(denied_request)
        assert len(recorded) == 1
        denial_trace_id = recorded[0]["trace_id"]
        assert denial_trace_id is not None
        assert len(denial_trace_id) == 32
        assert all(char in "0123456789abcdef" for char in denial_trace_id)
        payload = langfuse_tracing.build_invoke_payload(**recorded[0])
        spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
        assert all(span["traceId"] == denial_trace_id for span in spans)
        assert denial_trace_id != trace_id
        denial_receipt_id = recorded[0]["receipt_id"]
        assert denial_receipt_id is not None
        denial_stored = await receipts.get_receipt(denial_receipt_id)
        assert denial_stored is not None
        assert denial_stored.langfuse_trace_id == denial_trace_id
        ok, error, _ = await receipts.verify_receipt(denial_receipt_id)
        assert error is None
        assert ok is True
    finally:
        registry.unregister_local("langfuse-link-echo")
        registry.unregister_local("langfuse-link-other")


@pytest.mark.anyio
async def test_untraced_invoke_stores_no_trace_id(client, clean_database, monkeypatch):
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)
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
    _register_tools(registry)
    try:
        permit = await create_tool_permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name="langfuse-link-echo",
        )
        auth = await get_auth_context(api_key)
        money = get_agent_money()
        adapter = McpGovernedAdapter()

        raw = _raw_request(
            tool_name="langfuse-link-echo",
            wallet_id=wallet_id,
            permit_id=permit["permit_id"],
            idempotency_key="langfuse-link-3",
        )
        request = await adapter.normalize_request(raw, auth=auth, money=money)
        result = await adapter.invoke(request)

        assert result.receipt is not None
        assert len(recorded) == 1
        assert recorded[0]["trace_id"] is None
        stored = await get_receipt_service().get_receipt(result.receipt["receipt_id"])
        assert stored is not None
        assert stored.langfuse_trace_id is None
    finally:
        registry.unregister_local("langfuse-link-echo")
        registry.unregister_local("langfuse-link-other")
