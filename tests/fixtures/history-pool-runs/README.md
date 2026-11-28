The fleet bundle of `tests/fixtures/history-fleet` at pool size: 200 depots, 4,000 vehicles and 12,288 versions
(`tests/stages/_fleet.py` with `versions=12_288, entities=4_000, depots=200`), planned and applied twice and kept as
each engine wrote `plan.json` and `run-digest.json`.

- `3ca44ce44e9d8fa8` was made by flux-sim-engine 0.13.1 (kernel 0.2.0). Its plan gives the version counts by rank
  and carries no `versionCounts`.
- `aab02235d73a58e0` was made by the engine at commit 838d1374, the first to fit the version counts to the rooms,
  before its capacity pass read only the lengths a room can fit. Its plan records `versionCounts: "fit"`.

The history's emit holds 12,288 rows, three times the rows one worker takes, so a replay with four jobs makes them in
worker processes. Each run must replay to these bytes with any number of jobs.
