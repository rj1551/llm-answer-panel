-- One row per message in the hand-labeling sample: its stratum, your label (null until
-- labeled), and what the current rules say. analysis/score_intent_rules.py reads this.
select
    s.sample_id as sample_id,
    s.conversation_id as conversation_id,
    s.turn_index as turn_index,
    s.stratum as stratum,
    s.stratum_size as stratum_size,
    s.rules_version as sampled_rules_version,
    l.sample_id != 0 as is_labeled,
    if(is_labeled, l.is_commercial = 'yes', null) as label_is_commercial,
    if(is_labeled and l.category != '', l.category, null) as label_category,
    t.is_commercial as rule_is_commercial,
    t.category as rule_category,
    t.categories as rule_categories,
    t.rules_version as rules_version
from {{ ref('wildchat_label_sample') }} as s
left join {{ ref('wildchat_intent_labels') }} as l on l.sample_id = s.sample_id
inner join {{ ref('int_wildchat__commercial_turns') }} as t
    on t.conversation_id = s.conversation_id and t.turn_index = s.turn_index
