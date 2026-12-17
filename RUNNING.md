# Running it

**You don't have to run anything to see it work.** It runs by itself on Google Cloud: every hour
it collects the data, forecasts and runs the agent. The
[dashboard](https://velib-web-3vxhhpqfba-od.a.run.app) shows each run and its scores.

The steps below are for running the code yourself.

## The tests

You need [uv](https://docs.astral.sh/uv/) and Docker. They use no API key and cost nothing.

```bash
uv sync
uv run pytest
```
