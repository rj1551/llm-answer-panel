"""Dagster entry point."""

from dagster import Definitions
from dotenv import load_dotenv

load_dotenv()  # before dbt is parsed or run, so its env_var() lookups see .env

from orchestration import dbt_models, panel, panel_sensor, wildchat, wildchat_intent_llm
from orchestration.resources import clickhouse_from_env

defs = Definitions(
    assets=[wildchat.wildchat_conversations, dbt_models.dbt_models,
            wildchat_intent_llm.wildchat_intent_llm,
            panel.panel_responses_staging, panel.panel_responses],
    asset_checks=[wildchat.partition_matches_source_file, wildchat.all_files_loaded,
                  wildchat_intent_llm.classifications_clean,
                  *panel.AUDIT_CHECKS, *panel.PUBLISHED_CHECKS],
    jobs=[panel_sensor.panel_wap_job],
    sensors=[panel_sensor.panel_manifest_sensor],
    resources={"clickhouse": clickhouse_from_env(), "dbt": dbt_models.dbt_resource(),
               "panel_store": panel.panel_store_from_env()},
)
