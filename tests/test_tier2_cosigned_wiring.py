"""Tier-2 co-signed receipt wiring: gateway + refund-partner receiver.

The refund partner is AMW's own financial-tools receiver in the
test/staging context. With the wiring flag on, a successful governed
dispatch to it must persist a Tier-2 co-signed receipt — the gateway's
decision statement plus the receiver's own signed outcome statement,
counter-signed by the gateway — as a chained audit event linked to
the Tier-0 receipt. The receiver's signing key lives only in the
receiver process (here: a fixture seed in its environment); the
gateway is configured with the receiver's public key only.

The partner module is loaded under a private module name per test so
each test gets a fresh fixture instance with its own environment,
database, and receipt key, independent of other test files that load
the same fixture file under its canonical name.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.config import Settings, get_settings
from app.db.database import get_session_factory
from app.db.models import ControlPlaneAuditEventModel, ReceiptModel
from app.evidence.cosigned_receipts import (
    AxisStatus,
    CoSignedReceipt,
    EffectStatus,
    GatewayDecisionStatement,
    ReceiverOutcomeStatement,
    public_key_b64,
    verify_cosigned_receipt,
)
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services.receipts import get_receipt_service
from app.services.service_registry import get_service_registry
from app.services.signing_keys import canonical_json, get_signing_key_service
from app.services.tier2_cosigned import (
    TIER2_AUDIT_EVENT,
    receiver_attestation_refusal,
)
from app.services.upstream_mcp import (
    ReceiverAttestation,
    UpstreamMcpAdapter,
    UpstreamMcpConfiguration,
    extract_receiver_attestation,
)
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

pytestmark = pytest.mark.anyio

PUBLIC_TOOL = "partner.refund.tier2"
UPSTREAM_TOOL = "partner.refund"
TOKEN = "<MASKED_SECRET_001>"
META_KEY = "io.agentmiddleware/receiver_attestation"
RECEIVER_SEED = bytes(range(32))
RECEIVER_KEY = Ed25519PrivateKey.from_private_bytes(RECEIVER_SEED)
RECEIVER_PUBLIC_KEY_B64 = public_key_b64(RECEIVER_KEY)
_PARTNER_PATH = Path(__file__).parent / "support" / "mcp_refund_partner_app.py"


def _load_partner(db_path: Path, *, receipt_seed: bytes | None) -> Any:
    """Exec the refund-partner fixture as a private module instance."""
    os.environ["MCP_REFUND_PARTNER_ALLOWED_HOST"] = "localhost:9000"
    os.environ["MCP_REFUND_PARTNER_BEARER_TOKEN"] = TOKEN
    os.environ["MCP_REFUND_PARTNER_CONTROL_TOKEN"] = "refund-control"
    os.environ["MCP_REFUND_PARTNER_DB_PATH"] = str(db_path)
    if receipt_seed is None:
        os.environ.pop("MCP_REFUND_PARTNER_RECEIPT_SIGNING_KEY_B64", None)
    else:
        os.environ["MCP_REFUND_PARTNER_RECEIPT_SIGNING_KEY_B64"] = base64.b64encode(
            receipt_seed
        ).decode()
    spec = importlib.util.spec_from_file_location(
        f"tier2_refund_partner_{db_path.stem}", _PARTNER_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "_env_file": None,
        "ENVIRONMENT": "local",
        "MCP_UPSTREAM_ENABLED": True,
        "MCP_UPSTREAM_URL": "http://localhost:9000/mcp",
        "MCP_UPSTREAM_TOOL_NAME": UPSTREAM_TOOL,
        "MCP_UPSTREAM_PUBLIC_TOOL_ID": PUBLIC_TOOL,
        "MCP_UPSTREAM_BEARER_TOKEN": TOKEN,
        "MCP_UPSTREAM_CREDITS_PER_CALL": "2",
        "MCP_UPSTREAM_CALL_TIMEOUT_SECONDS": 10,
    }
    base.update(overrides)
    return Settings(**base)


@pytest.fixture
async def client():
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as caller:
        yield caller


async def _invoke_refund(
    client: AsyncClient,
    *,
    partner: Any,
    settings: Settings,
    refund_ref: str,
    amount_cents: int,
    idempotency_key: str,
) -> dict[str, Any]:
    """Run one governed invoke against the partner and return its receipt."""
    configuration = UpstreamMcpConfiguration.from_settings(settings)
    http_client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=partner.app),
        base_url="http://localhost",
        headers={"Authorization": f"Bearer {TOKEN}"},
        follow_redirects=False,
    )
    adapter = UpstreamMcpAdapter(configuration, http_client=http_client)
    registry = get_service_registry()
    async with partner.mcp_app.router.lifespan_context(partner.mcp_app):
        discovered = await adapter.discover_tool()
        registry.register_upstream(
            service_id=PUBLIC_TOOL,
            name=discovered.name,
            description=discovered.description,
            category=ServiceCategory.AGENT_COMMS,
            executor=adapter,
            input_schema=discovered.input_schema,
            output_schema=discovered.output_schema,
            credits_per_unit=2.0,
            upstream_tool_name=UPSTREAM_TOOL,
            upstream_origin=configuration.origin,
        )
        try:
            provisioned = await provision_agent_wallet(client)
            wallet_id = provisioned["agent_wallet_id"]
            permit = await create_tool_permit(
                client,
                wallet_id=wallet_id,
                key_id=provisioned["key_id"],
                tool_name=PUBLIC_TOOL,
                idem_key=f"{idempotency_key}-permit",
            )
            response = await client.post(
                "/mcp/messages",
                json={
                    "jsonrpc": "2.0",
                    "id": idempotency_key,
                    "method": "tools/call",
                    "params": {
                        "name": PUBLIC_TOOL,
                        "arguments": {
                            "refund_ref": refund_ref,
                            "amount_cents": amount_cents,
                        },
                        "mcpContext": {
                            "wallet_id": wallet_id,
                            "permit_id": permit["permit_id"],
                            "idempotency_key": idempotency_key,
                        },
                    },
                },
                headers=provisioned["agent_headers"],
            )
            assert response.status_code == 200, response.text
            body = response.json()
            assert "error" not in body, body
        finally:
            registry.unregister_local(PUBLIC_TOOL)
            await http_client.aclose()
    async with get_session_factory()() as session:
        receipt = (
            await session.execute(
                select(ReceiptModel).where(ReceiptModel.wallet_id == wallet_id)
            )
        ).scalar_one()
    return {
        "wallet_id": wallet_id,
        "receipt_id": receipt.receipt_id,
        "outcome": receipt.outcome,
        "dispatch_attempt_id": receipt.dispatch_attempt_id,
    }


async def _tier2_events(wallet_id: str) -> list[dict[str, Any]]:
    async with get_session_factory()() as session:
        rows = (
            (
                await session.execute(
                    select(ControlPlaneAuditEventModel).where(
                        ControlPlaneAuditEventModel.event == TIER2_AUDIT_EVENT,
                        ControlPlaneAuditEventModel.wallet_id == wallet_id,
                    )
                )
            )
            .scalars()
            .all()
        )
    return [json.loads(row.metadata_json or "{}") for row in rows]


def _cosigned_from_dict(data: dict[str, Any]) -> CoSignedReceipt:
    gateway = data["gateway_statement"]
    receiver = data["receiver_statement"]
    return CoSignedReceipt(
        gateway_statement=GatewayDecisionStatement(**gateway),
        gateway_signature=data["gateway_signature"],
        gateway_key_id=data["gateway_key_id"],
        receiver_statement=(
            ReceiverOutcomeStatement(
                **{
                    **receiver,
                    "effect_status": EffectStatus(receiver["effect_status"]),
                }
            )
            if receiver is not None
            else None
        ),
        receiver_signature=data["receiver_signature"],
        receiver_key_id=data["receiver_key_id"],
        pair_signature=data["pair_signature"],
    )


def _enable_wiring(monkeypatch: pytest.MonkeyPatch, **overrides: Any) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "TIER2_COSIGNED_RECEIPTS_ENABLED", True)
    for name, value in overrides.items():
        monkeypatch.setattr(settings, name, value)


async def test_flag_on_keyed_receiver_produces_verifiable_tier2_receipt(
    client: AsyncClient,
    clean_database: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert Settings.model_fields["TIER2_COSIGNED_RECEIPTS_ENABLED"].default is False
    _enable_wiring(monkeypatch, TIER2_RECEIVER_PUBLIC_KEY_B64=RECEIVER_PUBLIC_KEY_B64)
    partner = _load_partner(tmp_path / "partner.sqlite3", receipt_seed=RECEIVER_SEED)

    invoke = await _invoke_refund(
        client,
        partner=partner,
        settings=_settings(),
        refund_ref="tier2-e2e",
        amount_cents=2500,
        idempotency_key="tier2-e2e-1",
    )
    assert invoke["outcome"] == "success"

    events = await _tier2_events(invoke["wallet_id"])
    assert len(events) == 1
    metadata = events[0]
    assert metadata["receipt_id"] == invoke["receipt_id"]
    assert metadata["dispatch_attempt_id"] == invoke["dispatch_attempt_id"]
    assert metadata["receiver_statement_presence"] == "present"

    cosigned = _cosigned_from_dict(metadata["cosigned_receipt"])
    effects, _total = partner._effect_rows("tier2-e2e")
    assert len(effects) == 1
    assert cosigned.receiver_statement is not None
    assert cosigned.receiver_statement.provider_object_id == str(
        effects[0]["effect_id"]
    )
    assert cosigned.receiver_statement.amount == "2500"
    assert (
        cosigned.receiver_statement.request_key_hash
        == hashlib.sha256(b"tier2-e2e-1").hexdigest()
    )
    assert cosigned.receiver_key_id == "refund-partner-receipts-v1"

    gateway_key = await get_signing_key_service().get_active_key()
    report = verify_cosigned_receipt(
        cosigned,
        gateway_public_key_b64=gateway_key.public_key_b64,
        receiver_public_key_b64=RECEIVER_PUBLIC_KEY_B64,
    )
    axes = report.to_dict()
    for axis in (
        "gateway_signature",
        "receiver_signature",
        "gateway_counter_signature",
        "agreement_request_key_hash",
        "agreement_amount",
        "agreement_provider_object_id",
        "agreement_effect_status",
    ):
        assert axes[axis]["status"] == "pass", (axis, axes[axis])
    assert report.receiver_statement_presence == "present"
    assert report.gateway_decision == "allow"
    assert report.receiver_effect_status == "committed"


async def test_same_key_custody_is_refused(
    client: AsyncClient,
    clean_database: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signing_keys = get_signing_key_service()
    await signing_keys.ensure_active_key()
    gateway_private = signing_keys._load_private_key()
    assert isinstance(gateway_private, Ed25519PrivateKey)
    gateway_seed = gateway_private.private_bytes(
        Encoding.Raw, PrivateFormat.Raw, NoEncryption()
    )
    gateway_public = public_key_b64(gateway_private)
    # Custody collapse: the "receiver" holds the gateway's own key, and
    # the gateway is configured to pin that same key as the receiver's.
    _enable_wiring(monkeypatch, TIER2_RECEIVER_PUBLIC_KEY_B64=gateway_public)
    partner = _load_partner(tmp_path / "partner.sqlite3", receipt_seed=gateway_seed)

    invoke = await _invoke_refund(
        client,
        partner=partner,
        settings=_settings(),
        refund_ref="tier2-samekey",
        amount_cents=100,
        idempotency_key="tier2-samekey-1",
    )
    assert invoke["outcome"] == "success"
    assert await _tier2_events(invoke["wallet_id"]) == []


async def test_flag_off_produces_no_tier2_receipt(
    client: AsyncClient,
    clean_database: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "TIER2_COSIGNED_RECEIPTS_ENABLED", False)
    partner = _load_partner(tmp_path / "partner.sqlite3", receipt_seed=RECEIVER_SEED)

    invoke = await _invoke_refund(
        client,
        partner=partner,
        settings=_settings(),
        refund_ref="tier2-flagoff",
        amount_cents=100,
        idempotency_key="tier2-flagoff-1",
    )
    assert invoke["outcome"] == "success"
    assert await _tier2_events(invoke["wallet_id"]) == []
    verified, error, _receipt = await get_receipt_service().verify_receipt(
        invoke["receipt_id"]
    )
    assert verified is True and error is None


async def test_flag_on_unkeyed_receiver_records_absent_statement(
    client: AsyncClient,
    clean_database: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_wiring(monkeypatch)
    partner = _load_partner(tmp_path / "partner.sqlite3", receipt_seed=None)

    invoke = await _invoke_refund(
        client,
        partner=partner,
        settings=_settings(),
        refund_ref="tier2-absent",
        amount_cents=100,
        idempotency_key="tier2-absent-1",
    )
    assert invoke["outcome"] == "success"

    events = await _tier2_events(invoke["wallet_id"])
    assert len(events) == 1
    assert events[0]["receiver_statement_presence"] == "absent"
    cosigned = _cosigned_from_dict(events[0]["cosigned_receipt"])
    assert cosigned.receiver_statement is None

    gateway_key = await get_signing_key_service().get_active_key()
    report = verify_cosigned_receipt(
        cosigned,
        gateway_public_key_b64=gateway_key.public_key_b64,
        receiver_public_key_b64=RECEIVER_PUBLIC_KEY_B64,
    )
    assert report.gateway_signature.status is AxisStatus.PASS
    assert report.gateway_counter_signature.status is AxisStatus.PASS
    assert report.receiver_signature.status is AxisStatus.ABSENT
    assert report.agreement_amount.status is AxisStatus.NOT_CHECKED
    assert report.receiver_statement_presence == "absent"


def _valid_attestation_dict() -> dict[str, Any]:
    return {
        "statement": {
            "tool": "partner.refund",
            "request_key_hash": "a" * 64,
            "provider": "refund-partner",
            "provider_object_id": "7",
            "amount": "2500",
            "effect_status": "committed",
            "timestamp": "2026-12-24T00:00:00+00:00",
        },
        "signature": base64.b64encode(b"\x01" * 64).decode(),
        "key_id": "refund-partner-receipts-v1",
    }


def test_extract_receiver_attestation_accepts_well_formed() -> None:
    attestation = extract_receiver_attestation(
        {META_KEY: _valid_attestation_dict()}, META_KEY
    )
    assert attestation is not None
    assert attestation.key_id == "refund-partner-receipts-v1"
    assert attestation.statement["provider_object_id"] == "7"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda v: v.pop("statement"),
        lambda v: v["statement"].pop("amount"),
        lambda v: v["statement"].update({"extra": "x"}),
        lambda v: v["statement"].update({"effect_status": "exploded"}),
        lambda v: v["statement"].update({"request_key_hash": "A" * 64}),
        lambda v: v["statement"].update({"request_key_hash": "a" * 63}),
        lambda v: v["statement"].update({"amount": 2500}),
        lambda v: v["statement"].update({"provider_object_id": 7}),
        lambda v: v.update({"signature": "not-base64!"}),
        lambda v: v.update({"signature": base64.b64encode(b"\x01" * 32).decode()}),
        lambda v: v.update({"key_id": "has space"}),
        lambda v: v.update({"key_id": ""}),
    ],
)
def test_extract_receiver_attestation_rejects_malformed(mutate: Any) -> None:
    value = _valid_attestation_dict()
    mutate(value)
    assert extract_receiver_attestation({META_KEY: value}, META_KEY) is None
    assert extract_receiver_attestation({}, META_KEY) is None
    assert extract_receiver_attestation(None, META_KEY) is None
    assert extract_receiver_attestation({META_KEY: value}, "") is None


def test_receiver_attestation_refusal_rules() -> None:
    statement = _valid_attestation_dict()["statement"]
    signature = base64.b64encode(
        RECEIVER_KEY.sign(canonical_json(statement).encode())
    ).decode()
    attestation = ReceiverAttestation(
        statement=statement,
        signature=signature,
        key_id="refund-partner-receipts-v1",
    )
    gateway_public = public_key_b64(Ed25519PrivateKey.generate())
    # No pinned key: accepted, verification left to the offline verifier.
    assert (
        receiver_attestation_refusal(
            attestation=attestation,
            gateway_public_key_b64=gateway_public,
            pinned_receiver_public_key_b64="",
        )
        is None
    )
    # Pinned receiver key, valid signature: accepted.
    assert (
        receiver_attestation_refusal(
            attestation=attestation,
            gateway_public_key_b64=gateway_public,
            pinned_receiver_public_key_b64=RECEIVER_PUBLIC_KEY_B64,
        )
        is None
    )
    # Pinned key is the gateway's own key: same-key custody, refused.
    assert (
        receiver_attestation_refusal(
            attestation=attestation,
            gateway_public_key_b64=RECEIVER_PUBLIC_KEY_B64,
            pinned_receiver_public_key_b64=RECEIVER_PUBLIC_KEY_B64,
        )
        == "receiver_key_matches_gateway_key"
    )
    # Tampered statement under a pinned key: signature no longer verifies.
    tampered = ReceiverAttestation(
        statement={**statement, "amount": "9999"},
        signature=signature,
        key_id="refund-partner-receipts-v1",
    )
    assert (
        receiver_attestation_refusal(
            attestation=tampered,
            gateway_public_key_b64=gateway_public,
            pinned_receiver_public_key_b64=RECEIVER_PUBLIC_KEY_B64,
        )
        == "receiver_signature_invalid"
    )


async def test_sign_canonical_payload_uses_plain_canonical_convention(
    clean_database: None,
) -> None:
    signing_keys = get_signing_key_service()
    payload = {"tool": "partner.refund", "decision": "allow"}
    signature, key_id = await signing_keys.sign_canonical_payload(payload)
    active = await signing_keys.get_active_key()
    assert key_id == active.key_id
    public_key = Ed25519PublicKey.from_public_bytes(
        base64.b64decode(active.public_key_b64, validate=True)
    )
    # Verifies over the payload exactly as given — no envelope fields.
    public_key.verify(
        base64.b64decode(signature, validate=True),
        canonical_json(payload).encode(),
    )
    with pytest.raises(InvalidSignature):
        public_key.verify(
            base64.b64decode(signature, validate=True),
            canonical_json({**payload, "decision": "deny"}).encode(),
        )


def test_partner_canonical_json_matches_gateway_canonicalization(
    tmp_path: Path,
) -> None:
    partner = _load_partner(tmp_path / "partner.sqlite3", receipt_seed=None)
    statement = _valid_attestation_dict()["statement"]
    assert partner._canonical_json(statement) == canonical_json(statement)
