{{ config(order_by='(last_reply_at, conversation_id)') }}

-- One row per WildChat conversation inside the analysis window. The messages
-- themselves live in stg_wildchat__turns.
select
    conversation_id,
    conversation_hash,
    model,
    -- Sub-columns: reads the reply times and array sizes, never the message text.
    conversation.timestamp[2] as first_reply_at,
    timestamp as last_reply_at,
    turn as n_exchanges,
    conversation.size0 as n_messages,
    language,
    country,
    hashed_ip,
    redacted,
    source_file
from {{ source('raw', 'wildchat_conversations') }}
where {{ wildchat_in_window('timestamp') }}
