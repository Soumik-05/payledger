from payledger.payments.state_machine import (
    Action,
    LedgerOp,
    PaymentState,
    Status,
    decide,
)
from tests.factories import event

AMOUNT = 10_000


def state(status: Status, captured: int = 0, refunded: int = 0) -> PaymentState:
    return PaymentState(status, AMOUNT, "INR", captured, refunded, 200 if captured else 0)


def test_new_payment_authorized():
    d = decide(None, event("payment.authorized"))
    assert d.action is Action.APPLY and d.new_status is Status.AUTHORIZED and d.ledger_op is None


def test_capture_posts_to_ledger():
    d = decide(state(Status.AUTHORIZED), event("payment.captured"))
    assert d.action is Action.APPLY and d.new_status is Status.CAPTURED and d.ledger_op is LedgerOp.CAPTURE


def test_capture_without_authorized_event_still_applies():
    d = decide(state(Status.CREATED), event("payment.captured"))
    assert d.action is Action.APPLY and d.new_status is Status.CAPTURED


def test_late_authorized_after_capture_is_ignored():
    d = decide(state(Status.CAPTURED, AMOUNT), event("payment.authorized"))
    assert d.action is Action.IGNORE


def test_duplicate_capture_is_ignored():
    d = decide(state(Status.CAPTURED, AMOUNT), event("payment.captured"))
    assert d.action is Action.IGNORE


def test_late_failure_after_capture_is_ignored():
    d = decide(state(Status.CAPTURED, AMOUNT), event("payment.failed"))
    assert d.action is Action.IGNORE


def test_capture_of_failed_payment_is_rejected():
    d = decide(state(Status.FAILED), event("payment.captured"))
    assert d.action is Action.REJECT


def test_amount_change_is_rejected():
    d = decide(state(Status.AUTHORIZED), event("payment.captured", amount=AMOUNT + 1))
    assert d.action is Action.REJECT


def test_refund_before_capture_retries():
    assert decide(None, event("refund.processed")).action is Action.RETRY
    assert decide(state(Status.AUTHORIZED), event("refund.processed")).action is Action.RETRY


def test_partial_then_full_refund():
    d1 = decide(state(Status.CAPTURED, AMOUNT), event("refund.processed", refund_amount=4_000))
    assert d1.new_status is Status.PARTIALLY_REFUNDED and d1.ledger_op is LedgerOp.REFUND
    d2 = decide(state(Status.PARTIALLY_REFUNDED, AMOUNT, 4_000), event("refund.processed", refund_amount=6_000))
    assert d2.new_status is Status.REFUNDED


def test_over_refund_rejected():
    d = decide(state(Status.PARTIALLY_REFUNDED, AMOUNT, 8_000), event("refund.processed", refund_amount=3_000))
    assert d.action is Action.REJECT


def test_already_applied_refund_ignored():
    d = decide(state(Status.REFUNDED, AMOUNT, AMOUNT), event("refund.processed"), refund_already_applied=True)
    assert d.action is Action.IGNORE


def test_refund_of_failed_payment_rejected():
    assert decide(state(Status.FAILED), event("refund.processed")).action is Action.REJECT
