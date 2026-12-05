-- Grain: one row per card per month.
with activity as (
    select
        card_id,
        date_trunc('month', effective_date)::date as month_start,
        coalesce(sum(amount_cents) filter (where event_type = 'purchase'), 0) as purchases_cents,
        count(*) filter (where event_type = 'purchase') as purchase_count,
        coalesce(-sum(amount_cents) filter (where event_type = 'refund'), 0) as refunds_cents,
        coalesce(-sum(amount_cents) filter (where event_type = 'payment'), 0) as payments_cents,
        coalesce(sum(amount_cents) filter (where event_type = 'interest'), 0) as interest_cents,
        coalesce(sum(amount_cents) filter (where event_type = 'late_fee'), 0) as late_fees_cents
    from {{ ref('fct_card_transactions') }}
    group by 1, 2
),

month_end_balance as (
    -- The balance on the last day of each month we have data for
    select distinct on (card_id, month_start)
        card_id, month_start, balance_cents as closing_balance_cents
    from {{ ref('fct_card_daily_balances') }}
    order by card_id, month_start, date_day desc
),

combined as (
    select
        b.card_id,
        b.month_start,
        coalesce(a.purchases_cents, 0) as purchases_cents,
        coalesce(a.purchase_count, 0) as purchase_count,
        coalesce(a.refunds_cents, 0) as refunds_cents,
        coalesce(a.payments_cents, 0) as payments_cents,
        coalesce(a.interest_cents, 0) as interest_cents,
        coalesce(a.late_fees_cents, 0) as late_fees_cents,
        b.closing_balance_cents
    from month_end_balance as b
    left join activity as a using (card_id, month_start)
)

select
    card_id || '|' || month_start::text as card_month_id,
    *,
    lag(purchases_cents) over w as prev_month_purchases_cents,
    round(
        100.0 * (purchases_cents - lag(purchases_cents) over w)
        / nullif(lag(purchases_cents) over w, 0),
        1
    ) as purchases_mom_change_pct,
    interest_cents > 0 as is_revolving,
    late_fees_cents > 0 as had_late_fee
from combined
window w as (partition by card_id order by month_start)
