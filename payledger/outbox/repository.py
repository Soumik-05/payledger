"""SQL for the outbox queue. Postgres FOR UPDATE SKIP LOCKED lets many workers share it safely."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import Connection, text


@dataclass(frozen=True)
class Job:
    outbox_id: int
    attempts: int
    event_id: str
    payload: dict


def claim_next(conn: Connection) -> Job | None:
    """Lock the oldest ready job. Locked rows are skipped by other workers, never waited on."""
    row = (
        conn.execute(
            text(
                """
            SELECT o.id, o.attempts, e.event_id, e.payload
              FROM outbox o
              JOIN webhook_events e ON e.id = o.webhook_event_id
             WHERE o.status = 'pending' AND o.next_attempt_at <= clock_timestamp()
             ORDER BY o.next_attempt_at, o.id
             LIMIT 1
               FOR UPDATE OF o SKIP LOCKED
            """
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    return Job(row["id"], row["attempts"], row["event_id"], row["payload"])


def mark_done(conn: Connection, outbox_id: int, outcome: str) -> None:
    conn.execute(
        text(
            """
            UPDATE outbox SET status = 'done', outcome = :outcome, attempts = attempts + 1,
                   last_error = NULL, updated_at = now()
             WHERE id = :id
            """
        ),
        {"id": outbox_id, "outcome": outcome[:500]},
    )


def schedule_retry(conn: Connection, outbox_id: int, error: str, delay_seconds: float) -> None:
    conn.execute(
        text(
            """
            UPDATE outbox SET attempts = attempts + 1, last_error = :error,
                   next_attempt_at = clock_timestamp() + make_interval(secs => :delay),
                   updated_at = now()
             WHERE id = :id
            """
        ),
        {"id": outbox_id, "error": error[:2000], "delay": delay_seconds},
    )


def mark_dead(conn: Connection, outbox_id: int, error: str) -> None:
    conn.execute(
        text(
            """
            UPDATE outbox SET status = 'dead', attempts = attempts + 1, last_error = :error,
                   updated_at = now()
             WHERE id = :id
            """
        ),
        {"id": outbox_id, "error": error[:2000]},
    )


def list_dead(conn: Connection, limit: int = 50) -> list[dict]:
    rows = conn.execute(
        text(
            """
            SELECT o.id AS outbox_id, o.attempts, o.last_error, o.updated_at,
                   e.event_id, e.event_type, e.payment_id
              FROM outbox o JOIN webhook_events e ON e.id = o.webhook_event_id
             WHERE o.status = 'dead'
             ORDER BY o.id DESC
             LIMIT :limit
            """
        ),
        {"limit": limit},
    ).mappings()
    return [dict(r) for r in rows]


def replay_dead(conn: Connection, outbox_id: int) -> bool:
    """Put a dead job back in the queue after a human has fixed the cause."""
    result = conn.execute(
        text(
            """
            UPDATE outbox SET status = 'pending', attempts = 0, next_attempt_at = now(),
                   last_error = NULL, updated_at = now()
             WHERE id = :id AND status = 'dead'
            """
        ),
        {"id": outbox_id},
    )
    return result.rowcount == 1


def counts(conn: Connection) -> dict[str, int]:
    rows = conn.execute(text("SELECT status, COUNT(*) FROM outbox GROUP BY status"))
    result = {"pending": 0, "done": 0, "dead": 0}
    result.update({status: int(n) for status, n in rows})
    return result
