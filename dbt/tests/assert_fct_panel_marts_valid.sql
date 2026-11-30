-- The panel marts hang together (SPEC §6):
--   per prompt-day: 1 ≤ n ≤ samples_per_prompt, k ≤ n, rate in [0, 1] inside its Wilson
--   interval; pooled: n ≤ samples × prompts, the prompt rows add up to the pooled row,
--   p̄ sits inside both pairs of control limits, and only chart_eligible days are flagged.
-- 1e-12: at k = 0 or k = n the bounds land on 0 or 1 up to rounding.
{% set samples = var('panel_samples_per_prompt') %}

select toString(run_date) as day, engine, brand, 'prompt row' as problem
from {{ ref('fct_panel_mentions_daily') }}
where n < 1 or n > {{ samples }} or k > n
   or rate < 0 or rate > 1
   or wilson_low > rate + 1e-12 or wilson_high < rate - 1e-12
   or wilson_low < -1e-12 or wilson_high > 1 + 1e-12

union all

select toString(run_date), engine, brand, 'category row'
from {{ ref('fct_panel_category_daily') }}
where n > {{ samples }} * n_prompts or k > n
   or rate < 0 or rate > 1
   or wilson_low > rate + 1e-12 or wilson_high < rate - 1e-12
   or p_bar < 0 or p_bar > 1
   or p_lcl > p_bar + 1e-12 or p_ucl < p_bar - 1e-12
   or p_lcl < 0 or p_ucl > 1
   or (sigma_z is not null and (laney_lcl > p_bar + 1e-12 or laney_ucl < p_bar - 1e-12))
   or (sigma_z is null and laney_ucl is not null)
   -- Too rare for normal limits: never flagged (DECISIONS #217).
   or (not chart_eligible and (outside_p_limits is not null or outside_laney_limits is not null))
   or (chart_eligible and outside_p_limits is null)

union all

-- Pooling neither drops nor adds answers.
select toString(c.run_date), c.engine, c.brand, 'pooled counts differ'
from {{ ref('fct_panel_category_daily') }} as c
full outer join (
    select run_date, engine, category, brand,
           sum(n) as n, sum(k) as k, count() as n_prompts
    from {{ ref('fct_panel_mentions_daily') }}
    group by run_date, engine, category, brand
) as p using (run_date, engine, category, brand)
where c.n != p.n or c.k != p.k or c.n_prompts != p.n_prompts
