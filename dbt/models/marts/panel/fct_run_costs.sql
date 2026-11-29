{{ config(order_by='(run_date, engine, run_id)') }}

-- One row per published run × engine (SPEC §6): calls, tokens, estimated cost and error
-- rate. The one place error rows are counted, and test days stay (is_panel = false), so
-- every published run's spend can be checked against the OpenAI and Gemini dashboards.
-- est_cost_usd comes from the collector's price table: an estimate, and for Gemini it
-- charges every search at list price, ignoring the free 5,000 a month (DECISIONS #75).
-- run_date, prompt_version and is_panel are in the GROUP BY, so a run that mixed them
-- would show up as two rows and fail the grain test.
select
    run_id,
    engine,
    run_date,
    prompt_version,
    is_panel,
    arrayStringConcat(arraySort(groupUniqArray(ifNull(model_returned, ''))), ',')
        as models_returned,
    count() as calls,
    countIf(status = 'ok') as ok_calls,
    countIf(status = 'error') as error_calls,
    error_calls / calls as error_rate,
    sum(input_tokens) as input_tokens,
    sum(output_tokens) as output_tokens,
    sum(search_calls) as search_calls,
    sum(est_cost_usd) as est_cost_usd,
    quantileExact(0.5)(latency_ms) as median_latency_ms,
    min(requested_at) as first_requested_at,
    max(requested_at) as last_requested_at
from {{ ref('stg_panel__responses') }}
group by run_id, engine, run_date, prompt_version, is_panel
