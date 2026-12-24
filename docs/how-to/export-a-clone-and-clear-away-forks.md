---
title: "Export a clone and clear away old forks"
description: "Write a living clone, as of a tick, as a run that fluxsim verify reads, and sweep away the forks whose expiry has passed."
---

# Export a clone and clear away old forks

Use this page when you are done with a [living clone](../reference/glossary.md#living-clone). `fluxsim clone export` writes what the clone made as an ordinary run, so the tools that read runs can read it. `fluxsim clone gc` removes the forks whose expiry has passed. [Prove, fork and replay a living clone](../tutorial/prove-and-fork-a-living-clone.md) teaches how to fork.

## 1. Make a clone to work with

The built-in demo world makes a small clone in a few seconds. It also writes its bundle to `.flux/demo-world`, which the checks below use:

```console
$ fluxsim clone up --clone-dir library --ticks 8
genesis run ...
clone sha256:...
tick 8, head sha256:...
stopped after 8 ticks: the --ticks count; rows: membership_change=...
```

## 2. Export it as a run

`--to` names a state directory. The run goes to `DIR/runs/<run id>`, and the run id is the one that the new run's plan gives:

```console
$ fluxsim clone export library --to exported
clone sha256:...
exported through tick 8, head sha256:...
run ... written to exported/runs/...
plan digest sha256:..., run digest sha256:...
rows: membership_change=..., membership_version=...
next: fluxsim verify BUNDLE --run-id ... --state-dir exported
```

The command checks the clone first, as `clone verify` does, and exports nothing if the clone does not hold. A statistical line that fails is only a warning, since every row is still the one the bundle gives: the run is written, and the output names the line and the window. That output, or the `--json` report, is the only record of the warning: the exported run does not carry it. It writes the run only after the clone, its history and the target have all held. The folders it makes are for you alone.

## 3. Check the exported run

`fluxsim verify` reads the export like any other run. The bundle is the one the clone started from:

```console
$ EXPORTED=$(ls exported/runs)
$ fluxsim verify .flux/demo-world --state-dir exported --run-id $EXPORTED | grep -E '^  (golden|artifacts|rows):'
  golden: not this run's: a clone export; no golden baseline recorded yet
  artifacts: every run-digest component reproduces
  rows: ok
```

For the table the clone continues, the export holds the rows of the recorded run followed by the rows the clone made through that tick. Its plan names the clone, the tick and its head. If several event tables read the same history, each with its own lag, one of them can know about a change before another does. The export then holds the changes that all of them have recorded, so that `verify` finds an event for each change in every table. An event about a later change is left out, and a line of the report starts with `events left out of`, counts them for each table and names the table that is behind. The clone keeps those events, and an export of a later tick has them. The exported run does not carry this count either, so keep the report if you need it. The report also says what else it left out. The evidence that `fluxsim ship` wrote for the recorded run is not copied: the scorecard, the evidence report and the fidelity records belong to that run, not to the clone. Ship the export again if you want its own evidence. `fluxsim replay` does not apply to an export, because an export is not a recorded run. Replay the clone with `fluxsim clone replay` instead.

## 4. Export an earlier tick

`--through` names the last tick to export. It runs from 1 to the clone's last tick, and an export never replaces a run that exists:

```console
$ fluxsim clone export library --to early --through 4 | grep '^exported'
exported through tick 4, head sha256:...
$ fluxsim clone export library --to exported   # exit 1
exported/runs/... exists; an export does not replace a run
$ fluxsim clone export library --to late --through 99   # exit 2
clone: --through is a whole number from 1 to the committed tick, 8: 99
```

Exit 1 means the export could not be written, and exit 2 means the command was given a value it cannot use. In both cases nothing was written.

## 5. Mark a fork to expire

A fork is a new clone that keeps the first ticks of another. `--ttl` marks when the fork may be collected. It is only a mark: nothing removes the fork but `clone gc`. This fork expires in one second, so that the next steps can show it going. A real fork would take days, such as `P7D`:

```console
$ mkdir forks
$ fluxsim clone fork library --clone-dir forks/short --at 4 --ttl PT1S | grep '^in '
in forks/short, marked to expire at ...; fluxsim clone gc removes it
$ fluxsim clone fork library --clone-dir forks/week --at 4 --ttl P7D | grep '^in '
in forks/week, marked to expire at ...; fluxsim clone gc removes it
$ fluxsim clone fork library --clone-dir forks/keep --at 4 | grep '^in '
in forks/keep, no expiry
$ sleep 2
```

## 6. Collect the forks that have expired

Give `gc` a folder, and it looks at the clones directly inside it. `--dry-run` lists what it would remove and removes nothing:

```console
$ fluxsim clone gc forks --dry-run
would remove 1, kept 0, not expired 2
would remove:
  .../forks/short (clone sha256:...)
not expired:
  .../forks/keep (clone sha256:...)
  .../forks/week (clone sha256:...)
dry run: nothing was removed
```

Run it again without `--dry-run` to remove them:

```console
$ fluxsim clone gc forks
removed 1, kept 0, not expired 2
removed:
  .../forks/short (clone sha256:...)
not expired:
  .../forks/keep (clone sha256:...)
  .../forks/week (clone sha256:...)
$ ls forks
keep
week
```

A clone with no expiry is never removed. A clone that has expired is removed only when it is safe to remove it: no process holds its directory, you own it, nobody else can write to it or to the folder that holds it, and everything in it is a regular file or folder that a clone writes. A clone that fails one of these tests, for example because it holds a file of your own, is reported as kept, with the reason, and that is not a failure. `gc` exits with 0 when the sweep ran, and with 2 for a path that does not exist.

## Read next

- [Run a clone in the background and control it](./run-a-clone-in-the-background.md): pause, speed up and stop a clone that is running.
- [Start a clone from a recorded run and steer it](./start-a-clone-from-a-recorded-run.md): start clones from a run, and change a clone with an entry.
- [`fluxsim clone`](../reference/cli/clone.md): every option of `export` and `gc`.
