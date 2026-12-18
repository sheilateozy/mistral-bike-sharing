# Evals

Everything that tests this system. Each folder answers one question.

| Folder | Question |
|---|---|
| `forecast/` | Is Timestral's forecast accurate, does it know how sure it can be, and what do its covariates add? |
| `riders_saved/` | How many riders do the bike moves save? Real riders are replayed against each move. |
| `judges/` | Is the agent's reasoning sound, and are its claims grounded in what it found? Claude reads each run. |
| `saving/` | No question: the table the scores are saved in, and the code that writes them after each hour. |
| `experiments/` | One-off tests of a design choice. Nothing here runs with the hourly job. |

The judges read each live run as soon as its answer is saved. After each live hour, `saving/`
writes the forecast accuracy and the riders saved. The covariates test in `forecast/` is run by
hand. `confidence_range.py` is shared by them.

`days.py` runs past days through the hourly job's own code. All the days run side by side, with
at most 24 agent runs at once. Each day is judged and scored as soon as its last hour ends. Run
it as `python -m velib.evals.days --label PREFIX DAY [DAY ...]`; each day is saved as
`PREFIX-DAY`. `scripts/runs/dev_day.sh week` runs it on the cluster for 5 to 11 December.

The live job started on 17 December at 15:00 Paris time, so the live week's earlier hours are
run afterwards as past sets, `past-2026-12-12` to `past-2026-12-17` (the last holds only 00:00
to 14:00). `past-2026-12-18` holds one hour, 05:00 Paris time on 18 December: the live job got
no machine then, so the hour was missed live and run afterwards the same way. Every score write of a past set (`days.py`, `--write-scores --label past-DAY` or a
bare `--write-scores`) replays its day once with that day's live hours joined in, both sets'
moves in one world (a live decision wins the same station and clock), and writes the rows under
the past label. The activity page's live week reads those rows for that day, never the live
set's. No other set is joined, and the hourly live write is the same as before. The `past-`
prefix lives in `velib/shared/run_sets.py`.

## Experiments

Each experiment has its own folder:

| Folder | Question |
|---|---|
| `proposal/` | Does the agent do better choosing the move alone, or keeping or changing a move the old calculation proposes? |
| `matched_pairs/` | Does the agent leave the station with more or fewer bikes when an event matters, and about the same when it doesn't? Both are compared with its move without an event. |
| `report_cases/` | Does the agent report what the operator must act on, and nothing else? One fault is planted. |

Four files are shared by them:

- `cases.py` runs a version of the agent on whole days, then counts the riders its moves
  saved.
- `one_hour.py` asks the agent about one station at one hour, and reads back its answer. It
  also opens the database, the model and the web search.
- `made_up_pages.py` puts made-up web pages before a search's real results.
- `claude_model.py` puts Claude in the agent's place. The agent itself runs on Mistral Large,
  and so does an experiment unless it's told otherwise.

To add one: make a folder. If the agent differs, put what's different in `task.py`. Put the
cases (picked before anything runs) and the command in `__main__.py`. Its tests go in
`tests/evals/experiments/`. Run it on a copy of the database: `cases.py` and `one_hour.py`
refuse one that holds live hours.
