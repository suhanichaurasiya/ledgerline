-- Grain: one row per posting (debit or credit line) in the journal.
select
    p.posting_id,
    p.entry_id,
    e.entry_seq,
    e.effective_date,
    e.event_type,
    e.merchant,
    p.account_name,
    a.account_type,
    a.card_id,
    p.amount_cents
from {{ ref('stg_ledgerline__postings') }} as p
inner join {{ ref('stg_ledgerline__journal_entries') }} as e using (entry_id)
inner join {{ ref('dim_accounts') }} as a using (account_name)
