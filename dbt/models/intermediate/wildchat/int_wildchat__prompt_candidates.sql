{#- Filter push-down would run the 400 brand regexes on every opening message before
    the join narrows them to a few hundred, which exceeds the memory limit. -#}
{{ config(
    order_by='(category, conversation_id)',
    query_settings={'query_plan_filter_push_down': 0, 'enable_optimize_predicate_expression': 0}
) }}

-- Candidate panel prompts (SPEC §8.5), one row per conversation: its opening user
-- message, English, 5–40 words, commercial in exactly one category, naming no tracked
-- brand of any category. At most one per user per category, and near-duplicates
-- (identical after lowercasing and dropping punctuation) are collapsed to one.
-- Session 6 draws the panel prompts at random from these rows.
with
    eligible as (
        -- Qualified names: in ClickHouse a select alias would shadow the column in WHERE.
        select t.conversation_id as conversation_id, assumeNotNull(t.category) as category,
               t.hashed_ip as hashed_ip
        from {{ ref('int_wildchat__commercial_turns') }} as t
        where t.is_first_message and t.is_commercial and t.category is not null
          and t.n_words between 5 and 40
    ),
    -- Read only the few hundred eligible texts, not all 4.7M messages.
    texts as (
        select conversation_id, content
        from {{ ref('stg_wildchat__turns') }}
        where turn_index = 1 and conversation_id in (select conversation_id from eligible)
    ),
    firsts as (
        select e.conversation_id as conversation_id, e.category as category,
               e.hashed_ip as hashed_ip, x.content as content,
               trim(replaceRegexpAll(lower(x.content), '[^a-z0-9]+', ' ')) as normalized
        from eligible as e
        inner join texts as x on x.conversation_id = e.conversation_id
    ),
    unbranded as (
        select *
        from firsts
        where not arrayExists(p -> match(content, p),
                              (select groupArray(pattern) from {{ ref('brands') }}))
    ),
    -- Fixed pseudo-random order: one per normalized text, then one per user and category.
    deduped as (
        select *, row_number() over (
            partition by category, normalized order by cityHash64(conversation_id)) as text_rank
        from unbranded
    ),
    per_user as (
        select *, row_number() over (
            partition by category, hashed_ip order by cityHash64(conversation_id)) as user_rank
        from deduped
        where text_rank = 1
    )

select
    conversation_id,
    category,
    hashed_ip,
    length(splitByWhitespace(content)) as n_words,
    cityHash64(conversation_id) as draw_key
from per_user
where user_rank = 1
