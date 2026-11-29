"""Panel write-audit-publish (SPEC §4, §5, §7).

One Dagster partition per (run_date, engine). For each partition:

- write   `staging/panel_responses`: find the day's latest complete run listing the engine
          (latest `_manifest.json`), drop the staging partition, validate every record
          against the schema, insert. A record that doesn't fit fails the step.
- audit   blocking asset checks on staging (row count, duplicates, one run_id, error rate,
          empty answers, table schema). If any fails, the publish step never runs.
- publish `raw/panel_responses`: REPLACE PARTITION from staging, an atomic swap of that
          engine's whole day, followed by warn-level checks against earlier days.

A sensor watches R2 for new manifests and requests one run per engine file (orchestration/
panel_sensor.py). Raw files in R2 are only ever read here.
"""

import json
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from dagster import (
    AssetCheckExecutionContext,
    AssetCheckResult,
    AssetCheckSeverity,
    AssetExecutionContext,
    ConfigurableResource,
    DynamicPartitionsDefinition,
    FreshnessPolicy,
    MaterializeResult,
    MultiPartitionKey,
    MultiPartitionsDefinition,
    StaticPartitionsDefinition,
    asset,
    asset_check,
)

from orchestration.resources import ClickHouseResource

ENGINES = ["openai", "gemini"]
PREFIX = "raw/panel"
STAGING = "staging.panel_responses"
RAW = "raw.panel_responses"
ERROR_RATE_LIMIT = 0.10
# Warn thresholds (SPEC §7). Cost is per engine because Gemini's estimate charges every
# search at list price (≈ $2.60/day) although the first 5,000 a month are free.
COST_WARN_USD = {"openai": 1.80, "gemini": 4.00}
LENGTH_SHIFT_LIMIT = 0.50  # median response length vs the 7-day median
ZERO_CITATION_JUMP = 0.20  # share of ok answers without citations, vs the 7-day median
HISTORY_DAYS = 7

run_dates = DynamicPartitionsDefinition(name="panel_run_dates")
panel_partitions = MultiPartitionsDefinition(
    {"run_date": run_dates, "engine": StaticPartitionsDefinition(ENGINES)}
)

# The record schema the collector writes (SPEC §3): field -> allowed JSON types.
# None in the tuple means the field may be null.
RECORD_SCHEMA: dict[str, tuple] = {
    "response_id": (str,), "run_id": (str,), "run_date": (str,), "engine": (str,),
    "model_requested": (str,), "model_returned": (str, None),
    "prompt_id": (str,), "prompt_version": (str,), "category": (str,), "sample_idx": (int,),
    "request_params": (str,), "requested_at": (str,), "latency_ms": (int,),
    "status": (str,), "error_message": (str, None), "response_text": (str,),
    "citations": (list,), "input_tokens": (int,), "output_tokens": (int,),
    "search_calls": (int,), "est_cost_usd": (float, int),
}
STATUSES = {"ok", "error"}

# staging and raw share this structure exactly, as REPLACE PARTITION requires.
COLUMNS = """
(
    response_id      String,
    run_id           String,
    run_date         Date,
    engine           LowCardinality(String),
    model_requested  LowCardinality(String),
    model_returned   LowCardinality(Nullable(String)),
    prompt_id        String,
    prompt_version   LowCardinality(String),
    category         LowCardinality(String),
    sample_idx       UInt16,
    request_params   String,
    requested_at     DateTime64(6, 'UTC'),
    latency_ms       UInt32,
    status           LowCardinality(String),
    error_message    Nullable(String),
    response_text    String,
    citations        Array(String),
    input_tokens     UInt32,
    output_tokens    UInt32,
    search_calls     UInt16,
    est_cost_usd     Float64,
    source_key       String,
    loaded_at        DateTime('UTC') DEFAULT now()
)
ENGINE = MergeTree
PARTITION BY (run_date, engine)
ORDER BY (category, prompt_id, run_id, sample_idx)
"""
INSERT_COLUMNS = [*RECORD_SCHEMA, "source_key"]


