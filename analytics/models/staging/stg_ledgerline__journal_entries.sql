with source as (
    select * from {{ source('ledgerline', 'journal_entries') }}
)

select
    id as entry_id,
    seq as entry_seq,
    effective as effective_date,
    description,
    case
        when description like 'Purchase at %' then 'purchase'
        when description like 'Refund from %' then 'refund'
        when description = 'Payment received' then 'payment'
        when description = 'Interest charge' then 'interest'
        when description = 'Late payment fee' then 'late_fee'
        else 'other'
    end as event_type,
    case
        when description like 'Purchase at %' then substr(description, length('Purchase at ') + 1)
        when description like 'Refund from %' then substr(description, length('Refund from ') + 1)
    end as merchant,
    idempotency_key,
    created_at as recorded_at
from source
