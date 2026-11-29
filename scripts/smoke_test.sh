#!/usr/bin/env bash
# End-to-end smoke test against a running Ledgerline API.
#
#   ./scripts/smoke_test.sh                     # run the money flow once
#   ./scripts/smoke_test.sh --check-restart     # also restart the API and verify durability
#
# Requires: curl, python3 (for JSON parsing), and docker compose for --check-restart.
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:8000}"
CHECK_RESTART=false
[[ "${1:-}" == "--check-restart" ]] && CHECK_RESTART=true

log()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
fail() { printf '\033[1;31mFAIL:\033[0m %s\n' "$*" >&2; exit 1; }

json() { python3 -c "import json,sys; print(json.load(sys.stdin)$1)"; }

wait_ready() {
  local tries=30
  until curl -fsS "$BASE_URL/ready" >/dev/null 2>&1; do
    (( tries-- )) || fail "API not ready at $BASE_URL"
    sleep 1
  done
}

post() { curl -fsS -X POST "$BASE_URL$1" -H 'content-type: application/json' "${@:2}"; }

entries() { curl -fsS "$BASE_URL/metrics" | awk '/^ledgerline_journal_entries /{print int($2)}'; }

log "waiting for $BASE_URL/ready"
wait_ready
before=$(entries)

log "open a card with a \$1,000 limit"
CARD=$(post /cards -d '{"credit_limit": 100000, "opened": "2026-01-01"}' | json '["id"]')

log "authorize \$6.50 twice with the same Idempotency-Key"
AUTH=$(post "/cards/$CARD/authorizations" -H 'Idempotency-Key: smoke-1' \
  -d '{"merchant": "Coffee", "amount": 650}' | json '["id"]')
RETRY=$(post "/cards/$CARD/authorizations" -H 'Idempotency-Key: smoke-1' \
  -d '{"merchant": "Coffee", "amount": 650}' | json '["id"]')
[[ "$AUTH" == "$RETRY" ]] || fail "retry created a second authorization"

log "capture, close a billing cycle, pay in full"
post "/cards/$CARD/authorizations/$AUTH/capture" >/dev/null
closing=$(post "/cards/$CARD/advance" -d '{"days": 30}' | json '[0]["closing_balance"]')
[[ "$closing" == "650" ]] || fail "expected closing balance 650, got $closing"
post "/cards/$CARD/payments" -d '{"amount": 650}' >/dev/null

log "check the books"
balanced=$(curl -fsS "$BASE_URL/ledger/trial-balance" | json '["balanced"]')
[[ "$balanced" == "True" ]] || fail "trial balance is not zero"
curl -fsS "$BASE_URL/metrics" | grep -q '^ledgerline_trial_balance_cents 0.0' \
  || fail "metrics do not report a zero trial balance"

after=$(entries)
(( after > before )) || fail "no journal entries were recorded"

if $CHECK_RESTART; then
  log "restart the API container and confirm nothing was lost"
  docker compose restart api >/dev/null
  wait_ready
  restarted=$(entries)
  [[ "$restarted" == "$after" ]] || fail "expected $after journal entries after restart, got $restarted"
  balanced=$(curl -fsS "$BASE_URL/ledger/trial-balance" | json '["balanced"]')
  [[ "$balanced" == "True" ]] || fail "books unbalanced after restart"
fi

log "smoke test passed ($after journal entries, books balanced)"
