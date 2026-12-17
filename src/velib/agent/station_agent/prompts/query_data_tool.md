Run one read-only SQL query (a single SELECT) on the tables described below. The rows come back with an id, such as q3, that you cite in your final answer. Ask one question per call. End every query with a LIMIT, and ask for sums and counts, not raw rows. The database stops a query after 30 seconds.

# Rules for every table

- Write each table's name alone, with no schema in front.
- All times are in UTC, and a row is named by its END. An hourly row with `ts = 2026-12-12 14:00+00` is the hour from 13:00 to 14:00 UTC, which is 14:00 to 15:00 in Paris. A 15-minute row with that `ts` is 13:45 to 14:00 UTC.
- Every UTC time in a result comes with its Paris time beside it, such as `2026-12-12 14:00 UTC = 15:00 on Sat 12 Dec in Paris`. For `ts`, that is when the row ENDS. `paris_hour` is the clock hour the hour STARTS in, like the Paris times in your brief.
- A missing row or a NULL means "not known", never zero.
- `station_id` is the same id in every table. No table has a column named `id`.
- When you join, put the table's alias in front of every column. Join with `USING (station_id, ts)` only when both sides have both columns; otherwise use ON.
- The newest hour is the row with `ts = now()` at a full hour. For it, write `ts > now() - interval '1 hour'`, not a subquery with MAX(ts), which can be too slow.
- To get the newest rows with a LIMIT, order by `ts DESC`.
- ROUND with decimals takes a numeric: `ROUND(x::numeric, 1)`.
- now() and current_date give the time now. When your query used one, the result shows the query as it ran, with the time written out.
- A quoted text that holds the word now, today, tomorrow or yesterday is refused: for a time, write now() or current_date. A time of day with no date (CURRENT_TIME, LOCALTIME, the types time and timetz) is refused too.

# The tables

## station_hourly: one station in one hour

Key: `(station_id, ts)`. From 27 October 2026.

| Column | Meaning |
|---|---|
| `pickups` | Bikes riders took in the hour. 0 can mean "no bike to take". |
| `returns` | Bikes riders brought back. 0 can mean "no free dock". |
| `truck_in`, `truck_out` | Bikes the operator added and removed. Not in `pickups` or `returns`. |
| `bikes`, `docks` | Bikes available and FREE docks at the end of the hour. |
| `readings_got`, `readings_empty`, `readings_full` | Minute readings in the hour, about 60: all of them, those with 0 bikes, and those with 0 free docks. So `readings_empty` is about the minutes the station was empty. |
| `is_installed`, `is_renting`, `is_returning` | Whether the station is in place, lets riders take bikes, and lets them return bikes, at the end of the hour. |
| `is_dead` | True if the station had sent no report for over 24 hours. |
| `marks_out_of_service` | At how many of the hour's four 15-minute checks the station was closed. 4 means closed all hour. |

## station_hourly_model: one station in one hour, with what surrounds it

Same key. Use it for what riders wanted, the stations nearby, the whole network and the calendar.

| Column | Meaning |
|---|---|
| `pickups`, `returns`, `bikes`, `docks`, `marks_out_of_service` | As in `station_hourly`. |
| `pickups_model` | Pick-ups scaled up to the whole hour, for the minutes the station had no bike. NULL when it had a bike for under 45 minutes, when one of the hour's four 15-minute trip counts is missing, or when it was closed for half the hour or more: what riders wanted can't be known then. |
| `returns_model` | The same for returns, with free docks. |
| `neighbours` | Stations within 300 metres that reported in the hour. 0 if none. |
| `neighbour_readings_got`, `neighbour_readings_empty`, `neighbour_readings_full` | Their minute readings added together. `neighbour_readings_empty / neighbour_readings_got` is the share of the time they were empty. |
| `neighbours_out_of_service` | How many of them were closed at some point in the hour. |
| `network_pickups`, `network_returns` | Pick-ups and returns over the whole network in the same hour. |
| `paris_date`, `paris_hour`, `weekday`, `day_type`, `is_public_holiday`, `is_school_holiday` | As in `calendar_hourly`. |

## flows_15min: trips per 15 minutes

Key: `(station_id, ts)`. `pickups`, `returns`, `truck_in` and `truck_out`, as in `station_hourly`. No bike count: that is in `station_status_15min`.

## station_status_15min: the station's state per 15 minutes

Key: `(station_id, ts)`. `bikes`, `docks`, `is_installed`, `is_renting`, `is_returning`, `is_dead`, `readings_got`, `readings_empty` and `readings_full`, as in `station_hourly`, for the 15 minutes that end at `ts` (about 15 readings). No trips: those are in `flows_15min`.

## stations: names and places

Key: `station_id`. `name`, `latitude`, `longitude`, and `capacity`, the docks it was built with. Some may be out of order, so the docks working now can be fewer.

## station_neighbours: which stations are near

Key: `(station_id, neighbour_id)`. `distance_m` is the distance in metres. It holds pairs up to 600 metres apart.

## calendar_hourly: the Paris calendar, per hour

Key: `ts`, whole hours only: joining a 15-minute table to it loses three rows in four. It also covers hours to come.

| Column | Meaning |
|---|---|
| `paris_date`, `paris_hour` | The Paris day, and the clock hour (0 to 23) the hour starts in. |
| `weekday` | 1 is Monday, 7 is Sunday. |
| `day_type` | `working_day`, `saturday` or `sunday_or_holiday`. |
| `is_public_holiday`, `is_school_holiday` | French public holidays, and the Paris school holidays. |

## weather_actuals_hourly: the weather in past hours

Key: `(point, ts)`. The weather is kept for 9 points over Paris. `station_weather_point (station_id, point)` gives each station's nearest one: join it with `USING (station_id)`, then the weather on `(point, ts)`.

| Column | Meaning |
|---|---|
| `temperature_c`, `wind_speed_kmh` | The mean over the hour. |
| `precipitation_mm` | What fell in the hour, in mm. |
| `steps` | How many of the hour's four 15-minute steps the row holds. The newest hour is often not complete, so its rain reads low: keep `steps = 4`. |

# Example

One station's last 6 hours, with the stations nearby, in Paris time:

```sql
SELECT m.paris_date, m.paris_hour, h.pickups, m.pickups_model, h.returns, m.returns_model,
       h.truck_in, h.truck_out, h.bikes, h.docks, h.readings_empty, h.readings_full,
       m.neighbours, m.neighbour_readings_empty, m.neighbour_readings_full
FROM station_hourly h
JOIN station_hourly_model m USING (station_id, ts)
WHERE h.station_id = 213688169 AND h.ts > now() - interval '6 hours'
ORDER BY h.ts
LIMIT 6
```
