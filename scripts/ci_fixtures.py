"""Load the CI fixtures into an empty ClickHouse, so `dbt build` has sources (SPEC §10).

    python scripts/ci_fixtures.py

Creates the raw and staging databases and the three raw tables with the same DDL the
Dagster assets use, then inserts dbt/fixtures/ci/<table>.jsonl into raw.<table>. The
fixtures are synthetic: no WildChat text and no real panel answer is in the repo.

Refuses to run if any of those tables already holds rows, so it can never mix fixture
rows into real data (raw data is immutable, CLAUDE.md).
"""

import sys
from pathlib import Path

from orchestration import panel, wildchat, wildchat_intent_llm
from orchestration.resources import clickhouse_from_env

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "dbt" / "fixtures" / "ci"

# raw table -> its CREATE TABLE statement(s), taken from the asset code.
TABLES = {
    wildchat.TABLE: [wildchat.CREATE_TABLE],
    wildchat_intent_llm.TABLE: [wildchat_intent_llm.CREATE_TABLE],
    panel.RAW: [f"CREATE TABLE IF NOT EXISTS {t} {panel.COLUMNS}" for t in (panel.STAGING, panel.RAW)],
}


def fixture_path(table: str) -> Path:
    return FIXTURES / f"{table.split('.', 1)[1]}.jsonl"


def nonempty_tables(client) -> list[str]:
    found = []
    for table in TABLES:
        db, name = table.split(".", 1)
        exists = client.command(
            f"SELECT count() FROM system.tables WHERE database = '{db}' AND name = '{name}'")
        if int(exists) and int(client.command(f"SELECT count() FROM {table}")):
            found.append(table)
    return found


def load(client) -> dict[str, int]:
    busy = nonempty_tables(client)
    if busy:
        raise SystemExit(f"Refusing to load CI fixtures: {', '.join(busy)} already hold rows.")
    client.command("CREATE DATABASE IF NOT EXISTS raw")
    client.command("CREATE DATABASE IF NOT EXISTS staging")
    counts = {}
    for table, ddl in TABLES.items():
        for statement in ddl:
            client.command(statement)
        data = fixture_path(table).read_bytes()
        client.raw_insert(table, insert_block=data, fmt="JSONEachRow")
        counts[table] = int(client.command(f"SELECT count() FROM {table}"))
    return counts


def main() -> int:
    for table, n in load(clickhouse_from_env().get_client()).items():
        print(f"{table}: {n} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
