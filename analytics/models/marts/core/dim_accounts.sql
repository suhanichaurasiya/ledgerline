select
    account_name,
    account_type,
    account_kind,
    card_id,
    -- +1 if a debit increases this account's normal balance, -1 if a credit does
    case when account_type in ('asset', 'expense') then 1 else -1 end as normal_balance_sign,
    opened_at
from {{ ref('stg_ledgerline__accounts') }}
