-- Every ok panel answer has exactly one row per tracked brand of its category, so no
-- answer drops out of a mention rate's denominator. Only is_panel rows: the starter
-- prompts of the early test days used categories that have no brand list.
with
    expected as (
        select r.response_id as response_id, b.n_brands as n_brands
        from {{ ref('stg_panel__responses') }} as r
        left join (
            select category, uniqExact(brand) as n_brands from {{ ref('brands') }} group by category
        ) as b on b.category = r.category
        where r.status = 'ok' and r.is_panel
    ),
    actual as (
        select response_id, count() as n_rows
        from {{ ref('int_panel__brand_mentions') }}
        group by response_id
    )

select e.response_id, e.n_brands, a.n_rows
from expected as e
left join actual as a on a.response_id = e.response_id
where e.n_brands = 0 or a.n_rows != e.n_brands
