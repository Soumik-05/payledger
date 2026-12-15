"""Pure builders for double-entry journal entries (merchant's books).

  capture:     Dr gateway_receivable (amount - fee)   Dr gateway_fees (fee)   Cr sales_revenue (amount)
  refund:      Dr sales_refunds (refund)              Cr gateway_receivable (refund)
  settlement:  Dr bank (net payout)                   Cr gateway_receivable (net payout)

Gateway fees are not returned on refunds, which matches how most Indian gateways behave.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class Direction(StrEnum):
    DEBIT = "debit"
    CREDIT = "credit"


class Account(StrEnum):
    GATEWAY_RECEIVABLE = "gateway_receivable"
    BANK = "bank"
    SALES_REVENUE = "sales_revenue"
    SALES_REFUNDS = "sales_refunds"
    GATEWAY_FEES = "gateway_fees"


class UnbalancedEntryError(ValueError):
    pass


@dataclass(frozen=True)
class Line:
    account: Account
    direction: Direction
    amount: int


@dataclass(frozen=True)
class JournalEntry:
    idempotency_key: str
    description: str
    payment_id: str | None
    lines: tuple[Line, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        lines = [line for line in self.lines if line.amount != 0]
        if len(lines) < 2:
            raise UnbalancedEntryError("an entry needs at least two non-zero lines")
        if any(line.amount < 0 for line in lines):
            raise UnbalancedEntryError("line amounts must be positive")
        debits = sum(line.amount for line in lines if line.direction is Direction.DEBIT)
        credits = sum(line.amount for line in lines if line.direction is Direction.CREDIT)
        if debits != credits:
            raise UnbalancedEntryError(f"debits {debits} != credits {credits}")
        object.__setattr__(self, "lines", tuple(lines))


def capture_entry(payment_id: str, amount: int, fee: int) -> JournalEntry:
    return JournalEntry(
        idempotency_key=f"capture:{payment_id}",
        description=f"Capture of payment {payment_id}",
        payment_id=payment_id,
        lines=(
            Line(Account.GATEWAY_RECEIVABLE, Direction.DEBIT, amount - fee),
            Line(Account.GATEWAY_FEES, Direction.DEBIT, fee),
            Line(Account.SALES_REVENUE, Direction.CREDIT, amount),
        ),
    )


def refund_entry(payment_id: str, refund_id: str, amount: int) -> JournalEntry:
    return JournalEntry(
        idempotency_key=f"refund:{refund_id}",
        description=f"Refund {refund_id} of payment {payment_id}",
        payment_id=payment_id,
        lines=(
            Line(Account.SALES_REFUNDS, Direction.DEBIT, amount),
            Line(Account.GATEWAY_RECEIVABLE, Direction.CREDIT, amount),
        ),
    )


def settlement_entry(payment_id: str, utr: str, net_amount: int) -> JournalEntry:
    return JournalEntry(
        idempotency_key=f"settlement:{utr}:{payment_id}",
        description=f"Settlement {utr} for payment {payment_id}",
        payment_id=payment_id,
        lines=(
            Line(Account.BANK, Direction.DEBIT, net_amount),
            Line(Account.GATEWAY_RECEIVABLE, Direction.CREDIT, net_amount),
        ),
    )
