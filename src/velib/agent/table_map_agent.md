# The agent's own tables

This map is written to go into an LLM prompt as it is. It covers what the nightly agent writes: forecasts, stocking plans and their scores. The hourly data it is built from has its own map.

## Rules for every table here

- Write each table's name alone, with no schema in front: `plans`, not `agent.plans`.
- All times are UTC. An hour is named by its END, like `ts` in the hourly tables: `target_ts = 2026-12-12 14:00+00` is the hour from 13:00 to 14:00 UTC. To get the Paris day and clock hour, join `calendar_hourly` on `calendar_hourly.ts = target_ts`.
- `as_of` is the clock a run worked from. It used only data stamped at or before `as_of`. On a live night that is 01:30 in Paris.
- `run_kind` is `live` for the real nightly run and `replay` for a past night worked out again later. `label` names a set of replays; on live rows it is NULL for the nightly run and `hourly` for the hourly forecast runs. Never mix the two: filter on `run_kind`.
- Riders are counted in riders, bikes in bikes. Numbers of riders are estimates, so they are not whole numbers.
- A NULL means "not known" or "does not apply", never zero.
- `station_id` is the same id as in the hourly tables.

## forecast_runs: one run of a forecaster

Key: `forecast_run_id`.

| Column | Meaning |
|---|---|
| `forecast_run_id` | The run's id. `forecasts`, `forecast_scores` and `plans` point at it. |
| `source` | Who forecast: `timestral` (the model) or `baseline` (rules: the same hour on the same kind of day, averaged over the past). |
| `model` | The model or rule's name. |
| `settings` | The run's settings, as JSON. |
| `as_of`, `run_kind`, `label` | See the rules above. |
| `started_at`, `finished_at` | Wall-clock start and end of the run. |
| `status` | `ok`, `failed` or `running`. Use only `ok` runs. |

## forecasts: what a run expects, per station and hour

Key: `(forecast_run_id, station_id, target, target_ts, level)`.

| Column | Meaning |
|---|---|
| `target` | What is forecast: `pickups` (riders who want a bike in the hour), `returns` (riders who want a free dock in the hour) or `bikes_available` (bikes in the station at the end of the hour). Pickups and returns are what riders want, not what the station can serve. |
| `target_ts` | The END of the forecast hour. |
| `hours_ahead` | 1 to 24: whole hours from the last hour that had ended at `as_of`. With `as_of` 00:30, the hour ending 01:00 is 1. |
| `level` | The forecast level. 0.50 is the middle forecast. The run thinks the real number falls below the 0.25 value one time in four, and below the 0.75 value three times in four. A nightly run saves 0.10, 0.25, 0.50, 0.75 and 0.90. An hourly run saves all 21 levels for every target: 0.01, 0.05, then every 0.05 up to 0.95, then 0.99. The low and high ones say how likely the station is to empty or fill, and whether its trips are unusually few or many. The baseline has only 0.50. |
| `value` | The forecast number, in riders or bikes. |
| `source`, `as_of`, `run_kind` | Copied from the run. |

## forecast_scores: a forecast hour against what happened

Key: `(forecast_run_id, station_id, target, target_ts)`. Written once the hour is over, so recent runs have fewer rows.

| Column | Meaning |
|---|---|
| `middle` | The run's 0.50 value for the hour. |
| `actual` | What happened: `pickups_model` or `returns_model` from `station_hourly_model`, or the bike count at the end of the hour. NULL when the hour is hidden (the station was empty, full or shut for too long to see its riders). |
| `error` | `middle - actual`. Above zero: the forecast was too high. NULL when `actual` is NULL. |
| `target`, `target_ts`, `hours_ahead`, `source`, `as_of`, `run_kind` | As in `forecasts`. |

## plans: one station's stocking plan for one day

Key: `(plan_run_id, station_id)`. One plan run is one night: every station planned at the same `as_of`.

