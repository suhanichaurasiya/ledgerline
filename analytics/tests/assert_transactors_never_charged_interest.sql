-- Cards paid in full every month keep the grace period, so they should
-- never see interest. Checks the engine's grace-period logic from the data side.
select c.card_id, m.month_start, m.interest_cents
from {{ ref('dim_cards') }} as c
inner join {{ ref('card_monthly_activity') }} as m using (card_id)
where c.payer_segment = 'transactor' and m.interest_cents > 0
