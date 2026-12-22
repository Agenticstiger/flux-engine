---
title: "Benchmarks and reproducibility"
description: "Measured speed results of the engine and its profiler, each with the code, the command, the machine and the output digests needed to repeat it."
---

# Benchmarks and reproducibility

This page records how fast the engine and the profiler that feeds it are, measured, with what it takes to
repeat each measurement: the commits compared, the command, the machine, and the digests of the output. How
close the rows come to what a profile publishes is a separate question, answered by the [accuracy
record](../accuracy/REPORT.md) and the [fidelity bench](../accuracy/FIDELITY-BENCH.md).

## Results at a glance

| Result | Before | After | Change | Code |
|---|---|---|---|---|
| Chain world, 54,300 rows, one job | 8.36 s | 1.79 s | 4.7 times faster | engine, after 0.17.1 |
| Chain world, 181,000 rows, one job | 60.20 s | 6.68 s | 9.0 times faster | engine, after 0.17.1 |
| Kafka sink, CPU time per record, JSON change events | 5.15 µs | 1.75 µs | 2.9 times less | engine, after 0.17.1 |
| Kafka sink against a real broker, JSON change events | | 176,433 records/s | the aim stated in pull request 196, 300,000, is not met | engine, after 0.17.1 |
| `fluid profile`, 1,000,000 rows of 16 columns | 189.43 s | 2.76 s | 69 times faster | forge-cli 0.51.0 |

"After 0.17.1" marks code on `main` that the latest release does not have yet, as the rest of these pages do.

## How to read these numbers

- **Seconds belong to one machine; digests belong to every machine.** A time depends on the processor, the
  load and the Python version, so a repeat on other hardware gives other seconds. The ratio between the two
  sides of a comparison carries over better. The digests below do not depend on the machine: a repeat that
  gives another digest made other bytes, which is a different result, not a slower one.
- **Each comparison runs both sides alternately**, on the same machine, in the same window, so a change in
  load falls on both. Each states the spread between its runs; a gain inside the spread is reported as none.
- **The numbers are not taken again at each release.** Each section says when and on what code it was
  measured.

## The chain world

The chain world is the temporal fixture bundle (`tests/fixtures/temporal`) with its chain keys: each
entity is a chain of versions, and a child's `within` and `lifetimes` rules read the final rows of its
parent. The temporal world is the same bundle without them and serves as the control. Both are cases of
`tools/perfbench/perfbench.py`.

