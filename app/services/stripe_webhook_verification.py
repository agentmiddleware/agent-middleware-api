"""
Shared Stripe webhook signature verification.

Both inbound Stripe webhook surfaces (payments and Identity/KYC) verify
through this one helper so their behavior cannot drift apart again:

- the raw payload bytes are passed to ``stripe.Webhook.construct_event``
  unmodified (any re-serialization would break the HMAC);
- verification fails closed when no webhook secret is configured — an
  empty secret would let anyone compute a "valid" HMAC with an empty key;
- both failure modes Stripe can raise (``ValueError`` for a malformed
  payload/header and ``stripe.SignatureVerificationError`` for a bad or
  stale signature — the latter is NOT a ``ValueError`` subclass) are
  normalized into :class:`StripeWebhookVerificationError`, which callers
  map to a 400 rejection. Timestamp tolerance / replay protection is
  inherited from the SDK's ``construct_event`` default (300 seconds).

Rejection logs carry only the endpoint label and the failure class —
never the payload, the signature header, or the secret.
"""

import logging
from typing import Any

import stripe

logger = logging.getLogger(__name__)


class StripeWebhookVerificationError(Exception):
    """A webhook payload failed signature verification or cannot be verified."""


def verify_stripe_webhook_event(
    payload: bytes,
    sig_header: str,
    secret: str,
    *,
    endpoint: str,
) -> Any:
    """
    Verify a Stripe webhook payload and return the constructed event.

    Args:
        payload: Raw request body bytes, exactly as received.
        sig_header: Value of the ``Stripe-Signature`` header.
        secret: The signing secret for THIS endpoint (payments and
            Identity endpoints have separate secrets when registered
            separately in Stripe; callers pass the right one).
        endpoint: Short label for structured rejection logs
            (e.g. ``"stripe"``, ``"stripe/identity"``).

    Raises:
        StripeWebhookVerificationError: If the secret is not configured,
            the payload is malformed, or the signature does not verify
            (including a timestamp outside the SDK tolerance window).
    """
    if not secret:
        logger.error(
            "stripe_webhook_rejected endpoint=%s reason=secret_not_configured",
            endpoint,
        )
        raise StripeWebhookVerificationError("webhook_secret_not_configured")

    try:
        return stripe.Webhook.construct_event(payload, sig_header, secret)
    except (ValueError, stripe.SignatureVerificationError) as exc:
        logger.warning(
            "stripe_webhook_rejected endpoint=%s reason=%s",
            endpoint,
            type(exc).__name__,
        )
        raise StripeWebhookVerificationError("invalid_stripe_signature") from exc
