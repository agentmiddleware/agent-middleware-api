"""Tier-2 co-signed receipt wiring (evidence roadmap Phase 2.2).

The prototype in the evidence package proves the co-signed receipt
mechanism with in-process keys. This service is the deployment wiring
for the one receiver AMW controls end to end — the financial-tools
receiver reached through the governed upstream-MCP dispatch path:

* the receiver signs its outcome statement with its own key, held in
  its own process environment, and returns the attestation in the tool
  result's metadata (extracted by the upstream adapter);
* here, the gateway builds its decision statement for a completed
  invoke, signs it and the statement pair with the gateway's active
  signing key, and persists the assembled receipt as a chained audit
  event linked to the Tier-0 receipt and the dispatch attempt. No new
  table and no migration: the audit-events table already exists.

Everything here is gated by the TIER2_COSIGNED_RECEIPTS_ENABLED
setting, which defaults off. A wiring failure never fails the invoke
it describes — the Tier-0 receipt remains the system of record, and
the caller in the invoke layer logs and swallows errors from here.

Claim boundary, unchanged from the roadmap: this wiring unlocks no
public claim. Production receipts remain Tier 0 until a deployment
runs this with a real receiver holding genuinely separate key
custody, and no receipt at any tier proves an action was safe or
correct.
"""

from __future__ import annotations

import base64
import logging
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ..core.config import get_settings
from ..evidence.cosigned_receipts import (
    CoSignedReceipt,
    EffectStatus,
    GatewayDecisionStatement,
    ReceiverOutcomeStatement,
)
from ..schemas.trust import ReceiptResponse
from .audit_log import record_audit_event
from .receipts import get_receipt_service
from .signing_keys import canonical_json, get_signing_key_service, sha256_hex
from .upstream_mcp import ReceiverAttestation, UpstreamMcpResult

logger = logging.getLogger(__name__)

TIER2_AUDIT_EVENT = "evidence.tier2_cosigned_receipt"


def _provider_object_id(result: UpstreamMcpResult) -> str | None:
    """The effect's id in the receiver's books, as the gateway observed it.

    The pilot receiver returns its effect id in the result's structured
    content; the provider request id reported in result metadata is the
    fallback for receivers that report one there instead.
    """
    structured = result.payload.get("structuredContent")
    if isinstance(structured, dict):
        effect_id = structured.get("effect_id")
        if type(effect_id) is int:
            return str(effect_id)
        if type(effect_id) is str and effect_id:
            return effect_id
    return result.provider_request_id


def _authorized_amount(arguments: dict[str, Any]) -> str | None:
    """The amount the gateway authorized, from the invoke arguments.

    The pilot receiver's tool takes an integer amount in minor units
    (cents); the statement carries it as a string so the receiver's
    applied amount can be compared exactly, with no float or decimal
    normalization on either side.
    """
    value = arguments.get("amount_cents")
    if type(value) is int:
        return str(value)
    if type(value) is str and value.isdigit():
        return value
    return None


def parse_receiver_statement(
    attestation: ReceiverAttestation,
) -> ReceiverOutcomeStatement:
    """Rebuild the receiver's statement exactly as it was signed."""
    statement = attestation.statement
    return ReceiverOutcomeStatement(
        tool=statement["tool"],
        request_key_hash=statement["request_key_hash"],
        provider=statement["provider"],
        provider_object_id=statement["provider_object_id"],
        amount=statement["amount"],
        effect_status=EffectStatus(statement["effect_status"]),
        timestamp=statement["timestamp"],
    )


def _receiver_signature_verifies(
    public_key_b64: str, statement: dict[str, Any], signature: str
) -> bool:
    try:
        public_key = Ed25519PublicKey.from_public_bytes(
            base64.b64decode(public_key_b64, validate=True)
        )
        public_key.verify(
            base64.b64decode(signature, validate=True),
            canonical_json(statement).encode(),
        )
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def receiver_attestation_refusal(
    *,
    attestation: ReceiverAttestation,
    gateway_public_key_b64: str,
    pinned_receiver_public_key_b64: str,
) -> str | None:
    """Why the gateway must not counter-sign this attestation, or None.

    With no pinned receiver key configured, the gateway counter-signs
    and leaves receiver-signature verification to the offline verifier
    (the attestation's key id is recorded on the receipt). With a
    pinned key, two custody failures refuse the counter-signature: the
    pinned key is the gateway's own key (same-key custody — the
    receiver's statement would be self-attestation, not Tier 2), or
    the statement's signature does not verify against the pinned key.
    """
    if not pinned_receiver_public_key_b64:
        return None
    if pinned_receiver_public_key_b64 == gateway_public_key_b64:
        return "receiver_key_matches_gateway_key"
    if not _receiver_signature_verifies(
        pinned_receiver_public_key_b64,
        attestation.statement,
        attestation.signature,
    ):
        return "receiver_signature_invalid"
    return None


