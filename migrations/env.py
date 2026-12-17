"""Alembic's entry point: connect to the collector's database and run the migrations.

The database URL comes from the settings (DATABASE_URL), never from alembic.ini.
Every table must be on `velib.shared.database_tables.Base.metadata`, because autogenerate only
sees the tables there; a missing one looks like a table to drop. The collector's
tables are defined in velib/shared/database_tables.py. The agent's are in velib/agent/tables.py, and
the eval's score rows in velib/evals/saving/evals_table.py; both are imported here so they
are on the metadata too.
"""

import logging.config

import alembic.context
import sqlalchemy

import velib.agent.tables
import velib.evals.saving.evals_table
import velib.shared.config
import velib.shared.database_tables

config = alembic.context.config
# Tests run migrations in-process and pass configure_logger=False, so Alembic's
# logging setup doesn't replace pytest's own log handlers.
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    logging.config.fileConfig(config.config_file_name)


def database_url() -> str:
    """The URL a caller put on the Alembic config, else DATABASE_URL (env or .env).

    Reads only the database part of the settings, so the collector's other
    required settings needn't be set to run a migration.
    """
    return (
        config.attributes.get("database_url") or velib.shared.config.DatabaseSettings().database_url
    )


def run_migrations_offline() -> None:
    """Write the migration SQL to stdout instead of running it (`alembic upgrade --sql`)."""
    alembic.context.configure(
        url=database_url(),
        target_metadata=velib.shared.database_tables.Base.metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with alembic.context.begin_transaction():
        alembic.context.run_migrations()


def run_migrations_online() -> None:
    """Connect to the database and run the migrations in one transaction."""
    engine = sqlalchemy.create_engine(database_url(), poolclass=sqlalchemy.pool.NullPool)
    with engine.connect() as connection:
        alembic.context.configure(
            connection=connection,
            target_metadata=velib.shared.database_tables.Base.metadata,
            # Compare the tables of schema `agent` too, not only the default schema.
            include_schemas=True,
        )
        with alembic.context.begin_transaction():
            alembic.context.run_migrations()


if alembic.context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
