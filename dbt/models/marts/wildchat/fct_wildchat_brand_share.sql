{{ config(order_by='(category, brand)') }}

-- The WildChat finding (SPEC §1.3, §8.4): one row per panel category × tracked brand.
-- Of the assistant replies to commercial questions in the category (LLM verdicts, within
-- the per-user cap), how many name the brand, and the brand's share of all brand mentions
-- in the category. 2023–24 models without web search: never compare with panel rates.
with counts as (
    select
        category,
        brand,
        count() as n_replies,
        countIf(mentioned) as k_mentions,
        uniqExact(hashed_ip) as n_users
    from {{ ref('int_wildchat__brand_mentions') }}
    group by category, brand
)

select
    category,
    brand,
    n_replies,
    n_users,
    k_mentions,
    k_mentions / n_replies as mention_rate,
    -- Replies from one user aren't independent (up to 5 per user), so this interval is a
    -- little too narrow; n_users is shown beside it.
    {{ wilson_interval('k_mentions', 'n_replies') }},
    sum(k_mentions) over (partition by category) as category_mentions,
    if(category_mentions = 0, null, k_mentions / category_mentions) as share
from counts
