"""Turns a clean event stream into what real gateways actually deliver: messy."""

from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass

from payledger.signing import sign


@dataclass(frozen=True)
class ChaosConfig:
    duplicate_rate: float = 0.2  # share of events delivered more than once
    max_copies: int = 3
    reorder_window: int = 50  # events are shuffled within windows of this size
    bad_signature_rate: float = 0.02  # extra forged requests that must be rejected
    seed: int = 1


@dataclass(frozen=True)
class Delivery:
    body: bytes
    forged: bool = False


def build_deliveries(events: list[dict], config: ChaosConfig) -> list[Delivery]:
    rng = random.Random(config.seed)
    deliveries: list[Delivery] = []
    for event in events:
        body = json.dumps(event, separators=(",", ":")).encode()
        copies = 1
        if rng.random() < config.duplicate_rate:
            copies += rng.randint(1, max(1, config.max_copies - 1))
        deliveries.extend(Delivery(body) for _ in range(copies))
        if rng.random() < config.bad_signature_rate:
            deliveries.append(Delivery(body, forged=True))

    if config.reorder_window > 1:
        for start in range(0, len(deliveries), config.reorder_window):
            window = deliveries[start : start + config.reorder_window]
            rng.shuffle(window)
            deliveries[start : start + config.reorder_window] = window
    return deliveries


def signed_headers(secret: str, delivery: Delivery, now: int | None = None) -> dict[str, str]:
    ts = int(time.time()) if now is None else now
    signature = sign("wrong-secret" if delivery.forged else secret, ts, delivery.body)
    return {
        "Content-Type": "application/json",
        "X-Gateway-Signature": signature,
        "X-Gateway-Timestamp": str(ts),
    }
