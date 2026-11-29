-- Counts and rates hang together: k ≤ n, rates in [0, 1] inside their Wilson interval,
-- and shares sum to 1 per category within 1e-9 (floating-point sums aren't exact).
select category, 'row' as problem
from {{ ref('fct_wildchat_brand_share') }}
where k_mentions > n_replies
   or mention_rate < 0 or mention_rate > 1
   -- 1e-12: at k = 0 or k = n the bounds land on 0 or 1 up to rounding.
   or wilson_low > mention_rate + 1e-12 or wilson_high < mention_rate - 1e-12
   or wilson_low < -1e-12 or wilson_high > 1 + 1e-12

union all

select category, 'share sum' as problem
from {{ ref('fct_wildchat_brand_share') }}
group by category
having max(category_mentions) > 0 and abs(sum(share) - 1) > 1e-9
