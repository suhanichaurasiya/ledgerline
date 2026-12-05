with card_accounts as (
    select card_id, account_name as receivable_account, opened_at
    from {{ ref('stg_ledgerline__accounts') }}
    where account_kind = 'card_receivable'
),

activity as (
    select
        card_id,
        min(effective_date) as first_activity_date,
        max(effective_date) as last_activity_date,
        count(*) filter (where event_type = 'purchase') as lifetime_purchases,
        count(*) filter (where event_type = 'interest') as interest_charges,
        count(*) filter (where event_type = 'late_fee') as late_fees
    from {{ ref('fct_card_transactions') }}
    group by card_id
)

select
    c.card_id,
    c.receivable_account,
    c.opened_at,
    a.first_activity_date,
    a.last_activity_date,
    coalesce(a.lifetime_purchases, 0) as lifetime_purchases,
    -- How the cardholder behaves: never charged interest, revolves a balance,
    -- or has missed a minimum payment.
    case
        when coalesce(a.late_fees, 0) > 0 then 'late_payer'
        when coalesce(a.interest_charges, 0) > 0 then 'revolver'
        else 'transactor'
    end as payer_segment
from card_accounts as c
left join activity as a using (card_id)
