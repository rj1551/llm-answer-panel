{{ config(order_by='(conversation_id, turn_index)') }}

-- One row per message the LLM classifier judged, for the classifier version set in
-- dbt_project.yml: its latest successful judgment. Failed attempts are left out.
select
    conversation_id,
    turn_index,
    argMax(is_commercial, classified_at) as is_commercial,
    argMax(category, classified_at) as category,
    argMax(model_returned, classified_at) as model_returned,
    max(classified_at) as last_classified_at
from {{ source('raw', 'wildchat_intent_llm') }}
where classifier_version = '{{ var("wildchat_intent_classifier_version") }}' and status = 'ok'
group by conversation_id, turn_index
