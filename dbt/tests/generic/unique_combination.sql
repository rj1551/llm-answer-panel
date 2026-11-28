{#- Fails on every combination of `columns` that appears more than once: a grain test
    for models keyed on several columns, without pulling in a package for it. -#}
{% test unique_combination(model, columns) %}
select {{ columns | join(', ') }}, count() as n_rows
from {{ model }}
group by {{ columns | join(', ') }}
having n_rows > 1
{% endtest %}
