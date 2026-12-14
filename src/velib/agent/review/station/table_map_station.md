# The hourly job's own tables

This map is written to go into an LLM prompt as it is. It covers what the hourly job writes: Timestral's forecasts, their scores, the need list, the anomalies and the answers given for each station. The hourly data they are built from has its own map, above.

## Rules for every table here

- Write each table's name alone, with no schema in front: `needs`, not `agent.needs`.
- All times are UTC. An hour is named by its END, like `ts` in the hourly tables: `target_ts = 2026-12-12 14:00+00` is the hour from 13:00 to 14:00 UTC. To get the Paris day and clock hour, join `calendar_hourly` on `calendar_hourly.ts = target_ts`.
- `clock` is the hour a row of the job is for: the end of the last whole hour when the job ran. The job runs once an hour, so each station has at most one row per `clock` in `needs`, `anomalies` and `decisions`.
- Bikes are counted in bikes, riders in riders. Forecast numbers are not whole numbers.
- A NULL means "not known" or "does not apply", never zero.
- `station_id` is the same id as in the hourly tables.

## forecast_runs: one run of a forecaster

Key: `forecast_run_id`.

| Column | Meaning |
|---|---|
| `forecast_run_id` | The run's id. `forecasts`, `forecast_scores` and `anomalies` point at it. |
| `source` | Who forecast: `timestral` (the model) or `baseline` (the averages approach: the same hour on the same kind of day, averaged over the past). |
| `model` | The model or rule's name. |
| `settings` | The run's settings, as JSON. |
| `as_of` | The hour the run forecast from: the end of the last whole hour it used. |
| `started_at`, `finished_at` | When the run started and ended. |
| `status` | `ok`, `failed` or `running`. Use only `ok` runs. |

## forecasts: what a run expects, per station and hour

Key: `(forecast_run_id, station_id, target, target_ts, level)`.

| Column | Meaning |
|---|---|
| `target` | What is forecast: `pickups` (riders who want a bike in the hour), `returns` (riders who want a free dock in the hour) or `bikes_available` (bikes in the station at the end of the hour). Pick-ups and returns are what riders want, not what the station can serve. |
| `target_ts` | The END of the forecast hour. |
| `hours_ahead` | 1 to 3: whole hours from `as_of` to `target_ts`. The hour ending one hour after `as_of` is 1. |
| `level` | The forecast level. There are 21: 0.01, 0.05, 0.10, then every 0.05 up to 0.90, then 0.95 and 0.99. The value at level 0.80 means "an 80% chance the real number is at or below this". 0.50 is the middle forecast. |
| `value` | The forecast number, in riders or bikes. |
| `source`, `as_of` | Copied from the run. |

## forecast_scores: a forecast hour against what happened

Key: `(forecast_run_id, station_id, target, target_ts)`. Written once the hour is over, so recent runs have fewer rows.

| Column | Meaning |
|---|---|
| `middle` | The run's 0.50 value for the hour. |
| `actual` | What happened: `pickups_model` or `returns_model` from `station_hourly_model`, or the bike count at the end of the hour. NULL when the hour is hidden (the station was empty, full or shut for too long to see its riders). |
| `error` | `middle - actual`. Above zero: the forecast was too high. NULL when `actual` is NULL. |
| `target`, `target_ts`, `hours_ahead`, `source`, `as_of` | As in `forecasts`. |

## needs: what each station needs, as code worked it out

Key: `(clock, station_id)`. Each hour, code checks every station of the job. The 5 with the most riders at risk are `listed`. A station that couldn't be worked out is kept too, with a status that says why.

