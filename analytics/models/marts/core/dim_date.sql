with bounds as (
    select min(effective_date) as first_day, max(effective_date) as last_day
    from {{ ref('stg_ledgerline__journal_entries') }}
)

select
    day::date as date_day,
    date_trunc('month', day)::date as month_start,
    (date_trunc('month', day) + interval '1 month - 1 day')::date as month_end,
    extract(isodow from day)::int as iso_day_of_week,
    extract(isodow from day) in (6, 7) as is_weekend
from bounds,
    generate_series(first_day, last_day, interval '1 day') as day