async def record_tier2_cosigned_receipt(
    *,
    receipt: ReceiptResponse,
    dispatch_attempt: Any,
    upstream_result: UpstreamMcpResult,
    arguments: dict[str, Any],
    forwarded_idempotency_key: str,
) -> bool:
    """Assemble and persist the Tier-2 receipt for one completed invoke.

    Returns True when a receipt was persisted. Expected refusals (flag
    off, an unprovable Tier-0 receipt, a custody refusal) log and
    return False; unexpected failures raise to the caller, which logs
    and swallows them — this evidence attachment must never fail the
    invoke it describes.
    """
    settings = get_settings()
    if not settings.TIER2_COSIGNED_RECEIPTS_ENABLED:
        return False

    signing_input = await get_receipt_service().signing_input(receipt.receipt_id)
    if signing_input is None:
        logger.error(
            "tier2_cosigned_receipt_skipped receipt_id=%s reason=receipt_unprovable",
            receipt.receipt_id,
        )
        return False

    gateway_statement = GatewayDecisionStatement(
        tool=dispatch_attempt.upstream_tool_name,
        request_key_hash=sha256_hex(forwarded_idempotency_key),
        provider=settings.TIER2_RECEIVER_PROVIDER_LABEL,
        provider_object_id=_provider_object_id(upstream_result),
        amount=_authorized_amount(arguments),
        decision="allow",
        gateway_receipt_hash=sha256_hex(signing_input),
    )
    signing_keys = get_signing_key_service()
    gateway_signature, gateway_key_id = await signing_keys.sign_canonical_payload(
        gateway_statement.to_dict()
    )

    receiver_statement: ReceiverOutcomeStatement | None = None
    receiver_signature: str | None = None
    receiver_key_id: str | None = None
    attestation = upstream_result.receiver_attestation
    if attestation is not None:
        gateway_key = await signing_keys.get_active_key()
        refusal = receiver_attestation_refusal(
            attestation=attestation,
            gateway_public_key_b64=gateway_key.public_key_b64,
            pinned_receiver_public_key_b64=settings.TIER2_RECEIVER_PUBLIC_KEY_B64,
        )
        if refusal is not None:
            logger.error(
                "tier2_cosigned_receipt_refused receipt_id=%s reason=%s",
                receipt.receipt_id,
                refusal,
            )
            return False
        receiver_statement = parse_receiver_statement(attestation)
        receiver_signature = attestation.signature
        receiver_key_id = attestation.key_id

    cosigned = CoSignedReceipt(
        gateway_statement=gateway_statement,
        gateway_signature=gateway_signature,
        gateway_key_id=gateway_key_id,
        receiver_statement=receiver_statement,
        receiver_signature=receiver_signature,
        receiver_key_id=receiver_key_id,
        pair_signature="",
    )
    pair_signature, pair_key_id = await signing_keys.sign_canonical_payload(
        cosigned.pair_payload()
    )
    if pair_key_id != gateway_key_id:
        # The active key rotated between the two signatures; a receipt
        # whose statements name different gateway keys is not assembled.
        logger.error(
            "tier2_cosigned_receipt_refused receipt_id=%s "
            "reason=gateway_key_rotated_mid_assembly",
            receipt.receipt_id,
        )
        return False
    cosigned.pair_signature = pair_signature

    await record_audit_event(
        event=TIER2_AUDIT_EVENT,
        wallet_id=receipt.wallet_id,
        tool=receipt.tool,
        key_id=receipt.key_id,
        metadata={
            "receipt_id": receipt.receipt_id,
            "dispatch_attempt_id": dispatch_attempt.attempt_id,
            "idempotency_record_id": receipt.idempotency_record_id,
            "receiver_statement_presence": cosigned.receiver_statement_presence,
            "cosigned_receipt": cosigned.to_dict(),
        },
    )
    return True