**The change.** When a parent is too large to keep whole, a child used to make each parent row again as a
one-row slice: about 214,000 slices for 181,000 rows at scale 100. The rows a chunk of the child will read
are now made together, ahead of the row pass. Merged as
[51c4d5b7](https://github.com/Agenticstiger/flux-engine/commit/51c4d5b7cec8c6e0625fb21429412217be943a04)
([pull request 195](https://github.com/Agenticstiger/flux-engine/pull/195)).

**How it was measured.** `perfbench.py --per-pr` against the base
[cf29f0bf](https://github.com/Agenticstiger/flux-engine/commit/cf29f0bf3670529c5b3d93c793d7c7bdcaea4afa), one
job, the best of 5 interleaved pairs after one warm-up run, run alone, on 18 December 2026.
The machine has 16 cores; the load average was 3 to 7, and the harness's idle gate (60 percent) passed at 82
to 86 percent idle.

| World | Scale | Rows | Base | Change | Gain | Spread |
|---|---|---|---|---|---|---|
| chain | 30 | 54,300 | 8.36 s | 1.79 s | 78.6% (4.7 times) | 2.9% |
| chain | 100 | 181,000 | 60.20 s | 6.68 s | 88.9% (9.0 times) | 1.2% |
| temporal | 30 | 54,300 | 0.70 s | 0.70 s | none | 1.6% |
| temporal | 100 | 181,000 | 1.22 s | 1.22 s | none | 1.8% |

The chain world took 11.9 and 49 times as long as the temporal one at scales 30 and 100; it now takes 2.6
and 5.5 times as long. The table was taken on the change before a last clean-up that moved two lookups into
smaller functions; a later spot check of the clean-up at scale 30, one pair on a busier machine, took 2.8%
longer with the same run digest.

**To repeat it**, from a checkout of the change, with the base given as a commit:

```bash
git checkout 51c4d5b7cec8c6e0625fb21429412217be943a04
uv sync --extra dev
.venv/bin/python tools/perfbench/perfbench.py --per-pr \
  --base-rev cf29f0bf3670529c5b3d93c793d7c7bdcaea4afa \
  --cases chain,temporal --scale 30 --jobs 1 --repeats 5 --warmup 1
```

Run it again with `--scale 100`. The harness waits for the machine to be 85 percent idle by default;
`--idle` sets another level. It exits 2 if any byte of the change differs from the base.

**The digests.** The change moves no bytes: the base and the change give the same digests, which
`perfbench.py --per-pr` checked at both scales on 18 December 2026, and so does `main` at
[e80e7f3a](https://github.com/Agenticstiger/flux-engine/commit/e80e7f3a295d636e484399fb34ff05f773593014).

| World | Scale | Plan digest | Run digest |
|---|---|---|---|
| chain | 30 | `sha256:940326850c9e17136658eb6fa3fb5e2f5c80c3b6590930a8e6bae34ef5165bb7` | `sha256:bd35fe62c660eed4cccf0db2e97e8369dc77fc4b320dda89988a86ea51257ac8` |
| temporal | 30 | `sha256:a70b46bdf2cdafdd5e4f77ad3b7d9b65d9861c374833bd8b75b067490d5150ce` | `sha256:e259424537c2fa94433519e57410c42b371092a9b328784cc2e852104da7ea9f` |
| chain | 100 | `sha256:d3ee1c09a8a6b4e4cf06f89088aa836940837363362a70eb972e239a6a800398` | `sha256:867d81763c2df564b837c268d00f394fbc9f658546523f24dc8c42cab50d677a` |
| temporal | 100 | `sha256:c36604ab24e45a1dca5d062b0142840b820d9c225ea3024cc7d43f55b4913cb6` | `sha256:4521be6543f22b81f90579b1aa20f0a73e7d9cb88a82a25270e25595574073d2` |

To read the digests without timing anything:

```bash
.venv/bin/python tools/perfbench/perfbench.py --cases chain,temporal --scale 30 --jobs 1 \
  --repeats 1 --warmup 0 --no-digest-cases --no-verify --idle 0 --save out.json
```

`out.json` holds them under `digests`, as `digests["timed:chain"]["runDigest"]` and so on.

**What is left.** The chain world is still several times the temporal one. The `within` and `lifetimes`
rules still run one row at a time and need an array path, and each parent makes its own final rows again
after its children have read them.

## The generation targets

`tools/perfbench/targets.json` states seven targets for generation on many cores, each against what the machine that
runs it measures. They were read on 22 December 2026 on
[e964ea48](https://github.com/Agenticstiger/flux-engine/commit/e964ea4876f8b355971e1aee94ff687c345679b5), which hands a
pool's children their parents' lifetimes as mapped files, against release 0.17.1. Two are met, five are missed, and none
is unread.

| Target | Verdict | Measured | Limit | Misses |
|---|---|---|---|---|
| `big-world-speed-up` | missed | links-xl 5.24 times one job, at 12 jobs | 6.79 | links-xl |
| `per-run-tables-built-once` | met | each table once at 16 jobs | as at one job | none |
| `lookups-within-one-job` | missed | large 1.277, the others 0.21 to 1.00 | 1.25 | large |
| `philox-within-one-job` | missed | history 1.458, chain 1.321, the others 1.00 to 1.14 | 1.25 | history, chain |
| `every-world-in-its-wall` | missed | links 1.023 s, history 0.936 s, large 0.794 s, counts 0.717 s, temporal 0.650 s | 0.690 s | all but temporal |
| `summed-memory` | missed | links-xl 1.356 times 0.17.1, the others 0.94 to 1.09 | 1.10 | links-xl |
| `bytes-identical` | met | no digest differs | 0 | none |

**What is known of each miss.**

- **Speed-up of links-xl.** At 12 jobs the run draws the blocks one job draws (36.9 million against 35.9 million), but
  takes 23.1 s of CPU in all its processes against 15.7 s, so the loss is contention and not repeated work. The probe's loop over a large array reaches
  only 2.7 lone cores' work with 12 processes, so memory is the likely limit. That was not tested.
- **Lookups of large.** 332,952 at 16 jobs against 260,676 at one. The cause has not been read.
- **Philox blocks of history and chain.** 582,412 against 399,493, and 3,216,478 against 2,434,134. The cause has not been
  read. Chain stood at 3.402 on the code before its parents' lifetimes were handed over.
- **Wall times.** In these five worlds at 16 jobs, the run's own process spends 0.36 to 0.37 s of CPU to start and 0.07 to
  0.27 s on work that is not shared out, of a limit of 0.690 s.
- **Memory of links-xl.** 2,489 MiB summed over the processes at 16 jobs, against 1,835 MiB. Tables that every worker holds
  as its own copy are the likely cause. That was not tested.

**Where one job spends its time** is read separately, for the question of a compiled accelerator:
[ADR 0010](../adr/0010-faster-generation-through-a-second-kernel.md#amendment-of-2026-12-22-the-condition-of-step-5-read-again)
gives the share of rendering and of rules in each world.

**How it was measured.** Both trees ran one after the other with nothing else running, the best of 3 runs a cell, on an
Apple M4 Max (12 performance and 4 efficiency cores, 64 GiB), macOS 27.2 on arm64, Python 3.14.6, with the thread variables
at 1. The load average was 2 to 8 at the start and 6 at the end. The idle gate (60 percent) passed on all 132 checks, at 71
to 93 percent idle.

**One slow cell.** Chain at 16 jobs took 1.40, 1.50 and 1.98 s in this run, against 0.74 s at 12 jobs, and
its idle check had passed. The slow cell did not repeat, and its cause is not known. No target reads that time. A direct
comparison later the same day ran the code before the change
([1ba6e406](https://github.com/Agenticstiger/flux-engine/commit/1ba6e4066f19b0a08738e1face344839443a6654)) and `e964ea48` in
turn, the best of 5 runs each:

| Chain, 181,000 rows | Before | `e964ea48` | Gain |
|---|---|---|---|
| 12 jobs | 0.903 s | 0.746 s | 17% |
| 14 jobs | 0.960 s | 0.757 s | 21% |
| 16 jobs | 0.947 s | 0.757 s | 20% |

**The saved baseline.** `tools/perfbench/baselines/` holds what a run saved, one file for each commit measured, named by the
commit. The file of `e964ea48` is the run above, slow cell included. Three fields of it were changed after the run: the two
paths under `machine.modules` and the one under `machine.trees` named a local folder, and now start with
`flux-engine-e964ea48`. Give it to `--against` to read the memory target and to compare the bytes of another
tree with it:

```bash
.venv/bin/python tools/perfbench/perfbench.py --check-targets tools/perfbench/targets.json \
  --against tools/perfbench/baselines/e964ea4876f8b355971e1aee94ff687c345679b5.json --repeats 3 --save out.json
```

`--against` compares digests on any machine, and exits 2 when one differs. The memory target compares the summed footprint
with the saved one, so it means something only on a machine like the one named above: elsewhere, save a baseline of the
older commit first and give that. Times are never compared with a saved file. The command exits 3 when a target is missed or
unread. The verdicts above were read against a run of 0.17.1, not against this file.

## The Kafka sink

**The change.** The sink builds a batch of records a column at a time, the way the file sinks render their
lines, instead of one record at a time. Keys, values, headers and timestamps are the same bytes as before.
Merged as [e80e7f3a](https://github.com/Agenticstiger/flux-engine/commit/e80e7f3a295d636e484399fb34ff05f773593014)
([pull request 196](https://github.com/Agenticstiger/flux-engine/pull/196)).

### CPU time per record

Measured over a broker that keeps nothing, with 3 partitions, so the figures are the sink's own. The driver
that produced them was a script run for the pull request and is not in the repository, so this is its
method, and the table cannot be repeated to the digit from a checkout.

- **Two trees.** The base,
  [cf29f0bf](https://github.com/Agenticstiger/flux-engine/commit/cf29f0bf3670529c5b3d93c793d7c7bdcaea4afa),
  and the change as it stood before its last rebase onto `main`, which does not touch the sink (the merged
  commit [e80e7f3a](https://github.com/Agenticstiger/flux-engine/commit/e80e7f3a295d636e484399fb34ff05f773593014)
  has the same sink). Each was a `git archive` snapshot run from its own unpacked tree, with `PYTHONPATH=.` and
  the same virtual environment.
- **Runs.** Bytecode warm (`PYTHONDONTWRITEBYTECODE` unset) after one warm-up run per case. Five pairs,
  interleaved, the order alternating from pair to pair, and one fresh process per case. Each process timed
  the sink's CPU seconds (`time.process_time`, not the wall clock) and kept its best of 3 runs for JSON and of
  2 for Avro. The table is the median of the five pairs' bests, with their range.
- **Machine.** Nothing else heavy was running, with a load average of 4.8 to 7.7.
- **Streams.** Those of the devices bundle that `tests/bench/test_kafka_sink_overhead.py` builds: JSON change
  events (118,000 records), JSON plain rows (100,000) and Avro change events through an in-memory registry
  client (118,000). That test measures the same quantity with a harness of its own, and its figures are not the
  table's; `make bench` on two checkouts repeats the comparison, not these numbers.

| Stream | Records | Before | After | Change |
|---|---|---|---|---|
| JSON change events | about 118,000 | 5.15 µs (5.08 to 5.62) | 1.75 µs (1.72 to 1.76) | 2.9 times less |
| JSON plain rows | 100,000 | 3.26 µs (3.18 to 3.28) | 1.12 µs (1.12 to 1.22) | 2.9 times less |
| Avro change events | about 118,000 | 15.23 µs (15.19 to 15.26) | 14.95 µs (14.73 to 15.32) | within noise |

Avro does not move because the registry serializer's framing of each record dominates.

### Against a real broker

The aim that [pull request 196](https://github.com/Agenticstiger/flux-engine/pull/196) states, 300,000
records per second for JSON change events against a real broker, is **not met**.
Measured on the change before its last rebase onto `main`, which does not touch the sink, with `python -m tests.bench.kafka_real_broker` (the `kafka` extra and Docker; 190,000 rows and the
best of 3 runs by default) on Apache Kafka 4.4.0, one KRaft node with 3 partitions, and the Karapace 6.2.4
registry, both images pinned by digest in the module. The bench ran alone, with bytecode warm (load average
3.2 to 12).
These figures are that run's, made with the bench as it then was, which timed the sink through a broker wrapper that
counts every record; the [Kafka guide](../how-to/stream-a-simulation-into-kafka.md#performance) gives a later run's,
made for pull request 207 with the bench that times the sink's own adapter.

| Case | Records | Seconds | Records/s | Value MB/s |
|---|---|---|---|---|
| change events, JSON | 224,200 | 1.27 | 176,433 | 47.0 |
| change events, Avro | 224,200 | 3.01 | 74,599 | 6.8 |
| every stream, JSON | 2,125,875 | 10.99 | 193,349 | |
| every stream, Avro | 2,125,875 | 20.45 | 103,940 | |

The same records under the same producer settings through a bare client set the ceiling: 963,669 records/s
transactional with a delivery callback, 1,059,335 without one, 351,176 idempotent with no transaction, and
885,043 through Kafka's own `kafka-producer-perf-test`. A `read_committed` read-back found 224,200 records
against a receipt of 224,200, no duplicates, 57,000 keys, and no key whose event time went backwards. About
2 µs per record remain between the building of a record and the client's produce call; closing that gap is
open work.

**The digests.** The bench generates the devices bundle scaled to its row count and delivers its runs, so
the rows it sends have fixed digests. Read from the run receipt on 18 December 2026, at `main`
[e80e7f3a](https://github.com/Agenticstiger/flux-engine/commit/e80e7f3a295d636e484399fb34ff05f773593014):

| Rows | Stream | Stream rows | Output digest |
|---|---|---|---|
| 100,000 | `device_change` | 109,000 | `sha256:740985b14480e65cf2d91561f82d183066daf544819f2fa266e645f0d4b5ae1e` |
| 100,000 | `reading` | 100,000 | `sha256:db4761a266974859056f6dc985e146bab091c9b88ec226f0d648cbea32f697f8` |
| 190,000 | `device_change` | 207,100 | `sha256:3890f1469f7c81010666533c646a0399edcd40b51ec7b72e1d8c38ec68b09592` |

The 190,000-row run's digest is `sha256:7a51633022834d33905d3f06ec95ee24940d123eba98af0a77f65ab5fb2624fd`.
A change event stream is sent with a tombstone after each delete, which is why it carries more records than
rows.

## `fluid profile`

The data owner writes a profile with `fluid profile`, from forge-cli's `profile` extra, next to the data
([architecture](../explanation/architecture.md)), so it reads every row of the tables it profiles.

**The change.** A Parquet read of at least 100,000 records is held in DuckDB and its columns are measured
there with exact integer aggregates; smaller reads and CSV files are measured in Python as before. The
profile it writes does not change. Merged in forge-cli as
[57f19a01](https://github.com/Agenticstiger/forge-cli/commit/57f19a010ff271c01e67e6542b17bc84e1c253e5)
([pull request 1365](https://github.com/Agenticstiger/forge-cli/pull/1365)) and released in forge-cli 0.51.0.

**How it was measured.** `python -m benchmarks.profiler run` in forge-cli, base `10d48c68e` against the
change, each in its own environment with the same dependencies (DuckDB 2.0.1, Python 3.12.13), on an Apple
M4 Max with the thread variables at 1, bytecode warmed by a discarded pair, base and change alternating. The
million-row case ran with nothing else on the machine (load average 2.6 to 6.2). Medians:

| Case | Records | Base | Change | Peak memory, base to change |
|---|---|---|---|---|
| wide-100000 | 100,000 | 17.03 s | 0.88 s | 445.7 to 139.4 MiB |
| billing-300000 | 3,300,971 | 46.87 s | 17.99 s | 1774.0 to 1190.1 MiB |
| wide-1000000 | 1,000,000 | 189.43 s | 2.76 s | 3731.4 to 402.3 MiB |

**To repeat it**, from a checkout of forge-cli with the `profile` extra installed:

```bash
python -m benchmarks.profiler run --work W --out base.json --fluid base-env/bin/fluid --repeat 3
python -m benchmarks.profiler run --work W --out head.json --repeat 3
python -m benchmarks.profiler compare --base base.json --head head.json
```

`--case 'wide-1000000$'` runs the million-row case alone. Every table is written by DuckDB from a hash of
the row number and a seed, so a scale is the same data on every run.

**The output.** The profile a held read writes is the same document as the one a read measured in Python:
forge-cli's tests compare whole documents byte for byte, with DuckDB at one thread and at two. The case
runs this command on its table:

```bash
fluid profile benchmarks/profiler/wide.fluid.yaml --source wide=W/data/wide-1000000.parquet \
  --allow-non-dp-release --timings --out wide-1000000.profile.json
```

Run on 18 December 2026 with forge-cli 0.51.0, DuckDB 2.0.1 and Python 3.12.13, twice, with the same bytes
each time:

| File | Bytes | Digest |
|---|---|---|
| `wide-1000000.parquet`, the table the benchmark writes | | `sha256:abf0eb34bf4ba16fd83789592b6276297dbe853d9aa4876541c3d68fe3de0a6e` |
| `wide-1000000.profile.json`, the profile | 50,023 | `sha256:8abef45d44f4db4622ab542e8b1f872b902abdc6f075dfbf389c21f44337fbfe` |

DuckDB writes the table, so another DuckDB version may write other Parquet bytes for the same rows; compare
the profile's digest first.

## Repeating a result

To repeat a result here, check out the commit it names, run its command, and compare the digests first. Equal
digests mean the same work was done, so the times can be compared; different digests mean different output,
and the times say nothing about the change. The pull request that each section links to holds the full
validation that went with the measurement.
