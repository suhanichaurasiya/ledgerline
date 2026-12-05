-- Grain: one row per card per day, from the card's first activity to the
-- last day in the journal, including days with no activity.
with daily_net as (
    select card_id, effective_date as date_day, sum(amount_cents) as net_change_cents
    from {{ ref('fct_card_transactions') }}
    group by card_id, effective_date
),

card_days as (
    select c.card_id, d.date_day, d.month_start
    from {{ ref('dim_cards') }} as c
    inner join {{ ref('dim_date') }} as d
        on d.date_day >= c.first_activity_date
)

select
    cd.card_id || '|' || cd.date_day::text as card_day_id,
    cd.card_id,
    cd.date_day,
    cd.month_start,
    coalesce(n.net_change_cents, 0) as net_change_cents,
    sum(coalesce(n.net_change_cents, 0)) over (
        partition by cd.card_id order by cd.date_day
        rows between unbounded preceding and current row
    ) as balance_cents
from card_days as cd
left join daily_net as n using (card_id, date_day)
