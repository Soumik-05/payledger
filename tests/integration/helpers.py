from __future__ import annotations

import json
import time

from sqlalchemy import Engine

from payledger.ingest.service import IngestOutcome, ingest_webhook
from payledger.signing import sign
from tests.conftest import SECRET


def deliver(engine: Engine, body: dict | bytes, *, secret: str = SECRET) -> IngestOutcome:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    ts = int(time.time())
    return ingest_webhook(
        engine,
        secret=SECRET,
        tolerance_seconds=300,
        body=raw,
        signature=sign(secret, ts, raw),
        timestamp=str(ts),
    )


def signed_headers(raw: bytes, secret: str = SECRET) -> dict[str, str]:
    ts = int(time.time())
    return {
        "X-Gateway-Signature": sign(secret, ts, raw),
        "X-Gateway-Timestamp": str(ts),
        "Content-Type": "application/json",
    }
