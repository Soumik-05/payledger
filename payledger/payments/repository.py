"""SQL for the payments table. Row locks serialise all events for one payment."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Connection, text

from payledger.payments.state_machine import PaymentState, Status


def ensure_exists(conn: Connection, payment_id: str, amount: int, currency: str) -> None:
    """Create the row on first sight. Safe under concurrency thanks to ON CONFLICT."""
    conn.execute(
        text(
            """
            INSERT INTO payments (payment_id, status, amount, currency)
            VALUES (:pid, 'created', :amount, :currency)
            ON CONFLICT (payment_id) DO NOTHING
            """
        ),
        {"pid": payment_id, "amount": amount, "currency": currency},
    )


def lock(conn: Connection, payment_id: str) -> PaymentState | None:
    """SELECT ... FOR UPDATE: other workers touching this payment wait until we commit."""
    row = (
        conn.execute(
            text(
                """
            SELECT status, amount, currency, captured_amount, refunded_amount, fee
              FROM payments WHERE payment_id = :pid
               FOR UPDATE
            """
            ),
            {"pid": payment_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    return PaymentState(
        status=Status(row["status"]),
        amount=row["amount"],
        currency=row["currency"].strip(),
        captured_amount=row["captured_amount"],
        refunded_amount=row["refunded_amount"],
        fee=row["fee"],
    )


def update_state(
    conn: Connection,
    payment_id: str,
    *,
    status: Status,
    captured_amount: int,
    refunded_amount: int,
    fee: int,
    event_at: datetime,
    captured_at: datetime | None = None,
) -> None:
    conn.execute(
        text(
            """
            UPDATE payments
               SET status = :status,
                   captured_amount = :captured,
                   refunded_amount = :refunded,
                   fee = :fee,
                   captured_at = COALESCE(captured_at, CAST(:captured_at AS TIMESTAMPTZ)),
                   last_event_at = GREATEST(COALESCE(last_event_at, :event_at), :event_at),
                   version = version + 1,
                   updated_at = now()
             WHERE payment_id = :pid
            """
        ),
        {
            "pid": payment_id,
            "status": status.value,
            "captured": captured_amount,
            "refunded": refunded_amount,
            "fee": fee,
            "event_at": event_at,
            "captured_at": captured_at,
        },
    )


def get(conn: Connection, payment_id: str) -> dict | None:
    row = (
        conn.execute(text("SELECT * FROM payments WHERE payment_id = :pid"), {"pid": payment_id})
        .mappings()
        .one_or_none()
    )
    return dict(row) if row else None
