---
title: "Progress events"
description: "The events a plan, apply, run or replay reports as it works: how to ask for them, their types and data, the schema, the order, the stderr rule and the failure rules."
---

# Progress events

A long stage can be followed as it runs, without parsing its text and without a socket or a service. `fluxsim plan`, `apply`, `run` and `replay` take `--events PATH`, and the library stages take `on_event`. Both report the same events.

## Asking for them

| Where | How |
|---|---|
| Command line | `--events PATH` writes one event per line (JSON lines) to a new file. `--events -` writes them to standard error, so standard output stays for the result and for `--json`. With `-` the progress lines a terminal shows are not written, so the two do not mix. When a stage fails, its human error lines still go to standard error after the event lines: a reader of `-` skips the lines that are not JSON, or runs with `--json` for a standard error of events alone. |
| Library | `on_event=` on `flux_engine.engine.plan`, `apply`, `run` and `replay`, and on the stage functions of the same names in `flux_engine.stages`. The value is a function of one mapping, `Optional[Callable[[Mapping[str, Any]], None]]`, called synchronously, in order, from the stage's own thread. |

Events are outside every digest. A run's files, plan, receipts and digests are the same bytes with and without them, with a file or a callback, at any `--jobs`. Worker processes report nothing: a phase is the serial path of one process.

## The events

Each event is a [CloudEvents](https://github.com/cloudevents/spec/blob/v1.0.2/cloudevents/formats/json-format.md) 1.0 object in the JSON event format, structured mode, built with the standard library alone.

```json
{
  "specversion": "1.0",
  "id": "0e4c6a1e-5a37-4a3f-9d52-5d1b8f1f6a10",
  "source": "fluxsim/run",
  "type": "flux.phase.finished",
  "time": "2026-12-03T06:38:32.269Z",
  "datacontenttype": "application/json",
  "sequence": "3",
  "subject": "sim-payment-recovery",
  "data": {"stage": "plan", "phase": "load", "seconds": 0.366}
}
```

| Key | Meaning |
|---|---|
| `specversion` | `"1.0"`. |
| `id` | A fresh UUID for each event. |
| `source` | `fluxsim/<stage>`, the outermost stage asked for. A run's plan and apply report as `fluxsim/run`. |
| `type` | One of the types below. |
| `time` | RFC 3339, UTC with `Z`, to the millisecond. |
| `datacontenttype` | `"application/json"`. |
| `sequence` | The CloudEvents sequence extension: `"1"`, `"2"`, `"3"` and so on, a decimal string, counted for each outermost stage call. |
| `subject` | The simulation id, on every event from the point the stage knows it. `plan`, `apply`, `run` and `replay` carry it from their first event when the call names the simulation (`--simulation-id`); otherwise a plan and a run carry it from the `profile` phase on (the plan sets it after the simulation has run, so the earlier events have none), and an apply and a replay from the first event after the recorded plan is read. Absent before that, so the `flux.stage.started` event of such a call has none. |
| `data` | An object whose keys are closed for each type. |

| Type | `data` |
|---|---|
| `flux.stage.started` | `stage`. One for each stage, nested ones included: a run reports `run`, then `plan`, then `apply`. |
| `flux.phase.finished` | `stage`, `phase`, `seconds`, and `port` on an `emit` or `frame` phase. One for each span and lap of the stage's timings, whether or not `--timings` was asked for, with the same phase names. `phase` is one of a closed list (`load`, `compile`, `simulate`, `plan emits`, `emit`, `frame`, `digests`, `profile`, `plan record`, `stage`, `write ledgers`, `write emits`, `attestation`, `write run files`, `check stage`, `check bundle`, `commit`); the output port of an `emit` or `frame` phase is in `port`, as the contract names it. Seconds are wall-clock, rounded to three places. A phase can be reported again when a stage repeats work. |
| `flux.stage.finished` | `stage`, `outcome` (`succeeded` or `failed`), `seconds`, and `code` when the stage failed with an `FLX` code. |
| `flux.port.emitted` | `stage`, `port`, `rows`. The synthetic rows one output port emitted, with the port id as the contract names it. Reported where the engine generates the rows (the plan, or an apply that generates them), not where it commits rows a plan staged. |

An event never carries a message, a path, a value or a count read from an input or a profile. The data keys are fixed by the schema, and `rows` is a count of synthetic output only.

## The schema

[`progress-event-1.schema.json`](../spec/progress-event-1.schema.json) (JSON Schema, draft 2020-12) holds one event: `oneOf` the four types, each with `additionalProperties: false`. It ships in the package, `flux_engine.result_format.progress_event_schema()` reads it offline, and `fluxsim describe --self` names its version and `$id` under `progress_events`. It is not a result document: `formatVersion` of the `--json` result is unchanged.

## Failure rules

- A callback that raises stops the stage with that exception. The library facade returns it as the stage's failure result, as for any stage error, and the command line reports it through its error path. No further event is offered to a callback that raised.
- `--events PATH` creates the file new, mode `0600`, exclusively, and its last path component is never a link. A name already taken, a symbolic link and a directory are refused before any work is done, with `FLX-3421`; nothing is overwritten or followed.
- A line that cannot be written while the stage runs stops the stage with `FLX-3421`. Each line is flushed as it is written, so a reader that follows the file sees it at once.
- A sink that fails on the last event of a stage that succeeded stops the stage with that error: the log is incomplete, so the run says so. The run's files are committed by then. When the stage had already failed, its own error is the one reported, not the sink's. A sink error held back that way is still reported if the stage catches its own error and goes on to succeed.
- A sink that raises in the middle of an apply leaves the run as an interrupt (Ctrl-C) would: no receipt is written yet, and running the apply again repairs it, to the same digest.
- A facade call that ends with a `timeout` does not stop the stage thread: it keeps running, and the callback keeps receiving events. Raising from the callback is how a host stops it.
- The log is never read back. In the state directory or the output directory it is one more file there: no run file, receipt, digest or shipped archive takes it in. Do not name a file inside a run's own directory (`<state-dir>/runs/<id>`): `verify` and `ship` refuse a run directory that holds a file the run did not write (`FLX-2123`). A directory that does not exist yet is not made for it (`FLX-3421`).
- An emitter belongs to the stage call that made it. A stage started from inside a callback, or from work scheduled by one after the stage ended, reports to its own `on_event` and never to the earlier call's.
