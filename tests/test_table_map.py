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

    assert len(names["station_hourly_model"]) == 26
    assert [name for name in names if name not in words] == []
    assert [
        f"{name}.{column}"
        for name, columns in names.items()
        for column in columns
        if column not in words
    ] == []


def test_the_table_map_says_which_hours_the_model_view_hides() -> None:
    table_map = (importlib.resources.files("velib") / "table_map.md").read_text()
    [pickups_model] = [
        line for line in table_map.splitlines() if line.startswith("| `pickups_model` |")
    ]

    assert "at least 45 minutes" in pickups_model
    assert "`flow_marks = 4`" in pickups_model
    assert "out of service at half or more of the hour's status checks" in pickups_model
    assert "`marks_out_of_service * 2 >= status_marks`" in pickups_model
    [returns_model] = [
        line for line in table_map.splitlines() if line.startswith("| `returns_model` |")
    ]
    assert "The same for returns" in returns_model
    assert "NULL in the same closed hours" in returns_model


def test_the_table_map_says_the_weather_that_happened_is_kept_current() -> None:
    table_map = (importlib.resources.files("velib") / "table_map.md").read_text()
    [actuals] = [
        line for line in table_map.splitlines() if line.startswith("`weather_actuals_hourly`")
    ]

    assert "not kept up to date" not in actuals
    assert "refreshes it every hour at 50 past" in actuals
    assert "up to the 15-minute step just before the fetch" in actuals
    assert "the newest hour is usually not complete: keep `steps = 4`" in actuals
    assert "The last two days can still change with each fetch" in actuals
    assert "because the weather service revises them" in actuals
    assert "an older hour never changes once it is there" in actuals
