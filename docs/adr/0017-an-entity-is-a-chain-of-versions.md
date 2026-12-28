---
title: "ADR 0017: an entity is a chain of versions"
---

# ADR 0017: an entity is a chain of versions: two counted layouts, chained validity before a fixed horizon, tracked columns and their transitions, `previous`, as-of links, and a window that grows without rewriting

## Status

Accepted 2026-11-22. It nests the counted layout of [ADR 0016](./0016-children-per-parent-are-counted.md)
and changes nothing in it, extends the parent reads of [ADR 0022](./0022-rows-read-their-linked-rows.md) to
versions, draws a first start and a version's length from a histogram as EXPR-SPEC-2 section 6 draws a value, and
keeps [ADR 0018](./0018-module-facts-live-in-the-flux-bundle.md)'s rule that module facts
live in the FLUX bundle. Its projections (a snapshot, change events, periodic rows) are
[ADR 0027](./0027-a-history-projects-snapshots-events-and-periods.md). Everything below generates under kernel
`0.2.0` only.
**Amended 2026-11-23:** profile format `1-3-0` and request format `1-1-0` shipped in 0.10.0.

**Amended 2026-11-29:** a cloned emit's date ranges may pass `timeBounds.end` (see the last amendment).

## Context

FLUID 0.7.7 declares a type II slowly changing dimension field for field as dbt does: two time dimensions carry
`typeParams.validityParams`, one with `isStart` and one with `isEnd`, and one `natural` entity names the key whose
versions the window separates. The engine reads that declaration (`flux_engine/seam/keys.py`, the `versioned`
expose and its instant keys) and generates nothing from it:

- **One version per key.** A versioned expose is laid out as any expose: each row is drawn on its own, so a
  natural key's rows are not a chain. Two rows of one entity can overlap, an entity can have no current row or
  several, and its start and end come from their own statistics.
- **`previous` is not generated.** EXPR-SPEC-2 section 3 defines `previous.<column>` on an expose whose entity
  has versions: the version whose validity starts latest before this one. A FLUX-side rule that reads it is
  `FLX-6210`.
- **No as-of read.** A path through a relationship whose target declares a validity window is `FLX-6106`
  (EXPR-SPEC-2 section 3), so an invoice cannot read the plan its customer held on the invoice's date.
- **Nothing ties versions to their statistics.** A profile can say how many versions an entity has, how long a
  version lasts and how the tracked columns move from one version to the next; none of it reaches generation.
- **A window that grows rewrites the past.** A date with no declared range is drawn uniformly inside
  `spec.timeBounds` (SEAM-FIDELITY-SPEC section 1), so moving the window's end moves every such date. A history
  laid out to fit the window would be laid out again by every extension, and a dataset grown period by period
  needs its earlier rows to keep their bytes.

Borrow-before-build search, 2026-11-22. The codebase came first: ADR 0016's counted layout already gives exact
counts from a shape, a minimum, eligible parents, expected counts by a rank coupling and consecutive siblings;
`flux_engine.seam.keys` and `flux_engine.expr2` already resolve a versioned expose and `previous`; EXPR-SPEC-2
section 6 already draws a value from a histogram inside an interval. Searches: "dbt snapshot dbt_valid_from dbt_valid_to dbt_valid_to_current
hard_deletes new_record dbt_is_deleted", "dbt-utils mutually_exclusive_ranges zero_length_range_allowed gaps
not_allowed lower_bound_column", "synthetic data generator slowly changing dimension type 2 history versions
valid_from valid_to open source python". Fetched dbt's snapshot, `hard_deletes` and `dbt_valid_to_current`
pages, and dbt-utils' README and `macros/generic_tests/mutually_exclusive_ranges.sql` at the tag `1.4.1`.
Versions and licences were read from PyPI and GitHub on that day.

| Name | What it does here | Licence | Taken |
|---|---|---|---|
| `flux_engine.generator.counts` (this repository) | `counted_layout`: counts from a shape, a minimum, eligible parents, expected counts by a rank coupling; `CountedLayout.parent_of`, `parents_of`, `children_of` over consecutive siblings | Apache-2.0 | reused twice, one layout inside the other: entities per parent, versions per entity |
| `flux_engine.core.lrm`, `flux_engine.core.permute` (this repository) | the Largest Remainder Method on exact integers; `permute/2` | Apache-2.0 | reused: which entities end, which change moves which column, a chain compressed to its horizon |
| `flux_engine.seam.keys`, `flux_engine.expr2` (this repository) | a versioned expose's natural entity and validity dimensions; `previous` resolved and evaluated | Apache-2.0 | reused: the history reads its window from the contract, and `previous` generates |
| EXPR-SPEC-2 section 6 (this repository) | a value drawn from a histogram, inside an interval, with one `uniform53` at a column's unit | Apache-2.0 | reused: a first start and a version's length |
| FLUID 0.7.7 `validityParams` and the `natural` entity | dbt's validity params field for field: a model with a window has exactly two such dimensions and one natural entity | Apache-2.0 | the declaration a history reads, never repeated in the bundle |
| dbt-core 1.12.7 snapshots (docs for 1.9 and later; 2.0.0rc9 is a pre-release) | `dbt_valid_from`, and `dbt_valid_to` NULL on the current row or `dbt_valid_to_current`'s sentinel such as `9999-12-31`; each run closes the old row at the new row's start; `hard_deletes`: `ignore`, `invalidate` (the last row is closed), `new_record` (a row with `dbt_is_deleted` true) | Apache-2.0 | the semantics of the chain (`nextStart`), the open end (`openEnd`) and the two end modes: `closeLast` is `invalidate`, `finalVersion` is `new_record` |
| dbt-utils 1.4.1 (2026-06-28), `mutually_exclusive_ranges` | per `partition_by`, ordered by lower then upper bound: lower below upper unless `zero_length_range_allowed`; under `gaps: not_allowed` each upper bound equals the next lower bound; the last record passes | Apache-2.0 | the definition of `no_gaps_no_overlap`: `gaps: not_allowed`, zero length refused, per entity |
| PostgreSQL 18 temporal foreign keys (ADR 0024's receipt, same day) | the referenced history covers the referencing row's time | PostgreSQL Licence | the semantics of an as-of read |
| Databricks AUTO CDC, SCD type 2 (docs) | `__START_AT` and `__END_AT`, NULL on the active row | proprietary documentation | confirms the open end; pattern only |
| dbldatagen 0.4.0.post1 (the Databricks notebook "tws scd2 python") | rows for an SCD type 2 pipeline; the pipeline, not the generator, makes the versions | Databricks License | none |

No tool found lays an entity's versions out from a declared number of versions per entity, keeps every version
before a horizon without reading the window's end, or makes a dated row read the version valid on its date. No
new dependency is needed.

## Decision

### 1. Kernel 0.2.0 only, and only where a bundle asks

The namespace gains two keys the engine did not read before: `history` and `asOf`. A bundle that declares
neither generates, plans and digests exactly as before under both kernels: a versioned expose is laid out a row
at a time as today, `previous` stays `FLX-6210` to generate, and a path into a validity window stays `FLX-6106`.
Under kernel `0.1.0` each key is refused with `FLX-3105`, naming the kernel. A `history` entry changes its
emit's rows, so it is bound into that emit's entry for `H`. An `asOf` entry changes its reading emit's rows, so it
is bound into the reader's entry for `H`. The reader's plan document carries the history's plan as ADR 0022
section 3 carries every plan a path reaches; a plan document holds the window, so it enters `planDigest` and
never an entry for `H`, whose every member the seed tree's root folds in. `G` leaves both keys out, as it leaves
out `links`.

### 2. The `history` entry

The namespace key `history` lists one entry per versioned emit:

```yaml
history:
  - emit: subscription_version
    entities: 1000
    parent: { relationship: customer, minChildren: 1, children: { levels: ["1", "2", "3"], levelWeights: ["0.70", "0.20", "0.10"] } }
    versions: { bins: ["1", "2", "4", "9"], binWeights: ["0.45", "0.35", "0.20"] }
    start: { bins: ["2023-01-01", "2024-01-01", "2025-07-01"], binWeights: ["0.55", "0.45"] }
    length: { bins: ["30", "90", "365", "1096"], binWeights: ["0.30", "0.45", "0.25"], closed: lower }
    until: "2025-12-31"
    chain: nextStart
    activation: started_on
    tracked:
      - column: plan
        transitions: { basic: { pro: "0.8", team: "0.2" }, pro: { basic: "0.5", team: "0.5" }, team: { pro: "1" } }
    end: { mode: finalVersion, share: "0.12", column: status, value: cancelled }
```

- `emit` names an emitted expose whose contract declares a validity window: one natural entity and two time
  dimensions with `validityParams`, `isStart` and `isEnd`, both DATE or both TIMESTAMP. The entity, the start and
  the end are read from the contract and never repeated in the bundle.
- `entities`, a whole number above zero: the number of entities, scaled by `--scale` as `rows` is. The emit's
  `rows` is its number of versions.
- `parent`, optional: the relationship of the emit whose parent holds each entity, with three of the keys a
  `counts` entry reads (ADR 0016 section 1): `minChildren`, `parentWhen` and `children`, read as there, over
  entities instead of rows.
- `versions`, optional: the shape of the number of versions per entity, `levels` with `levelWeights` or `bins`
  with `binWeights` over whole counts of at least 1, in ADR 0016's spelling of `children`. Without it the
  versions are spread over the entities as evenly as whole counts allow (section 3).
- `start`, optional: the histogram of an entity's first start, `bins` and `binWeights` over values of the start
  column's type, with its edges inside `[timeBounds.start, until]`. The first start is drawn from its part inside
  section 4's interval `J`, and without it uniformly over `J`.
- `length`: a version's length, a histogram whose edges are whole days of at least one, written as EXPR-SPEC-2
  section 6 writes a `distribution` (`bins`, `binWeights`, `closed`). A length is drawn at the chain's unit
  (section 4), so a TIMESTAMP chain's lengths are whole milliseconds inside its day bins. No other spelling is
  read: an `open` weight, a `mean`, or a family's `given`, `states` and `otherwise` are `FLX-3105`.
- `until`, required: the history's horizon, a value of the start column's type. Every version starts before it,
  every closed version ends before it, and the last version of an entity that has not ended is open at it.
  It is the instant the history is laid out to, fixed in the bundle, so that the window can grow past it
  (section 10).
- `chain`: `nextStart`, the default, or `dayBefore` (section 4).
- `openEnd`, optional: the text written in the end column of an open version, read as the column's type, such
  as `"9999-12-31"`. Without it an open end is NULL.
- `activation`, optional: a column of the start's type that holds the entity's first start on every version.
- `tracked`: the columns that change between versions, each `{column, initial, transitions}`, and `reasons`, the
  share of changes each tracked column makes, `levels` naming tracked columns with `levelWeights`, required when
  more than one column is tracked (section 6).
- `end`, optional: how an entity's history ends, `{mode, share, column, value}` (section 5).

No other key is read; an unknown key is `FLX-3105`. Refused at plan time with `FLX-3403`: an emit without a
validity window, or with a start and end of different types; a second entry for one emit; a `parent` that is not
a to-one relationship of the emit, that a `counts` entry also names, or that a `links` entry gives a `when` or a
`weight` (ADR 0016 section 1 gives the reasons); a `versions` class below 1; an `until` outside the window
(section 11); a `start` bin outside `[timeBounds.start, until]`; a `length` bin edge below one day;
`dayBefore` on TIMESTAMP columns; an empty first-start interval `J` (section 4); a primary key other than one
column, or than the natural entity's columns and the start (section 3); a natural entity whose column is also a
foreign key of the emit, whose key would come from its parent rather than from the entities' layout; an `openEnd` on a nullable end column that is not the column's type, or
no `openEnd` on an end column the contract requires; an `activation`, tracked or end column that is a key, a
validity column or a column a rule sets; and every refusal of sections 5, 6 and 8. Every refusal reads declared
values, the scale and the layout's counts, which follow from declared values alone, never a drawn row. A
`lifetimes` or `within`
entry (ADR 0024) on the start, the end or the activation column of a history's emit is two sources for one
value, `FLX-6203`, except the `within` entry that says `parent.lifetime: true` (amendment of 2026-11-26).

### 3. Entities per parent and versions per entity: two counted layouts, nested

The history lays its emit's rows out with the counted layout twice, one inside the other. It calls
`flux_engine.generator.counts.counted_layout` as it stands and changes nothing in it (KERNEL-SPEC-2 section 8.1):

1. **Entities per parent.** With a `parent`, the entities are the children and the parent's rows the parents:
   `A = counted_layout(K_A, P, E, shape, minimum, eligible, expected)`. `K_A` is the key, by KERNEL-SPEC-2
   section 2, of the path `("sim", sim_id, "gen", exposeId, "entities", relationship)`; `P` is the parent's
   rows and `E` the scaled `entities`; the shape, the minimum and the eligible parents are the `parent` entry's,
   read as a `counts` entry's. An expected-count hook that returns a member for the relationship (ADR 0016
   section 3) gives `expected` as it would for a `counts` entry. Without a `parent`, entity `e` has no parent and
   the entities' order is their index.
2. **Versions per entity.** The versions are the children and the entities the parents:
   `V = counted_layout(K_V, E, N, versions, 1, None, expected)`. `K_V` is the key of
   `("sim", sim_id, "gen", exposeId, "versions")`; `N` is the emit's scaled rows; the minimum is `1`, since an
   entity without a version is not in the table. With a shape, `expected` is each entity's room, `until` less
   its first start (section 4), as an exact whole number of the chain's units: ADR 0016 section 3's expected
   counts, so the slot values go to the entities in the order of their room, the entity with the most room
   taking the most versions (the rank coupling). Without a shape, `expected` is none, so every entity counts
   alike and takes `floor(N / E)` or `ceil(N / E)` versions. The room reads drawn first starts and `until`,
   never the window.

