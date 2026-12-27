from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import importlib.util
import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Protocol, cast

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.core.config import Settings, get_settings
from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import SigningKeyModel


class SigningKeyError(RuntimeError):
    """Raised when trust-plane signing or verification cannot proceed."""


# Names the exact byte-level contract :func:`canonical_json` implements, so an
# independent verifier can state which rules it was written against. Bump only
# when the bytes a signature covers change shape — never for additive fields,
# which are already handled by signing them only when present.
RECEIPT_CANONICALIZATION = "awi-canonical-json/1"

# Bounded signing envelope. AWS KMS signs pure Ed25519 only over a RAW message
# of at most 4096 bytes, so under ``TRUST_SIGNING_BACKEND=aws_kms`` a larger
# canonical payload is not signed directly: the signer signs the canonical
# bytes of ``{alg, kid, payload_sha256}`` instead and tags the stored signature
# ``Ed25519-sha256-envelope:<base64>``. The signed payload itself is unchanged.
# Untagged signatures are plain Ed25519 over the payload bytes, exactly as
# before. Verifiers accept the envelope only for payloads over the threshold,
# so a small artifact has exactly one valid signature form.
SIGNATURE_ALG = "Ed25519"
SIGNATURE_ENVELOPE_ALG = "Ed25519-sha256-envelope"
SIGNATURE_ENVELOPE_THRESHOLD_BYTES = 4096


class Ed25519Signer(Protocol):
    """The two operations signing needs: an environment seed or AWS KMS."""

    def public_key(self) -> Ed25519PublicKey: ...

    def sign(self, data: bytes) -> bytes: ...


def _decode_private_key(configured: str) -> Ed25519PrivateKey:
    """Decode strict base64 Ed25519 seed material without exposing it."""

    try:
        raw = base64.b64decode(configured, validate=True)
        return Ed25519PrivateKey.from_private_bytes(raw)
    except (binascii.Error, ValueError) as exc:
        raise SigningKeyError("invalid_trust_signing_private_key") from exc


def validate_signing_key_configuration(settings: Settings | None = None) -> str:
    """Validate configured signing material without touching durable state.

    Returns a non-secret state for startup logs and dependency health. The
    configured value must be strict base64 that decodes to the 32-byte seed
    accepted by ``Ed25519PrivateKey.from_private_bytes``.
    """

    settings = settings or get_settings()
    if settings.TRUST_SIGNING_BACKEND == "aws_kms":
        # Configuration only: no KMS call at validation time. The first
        # ensure_active_key() fetches the public key and fails boot if the key
        # is unreachable or not Ed25519.
        if not settings.TRUST_SIGNING_KMS_KEY_ID.strip():
            raise SigningKeyError("trust_signing_kms_key_required")
        if importlib.util.find_spec("boto3") is None:
            raise SigningKeyError("kms_boto3_unavailable")
        return "aws_kms"
    configured = settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
    if configured:
        _decode_private_key(configured)
        return "loaded"
    if settings.TRUST_MODE_ENABLED:
        raise SigningKeyError("trust_signing_private_key_required")
    return "ephemeral"


