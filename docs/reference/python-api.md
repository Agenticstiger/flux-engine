---
title: "Python API"
description: "flux_engine.api and flux_engine.engine: the governed extension contract and the library entry point, name by name."
---

# `flux_engine.api`: the governed extension contract

This package is the surface a third-party implementation targets and an
in-process consumer imports against. Everything outside `flux_engine.api`
and `flux_engine.engine` (the facade described under "The engine facade"
below) is internal and may move without notice. Everything inside this
package is governed by `__api_version__`, which is `"0.2"` today and
moves on its own schedule. Removing or renaming anything listed below is
a breaking change to that number, regardless of what the engine's own
version does.

The package holds Protocols and frozen records only. There is no logic
here to disagree with the kernel about, no runtime import into the kernel,
and no number that is not a `Decimal` or an `int`.

## Rules the surface keeps

- `VerifyVerdict` keeps two answers apart: whether a run reproduces, and whether the
  scenario describes the world. It has no `__bool__`, so `if verdict:` is always true,
  and no `passed` or summary accessor. Read the two fields.
- `Scorecard` records where a dial's setting came from. A grade that was never computed
  is reported as absent, never as a default number.
- `AccuracyGate` fixes an order: register a prediction before its horizon, score it
  against the readout afterwards, record the verdict either way, misses included.
- Every record is frozen, every plural field is a tuple, and no field holds a float.

Why the two verdict fields stay apart is in
[the evidence pack](../explanation/the-evidence-pack.md).

**Four ports are reserved**: `AccuracyGate`, `ExpressionEvaluator`, `FidelityProver` and
`SkillRunner`. This build publishes their shape, ships no implementation of it, and has
no parameter through which a consumer could inject one. They are shapes to design
against, not extension points to ship against, and the tables below mark them.

## The names

### Digests

| Name | What it is |
|---|---|
| `DigestRef` | A digest together with the domain it was taken in and what it was taken over. The unit every port speaks in, so two digests of different kinds are never silently compared. |
| `DIGEST_DOMAINS` | The three domains a digest can belong to: file bytes, a canonical document, an emitted stream. |

### Expressions

| Name | What it is |
|---|---|
| `ExpressionEvaluator` | *Reserved.* The shape of a checker for a segment or guard expression: it compiles against the attribute model and returns a predicate, and every way an expression can be wrong is reported at compile time, not when it runs. The engine's own compiler is a pair of module-level functions of a different shape. |
| `ExpressionScope` | The three scopes an expression can be written against: a subject, an event, an observed readout. |

### Emitting rows

| Name | What it is |
|---|---|
| `EmitHeader` | The declared shape of one emitted stream: the expose, its columns in declared order, their types, and the contract they were declared under. |
| `EmitSink` | Somewhere rows are written: opened once, written to, closed once, including when the run fails. The stream's digest is taken above the sink, so which sink is in use cannot change what the run is answerable for. |

### Calibration

| Name | What it is |
|---|---|
| `Calibrator` | Turns aggregate statistics into dial settings and reports how much those settings are worth. Aggregates only: individual records never reach it. |
| `Scorecard` | Where a setting came from, how it was graded, over what period, and how much weight that supports. Reports absence as absence. |
| `Provenance` | Declared, fitted, or scored. |
| `Credibility` | The band the evidence supports: not established, declared, backtested, or validated against a live comparison. |

### Outcome accuracy

| Name | What it is |
|---|---|
| `AccuracyGate` | *Reserved.* Register a prediction, score it against what was observed, record the verdict. The `fluxsim accuracy` commands do this work; they do not go through this shape. |
| `PredictionRecord` | A statement about the future, fixed before the future arrives. |
| `ObservedReadout` | What actually happened, read after the horizon, with the sample it rests on. |
| `AccuracyVerdict` | The comparison of one prediction with one readout, carrying what it rests on so it still says so when quoted alone. |
| `AccuracyOutcome` | Within the declared interval, outside it, or not scored. |

### Claims

| Name | What it is |
|---|---|
| `Claim` | One sentence the engine will stand behind, with the basis it rests on and the digests a reader can re-take. |
| `ClaimType` | The four questions a claim can answer: conformance, reproducibility, fidelity, validity. |
| `ClaimBasis` | What a claim rests on: a live randomised comparison, a historical period held out of the inputs, or nothing. The third is a stated position, not a missing field. |

### The fidelity check

| Name | What it is |
|---|---|
| `FidelityStatement` | What is being checked and against which committed summary of the source. |
| `FidelityProver` | *Reserved.* The shape of something that runs where the source data lives and produces a backing artefact if its backend has one. In v0.1 no backend does, so nothing implements it. |
| `FidelityVerifier` | Runs anywhere; re-evaluates the statement from what crossed the boundary and returns the claim it supports. |
| `ProofSystem` | Names the backend a record was produced under. In v0.1 there is one, called `none`, and the record states it rather than omitting it. |