| Column | Meaning |
|---|---|
| `status` | `listed` (on the need list), `no_reading` (the station sent no fresh reading at the end of the hour, so nothing could be worked out) or `no_forecast` (no forecast for it). |
| `rank` | 1 to 5 on the need list: by `chance` times `riders_expected`, highest first. NULL unless listed. |
| `name`, `bikes_now`, `docks` | The station's name, its bikes at the end of the hour, and its docks (bikes plus free docks then). |
| `direction` | `add_bikes` (it could empty) or `remove_bikes` (it could fill). |
| `bikes_needed` | The bikes code proposes to move. 0 means no number of bikes helps. |
| `by_when` | When the move must be done by: `now`, or a Paris clock time such as `14:00`, the start of an hour. |
| `deadline_ts` | The same moment, in UTC. |
| `chance` | The chance of filling (for `remove_bikes`) or emptying (for `add_bikes`) in the next 3 hours, 0 to 1. |
| `riders_expected` | Riders expected over the 3 hours at the middle forecast: returns for `remove_bikes`, pick-ups for `add_bikes`. |
| `steps` | The next 3 hours, as JSON: for each, the chances of full and empty, the forecast bike count, pick-ups and returns at levels 0.10, 0.50 and 0.90, and the usual pick-ups and returns. |
| `state` | The station's state, as JSON: renting, taking returns, installed, marked dead, and hours since its last pick-up or return. |
| `threshold` | How likely a station had to be to fill or empty before it was flagged, 0 to 1. |
| `sizing_rule` | The rule that worked out `bikes_needed`. |

## anomalies: stations whose trips left Timestral's range

Key: `(clock, station_id)`. One row for each station whose trips over the 3 hours that ended at `clock` fell outside the range of the forecast made 3 hours before.

| Column | Meaning |
|---|---|
| `kind` | `quiet` (trips at or below the bottom of the range) or `surge` (pick-ups above the top of the pick-ups range). |
| `forecast_run_id` | The forecast the range came from. |
| `trips_real` | Pick-ups plus returns over the 3 hours. |
| `trips_bottom`, `trips_middle`, `trips_top` | The range for trips: the forecast at levels 0.05, 0.50 and 0.95, summed over the 3 hours. |
| `pickups_real`, `pickups_bottom`, `pickups_middle`, `pickups_top` | The same for pick-ups alone. |
| `outcome` | `sent` (the station was sent for a run that hour) or `held_back` (it had fired the hour before too). |
| `explained` | Whether the run that hour found a cause. NULL for a station held back. |

## decisions: the answer saved for each station and hour

Key: `(clock, station_id)`. One row for each station on either list that hour. A station that couldn't be run has a `fallback` row with 0 bikes and its reason.

| Column | Meaning |
|---|---|
| `source` | `agent` (an answer that passed the checks) or `fallback` (code's proposal, saved when no valid answer came). |
| `on_need_list`, `anomaly_fired` | Why the station got a run. |
| `decision` | `keep` (code's proposal stands) or `change`. NULL for a fallback. |
| `direction`, `bikes_needed`, `by_when`, `deadline_ts` | The move that was saved, as in `needs`. With `keep`, code's own proposal. `direction` and `by_when` are NULL when `bikes_needed` is 0. |
| `reason` | Why. Labels such as [q2] in it belong to that run and mean nothing in yours. |
| `reports` | What the operator was told, as a JSON list of objects with `kind`, `faulty_bikes_count` and `reason`. |
| `note_for_next_run` | What that run left for the next run at the station: facts it checked, with their hours or dates. Never shown to the operator. |

Nothing here says whether the operator carried out an earlier move.

## Not for reading here

`agent_runs` and `tool_calls` are the log of the LLM runs themselves: one row per run and one per tool call.

## Joins

- A station and hour across the job's tables: `(clock, station_id)`.
- A forecast hour and what happened: `forecast_scores`, or `station_hourly_model` on `station_id` and `ts = target_ts`.
- Paris time of a forecast hour: `calendar_hourly.ts = target_ts`.

## Example

The middle forecast of pick-ups for one station's next 3 hours, from the newest Timestral run:

```sql
SELECT f.target_ts, f.value
FROM forecasts f
JOIN forecast_runs r USING (forecast_run_id)
WHERE r.source = 'timestral' AND r.status = 'ok' AND f.station_id = 213688169
  AND f.target = 'pickups' AND f.level = 0.50
  AND r.as_of = (SELECT max(as_of) FROM forecast_runs WHERE source = 'timestral' AND status = 'ok')
ORDER BY f.target_ts
LIMIT 3
```
