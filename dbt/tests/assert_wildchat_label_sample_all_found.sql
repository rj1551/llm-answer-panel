{#- The 200 sampled messages are real WildChat ids, absent from the CI fixtures. -#}
{{ config(enabled=not var('ci_fixtures')) }}

-- Every sampled message is still in int_wildchat__commercial_turns; if one vanished
-- (the window or the language filter changed), the frozen sample no longer applies.
select s.sample_id as sample_id
from {{ ref('wildchat_label_sample') }} as s
left anti join {{ ref('int_wildchat__labeled_turns') }} as l on l.sample_id = s.sample_id
