# Hourly tables and views

This map is written to go into an LLM prompt as it is. It covers the hourly data only.

## Rules for every hourly table and view

- One row is one hour. `ts` is the END of the hour, in UTC. The row with `ts = 2026-12-12 14:00+00` is the hour from 13:00 to 14:00 UTC.
- Paris is UTC+1 for all the data so far (27 October 2026 onward), so that row is 14:00 to 15:00 in Paris. Do not do this sum by hand: join `calendar_hourly` on `ts` and read `paris_date` and `paris_hour`.
- Nothing is filled in. An hour with no data has no row. A missing row or a NULL means "not known", never zero.
- The newest hour appears about 8 minutes after it ends. Its numbers can still change a little for 10 more minutes; older hours do not change.
- `station_id` is the same id in every table.

## station_hourly (table): one station in one hour

Key: `(station_id, ts)`. About 1,527 rows per hour, from `2026-10-27 10:00+00`.

| Column | Meaning |
|---|---|
| `pickups` | Bikes riders took in the hour. A lower bound. 0 can mean "no bike to take": see `station_hourly_model`. |
| `returns` | Bikes riders brought back. 0 can mean "no free dock". |
| `truck_in`, `truck_out` | Bikes the operator's vans added and removed. Not in `pickups` or `returns`. |
| `flow_marks` | How many of the hour's four 15-minute flow rows exist (0 to 4). At 0 the four counts above are NULL. |
| `readings_got` | Minute readings of the station in the hour, about 60. One reading stands for about one minute. |
| `readings_empty` | Readings that showed 0 bikes: about the minutes the station was empty. |
| `readings_full` | Readings that showed 0 free docks: about the minutes it was full. |
| `status_marks` | How many of the hour's four 15-minute status rows exist (0 to 4). |
| `bikes`, `docks` | Bikes available and free docks at the end of the hour (at `ts`). NULL if there was no fresh reading. |
| `mechanical`, `ebikes` | The two kinds of bike that make up `bikes`. |
| `is_installed`, `is_renting`, `is_returning` | The station's own flags at `ts`. |
| `is_dead` | True if, at `ts`, the station had not reported for over 24 hours or had never reported. |
| `marks_out_of_service` | At how many of the hour's four 15-minute checks (0 to 4) the station was closed: not installed, not renting or not returning. 4 means closed all hour. |

## station_hourly_model (view): what the forecasting model reads

One row per `station_hourly` row, same key. Use this view for demand. It hides the hours in which demand could not be seen.

| Column | Meaning |
|---|---|
| `pickups`, `returns`, `flow_marks` | The raw counts and how many 15-minute rows they cover, as in `station_hourly`. |
| `minutes_with_bike` | `readings_got - readings_empty`. |
| `minutes_with_dock` | `readings_got - readings_full`. |
| `pickups_model` | Pickups scaled up to the whole hour: `pickups * readings_got / minutes_with_bike`. It is NULL (a hidden hour, not a zero) unless the station had a bike for at least 45 minutes and all four flow rows exist (`flow_marks = 4`). It is also NULL when the station was out of service at half or more of the hour's status checks (`marks_out_of_service * 2 >= status_marks` in `station_hourly`, so 2 or more of 4): a closed station rents nothing. Not a whole number. |
| `returns_model` | The same for returns, with free docks. NULL in the same closed hours. |
| `bikes`, `docks`, `marks_out_of_service` | As in `station_hourly`. |
| `network_pickups`, `network_returns`, `network_stations` | The whole network in the same hour, from `network_hourly`. |
| `neighbours` | Stations within 300 metres that reported in the hour. 0 if none. |
| `neighbour_readings_got`, `neighbour_readings_empty`, `neighbour_readings_full` | Their minute readings added together. `neighbour_readings_empty / neighbour_readings_got` is the share of time they were empty. |
| `neighbours_out_of_service` | How many of them were closed at some point in the hour. |
| `paris_date`, `paris_hour`, `weekday`, `day_type`, `is_public_holiday`, `is_school_holiday` | The Paris calendar for the hour, from `calendar_hourly`. |

## network_hourly (table): all stations together

Key: `ts`. One row per hour.

