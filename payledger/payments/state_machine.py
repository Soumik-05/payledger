"""Pure payment state machine: given current state + event, decide what to do.

No database, no I/O, so every rule is unit-testable. Out-of-order handling lives here:
  * stale events (e.g. "authorized" after "captured") are ignored, not errors;
  * events that arrive too early (a refund before its capture) are retried later;
  * impossible events (capture of a failed payment, over-refund) go to the DLQ for a human.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from payledger.events import EventType, WebhookEvent


class Status(StrEnum):
    CREATED = "created"
    AUTHORIZED = "authorized"
    CAPTURED = "captured"
    PARTIALLY_REFUNDED = "partially_refunded"
    REFUNDED = "refunded"
    FAILED = "failed"


PRE_CAPTURE = frozenset({Status.CREATED, Status.AUTHORIZED})
CAPTURED_OR_LATER = frozenset({Status.CAPTURED, Status.PARTIALLY_REFUNDED, Status.REFUNDED})


class Action(StrEnum):
    APPLY = "apply"  # change state (and maybe post to the ledger)
    IGNORE = "ignore"  # duplicate or stale: safe no-op
    RETRY = "retry"  # arrived too early: try again later
    REJECT = "reject"  # impossible: send to dead-letter queue


class LedgerOp(StrEnum):
    CAPTURE = "capture"
    REFUND = "refund"


@dataclass(frozen=True)
class PaymentState:
    status: Status
    amount: int
    currency: str
    captured_amount: int = 0
    refunded_amount: int = 0
    fee: int = 0


@dataclass(frozen=True)
class Decision:
    action: Action
    reason: str
    new_status: Status | None = None
    ledger_op: LedgerOp | None = None


def _apply(status: Status, reason: str, ledger_op: LedgerOp | None = None) -> Decision:
    return Decision(Action.APPLY, reason, new_status=status, ledger_op=ledger_op)


def decide(state: PaymentState | None, event: WebhookEvent, *, refund_already_applied: bool = False) -> Decision:
    if event.type is EventType.REFUND_PROCESSED:
        return _decide_refund(state, event, refund_already_applied)

    if state is None:
        # Callers create the row before deciding; treat a missing row as brand new.
        state = PaymentState(Status.CREATED, event.payment.amount, event.payment.currency)

    if event.payment.amount != state.amount or event.payment.currency != state.currency:
        return Decision(Action.REJECT, "amount or currency differs from the first event for this payment")

    current = state.status
    match event.type:
        case EventType.PAYMENT_AUTHORIZED:
            if current is Status.CREATED:
                return _apply(Status.AUTHORIZED, "authorized")
            return Decision(Action.IGNORE, f"stale authorized event; payment is already {current}")

        case EventType.PAYMENT_CAPTURED:
            if current in PRE_CAPTURE:
                # Capture implies authorization, so a missing "authorized" event is fine.
                return _apply(Status.CAPTURED, "captured", LedgerOp.CAPTURE)
            if current is Status.FAILED:
                return Decision(Action.REJECT, "capture received for a failed payment; needs manual review")
            return Decision(Action.IGNORE, f"duplicate capture; payment is already {current}")

        case EventType.PAYMENT_FAILED:
            if current in PRE_CAPTURE:
                return _apply(Status.FAILED, "failed")
            if current is Status.FAILED:
                return Decision(Action.IGNORE, "duplicate failure")
            return Decision(Action.IGNORE, f"late failure ignored; payment is already {current}")

    raise ValueError(f"unhandled event type {event.type}")  # pragma: no cover


def _decide_refund(state: PaymentState | None, event: WebhookEvent, already_applied: bool) -> Decision:
    assert event.refund is not None  # guaranteed by the schema
    if already_applied:
        return Decision(Action.IGNORE, f"refund {event.refund.id} already applied")
    if state is None or state.status in PRE_CAPTURE:
        return Decision(Action.RETRY, "refund arrived before capture")
    if state.status is Status.FAILED:
        return Decision(Action.REJECT, "refund for a failed payment")

    remaining = state.captured_amount - state.refunded_amount
    if event.refund.amount > remaining:
        return Decision(Action.REJECT, f"refund {event.refund.amount} exceeds refundable {remaining}")

    fully = state.refunded_amount + event.refund.amount == state.captured_amount
    new_status = Status.REFUNDED if fully else Status.PARTIALLY_REFUNDED
    return _apply(new_status, "refund applied", LedgerOp.REFUND)
