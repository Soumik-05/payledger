"""Helpers for building webhook events in tests."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta

from payledger.events import WebhookEvent

_ids = itertools.count(1)
_T0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def event_dict(
    etype: str,
    payment_id: str = "pay_1",
    *,
    amount: int = 10_000,
    fee: int = 200,
    refund_id: str | None = None,
    refund_amount: int | None = None,
    event_id: str | None = None,
    offset_s: int = 0,
) -> dict:
    body = {
        "id": event_id or f"evt_{next(_ids)}",
        "type": etype,
        "created_at": (_T0 + timedelta(seconds=offset_s)).isoformat(),
        "payment": {"id": payment_id, "amount": amount, "currency": "INR", "fee": fee},
    }
    if etype == "refund.processed":
        body["refund"] = {"id": refund_id or f"rfnd_{next(_ids)}", "amount": refund_amount or amount}
    return body


def event(etype: str, payment_id: str = "pay_1", **kwargs) -> WebhookEvent:
    return WebhookEvent.model_validate(event_dict(etype, payment_id, **kwargs))
