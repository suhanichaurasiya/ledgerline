# Ledgerline

[![CI](https://github.com/suhanichaurasiya/ledgerline/actions/workflows/ci.yml/badge.svg)](https://github.com/suhanichaurasiya/ledgerline/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)
![License](https://img.shields.io/badge/license-MIT-green)

**A double-entry credit card ledger engine.** It covers authorizations and holds, daily interest accrual, monthly statements, minimum payments, late fees, and grace periods, all built on balanced journal entries and served through a REST API.

I built it to learn how card issuers keep money correct: every cent can be traced, the books always balance, and retrying a request never double-charges.

## Highlights

- **Double-entry accounting.** Every money movement is a journal entry whose postings sum to zero. The ledger rejects unbalanced entries, so a bug fails loudly and never corrupts balances silently.
- **Integer cents, no floats.** Interest accrues in `Decimal` at full precision and posts with banker's rounding (`ROUND_HALF_EVEN`).
- **Idempotency everywhere.** Authorizations, captures, refunds, payments, and fees are safe to retry. Reusing a key with a different payload raises an error.
- **Realistic card lifecycle.**
  - Auth → hold → capture (full or partial) / void → refund
  - Daily periodic rate = APR / 365, accrued every day, posted at statement close
  - Grace period: pay the statement balance in full by the due date and you're charged no interest
  - Minimum payment = `max($25, 1% of balance + interest + fees)`, capped at the balance
  - Late fees capped at the minimum due, in line with the CARD Act limit
- **Property-based testing.** [Hypothesis](https://hypothesis.readthedocs.io/) runs hundreds of random operation sequences and checks invariants after every step: the trial balance is 0, refunds never exceed captures, available credit never goes negative, and every statement reconciles and chains to the next.
- **PostgreSQL persistence the database itself protects.** The journal is stored in Postgres, and the schema enforces the ledger rules even if the app has a bug: a deferred constraint trigger rejects any entry whose postings don't sum to zero, triggers make the journal append-only, and idempotency keys are `UNIQUE`. Writes run in `SERIALIZABLE` transactions with retry and backoff.
- **Built to be operated.** Docker image (multi-stage, non-root, healthcheck), `docker compose` stack, liveness and readiness probes, Prometheus metrics with alert rules, JSON logs with request IDs, and automatic reconnect after a database outage.
- **Analytics layer in dbt.** [`analytics/`](analytics/) models the raw journal into a star schema (card facts, daily balances, monthly issuer KPIs) and runs 52 data tests. The tests include re-checking the double-entry rules and reconciling every card's balance to the cent on each build. See the [analytics README](analytics/README.md).
- **Typed and linted.** `mypy --strict` and `ruff` run in CI on Python 3.11–3.13, and CI runs the Postgres tests against a real database plus a Docker smoke test that restarts the API and checks nothing was lost.

## Architecture

```mermaid
flowchart LR
    Client -->|REST + Idempotency-Key| API[FastAPI layer]
    API --> Card[CreditCard engine]
    Card -->|holds| Memo[(Authorizations<br/>memo only)]
    Card -->|balanced entries| Ledger[(Double-entry Ledger)]
    Card -->|daily accrual| Interest[Interest accrual<br/>Decimal]
    Interest -->|posted at cycle close| Ledger
    Card --> Stmt[Statements<br/>min payment · due date]
    Ledger -->|SERIALIZABLE writes| PG[(PostgreSQL<br/>append-only journal)]
    API -->|/metrics| Prom[Prometheus + alerts]
```

### Chart of accounts

| Account | Type | Meaning |
|---|---|---|
| `card:{id}:receivable` | Asset | What the cardholder owes |
| `system:merchant_settlement` | Liability | What the issuer owes merchants |
| `system:cash` | Asset | Payments received |
| `system:interest_income` | Income | Interest earned |
| `system:fee_income` | Income | Fees earned |

### How each event posts

| Event | Debit | Credit |
|---|---|---|
| Purchase captured | receivable | merchant_settlement |
| Refund | merchant_settlement | receivable |
| Payment | cash | receivable |
| Interest charged | receivable | interest_income |
| Late fee | receivable | fee_income |

Authorizations don't post to the ledger. They're holds that reduce **available credit** (`limit − balance − pending holds`) until they're captured or voided, which matches how real card networks separate auth from settlement.

## Quickstart

```bash
git clone https://github.com/suhanichaurasiya/ledgerline.git
cd ledgerline
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,postgres]"

pytest                      # run the test suite (Postgres tests skip without a database)
LEDGERLINE_TEST_DATABASE_URL=postgresql://localhost/ledgerline_test pytest   # include them
python -m ledgerline.demo   # simulate 3 billing cycles
uvicorn ledgerline.api:app --reload   # API docs at http://localhost:8000/docs
```

### Run with Docker and PostgreSQL

```bash
docker compose up -d --build --wait            # API on :8000, Postgres with a named volume
./scripts/smoke_test.sh --check-restart        # money flow, then restart the API and verify the books
docker compose --profile monitoring up -d      # add Prometheus on :9090 with the alert rules
docker compose down -v                         # stop and delete the data volume
```

Without `DATABASE_URL` the API runs fully in memory, which is what the tests and demo use. Set `DATABASE_URL=postgresql://...` to persist the journal.

### Demo output

```
Cycle 2: pay only the minimum -> grace period is lost, interest starts

  Statement 2026-01-31 -> 2026-03-01
    Opening balance           $1,187.33
    Purchases            +       $52.10
    Payments & credits   -       $25.00
    Interest             +        $4.16
    Fees                 +        $0.00
    Closing balance           $1,218.59
    Minimum due 2026-03-26        $25.00

Cycle 3: miss the payment entirely -> late fee + more interest

  Statement 2026-03-02 -> 2026-03-31
    Opening balance           $1,218.59
    Interest             +       $25.12
    Fees                 +       $25.00
    Closing balance           $1,268.71
    Minimum due 2026-04-25        $62.81

Trial balance: 0 (always 0)
```

### API example

```bash
# open a card with a $1,000 limit
curl -X POST localhost:8000/cards -H 'content-type: application/json' \
     -d '{"credit_limit": 100000}'

# authorize $6.50 (safe to retry with the same key)
curl -X POST localhost:8000/cards/$CARD/authorizations \
     -H 'content-type: application/json' -H 'Idempotency-Key: order-123' \
     -d '{"merchant": "Coffee", "amount": 650}'

# capture it, fast-forward a billing cycle, check the books
curl -X POST localhost:8000/cards/$CARD/authorizations/$AUTH/capture
curl -X POST localhost:8000/cards/$CARD/advance -H 'content-type: application/json' -d '{"days": 30}'
curl localhost:8000/ledger/trial-balance     # {"total": 0, "balanced": true}
```

| Status | Meaning |
|---|---|
| `402` | Declined (e.g. `insufficient_credit`) |
| `409` | Invalid state transition (e.g. capturing a voided auth) |
| `422` | Request validation failed |

## Operations

### Health checks

| Endpoint | Meaning | Used by |
|---|---|---|
| `GET /health` | Liveness: the process is up | restart policies |
| `GET /ready` | Readiness: Postgres answers **and** the trial balance is 0 (503 otherwise) | Docker `HEALTHCHECK`, load balancers |

### Metrics (`GET /metrics`)

| Metric | What it tells you |
|---|---|
| `ledgerline_http_requests_total{method,route,status}` | Traffic and error rate. Routes are templates (`/cards/{card_id}`), so labels stay bounded. |
| `ledgerline_http_request_duration_seconds` | Latency histogram for p95/p99 |
| `ledgerline_trial_balance_cents` | Must always be 0. Anything else is a correctness incident. |
| `ledgerline_store_up` | 1 if Postgres answers a health check |
| `ledgerline_journal_entries` | Entries loaded in the ledger |

[`ops/alerts.yml`](ops/alerts.yml) pages on an unbalanced ledger, a down database, or a down API, and opens a ticket for a 5xx rate above 5% or p95 latency above 500 ms.

### Failure behavior

- **Database outage:** writes return `503` with nothing half-applied (the ledger writes to Postgres before touching memory), `/ready` fails, `/health` stays up, and the store reconnects by itself when the database returns.
- **Concurrent writers:** `SERIALIZABLE` transactions retry serialization conflicts with exponential backoff. The `UNIQUE` idempotency key stops a second process from double-posting the same request.
- **Restart:** the journal is replayed on startup and the trial balance is checked before the API reports ready.

Every request gets an `X-Request-ID` (echoed if you send one) and a JSON log line with route, status, and duration.

## Design decisions and simplifications

- **What's durable.** The journal, meaning every cent that moved, is stored in Postgres and survives restarts. Card lifecycle state (pending holds, the billing clock, statement history) is still in memory. Persisting it is the next roadmap item.
- **One writer process.** The API keeps balances in memory and is meant to run as a single replica. Database constraints are the backstop if a second writer ever appears.
- **Simulated clock.** `advance(days)` runs end-of-day processing, which makes billing behavior that depends on time deterministic and testable.
- **Interest on grace loss** starts the day after a missed full payment. Real issuers often charge interest back to the transaction date. I left that out on purpose to keep the model readable.
- **One APR.** Real cards have separate purchase, cash-advance, and promo APRs.

## Roadmap

- [x] PostgreSQL persistence with serializable transactions
- [ ] Persist card lifecycle state (holds, billing clock, statements)
- [ ] Multiple balance segments (purchase / cash advance / 0% promo APR)
- [ ] Payment allocation rules (CARD Act: excess goes to the highest APR first)
- [ ] Event log + webhooks for statement and delinquency events
- [x] Dockerfile, compose stack, health checks, metrics, and alerts
- [x] dbt analytics layer with dimensional models and data quality tests
- [ ] Deployed demo

## Project layout

```
src/ledgerline/
  ledger.py    double-entry ledger, idempotency, trial balance
  card.py      card engine: auths, interest, statements, fees
  api.py            FastAPI REST layer, health and readiness probes
  postgres.py       PostgreSQL journal store, schema, retries, reconnect
  observability.py  Prometheus metrics, JSON logs, request IDs
  demo.py           3-cycle CLI simulation
tests/
  test_ledger.py         ledger unit tests
  test_card.py           card lifecycle and billing math
  test_properties.py     Hypothesis invariant tests
  test_api.py            HTTP end-to-end
  test_postgres.py       durability and database-enforced invariants
  test_observability.py  metrics, request IDs, outage handling
ops/
  prometheus.yml   scrape config
  alerts.yml       alert rules
scripts/
  smoke_test.sh    end-to-end check against a running stack
analytics/         dbt project: staging -> core star schema -> finance marts
  scripts/generate_journal.py  simulates a card portfolio into Postgres
  models/          staging, core (dims + facts), finance (monthly KPIs)
  tests/           accounting-rule and reconciliation tests
  analyses/        example window-function queries
Dockerfile
docker-compose.yml
```

## License

MIT
