{#- CI only: the fixtures hold one series at the panel's real size (OpenAI smartphones,
    24 answers a day for 6 days) where Samsung jumps from 50% to 100% on the last day.
    With tiny daily counts everywhere else, this is the one place CI sees a flaggable day,
    so a broken flag can't pass unnoticed (DECISIONS #228). -#}
{{ config(enabled=var('ci_fixtures')) }}

with samsung as (
    select run_date, chart_eligible, outside_p_limits, outside_laney_limits
    from {{ ref('fct_panel_category_daily') }}
    where engine = 'openai' and category = 'smartphones' and brand = 'Samsung'
)

select 'expected 6 flaggable days' as problem
from samsung having countIf(chart_eligible) != 6

union all

select 'expected exactly the last day flagged on both charts'
from samsung
having countIf(outside_p_limits) != 1 or countIf(outside_laney_limits) != 1
    or maxIf(run_date, outside_laney_limits) != toDate('2026-12-05')
