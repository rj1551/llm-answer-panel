import os

import pytest
from dagster import AssetKey

from orchestration.definitions import defs
from orchestration.resources import clickhouse_from_env


def test_definitions_load():
    defs.resolve_all_job_defs()
    assert "clickhouse" in defs.resources


def test_dbt_staging_models_hang_off_the_wildchat_load():
    graph = defs.resolve_asset_graph()
    raw = AssetKey(["raw", "wildchat_conversations"])
    conversations = AssetKey("stg_wildchat__conversations")
    turns = AssetKey("stg_wildchat__turns")
    assert raw in graph.get(conversations).parent_keys
    assert raw in graph.get(turns).parent_keys
    # Every model carries asset checks from its dbt tests (CLAUDE.md: tests on the grain).
    checked = {c.asset_key for c in graph.asset_check_keys}
    assert {conversations, turns} <= checked
    turn_checks = {c.name for c in graph.asset_check_keys if c.asset_key == turns}
    assert "unique_combination_stg_wildchat__turns_conversation_id__turn_index" in turn_checks


@pytest.mark.skipif(
    os.getenv("CLICKHOUSE_LIVE") != "1", reason="set CLICKHOUSE_LIVE=1 with ClickHouse running"
)
def test_clickhouse_has_panel_databases():
    client = clickhouse_from_env().get_client()
    assert client.command("SELECT 1") == 1
    databases = set(client.query("SHOW DATABASES").result_columns[0])
    assert {"raw", "staging"} <= databases


def test_session_5_models_and_seeds_carry_checks():
    graph = defs.resolve_asset_graph()
    checked = {c.asset_key for c in graph.asset_check_keys}
    for name in ["int_wildchat__commercial_turns", "int_wildchat__brand_mentions",
                 "int_wildchat__prompt_candidates", "int_wildchat__labeled_turns",
                 "int_wildchat__intent_llm", "fct_wildchat_brand_share",
                 "brands", "wildchat_intent_rules", "wildchat_label_sample",
                 "wildchat_intent_labels"]:
        assert AssetKey(name) in checked, name


def test_panel_staging_model_hangs_off_the_publish_asset():
    graph = defs.resolve_asset_graph()
    stg = AssetKey("stg_panel__responses")
    raw = AssetKey(["raw", "panel_responses"])
    assert graph.get(stg).parent_keys == {raw}
    assert AssetKey(["staging", "panel_responses"]) in graph.get(raw).parent_keys
    checked = {c.asset_key for c in graph.asset_check_keys}
    assert {stg, raw, AssetKey(["staging", "panel_responses"])} <= checked
