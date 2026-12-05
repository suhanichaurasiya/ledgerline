-- The whole ledger must net to zero.
select sum(amount_cents) as trial_balance_cents
from {{ ref('stg_ledgerline__postings') }}
having sum(amount_cents) <> 0