### The agentic tier

| Name | What it is |
|---|---|
| `ModelPort` | The one place a language model can be reached. It may only return content; it has no path to the scheduler, the trace, or an emitted row. |
| `SkillRunner` | *Reserved.* Runs a skill through a model port under a token budget, reusing an earlier answer when the call is identical. |
| `SkillInvocation` | One call, addressed by everything that makes it repeatable: the seed path, the request, and the governing policy. |
| `SkillProposal` | Content offered to the engine, which decides what to do with it, including whether the content was reused rather than asked for again. |

### Lineage

| Name | What it is |
|---|---|
| `LineageEmitter` | Sends lineage reports somewhere. A receiver that is down loses the report, never the work; whether reports arrived is a question a caller can ask. |
| `LineageEvent` | One report about a run at one point in its life. Carries digests and declarations, never rows. |
| `LineageEventType` | Start, complete, fail, abort. |
| `DatasetRef` | One end of a lineage edge. |

### Living clones

| Name | What it is |
|---|---|
| `CloneView` | One reading of a clone: its id, committed tick, tree head, `G`, tick length, reach, rows per stream, checkpoints, state, pace, ticks per second, lag and badge. Pace, rate and lag are the writer's last acknowledgement and are absent when the clone has none. |
| `CloneState` | Running, paused or stopped. Whether a writer is there is told by the clone directory's lock, never by what the clone last wrote. |
| `CloneBadge` | What the clone's numbers rest on: a line, the reason, and the digest of the privacy receipt when the run recorded one. The engine makes it from the clone's recorded evidence; a surface shows it and never computes it. |
| `CloneReach` | How far a clone can run, and the emit and column that set it. |
| `StreamRows` | The rows one stream holds. |
| `CloneTick` | One committed tick as a sample shows it: its window, the rows each stream holds and the first rows of each. |
| `CloneControlResult` | The outcome of one control request: its sequence number, the surface that asked, what was asked, and whether the writer acknowledged it in time. |

A rate on this surface is a decimal string and a lag is whole milliseconds, so no field is a float.

### The verify readout

| Name | What it is |
|---|---|
| `VerifyVerdict` | Two disjoint answers and their claims. `headline()` renders both in one line: `reproducible: yes \| validity: not asserted`, because the second half's absence reads, to every reader, as the stronger claim. |
| `Reproducibility` | Reproducible, not reproducible, or not checked. The third is not a negative answer. |
| `Validity` | Not asserted, supported, or not supported. Not asserted is the default, and the honest answer for a run that measured nothing against the world. |

### Stage results

| Name | What it is |
|---|---|
| `StageResult` | What one stage returned: its exit code, its captured output, and a read-only view of its structured artefacts. |
| `StageName` | The seven stages of the loop, in order: validate, plan, apply, run, verify, ship, replay. `sample` is outside the loop and not one of them. |
| `EngineError` | Base failure. Catch it to handle any stage. |
| `ValidateFailed`, `PlanFailed`, `ApplyFailed`, `RunFailed`, `VerifyFailed`, `ShipFailed`, `ReplayFailed` | One per stage, so a caller that cares about exactly one (a withheld bundle, say) does not have to match on text. A failed `sample` raises `EngineError` itself; branch on its `FLX-341x` code. |

`StageResult.success` answers one question about one stage. It is not a
verdict about a run; that is `VerifyVerdict`, and it deliberately does not
reduce to a single boolean.

The stage functions in `flux_engine.engine` do not raise these errors. A stage that
fails returns a `StageResult` whose `success` is false and whose `error_code` names the
failure. Call `result.raise_for_status()` to get the stage's typed exception.

## The engine facade

`flux_engine.api` is the vocabulary; `flux_engine.engine` is the way in.
It is the library entry point a host process imports: one `async def`
per stage. Each dispatches to the synchronous stage functions via
`asyncio.to_thread`, so an in-process consumer never blocks its event
loop on a run that takes real wall-clock time. It mirrors forge-cli's
`fluid_build.engine` (the Pulumi Automation API pattern).

<!-- invisible-code-block: python
import os, pathlib
from flux_engine.starter import scaffold
os.chdir(workdir)
scaffold(pathlib.Path("bundle"))
-->

```python
import asyncio

from flux_engine.engine import run

result = asyncio.run(run("./bundle", state_dir="./.flux", verify=True))
assert result.success
result.raise_for_status()  # does nothing here; on a failed stage it raises RunFailed
```

