-- fct_run_costs has every published run × engine and loses no call (SPEC §6: nothing
-- missing for runs that exist), and its counts add up.
select r.run_id as run_id, r.engine as engine, 'missing or calls differ' as problem
from (
    select run_id, engine, count() as calls
    from {{ ref('stg_panel__responses') }}
    group by run_id, engine
) as r
left join {{ ref('fct_run_costs') }} as c on c.run_id = r.run_id and c.engine = r.engine
where c.calls != r.calls

union all

select run_id, engine, 'counts'
from {{ ref('fct_run_costs') }}
where ok_calls + error_calls != calls
   or error_rate < 0 or error_rate > 1
   or est_cost_usd < 0
