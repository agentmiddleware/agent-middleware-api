"""
Tests for signed key-lifecycle receipts.

Covers the ``KEY_LIFECYCLE_RECEIPTS_ENABLED`` gate (off = no rows, no
response change), one signed receipt per key create / rotate / revoke /
emergency-revoke while on, verification through the existing receipt
surfaces (``GET /v1/receipts/{id}``, ``.../portable``,
``POST /v1/receipts/verify``), the by-key lookup route, tenant isolation,
and the guarantee that no key material appears in any receipt surface.
"""

import json

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.config import get_settings
from app.db.database import get_session_factory
from app.db.models import APIKeyModel, KeyLifecycleReceiptModel
from app.main import app
from app.services.key_lifecycle_receipts import KeyLifecycleReceiptService
from app.services.signing_keys import get_signing_key_service


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def api_headers():
    return {"X-API-Key": "test-key"}


@pytest.fixture
async def sponsor_wallet(client, api_headers):
    resp = await client.post(
        "/v1/billing/wallets/sponsor",
        json={
            "sponsor_name": "Lifecycle Receipt Corp",
            "email": "lifecycle@test.com",
            "initial_credits": 10000.0,
        },
        headers=api_headers,
    )
    assert resp.status_code == 201
    return resp.json()


@pytest.fixture
def lifecycle_enabled(monkeypatch):
    monkeypatch.setenv("KEY_LIFECYCLE_RECEIPTS_ENABLED", "true")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def _rows_for_key(key_id: str) -> list[KeyLifecycleReceiptModel]:
    factory = get_session_factory()
    async with factory() as session:
        result = await session.execute(
            select(KeyLifecycleReceiptModel)
            .where(KeyLifecycleReceiptModel.key_id == key_id)
            .order_by(KeyLifecycleReceiptModel.created_at)
        )
        return list(result.scalars())


async def _rows_for_wallet(wallet_id: str) -> list[KeyLifecycleReceiptModel]:
    factory = get_session_factory()
    async with factory() as session:
        result = await session.execute(
            select(KeyLifecycleReceiptModel).where(
                KeyLifecycleReceiptModel.wallet_id == wallet_id
            )
        )
        return list(result.scalars())


async def _create_key(client, headers, wallet_id, **overrides):
    body = {"wallet_id": wallet_id, "key_name": "lifecycle_key"}
    body.update(overrides)
    resp = await client.post("/v1/api-keys", json=body, headers=headers)
    assert resp.status_code == 201
    return resp.json()


async def _assert_no_key_material(surfaces: list[str], created: dict) -> None:
    """The key value and its stored hash appear in no receipt surface."""
    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(APIKeyModel, created["key_id"])
    assert row is not None
    for surface in surfaces:
        assert created["api_key"] not in surface
        assert row.key_hash not in surface


@pytest.mark.anyio
async def test_flag_off_create_writes_no_receipt(client, api_headers, sponsor_wallet):
    created = await _create_key(client, api_headers, sponsor_wallet["wallet_id"])
    assert await _rows_for_key(created["key_id"]) == []
    resp = await client.get(
        f"/v1/receipts/key/{created['key_id']}", headers=api_headers
    )
    assert resp.status_code == 404


@pytest.mark.anyio
async def test_flag_off_revoke_writes_no_receipt(client, api_headers, sponsor_wallet):
    wallet_id = sponsor_wallet["wallet_id"]
    created = await _create_key(client, api_headers, wallet_id)
    resp = await client.delete(
        f"/v1/api-keys/{wallet_id}/{created['key_id']}", headers=api_headers
    )
    assert resp.status_code == 204
    assert await _rows_for_key(created["key_id"]) == []


