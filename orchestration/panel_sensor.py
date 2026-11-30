"""Sensor: start write-audit-publish for each new run the collector finishes (SPEC §4).

Every 15 minutes while Dagster runs, list the manifests in R2. A run counts only once its
`_manifest.json` exists (the collector writes it last), so a half-written run is never
loaded. Each manifest asks for one run per engine file it lists; the run_key
(run_id + engine) makes Dagster start each at most once, and the asset itself always loads
the day's latest complete run, so a manual rerun simply replaces the day.
"""

import json

from dagster import (
    AddDynamicPartitionsRequest,
    DefaultSensorStatus,
    MultiPartitionKey,
    RunRequest,
    SensorEvaluationContext,
    SensorResult,
    define_asset_job,
    in_process_executor,
    sensor,
)

from orchestration.panel import (
    PREFIX,
    PanelStore,
    panel_partitions,
    panel_responses,
    panel_responses_staging,
    run_dates,
)

panel_wap_job = define_asset_job(
    "panel_write_audit_publish",
    selection=[panel_responses_staging, panel_responses],
    partitions_def=panel_partitions,
    # One process for every step. Dagster's default (multiprocess) starts a Python process
    # per step, each loading the whole code location; the two engines' runs start
    # together, and on the laptop some step processes died without a log, so OpenAI's
    # automatic load failed on 2026-11-27, -29 and -30 (DECISIONS #206). A run is 92 rows
    # and well under a minute, so parallel steps buy nothing.
    executor_def=in_process_executor,
    description="Load one engine's day into staging, audit it, and publish it if every "
    "blocking check passes.",
)


def new_requests(store: PanelStore, seen: set[str], known_dates: set[str]):
    """(new manifest keys, dates to add, run requests) for manifests not seen before."""
    keys = [k for k in store.list_keys(f"{PREFIX}/") if k.endswith("/_manifest.json")]
    fresh = sorted(set(keys) - seen)
    dates, requests = set(), []
    for key in fresh:
        manifest = json.loads(store.get(key))
        run_date = manifest["run_date"]
        if run_date not in known_dates:
            dates.add(run_date)
        for f in manifest["files"]:
            requests.append(RunRequest(
                run_key=f"{manifest['run_id']}:{f['engine']}",
                partition_key=MultiPartitionKey({"run_date": run_date, "engine": f["engine"]}),
                tags={"panel/run_id": manifest["run_id"]},
            ))
    return fresh, sorted(dates), requests


@sensor(job=panel_wap_job, minimum_interval_seconds=15 * 60,
        default_status=DefaultSensorStatus.RUNNING,
        description="Starts write-audit-publish for each engine file of every new run "
        "manifest in R2.")
def panel_manifest_sensor(context: SensorEvaluationContext, panel_store: PanelStore):
    seen = set(json.loads(context.cursor)) if context.cursor else set()
    known = set(context.instance.get_dynamic_partitions(run_dates.name))
    fresh, dates, requests = new_requests(panel_store, seen, known)
    if not fresh:
        return SensorResult(skip_reason="no new manifests")
    return SensorResult(
        run_requests=requests,
        dynamic_partitions_requests=[AddDynamicPartitionsRequest(run_dates.name, dates)]
        if dates else [],
        cursor=json.dumps(sorted(seen | set(fresh))),
    )