Seven callables, one per stage, each returning the `StageResult` named
below: `validate`, `plan`, `apply`, `run`, `verify`, `ship`, `replay`. An eighth,
`sample`, makes rows with the shape of a FLUID contract's ports from the contract's text
alone ([The sample mode](./sample.md)); its result's `stage` is `"sample"`. Its `view=` keyword is
`"as-produced"` (the default) or `"protected"`, the same rows as each output port's policy and its
columns' `sensitivity` let a reader see them, and `principal=` names that reader (with the protected
view only). A policy the view cannot apply is refused with `FLX-3415`, before any row is made.

Eleven more callables reach a living clone: `clone_try`, `clone_up`, `clone_status`,
`clone_pause`, `clone_resume`, `clone_speed`, `clone_stop`, `clone_export`, `clone_fork`, `clone_entry_add` and `clone_gc`. Each takes a bundle (`clone_try`,
`clone_up`) or a clone directory positionally, everything else by keyword, and returns a
`StageResult` whose `stage` is `"clone-try"`, `"clone-up"`, and so on. `clone_status` carries a
`CloneView` as `artifacts["view"]`, beside the status document `fluxsim clone status --json` prints, and
the clone records are one camelCase JSON form in `envelope` and on the command line. `clone_try` and
`clone_up` take no bundle for the built-in demo world, a `profile` for a bundle that pins one, and a `scale` that sizes the genesis run as `run` does (rows and key spans together, `FLX-3405` for a size that is none). A clone that runs on outlives a call, so `clone_up` runs to a
stop condition (`ticks` or `until`) or, with `detach=True`, starts `fluxsim clone up` as a child
process (a list of arguments, never a shell) and returns once that process has written its first
acknowledgement; a detached clone with neither `ticks` nor `until` needs a `pace` other than `max`. From then on the
clone is steered with `clone_pause`, `clone_resume`, `clone_speed` and `clone_stop`, which write one
owner-only control file in the clone directory and wait a bounded time for the writer to
acknowledge. These need a POSIX system; on Windows they are refused.

`clone_export(clone_dir, *, to, through=None, bundle_dir=None, state_dir=None)` writes a clone as a run under
`to` and `clone_fork(clone_dir, *, clone_dir_new, at=None, ttl=None, bundle_dir=None, state_dir=None)` makes a new
clone from its first `at` ticks; `clone_gc(paths, *, dry_run=False)` removes the forks whose expiry has passed. Each
returns a `StageResult` named `"clone-export"`, `"clone-fork"` or `"clone-gc"` whose `artifacts` is the report's
document, the one `fluxsim clone <verb> --json` prints. The documents of an export and a fork hold
`statisticalAlarms`, one entry (`line`, `stream`, `window`, `detail`) for each statistical line of the clone's verify that
fails, and `[]` when none does; an alarm warns and refuses nothing. The document of an export also holds `eventsLeftOut`,
one entry (`stream`, `events`, `written`, `waitsOn`, `reason`) for each stream with events the export does not hold, since
one or more of the streams in `waitsOn`, which read the same history, have not recorded those changes yet. A clone that does not
hold, a target that exists or a link in the way is exit code 1; a bad argument is exit code 2.
`clone_entry_add(clone_dir, *, parameter, group=None, value, bundle_dir=None, state_dir=None)` gives a clone no process
runs an entry from its next tick (`"clone-entry-add"`): its `artifacts` hold the kernel's `status` (`accepted`,
`pulledBack` or `refused`), its `reason`, the `entry` as written and the tick it takes effect `from`. A refused entry
writes nothing and is exit code 1.

`envelope(result)` turns any of those results into the document `fluxsim <stage> --json`
prints for it: `formatVersion`, `stage`, `exitCode`, `ok`, `artifacts` and `error`, in plain
JSON values. A host that stores or forwards results holds one shape whether it called the
library or ran the command. The schema of each stage's document ships in the package:

```python
from jsonschema import Draft202012Validator

from flux_engine.engine import envelope
from flux_engine.result_format import FORMAT_VERSION, result_schema

document = envelope(result)
assert document["formatVersion"] == FORMAT_VERSION == "1.3"
Draft202012Validator(result_schema("run")).validate(document)
```

[RESULT-SPEC](../spec/RESULT-SPEC.md) states what a minor and a major version may change, and
`self_describe()["result_format"]` names the version and every schema's `$id`.

`validate` takes an optional `profile=` keyword, the path of the profile the Simulation pins. With it, `validate`
refuses what `plan` refuses about that profile, as `fluxsim validate --profile FILE` does. It refuses three things.
One is a profile that is not the pinned one or cannot be read (`FLX-3109`, `FLX-3110`). Another is an overlay that
names a table or column the profile lacks (`FLX-3105`). The last is a profile that lacks a table or column the
register cites (`FLX-3113`). Without the keyword, `validate` reads no profile.

