"""Owner-identity digests for wallet-less agent-comms callers (SEL-829).

With a pepper configured, new owner identities must be the exact keyed
HMAC digest. Legacy ``sha256:`` stored identities must still match. Empty
pepper stays legacy in local/dev/test; production-like empty or weak
peppers fail closed.
"""

from __future__ import annotations

import hashlib
import hmac as hmac_stdlib
from types import SimpleNamespace

import pytest

from app.core.auth import AuthContext
from app.services import agent_comms as agent_comms_module
from app.services.agent_comms import (
    OwnerDigestPepperError,
    RegisteredAgent,
    caller_owns_agent,
    owner_identity,
)

PEPPER = "test-owner-digest-pepper-never-used-in-prod"
_OWNER_DIGEST_DOMAIN = "agent-comms.owner-identity.v1|"


def _legacy_owner_digest(raw_key: str) -> str:
    return "sha256:" + hashlib.sha256(raw_key.encode()).hexdigest()


def _expected_keyed_owner_digest(raw_key: str, pepper: str = PEPPER) -> str:
    mac = hmac_stdlib.new(
        pepper.encode(),
        (_OWNER_DIGEST_DOMAIN + raw_key).encode(),
        hashlib.sha256,
    )
    return "hmac-sha256:" + mac.hexdigest()


def _use_settings(
    monkeypatch: pytest.MonkeyPatch,
    *,
    pepper: str = PEPPER,
    environment: str = "local",
) -> None:
    """Drive owner digests through API_KEY_PEPPER + ENVIRONMENT."""
    settings = SimpleNamespace(API_KEY_PEPPER=pepper, ENVIRONMENT=environment)
    monkeypatch.setattr(
        agent_comms_module, "get_settings", lambda: settings, raising=False
    )


def _walletless_auth(raw_key: str) -> AuthContext:
    return AuthContext(source="env", raw_key=raw_key, wallet_id=None)


def test_peppered_owner_identity_is_exact_keyed_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a pepper, owner identity is the domain-separated HMAC digest."""
    _use_settings(monkeypatch)
    raw_key = "amw_dev_owner-digest-proof-key-0001"
    identity = owner_identity(_walletless_auth(raw_key))
    # Exact digest for PEPPER + domain prefix + raw_key (SEL-829 proof).
    assert (
        identity
        == "hmac-sha256:6968f9c395543d3e868654db706e650c3b074b04ae8107e74ff913f5047626c1"
    )
    assert identity == _expected_keyed_owner_digest(raw_key)
    assert identity != _legacy_owner_digest(raw_key)
    assert not identity.startswith("sha256:")


def test_legacy_sha256_owner_identity_still_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stored legacy sha256: owner_key still matches the same raw key."""
    _use_settings(monkeypatch)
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
    assert caller_owns_agent(agent, _walletless_auth("amw_dev_different-key")) is False


def test_empty_pepper_keeps_legacy_sha256_owner_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty pepper: owner identity stays the legacy sha256: form (dev/tests)."""
    _use_settings(monkeypatch, pepper="")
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
    _use_settings(monkeypatch)
    raw_key = "amw_dev_owner-digest-new-key-0004"
    identity = owner_identity(_walletless_auth(raw_key))
    assert (
        identity
        == "hmac-sha256:e26fec98c9f39d08dbc1a9db0ae39a6a0e1ade5d08551ac7716251a0c5a07e0e"
    )
    assert identity == _expected_keyed_owner_digest(raw_key)
    agent = RegisteredAgent(
        agent_id="agt-new-owner",
        name="new-owner",
        capabilities=[],
        webhook_url=None,
        api_key="sha256:" + ("0" * 64),
        owner_key=identity,
    )
    assert caller_owns_agent(agent, _walletless_auth(raw_key)) is True
    assert caller_owns_agent(agent, _walletless_auth("amw_dev_different-key")) is False


def test_production_empty_pepper_refuses_owner_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Production-like empty pepper must not mint a legacy sha256: identity."""
    _use_settings(monkeypatch, pepper="", environment="production")
    with pytest.raises(OwnerDigestPepperError, match="API_KEY_PEPPER is required"):
        owner_identity(_walletless_auth("amw_dev_owner-digest-prod-empty"))


def test_short_pepper_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """A non-empty pepper shorter than 32 bytes is rejected, not used."""
    _use_settings(monkeypatch, pepper="x")
    with pytest.raises(OwnerDigestPepperError, match="at least 32 bytes"):
        owner_identity(_walletless_auth("amw_dev_owner-digest-short-pepper"))


def test_whitespace_pepper_treated_as_unset_in_local(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whitespace-only pepper is unset: local keeps legacy sha256: digests."""
    _use_settings(monkeypatch, pepper="   \t\n  ", environment="local")
    raw_key = "amw_dev_owner-digest-whitespace-pepper"
    assert owner_identity(_walletless_auth(raw_key)) == _legacy_owner_digest(raw_key)


def test_whitespace_pepper_refused_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whitespace-only pepper is unset and fails closed in production-like."""
    _use_settings(monkeypatch, pepper="   ", environment="production")
    with pytest.raises(OwnerDigestPepperError, match="API_KEY_PEPPER is required"):
        owner_identity(_walletless_auth("amw_dev_owner-digest-prod-whitespace"))
