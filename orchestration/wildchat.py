"""WildChat-4.8M: download each parquet file and load it into raw.wildchat_conversations.

One Dagster partition per parquet file (SPEC §4, §5). A partition downloads its file into
data/wildchat/ (skipped when a copy with the right SHA-256 is already there), then replaces
that file's ClickHouse partition, so any file can be reloaded on its own.
"""

import hashlib
import json
import os
import time
import urllib.request
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from dagster import (
    AssetCheckExecutionContext,
    AssetCheckResult,
    AssetCheckSeverity,
    AssetExecutionContext,
    MaterializeResult,
    StaticPartitionsDefinition,
    asset,
    asset_check,
)

from orchestration.resources import ClickHouseResource

INDEX = json.loads((Path(__file__).parent / "wildchat_files.json").read_text())
REPO = INDEX["repo"]
REVISION = INDEX["revision"]  # pinned commit, so the files and hashes can't change under us
EXPECTED_ROWS = INDEX["expected_rows"]  # num_examples on the dataset card
FILES = {f["name"]: f for f in INDEX["files"]}
DATA_DIR = Path(os.getenv("WILDCHAT_DIR", Path(__file__).parent.parent / "data" / "wildchat"))
TABLE = "raw.wildchat_conversations"
BATCH_ROWS = 2_000  # rows per insert; keeps memory per batch to a few tens of MB
DOWNLOAD_ATTEMPTS = 4  # network blips (DNS, dropped connections) are common over 15 GB
RETRY_BASE_SECONDS = 10

wildchat_files = StaticPartitionsDefinition(sorted(FILES))

# Only the columns the analysis needs (SPEC §5). Not loaded: `header` (user agent,
# accept-language) at both levels, `state`, per-turn location and usage fields, moderation.
CREATE_TABLE = f"""
CREATE TABLE IF NOT EXISTS {TABLE}
(
    conversation_id   Int64,
    conversation_hash String,
    model             LowCardinality(String),
    timestamp         DateTime64(6, 'UTC'),
    turn              UInt32,
    language          LowCardinality(String),
    country           LowCardinality(Nullable(String)),
    hashed_ip         String,
    toxic             Bool,
    redacted          Bool,
    conversation      Array(Tuple(
        role            LowCardinality(String),
        content         String,
        turn_identifier Int64,
        timestamp       Nullable(DateTime64(6, 'UTC')),
        language        LowCardinality(String),
        toxic           Bool,
        redacted        Bool
    )),
    source_file       LowCardinality(String),
    loaded_at         DateTime('UTC') DEFAULT now()
)
ENGINE = MergeTree
PARTITION BY source_file
ORDER BY (timestamp, conversation_id)
"""

TOP_COLUMNS = ["conversation_hash", "model", "timestamp", "turn", "language", "country",
               "hashed_ip", "toxic", "redacted"]
TURN_FIELDS = ["role", "content", "turn_identifier", "timestamp", "language", "toxic", "redacted"]


def file_url(name: str) -> str:
    return f"https://huggingface.co/datasets/{REPO}/resolve/{REVISION}/data/{name}"


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_downloaded(name: str, data_dir: Path = DATA_DIR) -> Path:
    """Return the local path of a verified copy, downloading it first if needed."""
    meta = FILES[name]
    path = data_dir / name
    if path.exists() and path.stat().st_size == meta["size"] and sha256_of(path) == meta["sha256"]:
        return path
    data_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(file_url(name), timeout=60) as resp, \
                    tmp.open("wb") as out:
                for chunk in iter(lambda: resp.read(1 << 20), b""):
                    out.write(chunk)
            got = sha256_of(tmp)
            if got != meta["sha256"]:  # usually a connection cut off mid-file
                raise ValueError(f"{name}: SHA-256 {got} of {tmp.stat().st_size} bytes does "
                                 f"not match the pinned {meta['sha256']} ({meta['size']} bytes)")
            tmp.rename(path)  # only a verified file ever gets the final name
            return path
        except (OSError, ValueError):  # URLError and timeouts are OSErrors
            tmp.unlink(missing_ok=True)
            if attempt == DOWNLOAD_ATTEMPTS:
                raise
            time.sleep(RETRY_BASE_SECONDS * 2 ** (attempt - 1))
    raise AssertionError("unreachable")


