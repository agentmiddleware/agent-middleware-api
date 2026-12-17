from __future__ import annotations

from datetime import datetime

import pytest
from httpx import ASGITransport, AsyncClient

from app.db.database import get_session_factory
from app.db.models import PermitModel
from app.main import app
from tests.test_trust_helpers import BOOTSTRAP_HEADERS, provision_agent_wallet


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "expires_at",
    [
        "2099-01-01T00:15:30.123456",
        "2099-01-01T00:15:30.123456Z",
        "2098-12-31T19:15:30.123456-05:00",
        "2099-01-01T05:45:30.123456+05:30",
    ],
    ids=["naive", "utc", "negative-offset", "positive-offset"],
)
async def test_permit_expiry_normalized_before_signing_and_verification(
    clean_database, enforce_naive_utc_datetime_columns, expires_at
):
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as client:
        wallet = await provision_agent_wallet(client)
        issued = await client.post(
            "/v1/permits",
            headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": "timezone-permit"},
            json={
                "issuer_wallet_id": wallet["agent_wallet_id"],
                "subject_wallet_id": wallet["agent_wallet_id"],
                "subject_key_id": wallet["key_id"],
                "allowed_tools": ["timezone-tool"],
                "max_credits": 10,
                "expires_at": expires_at,
            },
        )
        assert issued.status_code == 201, issued.text
        permit = issued.json()
        assert permit["expires_at"] == "2099-01-01T00:15:30.123456"

        async with get_session_factory()() as session:
            stored = await session.get(PermitModel, permit["permit_id"])
            assert stored is not None
            assert stored.expires_at == datetime(2099, 1, 1, 0, 15, 30, 123456)
            assert stored.expires_at.tzinfo is None

        verified = await client.post(
            "/v1/permits/verify",
            headers=wallet["agent_headers"],
            json={
                "permit_id": permit["permit_id"],
                "wallet_id": wallet["agent_wallet_id"],
                "tool": "timezone-tool",
                "estimated_credits": 1,
            },
        )
        assert verified.status_code == 200, verified.text
        assert verified.json()["valid"] is True
        assert verified.json()["permit"]["expires_at"] == permit["expires_at"]