`validate_grades(contract, profile)` is `validate` before a bundle exists, as `fluxsim validate --contract C
--profile P` is: it holds each column the FLUID contract labels with a sensitivity to the minimum grade the
profile's grade meets, and a profile below one is refused with `FLX-4005`, naming at most ten columns below its
minimum, then "and N more". The contract is first held to the FLUID schema as a bundle's is (`FLX-3105`). Its
result's `stage` is `"validate"`. A pass does not cover the ceiling on the privacy ledger, a floor a Simulation
raises, a labelled column of a reference expose or a generator plugin that lowers the grade, which need a
Simulation and are read by `plan`; the artifacts `ledgerCeilingChecked`, `raisedFloorsChecked`,
`referenceExposesChecked` and `generatorGradesChecked` are false. Every expose in the contract is held to
the floor, because with no bundle the set a Simulation emits is unknown (`plan` checks only the exposes it
emits), so a contract whose unemitted exposes `plan` would never grade can be refused here.

Two contracts hold on them:

**Frozen kwarg names**, from that module's first release forward. Adding
an optional keyword argument is not a breaking change; renaming or
removing one is. Every callable takes its bundle directory positionally
(`sample`, its contract text) and everything else by keyword.

**A soft timeout.** Every callable accepts `timeout: float | None`. When
it fires the awaiter gets `TimeoutError`, but the stage thread keeps
running in the background (Python threads cannot be cancelled), so this
is a bound on how long the *caller* waits, not a kill. Same contract
forge-cli's engine documents.

**More than one job.** `plan`, `apply`, `run`, `verify` and `replay` take `jobs`
(default 1): how many processes may generate or read an emit's rows from declared
statistics. The rows and every digest are the ones one job gives. A run starts one
pool of worker processes for all its emits and gives each worker the plans once. Where the
host runs with `-P` or with `PYTHONSAFEPATH` set, as `fluxsim` does, the pool starts right
after the bundle is loaded, from a thread of its own, and its workers wait for the plans
while the run compiles and simulates; elsewhere it starts when the rows are made. They are
started from a forkserver (with spawn where there is none), so each one imports the host's
main module again. A script that passes `jobs` above 1 keeps its work under
`if __name__ == "__main__":`. Whatever it does at the top level, outside that block, happens
again in every worker. Runs in one process
share one worker per CPU. An emit gets the workers it asks for or what
other runs have left. The count the run summary prints ("4 processes")
therefore also tells a caller how busy the process is. The soft timeout stops
neither the stage thread nor its workers; after `TimeoutError` they run on,
and keep their share of the workers, until the stage ends. Workers start
with the current directory off their import path. Unless the host already
runs with `-P` or with `PYTHONSAFEPATH` set, the engine sets
`PYTHONSAFEPATH` for the moment it starts them. Other threads of the host
can see this setting. `fluxsim` sets it for its whole process. So a sink or plugin
that starts a Python script of its own as a child process passes that
script the directories it imports from. Its own directory is not on its
path either.

**Strict coverage**. `plan`, `apply` and `run` take `strict_coverage`
(default `False`). A column that falls back to a type default is named by the
plan either way. With `strict_coverage=True` it is refused instead, with
`FLX-3304` and a table of every such column, before any row is drawn. So is
a declaration the contract makes and the run does not generate, with
`FLX-3305`. The
setting changes whether a run is accepted and never what an accepted run
produces. A Simulation that declares `strictCoverage: true` in its extensions
asks for the same refusal, and `strict_coverage=False` does not turn that off.

Stability here is governed by the frozen-kwarg promise in that module's
own docstring, not by `__api_version__`: `__api_version__` covers the
names exported from `flux_engine.api`, and the facade exports none of
them; it returns them. Nothing in `flux_engine.engine` is on a digest
path (the import-linter contract in `pyproject.toml` forbids the kernel
packages from importing it), so it is orchestration over
`flux_engine.stages` and nothing else.

## Using it

```python
from flux_engine.api import VerifyVerdict, Reproducibility, Validity

verdict = VerifyVerdict(
    reproducibility=Reproducibility.REPRODUCIBLE,
    validity=Validity.NOT_ASSERTED,
)
assert verdict.headline() == "reproducible: yes | validity: not asserted"
```

Implementing a port is a matter of matching its shape: nothing needs to be
registered or subclassed, and every port can be checked at a boundary with
`isinstance`:

```python
from flux_engine.api import EmitSink

assert not isinstance(object(), EmitSink)  # an object with a sink's methods would pass
```

## Stability

The export list is pinned by a snapshot test that fails on an addition as well as on a
removal. A new name on this surface is therefore a decision, taken together with the
`__api_version__` bump and a row on this page, and never something noticed later. The
same test pins the rules listed at the top: frozen records, no float fields, ports that
can be checked with `isinstance`, and a `VerifyVerdict` with no way to collapse its two
answers into one.