| Column | Meaning |
|---|---|
| `pickups`, `returns`, `truck_in`, `truck_out` | The sums over every station with flow data in the hour. |
| `stations` | How many stations those are, about 1,527. |
| `flow_marks` | Their 15-minute flow rows added together. `4 * stations` when nothing is missing. If it is lower, the sums are low because data is missing. |

## station_neighbours_hourly (table): the stations within 300 metres

Key: `(station_id, ts)`. A station with no neighbour within 300 metres has no rows here (about a third of stations). `station_hourly_model` already joins this table and gives 0 for them.

| Column | Meaning |
|---|---|
| `neighbours` | Neighbours within 300 metres that reported in the hour. |
| `readings_got`, `readings_empty`, `readings_full` | Their minute readings added together: all, with 0 bikes, with 0 free docks. |
| `neighbours_out_of_service` | How many of them were closed at one or more of the hour's four checks. |

Which stations are neighbours, and how far: `station_neighbours (station_id, neighbour_id, distance_m)`, which holds pairs up to 600 metres.

## calendar_hourly (view): the Paris calendar, per hour

Key: `ts`. Covers every hour from September 2026 to the end of 2027, so it also describes hours that have not happened yet.

| Column | Meaning |
|---|---|
| `paris_date`, `paris_hour` | The Paris day and clock hour (0 to 23) the hour STARTS in. `ts = 2026-12-24 23:00+00` is 24 December, hour 23. |
| `weekday` | 1 is Monday, 7 is Sunday. |
| `day_type` | `working_day`, `saturday` or `sunday_or_holiday`. |
| `is_public_holiday`, `is_school_holiday` | French public holidays, and the school holidays of the Paris zone. |

## Weather, per hour

Weather is kept for 9 grid points over Paris, not per station. `station_weather_point (station_id, point)` gives each station's nearest point.

`weather_actuals_hourly` (view, key `(point, ts)`): the weather that happened, as best known so far. The weather job refreshes it every hour at 50 past, up to the 15-minute step just before the fetch, so the newest hour is usually not complete: keep `steps = 4`. The last two days can still change with each fetch, because the weather service revises them; an older hour never changes once it is there.

`weather_forecasts_hourly` (view, key `(fetched_at, point, ts)`): every forecast that was fetched. The same hour appears once per fetch; `fetched_at` says when that forecast was issued to us. A fetch happens every hour at 50 past and reaches about 48 hours ahead.

| Column | Meaning |
|---|---|
| `temperature_c` | The mean over the hour, in °C. |
| `precipitation_mm`, `rain_mm` | The total that fell in the hour, in mm. |
| `wind_speed_kmh` | The mean over the hour, in km/h. |
| `wind_gusts_kmh` | The strongest gust in the hour, in km/h. |
| `precipitation_probability_pct` | Forecasts only: the chance of rain in the hour, 0 to 100. Often NULL. |
| `steps` | How many of the hour's four 15-minute steps the row is built from. Keep `steps = 4`. |

The forecast as it stood at a moment, for the hours after it (replace both timestamps with the moment; never read a forecast fetched after the moment you are reasoning about). It gives about 48 rows per point, so add `AND point = ...` or a tighter `ts` range to stay under a row limit:

```sql
SELECT DISTINCT ON (point, ts) point, ts, fetched_at, temperature_c, precipitation_mm, wind_speed_kmh
FROM weather_forecasts_hourly
WHERE fetched_at <= '2026-12-13 01:30+00' AND ts > '2026-12-13 01:30+00' AND steps = 4
ORDER BY point, ts, fetched_at DESC
```

## Joins

- Station and hour: `station_hourly`, `station_hourly_model` and `station_neighbours_hourly` join on `(station_id, ts)`.
- Hour only: `network_hourly` and `calendar_hourly` join on `ts`.
- Weather: `JOIN station_weather_point USING (station_id)`, then join the weather view on `(point, ts)`.
- Station names and places: `stations (station_id, name, latitude, longitude, capacity)`.
- The 15-minute rows behind an hour: `flows_15min` and `station_status_15min`, with `ts` in the hour's last 45 minutes or at its end (`ts > hour - interval '1 hour' AND ts <= hour`).

## Example

One station's last day, in Paris time:

```sql
SELECT paris_date, paris_hour, pickups, pickups_model, returns, returns_model, bikes
FROM station_hourly_model
WHERE station_id = 213688169 AND ts > now() - interval '24 hours'
ORDER BY ts
```
