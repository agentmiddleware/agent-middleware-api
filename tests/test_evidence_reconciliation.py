"""Tests for Tier-1 provider-truth reconciliation (evidence roadmap Phase 0.3).

Grading is from the two systems of record only — gateway ledger entries in,
provider read-back records in, per-entry verdicts out. The adversarial cases
are the point: a provider that mis-reports amounts (the Token Budgets A7
shape), a gateway that claims a charge the provider never saw, and a
provider that cannot be read at all must each surface as data, never as a
silent match.
"""

from __future__ import annotations

import pytest

from app.evidence.reconciliation import (
    ChargeState,
    FakeProvider,
    GatewayLedgerEntry,
    ProviderChargeRecord,
    ProviderChargeStatus,
    Verdict,
    reconcile_entries,
    run_reconciliation,
)


def _gateway(
    key_hash: str,
    object_id: str | None,
    amount: str,
    *,
    provider: str = "stripe",
    charge_state: ChargeState = ChargeState.CHARGED,
) -> GatewayLedgerEntry:
    return GatewayLedgerEntry(
        request_key_hash=key_hash,
        tool="payments.charge",
        provider=provider,
        amount=amount,
        charge_state=charge_state,
        provider_object_id=object_id,
    )


def _provider_record(
    object_id: str,
    amount: str,
    *,
    provider: str = "stripe",
    status: ProviderChargeStatus = ProviderChargeStatus.CHARGED,
) -> ProviderChargeRecord:
    return ProviderChargeRecord(
        provider=provider,
        provider_object_id=object_id,
        amount=amount,
        status=status,
    )


def test_honest_books_all_matched():
    entries = [
        _gateway("rk-hash-1", "pi_1", "10.00"),
        _gateway("rk-hash-2", "pi_2", "2.50"),
    ]
    records = [
        _provider_record("pi_1", "10.00"),
        _provider_record("pi_2", "2.5"),  # same amount, other spelling
    ]
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [Verdict.MATCHED, Verdict.MATCHED]
    rollup = report.rollup()
    assert rollup["by_verdict"] == {"matched": 2}
    assert rollup["total_verdicts"] == 2


def test_provider_underreporting_by_2x_flags_every_entry():
    """Token Budgets A7 shape: the provider reports half the true amounts.

    Every affected entry must come back amount_mismatch; none may be
    silently matched, and the roll-up must show zero matches.
    """
    entries = [
        _gateway("rk-hash-1", "pi_1", "10.00"),
        _gateway("rk-hash-2", "pi_2", "4.00"),
        _gateway("rk-hash-3", "pi_3", "1.00"),
    ]
    provider = FakeProvider(
        "stripe",
        [
            _provider_record("pi_1", "10.00"),
            _provider_record("pi_2", "4.00"),
            _provider_record("pi_3", "1.00"),
        ],
        amount_scale="0.5",
    )
    report = run_reconciliation(entries, [provider])
    assert [v.verdict for v in report.verdicts] == [Verdict.AMOUNT_MISMATCH] * 3
    assert report.rollup()["by_verdict"] == {"amount_mismatch": 3}
    assert report.verdicts_for(Verdict.MATCHED) == []
    first = report.verdicts[0]
    assert first.gateway_amount == "10.00"
    assert first.provider_amount == "5.000"


def test_gateway_charge_provider_never_saw_is_missing_at_provider():
    entries = [_gateway("rk-hash-1", "pi_ghost", "10.00")]
    records = [_provider_record("pi_other", "10.00")]
    report = reconcile_entries(entries, records)
    verdicts = {(v.request_key_hash, v.verdict) for v in report.verdicts}
    assert ("rk-hash-1", Verdict.MISSING_AT_PROVIDER) in verdicts


def test_provider_charge_with_no_gateway_entry_is_missing_at_gateway():
    entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
    records = [
        _provider_record("pi_1", "10.00"),
        _provider_record("pi_orphan", "7.25"),
    ]
    report = reconcile_entries(entries, records)
    orphans = report.verdicts_for(Verdict.MISSING_AT_GATEWAY)
    assert len(orphans) == 1
    assert orphans[0].provider_object_id == "pi_orphan"
    assert orphans[0].request_key_hash is None
    assert report.rollup()["by_verdict"] == {"matched": 1, "missing_at_gateway": 1}


