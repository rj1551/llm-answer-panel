-- Flattening neither drops nor adds messages: each conversation has exactly
-- n_messages turns, numbered 1..n_messages, and n_messages = 2 × n_exchanges.
with turns as (
    select conversation_id, count() as n_turns, max(turn_index) as max_index
    from {{ ref('stg_wildchat__turns') }}
    group by conversation_id
)

select c.conversation_id, c.n_messages, c.n_exchanges, t.n_turns, t.max_index
from {{ ref('stg_wildchat__conversations') }} as c
left join turns as t on t.conversation_id = c.conversation_id
where t.n_turns != c.n_messages
   or t.max_index != c.n_messages
   or c.n_messages != 2 * c.n_exchanges
