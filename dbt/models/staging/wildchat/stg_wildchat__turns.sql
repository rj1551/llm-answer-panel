{#- About 4.7M messages with full text: fewer threads and smaller blocks keep the
    insert under the ClickHouse memory limit on a laptop. -#}
{{ config(
    order_by='(conversation_id, turn_index)',
    query_settings={'max_threads': 1, 'max_insert_threads': 1, 'max_block_size': 1024,
                    'preferred_block_size_bytes': 33554432, 'min_insert_block_size_rows': 0,
                    'min_insert_block_size_bytes': 67108864}
) }}

-- One row per message (a "turn" here is one message, user or assistant) of a
-- conversation inside the analysis window. Messages alternate user, assistant, so
-- exchange_index pairs each user message with the reply that follows it.
select
    conversation_id,
    turn_index,
    intDiv(turn_index + 1, 2) as exchange_index,
    tupleElement(message, 'role') as role,
    tupleElement(message, 'content') as content,
    tupleElement(message, 'turn_identifier') as turn_identifier,
    -- WildChat records a time only on assistant messages; null on user messages.
    tupleElement(message, 'timestamp') as replied_at,
    tupleElement(message, 'language') as language,
    tupleElement(message, 'redacted') as redacted
from {{ source('raw', 'wildchat_conversations') }}
array join
    conversation as message,
    arrayEnumerate(conversation) as turn_index
where {{ wildchat_in_window('timestamp') }}
