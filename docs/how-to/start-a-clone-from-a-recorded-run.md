---
title: "Start a clone from a recorded run and steer it"
description: "Start a living clone from a run you already made, open one parameter for change, give the clone an entry that changes it, and check that the record still holds."
---

# Start a clone from a recorded run and steer it

Use this page when you already have a recorded run of a bundle and want a [living clone](../reference/glossary.md#living-clone) of it, and when you want to change how the clone behaves from its next tick on. `fluxsim clone up` makes the run and starts the clone in one step. `fluxsim clone start` starts a clone from a run that already exists, so you can start as many clones as you like from one run, each with its own tick size. [A living clone, tick by tick](../tutorial/a-living-clone.md) teaches the first steps.

## 1. Get a bundle that can continue

A bundle can only be cloned if its Simulation has a `continuation` block. The built-in demo world has one. Writing it is a side effect of the quickest start, and `cp` keeps a copy to change:

```console
$ fluxsim clone up --clone-dir first --ticks 1
genesis run ...
clone ...
tick 1, head ...
stopped after 1 tick: the --ticks count; rows: membership_change=...
$ cp -R .flux/demo-world library
```

## 2. Open one parameter for entries

A running clone changes only through an **entry**, and an entry can change only what the Simulation opens. The `clone` block of the Simulation lists the parameters that may change and how far. This script adds one: the rate at which memberships end, which an entry may scale by 0.5 to 3, one plan at a time.

```console
$ python3 - <<'EOF'
from pathlib import Path
path = Path("library/simulation.flux.yml")
text = path.read_text()
text = text.replace("fluxVersion: 0.5.0", "fluxVersion: 0.6.1", 1)
block = """  clone:
    streams: [membership_change]
    open:
      membership_version.end.hazardPerYear:
        times: ['0.5', '3']
        by: [plan]
"""
anchor = "  personaRefs:\n  - persona-library\n"
assert anchor in text
path.write_text(text.replace(anchor, anchor + block, 1))
EOF
$ fluxsim validate library
library: valid -- 3 FLUX document(s), 1 FLUID contract(s), 1 Simulation(s)
```

`streams` names the table the clone writes. In `open`, a key is a table, a dot and the name of a parameter. `times` is the range of the multiplier, and `by` names the columns whose levels make the groups an entry can address.

## 3. Record a run and start a clone from it

Make the run of the changed bundle in a state directory of its own, then start the clone. `--ticks 3` stops it after three ticks, and `--tick PT6H` would make each tick six hours long:

```console
$ fluxsim run library --state-dir state | tail -n 1
run ... complete
$ RUN=$(ls state/runs)
$ fluxsim clone start library --run-id $RUN --state-dir state --clone-dir steered --ticks 3
clone sha256:...
tick 3, head sha256:...
stopped after 3 ticks: the --ticks count; rows: membership_change=...
```

The clone directory must be missing or empty. Starting a second clone in `steered` is refused, and the refusal says so:

```console
$ fluxsim clone start library --run-id $RUN --state-dir state --clone-dir steered --ticks 3   # exit 1
FLX-3408: a clone directory cannot be used -- steered is not empty; a clone starts in a new directory
...
```

## 4. Give the clone an entry

An entry is a small JSON file with three fields. `parameter` is the key you opened. `group` names a level of each column in `by`. `value` is the multiplier in thousandths, so 1500 means 1.5 times the bundle's rate. This entry makes memberships on the basic plan end at 1.5 times the bundle's rate:

```console
$ echo '{"parameter": "membership_version.end.hazardPerYear", "group": {"plan": "basic"}, "value": 1500}' > entry.json
$ fluxsim clone entry add steered entry.json
entry 1 accepted: membership_version.end.hazardPerYear takes effect from tick 4
```

The entry takes effect from the first tick the clone has not generated yet, so ticks 1 to 3 stay as they were. The kernel sets the author, the number of the entry and that tick itself, so nobody can backdate an entry. The clone must be one that no process runs: `entry add` refuses a clone that is running or paused.

## 5. See what the kernel refuses

The kernel checks every entry against the bounds you opened. A multiplier of 9 is outside 0.5 to 3:

```console
$ echo '{"parameter": "membership_version.end.hazardPerYear", "group": {"plan": "basic"}, "value": 9000}' > too-much.json
$ fluxsim clone entry add steered too-much.json   # exit 1
clone: refused: 9000 thousandths is outside the range open for membership_version.end.hazardPerYear: 500 to 3000
```

A parameter that the Simulation did not open is refused in the same way, and so is a group that names a column outside `by`:

```console
$ echo '{"parameter": "membership_version.dwell.rate", "group": {"plan": "basic"}, "value": 1500}' > other.json
$ fluxsim clone entry add steered other.json   # exit 1
clone: refused: 'membership_version.dwell.rate' is not open: the Simulation's spec.clone.open names ['membership_version.end.hazardPerYear']
```

A multiplier on `dwell.rate` is also refused when it is too fast for the clone: one entity takes at most 4,096 steps in a tick, and those that waited behind a late event count too. The refusal names the largest value it can take. Where a dwell is so short that an entity which stays in it could pass that cap, two more entries are refused: a value below 1000 on `end.hazardPerYear`, and any new row of `transitions` but the bundle's own, for a column that the dwell or the hazard depends on.

A refused entry writes nothing, so the clone is as it was.

## 6. Carry on and check the record

```console
$ fluxsim clone resume steered --ticks 3
clone sha256:...
tick 6, head sha256:...
stopped after 3 ticks: the --ticks count; rows: membership_change=...
resumed from the checkpoint of tick 3, 0 ticks regenerated
$ fluxsim clone verify steered | grep -E '^(entries|the clone holds)'
entries: pass: 1 entry, 1 in force by tick 6
the clone holds
```

`verify` regenerates the clone from the bundle and the entries log, and it fails if an entry that a tick has taken was deleted, changed or reordered. An entry is also bound into the leaf of the tick it takes effect at, so from tick 4 on the head is not the head of a clone with no entry.

## 7. Let new entities come

The entities of a clone are those of the recorded run, so its population can only shrink. To let new ones come, add `arrivals` to the history's entry in the `continuation` block, make the run again and start a clone from it:

```yaml
continuation:
  histories:
    - emit: membership_version
      arrivals:
        perDay: '12.5'
        dayOfWeek: ['1', '1', '1', '1', '1', '0.4', '0']
```

`perDay` is the number of new entities a day. `dayOfWeek` is optional, Monday first, and multiplies it: here Saturday has 5 a day and Sunday has none. `month` and `hourOfWeek` work the same way. Each new entity starts with a `c` row and then changes and ends like the others.

The entity's key must have room for more values, so it is a text or uuid identifier, or a whole number with no declared range. The library of this page declares a range for `member_id`, so `fluxsim plan` refuses `arrivals` there and says why. `plan` also prints the rate and how long the key has room for.

## Read next

- [Time: lifetimes, versions, rates and clones](../explanation/time-in-a-run.md): how a clone's clock and its law work.
- [Run a clone in the background and control it](./run-a-clone-in-the-background.md): pause it, change its pace and stop it while it runs.
- [`fluxsim clone`](../reference/cli/clone.md): every option of `start`, `entry add` and the other commands.
