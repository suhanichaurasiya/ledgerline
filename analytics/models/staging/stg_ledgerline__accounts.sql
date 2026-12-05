with source as (
    select * from {{ source('ledgerline', 'accounts') }}
)

select
    name as account_name,
    type as account_type,
    case
        when name like 'card:%:receivable' then 'card_receivable'
        else 'system'
    end as account_kind,
    case
        when name like 'card:%:receivable' then split_part(name, ':', 2)
    end as card_id,
    created_at as opened_at
from source
