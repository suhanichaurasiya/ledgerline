# Ledgerline

[![CI](https://github.com/YOUR_GITHUB_USERNAME/ledgerline/actions/workflows/ci.yml/badge.svg)](https://github.com/YOUR_GITHUB_USERNAME/ledgerline/actions/workflows/ci.yml)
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
- **Typed and linted.** `mypy --strict` and `ruff` run in CI on Python 3.11–3.13.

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
git clone https://github.com/YOUR_GITHUB_USERNAME/ledgerline.git
cd ledgerline
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

pytest                      # run the test suite
python -m ledgerline.demo   # simulate 3 billing cycles
uvicorn ledgerline.api:app --reload   # API docs at http://localhost:8000/docs
```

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

## Design decisions and simplifications

- **In-memory storage.** The ledger is append-only and the interface is small, so a Postgres-backed implementation could swap in behind the same `Ledger` API (see Roadmap).
- **Simulated clock.** `advance(days)` runs end-of-day processing, which makes billing behavior that depends on time deterministic and testable.
- **Interest on grace loss** starts the day after a missed full payment. Real issuers often charge interest back to the transaction date. I left that out on purpose to keep the model readable.
- **One APR.** Real cards have separate purchase, cash-advance, and promo APRs.

## Roadmap

- [ ] PostgreSQL persistence with serializable transactions
- [ ] Multiple balance segments (purchase / cash advance / 0% promo APR)
- [ ] Payment allocation rules (CARD Act: excess goes to the highest APR first)
- [ ] Event log + webhooks for statement and delinquency events
- [ ] Dockerfile and deployed demo

## Project layout

```
src/ledgerline/
  ledger.py    double-entry ledger, idempotency, trial balance
  card.py      card engine: auths, interest, statements, fees
  api.py       FastAPI REST layer
  demo.py      3-cycle CLI simulation
tests/
  test_ledger.py      ledger unit tests
  test_card.py        card lifecycle and billing math
  test_properties.py  Hypothesis invariant tests
  test_api.py         HTTP end-to-end
```

## License

MIT
