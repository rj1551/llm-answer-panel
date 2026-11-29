"""Manual panel operations (SPEC §4); the sensor does the same loads on its own.

    python scripts/panel_ops.py load DATE ENGINE   # write-audit-publish one engine's day
    python scripts/panel_ops.py copy DATE          # copy a day from R2 to data/panel_drill/

`load` reads R2, or the folder in PANEL_LOCAL_DIR when set. For the break-a-file drill,
copy a day, edit a file under data/panel_drill/, then load it with
PANEL_LOCAL_DIR=data/panel_drill: the audit should fail and raw should stay as it was.
R2 itself is never written, so its raw files stay immutable.
"""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DRILL_DIR = ROOT / "data" / "panel_drill"


def load(run_date: str, engine: str) -> bool:
    from dagster import DagsterInstance, MultiPartitionKey

    from orchestration.definitions import defs
    from orchestration.panel import run_dates

    instance = DagsterInstance.get()
    if not instance.has_dynamic_partition(run_dates.name, run_date):
        instance.add_dynamic_partitions(run_dates.name, [run_date])
    job = defs.resolve_job_def("panel_write_audit_publish")
    result = job.execute_in_process(
        instance=instance, raise_on_error=False,
        partition_key=MultiPartitionKey({"run_date": run_date, "engine": engine}))
    for event in result.all_events:
        if event.event_type_value == "ASSET_CHECK_EVALUATION":
            check = event.event_specific_data
            status = "pass" if check.passed else f"FAIL ({check.severity.value})"
            meta = {k: v.value for k, v in check.metadata.items()}
            print(f"  {check.asset_check_key.asset_key.to_user_string():24} "
                  f"{check.asset_check_key.name:26} {status:13} {meta}")
        elif event.event_type_value == "STEP_FAILURE":
            print(f"  step {event.step_key} failed: "
                  f"{event.event_specific_data.error.message.strip()[:600]}")
        elif event.event_type_value == "ASSET_MATERIALIZATION":
            print(f"  materialized {event.asset_key.to_user_string()}")
    published = any(e.event_type_value == "ASSET_MATERIALIZATION"
                    and e.asset_key.path == ["raw", "panel_responses"]
                    for e in result.all_events)
    print(f"{engine} {run_date}: {'PUBLISHED' if published else 'NOT published'}")
    return result.success


def copy(run_date: str) -> None:
    from orchestration.panel import PREFIX, PanelStore

    # Always from R2, whatever PANEL_LOCAL_DIR says.
    store = PanelStore(endpoint_url=os.environ["R2_ENDPOINT_URL"], bucket=os.environ["R2_BUCKET"],
                       access_key_id=os.environ["R2_ACCESS_KEY_ID"],
                       secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"])
    keys = store.list_keys(f"{PREFIX}/dt={run_date}/")
    if not keys:
        sys.exit(f"nothing in R2 for {run_date}")
    for key in keys:
        dest = DRILL_DIR / key
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(store.get(key))
        print(f"copied {key}")


if __name__ == "__main__":
    load_dotenv(ROOT / ".env")
    args = sys.argv[1:]
    if args[:1] == ["load"] and len(args) == 3:
        sys.exit(0 if load(args[1], args[2]) else 1)
    if args[:1] == ["copy"] and len(args) == 2:
        copy(args[1])
    else:
        sys.exit(__doc__)
