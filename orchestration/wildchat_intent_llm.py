"""Dagster asset: classify WildChat candidate messages with the LLM (SPEC §8).

Results go to raw.wildchat_intent_llm, append-only: one row per message and classifier
version. A run classifies only messages without an `ok` row for the current version, so
reruns retry failures and never pay twice. `max_calls` refuses runs larger than intended:
CLAUDE.md asks before anything over 1,000 API calls.
"""

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from dagster import (
    AssetCheckResult,
    AssetCheckSeverity,
    AssetExecutionContext,
    AssetKey,
    Config,
    MaterializeResult,
    asset,
    asset_check,
)

from orchestration import intent_classifier as clf
from orchestration.resources import ClickHouseResource

TABLE = "raw.wildchat_intent_llm"
WORKERS = 8
MAX_ERROR_SHARE = 0.05

CREATE_TABLE = f"""
CREATE TABLE IF NOT EXISTS {TABLE}
(
    conversation_id     Int64,
    turn_index          UInt32,
    classifier_version  LowCardinality(String),
    model_requested     LowCardinality(String),
    model_returned      LowCardinality(String),
    status              LowCardinality(String),
    error_message       String,
    is_commercial       Nullable(Bool),
    category            LowCardinality(Nullable(String)),
    input_tokens        UInt32,
    output_tokens       UInt32,
    est_cost_usd        Float64,
    classified_at       DateTime64(3, 'UTC')
)
ENGINE = MergeTree
ORDER BY (classifier_version, conversation_id, turn_index, classified_at)
"""

# Candidates still lacking an ok row for this version. `label_sample` limits them to the
# hand-labeled messages, for scoring before any run at scale.
TARGETS = f"""
SELECT t.conversation_id, t.turn_index, s.content
FROM analytics.int_wildchat__commercial_turns AS t
INNER JOIN (
    SELECT conversation_id, turn_index, content
    FROM analytics.stg_wildchat__turns
    WHERE role = 'user' AND (conversation_id, turn_index) IN (
        SELECT conversation_id, turn_index FROM analytics.int_wildchat__commercial_turns
        WHERE is_llm_candidate)
) AS s ON s.conversation_id = t.conversation_id AND s.turn_index = t.turn_index
WHERE t.is_llm_candidate
  AND (%(scope)s = 'all' OR (t.conversation_id, t.turn_index) IN (
        SELECT conversation_id, turn_index FROM analytics.wildchat_label_sample))
  AND (t.conversation_id, t.turn_index) NOT IN (
        SELECT conversation_id, turn_index FROM {TABLE}
        WHERE classifier_version = %(version)s AND status = 'ok')
"""
COLUMNS = ["conversation_id", "turn_index", "classifier_version", "model_requested",
           "model_returned", "status", "error_message", "is_commercial", "category",
           "input_tokens", "output_tokens", "est_cost_usd", "classified_at"]


class ClassifyConfig(Config):
    scope: str = "label_sample"  # or "all": every candidate (~3,200 calls)
    max_calls: int = 200


def _api_key() -> str:
    key = os.getenv("OPENAI_API_KEY")  # loaded from .env by orchestration.definitions
    if not key:
        raise RuntimeError("OPENAI_API_KEY is not set in .env")
    return key


def classify_rows(targets, api_key: str, classify=clf.classify) -> list[list]:
    version = clf.classifier_version()

    def one(target):
        conversation_id, turn_index, content = target
        result = classify(content, api_key)
        return [conversation_id, turn_index, version, clf.MODEL, result["model_returned"],
                result["status"], result["error_message"], result["is_commercial"],
                result["category"], result["input_tokens"], result["output_tokens"],
                result["est_cost_usd"], datetime.now(UTC)]

    with ThreadPoolExecutor(WORKERS) as pool:
        return list(pool.map(one, targets))


@asset(
    key_prefix=["raw"],
    group_name="wildchat",
    kinds={"clickhouse", "openai"},
    deps=[AssetKey("int_wildchat__commercial_turns"), AssetKey("wildchat_label_sample")],
    description="LLM judgment (commercial or not, and category) for each WildChat message "
    "the prefilter rules pass, one row per message and classifier version. Paid API calls.",
)
def wildchat_intent_llm(
    context: AssetExecutionContext, config: ClassifyConfig, clickhouse: ClickHouseResource
) -> MaterializeResult:
    if config.scope not in {"label_sample", "all"}:
        raise ValueError(f"scope must be label_sample or all, not {config.scope!r}")
    client = clickhouse.get_client()
    client.command(CREATE_TABLE)
    version = clf.classifier_version()
    targets = client.query(TARGETS, parameters={"scope": config.scope, "version": version}
                           ).result_rows
    if len(targets) > config.max_calls:
        raise ValueError(f"{len(targets)} messages to classify, over max_calls="
                         f"{config.max_calls}; raise it deliberately (CLAUDE.md: ask first)")
    context.log.info(f"classifying {len(targets)} messages with {clf.MODEL} ({version})")
    rows = classify_rows(targets, _api_key()) if targets else []
    if rows:
        client.insert(TABLE, rows, column_names=COLUMNS)
    errors = sum(r[5] != "ok" for r in rows)
    return MaterializeResult(metadata={
        "classified": len(rows), "errors": errors, "classifier_version": version,
        "scope": config.scope, "est_cost_usd": round(sum(r[11] for r in rows), 4),
    })


@asset_check(
    asset=wildchat_intent_llm,
    description="For the current classifier version: at most one ok row per message, and "
    f"failed calls under {MAX_ERROR_SHARE:.0%} of messages tried.",
)
def classifications_clean(clickhouse: ClickHouseResource) -> AssetCheckResult:
    client = clickhouse.get_client()
    client.command(CREATE_TABLE)
    tried, ok, duplicate_ok, failed_only = client.query(
        f"""
        SELECT count(), countIf(n_ok >= 1), countIf(n_ok > 1), countIf(n_ok = 0)
        FROM (
            SELECT conversation_id, turn_index, countIf(status = 'ok') AS n_ok
            FROM {TABLE} WHERE classifier_version = %(v)s
            GROUP BY conversation_id, turn_index
        )
        """,
        parameters={"v": clf.classifier_version()},
    ).result_rows[0]
    error_share = failed_only / tried if tried else 0.0
    return AssetCheckResult(
        passed=bool(duplicate_ok == 0 and error_share <= MAX_ERROR_SHARE),
        severity=AssetCheckSeverity.ERROR,
        metadata={"messages_tried": tried, "messages_ok": ok, "duplicate_ok": duplicate_ok,
                  "failed_only": failed_only, "error_share": round(error_share, 4)},
    )
