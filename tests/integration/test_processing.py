import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from payledger.ledger import invariants
from payledger.outbox import repository as outbox_repo
from payledger.payments import repository as payments_repo
from payledger.worker.runner import drain, run_once
from tests.factories import event_dict
from tests.integration.helpers import deliver


def payment(engine, pid="pay_1"):
    with engine.connect() as conn:
        return payments_repo.get(conn, pid)


def assert_books_ok(engine):
    with engine.connect() as conn:
        report = invariants.check(conn)
    assert report.ok, report.as_dict()


def test_happy_path_capture_posts_balanced_entry(engine, policy):
    deliver(engine, event_dict("payment.authorized", offset_s=0))
    deliver(engine, event_dict("payment.captured", offset_s=1))
    drain(engine, policy, timeout_seconds=10)

    p = payment(engine)
    assert p["status"] == "captured" and p["captured_amount"] == 10_000 and p["fee"] == 200
    with engine.connect() as conn:
        n = conn.execute(text("SELECT COUNT(*) FROM journal_entries")).scalar_one()
    assert n == 1
    assert_books_ok(engine)


def test_same_capture_with_different_event_ids_posts_once(engine, policy):
    # Gateways sometimes re-send the same business event under a NEW event id.
    for _ in range(3):
        deliver(engine, event_dict("payment.captured"))
    drain(engine, policy, timeout_seconds=10)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM journal_entries")).scalar_one() == 1
    assert_books_ok(engine)


def test_refund_before_capture_converges(engine, policy):
    deliver(engine, event_dict("refund.processed", refund_id="r1", refund_amount=2_500, offset_s=60))
    assert run_once(engine, policy)  # refund can't apply yet: scheduled for retry, not lost
    with engine.connect() as conn:
        assert outbox_repo.counts(conn)["pending"] == 1
        assert conn.execute(text("SELECT attempts FROM outbox")).scalar_one() == 1
    deliver(engine, event_dict("payment.captured", offset_s=1))
    drain(engine, policy, timeout_seconds=10)

    p = payment(engine)
    assert p["status"] == "partially_refunded" and p["refunded_amount"] == 2_500
    assert_books_ok(engine)


def test_duplicate_refund_ids_apply_once(engine, policy):
    deliver(engine, event_dict("payment.captured"))
    for _ in range(2):
        deliver(engine, event_dict("refund.processed", refund_id="r1", refund_amount=1_000))
    drain(engine, policy, timeout_seconds=10)
    assert payment(engine)["refunded_amount"] == 1_000
    assert_books_ok(engine)


def test_over_refund_goes_to_dlq_and_can_be_replayed(engine, policy):
    deliver(engine, event_dict("payment.captured"))
    deliver(engine, event_dict("refund.processed", refund_id="big", refund_amount=10_000))
    deliver(engine, event_dict("refund.processed", refund_id="extra", refund_amount=1))
    drain(engine, policy, timeout_seconds=10)

    with engine.connect() as conn:
        dead = outbox_repo.list_dead(conn)
    assert len(dead) == 1 and "exceeds refundable" in dead[0]["last_error"]
    assert payment(engine)["status"] == "refunded"
    assert_books_ok(engine)

    # Replaying without fixing the cause sends it straight back to the DLQ.
    with engine.begin() as conn:
        assert outbox_repo.replay_dead(conn, dead[0]["outbox_id"])
    drain(engine, policy, timeout_seconds=10)
    with engine.connect() as conn:
        assert outbox_repo.counts(conn)["dead"] == 1


def test_refund_that_never_gets_a_capture_dies_after_max_attempts(engine, policy):
    deliver(engine, event_dict("refund.processed", payment_id="orphan"))
    drain(engine, policy, timeout_seconds=10)
    with engine.connect() as conn:
        dead = outbox_repo.list_dead(conn)
        attempts = conn.execute(text("SELECT attempts FROM outbox")).scalar_one()
    assert len(dead) == 1 and "max attempts" in dead[0]["last_error"]
    assert attempts == policy.max_attempts


def test_database_rejects_unbalanced_entry(engine):
    with pytest.raises(DBAPIError, match="Unbalanced"), engine.begin() as conn:
        entry_id = conn.execute(
            text("INSERT INTO journal_entries (idempotency_key, description) VALUES ('x', 'bad') RETURNING id")
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO journal_lines (entry_id, account_code, direction, amount) VALUES "
                "(:e, 'bank', 'debit', 100), (:e, 'sales_revenue', 'credit', 99)"
            ),
            {"e": entry_id},
        )


def test_ledger_is_append_only(engine, policy):
    deliver(engine, event_dict("payment.captured"))
    drain(engine, policy, timeout_seconds=10)
    with pytest.raises(DBAPIError, match="append-only"), engine.begin() as conn:
        conn.execute(text("UPDATE journal_lines SET amount = amount + 1"))
    with pytest.raises(DBAPIError, match="append-only"), engine.begin() as conn:
        conn.execute(text("DELETE FROM journal_entries"))
