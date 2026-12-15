"""Prometheus metrics shared by the API and the worker."""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

WEBHOOKS_RECEIVED = Counter(
    "payledger_webhooks_received_total",
    "Webhook requests by result",
    ["result"],  # accepted | duplicate | bad_signature | invalid
)

INGEST_SECONDS = Histogram(
    "payledger_ingest_seconds",
    "Time to verify and durably store one webhook",
    buckets=(0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0),
)

EVENTS_PROCESSED = Counter(
    "payledger_events_processed_total",
    "Outbox events processed by outcome",
    ["outcome"],  # applied | ignored | retry | dead
)

PROCESS_SECONDS = Histogram(
    "payledger_process_seconds",
    "Time to apply one event to payments and the ledger",
    buckets=(0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0),
)

OUTBOX_PENDING = Gauge("payledger_outbox_pending", "Events waiting to be processed")
OUTBOX_DEAD = Gauge("payledger_outbox_dead", "Events in the dead-letter queue")