def test_duplicate_provider_record_is_missing_at_gateway():
    """A second provider record under one object id is what a duplicated
    charge looks like in provider books; it must not be consumed silently
    by the single matching gateway entry."""
    entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
    records = [_provider_record("pi_1", "10.00"), _provider_record("pi_1", "10.00")]
    report = reconcile_entries(entries, records)
    assert report.rollup()["by_verdict"] == {"matched": 1, "missing_at_gateway": 1}


def test_unavailable_provider_yields_provider_unknown_not_exception():
    entries = [
        _gateway("rk-hash-1", "pi_1", "10.00"),
        _gateway("rk-hash-2", "ch_1", "3.00", provider="paypal"),
    ]
    down = FakeProvider("stripe", available=False)
    up = FakeProvider("paypal", [_provider_record("ch_1", "3.00", provider="paypal")])
    report = run_reconciliation(entries, [down, up])
    by_key = {v.request_key_hash: v.verdict for v in report.verdicts}
    assert by_key == {
        "rk-hash-1": Verdict.PROVIDER_UNKNOWN,
        "rk-hash-2": Verdict.MATCHED,
    }
    assert report.providers_unavailable == ("stripe",)
    assert report.rollup()["providers_unavailable"] == ["stripe"]


def test_entry_without_provider_object_id_is_provider_unknown():
    entries = [_gateway("rk-hash-1", None, "10.00")]
    records = [_provider_record("pi_1", "10.00")]
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [
        Verdict.PROVIDER_UNKNOWN,
        Verdict.MISSING_AT_GATEWAY,
    ]


def test_provider_record_not_a_committed_charge_is_missing_at_provider():
    entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
    records = [_provider_record("pi_1", "10.00", status=ProviderChargeStatus.FAILED)]
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [Verdict.MISSING_AT_PROVIDER]
    assert "failed" in report.verdicts[0].detail


def test_empty_readback_grades_missing_at_provider_not_unknown():
    """A provider that successfully returns an EMPTY ledger has been read:
    a gateway charge against it is missing_at_provider, not
    provider_unknown. Only a provider that supplied no read-back at all —
    or one whose read-back failed — is unknown."""
    entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
    provider = FakeProvider("stripe", [])
    report = run_reconciliation(entries, [provider])
    assert [v.verdict for v in report.verdicts] == [Verdict.MISSING_AT_PROVIDER]
    assert report.providers_unavailable == ()


def test_non_finite_amounts_are_rejected_at_construction():
    """Decimal accepts "Infinity"/"NaN" spellings, but neither is a charge
    amount: two "Infinity" records would grade matched, and money must
    never be non-finite. Construction must reject them with ValueError."""
    with pytest.raises(ValueError, match="finite"):
        _gateway("rk-hash-1", "pi_1", "Infinity")
    with pytest.raises(ValueError, match="finite"):
        _provider_record("pi_1", "Infinity")
    with pytest.raises(ValueError, match="finite"):
        _provider_record("pi_1", "NaN")


def test_signaling_nan_amount_is_rejected_at_construction():
    """A signaling NaN parses via Decimal but raises InvalidOperation on
    comparison — mid-run, after verdicts have started. It must be rejected
    at construction like every other non-finite amount."""
    with pytest.raises(ValueError, match="finite"):
        _gateway("rk-hash-1", "pi_1", "sNaN")
    with pytest.raises(ValueError, match="finite"):
        _provider_record("pi_1", "sNaN")


def test_non_charge_gateway_entries_are_skipped_not_matched():
    entries = [
        _gateway("rk-hash-1", "pi_1", "10.00"),
        _gateway(
            "rk-hash-2",
            None,
            "10.00",
            charge_state=ChargeState.NOT_CHARGED,
        ),
    ]
    records = [_provider_record("pi_1", "10.00")]
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [Verdict.MATCHED]
    assert report.non_charge_entries_skipped == 1
    assert report.rollup()["non_charge_entries_skipped"] == 1