Version row `i` is version `j = i - V.offsets[e]` of entity `e = V.parent_of(i)`, and entity `e` is a child of
parent row `A.parent_of(e)`. An entity's versions are consecutive rows and so are a parent's entities, so a
parent's versions are one run of rows too, in parent order, then entity order, then version order. That is what
`previous`, the as-of read and ADR 0027's projections read without a pass over the table. More entities than
versions is ADR 0016's `S < 0` refusal (`FLX-3403`), raised at plan time and naming `--scale` under a scale.

**The counts are known at plan time.** Which entity takes which count follows the room, but the counts
themselves, as a multiset, follow from `N`, `E` and the shape alone, so `c`, the largest count an entity takes,
is worked out at plan time from declared values; section 4 reads it. **Scale.** `--scale` keeps at least one entity, one row and one parent
row, so every history has an entity; more entities than versions is the refusal above.

- **The entity's key.** The natural entity's columns are laid out over the entities as KERNEL-SPEC section 8.2
  lays a key out over rows, the entity index standing for the row index, and every version copies its entity's.
  So the check that a key's declared range holds its rows counts the entities, `E`, for a history's emit.
- **The parent's key.** The `parent` relationship's foreign key copies parent row `A.parent_of(e)` whole on
  every version of `e`, as a counted pick does, and its column draws nothing.
- **The version's key.** The primary entity, the key of one version, is either one column, laid out over the
  rows as today and unique per version, or the natural entity's columns and the start: the natural columns from
  the entity's key, the start from the chain, unique because starts increase along a chain. Any other primary
  key is `FLX-3403` in this version.

### 4. The validity chain

An entity's versions are a chain drawn on its own streams, and nothing in it reads `spec.timeBounds.end`. The
chain's unit is a whole day for DATE columns and a millisecond for TIMESTAMP columns.

1. **The first start** `a` is drawn at position 0 of `("sim", sim_id, "gen", exposeId, "history", entity)`,
   at the chain's unit, inside `J = [timeBounds.start, until - c')`, where `c'` is `c` (section 3), plus one
   under `closeLast`, in units: from the part of `start` inside `J` with one `uniform53`, as EXPR-SPEC-2
   section 6 draws a value inside an interval, or uniformly over `J` with one `bounded` at the same position
   when `start` is absent or no bin meets `J`. Which of the two a row takes depends on `J` and the bins, never
   on a draw. So every entity has at least `c' + 1` units of room. An empty `J` is `FLX-3403` at plan time.
2. **Lengths.** Version `j`'s length `d_j` is drawn with one `uniform53` at position 0 of
   `("sim", sim_id, "gen", exposeId, "change", entity, j)`, as EXPR-SPEC-2 section 6 draws a value from
   `length`, in whole units of at least one. Every version draws its length, the last included; the length of an open version is
   left unread, so no position depends on the count.
3. **Starts.** `s_0 = a` and `s_(j+1) = s_j + d_j`.
4. **The fit.** Every start and every closed end lies before `until`. Let `k` be the entity's closed versions
   and `D` the sum of their lengths. When `D > room - 1`, the closed lengths are compressed: each keeps one unit,
   and the other `room - 1 - k` units are allotted over them in proportion to `d_j - 1` by the Largest
   Remainder Method on exact integers, ties to the lower version. Since `k` is at most `c'` and the room at
   least `c' + 1` (item 1), every chain fits, so no drawn row is ever refused. The compression reads `until`
   and drawn values only, and draws nothing. Since the rank coupling gives the
   most versions to the most room, a chain is compressed only where its drawn lengths overrun its horizon.
5. **Ends.** Under `nextStart` version `j` ends at `s_(j+1)`: a half-open interval, as dbt snapshots and
   PostgreSQL ranges write it. Under `dayBefore` it ends the day before `s_(j+1)`: a closed interval, for DATE
   columns only, in which a one-day version, or a compressed one, starts and ends on the same day. The last version of an entity that has not ended is open: its end is NULL, or `openEnd`. So
   each entity has one open end, at `until` and so inside the window.

**A length is a histogram in this record.** Positions 1 to 255 of the `change` path stay reserved, so that a
later record can draw a length another way there, given the version's state, without moving any position
(section "What would change this decision").

### 5. End modes and activation

**Activation.** The `activation` column holds `s_0`, the entity's first start, on every version.

**How a history ends.** With an `end`, a share of the entities have ended by `until`:

- `share`, a decimal from 0 to 1: the ended entities are `n = LRM(E', [share, 1 - share])[0]` of the `E'`
  eligible entities, keyed `"0"` and `"1"`, and the entity of eligible rank `r` ends when
  `permute/2(K_end, E', r) < n`, where `K_end` is the key of `("sim", sim_id, "gen", exposeId, "ended")`. So the
  share is exact up to the largest remainder, and which entities end is the permutation's, not a draw's.
- `column` and `value`, optional: an ended entity's last version is its ending version and takes `value` in
  `column`, a categorical column of the emit, tracked or not. Its change is forced, not drawn, and is no
  change reason (section 6). `value` may appear nowhere else: a tracked `column` whose `initial` or whose
  transitions give `value` a weight above zero, or a carried one whose statistics do, is `FLX-3403`. So the ended
  status sits on the last version only.
- `mode: closeLast`, dbt's `invalidate`: an ended entity's last version is closed, with its own drawn length
  inside the fit, at `s_last + d_last` under `nextStart` and at the day before, `s_last + d_last - 1` day, under
  `dayBefore`. It has no open version. Every entity is eligible, or with a `column` every
  entity with at least two versions.
- `mode: finalVersion`, dbt's `new_record`: an ended entity's last version is a final version that carries
  `value` and stays open, so every entity keeps one open version. It needs a `column` (`FLX-3403` without one),
  and the eligible entities are those with at least two versions.

`E'` comes from the layout, so the count is known at plan time. With no eligible entity, as when a small `--scale`
leaves every entity one version, none ends.

### 6. Tracked columns, change reasons and carried columns

- **Tracked columns.** Each entry names a categorical column of the emit (it declares `levels` and has no
  `nullFraction`, else `FLX-3403`). Version 0 takes its `initial` value, `levels` with `levelWeights`, or by
  default the column's own levels and weights. `transitions` maps each level to the weights of the levels it
  moves to, never itself. Every level a chain can reach needs a row whose weights total above zero, else
  `FLX-3403`.
- **One reason per change.** Each later version changes exactly one tracked column, its change reason, so a
  version always differs from its previous one. The ordinary changes, every version after an entity's first
  except an ending version, are numbered `t` in row order, `T` of them. With one tracked column it is the reason
  of every change. Otherwise `reasons` gives the classes, `LRM(T, weights)` changes per class keyed as ADR 0016
  section 6 keys them, and change `t` takes the class of slot `permute/2(K_reason, T, t)` laid out class by
  class, `K_reason` the key of `("sim", sim_id, "gen", exposeId, "reason")`. So each tracked column makes its
  share of the changes exactly, and the count per reason is known at plan time without a draw.
- **The new value.** The reason's column moves from its value on the previous version to a level drawn from
  that level's row of `transitions`, one `categorical` at position `256 + c` of the version's `change` path,
  `c` the column's place in `tracked`. Version 0 draws each tracked column's initial value at its own
  `256 + c`. The other tracked columns carry their previous value.
- **Carried columns.** Every other column of the emit that the history does not set (not the entity's key, the
  version's key, the parent's key, a validity column, the activation, a tracked column or the end column) and
  that no rule sets takes, on every version, the value its own cell draws on the entity's first version row.
  The later rows' cells are never drawn. A foreign key other than the parent's is picked on the first version
  row and carried too. So a primary or `unique` column that is a foreign key as well is `FLX-3403`, where an entity
  can have more than one version: its versions would share the key. A recorded plan runs as it was made. A carried
  column drawn `given` a tracked column is `FLX-3403`, since its value would have
  to change with a column that changes.
- **No exact allocation.** A column of a history's emit under `allocation: exact` is `FLX-3403`, since its values
  follow the entity, not the row.
- **Rules** run on each version row after these values, as ADR 0022 orders them, so a contract `derive` over a
  tracked column, such as a price from the plan, follows the version.

### 7. `previous`

On a history's emit, a FLUX-side rule that reads `previous.<column>` or `previous.<relationship>.<column>`
(EXPR-SPEC-2 section 3) generates. The previous version of row `i` is row `i - 1` when `i` is not its entity's
first row; on the first version every `previous` path is NULL. The rule reads the previous row's final value, its
own rules included, and an entity's rows are made in order, so a chain of `previous` reads holds version by
version. A versioned emit with no `history` entry keeps the refusal, and an unversioned expose keeps `FLX-6106`.
A rule that reads both `previous` and a window over siblings is `FLX-6210` in this version, since each would
wait on the other.
`fluxsim verify` evaluates such a rule on the output by the same definition, the previous version being the
entity's row whose start is latest before this one's.

### 8. As-of links

The namespace key `asOf` lists `{emit, relationship, date}` entries. `relationship` is a to-one relationship of
`emit` whose target is a history's emit and whose `toColumns` are that history's natural entity; `date` is a DATE
or TIMESTAMP column of `emit`. Anything else is `FLX-3403`.

- **The read.** A path through `relationship` reads the version of the linked entity valid on the row's `date`:
  the one whose start is not after the date and whose end is open or, under `nextStart`, after it, or, under
  `dayBefore`, not before it. Between a DATE and a TIMESTAMP, a DATE is the instant of its midnight UTC, with
  one exception: under `dayBefore` a DATE end covers its whole day, up to the next midnight UTC. So under
  `nextStart` a TIMESTAMP on the day a version starts belongs to that version only, and a DATE `date` read
  against a TIMESTAMP history reads the version valid at that date's midnight UTC. The version is found by
  bisection over the entity's starts, which its chain gives without reading the table.
- **No version.** A row dated before its entity's first start, or after an ended entity's closed end, reads NULL
  through every path of the link, as a link that reaches no row does. `fluxsim verify` reports how many rows
  read no version on an `asOf:<relationship>.<date>` line, measured and not scored, since the date is the row's
  own and this record does not move it.
- **A required column.** A column the reader's contract does not leave nullable, set by a rule that reads
  through the link, is `FLX-3403` at plan time, since a row that finds no version would write NULL there;
  unless the history has no `end` and the declared range of `date` starts at or after `until`, so that every
  row finds a version.
- **By the version's own key.** A relationship whose `toColumns` hold the primary key of the history's emit, or another
  column laid out as a key over its rows, or the natural entity with the validity start, names one version. A column that
  versions share does not, though the contract calls it `unique`: the natural entity's, a carried foreign key, a validity
  column. A path through it may read any column of that version, and it takes
  no entry: an `asOf` entry is for the entity's key.
- **Without an entry**, a path by the entity's key into a history's emit may read the entity's carried columns, its key and its
  activation, which are the same on every version. A tracked column, a validity column or a column a rule sets
  stays `FLX-6106`, and the message names `asOf`, also for a `check` that sets no column: the run draws nothing from
  it, but `verify` counts it on the written rows and holds the run to its band. So is a `within` entry whose lifetime can differ between the
  versions of an entity, and a path that goes on through a foreign key of the history that can (a tracked one, or
  one a `links` condition decides): the run reads the version the key picked, which the written rows do not say, so
  no reader of them can check it. Accepted without an entry are a lifetime or a key that every version holds, a
  `derive` over such columns and a `COALESCE(previous.<column>, ...)` on the column itself included, when no other argument reads `previous` and they
  read such columns or one of them is a column the contract requires, so that the first version's value is kept (a
  dependency on a derived column only where the contract requires that column, since a NULL there is not covered), a link to a key that no two versions share, and a history of one version for
  each entity. A recorded plan runs as it was made.
- **The pick** is unchanged: a child picks a row of the history's emit as any child does, so an entity is picked
  in proportion to its versions, and its foreign key copies the entity's key. Which version a path reads is the
  date's, not the pick's. A `distinct` or `one_to_one` relationship into a history's emit, and a `counts` entry
  on one, are `FLX-3403` in this version.
- **Order.** `date` is ordered before every rule that reads through the link. A `date` set by a rule that reads
  through the same link is a cycle, `FLX-6208`.

`fluxsim verify` checks a rule that reads through the link with the same as-of join on the run's rows, wherever on the
rule's path the link lies, a `within` date over the link too ([ADR
0024](./0024-dates-follow-their-parent-rows-lifetime.md) section 8), and a property grouped by a column behind it that
differs between the versions of an entity.

### 9. Paths, positions and vectors

| path | kind | holds |
|---|---|---|
| `("sim", sim_id, "gen", exposeId, "entities", relationship)` | layout key | entities per parent (section 3) |
| `("sim", sim_id, "gen", exposeId, "versions")` | layout key | versions per entity (section 3) |
| `("sim", sim_id, "gen", exposeId, "history", entity)` | stream, one ordinal | position 0: the first start |
| `("sim", sim_id, "gen", exposeId, "change", entity, version)` | stream, two ordinals | positions 0 to 255: the length, 0 for one `uniform53`, 1 to 255 reserved; `256 + c`: tracked column `c`'s value |
| `("sim", sim_id, "gen", exposeId, "ended")` | permutation key | which entities end (section 5) |
| `("sim", sim_id, "gen", exposeId, "reason")` | permutation key | which change moves which tracked column (section 6) |

KERNEL-SPEC-2 section 2 gains two ordinal parts, the entity index and the version index, so the `history` path's
counter is `(entity, 0, draw, attempt)` and the `change` path's `(entity, version, draw, attempt)`. A layout or
permutation key is the full 32-byte key of its path, which has no ordinal, as ADR 0016's `count` key is.

