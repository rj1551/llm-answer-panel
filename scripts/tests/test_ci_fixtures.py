import json

import pytest

from ci_fixtures import TABLES, fixture_path, load


class FakeClient:
    """Answers the two count queries; `rows` maps table -> row count (absent = no table)."""

    def __init__(self, rows):
        self.rows = rows
        self.commands = []

    def command(self, sql):
        self.commands.append(sql)
        if "system.tables" in sql:
            return int(any(f"name = '{t.split('.')[1]}'" in sql for t in self.rows))
        if sql.startswith("SELECT count() FROM "):
            return self.rows.get(sql.removeprefix("SELECT count() FROM "), 0)
        return None

    def raw_insert(self, table, insert_block, fmt):
        self.rows[table] = len(insert_block.splitlines())


def test_every_raw_table_has_a_parseable_fixture():
    for table in TABLES:
        lines = fixture_path(table).read_text().splitlines()
        assert lines, table
        for line in lines:
            json.loads(line)


def test_refuses_a_database_with_raw_rows():
    client = FakeClient({"raw.panel_responses": 4000})
    with pytest.raises(SystemExit, match="raw.panel_responses"):
        load(client)
    assert not any(c.startswith("CREATE") for c in client.commands)


def test_loads_into_empty_tables():
    client = FakeClient({"raw.wildchat_conversations": 0})
    counts = load(client)
    assert set(counts) == set(TABLES)
    assert all(n > 0 for n in counts.values())
