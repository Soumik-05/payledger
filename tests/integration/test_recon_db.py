from payledger.ledger import invariants
from payledger.ledger import repository as ledger_repo
from payledger.recon import repository as recon_repo
from payledger.recon.service import SettlementRow, reconcile
from payledger.worker.runner import drain
from tests.factories import event_dict
from tests.integration.helpers import deliver


def test_settlement_moves_receivable_to_bank(engine, policy):
    deliver(engine, event_dict("payment.captured", payment_id="a", amount=10_000, fee=200))
    deliver(engine, event_dict("payment.captured", payment_id="b", amount=5_000, fee=100))
    deliver(
        engine,
        event_dict("refund.processed", payment_id="b", refund_id="rb", refund_amount=1_000, amount=5_000, fee=100),
    )
    drain(engine, policy, timeout_seconds=10)

    settlement = [
        SettlementRow("a", 10_000, 200, 0, 9_800, "UTR1"),
        SettlementRow("b", 5_000, 100, 1_000, 3_900, "UTR1"),
    ]
    with engine.connect() as conn:
        captured = recon_repo.load_unsettled_captures(conn)
    assert {p.payment_id: p.captured_at is not None for p in captured} == {"a": True, "b": True}

    with engine.begin() as conn:
        report = reconcile(recon_repo.load_unsettled_captures(conn), settlement)
        assert report.summary()["matched"] == 2
        assert recon_repo.post_settlements(conn, report.matched()) == 2
        # Running it again is harmless: nothing left unsettled, nothing re-posted.
        assert recon_repo.load_unsettled_captures(conn) == []
        assert recon_repo.post_settlements(conn, report.matched()) == 0

    with engine.connect() as conn:
        balances = {row["account"]: row["balance"] for row in ledger_repo.trial_balance(conn)}
        assert invariants.check(conn).ok
    assert balances["gateway_receivable"] == 0
    assert balances["bank"] == 9_800 + 3_900
    assert balances["sales_revenue"] == 15_000
    assert balances["sales_refunds"] == 1_000
    assert balances["gateway_fees"] == 300