@pytest.mark.anyio
async def test_create_emits_one_verifiable_receipt(
    client, api_headers, sponsor_wallet, lifecycle_enabled
):
    wallet_id = sponsor_wallet["wallet_id"]
    created = await _create_key(
        client,
        api_headers,
        wallet_id,
        key_name="receipted_key",
        expires_in_days=30,
        max_uses=25,
    )

    rows = await _rows_for_key(created["key_id"])
    assert len(rows) == 1
    row = rows[0]
    assert row.action == "create"
    assert row.wallet_id == wallet_id
    parameters = json.loads(row.parameters_json)
    assert parameters["key_name"] == "receipted_key"
    assert parameters["key_prefix"] == created["key_prefix"]
    assert parameters["max_uses"] == 25
    assert parameters["status"] == "active"
    assert row.audit_event_id is not None

    # Read surface: the receipt answers under its own kind, not as an
    # invocation receipt.
    resp = await client.get(f"/v1/receipts/{row.receipt_id}", headers=api_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["kind"] == "key_lifecycle"
    assert body["action"] == "create"
    assert body["key_id"] == created["key_id"]
    assert body["parameters"]["key_name"] == "receipted_key"

    # Verify surface: the existing endpoint verifies the signature.
    resp = await client.post(
        "/v1/receipts/verify",
        json={"receipt_id": row.receipt_id},
        headers=api_headers,
    )
    assert resp.status_code == 200
    verdict = resp.json()
    assert verdict["valid"] is True
    assert verdict["reason"] is None
    assert verdict["receipt"]["receipt_id"] == row.receipt_id

    # Portable surface: canonical signing input + signature, verifiable
    # offline against the signing service.
    resp = await client.get(
        f"/v1/receipts/{row.receipt_id}/portable", headers=api_headers
    )
    assert resp.status_code == 200
    portable = resp.json()
    payload = json.loads(portable["signing_input"])
    assert payload["kind"] == "key_lifecycle"
    assert payload["action"] == "create"
    assert payload["receipt_id"] == row.receipt_id
    ok = await get_signing_key_service().verify_payload(
        payload,
        signature=portable["signature"],
        key_id=portable["kid"],
    )
    assert ok is True

    await _assert_no_key_material(
        [
            json.dumps(body),
            json.dumps(verdict),
            json.dumps(portable),
            row.parameters_json or "",
            row.signature,
        ],
        created,
    )


@pytest.mark.anyio
async def test_wallet_scoped_actor_is_recorded(
    client, api_headers, sponsor_wallet, lifecycle_enabled
):
    wallet_id = sponsor_wallet["wallet_id"]
    first = await _create_key(client, api_headers, wallet_id)
    second = await _create_key(
        client, {"X-API-Key": first["api_key"]}, wallet_id, key_name="second"
    )
    rows = await _rows_for_key(second["key_id"])
    assert len(rows) == 1
    assert rows[0].actor_key_id == first["key_id"]
    assert rows[0].actor_source == "db"


@pytest.mark.anyio
async def test_rotate_emits_receipt_naming_old_and_new(
    client, api_headers, sponsor_wallet, lifecycle_enabled
):
    wallet_id = sponsor_wallet["wallet_id"]
    created = await _create_key(client, api_headers, wallet_id)
    resp = await client.post(
        "/v1/api-keys/rotate",
        json={
            "wallet_id": wallet_id,
            "key_id": created["key_id"],
            "revoke_old": True,
            "reason": "scheduled_rotation",
        },
        headers=api_headers,
    )
    assert resp.status_code == 200
    rotated = resp.json()
    new_key_id = rotated["new_key"]["key_id"]

    rows = await _rows_for_key(new_key_id)
    assert len(rows) == 1
    row = rows[0]
    assert row.action == "rotate"
    parameters = json.loads(row.parameters_json)
    assert parameters["old_key_id"] == created["key_id"]
    assert parameters["new_key_id"] == new_key_id
    assert parameters["revoked_keys"] == [created["key_id"]]
    assert parameters["rotation_id"] == rotated["rotation_id"]
    assert parameters["reason"] == "scheduled_rotation"

    resp = await client.post(
        "/v1/receipts/verify",
        json={"receipt_id": row.receipt_id},
        headers=api_headers,
    )
    assert resp.json()["valid"] is True

    await _assert_no_key_material(
        [json.dumps(resp.json()), row.parameters_json or ""],
        rotated["new_key"],
    )


@pytest.mark.anyio
async def test_revoke_receipt_records_pre_revocation_parameters(
    client, api_headers, sponsor_wallet, lifecycle_enabled
):
    wallet_id = sponsor_wallet["wallet_id"]
    created = await _create_key(
        client, api_headers, wallet_id, max_uses=7, expires_in_days=10
    )
    resp = await client.delete(
        f"/v1/api-keys/{wallet_id}/{created['key_id']}",
        params={"reason": "compromised"},
        headers=api_headers,
    )
    assert resp.status_code == 204

    rows = await _rows_for_key(created["key_id"])
    assert [r.action for r in rows] == ["create", "revoke"]
    revoke = rows[1]
    parameters = json.loads(revoke.parameters_json)
    assert parameters["status_before"] == "active"
    assert parameters["max_uses"] == 7
    assert parameters["key_prefix"] == created["key_prefix"]
    assert parameters["reason"] == "compromised"

    resp = await client.post(
        "/v1/receipts/verify",
        json={"receipt_id": revoke.receipt_id},
        headers=api_headers,
    )
    assert resp.json()["valid"] is True


@pytest.mark.anyio
async def test_emergency_revoke_emits_one_receipt(
    client, api_headers, sponsor_wallet, lifecycle_enabled
):
    wallet_id = sponsor_wallet["wallet_id"]
    first = await _create_key(client, api_headers, wallet_id, key_name="one")
    second = await _create_key(client, api_headers, wallet_id, key_name="two")
    resp = await client.post(
        "/v1/api-keys/emergency-revoke",
        json={
            "wallet_id": wallet_id,
            "reason": "security_incident",
            "create_new_key": True,
        },
        headers=api_headers,
    )
    assert resp.status_code == 200
    result = resp.json()

    rows = [
        r for r in await _rows_for_wallet(wallet_id) if r.action == "emergency_revoke"
    ]
    assert len(rows) == 1
    row = rows[0]
    assert row.key_id == result["new_key"]["key_id"]
    parameters = json.loads(row.parameters_json)
    assert sorted(parameters["revoked_key_ids"]) == sorted(
        [first["key_id"], second["key_id"]]
    )
    assert parameters["new_key_id"] == result["new_key"]["key_id"]
    assert parameters["reason"] == "security_incident"

    resp = await client.post(
        "/v1/receipts/verify",
        json={"receipt_id": row.receipt_id},
        headers=api_headers,
    )
    assert resp.json()["valid"] is True


@pytest.mark.anyio
async def test_create_replay_emits_no_second_receipt(
    client, api_headers, sponsor_wallet, lifecycle_enabled
):
    wallet_id = sponsor_wallet["wallet_id"]
    headers = {**api_headers, "Idempotency-Key": "lifecycle-replay-1"}
    body = {"wallet_id": wallet_id, "key_name": "replayed"}
    first = await client.post("/v1/api-keys", json=body, headers=headers)
    assert first.status_code == 201
    second = await client.post("/v1/api-keys", json=body, headers=headers)
    assert second.status_code == 201
    assert second.json()["api_key"] is None
    assert second.json()["key_id"] == first.json()["key_id"]
    rows = await _rows_for_key(first.json()["key_id"])
    assert len(rows) == 1
    assert rows[0].action == "create"


@pytest.mark.anyio
async def test_second_delete_emits_second_receipt(
    client, api_headers, sponsor_wallet, lifecycle_enabled
):
    """A repeated DELETE performs a fresh revoke write, so it receipts.

    Unlike create/rotate, the delete route has no idempotency replay: the
    underlying service re-applies the revocation, and the receipt mirrors
    that — the second receipt's snapshot shows the key already revoked.
    """
    wallet_id = sponsor_wallet["wallet_id"]
    created = await _create_key(client, api_headers, wallet_id)
    for _ in range(2):
        resp = await client.delete(
            f"/v1/api-keys/{wallet_id}/{created['key_id']}", headers=api_headers
        )
        assert resp.status_code == 204
    rows = await _rows_for_key(created["key_id"])
    assert [r.action for r in rows] == ["create", "revoke", "revoke"]
    second = json.loads(rows[2].parameters_json)
    assert second["status_before"] == "revoked"


@pytest.mark.anyio
async def test_lookup_route_lists_receipts_for_key(
    client, api_headers, sponsor_wallet, lifecycle_enabled
):
    wallet_id = sponsor_wallet["wallet_id"]
    created = await _create_key(client, api_headers, wallet_id)
    await client.delete(
        f"/v1/api-keys/{wallet_id}/{created['key_id']}", headers=api_headers
    )
    resp = await client.get(
        f"/v1/receipts/key/{created['key_id']}", headers=api_headers
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 2
    assert [r["action"] for r in body["receipts"]] == ["create", "revoke"]
    assert all(r["kind"] == "key_lifecycle" for r in body["receipts"])


@pytest.mark.anyio
async def test_lifecycle_receipt_hidden_from_other_wallet(
    client, api_headers, sponsor_wallet, lifecycle_enabled
):
    wallet_id = sponsor_wallet["wallet_id"]
    created = await _create_key(client, api_headers, wallet_id)
    rows = await _rows_for_key(created["key_id"])
    assert len(rows) == 1
    receipt_id = rows[0].receipt_id

    other = await client.post(
        "/v1/billing/wallets/sponsor",
        json={
            "sponsor_name": "Other Corp",
            "email": "other@test.com",
            "initial_credits": 10000.0,
        },
        headers=api_headers,
    )
    assert other.status_code == 201
    other_key = await _create_key(
        client, api_headers, other.json()["wallet_id"], key_name="other"
    )
    stranger = {"X-API-Key": other_key["api_key"]}

    resp = await client.get(f"/v1/receipts/{receipt_id}", headers=stranger)
    assert resp.status_code == 404
    resp = await client.get(f"/v1/receipts/key/{created['key_id']}", headers=stranger)
    assert resp.status_code == 404
    resp = await client.post(
        "/v1/receipts/verify",
        json={"receipt_id": receipt_id},
        headers=stranger,
    )
    assert resp.status_code == 403


@pytest.mark.anyio
async def test_tampered_signature_fails_verification(
    client, api_headers, sponsor_wallet, lifecycle_enabled
):
    wallet_id = sponsor_wallet["wallet_id"]
    created = await _create_key(client, api_headers, wallet_id)
    rows = await _rows_for_key(created["key_id"])
    receipt_id = rows[0].receipt_id

    factory = get_session_factory()
    async with factory() as session:
        model = await session.get(KeyLifecycleReceiptModel, receipt_id)
        model.signature = model.signature[:-2] + "AA"
        session.add(model)
        await session.commit()

    resp = await client.post(
        "/v1/receipts/verify",
        json={"receipt_id": receipt_id},
        headers=api_headers,
    )
    assert resp.status_code == 200
    verdict = resp.json()
    assert verdict["valid"] is False
    assert verdict["reason"] == "receipt_signature_invalid"

    resp = await client.get(f"/v1/receipts/{receipt_id}/portable", headers=api_headers)
    assert resp.status_code == 409


@pytest.mark.anyio
async def test_emission_failure_does_not_fail_key_action(
    client, api_headers, sponsor_wallet, lifecycle_enabled, monkeypatch
):
    async def _raise(self, **kwargs):
        raise RuntimeError("signing unavailable")

    monkeypatch.setattr(KeyLifecycleReceiptService, "emit_receipt", _raise)
    created = await _create_key(client, api_headers, sponsor_wallet["wallet_id"])
    assert created["status"] == "active"
    assert await _rows_for_key(created["key_id"]) == []
