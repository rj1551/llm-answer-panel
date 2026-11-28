{#- True when a WildChat conversation falls inside the analysis window (SPEC §4).
    One definition, so the conversation and turn models can't drift apart. -#}
{% macro wildchat_in_window(column='timestamp') -%}
    {{ column }} >= toDateTime64('{{ var("wildchat_window_start") }}', 6, 'UTC')
    and {{ column }} < toDateTime64('{{ var("wildchat_window_end") }}', 6, 'UTC')
{%- endmacro %}