def canonical_json(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Serialize a payload into stable JSON before hashing or signing."""

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            if normalized == normalized.to_integral():
                return format(normalized, "f")
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def sha256_hex(payload: dict[str, Any] | str | bytes) -> str:
    if isinstance(payload, dict):
        data = canonical_json(payload).encode()
    elif isinstance(payload, str):
        data = payload.encode()
    else:
        data = payload
    return hashlib.sha256(data).hexdigest()


def split_signature(signature: str) -> tuple[str, str]:
    """Return ``(scheme, base64)`` for a stored signature string.

    Standard base64 has no ``:``, so an untagged signature is unambiguous.
    """
    scheme, separator, encoded = signature.partition(":")
    if not separator:
        return SIGNATURE_ALG, signature
    return scheme, encoded


def signature_envelope_bytes(kid: str, payload_bytes: bytes) -> bytes:
    """Canonical bytes of the fixed-shape envelope signed for a large payload."""
    envelope = {
        "alg": SIGNATURE_ENVELOPE_ALG,
        "kid": kid,
        "payload_sha256": hashlib.sha256(payload_bytes).hexdigest(),
    }
    return canonical_json(envelope).encode()


def signature_message(scheme: str, kid: str, payload_bytes: bytes) -> bytes | None:
    """The bytes a signature of ``scheme`` covers, or None if it cannot apply.

    None for an unknown scheme, and for an envelope over a payload small
    enough to sign directly, so neither can be substituted for the other.
    """
    if scheme == SIGNATURE_ALG:
        return payload_bytes
    if (
        scheme == SIGNATURE_ENVELOPE_ALG
        and len(payload_bytes) > SIGNATURE_ENVELOPE_THRESHOLD_BYTES
    ):
        return signature_envelope_bytes(kid, payload_bytes)
    return None


class SigningKeyService:
    """Ed25519 signing helper with DB-backed public key metadata."""

    def __init__(self) -> None:
        self._settings = get_settings()
        self._private_key: Ed25519Signer | None = None
        self._key_id = self._settings.TRUST_SIGNING_KEY_ID

    def _load_private_key(self) -> Ed25519Signer:
        if self._private_key:
            return self._private_key

        if self._settings.TRUST_SIGNING_BACKEND == "aws_kms":
            from .kms_signer import KmsEd25519Signer

            self._private_key = KmsEd25519Signer(
                self._settings.TRUST_SIGNING_KMS_KEY_ID,
                region=self._settings.TRUST_SIGNING_KMS_REGION or None,
            )
            return self._private_key

        configured = self._settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
        if configured:
            self._private_key = _decode_private_key(configured)
            return self._private_key

        if self._settings.TRUST_MODE_ENABLED:
            raise SigningKeyError("trust_signing_private_key_required")

        # Development/test fallback is deliberately process-ephemeral. It lets
        # local tests verify signatures without silently persisting a private key.
        ephemeral = Ed25519PrivateKey.generate()
        self._private_key = ephemeral
        # Content-address the ephemeral key's id so a restart (or a second
        # instance) publishes its distinct public key under its own key_id
        # instead of overwriting the durable metadata a previous ephemeral key
        # signed under. Old signatures keep verifying against their own stored
        # public key rather than being silently invalidated.
        raw_public = ephemeral.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        fingerprint = hashlib.sha256(raw_public).hexdigest()[:16]
        self._key_id = f"{self._settings.TRUST_SIGNING_KEY_ID}-ephemeral-{fingerprint}"
        return ephemeral

    def _public_key_b64(self) -> str:
        public_key = self._load_private_key().public_key()
        raw = public_key.public_bytes(Encoding.Raw, PublicFormat.Raw)
        return base64.b64encode(raw).decode()

    @staticmethod
    def _assert_public_key_mapping(
        key: SigningKeyModel,
        public_key_b64: str,
    ) -> None:
        """Reject attempts to bind existing key metadata to new key material."""

        if key.public_key_b64 != public_key_b64:
            raise SigningKeyError("signing_key_id_public_key_mismatch")

    @staticmethod
    def _assert_key_not_disabled(key: SigningKeyModel) -> None:
        """Keep explicit key revocation terminal for future signing."""

        if key.status == "disabled":
            raise SigningKeyError("signing_key_disabled")

    async def _off_loop(self, func: Any, *args: Any) -> Any:
        """Run a signer call off the event loop when it can block on network I/O.

        A local seed signs in microseconds; the KMS signer makes a synchronous
        boto3 call that would otherwise stall every coroutine on the worker
        (and any transaction held open around the signature).
        """
        if isinstance(self._load_private_key(), Ed25519PrivateKey):
            return func(*args)
        return await asyncio.to_thread(func, *args)

    async def ensure_active_key(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = await self._off_loop(self._public_key_b64)
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # Read-mostly fast path: when the active key already matches, do no
            # write. This keeps the common (per-signature) call free of write
            # contention and the first-time insert race below.
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)
                if key.status == "active" and key.retired_at is None:
                    return key
                key.status = "active"
                key.activated_at = utc_now()
                key.retired_at = None
                session.add(key)
            else:
                key = SigningKeyModel(
                    key_id=self._key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=utc_now(),
                )
                session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)
            return key

    async def get_active_key(self) -> SigningKeyModel:
        """Return the current active public metadata, creating it if needed."""

        return await self.ensure_active_key()

    async def list_public_keys(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.status != "disabled")
                )
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at or key.created_at,
            reverse=True,
        )
        return keys

    async def get_public_key(
        self,
        key_id: str,
        *,
        session: AsyncSession | None = None,
    ) -> SigningKeyModel | None:
        # Refresh caller-owned identity-map rows so disabling a key cannot
        # retain a cached active verdict inside a larger transaction.
        query = (
            select(SigningKeyModel)
            .where(cast(ColumnElement[bool], SigningKeyModel.key_id == key_id))
            .execution_options(populate_existing=True)
        )
        if session is not None:
            return (await session.execute(query)).scalar_one_or_none()
        factory = get_session_factory()
        async with factory() as owned_session:
            result = await owned_session.execute(query)
            return result.scalar_one_or_none()

    async def retire_key_metadata(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, key_id)
            if not key:
                raise SigningKeyError("signing_key_not_found")
            if key.status != "disabled":
                key.status = "retired"
                key.retired_at = utc_now()
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def rotate_active_key_metadata(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def sign_payload(self, payload: dict[str, Any]) -> tuple[str, str, str]:
        key = await self.ensure_active_key()
        return await self.sign_payload_with_key_id(payload, key.key_id)

    async def sign_canonical_payload(self, payload: dict[str, Any]) -> tuple[str, str]:
        """Sign a payload exactly as given, with the active key.

        Returns the base64 signature and the key id. Unlike sign_payload,
        no envelope fields (alg, kid, payload_hash) are injected: the
        signature covers the canonical JSON of the payload alone. That
        plain convention is what the evidence package's offline verifier
        checks for Tier-2 co-signed receipts, whose statements are small
        by construction, so the KMS envelope threshold guarded in
        sign_payload_with_key_id does not apply here.
        """
        key = await self.ensure_active_key()
        signer = self._load_private_key()
        message = canonical_json(payload).encode()
        signature = await self._off_loop(signer.sign, message)
        return base64.b64encode(signature).decode(), key.key_id

    async def validate_prepared_signing_key(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def sign_payload_with_key_id(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signer = self._load_private_key()
        message = canonical_json(signing_payload).encode()
        tag = ""
        if len(message) > SIGNATURE_ENVELOPE_THRESHOLD_BYTES:
            from .kms_signer import KmsEd25519Signer

            # Only KMS has a message cap; the local seed signs any size
            # directly, keeping the default path byte-for-byte unchanged.
            if isinstance(signer, KmsEd25519Signer):
                message = signature_envelope_bytes(key_id, message)
                tag = f"{SIGNATURE_ENVELOPE_ALG}:"
        signature = await self._off_loop(signer.sign, message)
        return tag + base64.b64encode(signature).decode(), key_id, payload_hash

    async def verify_payload(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            scheme, encoded = split_signature(signature)
            message = signature_message(
                scheme, key_id, canonical_json(payload).encode()
            )
            if message is None:
                return False
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            public_key.verify(base64.b64decode(encoded, validate=True), message)
            return True
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False


_signing_key_service: SigningKeyService | None = None


def get_signing_key_service() -> SigningKeyService:
    global _signing_key_service
    if _signing_key_service is None:
        _signing_key_service = SigningKeyService()
    return _signing_key_service
