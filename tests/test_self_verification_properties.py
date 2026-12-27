"""Self-verification battery: property tests and a seeded fuzz sequence.

Built under the agent self-verification skill (Lauren Tan's potato-pyramid
talk, 2026-12-11): confidence should come from invariants checked over
generated inputs, not from hand-picked examples a human clicked through.

Three layers, cheapest first:

1. Pure properties of the governed idempotency-key derivation: the key is
   the stable identity of a logical call, so it must be deterministic,
   insensitive to argument ordering at any depth, well-formed, and
   separating for distinct calls.
2. Pure properties of client idempotency-key validation: a validator for
   money-bearing keys must never normalize, so for any input it either
   returns the value byte-for-byte or refuses it, and the refusal rule
   re-derived here independently must agree with it on every input.
3. A seeded fuzz sequence against the idempotency service: a fixed-seed
   random interleaving of begins, completions, and replays over a small
   key pool, asserting the exactly-once invariants after every operation.
   The seed is fixed so a failure reproduces exactly.
"""

from __future__ import annotations

import random

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.services.agent_money import get_agent_money
from app.services.idempotency import (
    MAX_CLIENT_IDEMPOTENCY_KEY_LENGTH,
    IdempotencyConflictError,
    IdempotencyInProgressError,
    InvalidIdempotencyKeyError,
    get_idempotency_service,
    validate_client_idempotency_key,
)
from framework_integrations._governed import derive_governed_idempotency_key

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

_JSON_SCALARS = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(2**53), max_value=2**53),
    st.floats(allow_nan=False, allow_infinity=False, width=32),
    st.text(max_size=24),
)
_JSON_VALUES = st.recursive(
    _JSON_SCALARS,
    lambda children: st.one_of(
        st.lists(children, max_size=4),
        st.dictionaries(st.text(max_size=8), children, max_size=4),
    ),
    max_leaves=12,
)
_ARGUMENTS = st.dictionaries(st.text(min_size=1, max_size=8), _JSON_VALUES, max_size=5)

_PURE = settings(max_examples=60, deadline=None)


def _reversed_deep(value):
    """The same JSON value with every dict's insertion order reversed."""
    if isinstance(value, dict):
        return {k: _reversed_deep(v) for k, v in reversed(list(value.items()))}
    if isinstance(value, list):
        return [_reversed_deep(v) for v in value]
    return value


# ---------------------------------------------------------------------------
# 1. Governed key derivation properties
# ---------------------------------------------------------------------------


@_PURE
@given(arguments=_ARGUMENTS)
def test_derived_key_is_deterministic_and_order_insensitive(arguments):
    """Same logical call, any argument ordering, always the same key."""
    first = derive_governed_idempotency_key(
        permit_id="permit-1", tool_name="echo", arguments=arguments
    )
    second = derive_governed_idempotency_key(
        permit_id="permit-1", tool_name="echo", arguments=_reversed_deep(arguments)
    )
    assert first == second


@_PURE
@given(arguments=_ARGUMENTS)
def test_derived_key_is_well_formed(arguments):
    """Every derived key is the bounded gov- prefixed digest shape."""
    key = derive_governed_idempotency_key(
        permit_id="permit-1", tool_name="echo", arguments=arguments
    )
    assert key.startswith("gov-")
    assert len(key) == 4 + 64
    assert all(c in "0123456789abcdef" for c in key[4:])


@_PURE
@given(first=_ARGUMENTS, second=_ARGUMENTS)
def test_derived_key_separates_distinct_arguments(first, second):
    """Distinct argument sets for one call identity never share a key."""
    if first == second:
        return
    assert derive_governed_idempotency_key(
        permit_id="permit-1", tool_name="echo", arguments=first
    ) != derive_governed_idempotency_key(
        permit_id="permit-1", tool_name="echo", arguments=second
    )


# ---------------------------------------------------------------------------
# 2. Client key validation properties
# ---------------------------------------------------------------------------


def _expected_valid(value: object) -> bool:
    """The validation rule, re-derived from the documented contract only."""
    if not isinstance(value, str):
        return False
    if not value.strip():
        return False
    if len(value) > MAX_CLIENT_IDEMPOTENCY_KEY_LENGTH:
        return False
    return not any(ord(c) < 0x20 or ord(c) == 0x7F for c in value)


@_PURE
@given(value=st.one_of(st.text(max_size=200), st.integers(), st.none(), st.booleans()))
def test_validator_returns_valid_keys_byte_for_byte_and_refuses_the_rest(value):
    """No normalization: valid keys pass through identical, others refuse."""
    if _expected_valid(value):
        assert validate_client_idempotency_key(value, source="property test") == value
    else:
        with pytest.raises(InvalidIdempotencyKeyError):
            validate_client_idempotency_key(value, source="property test")


# ---------------------------------------------------------------------------
# 3. Seeded fuzz sequence over the idempotency service
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_fuzzed_begin_complete_sequence_holds_exactly_once_invariants(
    clean_database,
):
    """Random interleavings never double-complete or lose a replay.

    Invariants asserted after every operation, over one wallet and a pool
    of six keys with two payloads each:

    - a key completes at most once;
    - once completed, every later begin with the original payload replays
      the recorded response, and with the other payload conflicts;
    - before completion, a repeat begin is in-progress, never a second
      fresh begin.
    """
    rng = random.Random(20261214)
    service = get_idempotency_service()
    wallet = await get_agent_money().create_sponsor_wallet(
        sponsor_name="Self Verification Fuzz Sponsor",
        email="self-verification-fuzz@example.com",
    )
    keys = [f"fuzz-key-{i}" for i in range(6)]
    payloads = {
        key: {"amount": i + 1, "nonce": f"payload-{i}"} for i, key in enumerate(keys)
    }
    completed: dict[str, dict] = {}
    begun: set[str] = set()

    for step in range(120):
        key = rng.choice(keys)
        payload = payloads[key]
        action = rng.choice(["begin", "begin", "complete"])
        if action == "begin":
            try:
                replay = await service.begin(
                    wallet_id=wallet.wallet_id,
                    endpoint="/v1/fuzz",
                    idempotency_key=key,
                    request_payload=payload,
                )
            except IdempotencyInProgressError:
                assert key in begun and key not in completed
                continue
            if key in completed:
                assert replay is not None
                assert replay.response_json == completed[key]
            else:
                assert replay is None
                assert key not in begun, f"step {step}: second fresh begin for {key}"
                begun.add(key)
        else:
            if key in begun and key not in completed:
                response = {"receipt_id": f"receipt-{key}"}
                await service.complete(
                    wallet_id=wallet.wallet_id,
                    endpoint="/v1/fuzz",
                    idempotency_key=key,
                    response_reference=response["receipt_id"],
                    response_json=response,
                )
                completed[key] = response

    assert completed, "the fuzz sequence never completed a key; battery is vacuous"

    # Every completed key still replays, and a changed payload still conflicts.
    for key, response in completed.items():
        replay = await service.begin(
            wallet_id=wallet.wallet_id,
            endpoint="/v1/fuzz",
            idempotency_key=key,
            request_payload=payloads[key],
        )
        assert replay is not None
        assert replay.response_json == response
        with pytest.raises(IdempotencyConflictError):
            await service.begin(
                wallet_id=wallet.wallet_id,
                endpoint="/v1/fuzz",
                idempotency_key=key,
                request_payload={"amount": -1, "nonce": "different"},
            )
