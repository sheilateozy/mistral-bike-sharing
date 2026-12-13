"""hide closed hours in the model view

`station_hourly_model` now also hides an hour (both model columns NULL) when the
station was out of service at half or more of the hour's status checks. A closed
station rents nothing, so its counts say nothing about what riders wanted. Only
the view is replaced: no table is touched, and its columns stay the same.

Revision ID: c105ed40a7b2
Revises: acd15b51044b
Create Date: 2026-12-13 23:58:00.000000
"""

from collections.abc import Sequence

import alembic.op as op

# Revision identifiers, used by Alembic.
revision: str = "c105ed40a7b2"
down_revision: str | Sequence[str] | None = "acd15b51044b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The model-ready view. `pickups_model` is a number only when all three hold: the
# hour has its four flow rows, the station had a bike for at least
# `rule.min_minutes_seen` minutes, and it was out of service at fewer than
# `rule.closed_share_that_hides` of the hour's status checks (so 0 or 1 of 4).
# `returns_model` is the same with free docks. The two settings live in `rule` and
# nowhere else. An hour closed at one check of four is kept and not scaled for it.
HIDES_CLOSED_HOURS = """
CREATE OR REPLACE VIEW station_hourly_model AS
WITH rule AS (SELECT 45 AS min_minutes_seen, 0.5 AS closed_share_that_hides)
SELECT hour.station_id,
       hour.ts,
       hour.pickups,
       hour.returns,
       hour.flow_marks,
       hour.readings_got - hour.readings_empty AS minutes_with_bike,
       hour.readings_got - hour.readings_full AS minutes_with_dock,
       CASE WHEN hour.flow_marks = 4
                 AND hour.readings_got - hour.readings_empty >= rule.min_minutes_seen
                 AND hour.marks_out_of_service
                     < rule.closed_share_that_hides * hour.status_marks
            THEN hour.pickups * hour.readings_got::double precision
                 / (hour.readings_got - hour.readings_empty)
       END AS pickups_model,
       CASE WHEN hour.flow_marks = 4
                 AND hour.readings_got - hour.readings_full >= rule.min_minutes_seen
                 AND hour.marks_out_of_service
                     < rule.closed_share_that_hides * hour.status_marks
            THEN hour.returns * hour.readings_got::double precision
                 / (hour.readings_got - hour.readings_full)
       END AS returns_model,
       hour.bikes,
       hour.docks,
       hour.marks_out_of_service,
       network.pickups AS network_pickups,
       network.returns AS network_returns,
       network.stations AS network_stations,
       coalesce(around.neighbours, 0) AS neighbours,
       coalesce(around.readings_got, 0) AS neighbour_readings_got,
       coalesce(around.readings_empty, 0) AS neighbour_readings_empty,
       coalesce(around.readings_full, 0) AS neighbour_readings_full,
       coalesce(around.neighbours_out_of_service, 0) AS neighbours_out_of_service,
       calendar.paris_date,
       calendar.paris_hour,
       calendar.weekday,
       calendar.day_type,
       calendar.is_public_holiday,
       calendar.is_school_holiday
FROM station_hourly AS hour
CROSS JOIN rule
LEFT JOIN network_hourly AS network ON network.ts = hour.ts
LEFT JOIN station_neighbours_hourly AS around
       ON around.station_id = hour.station_id AND around.ts = hour.ts
LEFT JOIN calendar_hourly AS calendar ON calendar.ts = hour.ts
"""

# The view as revision acd15b51044b made it, for the way back.
SHOWS_CLOSED_HOURS = """
CREATE OR REPLACE VIEW station_hourly_model AS
WITH rule AS (SELECT 45 AS min_minutes_seen)
SELECT hour.station_id,
       hour.ts,
       hour.pickups,
       hour.returns,
       hour.flow_marks,
       hour.readings_got - hour.readings_empty AS minutes_with_bike,
       hour.readings_got - hour.readings_full AS minutes_with_dock,
       CASE WHEN hour.flow_marks = 4
                 AND hour.readings_got - hour.readings_empty >= rule.min_minutes_seen
            THEN hour.pickups * hour.readings_got::double precision
                 / (hour.readings_got - hour.readings_empty)
       END AS pickups_model,
       CASE WHEN hour.flow_marks = 4
                 AND hour.readings_got - hour.readings_full >= rule.min_minutes_seen
            THEN hour.returns * hour.readings_got::double precision
                 / (hour.readings_got - hour.readings_full)
       END AS returns_model,
       hour.bikes,
       hour.docks,
       hour.marks_out_of_service,
       network.pickups AS network_pickups,
       network.returns AS network_returns,
       network.stations AS network_stations,
       coalesce(around.neighbours, 0) AS neighbours,
       coalesce(around.readings_got, 0) AS neighbour_readings_got,
       coalesce(around.readings_empty, 0) AS neighbour_readings_empty,
       coalesce(around.readings_full, 0) AS neighbour_readings_full,
       coalesce(around.neighbours_out_of_service, 0) AS neighbours_out_of_service,
       calendar.paris_date,
       calendar.paris_hour,
       calendar.weekday,
       calendar.day_type,
       calendar.is_public_holiday,
       calendar.is_school_holiday
FROM station_hourly AS hour
CROSS JOIN rule
LEFT JOIN network_hourly AS network ON network.ts = hour.ts
LEFT JOIN station_neighbours_hourly AS around
       ON around.station_id = hour.station_id AND around.ts = hour.ts
LEFT JOIN calendar_hourly AS calendar ON calendar.ts = hour.ts
"""


def upgrade() -> None:
    """Apply this revision's schema change."""
    # Replacing a view locks the view alone, and only the agent's reads use it. If
    # one of them holds it, give up after 5 seconds instead of queueing.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(HIDES_CLOSED_HOURS)


def downgrade() -> None:
    """Undo this revision's schema change."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(SHOWS_CLOSED_HOURS)
