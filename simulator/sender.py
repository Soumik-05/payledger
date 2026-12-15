"""Fires deliveries at a running PayLedger API concurrently and measures latency."""

from __future__ import annotations

import asyncio
import statistics
import time
from collections import Counter
from dataclasses import dataclass, field

import httpx

from simulator.chaos import Delivery, signed_headers


@dataclass
class SendStats:
    status_counts: Counter = field(default_factory=Counter)
    latencies_ms: list[float] = field(default_factory=list)
    errors: int = 0
    wall_seconds: float = 0.0

    def percentile(self, p: float) -> float:
        if not self.latencies_ms:
            return 0.0
        ordered = sorted(self.latencies_ms)
        index = min(len(ordered) - 1, max(0, round(p / 100 * len(ordered)) - 1))
        return ordered[index]

    def summary(self) -> dict:
        total = sum(self.status_counts.values())
        return {
            "requests": total,
            "status_counts": dict(self.status_counts),
            "transport_errors": self.errors,
            "wall_seconds": round(self.wall_seconds, 2),
            "throughput_rps": round(total / self.wall_seconds, 1) if self.wall_seconds else 0,
            "latency_ms": {
                "p50": round(self.percentile(50), 2),
                "p95": round(self.percentile(95), 2),
                "p99": round(self.percentile(99), 2),
                "mean": round(statistics.fmean(self.latencies_ms), 2) if self.latencies_ms else 0,
            },
        }


async def send_all(url: str, secret: str, deliveries: list[Delivery], concurrency: int = 32) -> SendStats:
    stats = SendStats()
    queue: asyncio.Queue[Delivery] = asyncio.Queue()
    for d in deliveries:
        queue.put_nowait(d)

    async def worker(client: httpx.AsyncClient) -> None:
        while True:
            try:
                delivery = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            started = time.perf_counter()
            try:
                resp = await client.post(url, content=delivery.body, headers=signed_headers(secret, delivery))
                stats.status_counts[resp.status_code] += 1
            except httpx.HTTPError:
                stats.errors += 1
            stats.latencies_ms.append((time.perf_counter() - started) * 1000)

    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    started = time.perf_counter()
    async with httpx.AsyncClient(timeout=30, limits=limits) as client:
        await asyncio.gather(*(worker(client) for _ in range(concurrency)))
    stats.wall_seconds = time.perf_counter() - started
    return stats
