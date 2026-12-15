"""Ingest use-case: verify -> validate -> store durably. No business processing here.

Returning fast keeps the gateway from timing out and re-sending. The worker does the real work.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from enum import StrEnum

from pydantic import ValidationError
from sqlalchemy import Engine

from payledger import signing
from payledger.events import WebhookEvent
from payledger.ingest.repository import insert_event_with_outbox

log = logging.getLogger(__name__)


class IngestResult(StrEnum):
    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"
    BAD_SIGNATURE = "bad_signature"
    INVALID = "invalid"


@dataclass(frozen=True)
class IngestOutcome:
    result: IngestResult
    event_id: str | None = None
    detail: str | None = None


def ingest_webhook(
    engine: Engine,
    *,
    secret: str,
    tolerance_seconds: int,
    body: bytes,
    signature: str | None,
    timestamp: str | None,
) -> IngestOutcome:
    try:
        signing.verify(secret, body, signature, timestamp, tolerance_seconds=tolerance_seconds)
    except signing.SignatureError as exc:
        log.warning("webhook rejected", extra={"reason": str(exc)})
        return IngestOutcome(IngestResult.BAD_SIGNATURE, detail=str(exc))

    try:
        raw = json.loads(body)
        event = WebhookEvent.model_validate(raw)
    except (ValueError, ValidationError) as exc:
        log.warning("webhook payload invalid", extra={"reason": str(exc)[:500]})
        return IngestOutcome(IngestResult.INVALID, detail="payload failed validation")

    with engine.begin() as conn:
        inserted = insert_event_with_outbox(conn, event, json.dumps(raw))

    if not inserted:
        log.info("duplicate webhook ignored", extra={"event_id": event.id})
        return IngestOutcome(IngestResult.DUPLICATE, event_id=event.id)

    log.info(
        "webhook accepted",
        extra={"event_id": event.id, "event_type": event.type.value, "payment_id": event.payment.id},
    )
    return IngestOutcome(IngestResult.ACCEPTED, event_id=event.id)
