import json
import os

import pytest
from dagster import DagsterInstance, MultiPartitionKey, materialize

from orchestration import panel
from orchestration.panel import (
    PanelStore,
    Run,
    latest_run,
    parse_jsonl,
    schema_problems,
    split_key,
    warn_results,
)
from orchestration.panel_sensor import new_requests
from orchestration.resources import clickhouse_from_env

DAY = "2000-01-01"  # far before the panel, so the live test never touches real days


def record(run_id="20000101T140000Z-aaaa0001", engine="openai", prompt_id="p-01",
           sample_idx=0, **over):
    r = {
        "response_id": f"{run_id}-{engine}-{prompt_id}-{sample_idx}",
        "run_id": run_id, "run_date": DAY, "engine": engine,
        "model_requested": "m", "model_returned": "m",
        "prompt_id": prompt_id, "prompt_version": "v1", "category": "laptops",
        "sample_idx": sample_idx, "request_params": "{}",
        "requested_at": "2000-01-01T14:00:00+00:00", "latency_ms": 10,
        "status": "ok", "error_message": None, "response_text": "Try a ThinkPad.",
        "citations": ["https://example.com"], "input_tokens": 1, "output_tokens": 2,
        "search_calls": 1, "est_cost_usd": 0.01,
    }
    return r | over


def write_run(root, run_id, records_by_engine, prompt_count=2, samples=2, manifest=True,
              raw_lines=None):
    """Lay out one collector run under root exactly as the Lambda writes it to R2."""
    prefix = root / "raw" / "panel" / f"dt={DAY}" / f"run={run_id}"
    prefix.mkdir(parents=True)
    files = []
    for engine, recs in records_by_engine.items():
        key = f"raw/panel/dt={DAY}/run={run_id}/{engine}.jsonl"
        lines = raw_lines or [json.dumps(r) for r in recs]
        (root / key).write_text("\n".join(lines) + "\n")
        files.append({"engine": engine, "key": key, "rows": len(lines), "errors": 0,
                      "est_cost_usd": 0.0})
    if manifest:
        (prefix / "_manifest.json").write_text(json.dumps({
            "run_id": run_id, "run_date": DAY, "prompt_version": "v1",
            "samples_per_prompt": samples, "prompt_count": prompt_count, "files": files}))


def full_run(run_id, engine="openai", **over):
    return [record(run_id, engine, f"p-0{p}", s, **over) for p in (1, 2) for s in (0, 1)]


def _run(run_id="r1"):
    return Run(run_id, {"run_date": DAY, "prompt_count": 2, "samples_per_prompt": 2},
               {"key": "k", "rows": 4})


# --- offline ------------------------------------------------------------------------------


def test_latest_complete_run_wins_and_runs_without_manifest_are_ignored(tmp_path):
    a, b, c = "20000101T140000Z-a", "20000101T150000Z-b", "20000101T160000Z-c"
    write_run(tmp_path, a, {"openai": full_run(a), "gemini": full_run(a, "gemini")})
    write_run(tmp_path, b, {"gemini": full_run(b, "gemini")})  # a gemini-only rerun
    write_run(tmp_path, c, {"openai": full_run(c)}, manifest=False)  # half-written
    store = PanelStore(local_dir=str(tmp_path))
    assert latest_run(store, DAY, "openai").run_id == a
    assert latest_run(store, DAY, "gemini").run_id == b
    assert latest_run(store, "2000-01-02", "openai") is None


def test_a_good_record_fits_the_schema():
    assert schema_problems(record("r1"), _run(), "openai") == []


