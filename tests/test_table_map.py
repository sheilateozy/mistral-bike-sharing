"""The table map for the LLM prompt names every hourly table and view, and every column of each."""

import importlib.resources
import re

import sqlalchemy

from tests.test_migrations import HOURLY, VIEWS


def test_the_table_map_names_every_column_of_the_hourly_tables_and_views(
    database_url: str,
) -> None:
    table_map = (importlib.resources.files("velib") / "table_map.md").read_text()
    words = set(re.findall(r"\w+", table_map))
    engine = sqlalchemy.create_engine(database_url)
    with engine.connect() as connection:
        inspector = sqlalchemy.inspect(connection)
        names = {
            name: [column["name"] for column in inspector.get_columns(name)]
            for name in HOURLY | VIEWS
        }
    engine.dispose()

    assert len(names["station_hourly_model"]) == 25
    assert [name for name in names if name not in words] == []
    assert [
        f"{name}.{column}"
        for name, columns in names.items()
        for column in columns
        if column not in words
    ] == []
