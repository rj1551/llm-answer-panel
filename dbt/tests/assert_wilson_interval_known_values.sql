-- The wilson_interval macro against textbook values (95%): 5 of 10 -> [0.2366, 0.7634],
-- 0 of 10 -> [0, 0.2775], 10 of 10 -> [0.7225, 1]; n = 0 gives nulls.
with cases as (
    select * from values('k Float64, n Float64, low Float64, high Float64',
        (5, 10, 0.2366, 0.7634), (0, 10, 0, 0.2775), (10, 10, 0.7225, 1))
),
computed as (
    select k, n, low, high, {{ wilson_interval('k', 'n') }} from cases
)

select k, n, wilson_low, wilson_high
from computed
where abs(wilson_low - low) > 1e-4 or abs(wilson_high - high) > 1e-4

union all

select 0, 0, wilson_low, wilson_high
from (select {{ wilson_interval('toFloat64(0)', 'toFloat64(0)') }})
where wilson_low is not null or wilson_high is not null
