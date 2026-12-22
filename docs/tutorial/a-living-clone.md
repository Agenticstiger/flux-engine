---
title: "A living clone, tick by tick"
description: "Watch a clone of a small lending library carry on past the end of its history, start one you keep, carry it on a few days and check its record."
---

# A living clone, tick by tick

A run ends where its history ends. A *living clone* carries on from there, one step of its
clock at a time, and keeps a record whose head any tool can recompute from its leaves. In this lesson you watch a
clone of a small lending library that FLUX carries inside it, start one you keep, carry it
on a few days, and check its record. [The next lesson](./prove-and-fork-a-living-clone.md)
shows that one day is part of it, forks it, and rebuilds it from the bundle and the
recorded run. Nothing here needs data, an account or a network.

You need the `fluxsim` command from step 1 of [the first tutorial](./first-evidence-pack.md) and
an empty directory to work in.
Three words come up all the time. A **tick** is one step of the clone's clock, and here it is
one day. The **genesis** is the recorded run that the clone carries on from. The **head** is
one fingerprint that stands for every tick so far. If another word is new, the
[glossary](../reference/glossary.md) defines it.

## 1. See one work

`clone try` runs the library for a few ticks, prints what happened, and removes everything
it made. The library has 1,000 memberships on record, and 200 of them are already cancelled when
the clone starts. Each is on one of three plans. The 800 open ones stay on a plan for 180
days on average before they change it, and each ends at a rate of 0.15 a year. Those
numbers are declared in the library's bundle. They are not measured from any records.

```console
$ fluxsim clone try --ticks 3
the demo world, a lending library: declared numbers only; genesis sha256:..., G 2025-12-31T00:00:00Z
tick 1    2026-01-01  membership_change +6
    {"event_id": 7001, "member_id": 140, "op": "u", "changed_at": "2026-01-01", "recorded_at": "2026-01-01", "before_plan": "plus", "after_plan": "basic"}
    {"event_id": 7002, "member_id": 356, "op": "u", "changed_at": "2026-01-01", "recorded_at": "2026-01-01", "before_plan": "family", "after_plan": "plus"}
    {"event_id": 7003, "member_id": 415, "op": "u", "changed_at": "2026-01-01", "recorded_at": "2026-01-01", "before_plan": "plus", "after_plan": "basic"}
tick 2    2026-01-02  membership_change +9
    {"event_id": 7007, "member_id": 87, "op": "u", "changed_at": "2026-01-02", "recorded_at": "2026-01-02", "before_plan": "basic", "after_plan": "family"}
    {"event_id": 7008, "member_id": 208, "op": "u", "changed_at": "2026-01-02", "recorded_at": "2026-01-02", "before_plan": "basic", "after_plan": "plus"}
    {"event_id": 7009, "member_id": 240, "op": "u", "changed_at": "2026-01-02", "recorded_at": "2026-01-02", "before_plan": "plus", "after_plan": "basic"}
tick 3    2026-01-03  membership_change +3
    {"event_id": 7016, "member_id": 118, "op": "d", "changed_at": "2026-01-03", "recorded_at": "2026-01-03", "before_plan": "basic", "after_plan": null}
    {"event_id": 7017, "member_id": 587, "op": "u", "changed_at": "2026-01-03", "recorded_at": "2026-01-03", "before_plan": "basic", "after_plan": "family"}
    {"event_id": 7018, "member_id": 685, "op": "u", "changed_at": "2026-01-03", "recorded_at": "2026-01-03", "before_plan": "family", "after_plan": "plus"}
3 ticks, head sha256:...; the run and the clone were in a temporary directory, now removed
```

`G` is the genesis time: the library's recorded history ends there, and tick 1 is the first
day after it. Each tick may add rows. Here the rows are changes of membership: `op` is `u` for
an update and `d` for a member who left. A join would be `c`, but a clone makes none, so its
membership only shrinks. The page shows the first three rows of each tick.

## 2. Keep one

`clone up` runs the library's genesis, records it, and starts a clone in a directory you
name. `--ticks 5` stops it after five ticks.