def test_amount_scaling_is_exact_beyond_default_decimal_precision():
    """Scaling must not round: the default Decimal context has 28
    significant digits, so a 29-digit provider amount scaled by "1" used
    to round to the gateway amount and grade matched although the books
    differ."""
    entries = [_gateway("rk-hash-1", "pi_1", "1")]
    provider = FakeProvider(
        "stripe",
        [_provider_record("pi_1", "1.0000000000000000000000000001")],
        amount_scale="1",
    )
    report = run_reconciliation(entries, [provider])
    assert [v.verdict for v in report.verdicts] == [Verdict.AMOUNT_MISMATCH]
    assert report.verdicts[0].provider_amount == "1.0000000000000000000000000001"


@pytest.mark.parametrize("object_id", ["", "   "])
def test_blank_provider_object_id_is_provider_unknown(object_id):
    """A blank object id joins nothing: like a missing id it must fail
    closed to provider_unknown, never join to a provider record that
    happens to carry the same blank id and grade matched. The committed
    blank-id provider record is left unmatched, so it also surfaces as
    missing_at_gateway."""
    entries = [_gateway("rk-hash-1", object_id, "10.00")]
    records = [_provider_record(object_id, "10.00")]
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [
        Verdict.PROVIDER_UNKNOWN,
        Verdict.MISSING_AT_GATEWAY,
    ]


def test_second_gateway_entry_under_one_object_id_detail():
    """When the provider's single record is consumed by the first of two
    gateway entries under one object id, the second is
    missing_at_provider — but its detail must not claim the provider
    books contain no record with that id; one existed and was already
    paired."""
    entries = [
        _gateway("rk-hash-1", "pi_1", "10.00"),
        _gateway("rk-hash-2", "pi_1", "10.00"),
    ]
    records = [_provider_record("pi_1", "10.00")]
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [
        Verdict.MATCHED,
        Verdict.MISSING_AT_PROVIDER,
    ]
    assert "no unpaired provider record remains" in report.verdicts[1].detail


def test_equal_amount_pairs_allocate_before_order_matters():
    """Within one join key, committed equal-amount pairs are allocated
    first: gateway [10, 20] against provider [20, 10] is two matches,
    not two amount mismatches manufactured by consumption order."""
    entries = [_gateway("rk-hash-1", "pi_1", "10"), _gateway("rk-hash-2", "pi_1", "20")]
    records = [_provider_record("pi_1", "20"), _provider_record("pi_1", "10")]
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [Verdict.MATCHED, Verdict.MATCHED]


def test_pending_record_does_not_shadow_committed_record():
    """A PENDING record ahead of the committed record under one object id
    must not shadow it: the gateway entry pairs with the committed charge
    and matches. The leftover PENDING record is not a committed charge,
    so per the orphan rule it earns no missing_at_gateway verdict."""
    entries = [_gateway("rk-hash-1", "pi_1", "10.00")]
    records = [
        _provider_record("pi_1", "10.00", status=ProviderChargeStatus.PENDING),
        _provider_record("pi_1", "10.00"),
    ]
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [Verdict.MATCHED]


def test_exact_pair_wins_over_earlier_unmatched_entry():
    """Allocation-first also means an exact pair is not stolen by an
    earlier entry under the same key: gateway [10, 20] against a single
    provider record of 20 matches the 20 entry and leaves the 10 entry
    missing_at_provider, rather than amount_mismatch + missing."""
    entries = [_gateway("rk-hash-1", "pi_1", "10"), _gateway("rk-hash-2", "pi_1", "20")]
    records = [_provider_record("pi_1", "20")]
    report = reconcile_entries(entries, records)
    assert [v.verdict for v in report.verdicts] == [
        Verdict.MISSING_AT_PROVIDER,
        Verdict.MATCHED,
    ]
