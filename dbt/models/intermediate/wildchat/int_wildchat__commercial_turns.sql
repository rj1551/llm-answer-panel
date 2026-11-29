{#- About 1.2M English user messages, with full text read once for the regexes:
    a few threads and small blocks keep it under the laptop's ClickHouse memory limit. -#}
{{ config(
    order_by='(conversation_id, turn_index)',
    query_settings={'max_threads': 4, 'max_block_size': 4096}
) }}

-- One row per English user message in the analysis window, tagged by the intent rules
-- in the wildchat_intent_rules seed (SPEC §8). Every English user message is kept, so
-- the tagged share has an explicit denominator; `in_user_cap` marks the messages that
-- enter per-user samples.
with
    rules as (select rule_id, rule_type, category, pattern from {{ ref('wildchat_intent_rules') }}),
    user_turns as (
        select
            t.conversation_id as conversation_id,
            t.turn_index as turn_index,
            t.exchange_index as exchange_index,
            c.hashed_ip as hashed_ip,
            length(splitByWhitespace(t.content)) as n_words,
            lower(t.content) as text_lower
        from {{ ref('stg_wildchat__turns') }} as t
        inner join {{ ref('stg_wildchat__conversations') }} as c on c.conversation_id = t.conversation_id
        where t.role = 'user' and t.language = 'English'
    ),
    matched as (
        select
            conversation_id,
            turn_index,
            exchange_index,
            hashed_ip,
            n_words,
            -- Rule ids whose pattern matches. The rules arrive as constant arrays.
            arrayMap(r -> r.1, arrayFilter(r -> match(text_lower, r.2),
                (select groupArray((rule_id, pattern)) from rules where rule_type = 'intent')
            )) as intent_rules,
            arrayMap(r -> r.1, arrayFilter(r -> match(text_lower, r.2),
                (select groupArray((rule_id, pattern)) from rules where rule_type = 'prefilter')
            )) as prefilter_rules,
            arrayMap(r -> r.1, arrayFilter(r -> match(text_lower, r.2),
                (select groupArray((rule_id, pattern)) from rules where rule_type = 'exclude')
            )) as exclude_rules,
            arrayMap(r -> r.1, arrayFilter(r -> match(text_lower, r.2),
                (select groupArray((category, pattern)) from rules where rule_type = 'category')
            )) as keyword_categories
        from user_turns
    )

select
    conversation_id,
    turn_index,
    exchange_index,
    turn_index = 1 as is_first_message,
    hashed_ip,
    n_words,
    intent_rules,
    prefilter_rules,
    exclude_rules,
    keyword_categories,
    n_words <= {{ var('wildchat_intent_max_words') }}
        and notEmpty(intent_rules) and empty(exclude_rules) as is_commercial,
    if(is_commercial, keyword_categories, []) as categories,
    -- Sent to the LLM classifier: short, and any intent or prefilter rule matches.
    n_words <= {{ var('wildchat_intent_max_words') }}
        and (notEmpty(intent_rules) or notEmpty(prefilter_rules)) as is_llm_candidate,
    -- Set only when exactly one category matched, so no message counts twice.
    if(length(categories) = 1, categories[1], null) as category,
    -- A fixed pseudo-random order within each user; the first N are in the cap.
    row_number() over (
        partition by hashed_ip order by cityHash64(conversation_id, turn_index)
    ) as user_turn_rank,
    user_turn_rank <= {{ var('wildchat_user_turn_cap') }} as in_user_cap,
    (select any(rules_version) from {{ ref('wildchat_intent_rules') }}) as rules_version
from matched
