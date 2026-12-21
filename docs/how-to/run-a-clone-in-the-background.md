---
title: "Run a clone in the background and control it"
description: "Keep a living clone running at a chosen pace, then change its pace, pause it, run it on and stop it from another terminal, and pick it up again from its checkpoint."
---

# Run a clone in the background and control it

Use this page when a [living clone](../reference/glossary.md#living-clone) should keep running while you do something else, and you want to steer it from outside: slow it down or speed it up, pause it, run it on, and stop it cleanly. A clone that runs at a pace waits between its ticks, so there is time to talk to it. The commands reach it through a control file in its directory, and none of them changes a digest: the pace and the pauses are not part of the clone's record. [A living clone, tick by tick](../tutorial/a-living-clone.md) teaches the first steps.

## 1. Start a clone that keeps running

`--pace x86400` means that one day of the clone's world passes in each second of your time, and the tick is one day. `--ticks 300` is a safety net: if you walk away, the clone ends by itself. The `&` at the end of the line puts it in the background, and its output goes to `up.log`:

```console
$ fluxsim clone up --clone-dir live --pace x86400 --ticks 300 > up.log 2>&1 &
```

The first seconds go to making the run the clone starts from. Wait until the clone says it is running. The loop gives up after 30 seconds:

```console
$ for i in $(seq 150); do fluxsim clone status live 2>/dev/null | grep '^state running' > /dev/null && break; sleep 0.2; done
$ fluxsim clone status live | grep '^state'
state running: x86400, ...
```

## 2. Change the pace

`speed` takes the new pace as its second word. The running clone takes it within 200 milliseconds and counts its next ticks from then, so none of them is late. This command doubles the speed. `--wait 30` allows up to 30 seconds for the clone to answer, which is more than it needs:

```console
$ fluxsim clone speed live x172800 --wait 30
the clone is running, pace x172800 (request 1 from cli)
$ fluxsim clone status live | grep -E '^(state|last request)'
state running: x172800, ...
last request: number 1 from cli
```

The pace can also be `realtime`, `live`, which catches up and then follows the wall clock, or `max`, which does not wait at all.

## 3. Pause it

`pause` asks the clone to stop after the tick in hand, commit that tick, write a checkpoint and wait:

```console
$ fluxsim clone pause live --wait 30
the clone is paused, pace x172800 (request 2 from cli)
$ fluxsim clone status live | grep '^state'
state paused: x172800, ...
```

A paused clone still holds its directory, so it is still a running process, and it makes no ticks. Its tick count stays where it was until you run it on.

## 4. Run it on

`resume` asks a paused clone to run on:

```console
$ fluxsim clone resume live
...
```

Look at the state, and it is running again:

```console
$ fluxsim clone status live | grep '^state'
state running: x172800, ...
```

## 5. Stop it

`stop` asks the clone to stop after the tick in hand, commit it, write a checkpoint and exit. The command waits until the clone has released its directory:

```console
$ fluxsim clone stop live --wait 30
the clone is stopped, pace x172800 (request 4 from cli); the clone directory is released
$ fluxsim clone status live | grep '^state'
state stopped: no process runs it
```

`pause`, `speed` and `stop` talk to a process. Once none runs the clone, there is nothing to read the request, and they say so:

```console
$ fluxsim clone pause live   # exit 2
clone: the clone is not running: no process holds its directory, so nothing would read the request
```

## 6. Pick it up from its checkpoint

A stopped clone is resumed from its latest checkpoint. The ticks after the checkpoint are regenerated and checked, and the clone steps on. Here it takes two more ticks:

```console
$ fluxsim clone resume live --ticks 2
clone sha256:...
tick ..., head sha256:...
stopped after 2 ticks: the --ticks count; rows: membership_change=...
resumed from the checkpoint of tick ..., 0 ticks regenerated
$ fluxsim clone verify live | tail -n 1
the clone holds
```

Two clones of one recorded run that have the same tick length, the same entries and the same ticks have the same head, however fast each ran and however often it paused. [Prove, fork and replay a living clone](../tutorial/prove-and-fork-a-living-clone.md) shows how to read and compare heads.

## Read next

- [Start a clone from a recorded run and steer it](./start-a-clone-from-a-recorded-run.md): change a stopped clone's law with an entry.
- [Time: lifetimes, versions, rates and clones](../explanation/time-in-a-run.md): why the pace and the pauses are in no digest.
- [`fluxsim clone`](../reference/cli/clone.md): every option of `pause`, `speed`, `stop` and `resume`.
