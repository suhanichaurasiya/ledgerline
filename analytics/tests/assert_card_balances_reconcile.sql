-- Each card's final running balance, final daily balance, and raw ledger
-- balance must all agree to the cent.
with ledger as (
    select a.card_id, sum(p.amount_cents) as ledger_balance_cents
    from {{ ref('stg_ledgerline__postings') }} as p
    inner join {{ ref('stg_ledgerline__accounts') }} as a using (account_name)
    where a.card_id is not null
    group by a.card_id
),

running as (
    select distinct on (card_id) card_id, running_balance_cents
    from {{ ref('fct_card_transactions') }}
    order by card_id, card_event_number desc
),

daily as (
    select distinct on (card_id) card_id, balance_cents as daily_balance_cents
    from {{ ref('fct_card_daily_balances') }}
    order by card_id, date_day desc
)

select *
from ledger
full outer join running using (card_id)
full outer join daily using (card_id)
where ledger_balance_cents is distinct from running_balance_cents
    or ledger_balance_cents is distinct from daily_balance_cents
