"""The agent's table map for the LLM prompt names every agent table and every column of each."""

import importlib.resources
import re

import sqlalchemy

from velib.agent import tables
from velib.models import Base

# The tables the LLM reads; the two log tables are named but not described.
DESCRIBED = (
    tables.ForecastRun,
    tables.Forecast,
    tables.ForecastScore,
    tables.Plan,
    tables.PlanCurve,
    tables.PlanScore,
)


def test_the_agent_table_map_names_every_column_and_warns_about_the_curve() -> None:
    table_map = (importlib.resources.files("velib.agent") / "table_map_agent.md").read_text()
    words = set(re.findall(r"\w+", table_map))

    agent_tables = [table for table in Base.metadata.sorted_tables if table.schema == tables.SCHEMA]
    assert [table.fullname for table in agent_tables if table.fullname not in table_map] == []
    assert [
        f"{model.__tablename__}.{column.name}"
        for model in DESCRIBED
        for column in sqlalchemy.inspect(model).columns
        if column.name not in words
    ] == []
    assert "when the forecast is wrong the curve is wrong in the same way" in table_map
