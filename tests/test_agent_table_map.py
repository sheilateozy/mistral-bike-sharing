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
# The hourly job's tables, added before the map is written for them. Remove each
# name here once the map names it.
AWAITING_THE_MAP = {"agent_hours", "needs", "anomalies", "decisions"}
# Tables the LLM must never see, so the map must never name them: how its moves scored.
NEVER_IN_THE_MAP = {"evals"}


def test_the_agent_table_map_names_every_column_and_warns_about_the_curve() -> None:
    table_map = (importlib.resources.files("velib.agent") / "table_map_agent.md").read_text()
    words = set(re.findall(r"\w+", table_map))

    agent_tables = [table for table in Base.metadata.sorted_tables if table.schema == tables.SCHEMA]
    assert [
        table.name
        for table in agent_tables
        if table.name not in words and table.name not in AWAITING_THE_MAP | NEVER_IN_THE_MAP
    ] == []
    assert not NEVER_IN_THE_MAP & words
    assert [
        f"{model.__tablename__}.{column.name}"
        for model in DESCRIBED
        for column in sqlalchemy.inspect(model).columns
        if column.name not in words
    ] == []
    assert "when the forecast is wrong the curve is wrong in the same way" in table_map
