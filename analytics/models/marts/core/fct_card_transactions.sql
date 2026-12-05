-- Grain: one row per journal entry that touches a cardholder's account.
-- amount_cents is the change in what the cardholder owes
-- (purchases, interest, and fees are positive; payments and refunds are negative).
with card_postings as (
    select
        entry_id,
        entry_seq,
        card_id,
        effective_date,
        event_type,
        merchant,
        amount_cents
    from {{ ref('fct_journal_postings') }}
    where card_id is not null
)

select
    entry_id,
    card_id,
    effective_date,
    entry_seq,
    event_type,
    merchant,
    amount_cents,
    row_number() over card_order as card_event_number,
    sum(amount_cents) over (
        card_order rows between unbounded preceding and current row
    ) as running_balance_cents,
    effective_date - lag(effective_date) over (
        partition by card_id, event_type order by effective_date, entry_seq
    ) as days_since_prev_same_event
from card_postings
window card_order as (partition by card_id order by effective_date, entry_seq)
