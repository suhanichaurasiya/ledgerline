-- Double-entry rule: each entry's postings must sum to zero.
select entry_id, sum(amount_cents) as imbalance_cents
from {{ ref('fct_journal_postings') }}
group by entry_id
having sum(amount_cents) <> 0
