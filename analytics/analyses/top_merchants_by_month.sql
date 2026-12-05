-- Top 3 merchants by purchase volume each month (RANK window function).
with merchant_month as (
    select
        date_trunc('month', effective_date)::date as month_start,
        merchant,
        sum(amount_cents) as volume_cents
    from {{ ref('fct_card_transactions') }}
    where event_type = 'purchase'
    group by 1, 2
)

select *
from (
    select
        *,
        rank() over (partition by month_start order by volume_cents desc) as volume_rank
    from merchant_month
) as ranked
where volume_rank <= 3
order by month_start, volume_rank
