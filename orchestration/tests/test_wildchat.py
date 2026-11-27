import datetime as dt
import hashlib
import io
import os
import urllib.error

import pyarrow as pa
import pytest

from orchestration import wildchat

TS = dt.datetime(2024, 1, 2, 3, 4, 5)


def turn(role, content, tid, ts=None):
    # Includes fields the loader must drop (header, hashed_ip, state).
    return {"role": role, "content": content, "turn_identifier": tid, "timestamp": ts,
            "language": "English", "toxic": False, "redacted": False,
            "header": {"accept-language": "en", "user-agent": "x"}, "hashed_ip": "h",
            "state": "Ohio"}


def source_batch() -> pa.RecordBatch:
    rows = [
        [turn("user", "best laptop?", 11), turn("assistant", "Try X.", 11, TS)],
        [turn("user", "hi", 21), turn("assistant", "hello", 21, TS),
         turn("user", "more", 22), turn("assistant", "sure", 22, TS)],
        [turn("user", "vpn?", 31), turn("assistant", "Y.", 31, TS)],
    ]
    return pa.RecordBatch.from_pydict({
        "conversation_hash": ["a", "b", "a"], "model": ["gpt-4o"] * 3, "timestamp": [TS] * 3,
        "turn": [1, 2, 1], "language": ["English"] * 3, "country": ["US", None, "DE"],
        "hashed_ip": ["h1", "h2", "h3"], "toxic": [False] * 3, "redacted": [False] * 3,
        "conversation": rows, "state": ["Ohio", None, None],
    })


def test_index_matches_dataset_card():
    assert len(wildchat.FILES) == 86
    assert len(wildchat.wildchat_files.get_partition_keys()) == 86
    assert wildchat.EXPECTED_ROWS == 3_199_860
    assert len(wildchat.REVISION) == 40


def test_to_load_batch_shapes_rows():
    out = wildchat.to_load_batch(source_batch(), "f.parquet")
    assert out.column_names == ["conversation_id", *wildchat.TOP_COLUMNS, "conversation",
                                "source_file"]
    assert out["conversation_id"].to_pylist() == [11, 21, 31]
    convs = out["conversation"].to_pylist()
    assert [len(c) for c in convs] == [2, 4, 2]
    assert list(convs[1][2]) == wildchat.TURN_FIELDS  # header, hashed_ip, state dropped
    assert convs[1][2]["content"] == "more"
    assert out["source_file"].to_pylist() == ["f.parquet"] * 3


def test_to_load_batch_handles_sliced_batches():
    out = wildchat.to_load_batch(source_batch().slice(1, 2), "f.parquet")
    assert out["conversation_id"].to_pylist() == [21, 31]
    assert [c[0]["content"] for c in out["conversation"].to_pylist()] == ["hi", "vpn?"]


def test_to_load_batch_rejects_empty_conversation():
    batch = source_batch()
    conv = batch.column("conversation").to_pylist()
    conv[0] = []
    bad = batch.set_column(batch.schema.get_field_index("conversation"), "conversation",
                           pa.array(conv, batch.schema.field("conversation").type))
    with pytest.raises(ValueError, match="are empty"):
        wildchat.to_load_batch(bad, "f.parquet")


def fake_file(monkeypatch, body: bytes, sha: str, responses=None):
    """Fake the download; `responses` lists what each call returns (bytes or an exception)."""
    monkeypatch.setitem(wildchat.FILES, "x.parquet", {"name": "x.parquet", "size": len(body),
                                                      "sha256": sha})
    monkeypatch.setattr(wildchat, "RETRY_BASE_SECONDS", 0)
    calls = []

    def urlopen(url, timeout):
        calls.append(url)
        result = responses.pop(0) if responses else body
        if isinstance(result, Exception):
            raise result
        return io.BytesIO(result)

    monkeypatch.setattr(wildchat.urllib.request, "urlopen", urlopen)
    return calls


def test_download_verifies_and_skips_existing(tmp_path, monkeypatch):
    body = b"parquet bytes"
    calls = fake_file(monkeypatch, body, hashlib.sha256(body).hexdigest())
    path = wildchat.ensure_downloaded("x.parquet", tmp_path)
    assert path.read_bytes() == body
    assert wildchat.REVISION in calls[0]
    wildchat.ensure_downloaded("x.parquet", tmp_path)
    assert len(calls) == 1  # second call reuses the verified copy


def test_download_rejects_bad_hash(tmp_path, monkeypatch):
    calls = fake_file(monkeypatch, b"tampered", "0" * 64)
    with pytest.raises(ValueError, match="does not match"):
        wildchat.ensure_downloaded("x.parquet", tmp_path)
    assert len(calls) == wildchat.DOWNLOAD_ATTEMPTS
    assert list(tmp_path.iterdir()) == []  # no partial or unverified file left behind


def test_download_retries_dns_failure_and_truncated_file(tmp_path, monkeypatch):
    body = b"parquet bytes"
    dns = urllib.error.URLError("Temporary failure in name resolution")
    calls = fake_file(monkeypatch, body, hashlib.sha256(body).hexdigest(),
                      responses=[dns, body[:5], body])
    assert wildchat.ensure_downloaded("x.parquet", tmp_path).read_bytes() == body
    assert len(calls) == 3
    assert [p.name for p in tmp_path.iterdir()] == ["x.parquet"]


@pytest.mark.skipif(
    os.getenv("CLICKHOUSE_LIVE") != "1", reason="set CLICKHOUSE_LIVE=1 with ClickHouse running"
)
def test_load_round_trip_in_clickhouse(tmp_path):
    """Loads the fixture under a throwaway partition, reloads it, and removes it."""
    import pyarrow.parquet as pq

    from orchestration.resources import clickhouse_from_env

    path = tmp_path / "fixture.parquet"
    pq.write_table(pa.Table.from_batches([source_batch()]), path)
    client = clickhouse_from_env().get_client()
    name = "_test_fixture.parquet"
    try:
        assert wildchat.load_file(client, path, name) == 3
        assert wildchat.load_file(client, path, name) == 3  # reload replaces, never appends
        rows = client.query(
            f"SELECT conversation_id, country, length(conversation), conversation[2].4 "
            f"FROM {wildchat.TABLE} WHERE source_file = %(f)s ORDER BY conversation_id",
            parameters={"f": name},
        ).result_rows
        assert [r[:3] for r in rows] == [(11, "US", 2), (21, None, 4), (31, "DE", 2)]
        assert all(r[3].replace(tzinfo=None) == TS for r in rows)  # assistant turn time
    finally:
        client.command(f"ALTER TABLE {wildchat.TABLE} DROP PARTITION %(f)s",
                       parameters={"f": name})
