-- Messages alternate user, assistant; only assistant messages carry a time. The
-- exchange_index pairing (user message -> its reply) depends on this.
select conversation_id, turn_index, role, replied_at
from {{ ref('stg_wildchat__turns') }}
where role != if(turn_index % 2 = 1, 'user', 'assistant')
   or (role = 'assistant' and replied_at is null)
   or (role = 'user' and replied_at is not null)
