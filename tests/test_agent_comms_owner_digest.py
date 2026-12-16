"""Owner-identity digests for wallet-less agent-comms callers (SEL-829).

With a pepper configured, new owner identities must be keyed (not plain
sha256 of the raw key). Legacy ``sha256:`` stored identities must still
match. With an empty pepper, behavior stays the legacy plain digest.
"""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest

from app.core.auth import AuthContext
from app.services import agent_comms as agent_comms_module
from app.services.agent_comms import (
    RegisteredAgent,
    caller_owns_agent,
    owner_identity,
)

PEPPER = "test-owner-digest-pepper-never-used-in-prod"


def _legacy_owner_digest(raw_key: str) -> str:
    return "sha256:" + hashlib.sha256(raw_key.encode()).hexdigest()


def _use_pepper(monkeypatch: pytest.MonkeyPatch, pepper: str = PEPPER) -> None:
    """Drive owner digests through the shared API_KEY_PEPPER setting."""
    settings = SimpleNamespace(API_KEY_PEPPER=pepper)
    monkeypatch.setattr(agent_comms_module, "get_settings", lambda: settings, raising=False)


def _walletless_auth(raw_key: str) -> AuthContext:
    return AuthContext(source="env", raw_key=raw_key, wallet_id=None)


def test_peppered_owner_identity_is_not_plain_sha256(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a pepper, owner identity must not equal the legacy sha256: digest."""
    _use_pepper(monkeypatch)
    raw_key = "amw_dev_owner-digest-proof-key-0001"
    identity = owner_identity(_walletless_auth(raw_key))
    assert identity != _legacy_owner_digest(raw_key)
    assert not identity.startswith("sha256:")


def test_legacy_sha256_owner_identity_still_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stored legacy sha256: owner_key still matches the same raw key."""
    _use_pepper(monkeypatch)
    raw_key = "amw_dev_owner-digest-legacy-key-0002"
    agent = RegisteredAgent(
        agent_id="agt-legacy-owner",
        name="legacy-owner",
        capabilities=[],
        webhook_url=None,
        api_key="sha256:" + ("0" * 64),
        owner_key=_legacy_owner_digest(raw_key),
    )
    assert caller_owns_agent(agent, _walletless_auth(raw_key)) is True
    assert (
        caller_owns_agent(agent, _walletless_auth("amw_dev_different-key")) is False
    )


def test_empty_pepper_keeps_legacy_sha256_owner_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty pepper: owner identity stays the legacy sha256: form (dev/tests)."""
    _use_pepper(monkeypatch, pepper="")
    raw_key = "amw_dev_owner-digest-empty-pepper-0003"
    identity = owner_identity(_walletless_auth(raw_key))
    assert identity == _legacy_owner_digest(raw_key)
    agent = RegisteredAgent(
        agent_id="agt-empty-pepper",
        name="empty-pepper",
        capabilities=[],
        webhook_url=None,
        api_key="sha256:" + ("0" * 64),
        owner_key=identity,
    )
    assert caller_owns_agent(agent, _walletless_auth(raw_key)) is True


def test_peppered_owner_identity_matches_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Newly written keyed owner identities verify under the same pepper."""
    _use_pepper(monkeypatch)
    raw_key = "amw_dev_owner-digest-new-key-0004"
    identity = owner_identity(_walletless_auth(raw_key))
    assert identity != _legacy_owner_digest(raw_key)
    agent = RegisteredAgent(
        agent_id="agt-new-owner",
        name="new-owner",
        capabilities=[],
        webhook_url=None,
        api_key="sha256:" + ("0" * 64),
        owner_key=identity,
    )
    assert caller_owns_agent(agent, _walletless_auth(raw_key)) is True
    assert (
        caller_owns_agent(agent, _walletless_auth("amw_dev_different-key")) is False
    )
