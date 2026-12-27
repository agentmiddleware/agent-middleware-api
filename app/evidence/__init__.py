"""Evidence-roadmap package: measurement and receipt-attestation prototypes.

This package holds modules only. The Tier-2 prototype is wired into the
governed upstream dispatch path by the service layer
(``app/services/tier2_cosigned.py``), behind a default-off flag; the
decision log remains unwired instrumentation for the Phase 1 permits
study. See ``docs/research/evidence-roadmap-2026-12-14.md``.
"""

from app.evidence.cosigned_receipts import (
    CLAIM_BOUNDARY_NOTE,
    CoSignedReceipt,
    EffectStatus,
    GatewayDecisionStatement,
    ReceiverOutcomeStatement,
    VerificationReport,
    build_cosigned_receipt,
    generate_signing_key,
    public_key_b64,
    verify_cosigned_receipt,
)
from app.evidence.decision_log import (
    ChargeState,
    Decision,
    InMemoryDecisionLog,
    JsonlDecisionLog,
    PermitDecisionRecord,
    RetryDirective,
    rollup_decisions,
)

__all__ = [
    "CLAIM_BOUNDARY_NOTE",
    "ChargeState",
    "CoSignedReceipt",
    "Decision",
    "EffectStatus",
    "GatewayDecisionStatement",
    "InMemoryDecisionLog",
    "JsonlDecisionLog",
    "PermitDecisionRecord",
    "ReceiverOutcomeStatement",
    "RetryDirective",
    "VerificationReport",
    "build_cosigned_receipt",
    "generate_signing_key",
    "public_key_b64",
    "rollup_decisions",
    "verify_cosigned_receipt",
]
