### Fixed

- `fluxsim init` writes a bundle where the contract dates a table by a column (`defaultAggTimeDimension`), a link of the
  table goes to a history, and the profile publishes the days between a date of the linked row and the same column. It
  wrote both an `asOf` and a `within` entry on the column, which the plan refuses as a cycle, and exited 1. The `asOf`
  entry stays, and the pair of dates is listed as unused with the reason.
- `fluxsim init` ends a history on the contract's `lifecycle.endMarker` also where the profile counts the marker's column
  by another column of the table, or another column by it. It left the marker out, with a note, so no entity ended on
  it. The pairs of the column are now left out and listed as unused. **A new bundle from such a profile differs from
  the one written before**; a contract without an end marker gives the same bundle. A table of change
  events then gets a delete for each entity that ends, so its events are the ones the history makes: a profile that
  counts one event for each version is met exactly, where 0.21.0 made an update of every delete. **A profile that passed
  `fluxsim verify` with 0.21.0 can fail it now**, on the `levelHistogram` of the op column, when it counts many more
  events than the history has versions. The run has one event for each version, and a source also sends updates that
  change no tracked column. `fluxsim init` now says so, see below.
- `fluxsim init` says before a run is made when the inserts, updates and deletes of a table of change events will lie
  further from the profile than the tolerance it writes. It says whether `fluxsim verify` will fail a run at the
  bundle's own size, or can fail a larger one: the allowance for sampling shrinks as a run grows, and this difference
  does not. It gives both counts and the value of the tolerance that covers the difference, with its place in
  `simulation.flux.yml`. Before that it says what to look at first, such as updates that change no tracked column, which
  a run does not hold. The bundle is the same as before. It says nothing where only the plan can count the events: when
  the entry has a `when`, which `init` writes for some histories that end no entity, or when the history keeps to its
  parent's lifetime.
- `fluxsim init` keeps the events to the ops the contract declares. Where a run would make one the op column does not
  declare, such as a `d` for `enum('c','u')` beside a history that ends entities, it wrote the value all the same, and
  `fluxsim verify` refused the column with `FLX-5005`. The `events` entry now has an `on` with the declared ops, also in
  a history file whose entry has no `on`, and `init` says that it set it. **A new bundle from such a contract differs
  from the one written before.** When a history ends its entities by a final version, the change into that version is
  the `d`, so without `d` it is in the history and in no event. `init` says so, with the number of such changes unless
  a parent's lifetime decides it.
- `fluxsim init --history` no longer ends in a refusal of its own bundle where a column of another table is counted by a
  column the file tracks, through a link, or where a noisy release holds such a column in a clique. The statistic is
  listed as unused with the reason.
- A lifetime whose end can only fall after the year 9999 is refused with its code (`FLX-6204`) and what to change. The
  commands ended in `year 10000 is out of range`, without a code.
- The refusal of a rule that reads a column which differs between the versions of an entity (`FLX-6106`) names the rule.
  `fluxsim init` adds which time column the contract can name, for a `derive` as it did for a `check`.