**Additive** under KERNEL-SPEC-2 section 12. Each shape has, at the place after `exposeId`, a literal that no
other shape has there (`entities`, `versions`, `history`, `change`, `ended` and `reason`, beside the existing
`row`, `key`, `pair`, `count` and `allocate`), so every address is new. The paths are read only for a bundle that
declares `history`. Nothing that exists moves: the first version's cells draw on the generator cell path as they
always did, the other versions' cells are never drawn, which moves no draw since every cell has its own counter,
and the parent's foreign key draws nothing on its own stream, as on ADR 0016's layout. The vector file
`tests/vectors/kernel2-history-vectors.json` pins each new path's key, counters and blocks, and the layouts,
chains, fits, ended entities and reasons of chosen entries. The layout and permutation keys stay out of the
seed-path ledger, as ADR 0016's do.

### 10. A window that grows appends and never rewrites

Extending `spec.timeBounds.end` keeps every row a history made before, byte for byte, because no draw and no
value of a history reads the window's end:

- the layouts read the scaled `entities` and `rows`, the parent's rows and the drawn first starts;
- no plan document, which holds the window, enters an entry for `H`, and the seed tree's root folds in every
  `H`, so the root and every stream are the same under both windows;
- every draw is addressed by an entity and a version, never by the window, and a history's emit keeps its row
  indices since its layout does not move;
- the fit, the chain and the open end read `until`, which the bundle fixes, and `until` lies inside the window
  (section 11), so a longer window still holds every version;
- a DATE or TIMESTAMP column of a history's emit that declares no range would be drawn inside the window and
  move with it, so it is refused (section 11).

So a history's emit, and every column a rule computes from it, is the same after an extension. What grows is
what ADR 0027 lays out by period: the periods after the old end, appended. Growing the history itself, with
changes after `until`, means moving `until`, which lays the chains out again; section "What would change this
decision" says how that could append too.

Two tests hold this. One runs a bundle under two windows with the same `until` and compares the history's emit
byte for byte, and its digests; the bundle declares a history with no `versions` shape and one with a shape,
the default `start`, an entity whose chain is compressed, a DATE and a TIMESTAMP chain, both end modes, an
`asOf` reader and a projected emit. The other works a history out with a `timeBounds` whose end raises when it
is read.

### 11. Dates outside the window

`fluxsim validate` reports a DATE or TIMESTAMP range or bin outside `timeBounds` as a warning today. On a
history's emit and on every emit ADR 0027 projects from it, the warning becomes a refusal, `FLX-3403`, and two
more refusals join it:

- the history's own dates: `until` after `timeBounds.end` or not after `timeBounds.start`, a `start` bin edge
  outside `[timeBounds.start, until]`;
- a DATE or TIMESTAMP column of these emits that declares no range and would be drawn inside the window, since
  its rows would change when the window does.

`openEnd` is the one date allowed outside the window, since it marks an open end rather than an instant. Every
other emit keeps the warning, so no bundle written before this record is refused.

### 12. Profile format 1-3-0 and request format 1-1-0

Both were unreleased when this record was written and shipped in 0.10.0. They gain optional members rather than new versions:

- **Profile, `tables.<id>.history`**, for a table with a validity window: `versionsPerEntity`, a
  `marginalHistogram/1` of the entities by their number of versions; `firstStart`, a `marginalHistogram/1` of the
  entities' first starts; `versionLength`, a `marginalHistogram/1` of the days from a version's start to the
  next version's start, over the versions that have a next one; `chain`, a `levelHistogram/1` of consecutive
  versions over `["nextStart", "dayBefore", "gap", "overlap"]`; `lastVersion`, a `levelHistogram/1` of the
  entities over `["open", "closed"]`; and for each candidate tracked column, `initial`, a `levelHistogram/1` of
  its value on first versions, and `transitions`, a `levelHistogram/1` of its next value grouped by its value
  (`groupBy`), over the changes where it moves; and `reasons`, a `levelHistogram/1` of the changes by the one
  tracked column they move, with `several` for a change that moves more than one. Every member reuses a
  statistic kind the reader already knows, with its disclosure rules and noise.
- **Request, `tables[].history`**: for each expose with a validity window, the members above, bounded, with its
  categorical columns other than keys as the candidate tracked columns. A request that asks for no history is
  written as before.
- **flux-stats API**: `TableEntry.history` and its reader.
- **No scorecard change.** The lines of section 14 and the `asOf:` line of section 8 are `rules` lines, so
  scorecard format `1-4-0` keeps its members, as ADR 0027 section 8 says of its own checks.
- The request member extends request format `1-1-0`, which ADR 0024 defines.

### 13. `fluxsim init`

For each expose with a validity window whose profile table publishes `history`, `init` writes a `history` entry:
`entities` from the histogram's total and `versions` from its classes, as ADR 0016 section 7 writes `children`;
`start` and `length` from their histograms; `until` as the window's end it writes; `chain` as the member of
`chain` that holds on at least 90 % of consecutive versions, the constant `CHAIN_HOLDS_AT_LEAST`, or no entry,
recorded as unused because the versions do not chain, when neither does; `tracked` as each candidate column that
moves in at least one published change, with its `initial` and `transitions`, and the others carried, among them a
candidate drawn given another column and the column another candidate is drawn given (amendment of 2026-11-27);
`reasons` from their histogram, without `several`; `end` as `closeLast` with the closed share of `lastVersion` as
its `share`, when that share is above zero. `init` writes no `parent`: a profile publishes children per parent
over rows, which are versions here, and no relationship of the contract says which parent holds an entity, so a
foreign key stays a carried column (section 6). It writes no `finalVersion`, since a profile does not say which
value marks an end. For each relationship into such an expose from an expose that declares a
`defaultAggTimeDimension`, it writes an `asOf` entry on that dimension. Every published member it does not use is
recorded as unused with its reason, as ADR 0014 requires.

### 14. Checks

`fluxsim verify` checks each history on the run's rows, each line enforced, so one violating entity fails the
run, as a `derive` without a band does:

- `history:no_gaps_no_overlap`: per entity, versions ordered by start then end. Under `nextStart` every start
  is before its end and every end equals the next start: dbt-utils' `mutually_exclusive_ranges` with
  `partition_by` the entity, `gaps: not_allowed` and no zero length. Under `dayBefore` every start is not
  after its end and every end is the day before the next start: the same test on closed intervals.
- `history:one_current`: an entity that has not ended has exactly one open version, its last; one ended under
  `closeLast` has none; one ended under `finalVersion` has one, its final version.
- `history:ended_is_last`: with an `end` column, `value` appears only on an entity's last version.

A history on a hidden table (ADR 0024 section 3) is listed as not scored, with that reason.

## Consequences

- A bundle that declares no `history` and no `asOf` keeps every byte and every digest under both kernels. A golden
  pins a bundle whose contract declares a validity window, with the digests origin/main gives for it, and the
  same bundle with a history, whose rows move.
- Each process that writes a slice of a history's emit works out both layouts, which reads every entity's first
  start, and the chains of the entities in its slice: a cost that follows the entities, paid once per process.
  `--jobs 1` and `--jobs 4` give the same digests, and the shards of `--shard I/N` together give the whole run.
- Kernel `0.2.0`'s column path takes a history a column at a time: carried columns from their first version
  rows, tracked columns and validity entity by entity. A test per construct compares its rows with the per-row
  path's.
- Tests cover kernel `0.2.0`'s column path against the per-row path for each construct, `--jobs 1` against
  `--jobs 4`, `--scale` below 1, down to one version per entity, and `--shard I/N` with shares that cut an
  entity's versions.
- A history's emit comes out grouped by parent, then entity, then version, in row order, as ADR 0016's layout
  orders a child table. A consumer that needs another order sorts it.