def to_load_batch(batch: pa.RecordBatch, source_file: str) -> pa.Table:
    """Reshape one parquet batch into the raw table's columns."""
    conv = batch.column("conversation")
    if conv.null_count:
        raise ValueError(f"{source_file}: {conv.null_count} conversations are null")
    empty = pc.sum(pc.equal(pc.list_value_length(conv), 0)).as_py()
    if empty:
        raise ValueError(f"{source_file}: {empty} conversations are empty")
    # One struct per turn across the batch; both flatten() calls respect slicing offsets.
    turns = conv.flatten()
    fields = dict(zip([f.name for f in turns.type], turns.flatten()))
    slim_turns = pa.StructArray.from_arrays([fields[f] for f in TURN_FIELDS], names=TURN_FIELDS)
    offsets = pc.subtract(conv.offsets, conv.offsets[0])  # rebase onto the flattened turns
    slim_conv = pa.ListArray.from_arrays(offsets, slim_turns)

    first_ids = pc.struct_field(pc.list_element(conv, 0), "turn_identifier")
    if first_ids.null_count:
        raise ValueError(f"{source_file}: {first_ids.null_count} rows have no first-turn id")

    columns = {"conversation_id": first_ids}
    columns |= {c: batch.column(c) for c in TOP_COLUMNS}
    columns["conversation"] = slim_conv
    columns["source_file"] = pa.array([source_file] * batch.num_rows, pa.string())
    return pa.table(columns)


def load_file(client, path: Path, source_file: str) -> int:
    """Replace source_file's partition with the contents of path; return rows inserted."""
    client.command(CREATE_TABLE)
    client.command(f"ALTER TABLE {TABLE} DROP PARTITION %(f)s", parameters={"f": source_file})
    read_columns = TOP_COLUMNS + ["conversation"]
    inserted = 0
    for batch in pq.ParquetFile(path).iter_batches(batch_size=BATCH_ROWS, columns=read_columns):
        table = to_load_batch(batch, source_file)
        client.insert_arrow(TABLE, table)
        inserted += table.num_rows
    return inserted


@asset(
    partitions_def=wildchat_files,
    key_prefix=["raw"],
    group_name="wildchat",
    kinds={"clickhouse", "parquet"},
    description=f"WildChat-4.8M ({REPO}@{REVISION[:7]}, ODC-BY), one partition per parquet "
    "file, one row per conversation.",
)
def wildchat_conversations(
    context: AssetExecutionContext, clickhouse: ClickHouseResource
) -> MaterializeResult:
    name = context.partition_key
    path = ensure_downloaded(name)
    expected = pq.ParquetFile(path).metadata.num_rows
    client = clickhouse.get_client()
    inserted = load_file(client, path, name)
    if inserted != expected:
        raise ValueError(f"{name}: inserted {inserted} rows, parquet footer says {expected}")
    return MaterializeResult(metadata={"rows": inserted, "source_file": name})


@asset_check(
    asset=wildchat_conversations,
    partitions_def=wildchat_files,
    blocking=True,
    description="This file's partition holds exactly the parquet footer's row count, with "
    "unique conversation_ids and no empty conversations.",
)
def partition_matches_source_file(
    context: AssetCheckExecutionContext, clickhouse: ClickHouseResource
) -> AssetCheckResult:
    name = context.partition_key
    expected = pq.ParquetFile(ensure_downloaded(name)).metadata.num_rows
    rows, distinct_ids, empty = clickhouse.get_client().query(
        f"SELECT count(), uniqExact(conversation_id), countIf(empty(conversation)) "
        f"FROM {TABLE} WHERE source_file = %(f)s",
        parameters={"f": name},
    ).result_rows[0]
    return AssetCheckResult(
        passed=bool(rows == expected and distinct_ids == rows and empty == 0),
        metadata={"rows": rows, "expected_rows": expected, "distinct_conversation_ids":
                  distinct_ids, "empty_conversations": empty},
    )


@asset_check(
    asset=wildchat_conversations,
    description=f"All {len(FILES)} files loaded: {EXPECTED_ROWS:,} rows as on the dataset "
    "card, conversation_id unique across files. Warns until the load is complete.",
)
def all_files_loaded(clickhouse: ClickHouseResource) -> AssetCheckResult:
    client = clickhouse.get_client()
    client.command(CREATE_TABLE)
    rows, distinct_ids, files = client.query(
        f"SELECT count(), uniqExact(conversation_id), uniqExact(source_file) FROM {TABLE}"
    ).result_rows[0]
    return AssetCheckResult(
        passed=bool(rows == EXPECTED_ROWS and distinct_ids == rows and files == len(FILES)),
        severity=AssetCheckSeverity.WARN,
        metadata={"rows": rows, "expected_rows": EXPECTED_ROWS, "distinct_conversation_ids":
                  distinct_ids, "files_loaded": files, "files_expected": len(FILES)},
    )
