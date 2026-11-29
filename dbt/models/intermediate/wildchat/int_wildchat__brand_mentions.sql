{{ config(order_by='(category, brand, conversation_id, turn_index)') }}

-- One row per assistant reply to a user message the LLM classifier judged commercial in
-- one of the four panel categories, × each tracked brand of that category (SPEC §6,
-- §8.3), within the per-user cap. Every brand gets a row, mentioned or not, so mention
-- rates have their denominator here.
with
    asked as (
        -- Qualified names: in ClickHouse a select alias would shadow the column in WHERE.
        select t.conversation_id as conversation_id, t.turn_index as turn_index,
               assumeNotNull(m.category) as category, t.hashed_ip as hashed_ip
        from {{ ref('int_wildchat__commercial_turns') }} as t
        inner join {{ ref('int_wildchat__intent_llm') }} as m
            on m.conversation_id = t.conversation_id and m.turn_index = t.turn_index
        where t.in_user_cap and t.is_llm_candidate and m.is_commercial
          and m.category in ('laptops', 'cars', 'graphics_cards', 'smartphones')
    ),
    replies as (
        select a.conversation_id as conversation_id, r.turn_index as turn_index,
               a.turn_index as question_turn_index, a.category as category,
               a.hashed_ip as hashed_ip, r.content as content
        from asked as a
        inner join (
            -- Read only the replies needed, not all 4.7M messages.
            select conversation_id, turn_index, content
            from {{ ref('stg_wildchat__turns') }}
            where role = 'assistant' and conversation_id in (select conversation_id from asked)
        ) as r on r.conversation_id = a.conversation_id and r.turn_index = a.turn_index + 1
    ),
    brand_patterns as (
        select category, brand, groupArray(pattern) as patterns
        from {{ ref('brands') }}
        group by category, brand
    )

select
    r.conversation_id as conversation_id,
    r.turn_index as turn_index,
    r.question_turn_index as question_turn_index,
    r.category as category,
    b.brand as brand,
    r.hashed_ip as hashed_ip,
    arrayExists(p -> match(r.content, p), b.patterns) as mentioned
from replies as r
inner join brand_patterns as b on b.category = r.category
