"""Applies one webhook event to the payments table and the ledger, inside the caller's transaction."""

from __future__ import annotations

from sqlalchemy import Connection

from payledger.events import EventType, WebhookEvent
from payledger.ledger import entries
from payledger.ledger import repository as ledger_repo
from payledger.payments import repository as payments_repo
from payledger.payments.state_machine import Action, LedgerOp, PaymentState, Status, decide


class RetryLater(Exception):
    """The event can't be applied yet (e.g. refund before capture). Try again with backoff."""


class NonRetriable(Exception):
    """The event can never be applied automatically. Send to the dead-letter queue."""


def process_event(conn: Connection, event: WebhookEvent) -> str:
    """Returns an outcome string such as 'applied:captured' or 'ignored:<reason>'."""
    payment = event.payment

    if event.type is EventType.REFUND_PROCESSED:
        assert event.refund is not None
        state = payments_repo.lock(conn, payment.id)
        already = ledger_repo.entry_exists(conn, f"refund:{event.refund.id}")
    else:
        payments_repo.ensure_exists(conn, payment.id, payment.amount, payment.currency)
        state = payments_repo.lock(conn, payment.id)
        already = False

    decision = decide(state, event, refund_already_applied=already)

    if decision.action is Action.IGNORE:
        return f"ignored:{decision.reason}"
    if decision.action is Action.RETRY:
        raise RetryLater(decision.reason)
    if decision.action is Action.REJECT:
        raise NonRetriable(decision.reason)

    assert state is not None and decision.new_status is not None
    _apply(conn, event, state, decision.new_status, decision.ledger_op)
    return f"applied:{decision.new_status.value}"


def _apply(
    conn: Connection,
    event: WebhookEvent,
    state: PaymentState,
    new_status: Status,
    ledger_op: LedgerOp | None,
) -> None:
    captured, refunded, fee = state.captured_amount, state.refunded_amount, state.fee
    captured_at = None

    if ledger_op is LedgerOp.CAPTURE:
        captured, fee, captured_at = event.payment.amount, event.payment.fee, event.created_at
        ledger_repo.post(conn, entries.capture_entry(event.payment.id, captured, fee))
    elif ledger_op is LedgerOp.REFUND:
        assert event.refund is not None
        refunded += event.refund.amount
        ledger_repo.post(conn, entries.refund_entry(event.payment.id, event.refund.id, event.refund.amount))

    payments_repo.update_state(
        conn,
        event.payment.id,
        status=new_status,
        captured_amount=captured,
        refunded_amount=refunded,
        fee=fee,
        event_at=event.created_at,
        captured_at=captured_at,
    )
