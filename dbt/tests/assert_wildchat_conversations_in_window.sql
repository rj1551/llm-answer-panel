-- Every staged conversation lies inside the analysis window set in dbt_project.yml.
select conversation_id, last_reply_at
from {{ ref('stg_wildchat__conversations') }}
where not ({{ wildchat_in_window('last_reply_at') }})