def create_tables(client) -> None:
    for table in (STAGING, RAW):
        client.command(f"CREATE TABLE IF NOT EXISTS {table} {COLUMNS}")


# --- Where the raw files live -------------------------------------------------------------


class PanelStore(ConfigurableResource):
    """Read-only access to the collector's files: R2, or a local folder with the same layout.

    `local_dir` is for tests and the break-a-file drill: it never touches R2.
    """

    endpoint_url: str = ""
    bucket: str = ""
    access_key_id: str = ""
    secret_access_key: str = ""
    local_dir: str = ""

    def _s3(self):
        import boto3

        return boto3.client("s3", endpoint_url=self.endpoint_url,
                            aws_access_key_id=self.access_key_id,
                            aws_secret_access_key=self.secret_access_key, region_name="auto")

    def list_keys(self, prefix: str) -> list[str]:
        if self.local_dir:
            root = Path(self.local_dir)
            return sorted(str(p.relative_to(root)) for p in (root / prefix).rglob("*")
                          if p.is_file()) if (root / prefix).exists() else []
        s3, keys, token = self._s3(), [], None
        while True:
            kwargs = {"Bucket": self.bucket, "Prefix": prefix}
            if token:
                kwargs["ContinuationToken"] = token
            page = s3.list_objects_v2(**kwargs)
            keys += [o["Key"] for o in page.get("Contents", [])]
            if not page.get("IsTruncated"):
                return sorted(keys)
            token = page["NextContinuationToken"]

    def get(self, key: str) -> bytes:
        if self.local_dir:
            return (Path(self.local_dir) / key).read_bytes()
        return self._s3().get_object(Bucket=self.bucket, Key=key)["Body"].read()


def panel_store_from_env() -> PanelStore:
    """R2 from .env, or a local folder when PANEL_LOCAL_DIR is set."""
    from dagster import EnvVar

    if os.getenv("PANEL_LOCAL_DIR"):
        return PanelStore(local_dir=os.environ["PANEL_LOCAL_DIR"])
    # EnvVar keeps the values out of the Dagster UI and run config.
    return PanelStore(endpoint_url=EnvVar("R2_ENDPOINT_URL"), bucket=EnvVar("R2_BUCKET"),
                      access_key_id=EnvVar("R2_ACCESS_KEY_ID"),
                      secret_access_key=EnvVar("R2_SECRET_ACCESS_KEY"))


# --- Write ---------------------------------------------------------------------------------


@dataclass
class Run:
    run_id: str
    manifest: dict
    file: dict  # the manifest's entry for one engine

    @property
    def expected_rows(self) -> int:
        return self.manifest["prompt_count"] * self.manifest["samples_per_prompt"]


def manifest_key(run_date: str, run_id: str) -> str:
    return f"{PREFIX}/dt={run_date}/run={run_id}/_manifest.json"


def latest_run(store: PanelStore, run_date: str, engine: str) -> Run | None:
    """The day's latest complete run listing this engine (SPEC §4); None if there is none.

    run_ids start with the UTC start time, so the largest one is the latest.
    """
    runs = []
    for key in store.list_keys(f"{PREFIX}/dt={run_date}/"):
        if key.endswith("/_manifest.json"):
            manifest = json.loads(store.get(key))
            for f in manifest["files"]:
                if f["engine"] == engine:
                    runs.append(Run(manifest["run_id"], manifest, f))
    return max(runs, key=lambda r: r.run_id, default=None)


