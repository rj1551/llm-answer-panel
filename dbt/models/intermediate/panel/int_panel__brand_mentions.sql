{{ config(order_by='(run_date, engine, category, brand, prompt_id, sample_idx)') }}

-- One row per ok panel answer × each tracked brand of its category (SPEC §6). Error rows
-- are left out, so a failed call never counts as "brand not mentioned"; fct_run_costs is
-- the one place they are counted. Every brand gets a row, mentioned or not, so the marts
-- have their denominator here. Test days stay (is_panel = false); the marts filter them.
-- Same matcher as the WildChat replies: the brands seed's whole-word patterns.
with
    answers as (
        -- Qualified names: in ClickHouse a select alias would shadow the column in WHERE.
        select r.response_id as response_id, r.run_id as run_id, r.run_date as run_date,
               r.engine as engine, r.model_returned as model_returned,
               r.prompt_id as prompt_id, r.prompt_version as prompt_version,
               r.category as category, r.sample_idx as sample_idx,
               r.n_citations as n_citations, r.is_panel as is_panel,
               r.response_text as response_text
        from {{ ref('stg_panel__responses') }} as r
        where r.status = 'ok'
    ),
    brand_patterns as (
        select category, brand, groupArray(pattern) as patterns
        from {{ ref('brands') }}
        group by category, brand
    )

select
    a.response_id as response_id,
    a.run_id as run_id,
    a.run_date as run_date,
    a.engine as engine,
    a.model_returned as model_returned,
    a.prompt_id as prompt_id,
    a.prompt_version as prompt_version,
    a.category as category,
    a.sample_idx as sample_idx,
    a.n_citations as n_citations,
    a.is_panel as is_panel,
    b.brand as brand,
    arrayExists(p -> match(a.response_text, p), b.patterns) as mentioned
from answers as a
inner join brand_patterns as b on b.category = a.category
