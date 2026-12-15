#!/usr/bin/env bash
# End-to-end smoke test of the real Docker stack:
#   build images -> start postgres, migrations, API, 2 workers, Prometheus, Grafana
#   -> fire chaos traffic -> wait for the queue to drain -> verify books -> reconcile.
# Used by CI on every push; also runs locally (Linux, macOS, or Git Bash on Windows).
#
#   PAYMENTS=3000 ./scripts/smoke_test.sh
set -euo pipefail

PAYMENTS="${PAYMENTS:-2000}"
API="http://localhost:8000"
OUT="out/smoke"

[ -f .env ] || cp .env.example .env
set -a
# shellcheck source=/dev/null
source .env
set +a
export DATABASE_URL="postgresql+psycopg://payledger:${POSTGRES_PASSWORD}@localhost:${POSTGRES_HOST_PORT:-5433}/payledger"

log() { printf '\n==> %s\n' "$*"; }

wait_for() {  # wait_for <description> <seconds> <command...>
  local what="$1" secs="$2"; shift 2
  for _ in $(seq 1 "$secs"); do
    if "$@" >/dev/null 2>&1; then echo "$what: ready"; return 0; fi
    sleep 1
  done
  echo "$what: NOT ready after ${secs}s" >&2
  docker compose ps >&2
  docker compose logs --tail 50 >&2
  return 1
}

log "Building and starting the stack"
docker compose up -d --build

wait_for "API health" 120 curl -fsS "$API/healthz"
wait_for "Prometheus" 60 curl -fsS http://localhost:9090/-/ready
wait_for "Grafana" 90 curl -fsS http://localhost:3000/api/health

workers=$(docker compose ps --status running --format '{{.Service}}' | grep -c '^worker$' || true)
echo "running workers: $workers"
[ "$workers" -ge 2 ] || { echo "expected 2 workers" >&2; exit 1; }

log "Sending chaos traffic ($PAYMENTS payments)"
python -m simulator send --url "$API/webhooks/gateway" --payments "$PAYMENTS" \
  --settlement-mismatch-rate 0.01 --out "$OUT"

log "Waiting for workers to drain the queue"
drained() {
  curl -fsS -H "Authorization: Bearer $ADMIN_TOKEN" "$API/admin/outbox" | grep -q '"pending":0'
}
wait_for "Outbox drained" 300 drained
curl -fsS -H "Authorization: Bearer $ADMIN_TOKEN" "$API/admin/outbox"; echo

log "Verifying every payment and the ledger"
python -m simulator verify --expected "$OUT/expected.json"

log "Reconciling the settlement file (1% mismatches injected, so exit code 1 is expected)"
set +e
python -m payledger.recon --settlement "$OUT/settlement.csv" --out "$OUT/recon_report.csv" --post
recon_exit=$?
set -e
mismatches=$(grep -c ',mismatch,' "$OUT/recon_report.csv" || true)
echo "recon exit=$recon_exit mismatches=$mismatches"
[ "$recon_exit" -eq 1 ] && [ "$mismatches" -gt 0 ] || { echo "reconciliation did not catch the injected errors" >&2; exit 1; }

log "Checking monitoring"
targets=$(curl -fsS http://localhost:9090/api/v1/targets)
up=$(echo "$targets" | grep -o '"health":"up"' | wc -l)
echo "Prometheus targets up: $up (API + 2 workers expected)"
[ "$up" -ge 3 ] || { echo "$targets" >&2; exit 1; }
curl -fsS -u "admin:${GRAFANA_PASSWORD}" "http://localhost:3000/api/dashboards/uid/payledger" >/dev/null
echo "Grafana dashboard provisioned"

log "PASS"
cat "$OUT/send_stats.json"
