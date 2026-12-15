"""Loads what our books say should be settled, and posts settlement journal entries."""

from __future__ import annotations

from sqlalchemy import Connection, text

from payledger.ledger import entries
from payledger.ledger import repository as ledger_repo
from payledger.recon.service import ExpectedPayment, ReconLine


def load_unsettled_captures(conn: Connection) -> list[ExpectedPayment]:
    """Captured payments that don't yet have a settlement entry."""
    rows = conn.execute(
        text(
            """
            SELECT p.payment_id, p.captured_amount, p.fee, p.refunded_amount, p.captured_at
              FROM payments p
             WHERE p.captured_amount > 0
               AND NOT EXISTS (
                     SELECT 1 FROM journal_entries e
                      WHERE e.payment_id = p.payment_id
                        AND e.idempotency_key LIKE 'settlement:%')
             ORDER BY p.payment_id
            """
        )
    ).mappings()
    return [ExpectedPayment(**r) for r in rows]


def post_settlements(conn: Connection, matched: list[ReconLine]) -> int:
    """Move matched money from gateway_receivable to bank. Idempotent per (utr, payment)."""
    posted = 0
    for line in matched:
        if line.net_amount <= 0:
            continue  # fully refunded: nothing paid out, nothing to move
        if ledger_repo.post(conn, entries.settlement_entry(line.payment_id, line.utr, line.net_amount)):
            posted += 1
    return posted