@pytest.mark.parametrize("over, problem", [
    ({"sample_idx": "0"}, "sample_idx has type str"),
    ({"sample_idx": True}, "sample_idx has type bool"),
    ({"response_text": None}, "response_text has type NoneType"),
    ({"status": "maybe"}, "status 'maybe'"),
    ({"citations": [1]}, "citations must be strings"),
    ({"engine": "gemini"}, "engine 'gemini', the manifest says 'openai'"),
    ({"run_id": "other"}, "run_id 'other'"),
    ({"new_field": 1}, "unexpected fields ['new_field']"),
])
def test_schema_problems_are_named(over, problem):
    assert any(problem in p for p in schema_problems(record("r1") | over, _run(), "openai"))


def test_missing_fields_are_named():
    r = record("r1")
    del r["citations"]
    assert schema_problems(r, _run(), "openai") == ["missing fields ['citations']"]


def test_parse_jsonl_refuses_a_broken_line():
    good = json.dumps(record("r1"))
    with pytest.raises(ValueError, match="line 2: not JSON"):
        parse_jsonl(f"{good}\n{good[:40]}\n".encode(), _run(), "openai")


def _day(**over):
    d = {"rows": 96, "run_ids": 1, "run_id": "r", "models": ["m"], "prompt_version": "v1",
         "prompt_versions": 1, "median_length": 1000, "ok": 96, "zero_citation": 5,
         "zero_citation_share": 0.05, "cost": 1.0}
    return d | over


def test_warn_checks_pass_on_a_normal_day_and_without_history():
    assert all(p for p, _ in warn_results(_day(), [_day()] * 7, "openai").values())
    assert all(p for p, _ in warn_results(_day(), [], "openai").values())


@pytest.mark.parametrize("today, name", [
    (_day(models=["m2"]), "model_unchanged"),
    (_day(prompt_version="v2"), "prompt_version_unchanged"),
    (_day(prompt_versions=2), "prompt_version_unchanged"),
    (_day(median_length=1600), "response_length_stable"),
    (_day(median_length=400), "response_length_stable"),
    (_day(zero_citation_share=0.30), "citations_present"),
    (_day(cost=1.90), "cost_under_cap"),
    (_day(run_ids=2), "published_one_run"),
])
def test_each_warn_check_fires_on_its_own_change(today, name):
    results = warn_results(today, [_day()] * 7, "openai")
    assert [n for n, (p, _) in results.items() if not p] == [name]


def test_cost_threshold_is_per_engine():
    assert warn_results(_day(cost=3.0), [], "gemini")["cost_under_cap"][0]
    assert not warn_results(_day(cost=3.0), [], "openai")["cost_under_cap"][0]


def test_split_key_accepts_a_string_or_a_key():
    key = MultiPartitionKey({"run_date": DAY, "engine": "gemini"})
    assert split_key(key) == split_key(str(key)) == (DAY, "gemini")


def test_sensor_requests_one_run_per_engine_file_of_new_manifests(tmp_path):
    a, b = "20000101T140000Z-a", "20000101T150000Z-b"
    write_run(tmp_path, a, {"openai": full_run(a), "gemini": full_run(a, "gemini")})
    write_run(tmp_path, b, {"gemini": full_run(b, "gemini")})
    store = PanelStore(local_dir=str(tmp_path))
    fresh, dates, requests = new_requests(store, seen=set(), known_dates=set())
    assert len(fresh) == 2 and dates == [DAY]
    assert sorted(r.run_key for r in requests) == [f"{a}:gemini", f"{a}:openai", f"{b}:gemini"]
    # Seen manifests are skipped, and a known date isn't added again.
    fresh2, dates2, requests2 = new_requests(store, seen={fresh[0]}, known_dates={DAY})
    assert fresh2 == [fresh[1]] and dates2 == [] and len(requests2) == 1


# --- live: the whole write-audit-publish against ClickHouse ------------------------------

live = pytest.mark.skipif(os.getenv("CLICKHOUSE_LIVE") != "1",
                          reason="set CLICKHOUSE_LIVE=1 with ClickHouse running")


