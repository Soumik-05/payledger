"""SQL for storing incoming webhooks and their outbox rows."""

from __future__ import annotations

from sqlalchemy import Connection, text

from payledger.events import WebhookEvent


def insert_event_with_outbox(conn: Connection, event: WebhookEvent, raw_payload: str) -> bool:
    """Store the event and enqueue it in ONE transaction. Returns False if already seen.

    ON CONFLICT on the gateway's event_id makes duplicate deliveries harmless.
    """
    event_pk = conn.execute(
        text(
            """
            INSERT INTO webhook_events (event_id, event_type, payment_id, payload, gateway_created_at)
            VALUES (:event_id, :event_type, :payment_id, CAST(:payload AS JSONB), :created_at)
            ON CONFLICT (event_id) DO NOTHING
            RETURNING id
            """
        ),
        {
            "event_id": event.id,
            "event_type": event.type.value,
            "payment_id": event.payment.id,
            "payload": raw_payload,
            "created_at": event.created_at,
        },
    ).scalar_one_or_none()

    if event_pk is None:
        return False

    conn.execute(text("INSERT INTO outbox (webhook_event_id) VALUES (:id)"), {"id": event_pk})
    return True
