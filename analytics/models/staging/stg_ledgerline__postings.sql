with source as (
    select * from {{ source('ledgerline', 'postings') }}
)

select
    entry_id::text || '-' || line::text as posting_id,
    entry_id,
    line as posting_line,
    account as account_name,
    amount as amount_cents
from source
