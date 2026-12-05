# Ledgerline Analytics (dbt)

A dbt project that turns Ledgerline's raw double-entry journal into tested, documented tables a card issuer's analysts and finance team can query directly.

The API writes three normalized tables (`accounts`, `journal_entries`, `postings`). They're good for keeping money correct but awkward to analyze. This project models them into a star schema with card-level facts, daily balances, and monthly portfolio KPIs, and it checks the ledger's accounting rules again from the data side on every build.

## Lineage

```mermaid
flowchart LR
    subgraph raw[public: written by the API]
        A[(accounts)]
        J[(journal_entries)]
        P[(postings)]
    end
    subgraph staging[staging: views]
        SA[stg_ledgerline__accounts]
        SJ[stg_ledgerline__journal_entries]
        SP[stg_ledgerline__postings]
    end
    subgraph core[core: star schema]
        DA[dim_accounts]
        DC[dim_cards]
        DD[dim_date]
        FP[fct_journal_postings]
        FT[fct_card_transactions]
        FB[fct_card_daily_balances]
    end
    subgraph finance[finance: reporting marts]
        CM[card_monthly_activity]
        KPI[issuer_monthly_kpis]
    end
    A --> SA --> DA
    J --> SJ
    P --> SP
    SJ --> DD
    SP & SJ & DA --> FP --> FT
    FT --> DC
    DC & DD & FT --> FB
    FT & FB --> CM --> KPI
```

## Models

| Layer | Model | Grain | What it adds |
|---|---|---|---|
| staging | `stg_ledgerline__accounts` | account | Card ID parsed from `card:{id}:receivable`, account kind |
| staging | `stg_ledgerline__journal_entries` | journal entry | Event type (purchase, refund, payment, interest, late_fee) and merchant parsed from the description |
| staging | `stg_ledgerline__postings` | posting line | Renamed columns and a surrogate key |
| core | `dim_accounts` | account | Normal-balance direction (+1 debit-normal, −1 credit-normal) |
| core | `dim_cards` | card | Lifetime activity and a **payer segment**: transactor, revolver, or late_payer |
| core | `dim_date` | day | Date spine covering the whole journal |
| core | `fct_journal_postings` | posting | Every debit and credit joined to its entry and account |
| core | `fct_card_transactions` | card event | **Running balance** (`SUM() OVER`), event number (`ROW_NUMBER()`), days since the previous event of the same type (`LAG()`) |
| core | `fct_card_daily_balances` | card × day | End-of-day balance carried forward over days with no activity |
| finance | `card_monthly_activity` | card × month | Purchases, payments, interest, fees, closing balance, and month-over-month spend change (`LAG()`) |
| finance | `issuer_monthly_kpis` | month | Active cards, purchase volume, interest and fee income, receivables, revolve rate, cumulative volume |

## Data quality tests

`dbt build` runs 52 tests. A failing test stops the build before bad data reaches the reporting tables.

- **Schema tests:** primary keys are unique and not null, foreign keys resolve (`relationships`), and enums stay in their allowed values (`accepted_values`). A new kind of journal description fails the build instead of being silently labeled "other."
- **Accounting rules, checked again in SQL:**
  - `assert_every_journal_entry_balances`: every entry's postings sum to zero
  - `assert_trial_balance_is_zero`: the whole ledger nets to zero
  - `assert_card_balances_reconcile`: each card's running balance, daily balance, and raw ledger balance agree to the cent
  - `assert_transactors_never_charged_interest`: cards paid in full never see interest (the grace-period rule)
- **Sign check:** purchases, interest, and fees increase what the cardholder owes; payments and refunds decrease it.

## Run it

```bash
docker compose up -d db                       # from the repo root
pip install -e ".[postgres]" "dbt-core~=1.12.0" "dbt-postgres~=1.10.0"
cd analytics
python scripts/generate_journal.py --reset     # 60 cards x 180 days through the real engine
dbt build                                     # models + tests
dbt docs generate && dbt docs serve           # browsable docs and lineage graph
```

`scripts/generate_journal.py` runs a portfolio of cards through the actual `CreditCard` engine with three cardholder behaviors: pays in full, pays the minimum, and sometimes misses the minimum. The output is about 4,000 balanced journal entries with real interest and late fees. Connection settings live in `profiles.yml` and can be overridden with `DBT_HOST`, `DBT_USER`, `DBT_PASSWORD`, and `DBT_DBNAME`.

## Example analyses

`analyses/` holds ad hoc queries that dbt compiles but doesn't build:

- `top_merchants_by_month.sql`: top 3 merchants by volume each month (`RANK()`)
- `days_to_first_interest_charge.sql`: days from a card's first purchase to its first interest charge, by payer segment

Sample output from the simulated portfolio:

| payer_segment | cards | cards_charged_interest | avg_days_to_first_interest |
|---|---|---|---|
| late_payer | 16 | 16 | 48.3 |
| revolver | 24 | 24 | 47.0 |
| transactor | 20 | 0 | |
