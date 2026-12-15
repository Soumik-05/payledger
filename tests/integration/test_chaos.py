"""The headline test: concurrent, duplicated, reordered, partly forged traffic -> correct books.

Ingest runs from many threads at once while several workers drain the queue in parallel,
so races between workers on the same payment are exercised for real.
"""

import os
import threading
from concurrent.futures import ThreadPoolExecutor

from payledger.ingest.service import IngestResult, ingest_webhook
from payledger.worker.runner import RetryPolicy, drain, run_once
from simulator.chaos import ChaosConfig, build_deliveries, signed_headers
from simulator.scenario import generate
from simulator.verify import verify
from tests.conftest import SECRET

N_PAYMENTS = int(os.environ.get("CHAOS_PAYMENTS", "600"))


def test_chaos_traffic_produces_exact_books(engine):
    # Generous retry budget: a refund may legitimately wait for its capture to be ingested.
    policy = RetryPolicy(base_seconds=0.01, cap_seconds=0.2, max_attempts=50)
    scenario = generate(N_PAYMENTS, seed=11)
    deliveries = build_deliveries(
        scenario.events, ChaosConfig(duplicate_rate=0.3, reorder_window=60, bad_signature_rate=0.03, seed=11)
    )

    stop = threading.Event()

    def worker_loop() -> None:
        while not stop.is_set():
            if not run_once(engine, policy):
                stop.wait(0.005)

    workers = [threading.Thread(target=worker_loop, daemon=True) for _ in range(4)]
    for w in workers:
        w.start()

    def send(delivery):
        headers = signed_headers(SECRET, delivery)
        return ingest_webhook(
            engine,
            secret=SECRET,
            tolerance_seconds=300,
            body=delivery.body,
            signature=headers["X-Gateway-Signature"],
            timestamp=headers["X-Gateway-Timestamp"],
        ).result

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(send, deliveries))

    stop.set()
    for w in workers:
        w.join(timeout=10)
    drain(engine, policy, timeout_seconds=60)

    forged = sum(d.forged for d in deliveries)
    assert results.count(IngestResult.BAD_SIGNATURE) == forged
    assert results.count(IngestResult.ACCEPTED) == len(scenario.events)
    assert results.count(IngestResult.DUPLICATE) == len(deliveries) - forged - len(scenario.events)

    outcome = verify(engine, scenario.expected_json())
    assert outcome["ok"], outcome
