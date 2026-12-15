# PayLedger

**Payment webhook processing that never double-credits a customer, with a double-entry ledger
the database itself keeps balanced.**

Payment gateways (Razorpay, Stripe, Cashfree and others) notify merchants through webhooks, and
those webhooks are messy: the same event is delivered several times, events arrive out of order,
some arrive late, and anyone on the internet can send a fake one. A backend that handles this
naively ends up crediting a payment twice, missing a refund, or keeping books that don't add up.

PayLedger takes that messy stream and produces exact, auditable books.

## What it guarantees

- **Exactly-once effects.** However many times an event is delivered, it changes money once.
- **Order-independent.** A late "authorized" after "captured" is ignored, and a refund that
  arrives before its capture waits and retries.
- **Balanced books, enforced by Postgres.** A trigger rejects any journal entry whose debits
  don't equal its credits, and the ledger is append-only.
- **Forged requests rejected.** HMAC-SHA256 signatures with a replay window.
- **Nothing silently lost.** Failures retry with exponential backoff, then land in a dead-letter
  queue that operators can inspect and replay.
- **Reconciled with the bank.** A daily job compares the gateway's settlement file with the ledger,
  with a T+1 cut-off so today's captures aren't flagged as missing.

## Business impact

| Problem in a real payments team | Who it costs | What PayLedger does | Evidence (reproducible) |
|---|---|---|---|
| Duplicate webhooks credit an order twice | Finance writes off the money; support handles angry customers | Event-id dedup plus ledger idempotency keys | 0 double credits across 8,563 deliveries containing duplicates (`simulator verify`) |
| Out-of-order or late events leave orders in the wrong state | Ops manually fixes orders; customers see wrong status | State machine ignores stale events and retries early ones | 0 payments in the wrong final state with shuffled delivery |
| Forged webhook marks an unpaid order as paid | Direct fraud loss | HMAC signature with a replay window | 129 / 129 forged requests rejected |
| Books don't balance at month end | Accountants spend days finding the gap | Postgres rejects unbalanced entries; ledger is append-only | `/admin/ledger/invariants` returns `ok: true`; tests prove the DB refuses bad entries |
| Gateway under-pays a settlement and nobody notices | Silent revenue leakage | Daily reconciliation that flags every mismatch and exits non-zero for alerting | 26 / 26 injected settlement errors caught |
| A bad event blocks all processing | Every payment is delayed | Backoff retries, then a dead-letter queue with replay | Queue keeps draining; DLQ is visible in Grafana and the admin API |

In short: no lost or double-counted money, an audit trail finance can trust, and reconciliation
that runs as a scheduled job instead of manual spreadsheet work.

## Proof: the chaos run

The simulator generates realistic payment lifecycles (captures, failures, partial and full
refunds), then delivers them the way a real gateway does: with duplicates, shuffled order and
forged requests mixed in. It sends them concurrently to the running API while two workers
process the queue, then checks every payment and the whole ledger.

Result of `python -m simulator send --payments 3000` against the local stack:

| | |
|---|---|
| Payments simulated | 3,000 |
| Unique events | 6,457 |
| HTTP deliveries (with duplicates and forgeries) | 8,563 |
| Forged requests rejected (401) | 129 / 129 |
| Payments in the wrong final state | **0** |
| Unbalanced journal entries | **0** |
| Events in the dead-letter queue | **0** |
| Settlement mismatches caught by reconciliation (1% injected) | 26 / 26 |

### Performance (measured, not estimated)

Measured end to end with the simulator: HTTP request, HMAC check, validation and a durable Postgres
commit, while 2 workers process the queue at the same time. Environment: Windows laptop running
Docker Desktop, with the load generator **inside** the Docker network.

| Load | Throughput | p50 | p95 | p99 |
|---|---|---|---|---|
| 4 concurrent senders (realistic gateway traffic) | 223 req/s | 15.6 ms | 25.4 ms | 76.2 ms |
| 32 concurrent senders (stress, saturated) | 133 req/s | 158 ms | 695 ms | 1,138 ms |

The CI smoke test on a GitHub Actions Linux runner (Docker, 32 concurrent senders, 3,000 payments)
measured **280.5 req/s, p50 73 ms, p95 343 ms**, with every payment and the ledger verified afterwards.

How the bottleneck was found:

- From Windows, every request had a constant ~50 ms floor (p50 56 ms at 4 senders).
- Switching `localhost` to `127.0.0.1` didn't change it, so name resolution wasn't the cause.
- Turning off Postgres `synchronous_commit` (as a test only) changed it by only 5 ms, so disk sync wasn't the cause.
- Sending from inside Docker dropped p50 to 15.6 ms. The ~40 ms was Docker Desktop's Windows-to-VM
  network relay, not the application.

Reproduce:

```powershell
docker compose run --rm api python -m simulator send --url http://api:8000/webhooks/gateway --payments 1000 --concurrency 4 --out /tmp/perf
```

<!-- AWS numbers: add after deploying (same command, run on the EC2 instance). -->

CI runs this on every push in two ways:

- `tests/integration/test_chaos.py`: 8 concurrent senders and 4 concurrent workers against real Postgres
- `scripts/smoke_test.sh`: builds the Docker images, starts the **whole stack** (Postgres,
  migrations, API, 2 workers, Prometheus, Grafana), sends 3,000 chaotic payments over HTTP,
  verifies every payment and the ledger, runs reconciliation, and checks that monitoring is scraping

## Architecture

