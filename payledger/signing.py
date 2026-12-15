"""HMAC-SHA256 webhook signatures with a timestamp to block replay attacks.

Signed message = "<unix_timestamp>.<raw_body>". Header format: "v1=<hex digest>".
"""

from __future__ import annotations

import hashlib
import hmac
import time

SIGNATURE_HEADER = "X-Gateway-Signature"
TIMESTAMP_HEADER = "X-Gateway-Timestamp"


class SignatureError(Exception):
    """Signature missing, malformed, wrong, or too old."""


def sign(secret: str, timestamp: int, body: bytes) -> str:
    message = str(timestamp).encode() + b"." + body
    digest = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return f"v1={digest}"


def verify(
    secret: str,
    body: bytes,
    signature: str | None,
    timestamp: str | None,
    *,
    tolerance_seconds: int,
    now: float | None = None,
) -> None:
    if not signature or not timestamp:
        raise SignatureError("missing signature headers")
    try:
        ts = int(timestamp)
    except ValueError as exc:
        raise SignatureError("timestamp is not an integer") from exc

    current = time.time() if now is None else now
    if abs(current - ts) > tolerance_seconds:
        raise SignatureError("timestamp outside tolerance window")

    expected = sign(secret, ts, body)
    # Constant-time comparison avoids leaking how many characters matched.
    if not hmac.compare_digest(expected, signature.strip()):
        raise SignatureError("signature mismatch")
