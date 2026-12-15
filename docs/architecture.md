# Architecture and design decisions

## Flow

```mermaid
flowchart LR
    GW[Payment gateway] -->|signed webhook| API[FastAPI ingest]
    API -->|1 transaction: event + outbox row| PG[(PostgreSQL)]
    W1[Worker 1] -->|FOR UPDATE SKIP LOCKED| PG
    W2[Worker 2] -->|FOR UPDATE SKIP LOCKED| PG
    PG --> L[Payments + double-entry ledger]
    S[Settlement CSV] --> R[Recon job] --> PG
    API -. /metrics .-> P[Prometheus] --> G[Grafana]
    W1 -. /metrics .-> P
```

## The problems and how each one is handled

| Real-world problem | What PayLedger does | Where |
|---|---|---|
| Gateway sends the same webhook several times | `webhook_events.event_id` is UNIQUE; inserts use `ON CONFLICT DO NOTHING`; duplicates still get HTTP 200 so the gateway stops retrying | `ingest/repository.py` |
| Same business event re-sent under a new event id | Ledger postings carry their own idempotency key (`capture:<payment>`, `refund:<refund>`), also UNIQUE | `ledger/entries.py`, `ledger/repository.py` |
| Events arrive out of order | Pure state machine: stale events are ignored, early events (refund before capture) are retried with backoff, impossible ones go to the DLQ | `payments/state_machine.py` |
| Forged or replayed requests | HMAC-SHA256 over `timestamp.body`, constant-time compare, 5-minute replay window | `signing.py` |
| Slow processing makes the gateway time out and resend | Ingest only verifies and stores; a worker processes later (transactional outbox) | `ingest/service.py`, `worker/` |
| Two workers process events for the same payment at once | `SELECT ... FOR UPDATE` on the payment row serialises them | `payments/repository.py` |
| A bug writes unbalanced books | Postgres statement-level trigger rejects any entry whose debits != credits; ledger tables are append-only | `migrations/0001_init.sql` |
| Poison messages block the queue | Retries with exponential backoff and full jitter, then a dead-letter queue with a replay endpoint | `outbox/`, `worker/runner.py` |
| Gateway pays out the wrong amount | Daily reconciliation against the settlement file; matched rows move money from `gateway_receivable` to `bank` | `recon/` |
| Gateways settle on T+1/T+2 | `captured_at` plus a `--captured-before` cut-off: late captures are `not_yet_due`, not errors | `recon/service.py` |

## Why a Postgres queue instead of RabbitMQ/Kafka

The original plan listed RabbitMQ and Redis. I used a Postgres outbox table drained with
`FOR UPDATE SKIP LOCKED` instead, because:

- **Exactly-once effects need one transaction.** The event row and the queue row are written in
  the same commit, so an event can never be stored but not queued (or queued but not stored).
  With a separate broker you need the outbox pattern *plus* a relay process anyway.
- **Fewer moving parts** to run, monitor and pay for on AWS.
- **It scales far enough.** Postgres-backed queues are common in production at this volume; a
  broker becomes worth it at much higher throughput or when many services consume the events.

The upgrade path is clear: add a relay that publishes `outbox` rows to Kafka/SQS and keep the rest.

## Accounting model (merchant's books)

| Event | Debit | Credit |
|---|---|---|
| Capture of ₹100, fee ₹2 | gateway_receivable 98, gateway_fees 2 | sales_revenue 100 |
| Refund of ₹25 | sales_refunds 25 | gateway_receivable 25 |
| Settlement of ₹73 | bank 73 | gateway_receivable 73 |

After settlement, `gateway_receivable` for that payment is exactly zero. Fees are not returned on
refunds. All amounts are integers in paise.

## Concurrency and locking

Each worker handles one job per transaction: lock the outbox row (skipping rows other workers
hold), then lock the payment row. Every transaction takes locks in that same order, so workers
cannot deadlock. The job runs inside a savepoint: on failure only the business changes are rolled
back, and the retry bookkeeping is still committed.

## Known limitations (good interview talking points)

- Single currency per payment; no FX.
- No partial captures (Indian gateways mostly capture in full).
- The DLQ is reviewed through the admin API; a real team would add an alert on `payledger_outbox_dead > 0`.
