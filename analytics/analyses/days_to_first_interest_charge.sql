-- How long after a card's first purchase it was first charged interest,
-- by payer segment (FIRST_VALUE / MIN window functions).
with firsts as (
    select distinct
        card_id,
        min(effective_date) filter (where event_type = 'purchase')
            over (partition by card_id) as first_purchase,
        min(effective_date) filter (where event_type = 'interest')
            over (partition by card_id) as first_interest
    from {{ ref('fct_card_transactions') }}
)

select
    c.payer_segment,
    count(*) as cards,
    count(f.first_interest) as cards_charged_interest,
    round(avg(f.first_interest - f.first_purchase), 1) as avg_days_to_first_interest
from firsts as f
inner join {{ ref('dim_cards') }} as c using (card_id)
group by c.payer_segment
order by c.payer_segment
