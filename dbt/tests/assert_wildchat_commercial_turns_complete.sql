-- Tagging neither drops nor adds messages: one row for every English user message.
select
    (select count() from {{ ref('stg_wildchat__turns') }}
     where role = 'user' and language = 'English') as expected,
    (select count() from {{ ref('int_wildchat__commercial_turns') }}) as actual
where expected != actual