def _wap(store_dir, engine="openai"):
    instance = DagsterInstance.ephemeral()
    instance.add_dynamic_partitions(panel.run_dates.name, [DAY])
    return materialize(
        [panel.panel_responses_staging, panel.panel_responses, *panel.AUDIT_CHECKS,
         *panel.PUBLISHED_CHECKS],
        partition_key=MultiPartitionKey({"run_date": DAY, "engine": engine}),
        resources={"clickhouse": clickhouse_from_env(),
                   "panel_store": PanelStore(local_dir=str(store_dir))},
        instance=instance, raise_on_error=False)


def _published(client, table=panel.RAW):
    return client.query(f"SELECT count(), groupUniqArray(run_id) FROM {table} "
                        f"WHERE run_date = '{DAY}' AND engine = 'openai'").result_rows[0]


def _failed_checks(result):
    return sorted(e.event_specific_data.asset_check_key.name for e in result.all_events
                  if e.event_type_value == "ASSET_CHECK_EVALUATION"
                  and not e.event_specific_data.passed)


@pytest.fixture
def client():
    c = clickhouse_from_env().get_client()
    panel.create_tables(c)
    yield c
    for table in (panel.STAGING, panel.RAW):
        c.command(f"ALTER TABLE {table} DROP PARTITION ('{DAY}', 'openai')")


@live
def test_write_audit_publish_end_to_end(tmp_path, client):
    good, dup, broken, rerun = ("20000101T140000Z-good", "20000101T150000Z-dup",
                                "20000101T160000Z-broken", "20000101T170000Z-rerun")
    write_run(tmp_path, good, {"openai": full_run(good)})
    result = _wap(tmp_path)
    assert result.success and _failed_checks(result) == []
    assert _published(client) == (4, [good])

    # A duplicated call: staged, the blocking audit fails, nothing is published.
    recs = full_run(dup)
    recs[1] = {**recs[0], "response_id": "another-id"}
    write_run(tmp_path, dup, {"openai": recs})
    result = _wap(tmp_path)
    assert not result.success
    assert "no_duplicate_calls" in _failed_checks(result)
    assert _published(client) == (4, [good])  # the earlier version stays published
    assert _published(client, panel.STAGING) == (4, [dup])  # bad data kept to investigate

    # A cut-off line: the write step fails, the audit never runs, nothing is published.
    lines = [json.dumps(r) for r in full_run(broken)]
    lines[2] = lines[2][:50]
    write_run(tmp_path, broken, {"openai": []}, raw_lines=lines)
    result = _wap(tmp_path)
    assert not result.success
    assert _published(client) == (4, [good])

    # A clean rerun replaces the day instead of adding to it.
    write_run(tmp_path, rerun, {"openai": full_run(rerun)})
    result = _wap(tmp_path)
    assert result.success
    assert _published(client) == (4, [rerun])


def test_dbt_panel_vars_match_the_prompt_file():
    # The marts test n ≤ panel_samples_per_prompt, and is_panel keys on the prompt file's
    # hash; both must follow collector/src/prompts.yaml, or the panel days would vanish
    # from the marts or their n test would be wrong.
    import hashlib

    import yaml

    from orchestration.dbt_models import DBT_DIR

    prompts = DBT_DIR.parent / "collector" / "src" / "prompts.yaml"
    dbt_vars = yaml.safe_load((DBT_DIR / "dbt_project.yml").read_text())["vars"]
    assert dbt_vars["panel_samples_per_prompt"] == yaml.safe_load(prompts.read_text())["samples_per_prompt"]
    assert dbt_vars["panel_prompt_version"] == hashlib.sha256(prompts.read_bytes()).hexdigest()


def test_panel_job_runs_in_one_process():
    # Sensor-launched runs use the job's executor; the multiprocess default crashed steps
    # when both engines' runs started at once (DECISIONS #206).
    from orchestration.definitions import defs

    assert defs.resolve_job_def("panel_write_audit_publish").executor_def.name == "in_process"
