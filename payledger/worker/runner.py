"""The worker loop: claim one job, process it in a savepoint, record the outcome. Repeat.

One job per transaction keeps lock ordering simple (outbox row, then payment row), so
workers can't deadlock each other, and a crash mid-job just releases the lock for a retry.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

from pydantic import ValidationError
from sqlalchemy import Engine

from payledger.config import Settings
from payledger.events import WebhookEvent
from payledger.observability.metrics import (
    EVENTS_PROCESSED,
    OUTBOX_DEAD,
    OUTBOX_PENDING,
    PROCESS_SECONDS,
)
from payledger.outbox import repository as outbox_repo
from payledger.outbox.backoff import retry_delay_seconds
from payledger.worker.processor import NonRetriable, RetryLater, process_event

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class RetryPolicy:
    base_seconds: float
    cap_seconds: float
    max_attempts: int

    @classmethod
    def from_settings(cls, s: Settings) -> RetryPolicy:
        return cls(s.retry_base_seconds, s.retry_cap_seconds, s.max_attempts)


def run_once(engine: Engine, policy: RetryPolicy) -> bool:
    """Process at most one job. Returns False when the queue had nothing ready."""
    with engine.connect() as conn, conn.begin():
        job = outbox_repo.claim_next(conn)
        if job is None:
            return False

        started = time.perf_counter()
        context = {"event_id": job.event_id, "outbox_id": job.outbox_id, "attempt": job.attempts + 1}
        savepoint = conn.begin_nested()
        try:
            event = WebhookEvent.model_validate(job.payload)
            context["payment_id"] = event.payment.id
            outcome = process_event(conn, event)
            savepoint.commit()
            outbox_repo.mark_done(conn, job.outbox_id, outcome)
            EVENTS_PROCESSED.labels(outcome=outcome.split(":", 1)[0]).inc()
            log.info("event processed", extra={**context, "outcome": outcome})
        except (NonRetriable, ValidationError) as exc:
            savepoint.rollback()
            outbox_repo.mark_dead(conn, job.outbox_id, f"non-retriable: {exc}")
            EVENTS_PROCESSED.labels(outcome="dead").inc()
            log.error("event sent to dead-letter queue", extra={**context, "error": str(exc)})
        except Exception as exc:  # RetryLater, DB errors, bugs: all retried, then DLQ
            savepoint.rollback()
            _retry_or_kill(conn, job, exc, policy, context)
        finally:
            PROCESS_SECONDS.observe(time.perf_counter() - started)
    return True


def _retry_or_kill(conn, job: outbox_repo.Job, exc: Exception, policy: RetryPolicy, context: dict) -> None:
    attempt = job.attempts + 1
    error = f"{type(exc).__name__}: {exc}"
    if attempt >= policy.max_attempts:
        outbox_repo.mark_dead(conn, job.outbox_id, f"max attempts reached; last error: {error}")
        EVENTS_PROCESSED.labels(outcome="dead").inc()
        log.error("event exhausted retries", extra={**context, "error": error})
        return

    delay = retry_delay_seconds(attempt, base=policy.base_seconds, cap=policy.cap_seconds)
    outbox_repo.schedule_retry(conn, job.outbox_id, error, delay)
    EVENTS_PROCESSED.labels(outcome="retry").inc()
    level = logging.INFO if isinstance(exc, RetryLater) else logging.WARNING
    log.log(
        level,
        "event scheduled for retry",
        extra={**context, "error": error, "delay_s": round(delay, 3)},
        exc_info=not isinstance(exc, RetryLater),
    )


def drain(engine: Engine, policy: RetryPolicy, *, timeout_seconds: float = 60.0) -> None:
    """Process until no pending jobs remain (including ones waiting on backoff). Used by tests/CLI."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if run_once(engine, policy):
            continue
        with engine.connect() as conn:
            if outbox_repo.counts(conn)["pending"] == 0:
                return
        time.sleep(0.01)
    raise TimeoutError("outbox did not drain in time")


def update_queue_gauges(engine: Engine) -> None:
    with engine.connect() as conn:
        c = outbox_repo.counts(conn)
    OUTBOX_PENDING.set(c["pending"])
    OUTBOX_DEAD.set(c["dead"])


def run_forever(engine: Engine, settings: Settings, stop: threading.Event) -> None:
    policy = RetryPolicy.from_settings(settings)
    last_gauge = 0.0
    log.info("worker started")
    while not stop.is_set():
        try:
            worked = run_once(engine, policy)
            if time.monotonic() - last_gauge > 5:
                update_queue_gauges(engine)
                last_gauge = time.monotonic()
            if not worked:
                stop.wait(settings.worker_poll_interval_seconds)
        except Exception:  # database down etc.: log, back off, keep running
            log.exception("worker loop error")
            stop.wait(min(5.0, settings.worker_poll_interval_seconds * 4))
    log.info("worker stopped")
