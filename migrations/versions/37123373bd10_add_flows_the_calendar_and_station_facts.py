"""add flows, the calendar and station facts

Revision ID: 37123373bd10
Revises: 15e5c56b9a7f
Create Date: 2026-12-12 23:28:27.311614
"""

from collections.abc import Sequence

import alembic.op as op
import sqlalchemy as sa

# Revision identifiers, used by Alembic.
revision: str = "37123373bd10"
down_revision: str | Sequence[str] | None = "15e5c56b9a7f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Apply this revision's schema change."""
    op.create_table(
        "calendar_days",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("day_type", sa.String(), nullable=False),
        sa.Column("is_public_holiday", sa.Boolean(), nullable=False),
        sa.Column("is_school_holiday", sa.Boolean(), nullable=False),
        sa.Column("holiday_name", sa.String(), nullable=True),
        sa.Column("school_holiday_name", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("day", name=op.f("pk_calendar_days")),
    )
    op.create_table(
        "flows_15min",
        sa.Column("station_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("pickups", sa.Integer(), nullable=False),
        sa.Column("returns", sa.Integer(), nullable=False),
        sa.Column("truck_in", sa.Integer(), nullable=False),
        sa.Column("truck_out", sa.Integer(), nullable=False),
        sa.Column("steps", sa.SmallInteger(), nullable=False),
        sa.PrimaryKeyConstraint("station_id", "ts", name=op.f("pk_flows_15min")),
    )
    op.create_index(op.f("ix_flows_15min_ts"), "flows_15min", ["ts"], unique=False)
    op.create_table(
        "station_facts",
        sa.Column("station_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("area_code", sa.String(), nullable=False),
        sa.Column("area_name", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("station_id", name=op.f("pk_station_facts")),
    )
    op.create_index(
        op.f("ix_station_facts_area_code"), "station_facts", ["area_code"], unique=False
    )
    op.create_table(
        "station_neighbours",
        sa.Column("station_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("neighbour_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("distance_m", sa.Double(), nullable=False),
        sa.PrimaryKeyConstraint("station_id", "neighbour_id", name=op.f("pk_station_neighbours")),
    )


def downgrade() -> None:
    """Undo this revision's schema change."""
    op.drop_table("station_neighbours")
    op.drop_index(op.f("ix_station_facts_area_code"), table_name="station_facts")
    op.drop_table("station_facts")
    op.drop_index(op.f("ix_flows_15min_ts"), table_name="flows_15min")
    op.drop_table("flows_15min")
    op.drop_table("calendar_days")
