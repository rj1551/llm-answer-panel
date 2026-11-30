{{ config(order_by='(engine, category, brand, run_date)') }}

-- One row per day × engine × category × brand, pooled across the category's prompts
-- (SPEC §1.2, §6): the daily mention rate with a Wilson interval and its control-chart
-- limits. Panel days only.
--
-- p-chart: centre p̄ = Σk / Σn over the series (engine × category × brand, restarting
-- when prompt_version changes), σ_i = sqrt(p̄(1 − p̄) / n_i), limits p̄ ± 3σ_i.
-- Laney p′: z_i = (p_i − p̄) / σ_i; σ_z = mean moving range of z over consecutive days
-- / 1.128; limits p̄ ± 3σ_iσ_z. σ_z > 1 means the days vary more than binomial (prompts
-- differ), which widens the limits. Needs at least 2 days; null before that.
-- The centre and σ_z use every day so far, so earlier days' limits move as days arrive.
-- With the same prompts every day, days usually vary *less* than binomial (σ_z < 1), so
-- Laney narrows the plain limits; σ_z > 1 would mean answers move together within a day
-- (shared search results, news, a model change). DECISIONS #218.
--
-- Flags only where the normal approximation holds: n p̄ ≥ 5 and n (1 − p̄) ≥ 5 that day
-- (`chart_eligible`). Rarer brand-days keep their limits but are never flagged: in
-- simulation a 1% brand had 1.7–4.9% of days outside the Laney limits with nothing
-- changing, against 0.27% nominal. DECISIONS #217.
--
-- The Wilson interval treats every answer as independent; answers cluster by prompt, so
-- it is too narrow. analysis/ adds the cluster bootstrap and n_eff (SPEC §6).
with
    daily as (
        select
            run_date,
            engine,
            category,
            brand,
            any(prompt_version) as prompt_version,  -- constant on panel days (is_panel)
            arrayStringConcat(arraySort(groupUniqArray(ifNull(model_returned, ''))), ',')
                as models_returned,
            uniqExact(prompt_id) as n_prompts,
            count() as n,
            countIf(mentioned) as k
        from {{ ref('int_panel__brand_mentions') }}
        where is_panel
        group by run_date, engine, category, brand
    ),
    centred as (
        select
            *,
            k / n as rate,
            sum(k) over series / sum(n) over series as p_bar,
            row_number() over (series order by run_date) as day_number
        from daily
        window series as (partition by engine, category, brand, prompt_version)
    ),
    scored as (
        select
            *,
            sqrt(p_bar * (1 - p_bar) / n) as sigma_p,
            -- σ_i = 0 only when p̄ is 0 or 1, and then every day equals p̄.
            if(sigma_p = 0, 0, (rate - p_bar) / sigma_p) as z
        from centred
    ),
    ranged as (
        select
            *,
            if(day_number = 1, null,
               abs(z - lagInFrame(z) over (
                   partition by engine, category, brand, prompt_version order by run_date
                   rows between 1 preceding and current row))) as moving_range
        from scored
    ),
    laney as (
        select
            *,
            avg(moving_range) over (partition by engine, category, brand, prompt_version)
                / 1.128 as sigma_z
        from ranged
    )

select
    run_date,
    engine,
    category,
    brand,
    prompt_version,
    models_returned,
    n_prompts,
    n,
    k,
    rate,
    {{ wilson_interval('k', 'n') }},
    p_bar,
    sigma_p,
    greatest(0, p_bar - 3 * sigma_p) as p_lcl,
    least(1, p_bar + 3 * sigma_p) as p_ucl,
    n * p_bar >= 5 and n * (1 - p_bar) >= 5 as chart_eligible,
    if(chart_eligible, rate < p_lcl or rate > p_ucl, null) as outside_p_limits,
    z,
    moving_range,
    sigma_z,
    if(sigma_z is null, null, greatest(0, p_bar - 3 * sigma_p * sigma_z)) as laney_lcl,
    if(sigma_z is null, null, least(1, p_bar + 3 * sigma_p * sigma_z)) as laney_ucl,
    if(sigma_z is null or not chart_eligible, null,
       rate < laney_lcl or rate > laney_ucl) as outside_laney_limits
from laney
