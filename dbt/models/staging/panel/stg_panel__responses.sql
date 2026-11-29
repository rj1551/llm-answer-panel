{{ config(order_by='(run_date, engine, category, prompt_id, run_id, sample_idx)') }}

-- One row per panel API call (SPEC §6), as published. Error rows stay; models that count
-- mentions use only status = 'ok'. `is_panel` marks the 21 scheduled days with the
-- WildChat prompt set; earlier manual test runs stay visible but are left out of analysis.
select
    response_id,
    run_id,
    run_date,
    engine,
    model_requested,
    model_returned,
    prompt_id,
    prompt_version,
    category,
    sample_idx,
    request_params,
    requested_at,
    latency_ms,
    status,
    error_message,
    response_text,
    citations,
    length(citations) as n_citations,
    input_tokens,
    output_tokens,
    search_calls,
    est_cost_usd,
    source_key,
    {%- if var('panel_start_date') %}
    run_date >= toDate('{{ var("panel_start_date") }}')
        and prompt_version = '{{ var("panel_prompt_version") }}' as is_panel
    {%- else %}
    false as is_panel
    {%- endif %}
from {{ source('raw_panel', 'panel_responses') }}
