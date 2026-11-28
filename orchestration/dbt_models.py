"""dbt models as Dagster assets; each dbt test becomes an asset check on its model."""

import subprocess
import sys
from pathlib import Path

from dagster import AssetExecutionContext
from dagster_dbt import DbtCliResource, DbtProject, dbt_assets

DBT_DIR = Path(__file__).resolve().parent.parent / "dbt"
# dbt from the same venv as Dagster, so `make dagster` needs no PATH changes.
DBT_EXECUTABLE = Path(sys.executable).parent / "dbt"

dbt_project = DbtProject(project_dir=DBT_DIR, profiles_dir=DBT_DIR)

# Parse on a fresh clone or in CI (no manifest yet), and under `dagster dev` so model edits
# show up. Runs the venv's dbt: dagster-dbt's own preparer looks for `dbt` on PATH.
if not dbt_project.manifest_path.exists() or dbt_project.preparer.using_dagster_dev():
    subprocess.run(
        [str(DBT_EXECUTABLE), "parse", "--quiet", "--project-dir", str(DBT_DIR),
         "--profiles-dir", str(DBT_DIR)],
        check=True,
    )


@dbt_assets(manifest=dbt_project.manifest_path, project=dbt_project)
def dbt_models(context: AssetExecutionContext, dbt: DbtCliResource):
    """`dbt build` on the selected models: builds each one, then runs its tests."""
    yield from dbt.cli(["build"], context=context).stream()


def dbt_resource() -> DbtCliResource:
    return DbtCliResource(project_dir=dbt_project, dbt_executable=str(DBT_EXECUTABLE))
