{#- Filter push-down would run the 400 brand regexes on every user message before
    the join narrows them to a few hundred, which exceeds the memory limit. -#}
{{ config(
    order_by='(category, conversation_id, turn_index)',
    query_settings={'query_plan_filter_push_down': 0, 'enable_optimize_predicate_expression': 0}
) }}

-- Candidate panel prompts (SPEC §8.5), one row per user message: English, 5–40 words,
-- passed by the prefilter and judged commercial in one of the four panel categories by
-- the LLM classifier (int_wildchat__intent_llm), naming no tracked brand of any category. Opening
-- messages and later ones both count, but a later message that visibly leans on the
-- conversation ("what about…", "the one you mentioned") is left out; reading the drawn
-- prompts in session 6 catches the rest. At most one per user per category, and
-- near-duplicates (identical after lowercasing and dropping punctuation) collapse to one.
-- Session 6 draws the panel prompts at random from these rows.
with
    eligible as (
        -- Qualified names: in ClickHouse a select alias would shadow the column in WHERE.
        select t.conversation_id as conversation_id, t.turn_index as turn_index,
               t.is_first_message as is_first_message,
               assumeNotNull(m.category) as category, t.hashed_ip as hashed_ip
        from {{ ref('int_wildchat__commercial_turns') }} as t
        inner join {{ ref('int_wildchat__intent_llm') }} as m
            on m.conversation_id = t.conversation_id and m.turn_index = t.turn_index
        where t.is_llm_candidate and t.n_words between 5 and 40
          and m.is_commercial and m.category in ('laptops', 'cars', 'graphics_cards', 'smartphones')
    ),
    -- Read only the few hundred eligible texts, not all 4.7M messages.
    texts as (
        select conversation_id, turn_index, content
        from {{ ref('stg_wildchat__turns') }}
        where role = 'user'
          and (conversation_id, turn_index) in (select conversation_id, turn_index from eligible)
    ),
    joined as (
        select e.conversation_id as conversation_id, e.turn_index as turn_index,
               e.is_first_message as is_first_message, e.category as category,
               e.hashed_ip as hashed_ip, x.content as content,
               trim(replaceRegexpAll(lower(x.content), '[^a-z0-9]+', ' ')) as normalized
        from eligible as e
        inner join texts as x
            on x.conversation_id = e.conversation_id and x.turn_index = e.turn_index
    ),
    standalone as (
        select *
        from joined
        where is_first_message or not match(lower(content),
            -- Openers and phrases that point back at earlier messages.
            '^\\s*(?:and|also|but|so|ok|okay|thanks|thank you|what about|how about|same|now|then|great|cool|yes|no)\\b'
            || '|\\b(?:the above|above|you mentioned|you said|you suggested|you recommended|you listed|those|these|that one|this one|first one|second one|from (?:the|your|this) list|option \\d)\\b')
    ),
    unbranded as (
        select *
        from standalone
        where not arrayExists(p -> match(content, p),
                              (select groupArray(pattern) from {{ ref('brands') }}))
    ),
    -- Fixed pseudo-random order: one per normalized text, then one per user and category.
    deduped as (
        select *, row_number() over (
            partition by category, normalized
            order by cityHash64(conversation_id, turn_index)) as text_rank
        from unbranded
    ),
    per_user as (
        select *, row_number() over (
            partition by category, hashed_ip
            order by cityHash64(conversation_id, turn_index)) as user_rank
        from deduped
        where text_rank = 1
    )

select
    conversation_id,
    turn_index,
    is_first_message,
    category,
    hashed_ip,
    length(splitByWhitespace(content)) as n_words,
    cityHash64(conversation_id, turn_index) as draw_key
from per_user
where user_rank = 1
