-- Grain: one row per month. Portfolio KPIs a card issuer's finance team tracks.
with monthly as (
    select
        month_start,
        count(*) filter (where purchase_count > 0) as active_cards,
        count(*) filter (where closing_balance_cents > 0) as cards_with_balance,
        count(*) filter (where is_revolving) as revolving_cards,
        count(*) filter (where had_late_fee) as late_fee_cards,
        sum(purchases_cents) as purchase_volume_cents,
        sum(interest_cents) as interest_income_cents,
        sum(late_fees_cents) as fee_income_cents,
        sum(closing_balance_cents) as receivables_cents
    from {{ ref('card_monthly_activity') }}
    group by month_start
)

select
    month_start,
    active_cards,
    cards_with_balance,
    revolving_cards,
    late_fee_cards,
    {{ cents_to_dollars('purchase_volume_cents') }} as purchase_volume_usd,
    {{ cents_to_dollars('interest_income_cents') }} as interest_income_usd,
    {{ cents_to_dollars('fee_income_cents') }} as fee_income_usd,
    {{ cents_to_dollars('receivables_cents') }} as receivables_usd,
    round(100.0 * revolving_cards / nullif(cards_with_balance, 0), 1) as revolve_rate_pct,
    {{ cents_to_dollars(
        'sum(purchase_volume_cents) over (order by month_start rows between unbounded preceding and current row)'
    ) }} as cumulative_purchase_volume_usd
from monthly
