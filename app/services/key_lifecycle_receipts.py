"""Signed receipts for API-key lifecycle actions.

Invocation receipts live in the ``receipts`` table, whose rows are
permit-shaped: a key create / rotate / revoke / emergency-revoke has no
permit, no tool invocation, and no ledger movement, so it cannot be one of
those rows. This service gives those actions their own receipt store
(``key_lifecycle_receipts``) while signing through the same
``SigningKeyService`` path as ``ReceiptService``, so there is one
verification story for both kinds. The signed payload carries
``kind: key_lifecycle`` so a lifecycle receipt can never be presented as
an invocation receipt.

Emission is gated by the ``KEY_LIFECYCLE_RECEIPTS_ENABLED`` setting and is
best-effort at the call site: the api-keys router logs and swallows a
failure here, because a completed key action must not fail over its
receipt. A lifecycle receipt proves the action was authorized by the
holder of the acting credential and recorded at that time; it does not
prove the key was delivered to any particular person.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.sql.elements import ColumnElement

from app.core.config import get_settings
from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import KeyLifecycleReceiptModel
from app.schemas.trust import KeyLifecycleReceiptResponse
from app.services.audit_log import record_audit_event
from app.services.signing_keys import (
    canonical_json,
    get_signing_key_service,
    sha256_hex,
)

logger = logging.getLogger(__name__)

#: Audit event name anchoring a lifecycle receipt in the wallet's chain.
LIFECYCLE_AUDIT_EVENT = "api_keys.lifecycle_receipt"


def _loads_dict(value: str | None) -> dict[str, Any]:
    try:
        decoded = json.loads(value or "{}")
    except json.JSONDecodeError:
        return {}
    return decoded if isinstance(decoded, dict) else {}


def lifecycle_model_to_response(
    model: KeyLifecycleReceiptModel,
) -> KeyLifecycleReceiptResponse:
    return KeyLifecycleReceiptResponse(
        receipt_id=model.receipt_id,
        action=model.action,
        wallet_id=model.wallet_id,
        key_id=model.key_id,
        actor_key_id=model.actor_key_id,
        actor_source=model.actor_source,
        parameters=_loads_dict(model.parameters_json),
        audit_event_id=model.audit_event_id,
        created_at=model.created_at,
        signature=model.signature,
        signature_key_id=model.signature_key_id,
    )


class KeyLifecycleReceiptService:
    """Emit, read, and verify signed key-lifecycle receipts."""

    @staticmethod
    def _verification_payload(
        model: KeyLifecycleReceiptModel,
    ) -> dict[str, Any]:
        """Rebuild the exact payload a row's signature covers.

        Mirrors ``ReceiptService._verification_payload``: identity fields
        always, optional fields only when set, then ``alg``/``kid`` and a
        ``payload_hash`` over everything before it.
        """
        payload: dict[str, Any] = {
            "receipt_id": model.receipt_id,
            "kind": "key_lifecycle",
            "action": model.action,
            "wallet_id": model.wallet_id,
            "key_id": model.key_id,
            "parameters": _loads_dict(model.parameters_json),
            "created_at": model.created_at,
            "alg": "Ed25519",
            "kid": model.signature_key_id,
        }
        if model.actor_key_id is not None:
            payload["actor_key_id"] = model.actor_key_id
        if model.actor_source is not None:
            payload["actor_source"] = model.actor_source
        if model.audit_event_id is not None:
            payload["audit_event_id"] = model.audit_event_id
        payload["payload_hash"] = sha256_hex(payload)
        return payload

    async def emit_receipt(
        self,
        *,
        action: str,
        wallet_id: str,
        key_id: str | None,
        actor_key_id: str | None,
        actor_source: str | None,
        parameters: dict[str, Any],
        endpoint: str,
    ) -> KeyLifecycleReceiptResponse | None:
        """Sign and persist one lifecycle receipt for a completed action.

        Returns ``None`` without writing anything when the feature flag is
        off. Raises on failure; the router owns the decision to log and
        swallow, so a key action never fails over its receipt.
        """
        if not get_settings().KEY_LIFECYCLE_RECEIPTS_ENABLED:
            return None

        receipt_id = f"rcpt-{uuid.uuid4().hex[:16]}"
        # Anchor first: the audit event names the receipt id, and the
        # receipt's signed payload names the audit event, so the two
        # records point at each other and both are hash/signature chained.
        audit_event = await record_audit_event(
            event=LIFECYCLE_AUDIT_EVENT,
            wallet_id=wallet_id,
            endpoint=endpoint,
            auth_source=actor_source,
            key_id=key_id,
            ok=True,
            metadata={"receipt_id": receipt_id, "action": action},
        )

        created_at = utc_now()
        payload: dict[str, Any] = {
            "receipt_id": receipt_id,
            "kind": "key_lifecycle",
            "action": action,
            "wallet_id": wallet_id,
            "key_id": key_id,
            "parameters": parameters,
            "created_at": created_at,
        }
        if actor_key_id is not None:
            payload["actor_key_id"] = actor_key_id
        if actor_source is not None:
            payload["actor_source"] = actor_source
        payload["audit_event_id"] = audit_event.event_id

        signing_keys = get_signing_key_service()
        signature, signature_key_id, _ = await signing_keys.sign_payload(payload)

        model = KeyLifecycleReceiptModel(
            receipt_id=receipt_id,
            action=action,
            wallet_id=wallet_id,
            key_id=key_id,
            actor_key_id=actor_key_id,
            actor_source=actor_source,
            parameters_json=json.dumps(parameters, default=str),
            audit_event_id=audit_event.event_id,
            created_at=created_at,
            signature=signature,
            signature_key_id=signature_key_id,
        )
        factory = get_session_factory()
        async with factory() as session:
            session.add(model)
            await session.commit()
            await session.refresh(model)
        return lifecycle_model_to_response(model)

    async def get_receipt(self, receipt_id: str) -> KeyLifecycleReceiptResponse | None:
        factory = get_session_factory()
        async with factory() as session:
            model = await session.get(KeyLifecycleReceiptModel, receipt_id)
            return lifecycle_model_to_response(model) if model else None

    async def list_for_key(self, key_id: str) -> list[KeyLifecycleReceiptResponse]:
        """Every lifecycle receipt whose subject is ``key_id``, oldest first."""
        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(KeyLifecycleReceiptModel)
                .where(
                    cast(
                        ColumnElement[bool],
                        KeyLifecycleReceiptModel.key_id == key_id,
                    )
                )
                .order_by(cast(ColumnElement[Any], KeyLifecycleReceiptModel.created_at))
            )
            return [lifecycle_model_to_response(model) for model in result.scalars()]

    async def verify_receipt(
        self,
        receipt_id: str,
    ) -> tuple[bool, str | None, KeyLifecycleReceiptResponse | None]:
        factory = get_session_factory()
        async with factory() as session:
            model = await session.get(KeyLifecycleReceiptModel, receipt_id)
            if not model:
                return False, "receipt_not_found", None
            signing_keys = get_signing_key_service()
            ok = await signing_keys.verify_payload(
                self._verification_payload(model),
                signature=model.signature,
                key_id=model.signature_key_id,
                session=session,
            )
            return (
                ok,
                None if ok else "receipt_signature_invalid",
                lifecycle_model_to_response(model),
            )

    async def signing_input(self, receipt_id: str) -> str | None:
        """Canonical bytes the receipt's signature covers, or ``None``.

        Mirrors ``ReceiptService.signing_input``: the bytes are handed out
        only when the stored signature verifies over them, so a receipt
        that cannot be proven is never exported as evidence.
        """
        factory = get_session_factory()
        async with factory() as session:
            model = await session.get(KeyLifecycleReceiptModel, receipt_id)
            if model is None:
                return None
            payload = self._verification_payload(model)
            signing_keys = get_signing_key_service()
            ok = await signing_keys.verify_payload(
                payload,
                signature=model.signature,
                key_id=model.signature_key_id,
                session=session,
            )
            return canonical_json(payload) if ok else None


_service: KeyLifecycleReceiptService | None = None


def get_key_lifecycle_receipt_service() -> KeyLifecycleReceiptService:
    global _service
    if _service is None:
        _service = KeyLifecycleReceiptService()
    return _service
