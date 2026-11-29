{#- 95% Wilson score interval for k successes in n trials (SPEC §1), as two columns
    <prefix>_low and <prefix>_high; null when n = 0. One definition, so the WildChat
    and panel marts can't compute it differently. -#}
{% macro wilson_interval(k, n, prefix='wilson', z=1.96) -%}
    {%- set z2 = z * z -%}
    {%- set p = '(' ~ k ~ ' / ' ~ n ~ ')' -%}
    {%- set center = '(' ~ p ~ ' + ' ~ z2 ~ ' / (2 * ' ~ n ~ '))' -%}
    {%- set half = z ~ ' * sqrt(' ~ p ~ ' * (1 - ' ~ p ~ ') / ' ~ n
                   ~ ' + ' ~ z2 ~ ' / (4 * ' ~ n ~ ' * ' ~ n ~ '))' -%}
    {%- set denom = '(1 + ' ~ z2 ~ ' / ' ~ n ~ ')' -%}
    if({{ n }} = 0, null, ({{ center }} - {{ half }}) / {{ denom }}) as {{ prefix }}_low,
    if({{ n }} = 0, null, ({{ center }} + {{ half }}) / {{ denom }}) as {{ prefix }}_high
{%- endmacro %}
