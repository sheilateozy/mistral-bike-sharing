"""A stand-in for Cloud SQL's managed CSV import, for tests with no cloud."""

import csv
import datetime
import gzip
import pathlib
from collections.abc import Sequence
from typing import Any

import sqlalchemy
import sqlalchemy.ext.asyncio

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


def _value(text: str | None, kind: type) -> Any:
    """A CSV field as the Python value Postgres would store; an unquoted empty field is NULL."""
    if text is None:
        return None
    if kind is bool:
        return {"true": True, "false": False}[text]
    if kind is datetime.datetime:
        return datetime.datetime.fromisoformat(text)
    return kind(text)


class FileImporter:
    """Reads the gzipped CSV file as Cloud SQL's import does and appends its rows to the table.

    `keep` caps how many rows of each file are imported, to play an import that
    silently lost rows. `files` records every file it was given.
    """

    def __init__(self, session_factory: SessionFactory, keep: int | None = None) -> None:
        self.session_factory = session_factory
        self.keep = keep
        self.files: list[tuple[str, int]] = []

    async def import_csv(self, file: pathlib.Path, table: str, columns: Sequence[str]) -> None:
        """Append the rows of `file` to `table`, the fields going to `columns` in order."""
        async with self.session_factory() as session, session.begin():
            connection = await session.connection()
            target = await connection.run_sync(
                lambda sync: sqlalchemy.Table(table, sqlalchemy.MetaData(), autoload_with=sync)
            )
            kinds = [target.columns[name].type.python_type for name in columns]
            with gzip.open(file, "rt", newline="", encoding="utf-8") as lines:
                rows = [
                    {
                        name: _value(text, kind)
                        for name, text, kind in zip(columns, fields, kinds, strict=True)
                    }
                    for fields in csv.reader(lines, quoting=csv.QUOTE_NOTNULL)
                ][: self.keep]
            self.files.append((table, len(rows)))
            if rows:
                await session.execute(sqlalchemy.insert(target), rows)