def schema_problems(record: dict, run: Run, engine: str) -> list[str]:
    """Everything wrong with one record; empty if it fits the schema and its run."""
    problems = []
    missing = RECORD_SCHEMA.keys() - record.keys()
    extra = record.keys() - RECORD_SCHEMA.keys()
    if missing:
        problems.append(f"missing fields {sorted(missing)}")
    if extra:
        problems.append(f"unexpected fields {sorted(extra)}")
    for field, allowed in RECORD_SCHEMA.items():
        if field not in record:
            continue
        value = record[field]
        if value is None:
            ok = None in allowed
        else:
            # bool is a subclass of int in Python, but true/false is never a count.
            ok = not isinstance(value, bool) and isinstance(
                value, tuple(t for t in allowed if t is not None))
        if not ok:
            problems.append(f"{field} has type {type(value).__name__}")
    if not problems:
        if not all(isinstance(c, str) for c in record["citations"]):
            problems.append("citations must be strings")
        if record["status"] not in STATUSES:
            problems.append(f"status {record['status']!r}")
        for field, want in (("run_id", run.run_id), ("run_date", run.manifest["run_date"]),
                            ("engine", engine)):
            if record[field] != want:
                problems.append(f"{field} {record[field]!r}, the manifest says {want!r}")
    return problems


