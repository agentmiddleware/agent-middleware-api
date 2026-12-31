"""
Hardening tests for the inbound Stripe webhook surface.

Covers the defects fixed by the shared verification helper
(app/services/stripe_webhook_verification.py):

- a bad/stale signature on the Identity endpoint must be a 400 rejection,
  not an unhandled 500 (stripe.SignatureVerificationError is not a
  ValueError subclass, and the KYC path previously caught only ValueError);
- verification fails closed when no webhook secret is configured;
- Identity events delivered to the main payments endpoint are dispatched
  to the KYC service instead of being silently acked unprocessed;
- duplicate KYC "verified" deliveries do not re-notify or churn state;
- payment_intent.payment_failed handling tolerates sparse event objects
  (missing metadata, null last_payment_error) without raising.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import stripe
from pydantic import SecretStr
from httpx import AsyncClient, ASGITransport

import app.services.kyc_service as kyc_module
import app.services.stripe_integration as stripe_module
from app.main import app
from app.services.stripe_integration import StripeIntegration
from app.services.stripe_webhook_verification import (
    StripeWebhookVerificationError,
    verify_stripe_webhook_event,
)

CONSTRUCT_EVENT = (
    "app.services.stripe_webhook_verification.stripe.Webhook.construct_event"
)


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
            "sponsor_name": "Webhook Hardening Sponsor",
            "email": "webhook-hardening@test.com",
            "initial_credits": 10000.0,
            "require_kyc": True,
        },
        headers=api_headers,
    )
    assert resp.status_code == 201
    return resp.json()


async def _create_kyc_session(client, api_headers, wallet_id, session_id="vs_hook_1"):
    mock_session = MagicMock()
    mock_session.id = session_id
    mock_session.url = "https://verify.stripe.com/test_session"
    with patch(
        "app.services.kyc_service.stripe.identity.VerificationSession.create",
        return_value=mock_session,
    ):
        resp = await client.post(
            "/v1/kyc/sessions",
            json={
                "wallet_id": wallet_id,
                "return_url": "https://example.com/callback",
            },
            headers=api_headers,
        )
    assert resp.status_code == 201
    return resp.json()


def _verified_event(session_id="vs_hook_1"):
    return {
        "id": "evt_identity_verified_1",
        "type": "identity.verification_session.verified",
        "data": {"object": {"id": session_id}},
    }


class TestIdentitySignatureRejection:
    """Invalid signatures on /v1/webhooks/stripe/identity are 400s."""

    @pytest.mark.anyio
    async def test_invalid_signature_returns_400(self, client):
        with patch(
            CONSTRUCT_EVENT,
            side_effect=stripe.SignatureVerificationError(
                "Invalid signature", "bad_sig"
            ),
        ):
            resp = await client.post(
                "/v1/webhooks/stripe/identity",
                content=b"payload",
                headers={"stripe-signature": "bad_sig"},
            )
        assert resp.status_code == 400

    @pytest.mark.anyio
    async def test_stale_timestamp_returns_400(self, client):
        """A replayed event outside the SDK tolerance window is rejected."""
        with patch(
            CONSTRUCT_EVENT,
            side_effect=stripe.SignatureVerificationError(
                "Timestamp outside the tolerance zone", "old_sig"
            ),
        ):
            resp = await client.post(
                "/v1/webhooks/stripe/identity",
                content=b"payload",
                headers={"stripe-signature": "old_sig"},
            )
        assert resp.status_code == 400

    @pytest.mark.anyio
    async def test_malformed_payload_returns_400(self, client):
        with patch(
            CONSTRUCT_EVENT,
            side_effect=ValueError("Unable to extract timestamp and signatures"),
        ):
            resp = await client.post(
                "/v1/webhooks/stripe/identity",
                content=b"not-json",
                headers={"stripe-signature": "t=1,v1=abc"},
            )
        assert resp.status_code == 400

    @pytest.mark.anyio
    async def test_missing_signature_returns_400(self, client):
        resp = await client.post(
            "/v1/webhooks/stripe/identity",
            content=b"payload",
        )
        assert resp.status_code == 400


class TestPaymentsSignatureRejection:
    """The payments endpoint keeps its existing 400 behavior via the helper."""

    @pytest.mark.anyio
    async def test_invalid_signature_returns_400(self, client):
        with patch(
            CONSTRUCT_EVENT,
            side_effect=stripe.SignatureVerificationError(
                "Invalid signature", "bad_sig"
            ),
        ):
            resp = await client.post(
                "/v1/webhooks/stripe",
                content=b"payload",
                headers={"stripe-signature": "bad_sig"},
            )
        assert resp.status_code == 400


class TestFailClosedWithoutSecret:
    """No configured webhook secret means nothing can be verified."""

    def test_helper_rejects_empty_secret_without_calling_stripe(self):
        with patch(CONSTRUCT_EVENT) as mock_construct:
            with pytest.raises(StripeWebhookVerificationError):
                verify_stripe_webhook_event(b"payload", "sig", "", endpoint="stripe")
        mock_construct.assert_not_called()

    @pytest.mark.anyio
    async def test_identity_endpoint_fails_closed(self, client, monkeypatch):
        monkeypatch.setattr(kyc_module.settings, "STRIPE_WEBHOOK_SECRET", SecretStr(""))
        monkeypatch.setattr(
            kyc_module.settings, "STRIPE_IDENTITY_WEBHOOK_SECRET", SecretStr("")
        )
        with patch(CONSTRUCT_EVENT) as mock_construct:
            resp = await client.post(
                "/v1/webhooks/stripe/identity",
                content=b"payload",
                headers={"stripe-signature": "t=1,v1=abc"},
            )
        assert resp.status_code == 400
        mock_construct.assert_not_called()

    @pytest.mark.anyio
    async def test_payments_endpoint_fails_closed(self, client, monkeypatch):
        monkeypatch.setattr(
            stripe_module.settings, "STRIPE_WEBHOOK_SECRET", SecretStr("")
        )
        with patch(CONSTRUCT_EVENT) as mock_construct:
            resp = await client.post(
                "/v1/webhooks/stripe",
                content=b"payload",
                headers={"stripe-signature": "t=1,v1=abc"},
            )
        assert resp.status_code == 400
        mock_construct.assert_not_called()


class TestPaymentFailedSparseEvents:
    """payment_failed is log-and-notify only; sparse objects must not raise."""

    @pytest.mark.anyio
    async def test_missing_metadata_does_not_raise(self):
        integration = StripeIntegration.__new__(StripeIntegration)
        await integration._handle_payment_failed({"id": "pi_sparse"})

    @pytest.mark.anyio
    async def test_null_last_payment_error_does_not_raise(self):
        integration = StripeIntegration.__new__(StripeIntegration)
        await integration._handle_payment_failed(
            {"id": "pi_sparse", "metadata": {}, "last_payment_error": None}
        )

    @pytest.mark.anyio
    async def test_alert_sent_when_wallet_known(self):
        integration = StripeIntegration.__new__(StripeIntegration)
        notifications = MagicMock()
        notifications.send_payment_failed_alert = AsyncMock()
        with patch(
            "app.services.notifications.get_notification_service",
            return_value=notifications,
        ):
            await integration._handle_payment_failed(
                {
                    "id": "pi_failed_1",
                    "metadata": {"wallet_id": "wallet_1"},
                    "last_payment_error": {"message": "Card declined"},
                }
            )
        notifications.send_payment_failed_alert.assert_awaited_once_with(
            wallet_id="wallet_1",
            error_message="Card declined",
            payment_intent_id="pi_failed_1",
        )


class TestIdentityEventsOnPaymentsEndpoint:
    """Identity events subscribed on the main endpoint must reach KYC."""

    @pytest.mark.anyio
    async def test_verified_event_via_payments_endpoint_approves_kyc(
        self, client, api_headers, sponsor_wallet
    ):
        wallet_id = sponsor_wallet["wallet_id"]
        await _create_kyc_session(
            client, api_headers, wallet_id, session_id="vs_hook_payments"
        )

        notifications = MagicMock()
        notifications.send_kyc_approved_alert = AsyncMock()
        with (
            patch(CONSTRUCT_EVENT, return_value=_verified_event("vs_hook_payments")),
            patch(
                "app.services.notifications.get_notification_service",
                return_value=notifications,
            ),
        ):
            resp = await client.post(
                "/v1/webhooks/stripe",
                content=b"payload",
                headers={"stripe-signature": "valid_sig"},
            )
        assert resp.status_code == 200

        status_resp = await client.get(
            f"/v1/kyc/status/{wallet_id}", headers=api_headers
        )
        assert status_resp.status_code == 200
        assert status_resp.json()["kyc_status"] == "verified"


class TestKycDuplicateDelivery:
    """Duplicate verified deliveries ack 200 but notify only once."""

    @pytest.mark.anyio
    async def test_duplicate_verified_event_notifies_once(
        self, client, api_headers, sponsor_wallet
    ):
        wallet_id = sponsor_wallet["wallet_id"]
        await _create_kyc_session(
            client, api_headers, wallet_id, session_id="vs_hook_dup"
        )

        notifications = MagicMock()
        notifications.send_kyc_approved_alert = AsyncMock()
        with (
            patch(CONSTRUCT_EVENT, return_value=_verified_event("vs_hook_dup")),
            patch(
                "app.services.notifications.get_notification_service",
                return_value=notifications,
            ),
        ):
            for _ in range(2):
                resp = await client.post(
                    "/v1/webhooks/stripe/identity",
                    content=b"payload",
                    headers={"stripe-signature": "valid_sig"},
                )
                assert resp.status_code == 200

        notifications.send_kyc_approved_alert.assert_awaited_once_with(
            wallet_id=wallet_id
        )

        status_resp = await client.get(
            f"/v1/kyc/status/{wallet_id}", headers=api_headers
        )
        assert status_resp.json()["kyc_status"] == "verified"