- No entity's first start falls in the last `c'` units before `until` (section 4): the price of a fit that can never
  fail. A reader of the run's first starts sees that gap at the end of the horizon; it is the construction, not a
  defect of the draw.
- The history stops changing at `until`: an entity that has not ended keeps its last version open whatever the window,
  and a longer window adds periods to ADR 0027's projections, not versions.

## What would change this decision

- A dataset that must grow its history and not only its periods. Each chain could continue past `until` on
  version ordinals beyond the layout's count, drawn on the same `change` path, so the versions before `until`
  keep their bytes; the number of versions after `until` would then follow the dwell draws rather than the
  layout, and the change reasons would need an allocation per period rather than one over all changes.
- A profile that publishes how far the number of versions follows an entity's room. The rank coupling makes the
  order perfect, a simplification, as ADR 0016 says of exposure.
- Changes that move several tracked columns at once, which the `several` reason counts: a joint transition
  over several columns would replace one reason per change.
- A tracked number column, which would move along bins instead of levels.
- A length drawn from a dwell family given the version's state, which would make the chain semi-Markov: drawn
  at positions 1 to 255 of the `change` path, which stay reserved for it, so no position moves.
- Picks per entity rather than per version, and `counts` entries over entities, for children of a versioned
  parent.
- A reader whose `date` is bound to its entity's validity by an ADR 0024 `within` entry, which would admit an `asOf`
  read into a required column beside the static condition of section 8, which is conservative.
- A satellite keyed by its hub's key: a natural entity that is also a foreign key, whose entities would take
  their parent's key, one entity per parent.
- A FLUID spelling for a history's generation facts, which would move them into the contract.

## Amendment of 2026-11-24: a history keeps to its parent's lifetime

A history's dates are absolute: its first starts are drawn inside `J` and its chains fitted to `until`, so they
ignore the lifetime of the parent row the `parent` relationship reaches. A vehicle could start before its
depot opened and outlive it. A `lifetimes` or `within` entry on the history's start cannot say it, since the
history sets that column (section 2, `FLX-6203`). This amendment is the history's counterpart of ADR 0024's `within`
with `lifetime: true` (section 5 there), and changes no bundle that does not ask for it.

**The key.** `history[].parent.lifetime: true`, default false, in the `parent` entry beside `minChildren`,
`parentWhen` and `children`. It enters the entry's member in `H` as the other members do, so a bundle without it keeps
every byte. It needs `parent.relationship` and a `lifetimes` entry (ADR 0024 section 4) on the emit that relationship
reaches: its `start` column, and its `end` column when it names one, are the lifetime the history keeps to. Without
the entry the history is refused at validation with `FLX-3403`, naming `parent.lifetime`; a `parent.lifetime` that is
not `true` or `false` is refused the same way. When the parent emit declares a history of its own, a lifetime
column that history does not carry (a validity column, the activation, a tracked or the end column, one a rule sets,
an end that a `duration` draws or a date that a `within` entry sets) can differ between the versions of one parent, so
the bound would hold an entity to an arbitrary version: the history is refused with `FLX-3403`, naming the emit and
the columns. A recorded plan runs as it was made. Kernel `0.2.0` only, as every history.

**The lifetime.** For an entity, `P = [ps, pe]` is the lifetime of its parent row, read in the chain's unit as
ADR 0024 reads a lifetime: a DATE start bounds a TIMESTAMP chain from its midnight, a DATE end up to the last
millisecond of its day, and `pe`, the parent's last day, is absent when the lifetime declares no end, the end is NULL,
or the end is before the start, so a parent that violates its own lifetime reads as open and cuts nothing. A parent
whose start is NULL bounds nothing. The lifetimes are the parents' final cells, read once per process at plan time
from the parent's own plan, a chunk at a time, and kept by the parent's digest, as a weighted pick reads its parent's
weights (ADR 0023 section 4). The plan grows with the parents' rows for a history that declares the key and for no
other. Which parent an entity has is the entity layout's (section 3), so that layout is worked out first, and the
first starts, rooms, version counts and ended entities after it.

**1. The first start.** The chain of entity `e` must end at `limit = min(until, pe)`, its parent's last day when that
is before `until`. The first start is drawn at `s` in `[max(a0, ps), limit - c' - 1]`, with `a0` the window's first
unit and `c'` as section 4 says (`c` and one more under `closeLast` or for a history with this key and no `end`,
since an entity whose parent ended has a closed last version, point 3), so the entity has the room its `c`
versions need. Where that interval is empty, the first start is drawn in `[max(a0, ps), limit - k - 1]`, with
`k = 1` and one more for a closing unit: the room for one version, the least an entity has. From the part of `start`
inside the interval with one `uniform53`, or uniformly over it with one `bounded`, at position 0 of the same
`history` path as before. Entities that share an interval draw by the same table, so an entity whose parent cuts
nothing draws what it drew without the key. An entity for which even the room for one version is empty is
`FLX-3403` at plan time, naming `history(<emit>).parent.lifetime`, how many entities it is and the range of their
parents' lifetimes: the bound is never written knowing it will be violated.

**2. The room and the counts.** Entity `e`'s room is `r = limit - s`, and its chain holds `r - z - 1` versions at most,
with `z` one when an ended entity's last version is closed (point 1) and zero otherwise: the first start and a closed last version each take a unit
(section 4, point 4), and by point 1 that is at least one. The versions per entity are assigned as section 3 says,
the rank coupling reading the rooms, and each entity's count is then capped at what its room holds. The versions
an entity loses go to other entities, one at a time, in rounds: each round gives one to every entity that is
still under its own cap, the entity with the most room first and a tie to the lower entity index, until none is left.
This is the cap-and-pass of `counts._capped`, the allotment of a `one_to_one` relationship, with a cap for each
entity in place of one (`counts.pass_excess` is both), so the emit keeps its declared rows and the shape's order is the
rooms' order. An entity that takes more than the shape's largest count does so only for the versions another entity
lost. Only when no entity has room left do the rows shrink: the history then has fewer rows than declared, the
shortfall. `plan`, `apply` and `verify` count the rows it has: the emit is planned again at them, and a layout is
always worked out from the declared rows. The shortfall is no refusal and is recorded: the emit's entry in `plan.json`
holds `declaredRows`, the rows the contract declares after `--scale`, and `shortfall`, the rows missing from `generator.rows`,
and only an emit whose shortfall is above zero has the two keys, so every other plan keeps its bytes and its run id.
`planDigest` covers them. `fluxsim verify` reads them back and prints one line for that emit, `shortfall <emit>: <rows>
rows written of <declaredRows> declared (<shortfall> short)` (`historyShortfalls` in `--json`), and no line for a run
with none. A history whose parent is itself such a history reads the
rows its parent holds, so it is laid out after the parent is planned at them, in as many passes as there are emits
and one; a count still moving after that is `FLX-3403`. Since the count never exceeds the room, the fit (section 4, point 4) never
fails and the chain ends by `limit`.

**3. The ending.** An entity whose parent's last day `pe` is at or before `until` is *forced* to end:

- under `finalVersion` its final version starts, at the latest, the day before `pe`, and carries `value`;
- under `closeLast` its last version closes, at the latest, the day before `pe`;
- with no `end`, its last version is closed at the latest the day before `pe`, and no other entity ends: the
  history closes the last version of the forced entities only.

A forced entity ends whatever its number of versions: with one version, that version is its ending version
(under `finalVersion` it takes `value`, and it is no change reason). Such an entity is in its ending state from its
first day: its only version starts at its first start and already carries `value`, so a column that says the entity
is ended reads so on every row it has. This is kept on purpose, since a rule that ties the version's state to the
parent's end (the entity is ended once its parent is) needs it, and `plan` says how many entities there are, one
note naming the emit, so the count is no surprise. A parent that ended after `until` bounds the room only, and forces
nothing.

**The share.** Forced entities can end whatever their versions and count towards the entities that end. As the
amendment below says, `n` is `min(LRM(E, [share, 1 - share])[0], E')`, a share of every entity `E`, capped at the `E'`
entities that can end, which are the eligible ones and the forced ones. The other entities end by the permutation
`permute/2(K_end, E'', r) < n - f` over the `E''` eligible entities that are not forced, with `f` the forced ones. When `f`
is more than `n`, all forced entities end and no other does. The permutation, and so the bytes, are what they were
when `f` is zero.

**Plan time.** The cost of the bound is per entity. The parents' lifetimes are
read a chunk at a time into arrays, keeping only the two cells of each row, and the layout of a history this process
already holds is found without reading them. Each entity draws inside its own interval, so a `start` histogram has
a table inside almost every entity's interval (a TIMESTAMP chain makes most intervals distinct); the table is not built
bin by bin but read on demand, in whole numbers, by bisection over the bins that meet the interval, with the values the
full table gives for every draw. Plan time therefore grows linearly with the entities and logarithmically with the
bins, and does not grow with the number of distinct parent lifetimes beyond that. The cap-and-pass costs one sort per
round, and a round that finds no entity under its cap ends it. `plan` also notes how many entities were capped, how many versions moved and any
shortfall (the room, point 2); the shortfall is also in the plan document, as point 2 says.

**4. The `activation` column** holds the first start, as section 5 says, so it keeps to the same bound.

**Deterministic everywhere.** The first starts, the rooms, the capped counts and the ended entities are plan-time arrays over the
entities, so a slice, `--jobs`, `--shard`, the column path and the per-row path read the same values; `--scale`
scales the entities and parents as before. The projections (ADR 0027) read the same layout, since a projection's
history is the bound history. `plan` keeps the history's digest apart through the member in `H` and the parent
columns in the driver's document.

**The line.** `fluxsim verify` adds `history:within_parent`, enforced like the other `history:` lines, for an entry
with `parent.lifetime: true`. It covers the entities whose parent row has a start, and counts those that hold: the
first start is not before the parent's start; and, when the parent has ended, no version starts after the parent's
last day, every closed end is at or before it, and an entity whose parent ended by `until` has ended (its last version
is closed, or under `finalVersion` carries `value`). A parent's DATE end is its last day to the last millisecond,
so with a TIMESTAMP `until` the parent ended by `until` when that millisecond is not after it, not when its day is.
For a history with no `end`, a closed last version is allowed only when the parent's last day is at most `until`; an
entity of any other parent keeps its last version open, and one that does not is a violation. `history:one_current`
reads a closed last version as allowed for a history with this key and no `end`.

**When the forced entities are more than the share.** All of them end, and the share the run reaches is higher than the
declared one, by the forced entities beyond it. Nothing is printed: `history:within_parent` and the count of ended
entities in the rows are where it shows.

## Amendment of 2026-11-24: the end share is a share of every entity

Section 5 took `share` of the eligible entities, so a declared share ended fewer entities than it named in a
bundle whose eligible entities were fewer than all of them (an `end` with a `column` needs two versions). A reader
who writes a `share` means that share of the histories, so the share is now a share of every entity:

- `n = min(LRM(E, [share, 1 - share])[0], E')`, with `E` the number of entities and `E'` the number of eligible
  ones, the classes keyed `"0"` and `"1"`. The ended entities are still chosen among the eligible ones, the entity
  of eligible rank `r` ending when `permute/2(K_end, E', r) < n`, so which entities end is the same permutation.
- When fewer entities are eligible than the share asks for, every eligible entity ends, and `plan` says so in a
  note on its text output that names the emit, the declared share and the share yielded, as a decimal. It is advice
  only: no plan document or digest carries it. No bundle is refused for it.
- With `closeLast` and no `column` every entity is eligible, so `E' = E` and the count is the one section 5 gave.
  Every other `end` ends a different set of entities when the eligible ones are fewer than `E`, so **the bytes of
  such a history and of every projection of it move**. A history without an `end` keeps its bytes.
- A run id made before this change replays byte for byte, as every earlier change to generation has kept its
  recorded runs. `plan` writes `historyEndShare: "entities"` into `plan.json` when an emit declares a history with
  an `end` that leaves an entity ineligible (`E' < E`: a `column`, or `finalVersion`). The plan digest covers it,
  and a recorded plan without the key replays `LRM(E', ...)`, the eligible entities alone. Planning the same bundle
  again carries the key, so it moves the plan digest and the run id with the bytes. The kernel stays `0.2.0`,
  which every bundle shares, so a key the plan carries is the narrower marker. Any other value of the key is
  `FLX-2102`.

## Amendment of 2026-11-24: `init` writes the history's parent

Section 13 said `init` writes no `parent`. A foreign key left as a carried column is drawn once, on the entity's
first version, from its own statistics, so the entities were not grouped under a parent and a projection that
copies the parent's key (ADR 0027) rarely agreed with the history. `init` now writes it:

- **The relationship.** The candidates are the history's emit's many-to-one relationships of one column into
  another written expose, that are no key of the emit, whose column no rule, copy or dependency sets and that
  declares no `nullFraction` and is drawn given no column. With one candidate it is the parent, whether or not the
  profile publishes children per parent for it. With several, the parent is the one the profile publishes a
  histogram of children per parent for, when exactly one is; otherwise `init` writes no parent and the notes name
  the candidates, since choosing would be a guess.
- **The children.** A profile counts children per parent in rows, which are versions here, and publishes no count
  of entities. `init` keeps the shape of the published classes as the shape of entities per parent and takes the
  total from the entities (`entities`, not the version rows), so a mean of version rows per parent is unused, with
  that reason. The classes, `minChildren` (1 with the `childless` structural class) and the withheld-class
  assumption are read as for a `counts` entry. A histogram the layout cannot read leaves the parent without
  `children`, and the statistic is unused with the reason.
- **One layout per relationship.** The foreign key declares no draw of its own, and no `counts` entry or spread
  lays the same relationship out: the ledger entries `init` made for it under the counted layout are replaced by
  the parent's.
- **What moves.** A bundle `init` writes for a contract whose versioned expose has such a relationship. A contract
  without one, and every bundle of a profile without a history, keeps its bytes.

## Amendment of 2026-11-24: `init` tracks a foreign key into a reference table

Section 13 carried every candidate column for which the emit declares no levels, which left a foreign key into a
catalogue untracked: a contract's `product_id` has no levels of its own, the keys of the table it points at are
its values. `init` now tracks it:

- **The levels.** A candidate column of the history's emit that is a to-one, one-column foreign key into an expose
  the profile releases whole (`references`) declares that table's keys as its levels, at equal weights, since the
  profile counts no weight for them, and so passes the check that a tracked column declares levels. Its `initial`
  and `transitions` are the history statistic's, as for any categorical column, and their levels must be keys.
- **No guess.** When the table's keys are not all published, or a published change names a value that is no key, the
  column stays carried and its statistics are unused, with that reason. A foreign key into a table that is not
  released whole stays carried as before. A reference table is never the history's `parent`: a catalogue does not
  hold entities.
- **What moves.** A bundle for a contract with such a foreign key in a history whose profile publishes its
  `initial` and `transitions`. Every other bundle keeps its bytes.

## Amendment of 2026-11-25: a dependency beside a history parent

A history with a `parent` lays its entities out over the parent's rows (ADR 0016), so every version of an entity
carries the one parent its entity has. The relationship's foreign key is a function of the natural entity, and a
contract `dependency` that says so is true before it is read. It was `FLX-3403`, since a dependency sets its `to`
columns and the layout sets them too. FLUID's by-entity copy needs exactly this dependency to make a copied column
legal.

- **What is accepted.** A `dependency` on the history's emit whose `to` columns are all foreign-key columns of
  `parent.relationship` and whose `from` columns include the natural entity's column. The layout sets the columns;
  the rule is kept for `verify` and draws nothing, so every emit has the bytes of the same bundle without it. The
  plan lists it as laid out by the parent layout.
- **What stays refused.** A dependency whose `from` lacks the natural entity's column, one whose `to` adds a column
  the layout does not set, and one whose `to` column declares a `nullFraction`, as any dependency on a counted
  relationship (`FLX-3403`).
- **What moves.** Nothing already accepted: a bundle with no such dependency keeps its bytes.

## Amendment of 2026-11-25: a tracked foreign key's levels are keys its parent holds

A tracked column writes the level it is at as the cell and takes no parent row. For a foreign key that makes every
level a value of the parent's key only while the parent's rows hold it, which nothing checked: `--scale` below 1 cuts
a drawn catalogue's rows and its key range and leaves the levels, so a link the bundle held at scale 1 broke at
scale 0.25 with the plan still exiting 0.

- **The check.** `plan` refuses (`FLX-3403`) a tracked column that is the one column of a to-one relationship when a
  level it declares is no key of the parent's column in this plan: for a drawn parent, a value its ordered key
  layout does not take; for a reference expose, a value it does not publish. The message names the expose, the
  column, the first such level and the keys the parent holds (`keys 101 to 107, 7 rows`), and says to plan without
  `--scale` or to stop tracking the column.
- **The floor.** Below scale 1 a drawn parent keeps at least the keys its children's tracked levels name. Its rows
  are floored at the fewest whose key grid holds every level (the parent is scaled as if its rows were that many:
  its key range and its `records` bounds move in proportion), so a link the bundle held at scale 1 holds at 0.25;
  the children keep their own scaled rows. A floor never lowers a count and a parent the scale does not cut is not
  touched. `plan` prints one note naming the parent, the floor and the scale (`note: catalogue keeps 26 rows at
  --scale 0.25, the fewest that hold every level vehicle.part_code tracks`). The floor is worked out for a parent
  whose key is one whole-number column over a declared range with no bins; for another layout the check refuses as
  it does at scale 1.
- **The marker.** A plan that floored some parent writes `scaleFloors: "trackedLevels"` (the plan digest covers it).
  `apply` and `replay` read it back: a recorded plan with it replays floored, and one without it replays with neither
  the check nor the floor, as a plan written before them was made, so its rows keep their bytes. Any other value is
  `FLX-2102`. A fresh plan always runs the check and the floor.
- **What is not refused.** A foreign key that is not tracked: a `declared` pick takes the nearest key the parent
  holds (`KeyGrid.row_near`), so its link holds at any scale. A parent whose key is a several-column key, and a
  relationship of several columns, are not asked. A tracked foreign key into a parent whose key is an identifier
  is asked as the amendment of 2026-11-26 on identifier keys says.
- **What moves.** Nothing for a bundle whose levels are all keys of the parent, at any scale, and nothing for a
  bundle with no tracked foreign key. A bundle whose levels are keys of the parent at scale 1 and not at a scale
  below 1 plans with the parent kept, where it ran before with a link below 100 %. A bundle with a level that is no
  key of the parent at any row count is refused at plan at every scale. A parent whose key is an identifier moves as
  that later amendment says.

## Amendment of 2026-11-25: dates outside the window read the draw

Section 11 refused a date column of a history's emit whose declared range or bins leave `spec.timeBounds`, and read
every edge the column declares. A column read from a noisy profile declares the profile's full year grid as its range
(0001-01-01 to the last instant), because a histogram property's bins must partition the declared range, while its
bins carry weight only inside the window. The grid placed no row outside the window and was refused all the same.

- **The rule.** Section 11 reads the edges the draw can reach. For a column that declares bins, those run from the lower
  edge of its first bin with a positive weight to the upper edge of its last: a weightless bin at either end does not
  count, and one between weighted bins lies inside that hull. For a column with no bins, they are its declared range.
  A column with neither is handled as before.
- **Why.** A range wider than the draw places no date outside the window. The range of a profile's column stays its
  full grid, since the bins must partition it, and the draw is what decides which dates a row can carry.
- **The same edges elsewhere.** The warning of `validate` and `plan` for an emit with no history (the declared range or
  bins leave the run's `timeBounds`) reads these edges too, so the two checks say the same of one column.
- **What stays refused.** A bin outside the window that carries weight, and a column that declares no range and no
  bins unless the history or another source sets it (`FLX-3403`).
- **What moves.** Nothing already planned. This changes what `plan` accepts and not what the generator draws, so a plan
  recorded before replays to its recorded digest, and a bundle accepted before keeps its run digest.

## Amendment of 2026-11-25: `init` writes the open end and the chain a contract declares

FLUID 0.7.7 declares a versioned table's conventions on its validity window's end dimension:
`validityParams.openEnd`, the value an open version's end holds (`null` or a literal of the end
column's type), and `validityParams.chain`, how a closed version's end meets the same entity's next
start (`nextStart`, `dayBefore` or `none`). Section 13 wrote neither, so a history whose end column
the contract requires was never written: an open version had nothing to hold.

- **`openEnd`.** `init` copies a declared literal into the entry's `openEnd`, so an end column the
  contract requires no longer keeps the history out, and each open version ends on exactly that
  value. A required end column with no `openEnd`, or a `null` one, still writes no history, and the
  reason says to declare the value. The value is never read from the profile: a value the data
  holds is not a declaration of what it means.
- **The window.** The declared open end marks no instant, so it gives the run's window nothing, as a
  value in the year 9999 does: a published maximum that is the open end does not stretch the window
  or `until`, and a contract range that ends at it is no range of dates (the 300-year rule of
  `init` does not refuse it). Section 11 does not read an edge of the end column at or past its
  `openEnd`.
- **An end that holds only the open end.** A column whose only published value is the declared open
  end declares no draw: the history writes it on every open version. Without a history to write
  it, `init` refuses the bundle and says why no history is written, since no draw spells such a
  value on every row (`FLX-3125`, whose message now names declaring `openEnd` first).
- **`chain`.** A declared `nextStart` or `dayBefore` sets the entry's chain, whatever share of
  consecutive versions meets so in the profile, and the ledger records that share beside it. A
  declared `none` (versions that need not meet), and `dayBefore` on TIMESTAMP columns, write no
  history, with the reason: the engine generates neither.
- **What does not move.** A contract that declares neither key reads as before, so its bundle is
  unchanged.

## Amendment of 2026-11-25: the open end is one value, and no closed version holds it

Section 5 lets an entry write `openEnd` in the end column of an open version, and `verify` read NULL and that value
alike as open. Nothing kept the two apart: an end column could mix NULL and the value, and a value a closed version
can end on read that version as open. dbt snapshots make the same choice per table (`dbt_valid_to` is NULL, or the
`dbt_valid_to_current` day, such as `9999-12-31`, for current rows; a table changed to it keeps its old NULLs until
they are updated by hand), and SQLMesh's SCD type 2 kinds write NULL only. The value is a day no row ends on.

- **Plan.** An `openEnd` before `until` is `FLX-3403`: a closed version may end there. Under `nextStart` so is an
  `openEnd` inside `timeBounds`, its ends included, since a closed version ends on the next version's start and a
  projection reads an open version up to the window's end, where this value would close it. Under `dayBefore` a
  closed version ends the day before a start, so an `openEnd` at `until` is allowed. A value in the year 9999 or
  later, which a contract's range reads as an open end (`WINDOW_END_LIMIT_MS`, ADR 0024), is after every window.
- **Verify.** A fifth line, `history:open_end`, enforced like the others. With an `openEnd`, an entity holds it when
  none of its versions' ends is NULL and none but its last carries the value: an end column that mixes NULL and the
  value fails, as a closed version that carries it does. Without an `openEnd` the line is present only when some end
  is in the year 9999 or later, an open end the entry does not declare, and an entity with one fails it. The check
  is the one dbt-utils' `mutually_exclusive_ranges` leaves to the author: it fails a NULL upper bound outright, and
  this line says which spelling of the open end the table uses.
- **An `until` in the year 9999.** `until` is the horizon versions start before, not an open end: one in the year
  9999 is `FLX-3403` at plan, pointing at `openEnd` for the open end. A periodic step past such a horizon would
  leave the calendar.
- **What moves.** No row: the generator already writes the value on every open version and NULL nowhere. A run whose
  entry declares `openEnd` gains the line in its report; an entry that a closed version could end on is refused.

## Amendment of 2026-11-26: a forced entity's projections stop at its parent's last day

The amendment of 2026-11-24 keeps every version of a bound history inside its parent's lifetime, and ADR 0027 reads
an open version as valid up to the window's end. Under `finalVersion`, the ending version of an entity forced to
end with its parent (point 3 there) is open, so a periods projection held it for every period up to the window's end,
long after the parent's last day `pe`: the periodic rows left the lifetime the versions keep to.

- **The rule.** In the projections of a history with `parent.lifetime: true`, the open last version of a forced
  entity is valid up to the end of `pe`, the last unit of the parent's lifetime, when that is before the window's
  end. A period it holds under `match` is read against that validity. The written version is unchanged: its end
  cell stays NULL or `openEnd`. Closed versions, and the entities of parents that did not end by `until`, read as
  before.
- **A range on the validity columns** (ADR 0024, the amendment of 2026-11-25) moves no cut. It is folded into where a
  chain must end, so versions start and close inside it, but it closes no version: the open version of a forced
  entity is still valid up to the end of `pe`, even where the range ends before `pe`. The layout keeps `pe` for each
  forced entity apart from the chain's end for this reason.
- **Events and snapshots** read no validity beyond a version's start, so they are unchanged.
- **What moves.** The periodic rows of a bundle that declares `parent.lifetime: true` with a `finalVersion` end and
  an entity forced to end, and that emit's count, so its plan digest and run id. No released version carries the key.
  Every other bundle, and every recorded plan, keeps its bytes. `--jobs`, `--shard` and the column and per-row paths
  read one layout, so they agree.

## Amendment of 2026-11-26: `init` keeps a parent whose key a held dependency sets

The amendment of 2026-11-24 that lets `init` write the parent left out every relationship whose column a rule, copy
or dependency sets. The amendment of 2026-11-25 then let the plan accept a dependency the parent layout holds, but
`init` still left the parent out for it. The history was written with no parent, so no expose keyed by the natural
entity could be its snapshot. Such an expose was drawn apart from the history, with keys of its own, and most of the
versions named an entity that it did not hold.

- **What is accepted.** A candidate whose column only contract dependencies set, each from columns that include the
  natural entity's column and to that column alone: the dependency the plan accepts beside a parent. `init` writes
  the parent as for any candidate, and a snapshot or periods entry that needs it can follow.
- **What stays refused.** A column that a derive or a copy sets, and a dependency whose `from` lacks the natural
  entity's column or whose `to` names another column. A `nullFraction` on the column refuses the parent as before.
- **What moves.** A bundle `init` writes for a contract with such a dependency. Every other bundle keeps its bytes,
  and no plan changes: the generator and replay of recorded plans are untouched.

## Amendment of 2026-11-26: a rule that reads `previous` runs on a history that keeps to its parent's lifetime

Section 7 lets a rule read the version before a row. The pass that evaluates such a rule laid out the entity's
versions without knowing its own plan, and a history that keeps to its parent's lifetime lays its versions out from
the parents' lifetimes, which are read through the plan's own `parent` relationship, so the plan was refused
(`FLX-3403`, "whose plan this pass does not read"). The pass now knows its plan, and the layout is the one every other
pass reads.

- **What moves.** A bundle with both a `parent.lifetime` and a rule that reads `previous` now plans. Every other plan
  keeps its bytes, and no recorded plan changes: no plan was made for that shape.

## Amendment of 2026-11-26: `init` writes the activation and the end a contract's lifecycle declares

FLUID 0.7.7 declares on the natural entity of a model with a validity window how its versions begin and
end, as `lifecycle`: `activation`, a column of the expose and of the window's type that holds the start of the
entity's first version on every version; `endMarker`, a column and a value, the value an ending version holds
and no earlier version does (dbt's `hard_deletes: new_record`); and `currentFlag`, a column and a value that one
version of each entity holds, its last. Section 13 wrote neither `activation` nor a `finalVersion`, since a profile
says which column holds an entity's first start no more than which value marks an end. The contract does.

- **`activation`.** `init` writes the declared column as the entry's `activation` when the expose has it at the
  window's type and it is no key, no validity column and no column a rule, a dependency or a copy sets. Every version
  of an entity then holds its first start (section 5). Otherwise none is written, and the assumptions say which
  of these it fails.
- **`endMarker`.** When the column declares the value as a level, besides one with a weight, and is no key, no
  validity column, no column a rule sets, declares no `nullFraction`, is drawn given no column and no column is
  drawn given it, `init` writes `end: {mode: finalVersion, share, column, value}`. `share` is the closed share of
  last versions that `closeLast` took, a share of every entity (the amendment of 2026-11-24). Where the profile
  tracks the column, its first values and moves are written without the value, which only the ending version holds
  (section 5); a tracked column with no published first value is carried instead, and a carried column's weight for
  the value becomes 0. The change into the value is no change reason, so the profile's `reasons` share of that
  column, which counted it, is written as published. When no last version is closed, or the contract's column or
  value does not fit, the end is what section 13 wrote, `closeLast` or none, with the reason.
- **`currentFlag`.** The engine has no construct that sets a value on an entity's last version alone: a window over
  siblings (EXPR-SPEC-2 section 5) partitions by a to-one relationship, and an entity's natural key is never a
  relationship's column on a history's emit (section 3), so no window spans exactly an entity's versions; `previous`
  reads backwards only; and `history:one_current` checks an open end, not a column. `init` writes nothing for it, the column keeps its own draw, and the assumptions say so.
- **What does not move.** A contract with no `lifecycle` gives the bundle it gave before. Each member the
  entry does not use is named in the assumptions with its reason, as ADR 0014 requires.

## Amendment of 2026-11-26: `init` tracks a whole-number foreign key published as a category

Section 13 tracked a column only when the emit declared levels for it, or when it was a foreign key into a table
the profile releases whole, whose keys became its levels. A whole-number foreign key into a table that is not
released whole declared none, because its category was read only for text columns, so the history carried it.

- **Levels.** A foreign key (one column, to-one) that the history lists, that no rule, dependency or copy sets and
  no clique draws, whose profile publishes at most 64 whole-number levels (`levelHistogram/1` or `support/1`), and
  that references a table not released whole, declares those levels with their published weights, as any column
  drawn over few integer levels does. The history then tracks it by section 5 like any categorical column.
- **The keys.** The referenced key must hold every level. It is laid out as the span of the levels of all the
  columns that reference it (the rule that widens an assumed key to its foreign keys), which is one value per row
  when the levels lie inside as many consecutive values as the table has rows. When they span more, the end levels
  are dropped one at a time, the one with the smaller published share first and the higher value on a tie, until
  they fit, provided the dropped levels hold at most 5 % of the rows together; the others take their shares
  renormalised, the history's first values and moves are written without the dropped levels, the column's
  `levelHistogram` property is not written (the profile's histogram counts the dropped levels), and the assumptions
  name the dropped levels and their share. Above 5 %, when the key's own min and max are published, or when the key is a foreign key itself, no level
  is declared, the column is carried as before, and the ledger says what to change.
- **What does not move.** A column that is no foreign key, a foreign key whose published levels are not whole
  numbers, and a table released whole (section 13's own route) give the bundle they gave before.

## Amendment of 2026-11-26: a `within` entry that keeps the start inside the parent's life is `parent.lifetime`

The amendment of 2026-11-24 keeps a history's versions inside the life of its parent with
`history[].parent.lifetime: true`. The same bound written the general way, a `within` entry on the
history's emit for the parent relationship and the history's validity start, was refused as two sources
for the start (`FLX-6203`), though it asks for nothing else.

- **Read as the key.** A `within` entry whose emit is the history's, whose relationship is exactly the
  history's `parent.relationship` (one hop), whose `date` is the history's validity start and that carries
  no `offset`, `target`, `exposure` or `lifetime`, is read as `parent.lifetime: true`. It is applied once,
  through the parent's lifetime, and is no `within` entry afterwards, so nothing else sets the start from
  it. The reading happens where the bundle is resolved, before any reader of the entries, so the bundle
  draws the rows the same bundle written with the key draws. A target emit with no `lifetimes` entry is
  `FLX-3403`, as for the key.
- **What stays refused.** Every other `within` entry on a column the history sets (another relationship,
  a path of several hops, the validity end, the activation column, an entry that draws its own offset or
  target) is `FLX-6203`. The message for a history with no parent also names `parent.lifetime`, with the
  parent relationship it needs.
- **What does not move.** A `within` entry on a date the history does not set, and a bundle that declares no
  such entry, read and hash as before.

## Amendment of 2026-11-26: an undeclared open end gives the window nothing

The amendment of 2026-11-25 about the declared open end keeps the value out of the run's window: it marks no
instant. A validity end that publishes values in the year 9999 with no `openEnd` declared for it left the window
stretched to the year 9999, since only a column whose every value lay in that year gave the window nothing.

- **Not read as a declaration.** `init` still never reads an open end from a profile: a value the data holds is not a
  declaration of what it means, so no `openEnd` is written for it. A history whose end would draw such a value is
  still not written: the plan refuses a bin or range that leaves `spec.timeBounds` (`FLX-3403`), where it refused an
  `until` in the year 9999 before.
- **The window.** The end column of a validity window whose contract declares no `openEnd` has its span cut at the
  year 9999, as a declared `openEnd` cuts it: the window keeps to the dates the data holds, the way a contract range
  that ends in the year 9999 gives it nothing. The `time window` note names the column and says to declare the
  `openEnd` on it. Another date column that reaches the year 9999 is not an end and keeps its span, and the
  long-window note names it. An `openEnd` declared as `null` is a declaration, so such an end keeps its span.
- **What does not move.** A bundle with no such column, and one that declares the `openEnd`, read and hash as before.

## Amendment of 2026-11-26: a tracked foreign key into a parent keyed by an identifier

Section 6 asks a tracked foreign key's levels of the parent's keys, and the amendment of 2026-11-25 left a
parent whose key is an identifier out. An identifier key is a keyed permutation of the row index over every
identifier of its `identifierLength` hex characters. A parent with fewer rows than there are identifiers holds
a few of them, scattered by the key, so no level a contract declares is one of its keys: a tracked foreign key
writes its level as the cell, and every cell of the child then named a key the parent lacked (the link scored
far below 100 % at `verify`).

- **The rule.** A tracked foreign key into an identifier parent is refused (`FLX-3403`) unless the parent holds
  every identifier of its length: its rows in this plan equal `16 ** identifierLength`, and it is not a UUID.
  Then it holds every lower case hex string of that length, and each level is a key when it is exactly that many
  characters of `0-9a-f`. A level of another form (not hex, upper case, shorter or longer) is refused, and the
  message names it.
- **Rows in the plan.** The count is the parent's rows at the plan's `--scale`, so a parent that fills the space
  at scale 1 and is cut below 1 holds a part of it and is refused, as a sparse parent is. The floor of the
  amendment of 2026-11-25 raises only a parent whose key is one whole-number column, and does not raise this one.
- **What is not asked.** A partial space is not tested level by level: whether a given identifier is among the
  first `rows` permuted values needs the inverse of the permutation, which the key does not carry, and a loop
  over the space is unbounded. A parent that holds fewer identifiers than its length allows is refused for every
  level, which is the answer a plan can give without drawing the parent.
- **What moves.** A bundle with a tracked foreign key into a dense identifier parent, which a plan refused
  before, plans and verifies at 100 %. A bundle whose identifier parent is sparse, or cut by `--scale`, is
  refused as it was. No row changes for a plan accepted before: a plan
  with such a link was either refused or accepted with a broken link, and a broken one is refused now. A foreign
  key that is not tracked takes a key the parent holds, as before.

## Amendment of 2026-11-26: a history whose lengths a release withholds

A release may publish a versioned table's start and end as a `history` entry and withhold that entry's
`versionLength`, and with it `versionsPerEntity`, `firstStart`, `chain` and `lastVersion`. Section 13 wrote no entry
then, the table's date pairs were all that were left, and the end was drawn from its own histogram, so a version could
end before it started.

- **A history that can be written.** `init` writes it from what the release does publish, and each member it supplies
  is an assumption in the register. The entities are the natural entity's published distinct count, with the
  versions spread over them as evenly as whole counts allow. The `start` is the first starts' histogram when the
  release publishes it, and else the start column's own histogram, which is exact where each entity has one version.
  The chain is the contract's, else `nextStart`. The `length` is the histogram of gaps that turns the starts into the
  closed part of the end's histogram, found by the Richardson-Lucy update from an even start (`author/gap_fit.py`):
  each bin of starts and of gaps spread evenly, a fixed count of updates, whole-number arithmetic so no machine
  reads a different byte. Where the starts or the end are drawn from no histogram, the length is even over the run's
  window. The `end` share is the share of entities with no open version in the end's histogram, read at the
  horizon; with the end drawn from no histogram, no history is written for the length and the table's start and end are one
  lifetime (below). With no closed part in that histogram, the share of the lifecycle's end marker stands in, and
  with neither no entity ends.
- **What is not written.** A history is not written from withheld lengths where the release publishes a column on
  the start's day that no `lifecycle.activation` keeps with the first start: the history would draw the two apart.
  Nor where a required end has no declared `openEnd` (section 13's amendment of 2026-11-25). The table's start and
  end are then one lifetime (ADR 0024), with the same gaps, and a published date pair for the two is still that
  pair's.
- **The check it makes.** Independent draws turn the starts into the ends only as far as the ends' cumulative
  share stays at or below the starts' (Strassen); `init` reports the largest excess, and the total variation between
  the ends the gaps give and the published ones. An end column's histogram property that the gaps miss by more than
  its tolerance is left out, with a note.
- **What does not move.** A release that publishes its lengths, and one that publishes the pair as a date pair, keep
  every byte. No generator or plan code changes.

## Amendment of 2026-11-27: the end share under an end marker

The amendment of 2026-11-24 about the lifecycle took the share of an `endMarker` entry from the closed share of
last versions, as `closeLast` does. A contract that declares an end marker ends an entity with a final version that
holds the value (dbt's `hard_deletes: new_record`), so no last version of such a table is closed, and a profiler
publishes that share as 0. `init` then wrote no end, and declined the marker with the reason that no entity ends, so
no generated entity ended although a share of the source's did. Where a release withheld the closed share, the
marker's branch also took the marker level's share of rows as the share of entities, which understates it by the
versions per entity: an ended entity holds the marker on one version.

- **The share.** When `endMarker` is accepted, the entry's `end` is `finalVersion` with the ended entities over the
  entry's `entities`, capped at 1; a share of 0 or less is not written. The closed share of last versions is not
  read.
- **Its source, in order.**
  1. The tracked marker column's published history: the first values on the marker plus the changes into it from
     every other level, which is every entity that ends, since no change leaves the marker. It is used only when each
     of those cells is published; a withheld cell, a withheld or missing group, or a noisy group with no cell clear
     of the noise, which reads as withheld (ADR 0019, amendment of 2026-11-25), sends the entry to the next source,
     as does a count of 0, which is no share. A single noisy cell inside the noise reads as 0, as it does everywhere
     else, so such a release gives a share that stands clear of the noise.
  2. The marker column's level histogram: its weight on the marker, times the table's rows, is the ended entities,
     rounded to a whole entity.
  3. Otherwise no end is written and a note says that no entity ends by the marker, without a value.
- **The register.** The share is assumed from those members, and the sentence says which. The ledger marks the
  marker column's first values and moves, or its histogram, as used for the end, and marks the last versions unused
  with the reason that an end marker closes none.
- **What does not move.** A table with no end marker keeps `closeLast` and the bytes it had. No generator or plan
  code changes: `finalVersion` already keeps the final version open (section 5).

## Amendment of 2026-11-27: `init` carries a candidate drawn given another column, and the column it is drawn given

A candidate column that the bundle draws given another column (`levelWeightsGiven`, `given`) declares no `levels`
in its emit, since its weights belong to the grouped draw. `init` tracked it all the same, and the seam refused the
entry (`FLX-3403`, the column "is not categorical"), so `init` wrote no history for any table of the bundle, and
failed outright when a window or a history file asked for one. A candidate that never moves, drawn given one that
does, was refused at the seam by section 6's rule on a carried column drawn given a tracked one, with the same
result. Which of two candidates was drawn from the other followed the order of their names.

- **Carried.** A candidate that is drawn given another column is carried, and so is a candidate another candidate is
  drawn given. A tracked column takes its values from the history alone, so its own given draw would never be read,
  and a carried column keeps its first value, which a tracked parent would change under it. The outcome does not
  depend on which column the grouped draw takes as the parent.
- **The register.** Both columns' `initial` and `transitions` are listed as unused, each with its reason: "the column
  is drawn given another, and a tracked column takes its values from the history alone, so it is carried", and
  "another column is drawn given it, and a carried column keeps its first value". The grouped statistic is read, as
  it was before the history. A candidate that moves no change keeps the reason it had, which is read first.
- **The cost.** When the carried columns are the only ones that move, the entry tracks nothing, and every version
  differs from the one before it by its validity window alone, as it already does for a table whose candidates never
  move.
- **What does not move.** A column drawn given a column that is no candidate was carried before, with the reason of
  section 13, and keeps it; so does every bundle `init` wrote with a history before. The seam's refusals are
  unchanged, and no generator or plan code changes. A release cut by the unused list gives the generated bundle of
  the whole profile.

## Amendment of 2026-11-27: a key's bins that weigh versions are filled up to their widths

Section 3 lays the natural entity's key out over the entities, `E`, as KERNEL-SPEC section 8.2 lays a key out over
rows: each bin takes `LRM(E, binWeights)` entities, and no more than it has values. A profile measures the key's
histogram over the table's rows, so a bin's weight counts versions, and a bin whose entities have more versions than
average gets more entities than it has values. Plan refused it, and `init` wrote no history for a table with a dense
whole-number key.

- **The allotment.** Over the entities, when no bin takes more than it holds, the allotment is the one above and the
  bytes are unchanged. Otherwise each bin that overflows takes its width, and the entities left over are allotted
  again over the other bins by their weights with the same rule, the bins keeping their own index as the tie-break,
  until no bin overflows. It reads declared values and `E` only.
- **The refusal.** `FLX-3403` only when the bins with a weight above zero hold fewer values than `E`. A bin of
  weight zero takes no entity. A key that is not a history's natural entity is laid out over the rows as before, and an
  overflowing bin there is still a declaration that contradicts itself.
- **What it costs.** The capped bins hold fewer versions than the profile's weights say, so a scorecard that scores
  the key column over the generated rows, its histogram or its mean, can read it away from what the profile
  publishes. `fluxsim init` therefore writes neither property for the key when the layout fills a bin (it reads the
  layout's own rule, so the two cannot disagree): the key keeps its bins and binWeights, which the layout reads, so
  the histogram stays used; a published mean stays read by the check of the histogram, its reading saying that
  the generated rows do not keep it; and a note on the expose says which bins are filled and which scores are left
  out. A key whose bins fit keeps both properties.

## Amendment of 2026-11-27: a change may move no tracked column

Section 6 says a later version always differs from its previous one, and that with one tracked column every
ordinary change moves it. A profile whose one tracked column is a foreign key into a public reference table
shows where that is wrong. Such a column moves in far fewer changes than the history has: the profile's
transitions count 400 moves among 850 changes, and the history moved the column in all 850.

- **The key.** `history[].untracked` is a decimal string above 0 and below 1: the share of the ordinary changes
  (section 6's `T`) that move no tracked column. Outside that range it is `FLX-3403`, and so it is with no
  `tracked` entry, since with none no change moves one. A bundle that does not write it keeps its bytes and every
  digest: the key enters the emit's `H` only when set, and no plan marker is needed, because a recorded plan holds
  the entry as it was written and an entry without the key reads as before.
- **The classes.** The classes of section 6 are the tracked columns at places `0` to `k - 1`, with weights
  `w_i * (1 - s)`, and one more class at place `k`, the number of tracked columns, with weight `s`. With one
  tracked column and no `reasons` the first class has weight 1 and `reasons` is not needed; with several columns
  `reasons` gives `w_i` as before. The counts are `LRM(T, weights)`, keyed as section 6 keys them, with the same
  `K_reason`: so the count of each class is exact and known at plan time, and `--jobs` and `--shard` rebuild the
  same plan. A change of the class at place `k` draws nothing at `256 + c`, so no counter moves.
- **What an untracked change keeps.** Every column. Only the validity window moves: the new version starts where
  the chain says and the previous one ends there. Carried columns are not redrawn. Section 8 reads them as
  the same on every version, a redraw would break a column drawn `given` another and a link on it, columns that
  are constant per entity in the data (a sign-up date, a country) would change, and no statistic says which carried
  columns do change.
- **`init`.** For exactly one tracked column, `init` writes the key when the profile counts fewer changes that move
  the column than the history has. The history has `C = rows - entities` ordinary changes, less one forced
  ending version for each entity that ends, which is no ordinary change: the number of entities the entry's `end`
  ends by the generator's own count (`declared_ended` of its share of every entity), where that `end` names a
  column, and none where it does not. Under an end marker those are the entities that begin on the marker plus
  the changes into it, so an entity that begins on the marker counts. The generator ends only an entity with two
  versions or more: where fewer have them than the share asks, it ends them all, its history has more changes than
  `C`, and the column moves in more than `M` of them, though never in more than without the key. The profile
  counts `M`, the sum of the published sizes of the groups of the column's `transitions`, less the cells into the
  end marker's value. A column's `transitions` cover every change where it moves, those that move several columns
  too (the profile links them as `several = M_a + M_b - k`), so `M` is the changes that move this column and
  `reasons` is not read. `untracked` is `(C - M) / C`, exact, spelled as every share is. It is written only where `C - M` exceeds the
  rounding the release declares, a rounding base and one for each count summed, as `init` reads a histogram against
  the groups of its table elsewhere; and not at all when a group or a cell it needs is withheld, or `C` is 0 or less. Noisy counts are
  read as published. The register gives the share as read from the profile and cites the column's transitions. The
  `reasons` histogram stays unused, with the reason that the column's moves give the share of changes it makes
  when the key is written. Several tracked columns are a follow-up.
- **ADR 0027.** The `u` event of such a change takes `type.values["u"]`. See section 4 of ADR 0027.
- **What does not move.** Nothing changes for an entry without the key, and a profile whose one tracked column
  moves in as many changes as the history has (within the rounding) writes the entry it wrote before.

## Amendment of 2026-11-28: an entity takes a version count its room fits, not the count of its rank

Section 3 gives the version counts to the entities in the order of their room. The entity with the most room
takes the most versions (the rank coupling), so a chain is compressed only where its drawn lengths overrun its
horizon (the compression of section 4). That is a table cut at `until` in its strongest form, a count that follows the room
exactly. A real table lies between: an entity's count is what its history drew, except that the cut at `until` stops
a chain that would run past it. Under the rank coupling a table whose entities start across a long span and whose
counts do not follow the start gave the entities that start first nearly all the long chains. The validity start's
histogram over versions then leaned toward the early years, and the counts' rank correlation with the first start was
close to -1 where the source's was close to 0.

- **The rule: fit.** The multiset of counts is unchanged: the counted layout of `versions`, known at plan time, with
  `c` the largest count. The first starts are drawn as section 4 draws them. Then:
  1. **Capacity.** Each entity's capacity is the versions its own lengths fit before its limit. The limit is
     `until`, or its parent's limit under `parent.lifetime` or a range on the validity columns.
     - It is `1 + max { k <= c - 1 : d_0 + ... + d_(k-1) <= room - 1 - closing }`, where `room` is the limit less
       the first start, and `closing` is 1 under `closeLast` and 0 otherwise. No `k` may qualify, and the capacity
       is then 1.
     - `d_j` is the length section 4 draws for version `j` at position 0 of its `change` path. An entity reads
       lengths past its own count, and that moves no counter, since every version's length has its own position.
  2. **Assignment.** The counts go out from the largest down. Count `k` goes to the entity with capacity `k` or more
     that has no count yet and comes first in the permutation `permute/2(K_fit, E, ·)`. `K_fit` is the key of
     `("sim", sim_id, "gen", exposeId, "versions", "fit")`.
     - When no entity without a count has the capacity, the count goes to the one with the most capacity, a tie to
       the earlier in the permutation. That chain is compressed as section 4 compresses it.
     - The assignment uses exact integers and draws nothing past the permutation.
  3. **The rest is unchanged.** Under `parent.lifetime` or a range the unit cap and pass of the amendment of
     2026-11-24 then apply as before. The compression, the ends, the endings, the tracked changes, `reasons`,
     `untracked` and the projections read the counts as they do now.
- **The gate.** A plan made with this rule records `versionCounts: "fit"` in `plan.json`. The key is present only
  when the plan holds a history with a `versions` shape, so every other plan keeps its bytes and its planDigest. A
  recorded plan without it replays the rank coupling byte for byte, and any other value is refused (`FLX-2102`). The
  bundle and its `H` do not change. The history's plan document says the same (`versionCounts` in its `history`
  member, only for a shaped history of the fit), so every cache that is keyed by a plan's digest holds the rule.
- **The kernel.** A history needs kernel `0.2.0`, and kernel `0.1.0` refuses it before any count is assigned, so no
  plan made under `0.1.0` records the marker.
- **What it keeps.**
  - The versions histogram class for class.
  - The first starts.
  - The lengths, which each entity still draws.
  - A count's relation to the first start, as the cut at `until` makes it: about none where chains are short against
    the span, and close to the source's where the cut binds.
  - Chains are compressed less often than under the rank coupling, since a count goes where it fits.
- **`init`.** It changes nothing: the histogram properties of the validity start, the validity end and `activation`
  are written as before, and the fit makes them hold where the counts do not follow the start.
- **What it costs.**
  - Every new plan of a history with a shape writes new bytes: its golden files are re-pinned, and new vectors pin
    the rule.
  - The plan reads, for each entity, only as far as its room can fit, and orders the entities once.
    - No length is below the shortest the `length` bins give, so an entity fits at most its room less one (and one
      more under `closeLast`) over that length, and never more than `c - 1`. It reads no further, and it stops once
      a length takes it past its room.
    - The lengths are read in blocks over the entities still inside their room, each block twice as long as the one
      before, up to `1 << 13` lengths, and in pieces of at most that many. So what is held at once is bounded whatever
      `c` is, and an entity reads at most about twice the lengths it fits, and one more. A length is held at one unit
      past the room left, and a block is never longer than such lengths can be summed over in 64-bit integers, so
      every sum is exact even for a TIMESTAMP room of thousands of years.
    - Before, every entity read `c - 1` lengths, so a shape with one long count made every entity pay for it: at
      20,000 entities and 200,000 rows with a level of 100,000 versions (`c` = 90,001, TIMESTAMP, lengths of 30 to 90
      days over three years) the plan took 255 s against 0.10 s under the rank coupling.
    - **The budget.** The capacities read at most `W = E * min(c - 1, (until - timeBounds.start - 1 - z) // m)`
      lengths, `m` being the shortest length: `until - timeBounds.start` is the widest room the declared values allow,
      and a block never runs past the furthest reach of an entity still reading. So `W` is known before any start or
      length is drawn. When it is above `min(max(2^24, 512 * N), 2^30)`, the counts are not fitted: they are dealt by
      rank, as a plan without `versionCounts` deals them, and `plan` and `init` say so in a note. The history's member of the
      plan document says `versionCounts: "rank"`, so its generator digest differs from the fit's and from a plan
      without `versionCounts`; `plan.json` keeps `versionCounts: "fit"`, the rule the plan was made under. The fit's
      work stays in proportion to the rows it lays out, never above the ceiling of `2^30` lengths whatever `N` is, and
      no plan is refused for it.
    - **Why 512.** A million entities whose ten-year rooms reach the largest count of 521 with lengths of one to
      fourteen days have `W = 520 * E`; they stay on the fit while `N` is above about `1.02 * E`, that is while they
      hold more than about 1.02 versions an entity on average. The capacities of 100,000 of them take 6 to 9 s. A
      crafted shape, 20,000 entities and 200,000 rows with one long level (`c` = 90,001) on a TIMESTAMP chain, with
      versions of one or two days back to 1900, has `W` = 920,380,000 against a budget of 102,400,000 and is dealt by
      rank, in 0.05 s. The same shape over three years with versions of 30 to 90 days has `W` = 720,000 and stays on
      the fit (0.21 s). A length costs about 174 ns to read for a DATE chain and 310 ns for a TIMESTAMP one, so at the
      budget the fit costs at most about 89 to 159 microseconds for each version row, against about 7.4 for a whole
      plan at a million entities: a smaller `k`, 32 or 64, would keep the fit near the plan's own cost and send more
      long-tailed shapes to rank. The `2^24` floor allows about 3 s (DATE) or 5 s (TIMESTAMP) whatever the rows.
      The `2^30` ceiling caps a crafted shape's fit at `2^30 * 174 ns`, about 3.1 min, for a DATE chain and at
      `2^30 * 310 ns`, about 5.5 min, for a TIMESTAMP one, of one core, whatever `N` is. The million entities above
      (`W` about 5.2e8) stay below it, so the ceiling moves none of them.
    - **Not chosen: a refusal.** Refusing a history whose fit would read more than a fixed `2^28` lengths bounds the
      work too, but a fixed bound refuses plans that 0.13.1 makes in seconds, such as a million entities with a tail
      to 520 versions, and the rank coupling is always there to fall back to. `W` reads the whole window and the
      shortest length, so a window back to 1900 or a length bin from one day sends shapes to rank whose real fit is
      small. Dealing the counts in priority order, reading an entity only as far as the counts offered to it need, is
      the later route to keep more such plans on the fit.
  - A run with workers works the layout out once, in the process that starts them, and hands it to each worker, as
    an association's pairing is. The layouts handed over are the ones the run's own plans' histories returned, each
    under the whole key it was worked out under (the parents' lifetimes of a history that keeps to them included), so
    a layout the process holds for another key is never what a worker is given. A run keeps up to 64 layouts and its
    memos, layouts included, are cleared as it ends, so a long-lived process holds none between runs. What the plan
    stage writes after the run reads the layout the run's result carries, so the layout is worked out once. A run at
    a scale above 1 that refuses for too few child rows runs once more at scale 1, in the same process, to say
    whether the scale is the cause; that run clears the memos as it ends too, but the first run has refused by then
    and only raises, so none of its layouts is worked out again, and the refusal costs one run at scale 1. The
    hand-over is a pickle of the counts (33 MB at a million entities); a memory-mapped counts array is the later
    route for much larger entity counts.
  - At a million entities (about three million rows) with one job, a plan takes about 9% less time than under the
    rank coupling (22.3 s against 24.5 s) and about 3% more peak memory (1.84 GB against 1.78 GB, 58 MB); with 16
    jobs it takes 12.0 s against 38.7 s and 1.56 GB against 1.54 GB. At 100,000 entities the same plan takes 3.05 s
    against 3.41 s and 0.285 GB against 0.273 GB, a residual of 12 MB, which is inside the spread of the rank
    coupling's own runs (0.261 to 0.276 GB). These are the medians of three runs each. The permutation is made in
    numpy arrays (`permute2_ndarray`: the same rounds as `permute2_array`, split and joined in numpy), since its cost
    was large only while its indexes and images were Python integers, a list of a million of each. `permute2_array`
    returns the array's images as a list, so one implementation is pinned by the permutation vectors and by a test
    against the form it replaced.
  - Measured again once the fit kept to its budget, with the same bundle and the medians of three runs: at a million
    entities a plan takes 20.3 s against 24.3 s under the rank coupling of engine 0.13.1, and peaks at 1.794 GB
    against 1.782 GB, 12 MB more; at 100,000 entities it takes 2.82 s against 3.41 s and peaks at 0.279 GB against
    0.262 GB, 17 MB more beside a spread of 16 MB in the rank coupling's own runs. On one engine the gap is larger:
    the same plan dealt by rank peaks 153 MB below the fit at a million entities (1.666 GB against 1.819 GB) and
    9 MB below at 100,000, and the engine's other changes since 0.13.1 lowered both deals by about as much. That
    gap is not memory the plan holds:
    - the fit's own step stays below the peak the run has reached by then, where the rank deal's rooms, a fraction
      for each entity, take that peak about 70 MB higher;
    - both deals reach their peak at the end of the run, while the rows are rendered to text, written and digested,
      and there the traced peak (`tracemalloc`) of both is the same, 1.300 GB;
    - turning off macOS's cache of freed large blocks (`MallocLargeCache=0`) lowers both peaks by about 155 MB and
      leaves the gap at 153 MB.

    So the gap is resident memory beyond what Python and numpy hold at that point. It was not traced to one
    allocation, and it lies outside the fit's step, so no change there would remove it. These figures are from
    macOS, with one job.
  - Where the cut binds, the entities whose drawn lengths are shorter take the longer chains. A table cut at a
    calendar date shows the same lean, so the closed lengths read a little shorter than the drawn ones.
  - A source whose counts follow something other than the cut, such as a cohort that changes more often, is not
    modelled, and `verify` reports it.
- **Not chosen.**
  - A coupling weight between the rank coupling and none, chosen per history against the start's histogram (the
    Iman-Conover pattern). It needs a criterion that also scores lengths, or it matches the histogram by compressing
    chains, and one weight cannot follow a table where the cut binds for some entities and not others.
  - A permutation law weighted by the room (the PermAlgo pattern). It needs a coefficient no profile publishes.
  - Counts that are the renewals each chain fits, as a recurrent-event simulator draws them. That drops the versions
    histogram, which this ADR keeps class for class.

## Amendment of 2026-11-29: a cloned emit's dates may pass the window

Section 11 holds every date inside the window. For an emit that a living clone continues
([ADR 0043](./0043-a-living-clone-runs-a-world-forward-on-a-clock.md)), a declared date range may pass
`timeBounds.end`, so the clone can run past the history's `until`. The clone's reach is the earliest range end or key
room, `plan` prints it, and a step past it is refused. Genesis, the run up to `until`, is unchanged, and so is every
emit that is not cloned.

## Amendment of 2026-12-01: a tracked column whose release withholds some of its moves

Section 13 tracks a candidate column that moves in at least one published change. A release that withholds a cell
or a row of the column's `transitions`, as a disclosure check does where a cell is small, left the column carried:
a withheld row gave its level no way out, so the chain could not leave it, and a table whose moves were all in
withheld cells read as one that never moves. Each later version then kept the column's first value, though the
release says the column moves.

- **A withheld cell.** It is censored, as ADR 0014 section 3 reads any count table: it shares what the published
  cells of its row leave of the row's size `k`. It now also shows that the column moves when that remainder is above
  zero, or when `k` is withheld too, since a withheld cell is unknown, not zero.
- **A withheld row.** A group whose status is not `F` is read as an even move to every level the column can move to:
  every level of the table the column declares but its own, the end marker's value and the levels the contract
  drops. That is the row a product of Dirichlet priors, one for each row, gives a row with no data when every
  hyperparameter is 1 (the default of R's markovchain, `priorDistribution`; Pasanisi, Fu and Bousquet,
  Computational Statistics and Data Analysis 56(9), 2012). The rows keep the table's order. A withheld row is read
  only where a published group of a level a chain can hold shows a move, by a published count or a withheld cell as
  above, to another such level: a move into or out of the end marker's value or a dropped level shows nothing a
  chain can use. A withheld row of a level no chain reaches from the first values is not read. Where the even rows
  could not fit in one bundle file (at least 8 bytes an entry against the loader's 4 MiB, `FLX-3105`), the column is
  carried, so a short profile cannot make `init` build a table quadratic in its levels.
- **Several tracked columns.** Section 6 needs `reasons` when more than one column is tracked. Where the release
  publishes none that gives a tracked column weight, a column that only withheld counts show moving (no published
  count off the diagonal, or a withheld row) is carried, with that reason in the ledger, so the history keeps the
  columns whose moves are published instead of being refused whole. Columns whose moves are published are kept as
  before, and with a readable `reasons` every column is tracked.
- **What it says.** The ledger note of the column's `transitions` names each row read that way, and `init` prints
  the same as a `history tracked column` note. The register cites the `transitions` statistic and marks each row read
  that way assumed, at its own place below the column (`tracked/<i>/transitions/<level>`), which the register's
  longest-prefix match lets decide its numbers. No count is printed.
- **What does not change.** A `transitions` whose every group is withheld still carries the column, since it says
  nothing of any move. The `untracked` share is still not written where a group it sums is withheld. A profile that
  withholds no cell of a tracked column writes the bundle it wrote before, and no recorded plan moves: the reading is
  `init`'s alone.

## Amendment of 2026-12-05: a declared history tracks a foreign key into a reference table

The amendment of 2026-11-24 declared a reference table's keys as the levels of a foreign key the history `init`
infers tracks. A history file (`init --history`) that tracks the same column got no such declaration, so the column
declared no levels and plan refused the bundle (`FLX-3403`, "declares no levels"), though the profile publishes
every key. A private release meets this first: it publishes a catalogue whole and counts no levels for the key.

- **The levels.** A column a declared history's `tracked` names that is a to-one, one-column foreign key into an
  expose the profile releases whole, and that declares no levels of its own, declares that table's keys as its
  levels, at equal weights, with the same reason as an inferred history's. Its `initial` and `transitions` are the
  file's, and plan refuses a level that is no key.
- **What stays.** A key into a table whose keys are not all published, or a column that keeps the levels its profile
  counts (each a key), is written as before. Counted levels a key cannot keep are set aside for a uniform draw, as
  before, so such a column takes the table's keys. The file's numbers stay "declared by --history" and the profile's
  history stays unused.
- **What moves.** A bundle written with a history file that tracks such a foreign key, which plan refused before.
  Every other bundle keeps its bytes, and the generator is unchanged.

## Amendment of 2026-12-05: a tracked column's structural pairs

Profile format 1-6-0 lets a release name the moves of a tracked column that the source rules out (`structural`,
PROFILE-SPEC.md sections 3a and 5). Their cells of `transitions` are zero by the rule, not by a count. The reader
refused the pairs by name until it held those cells at zero; it now reads them.

- **A published group.** An exact group states a structural cell as the count 0 with status `F`, and a noisy one as
  the text `0`, which the reader checks. A cell of 0 takes no weight in section 13's row, so the move is not written.
  The noisy group is read by the rule over its other cells. That rule, the projection of the noisy values onto the
  counts that keep their sum (ADR 0019), never moves mass onto a cell that is zero, so reading the group over all its
  cells gives the same counts, and the reading needs no change.
- **A withheld group.** The amendment of 2026-12-01 reads a withheld row as an even move to every level the column
  can move to. A structural pair takes its target out of that row: the row goes evenly to the moves left.
- **A level never left.** A level every move out of which is structural is one the column does not leave. A chain
  that reaches a level must leave it by a row at its next change, so the bundle cannot hold such a level as a tracked
  one. Where the contract's end marker names it, the level is the ending version's and has no row, as before. Without
  an end marker the column is carried, with a reason that names the level, and no change is drawn from
  the level. The generator is unchanged.
- **The evidence.** A structural cell is published as zero with no noise, so the zero rests on the profiler's check
  of the records against each rule it declares, which the engine cannot make. The privacy section of the evidence
  states that obligation, as it states a noisy history's, whenever a tracked column holds pairs.
- **What does not change.** A profile with no `structural` pairs writes the bundle it wrote before, and no recorded
  plan moves: the reading is `init`'s alone.

## Amendment of 2026-12-23: a rule on a column the history sets

Section 2 refuses an `activation`, tracked or end column that a rule sets. The `activation` column (`FLX-6210`) and the
end column (`FLX-6203`) were held to it, and a tracked column was not: a rule on one was accepted and wrote over the
drawn changes. In a history of 60 entities and 200 versions, a `derive` or a `dependency` that reads only columns an
entity keeps left the tracked column the same across all 140 changes.

A rule of any form that sets the natural entity, the start, the end, the `activation` column or a tracked column is now
`FLX-6210` at plan time, not `FLX-3403` (EXPR-SPEC-2 section 8). A tracked column that is also the end column stays
`FLX-6203`. A rule may read any of them. `init` tracks no column that a rule sets, with a `when` or without, and writes
no `generates` onto a column the history tracks or ends on. A recorded plan that holds such a rule is run as it was
made.

## Amendment of 2026-12-23: an entry dates every read through its link

An `asOf` entry says which version a path through a link reads, whoever's rule the path belongs to. The generator kept
the entries of an emit with its rules, so an emit that had entries and no rule lost them. A rule of another emit that
reached the link in the middle of its path, such as a payment's `invoice.subscription.plan` over an entry of the
invoice, then read the version the invoice's key picked. A `within` date over such a path lay inside the wrong version,
a column every version shares held a value where no version was valid, and a tracked column was refused (`FLX-6106`) with
a message that asked for the entry the bundle had. `fluxsim verify` follows the entries of every emit (section 8), so it
failed the run.

- **The entry stands alone.** An emit with entries and no rule keeps them in its generator plan, as a `rules` member
  with no rule in it, where a rule of another emit reads through one of them. The read is section 8's, with the same
  NULL for a key that is NULL and for a date no version covers. A rule on the emit changes nothing about it.
- **An entry nothing reads through** changes no row. The emit's plan holds nothing of it, and its `generatorDigest` is
  the one it had.
- **Recorded plans.** A new plan with such a read says `linkedRows: "named"`, which the plan digest covers. A
  recorded plan without it replays the read it was made with. Every other plan keeps its bytes.

## Amendment of 2026-12-23: a version's link reads the row its stored key names

Section 6 carries a foreign key other than the parent's: every version stores the key its entity's first version
picked. The reader of a link did not follow it. It worked out the pick on the version's own row, so on a later version
a read through the link reached another row than the stored key names. That held for every reader: a rule of the
history, a rule or a `within` date of another emit that crosses the link, a copy, and a column drawn `given` a column of
the linked row when the column is drawn on each version. `fluxsim verify` joins the written keys, so it failed the run.

- **The read.** A link through a carried key reads, on every version, the row the entity's first version picked. A
  projection takes the value from the version, and a clone's later steps take it from the entity's last one, so both
  follow. The `parent` relationship and a link with a `links` condition were read rightly and do not move.
- **Recorded plans.** The key's entry in the history's generator plan says `linkedRow: "firstVersion"`, and the plan says
  `linkedRows: "named"`, the key of the amendment above, only where something reads through such a link. A recorded
  plan without the key, and a clone of its run, keep the rows they were made with. Every other plan keeps its bytes.

## Amendment of 2026-12-24: `init` writes the history an exact profile publishes

An exact profile, checked before it leaves its owner, withholds the ends of a column few records hold, publishes a
mean beside each number column's histogram, and counts pairs of categorical columns. Each of the three kept `init`
from writing a history, or a part of it. The generator is unchanged.

- **A whole-number key and its mean.** `init` cuts a number column's bins toward its published mean (ADR 0014),
  before anything knows that a history lays the column out, one value for each entity. The amendment of 2026-11-27
  fills a bin to its width, and a cut bin has too little of it: 320 ids counted in bins up to 500 were left 262 values.
  Where the cut bins hold fewer values than the entry has entities, and the published ones hold enough, the key takes
  the published ones. Its mean is then read and not scored, since they do not keep it, and the report says so. Where
  neither holds enough, plan's refusal stands. A key whose cut bins hold its entities keeps them, and its bytes.
- **An open bin of first starts.** A profiler that withholds the earliest start runs the outer bin to the end of its
  ladder, the first instant of the year 1; for the latest start it is the last of the year 9999. Such an edge says
  that there is no published end, not that an entity starts there. `init` cuts it at the window, or at `until`, and
  the bin keeps its count. How the entities spread over the days inside it is not known: they are drawn evenly, and
  the report says so. Any other edge outside the window, and an open bin that lies outside it, leaves the histogram
  unused as before, which the report now names too where the entry is left without a `start`.
- **A history file and the pairs.** `init` draws one column given another from their grouped counts, and chose the
  pairs without a look at the history file. A column that changes between versions cannot be drawn given another, nor
  another given it, and the column of the file's `end` declares levels, so it cannot be drawn given another; plan
  refused the bundle. `init` now writes such a bundle once more without the pairs plan refuses, and their grouped
  counts are unused with that reason. The other pairs stay, one drawn given the column of the `end` among them, and a
  bundle plan takes at once is never written again. The rule is for the pairs within the history's table: a column
  another table draws given a tracked one through a link, and a clique over a tracked column, are refused as before.
  The contract's `lifecycle.endMarker` still gives way to a pair of its column, with the note that says so. A history
  `init` infers is not touched: the amendment of 2026-11-27 carries a candidate that is drawn given another column.
- **What moves.** Bundles that plan refused, or that were written without the history, and a new bundle from a
  profile with an open bin of first starts. Every other bundle keeps its bytes, and no recorded plan moves.

## Amendment of 2026-12-24: `init` writes a bundle where a history made plan refuse the first one

The amendment above settled the pairs within the history's own table. Four cases were left. In each of them plan refused
the bundle `init` wrote, or `init` left out a part of the contract. The generator is unchanged.

- **A date that picks the version.** Where the contract names a table's time column, `init` dates the table's links into
  a history by it (`asOf`, section 13). A profile can publish the days between a parent's date and the same column, and
  `init` wrote a `within` entry too. The version waited for the date and the date for the version, so plan refused the
  bundle as a cycle (`FLX-6208`). The `asOf` entry stays, since it says which version every rule reads, and the pair of
  dates is unused with that reason. This holds for the `asOf` entries of a history file too.
- **The contract's end marker.** `lifecycle.endMarker` gave way to a pair of its column: the history ended no entity on
  the marker, as the contract asks. Now the pair gives way. The bundle is written once more with the column in no pair,
  and where the history cannot end on it then either, the pairs come back and the bundle is the one it was. The same
  holds beside a history file that sets no `end`. A noisy clique that holds the column still keeps it.
- **A tracked column beyond its own table.** Beside a history file, a column of another table is no longer drawn given a
  column the file tracks, and a noisy clique that holds a column the file tracks or ends its entities on is left out.
  Both are done in the second pass alone, so a bundle plan takes at once is never written again.
- **A rule that names no version.** The refusal of a rule's path that reads a differing column with no `asOf` entry
  (`FLX-6106`) names the rule, and `init` says what the contract can name instead, for a `derive` as for a `check`.
- **What moves.** Bundles that plan refused, and a new bundle of a contract whose end marker's column is in a pair: its
  history now ends on the marker. Every other bundle keeps its bytes, and no recorded plan moves.

## Amendment of 2026-12-24: a parent's condition reads what its versions hold alike

Section 2 gives a history's `parent` the `parentWhen` and `minChildren` of a `counts` entry. When the parent is a history
too and the relationship names the parent's entity, one parent has several rows, one for each version. The layout read
the condition on each of them, and one that met it was enough, so a parent could hold entities although its latest
version did not meet the condition. `verify` had no line for either key, on any parent.

- **The refusal.** A new plan refuses (`FLX-3403`) a `parentWhen` that reads a column in which the versions of one parent
  can differ, unless the relationship references the key of one version. It is the test `parent.lifetime` already has.
  An entity has no date of its own that would pick a version of its parent, so no `asOf` entry helps, and "the latest
  version" would be a rule that no bundle asks for and that would move the rows of every such bundle.
- **The lines.** `fluxsim verify` adds `history:min_children`, the eligible parents with at least `minChildren` entities,
  and `history:parent_when`, the other parents with none. Both are enforced. They count by the key the relationship
  references: all versions of a parent together under the entity's key, each version under the key of one version. Where
  the parent table is hidden the two lines are listed as not scored, and every other rule is scored.
- **Recorded plans.** They are related without this refusal, as they are without the others of section 8, and keep their
  rows and digests. `verify` counts a parent of such a run as eligible when any one of its versions meets the condition,
  as the run was laid out, and the two lines say so.
- **Not covered.** An expected-count hook of a generator plugin is given the row of each version. The engine cannot know
  which of its columns the hook reads, so it refuses nothing there.

## Amendment of 2026-12-25: under `closeLast` the end value and a closed end go together

Section 5 closes the last version of an entity that ended under `closeLast`, writes `value` on it, and lets `value` appear
nowhere else. `verify` failed an entity whose last version was closed without the value, and passed one whose last version
carried the value and was open. No other line caught that row.

- **`history:one_current`.** With `end.column` and `end.value`, an entity has ended when its last version carries `value`,
  and under `closeLast` that version is then closed. Under `closeLast`, `history:one_current` fails an entity whose last
  version carries `value` and is open, and one whose last version is closed and does not carry it.
- **`history:within_parent`.** An entity whose parent ended by `until` has ended: under `closeLast` its last version is
  closed, and under `finalVersion` its last version carries `value`, whether that version is closed or not. This says what
  the line checks already.
- **What moves.** No row, plan or digest. The engine always writes both, so a right run passes as before, and rows changed
  after `apply` are refused by the run's digest before a line is read. The line guards the layout itself.

## Amendment of 2026-12-27: bins without a range move with the scale

`--scale` moved the bins of a key column beside its range and left bins that stand alone. `init` writes a foreign
key so, over the span of its parent's key, when the profile gives neither its values nor the children per parent.
Above 1 its children then named the first part of the parents only, below 1 one parent took every value past the
last, and `verify` passed. A key with bins alone was refused above 1 (`FLX-3403`).

- **A foreign key** of one column with bins and no range moves as the span of the key it references moves, and only
  then. The span is the key's first and last value, read as the bundle declares it and as the run holds it after all
  the scale did: a range, rows counted from 1 or added up from `conditions`, the rows a parent keeps under
  `scaleFloors`. Each edge goes to the same place in the new span, so children that named the last third
  of the parents still do. Where the span grew by the scale itself, the rows are those the same bins beside the
  parent's range give. Bins beside a range of the child's own move from that range's first value instead, so a child
  that names a part of its parents can differ with and without one.
- **Bins no row is drawn from** stay, and nothing is said of them: those of a foreign key into a history's natural
  entity or into a key that is itself a foreign key, of one that is part of a key or a side of a bridge, and of a
  column a projection takes from its history, `before` and `after` included. A foreign key to a version's own key reads
  its bins, and so does a column an events or a periodic emit draws itself.
- **A key** of one column with bins and no range, a history's natural entity included, grows above 1 where its bins
  no longer hold its rows or entities. One that still holds them stays, and so does what references it: `init`
  spans the key of an events or a periodic emit to 1,000,000,000, which no scale has to move.
- **The key of a snapshot** (ADR 0027 section 3) is as it was: its bins without a range stay, a range is scaled as any
  key's is, and one that declares nothing counts its rows. Its children follow that declaration, but only when the key
  of its history moves too. With bins and no range such a bundle is refused above 1 where the bins no longer hold the
  rows (`FLX-3403`), and `verify` fails, above 1 as well as below, when children name keys the history does not hold.
  Its rows are its history's, and a history fills a bin that is full and moves on, so a second declaration of the
  history's key does not lay out the same keys. The natural key of a history that has a snapshot does not grow either.
- **Below 1** a bin whose edges meet keeps its place, one step wide, so a heavy bin of few values stays where it is.
  Neighbours that are one step wide each and leave no room are one bin with both weights. A foreign key declares no draw
  only where its parent holds one key. Where the parent held one key and holds more above 1, the bins lie over all of
  them. Bins beside a range are refused there (`FLX-3405`); bins alone never were.
- **What stays.** A foreign key, or a key, that a `counts` entry of a child table is `given` (ADR 0037 decision 4). The entry
  lists its weights by the texts of the bins' edges, so moved bins would refuse the plan (`FLX-3403`). `plan` and
  `verify` print a note for such a foreign key.
- **The marker.** A plan in which some bins moved writes `scaleBins: "moved"`, beside `scaleFloors` above. A recorded plan
  without it replays with the bins where the bundle declares them, so its rows keep their bytes, and `verify` prints
  a note for each foreign key such a run left behind. Any other value is `FLX-2102`.
- **What moves.** Only a fresh plan at a scale other than 1 of a bundle with such a column. A living clone starts from a
  recorded run, so one made at a scale before keeps what that run holds, and is corrected by making it again.