def parse_jsonl(data: bytes, run: Run, engine: str) -> list[dict]:
    """Parse and validate one engine file; raise listing the first problems found."""
    records, problems = [], []
    for n, line in enumerate(data.decode("utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as e:
            problems.append(f"line {n}: not JSON ({e.msg})")
            continue
        if not isinstance(record, dict):
            problems.append(f"line {n}: not a JSON object")
            continue
        problems += [f"line {n}: {p}" for p in schema_problems(record, run, engine)]
        records.append(record)
    if problems:
        shown = "\n".join(problems[:10])
        raise ValueError(f"{run.file['key']}: {len(problems)} schema problems\n{shown}")
    return records


def to_row(record: dict, source_key: str) -> list:
    row = dict(record)
    row["run_date"] = date.fromisoformat(record["run_date"])
    row["requested_at"] = datetime.fromisoformat(record["requested_at"])
    row["est_cost_usd"] = float(record["est_cost_usd"])
    row["source_key"] = source_key
    return [row[c] for c in INSERT_COLUMNS]


def partition_expr(run_date: str, engine: str) -> str:
    # Both values are validated (ISO date, known engine) before reaching SQL.
    date.fromisoformat(run_date)
    if engine not in ENGINES:
        raise ValueError(f"unknown engine {engine!r}")
    return f"('{run_date}', '{engine}')"


def split_key(partition_key: str) -> tuple[str, str]:
    """(run_date, engine) of a partition key, whether Dagster hands over a str or a key."""
    if not isinstance(partition_key, MultiPartitionKey):
        partition_key = panel_partitions.get_partition_key_from_str(partition_key)
    dims = partition_key.keys_by_dimension
    return dims["run_date"], dims["engine"]


def write_staging(client, store: PanelStore, run_date: str, engine: str) -> dict:
    """Load the latest complete run into staging; return metadata about it."""
    run = latest_run(store, run_date, engine)
    if run is None:
        raise ValueError(f"no complete run (manifest) for {engine} on {run_date}")
    create_tables(client)
    client.command(f"ALTER TABLE {STAGING} DROP PARTITION {partition_expr(run_date, engine)}")
    records = parse_jsonl(store.get(run.file["key"]), run, engine)
    if records:
        client.insert(STAGING, [to_row(r, run.file["key"]) for r in records],
                      column_names=INSERT_COLUMNS)
    return {"run_id": run.run_id, "source_key": run.file["key"], "rows": len(records),
            "manifest_rows": run.file["rows"], "expected_rows": run.expected_rows,
            "prompt_version": run.manifest["prompt_version"]}


@asset(
    name="panel_responses",
    key_prefix=["staging"],
    partitions_def=panel_partitions,
    group_name="panel",
    kinds={"clickhouse", "s3"},
    description="One engine's day of panel answers, loaded from the latest complete run in "
    "R2 and waiting for the audit (write step of write-audit-publish).",
)
def panel_responses_staging(
    context: AssetExecutionContext, clickhouse: ClickHouseResource, panel_store: PanelStore
) -> MaterializeResult:
    run_date, engine = split_key(context.partition_key)
    meta = write_staging(clickhouse.get_client(), panel_store, run_date, engine)
    context.log.info(f"staged {meta['rows']} rows of run {meta['run_id']}")
    return MaterializeResult(metadata=meta)


# --- Audit (blocking) ----------------------------------------------------------------------


def _where(run_date: str, engine: str) -> str:
    partition_expr(run_date, engine)  # validates both
    return f"run_date = '{run_date}' AND engine = '{engine}'"


def audit_counts(client, run_date: str, engine: str) -> dict:
    row = client.query(f"""
        SELECT count(), uniqExact(run_id), any(run_id),
               uniqExact(response_id),
               uniqExact(run_id, prompt_id, sample_idx),
               countIf(status = 'error'),
               countIf(status = 'ok' AND trim(response_text) = '')
        FROM {STAGING} WHERE {_where(run_date, engine)}
    """).result_rows[0]
    keys = ["rows", "run_ids", "run_id", "response_ids", "distinct_calls", "errors",
            "empty_ok"]
    return dict(zip(keys, row))


def expected_rows(store: PanelStore, run_date: str, run_id: str) -> int:
    manifest = json.loads(store.get(manifest_key(run_date, run_id)))
    return manifest["prompt_count"] * manifest["samples_per_prompt"]


def _audit(context, clickhouse):
    run_date, engine = split_key(context.partition_key)
    return audit_counts(clickhouse.get_client(), run_date, engine), run_date, engine


AUDIT = {"asset": panel_responses_staging, "partitions_def": panel_partitions,
         "blocking": True}


@asset_check(**AUDIT, description="Exactly one run_id for this day and engine in staging; "
             "two mixed runs would each pass the duplicate check and double n.")
def one_run_id(context: AssetCheckExecutionContext, clickhouse: ClickHouseResource):
    c, _, _ = _audit(context, clickhouse)
    return AssetCheckResult(passed=c["run_ids"] == 1, metadata={"run_ids": c["run_ids"]})


@asset_check(**AUDIT, description="Row count = prompts x samples from the run's manifest "
             "(±0): failed calls are error rows, so nothing may be missing.")
def row_count_exact(context: AssetCheckExecutionContext, clickhouse: ClickHouseResource,
                    panel_store: PanelStore):
    c, run_date, _ = _audit(context, clickhouse)
    if c["run_ids"] != 1:
        return AssetCheckResult(passed=False, metadata={"rows": c["rows"],
                                                        "run_ids": c["run_ids"]})
    want = expected_rows(panel_store, run_date, c["run_id"])
    return AssetCheckResult(passed=c["rows"] == want,
                            metadata={"rows": c["rows"], "expected_rows": want})


@asset_check(**AUDIT, description="No duplicate (run_id, engine, prompt_id, sample_idx) or "
             "response_id; duplicates inflate n.")
def no_duplicate_calls(context: AssetCheckExecutionContext, clickhouse: ClickHouseResource):
    c, _, _ = _audit(context, clickhouse)
    return AssetCheckResult(
        passed=c["rows"] == c["distinct_calls"] == c["response_ids"],
        metadata={"rows": c["rows"], "distinct_calls": c["distinct_calls"],
                  "distinct_response_ids": c["response_ids"]})


@asset_check(**AUDIT, description=f"Error rate ≤ {ERROR_RATE_LIMIT:.0%}; above that the "
             "day's rates are unreliable.")
def error_rate_ok(context: AssetCheckExecutionContext, clickhouse: ClickHouseResource):
    c, _, _ = _audit(context, clickhouse)
    rate = c["errors"] / c["rows"] if c["rows"] else 1.0
    return AssetCheckResult(passed=rate <= ERROR_RATE_LIMIT,
                            metadata={"errors": c["errors"], "error_rate": round(rate, 4)})


@asset_check(**AUDIT, description="response_text is not empty when status = ok.")
def ok_answers_not_empty(context: AssetCheckExecutionContext, clickhouse: ClickHouseResource):
    c, _, _ = _audit(context, clickhouse)
    return AssetCheckResult(passed=c["empty_ok"] == 0, metadata={"empty_ok": c["empty_ok"]})


@asset_check(**AUDIT, description="staging and raw have identical columns and types, as "
             "REPLACE PARTITION needs (record fields are checked while writing).")
def tables_match_schema(context: AssetCheckExecutionContext, clickhouse: ClickHouseResource):
    client = clickhouse.get_client()
    cols = client.query(
        "SELECT database, name, type, position FROM system.columns "
        "WHERE (database, table) IN (('staging', 'panel_responses'), ('raw', 'panel_responses')) "
        "ORDER BY database, position").result_rows
    staging = [(n, t) for d, n, t, _ in cols if d == "staging"]
    raw = [(n, t) for d, n, t, _ in cols if d == "raw"]
    want = [*INSERT_COLUMNS, "loaded_at"]
    passed = staging == raw and [n for n, _ in staging] == want
    return AssetCheckResult(passed=passed, metadata={"staging_columns": len(staging),
                                                     "raw_columns": len(raw)})


AUDIT_CHECKS = [one_run_id, row_count_exact, no_duplicate_calls, error_rate_ok,
                ok_answers_not_empty, tables_match_schema]


# --- Publish -------------------------------------------------------------------------------


@asset(
    key_prefix=["raw"],
    partitions_def=panel_partitions,
    deps=[panel_responses_staging],
    # SPEC §7: warn when nothing new is published for 36 hours (seen only while Dagster
    # runs; the CloudWatch missing-invocation alarm covers the rest).
    freshness_policy=FreshnessPolicy.time_window(fail_window=timedelta(hours=48),
                                                 warn_window=timedelta(hours=36)),
    group_name="panel",
    kinds={"clickhouse"},
    description="Published panel answers, one row per API call. Each partition (day x "
    "engine) is swapped in atomically from staging after every audit check passed.",
)
def panel_responses(context: AssetExecutionContext,
                    clickhouse: ClickHouseResource) -> MaterializeResult:
    run_date, engine = split_key(context.partition_key)
    client = clickhouse.get_client()
    create_tables(client)
    part = partition_expr(run_date, engine)
    client.command(f"ALTER TABLE {RAW} REPLACE PARTITION {part} FROM {STAGING}")
    rows, run_id = client.query(
        f"SELECT count(), any(run_id) FROM {RAW} WHERE {_where(run_date, engine)}"
    ).result_rows[0]
    return MaterializeResult(metadata={"rows": rows, "run_id": run_id})


# --- Checks after publishing ---------------------------------------------------------------


def day_stats(client, run_date: str, engine: str) -> dict | None:
    row = client.query(f"""
        SELECT count(), uniqExact(run_id), any(run_id),
               arraySort(groupUniqArrayIf(assumeNotNull(model_returned),
                                          model_returned IS NOT NULL)),
               any(prompt_version), uniqExact(prompt_version),
               medianExactIf(lengthUTF8(response_text), status = 'ok'),
               countIf(status = 'ok'), countIf(status = 'ok' AND empty(citations)),
               sum(est_cost_usd)
        FROM {RAW} WHERE {_where(run_date, engine)}
    """).result_rows[0]
    if not row[0]:
        return None
    keys = ["rows", "run_ids", "run_id", "models", "prompt_version", "prompt_versions",
            "median_length", "ok", "zero_citation", "cost"]
    stats = dict(zip(keys, row))
    stats["zero_citation_share"] = stats["zero_citation"] / stats["ok"] if stats["ok"] else 0.0
    return stats


def earlier_days(client, run_date: str, engine: str, n: int = HISTORY_DAYS) -> list[dict]:
    """Stats of up to n published days before run_date for this engine, latest first."""
    days = client.query(
        f"SELECT DISTINCT run_date FROM {RAW} WHERE engine = %(e)s AND run_date < %(d)s "
        f"ORDER BY run_date DESC LIMIT {int(n)}",
        parameters={"e": engine, "d": date.fromisoformat(run_date)},
    ).result_columns
    return [day_stats(client, d.isoformat(), engine) for d in (days[0] if days else [])]


def _median(values: list[float]) -> float:
    s = sorted(values)
    mid = len(s) // 2
    return s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2


def warn_results(today: dict, history: list[dict], engine: str) -> dict[str, tuple[bool, dict]]:
    """The SPEC §7 warn checks for one published day: name -> (passed, metadata)."""
    prev = history[0] if history else None
    out = {}
    out["model_unchanged"] = (
        prev is None or today["models"] == prev["models"],
        {"models": ", ".join(today["models"]),
         "previous_models": ", ".join(prev["models"]) if prev else "no earlier day"})
    out["prompt_version_unchanged"] = (
        today["prompt_versions"] == 1 and (prev is None
                                           or today["prompt_version"] == prev["prompt_version"]),
        {"prompt_version": today["prompt_version"][:12],
         "previous": prev["prompt_version"][:12] if prev else "no earlier day"})
    if history:
        ref = _median([h["median_length"] for h in history])
        shift = abs(today["median_length"] / ref - 1) if ref else 0.0
        out["response_length_stable"] = (
            shift <= LENGTH_SHIFT_LIMIT,
            {"median_length": today["median_length"], "history_median": ref,
             "shift": round(shift, 3)})
        ref_share = _median([h["zero_citation_share"] for h in history])
        out["citations_present"] = (
            today["zero_citation_share"] <= ref_share + ZERO_CITATION_JUMP,
            {"zero_citation_share": round(today["zero_citation_share"], 3),
             "history_median": round(ref_share, 3)})
    else:
        note = {"note": "no earlier day to compare with"}
        out["response_length_stable"] = (True, {"median_length": today["median_length"], **note})
        out["citations_present"] = (
            True, {"zero_citation_share": round(today["zero_citation_share"], 3), **note})
    out["cost_under_cap"] = (today["cost"] <= COST_WARN_USD[engine],
                             {"est_cost_usd": round(today["cost"], 4),
                              "warn_above_usd": COST_WARN_USD[engine]})
    out["published_one_run"] = (today["run_ids"] == 1, {"run_ids": today["run_ids"],
                                                        "rows": today["rows"]})
    return out


def _warn(name: str, description: str, severity=AssetCheckSeverity.WARN):
    @asset_check(asset=panel_responses, partitions_def=panel_partitions, name=name,
                 description=description)
    def _check(context: AssetCheckExecutionContext, clickhouse: ClickHouseResource):
        run_date, engine = split_key(context.partition_key)
        client = clickhouse.get_client()
        today = day_stats(client, run_date, engine)
        if today is None:
            return AssetCheckResult(passed=False, severity=AssetCheckSeverity.ERROR,
                                    metadata={"rows": 0})
        passed, meta = warn_results(today, earlier_days(client, run_date, engine), engine)[name]
        return AssetCheckResult(passed=bool(passed), severity=severity, metadata=meta)

    return _check


PUBLISHED_CHECKS = [
    _warn("published_one_run", "The published partition holds one run_id and is not empty.",
          AssetCheckSeverity.ERROR),
    _warn("model_unchanged", "model_returned is the same as on the previous day; a change is "
          "expected now and then and is marked on the charts."),
    _warn("prompt_version_unchanged", "prompt_version is the same as on the previous day; a "
          "new prompt set restarts the p-chart."),
    _warn("response_length_stable", f"Median answer length within {LENGTH_SHIFT_LIMIT:.0%} "
          f"of the {HISTORY_DAYS}-day median; often a model or prompt change."),
    _warn("citations_present", "Share of ok answers with no citations is at most "
          f"{ZERO_CITATION_JUMP:.0%} points above the {HISTORY_DAYS}-day median; otherwise "
          "web search may have stopped."),
    _warn("cost_under_cap", "Estimated cost of the engine's day is under its warn threshold "
          f"({', '.join(f'{e} ${v:.2f}' for e, v in COST_WARN_USD.items())})."),
]