```console
$ fluxsim clone up --clone-dir library --ticks 5
genesis run ...
clone sha256:...
tick 5, head sha256:...
stopped after 5 ticks: the --ticks count; rows: membership_change=29
```

The genesis run is the recorded history the clone carries on from, and `up` keeps it under
`.flux/runs` as any run is kept. The clone is the directory `library`. It has an id of its
own, and the head at tick 5 is the fingerprint of the genesis and the five ticks it holds.

Each tick is stored as a file of rows, one row to a line, in the order of the table's
columns: `event_id`, `member_id`, `op`, `changed_at`, `recorded_at`, `before_plan` and
`after_plan`. This is tick 5:

```console
$ head -n 2 library/segments/streams/membership_change/000000000005.ndjson
[7022,64,"d","2026-01-05","2026-01-05","family",null]
[7023,381,"u","2026-01-05","2026-01-05","basic","family"]
```

## 3. Ask where it stands

```console
$ fluxsim clone status library
clone sha256:...
state stopped: no process runs it
last request: none
tick 5, head sha256:...
G 2025-12-31T00:00:00Z, tick 86400000 ms, reach none (key room)
rows: membership_change=29
checkpoints: 0, 5
badge: declared numbers only (the bundle pins no profile: its numbers come from no records)
```

`status` reads the directory and changes nothing. A clone keeps a checkpoint now and then so
that it can start again from there, and this one holds two: tick 0, the genesis, and tick 5.
The last line is the privacy badge. A bundle with no profile has only the numbers its author
declared, and the badge says so. [What a profile publishes, and what a run can
claim](../explanation/what-a-profile-publishes.md) explains what a run with no profile, grade P0,
does and does not claim.

## 4. Carry it on

```console
$ fluxsim clone step library --ticks 3
clone sha256:...
tick 8, head sha256:...
stopped after 3 ticks: the --ticks count; rows: membership_change=45
resumed from the checkpoint of tick 5, 0 ticks regenerated
```

Three more days, and the head moved, because the head covers every tick. The clone started
again from its checkpoint at tick 5, so it did not have to rebuild the first five ticks.

## 5. Check its record

`clone verify` reads the clone without writing to it. It digests every stored file again,
rebuilds the head, and builds the whole world again from the bundle and the recorded run,
so that each tick's stored bytes must equal what the bundle gives.

```console
$ fluxsim clone verify library
clone sha256:...
through tick 8 of P1D, head sha256:...
...
record: pass, 8 ticks equal to the bundle's
order: pass through tick 8
window 1 (ticks 1-7): pass
...
window 2 (ticks 8-8, partial): pass
...
privacy receipt: the run pins no profile: its numbers come from no records
entries: no entries
not yet checked: ...
badge: declared numbers only (the bundle pins no profile: its numbers come from no records)
the clone holds
```

It also checks that the rows of a tick are in record order, and that the engine's checks on
the histories the bundle declares hold in each window of seven days. It checks the privacy
receipt through the run the clone cites: the run's digest file must be the clone's genesis, its
plan the one that file names, and the receipt the plan names the one beside it. The library
pins no profile, so it has no receipt, and the badge says so: `declared numbers only`. A clone
reads `verified` only when a full check passes and the receipt it rests on holds; a run that
pins a profile and records no receipt never does.

Each window also gets statistical lines: the changes and ends the clone made are scored against the
law the bundle declares, and a CUSUM over the windows fails the check when they drift from it. A
window with too little in it to test says so, never passes, and leaves its counts to the next
one. The report ends with a list of what it did not check.

## Read next

- [Prove, fork and replay a living clone](./prove-and-fork-a-living-clone.md): show that one
  day is part of the head, branch a clone off at a tick, and rebuild its record from the bundle and the recorded run.
- [Time: lifetimes, versions, rates and clones](../explanation/time-in-a-run.md): how the
  clock works, what a clone does by itself and what it does not do.
- [`fluxsim clone`](../reference/cli/clone.md): the other commands, such as `pause`, `speed`
  and `stop` for a running clone.
