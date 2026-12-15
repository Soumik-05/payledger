"""Checks that prove the books are correct. Exposed via the admin API and used by tests.

1. Every journal entry balances (debits == credits).
2. The whole ledger balances.
3. Ledger agrees with payment state: for every payment,
     sales_revenue credited == captured_amount
     sales_refunds debited  == refunded_amount
     gateway_fees debited   == fee (if captured)
(Double capture is impossible by construction: capture entries use the unique
idempotency key "capture:<payment_id>". Check 3 would catch it anyway.)
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import Connection, text


@dataclass
class InvariantReport:
    unbalanced_entries: list[int] = field(default_factory=list)
    total_debits: int = 0
    total_credits: int = 0
    payment_mismatches: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.unbalanced_entries and self.total_debits == self.total_credits and not self.payment_mismatches

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "unbalanced_entries": self.unbalanced_entries,
            "total_debits": self.total_debits,
            "total_credits": self.total_credits,
            "payment_mismatches": self.payment_mismatches[:100],
            "payment_mismatch_count": len(self.payment_mismatches),
        }


def check(conn: Connection) -> InvariantReport:
    report = InvariantReport()

    report.unbalanced_entries = list(
        conn.execute(
            text(
                """
                SELECT entry_id FROM journal_lines
                 GROUP BY entry_id
                HAVING SUM(CASE WHEN direction = 'debit' THEN amount ELSE -amount END) <> 0
                """
            )
        ).scalars()
    )

    totals = conn.execute(
        text(
            """
            SELECT COALESCE(SUM(CASE WHEN direction = 'debit'  THEN amount END), 0),
                   COALESCE(SUM(CASE WHEN direction = 'credit' THEN amount END), 0)
              FROM journal_lines
            """
        )
    ).one()
    report.total_debits, report.total_credits = int(totals[0]), int(totals[1])

    rows = conn.execute(
        text(
            """
            WITH per_payment AS (
                SELECT e.payment_id,
                       SUM(CASE WHEN l.account_code = 'sales_revenue' AND l.direction = 'credit'
                                THEN l.amount ELSE 0 END) AS revenue,
                       SUM(CASE WHEN l.account_code = 'sales_refunds' AND l.direction = 'debit'
                                THEN l.amount ELSE 0 END) AS refunds,
                       SUM(CASE WHEN l.account_code = 'gateway_fees' AND l.direction = 'debit'
                                THEN l.amount ELSE 0 END) AS fees
                  FROM journal_entries e
                  JOIN journal_lines l ON l.entry_id = e.id
                 WHERE e.payment_id IS NOT NULL
                 GROUP BY e.payment_id
            )
            SELECT p.payment_id, p.status, p.captured_amount, p.refunded_amount, p.fee,
                   COALESCE(pp.revenue, 0) AS revenue,
                   COALESCE(pp.refunds, 0) AS refunds,
                   COALESCE(pp.fees, 0)    AS fees
              FROM payments p
              LEFT JOIN per_payment pp ON pp.payment_id = p.payment_id
             WHERE COALESCE(pp.revenue, 0) <> p.captured_amount
                OR COALESCE(pp.refunds, 0) <> p.refunded_amount
                OR COALESCE(pp.fees, 0)    <> CASE WHEN p.captured_amount > 0 THEN p.fee ELSE 0 END
            """
        )
    ).mappings()
    report.payment_mismatches = [dict(r) for r in rows]

    return report
