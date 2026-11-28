"""Dagster entry point. The R2 sensor and panel assets arrive in later sessions."""

from dagster import Definitions
from dotenv import load_dotenv

load_dotenv()  # before dbt is parsed or run, so its env_var() lookups see .env

from orchestration import dbt_models, wildchat
from orchestration.resources import clickhouse_from_env

defs = Definitions(
    assets=[wildchat.wildchat_conversations, dbt_models.dbt_models],
    asset_checks=[wildchat.partition_matches_source_file, wildchat.all_files_loaded],
    resources={"clickhouse": clickhouse_from_env(), "dbt": dbt_models.dbt_resource()},
)
