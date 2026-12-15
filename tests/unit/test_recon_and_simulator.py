from payledger.recon.service import ExpectedPayment, ReconStatus, SettlementRow, reconcile
from simulator.chaos import ChaosConfig, build_deliveries
from simulator.scenario import generate


def row(pid: str, gross=10_000, fee=200, refunded=0, net=None, utr="UTR1") -> SettlementRow:
    return SettlementRow(pid, gross, fee, refunded, gross - fee - refunded if net is None else net, utr)


def test_reconcile_classifies_every_case():
    ours = [
        ExpectedPayment("ok", 10_000, 200, 0),
        ExpectedPayment("fee_diff", 10_000, 200, 0),
        ExpectedPayment("not_paid", 10_000, 200, 0),
    ]
    theirs = [row("ok"), row("fee_diff", fee=300), row("ghost"), row("ok")]
    summary = reconcile(ours, theirs).summary()
    assert summary == {
        ReconStatus.MATCHED: 1,
        ReconStatus.MISMATCH: 1,
        ReconStatus.MISSING_IN_SETTLEMENT: 1,
        ReconStatus.UNKNOWN_IN_LEDGER: 1,
        ReconStatus.DUPLICATE_IN_SETTLEMENT: 1,
        ReconStatus.NOT_YET_DUE: 0,
    }


def test_internally_inconsistent_gateway_row_flagged():
    report = reconcile([ExpectedPayment("p", 10_000, 200, 0)], [row("p", net=9_000)])
    assert report.lines[0].status is ReconStatus.MISMATCH


def test_scenario_is_deterministic_and_consistent():
    a, b = generate(200, seed=3), generate(200, seed=3)
    assert a.events == b.events
    for p in a.expected.values():
        assert 0 <= p.refunded_amount <= p.captured_amount <= p.amount


def test_chaos_adds_duplicates_and_forgeries():
    scenario = generate(300, seed=5)
    deliveries = build_deliveries(scenario.events, ChaosConfig(duplicate_rate=0.5, bad_signature_rate=0.1))
    assert len(deliveries) > len(scenario.events)
    assert any(d.forged for d in deliveries)
    real_bodies = {d.body for d in deliveries if not d.forged}
    assert len(real_bodies) == len(scenario.events)  # every real event still delivered


def test_cutoff_separates_missing_from_not_yet_due():
    from datetime import UTC, datetime

    cutoff = datetime(2026, 12, 2, tzinfo=UTC)
    ours = [
        ExpectedPayment("old", 10_000, 200, 0, datetime(2026, 12, 1, tzinfo=UTC)),
        ExpectedPayment("today", 10_000, 200, 0, datetime(2026, 12, 2, 9, tzinfo=UTC)),
        ExpectedPayment("early_settled", 10_000, 200, 0, datetime(2026, 12, 2, 9, tzinfo=UTC)),
    ]
    summary = reconcile(ours, [row("early_settled")], captured_before=cutoff).summary()
    assert summary[ReconStatus.MISSING_IN_SETTLEMENT] == 1  # "old" should have been paid
    assert summary[ReconStatus.NOT_YET_DUE] == 1  # "today" can wait
    assert summary[ReconStatus.MATCHED] == 1  # settling early is fine
