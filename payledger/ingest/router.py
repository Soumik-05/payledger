"""HTTP endpoint the payment gateway calls."""

from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from payledger import signing
from payledger.ingest.service import IngestResult, ingest_webhook
from payledger.observability.metrics import INGEST_SECONDS, WEBHOOKS_RECEIVED

router = APIRouter(tags=["webhooks"])


@router.post("/webhooks/gateway")
async def receive_gateway_webhook(request: Request) -> dict[str, str]:
    started = time.perf_counter()
    body = await request.body()  # raw bytes: the signature is over the exact body
    settings = request.app.state.settings

    outcome = await run_in_threadpool(
        ingest_webhook,
        request.app.state.engine,
        secret=settings.webhook_secret,
        tolerance_seconds=settings.signature_tolerance_seconds,
        body=body,
        signature=request.headers.get(signing.SIGNATURE_HEADER),
        timestamp=request.headers.get(signing.TIMESTAMP_HEADER),
    )
    WEBHOOKS_RECEIVED.labels(result=outcome.result.value).inc()
    INGEST_SECONDS.observe(time.perf_counter() - started)

    if outcome.result is IngestResult.BAD_SIGNATURE:
        raise HTTPException(status_code=401, detail="invalid signature")
    if outcome.result is IngestResult.INVALID:
        # 400, not 5xx: retrying a malformed payload will never succeed.
        raise HTTPException(status_code=400, detail=outcome.detail)

    # Duplicates get 200 too, so the gateway stops retrying.
    return {"status": outcome.result.value, "event_id": outcome.event_id or ""}