```mermaid
flowchart LR
    GW[Payment gateway] -->|signed webhook| API[FastAPI ingest]
    API -->|1 transaction: event + outbox row| PG[(PostgreSQL)]
    W[Workers x N] -->|FOR UPDATE SKIP LOCKED| PG
    PG --> L[Payments + double-entry ledger]
    S[Settlement file] --> R[Recon job] --> PG
    API -. metrics .-> P[Prometheus] --> G[Grafana]
```

1. **Ingest** verifies the signature, validates the payload, and stores the event plus an outbox
   row in one transaction, then returns 200 quickly. Duplicates are detected by event id.
2. **Workers** claim outbox rows with `SKIP LOCKED`, lock the payment row, run the pure state
   machine, update the payment, and post the journal entry, all in one transaction.
3. **Reconciliation** matches the settlement file row by row and moves settled money from
   `gateway_receivable` to `bank`.

Design decisions, the accounting model and the trade-offs are explained in
[docs/architecture.md](docs/architecture.md).

## Tech stack

Python 3.13 · FastAPI · PostgreSQL 16 · SQLAlchemy 2 (Core, explicit SQL) · Pydantic 2 ·
Prometheus · Grafana · Docker Compose · GitHub Actions · pytest · Ruff · AWS EC2

## Run it

### With Docker (recommended)

```powershell
copy .env.example .env
docker compose up --build
```

- API docs: http://localhost:8000/docs
- Grafana dashboard: http://localhost:3000 (admin / admin), **PayLedger** folder

Fire chaos traffic at it from another terminal:

```powershell
python -m venv .venv; .venv\Scripts\activate
pip install -r requirements-dev.txt
$env:WEBHOOK_SECRET = "dev-webhook-secret"
python -m simulator send --payments 3000 --settlement-mismatch-rate 0.01

$env:DATABASE_URL = "postgresql+psycopg://payledger:payledger@localhost:5433/payledger"
python -m simulator verify
```

Run reconciliation. It exits with code 1 if anything didn't match, so a scheduler can alert.
`--captured-before` is the settlement cut-off.

```powershell
python -m payledger.recon --settlement out\settlement.csv --out out\recon_report.csv --post
```

Or run the whole thing (stack, traffic, verification, reconciliation, monitoring checks) with one
command from Git Bash:

```bash
./scripts/smoke_test.sh
```

### Without Docker

You need PostgreSQL 16 running locally.

```powershell
$env:DATABASE_URL  = "postgresql+psycopg://postgres:postgres@localhost:5432/payledger"
$env:WEBHOOK_SECRET = "dev-webhook-secret"
$env:ADMIN_TOKEN    = "dev-admin-token"
python -m payledger.migrate
uvicorn --factory payledger.api.app:create_app --port 8000     # terminal 1
python -m payledger.worker                                       # terminal 2
```

## Tests

```powershell
# against the Docker Postgres (create the test DB once: docker compose exec postgres createdb -U payledger payledger_test)
$env:TEST_DATABASE_URL = "postgresql+psycopg://payledger:payledger@localhost:5433/payledger_test"
pytest
```

There are 50 tests:

- **Unit:** every state-machine rule, signature checks, the event schema, journal entry balancing,
  backoff and reconciliation
- **Integration** (real Postgres): API status codes, deduplication, refund-before-capture,
  duplicate refunds, the over-refund path to the DLQ and replay, retries running out, the
  database rejecting an unbalanced entry, append-only enforcement, settlement posting and the
  settlement cut-off
- **Chaos:** concurrent, duplicated, reordered and forged traffic produces exact books
  (`CHAOS_PAYMENTS=5000 pytest tests/integration/test_chaos.py` for a bigger run)

## API

| Method | Path | Purpose |
|---|---|---|
| POST | `/webhooks/gateway` | Gateway webhook (needs `X-Gateway-Signature` and `X-Gateway-Timestamp`) |
| GET | `/healthz` | Liveness and database check |
| GET | `/metrics` | Prometheus metrics |
| GET | `/admin/payments/{id}` | Payment state |
| GET | `/admin/ledger/trial-balance` | Balance of every account |
| GET | `/admin/ledger/invariants` | Proves the books are correct |
| GET | `/admin/outbox` | Queue counts |
| GET | `/admin/dlq` | Dead-letter queue |
| POST | `/admin/dlq/{id}/replay` | Re-queue a dead event after fixing its cause |

Admin endpoints need `Authorization: Bearer <ADMIN_TOKEN>`.

## Project structure

```
payledger/
  api/            FastAPI app factory and admin endpoints
  ingest/         signature check, validation, idempotent storage + outbox
  payments/       pure state machine + payment SQL
  ledger/         journal entry builders, posting, invariant checks
  outbox/         queue SQL (SKIP LOCKED) and backoff
  worker/         event processor and worker loop
  recon/          settlement reconciliation (pure logic, SQL, CLI)
  observability/  JSON logging and Prometheus metrics
  migrations/     SQL schema, including the balance and append-only triggers
simulator/        chaos traffic generator, sender and verifier
tests/            unit, integration and chaos tests
scripts/          end-to-end smoke test of the Docker stack
deploy/           Prometheus and Grafana provisioning, AWS boot and redeploy scripts
docs/             architecture and AWS deployment guide
```

## Deploy

See [docs/deploy-aws.md](docs/deploy-aws.md). One EC2 instance boots with
`deploy/aws/user-data.sh`, which installs Docker, clones the repo and starts the stack. Secrets come
from SSM Parameter Store through a least-privilege IAM role, and `deploy/aws/update.sh` redeploys
with a health check. The guide also covers HTTPS with Caddy and the move to RDS.

Live demo: `http://<your-elastic-ip>/docs` <!-- fill in after deploying -->
