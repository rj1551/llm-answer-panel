"""Dagster entry point. The R2 sensor and panel assets arrive in later sessions."""

from dagster import Definitions
from dotenv import load_dotenv

from orchestration import wildchat
from orchestration.resources import clickhouse_from_env

load_dotenv()

defs = Definitions(
    assets=[wildchat.wildchat_conversations],
    asset_checks=[wildchat.partition_matches_source_file, wildchat.all_files_loaded],
    resources={"clickhouse": clickhouse_from_env()},
)
