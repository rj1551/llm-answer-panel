{{ config(order_by='(run_date, engine, category, prompt_id, brand)') }}

-- One row per day × engine × prompt × brand (SPEC §6): of the prompt's ok answers that
-- day (n ≤ samples_per_prompt; error rows lower n), how many name the brand. Panel days
-- only. A prompt-day whose calls all failed has no row. One day's interval is tens of
-- points wide (SPEC §1): this is the input for pooling and the cluster bootstrap.
with counts as (
    select
        run_date,
        engine,
        category,
        prompt_id,
        brand,
        any(run_id) as run_id,  -- one published run per day and engine (fct_run_costs test)
        count() as n,
        countIf(mentioned) as k,
        countIf(n_citations = 0) as n_zero_citations
    from {{ ref('int_panel__brand_mentions') }}
    where is_panel
    group by run_date, engine, category, prompt_id, brand
)

select
    run_date,
    engine,
    category,
    prompt_id,
    brand,
    run_id,
    n,
    k,
    k / n as rate,
    {{ wilson_interval('k', 'n') }},
    n_zero_citations
from counts