| Column | Meaning |
|---|---|
| `plan_run_id` | The night's id. |
| `plan_date` | The Paris day the plan is for. Its hours are the 14 that start at 06:00 to 19:00 in Paris. |
| `forecast_run_id` | The forecast run the plan was built on. |
| `as_of`, `run_kind`, `label` | See the rules above. |
| `station_state` | The station at `as_of`: `open`, `shut` (flagged out of service) or `silent` (not reporting). Only an open station is planned. |
| `docks` | Bikes the station can hold: its bikes plus its free docks at `as_of`. NULL if silent. |
| `count_at_0130` | Bikes in the station at `as_of`. NULL if silent. |
| `target` | The bike count for 06:00 that turns away the fewest riders, on the forecast day. |
| `good_low`, `good_high` | The good range: every count within 1 rider of the target's result. |
| `turned_away_at_count`, `turned_away_at_target` | Riders the forecast day turns away from `count_at_0130`, and from `target`. |
| `anchor_drain_more` | The target if the day drains more than forecast (pickups at 0.75, returns at 0.25). NULL when the run has no such levels. |
| `anchor_fill_more` | The target if the day fills more than forecast (pickups at 0.25, returns at 0.75). |
| `draft_move` | Code's move, in bikes: above zero the truck brings bikes, below zero it takes them away. `target - count_at_0130`, or 0. |
| `draft_rule` | Why: `move`, `in_good_range` (the count is already good enough: no truck), `shut` or `silent` (no truck). |
| `review` | What the review did: `pending`, `kept`, `changed`, `not_reviewed` (the review failed, the draft stands) or `not_needed` (shut or silent). |
| `final_move` | The move that is published, in bikes. NULL until the review is done. |
| `reason` | The review's reason, or code's for a shut or silent station. |
| `agent_run_id` | The review run in `agent_runs`. |
| `published_at` | When the plan was published. NULL until then. |

## plan_curves: a plan's turned-away curve

Key: `(plan_run_id, station_id, start_count)`. One row for every starting count from 0 to `docks`. Shut and silent stations have none.

| Column | Meaning |
|---|---|
| `start_count` | Bikes in the station at 06:00. |
| `turned_away` | Riders the forecast day turns away from that start: `no_bike + no_dock`. |
| `no_bike` | Riders who find no bike to take. |
| `no_dock` | Riders who find no free dock to return to. |

The curve is built from the forecast, so when the forecast is wrong the curve is wrong in the same way. It says what a count costs if the forecast is right; it is not evidence that the forecast is right.

## plan_scores: the real day, replayed

Key: `(plan_run_id, station_id, which)`. Written once the planned day has happened. A station is missing when it was not open at `as_of`, or when part of its real day is not known.

| Column | Meaning |
|---|---|
| `plan_date` | The Paris day, as in `plans`. |
| `which` | The starting count replayed: `as_it_was` (what the station really had at 06:00), `draft` (`count_at_0130 + draft_move`), `final` (`count_at_0130 + final_move`) or `perfect` (the plan code given the real day's riders: the best a forecast could do). |
| `start_count` | That starting count, in bikes. |
| `turned_away`, `no_bike`, `no_dock` | Riders the real day turned away from that start, as in `plan_curves`. |

The real day's riders are the ones counted, plus an estimate for the minutes the station was empty or full. So these are estimates too.

## Not for reading here

`agent_runs` and `tool_calls` are the log of the LLM runs themselves: one row per run and one per tool call.

## Joins

- A plan and its forecast: `plans.forecast_run_id = forecasts.forecast_run_id`, and the same `station_id`.
- A plan and its curve or its scores: `(plan_run_id, station_id)`.
- A forecast hour and what happened: `forecast_scores`, or `station_hourly_model` on `station_id` and `ts = target_ts`.
- Paris time of a forecast hour: `calendar_hourly.ts = target_ts`.

## Example

How the draft plans of the last week did, per day, against no plan and against the best possible:

```sql
SELECT plan_date, which, round(sum(turned_away)::numeric, 1) AS riders_turned_away
FROM plan_scores
JOIN plans USING (plan_run_id, station_id, plan_date)
WHERE run_kind = 'live' AND plan_date > current_date - 7
GROUP BY plan_date, which
ORDER BY plan_date, which
```
