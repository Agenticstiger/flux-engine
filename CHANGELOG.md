# Changelog

What changed in the **flux-sim-engine package**, release by release, and in
**flux-stats**, which is released with it from the same tag (ADR 0009, amended).

This is not `GOLDEN-CHANGELOG.md`, which sits beside it at the repository
root and records something else entirely: every deliberate move of a pinned
digest or golden baseline. The two are easy to confuse and answer different
questions. Ask `GOLDEN-CHANGELOG.md` why a digest changed. Ask this file what
a given released version contains.

`scripts/release_guard.py` refuses a tag whose version has no `## X.Y.Z`
section here, so the entry lands in the same pull request as the version
bump and is reviewed like any other change. See `docs/RELEASING.md`.

Versions here are **package** versions. They are not `KERNEL_VERSION`,
`SEED_TREE_VERSION` or `TRACE_VERSION`, which version normative engine
behaviour, are hashed into `inputDigest`, and never move as part of cutting
a release.

Headings follow `## X.Y.Z - YYYY-MM-DD`.

A change that is not released yet is a file under `changes/` (see `changes/README.md`), and
`## Unreleased` holds what was written here before that. The release pull request folds both into the
new release's section.

## Unreleased

## 0.21.0 - 2026-12-24

A minor release. A string column can hold plausible text: the new `text` key of a Simulation gives it a formatter of a
pinned Faker (the `text` extra), and the same bundle still writes the same bytes at any `--jobs`. A FLUX-side `check`
can generate the column it names. `fluxsim verify` checks more: that every key the contract keeps unique is unique in
its table, and the statistics a fidelity block declares over a relationship's joined rows, which `fluxsim init` now
writes into the block. It exits 1 when it could not make a check of the run, where it said so and exited 0.
`fluxsim plan` and `fluxsim run` say when the pinned profile was coarsened or distorted, and the scorecard of a run
from such a profile says it too (format 1-8-0). `fluxsim init` writes a bundle in many cases where it refused its own,
and writes the history of a table whose entity key is a whole number. Fixed in the generator: a row reads the linked
row its stored key names, and the version valid on its date, in three cases where it read another one and `verify`
failed the run. Fixed for living clones: `clone export` writes a clone in which several event streams read one history
and one of them lags, and gives each version a value of its own for every unique key; an entry that could stop a clone
at a tick is refused, and a clone that one has stopped can go on. Upgrading: a pipeline that was green can turn red,
since `fluxsim verify` and `fluxsim ship` now exit 1 for a run whose checks could not all be made and for one that
repeats a unique key; verify recorded runs again, since one that `verify` of 0.20.0 failed can pass too. A run from a
coarsened or distorted profile gets a scorecard of format 1-8-0 when it is verified or shipped again. A bundle that
0.20.0 planned can be refused: a read of a table with a history that does not say which version it means (`FLX-6106`);
a rule that sets a column a history tracks (`FLX-6210`); a generator plugin on a table whose rows a history makes
(`FLX-3105`); a history whose key is a foreign key too, a rule that reads on through a projected table, and a
continued history with a unique key that cannot go on (`FLX-3403`); one `id` for an invariant and a FLUX-side rule of
a table that a run counts (`FLX-6201`). Each message says what to change. A new plan can give other rows than 0.20.0
where a row read the wrong linked row, and `fluxsim init` can write another bundle from the same contract and profile.
Make a clone's export again, into a new folder, when its history has a second unique key; plan a bundle again whose
binding location carries a percent-encoded credential, to take it out of the dataset names in its lineage events and
in `column-provenance.json`; `--trust-owner-key` refuses a key that identifies no owner (`FLX-5046`); a sink or clone
option given twice is a usage error. The model-assisted mode is still in no release: no command reaches it, and
`fidelity: agentic` is refused. Recorded plans replay to the digests they recorded.

### Added

- A string column can hold plausible text from a pinned Faker. List the column under the new `text`
  key of a Simulation, with one of 25 formatters (`name`, `street_address`, `sentence` and others)
  and an exact share for each locale. Each value depends on its row alone, so any `--jobs` or
  `--shard` writes the same bytes, on every Python version. A history repeats an entity's text on
  its versions, and a clone goes on writing it. A bundle without the key keeps every byte. Kernel
  0.2.0 only (ADR 0030, KERNEL-SPEC-2 section 6.5).
- The `[text]` extra installs `faker==40.54.0`. A run of a bundle with text cells under another
  Faker, or under none, is refused with `FLX-3423`.
- `FLX-3424` refuses a text value that does not fit its column, and names the row.
- `fluxsim verify` and `fluxsim ship` compare the statistics a fidelity block declares over a relationship (`relationships`,
  with its `rules` and `expressions`) with the pinned profile's. Each is counted on the run's joined rows, the child rows
  that find their parent row, and compared as a column's histogram is. Until now every such statistic was recorded as
  outside, so a block that declared one could never pass. `verify` also notes how many rows a statistic leaves out, and
  why, beside what the profile counted.
- A statistic over a relationship that has no one answer is refused, which fails the check: the parent repeats a key or
  keeps versions under it, the rule is a dependency or a summary over child rows, or the run did not write a table or a
  column it reads.
- `export_outcomes` and `import_outcomes` in the unpublished `flux-engine-agentic` distribution move
  the recorded outcomes of a model-assisted clone to another machine in a folder, where the clone is
  replayed to the same head with no model and no network. An import needs the head from the caller,
  refuses an outcome or an entry that is not the one the leaves bind, naming its tick, and
  is for a replay only. The result says what the folder holds that may be private.
  `docs/spec/OUTCOMES-FOLDER-SPEC.md` has the format and what an import cannot prove.
- `FLX-4124` (a folder of a clone's outcomes cannot be written, or does not hold what it says).
- A FLUX-side `check` in a Simulation generates a column: `generates` names it, as a FLUX setting does for a contract's
  check, with `target` and `distribution` beside it. A date can be drawn between two dates several links away
  (`account.customer.since`), and a number up to `EXTRACT(DAY FROM ...)`, which a contract cannot write. It was refused
  with `FLX-6210`. A bounds form, and any form that reads a link, needs kernel 0.2.0.
- `fluxsim plan` and `fluxsim run` name the tier of the pinned profile in one line when it is not `full`, in the words
  `fluxsim init` uses: `profile tier: distorted (3 columns transformed by scale, shift, permute)`. Until now only
  `init` and `verify` said that a profile had been coarsened or distorted before its release.
- `fluxsim verify` says how far the published figures of a scaled column lie from the measured ones, as the profile
  states it: the widest band of the column's statistics (`under2`, `2to5` or `5andOver`), on the column's `transform`
  line and as `distortion` in `--json`. `fluxsim init --json` holds it too. Plans, digests, rows, scores and scorecards
  do not change.
- The scorecard of a run that pins a coarse or distorted profile says so: format `1-8-0` adds the `confidentiality`
  member, with the profile's tier and, for each scaled column, the widest distortion band the profile states for it
  (`under2`, `2to5` or `5andOver`). `fluxsim ship` packs the scorecard, so whoever is given the evidence pack can read
  how far the figures behind the run were moved. The scores do not change.
  **Upgrading:** the bytes of `scorecard.json` change only for a coarse or distorted run that is verified or shipped
  again. Every other scorecard keeps its format number and its bytes.

### Changed

- Runs that passed `fluxsim verify` with 0.20.0 or earlier and fail now, with exit 1 and a line that names the table and
  the columns:
  - an export of a clone whose history gained versions, when it repeats a key. One made by 0.19.0 or earlier repeats the
    surrogate key, and one made by 0.20.0 or earlier repeats any other `primary` or `unique` key of the history, since
    `fluxsim clone export` copied it from the version before: make the export again.
  - any other run whose contract declares FLUID 0.7.7 and a `primary` or `unique` entity, and whose rows repeat that key
    in a table generated from statistics or by a plugin, or in a reference expose. Generation lays such a key out so
    that none repeats, and one form is known where it did not: a table with a `history` whose key is a foreign key too,
    which `fluxsim plan` refuses now.
- `verify` says how many rows repeat a key that nothing holds, with `not enforced`, and such a run passes as before.
  Those are the keys of a table with no `fidelity` block, whose rows are the run's moments, and a key with a column that
  a history or a projection of one sets: a version's dates, the natural key every version of an entity shares, and
  the values an event or a period copies. A snapshot has one row for each entity, so it is held to
  the keys that include the entity or a key its history holds, and to no other.
- `fluxsim verify` prints how many of the keys are unique (`integrity keys: 6 of 6 unique`), and its JSON result lists
  them under `integrity.keys`.
- `fluxsim init` declares the statistics over a relationship's joined rows that it writes a rule's `target` or draw from
  (profile format `1-8-0`) in the child's `fidelity.relationships`, each with the default tolerance, so `fluxsim verify`
  compares the run with them. A run of a bundle written from such a profile can therefore fail `verify` where it passed
  before: a run draws one difference or ratio for every parent alike, cuts it to the rule's bounds, and draws a row that
  violates the rule or is not covered by it from the column's own statistics. So its histogram is outside where the difference is
  commonly a large share of the parent's value, or where many rows are of the last two kinds. `init` says so, and the how-to on
  scoring a run says what to do. A statistic that `verify` would refuse whatever the run holds is left out, and `init` prints it with
  the reason. A committed slice cannot answer such a block (`FLX-5039`); the reference page on `init` says how to take the
  entry out. A profile without these statistics gives the same bundle as before.
- `fluxsim plan`, `fluxsim clone start` and every command that plans a bundle (`run`, `apply` without `--run-id`,
  `clone try`, `clone up`) refuse (`FLX-3403`) a continued history with a unique key that cannot go on past its recorded
  rows, and an events emit that reads another unique key of its history. A key can go on when it is a STRING or UUID
  identifier, or an INT with no declared range or bins. The message names the column. Declare the key so, or take the
  `unique` entity off it. A clone that was started before still resumes and verifies, and `fluxsim clone export` refuses
  it with the same message. A short STRING key has room for a limited number of rows, and an export whose versions run
  past it is refused, as it is for the surrogate key.
- An invariant and a FLUX-side rule of one table may no longer share an `id` where a run counts the rows of both by it
  (`FLX-6201`): a bounds form that generates its column, or a rule generated at a target share of violating rows. The
  receipt and the evidence gave one count for the two. Change one of the two ids; the FLUX-side one moves no contract
  digest. A recorded plan that holds such a pair still replays.
- `--sink-opt` of `fluxsim run` and `fluxsim apply`, and `--to-opt` of `fluxsim clone up` and `fluxsim clone resume`,
  take each key once. A key given twice is a usage error (exit status 2) that says which two options repeat it. It names
  the key when it is shaped like an option's, and never prints a value. The last value used to win without a word.
  **Upgrading:** a command line that gives one key twice stops now. Keep the value you mean.
- Importing `flux_engine.engine` no longer imports `verify` and `ship`; their first call does. The import takes about a
  tenth of a second less.
- `fluxsim verify` exits 1 when it cannot read what the run's own bundle declares, with the code of the refusal, as
  `fluxsim ship` does. This happens when the bundle is the one the run was made from and holds an entry this version of
  the engine refuses. `verify` used to exit 0 with the line `checks: not run`, although it had checked none of the
  rules, relationships and ranges, and `--update-golden` recorded a baseline. The other legs still run and are reported;
  a bundle that declares `consumers` is refused before them, as it was.
  **Upgrading:** a pipeline that verifies runs an earlier version recorded can turn red. Verify such a run with the
  version that recorded it, which the message names, or correct the bundle and plan again.
- `fluxsim verify` exits 1 when the checks of one table could not be made: a rule this version of the engine refuses,
  rows it cannot read, or a table the Simulation emits and the run lacks. When nothing else fails, the code is the
  refusal's own, or `FLX-8001` for rows. Every other table is still checked and reported. `verify` used to exit 0 with the line
  `checks: not run`, and `--update-golden` recorded a baseline. `fluxsim ship`, which packed such a run without saying
  so, now packs nothing, exits 1 and names the table as withheld. A check left out by design, such as one that reads a
  hidden table or a hidden column, still fails nothing, and for a run it packs `ship` now prints its `checks: not run`
  line as `verify` does.
  The date facts of a table whose rules read a hidden column are now scored; they were left out with the rules.
  **Upgrading:** a pipeline that verifies or ships runs an earlier version recorded can turn red. Verify such a run with
  the version that recorded it, or correct the bundle and plan again.

### Fixed

- `fluxsim verify` counts each row of a column with several `derive` rules and a link's sentinel in one line only: that of the
  first rule that covers it, or the sentinel's when that rule is the copy and the link reaches no row. It counted a row an
  earlier rule sets under the sentinel as well, so a right run failed. An earlier rule that reads the link without being a
  plain copy, such as `COALESCE(account.score, 0)`, was taken for the copy: its rows without a link were in no line of its own,
  and one that held the sentinel instead of its value passed. No plan, row or digest changes, and a column with one
  `derive` rule that is a plain copy, or that reads no link, reads as before.
- When the plan refuses one of the histories `init` writes, `init` leaves out that history
  alone, says why in its report and checks the bundle again. It wrote the bundle without any
  history, and without any projection, whichever one was refused. A history that is refused loses
  its projections first, and a projection that is refused goes alone. A refusal that names neither
  a history nor a projection still leaves out all of them.
- With `--window`, `init` exited 1 when the plan refused one history or projection. It now leaves
  it out when the plan refuses the same one by name without the window. A refusal that only the
  window causes is still reported, and nothing is written.
- `flux_engine.clone.start_clone` checks that its `agentic` argument has the methods of a driver before it reads the run or
  makes the clone directory, and raises `TypeError` naming the ones it lacks. A value with none of them, such as a text,
  raised `AttributeError` and left a clone directory with no tick behind.
- A rule that sets a tracked column of a history is refused by `validate` and `plan`
  (`FLX-6210`), as ADR 0017 and the how-to on histories already said. A `dependency` or a
  `derive` onto such a column wrote over the drawn changes with no message, so a change between
  two versions could change nothing. Stop tracking the column, or let the rule read it and set
  another. A recorded plan that holds such a rule still replays.
- `init` no longer tracks a column that a `derive` with a `when` or an `aggregate` sets: it
  carries the column, and its report says so.
- `init` no longer writes `generates` onto a column that a history of the bundle tracks or ends on.
  A statistic over joined rows could ask for it, and the rule wrote over the drawn changes. The
  statistic is now unused, with the reason.
- `fluxsim verify` and `fluxsim ship` check that every key the contract keeps unique is unique in its table. They
  checked only the key another table points to, so a repeated primary key passed in a table nothing points to and in a
  table with versions. The check reads the whole column of the key: on a table of 1.2 million rows with a STRING key
  `verify` takes 7.4 s of processor time where it took 4.9 s; with an INT key the difference was too small to measure.
- Reading a running clone's `live.json` or `control.json` while it is being replaced no longer refuses it as a file with
  more than one name. The reader opens the file again and checks it from the start, five times at most, and then refuses
  it as replaced. A paused clone could be reported as running when its `live.json` was refused this way, and a clone
  started with `detach=True` could show no `live.json` just after it started. A file with a second name (a hard link) is
  still refused at once.
- `fluxsim plan` and `fluxsim validate` refuse a generator plugin on a table that declares a `history` (`FLX-3105`, naming the
  columns). The plugin's values replaced the validity dates, so versions could overlap, and the columns a history keeps the
  same on every version of an entity. `fluxsim verify` could pass such a run: it compares the dates only for a table with a
  `fidelity` block, and it does not compare the columns kept the same. Leave the plugin off a table that has a history. A
  plan recorded earlier still applies and replays as it was made; `fluxsim run` plans the bundle again and is refused. This
  closes the known issue of 0.20.0.
- `fluxsim plan` and `fluxsim validate` refuse a generator plugin on a table made from a history by a `snapshots`, `events` or
  `periods` entry (`FLX-3105`, naming the history and the columns). The rows of such a table follow from the history. On a
  snapshot the plugin's values were never used, while the plan recorded the plugin for the table; an `events` or `periods`
  table with any row passed `validate` and stopped `plan` with `FLX-3402`. Leave the plugin off such a table. A plan recorded
  earlier still applies and replays as it was made.
- `fluxsim init` no longer refuses its own bundle (`FLX-6210`) for a small table when a profile publishes both a column's
  histogram and the joined-row histogram a rule draws that column from. The column's rows are then not allocated exactly.
- `fluxsim init` takes a rule's `target` from the first relationship whose joined rows publish its share. When two
  relationships published one, the last silently replaced the first.
- `fluxsim init` no longer refuses its own bundle (`FLX-6210`, `FLX-3402`, `FLX-3403`) when a joined-row histogram would have a
  rule draw a column that another statistic ties: a grouped statistic, to another column of its table, to a column of a linked
  table, or to a linked row while the rule's band allows violations; the number of a row's children, which is drawn given the
  column; or the table's copula. The column keeps that tie, and the ledger names the histogram as unused with the reason.
- `fluxsim clone export` writes a clone in which several events emits read one history and one of them has a `lag`. It
  refused almost every such clone, saying that the streams do not agree on the versions of the history. The export now
  holds the changes that every one of these streams has recorded. An event about a later change is left out of its
  table, and the report counts such events for each stream and names the stream that is behind: a line
  `events left out of ...` in the text, `eventsLeftOut` in the JSON document. The clone keeps them, and an export of a
  later tick has them. The export of a clone with one events emit for each history is as before.
- `fluxsim clone export` gives each version the clone added its own value of every key its contract keeps unique. It did
  so for the surrogate key only, so a history with a `unique` entity beside its primary one repeated that key from the
  version before. The value goes on from the column's layout, as the surrogate key does. Make an existing export of such
  a clone again, into a new folder.
- `fluxsim clone gc` no longer keeps an expired fork as `running: a writer holds its lock` when a status check, such as the
  one the terminal view makes every second, looks at the fork at that instant. It waits such a check out, for up to a second. A
  clone that does run is still kept, and told at once, so a sweep over many running clones takes no longer.
- Two more entries are refused when they could take an entity of a clone past 4,096 steps in one tick: a row of `transitions`,
  which can send an entity to a short dwell more often, and a value below 1000 on `end.hazardPerYear`, under which an entity goes
  on that would have ended. Such an entry was accepted, and the clone could then stop with `FLX-3406` at a tick no
  `fluxsim clone resume` got past. Both are refused only where an entity that stayed in the shortest dwell would be expected to take more than
  3,615 steps in what one tick can read, the longest lag among it: with a daily tick and lags of up to 7 days that is a dwell
  under 3.2 minutes. A rate that an earlier version took and this one refuses counts as such a dwell. The bundle's own row, and a value of 1000 or more, are always taken, and so is a row of a column that
  no dwell, no hazard and no other open parameter reads.
- A clone that such an entry has already stopped can go on, and the message of that `FLX-3406` says how: give each group the
  bundle's own row, or 1000, with `fluxsim clone entry add`, or fork the clone at the tick before the entry's.
- An entry on a clone's `dwell.rate` is refused when it could take an entity past 4,096 steps in one tick. Such an entry was
  accepted when it was inside `times`, and the clone then stopped with `FLX-3406` at a tick no `fluxsim clone resume` got past.
  The refusal names the largest multiplier the group can take, and it holds for a person's entry and for a model's. It
  counts the whole days a tick reads when records are dates, the longest lag of the events, every step before the first
  record, and the steps an entity can take in other levels. No group can be sped up where
  the shortest dwell of any level alone gives more than 3,615 expected steps over the tick and the longest lag: with a daily
  tick and lags of up to 7 days that is a dwell under 3.2 minutes.
- A clone that is already stopped this way can go on, and the message of that `FLX-3406` says how. Give each group the entry
  sped up a lower multiplier with `fluxsim clone entry add` (1000 is the bundle's own rate): it takes effect from the tick
  that was refused. If a lag held back steps drawn before that tick and it is still refused, fork the clone at the tick before
  the fast entry's with `fluxsim clone fork --at` and go on from the fork, or start the clone again when that entry is of tick 1.
- `fluxsim verify` counts, under the line `link:<relationship>` of a `links` condition, every row whose key names a row
  of the target. Where the link has an `asOf` entry too, it left out a row whose key it holds and for whose date no
  version is valid, so a run that had left such a key on a row the condition excludes could pass. Every run `fluxsim`
  is known to write clears the key by the condition alone, so its result does not change; only the count can grow. No
  plan, row or digest changes.
- `fluxsim plan` refuses (`FLX-6106`) a path into a table with a `history` that does not say which version it reads: a
  `within` date over such a link, and a rule or a `within` date that goes on through it to a further table, when the
  versions of one entity can differ in what is read there (the lifetime's start or end, or the key of the further
  link). The message names the link and the `asOf` entry to declare. Where a `within` entry sets the only date of the
  table, an `asOf` entry on that date would go in a circle: leave the `duration` out of the parent's history instead.
  The run read the version the row's key picked and `fluxsim verify` the first one, so `verify` could pass a run that
  broke the date and fail one that was right. This closes the known issue of 0.20.0 about a `within` date without an
  `asOf` entry, and the one about a rule that reads a further table through a history whose link a `links` condition
  decides per version. No entry is needed where the declarations show that every version holds the same, or where the
  link names a version by its own key. **A bundle that 0.20.0 planned can be refused now.** A recorded plan runs and
  replays as before; do not trust a `verify` of such a run.
- `fluxsim plan` refuses (`FLX-6106`) a `check` that sets no column when it reads a column that the versions of one
  entity can differ in, with no `asOf` entry for the link. It was accepted, while a rule that sets a column from the
  same path was refused. `fluxsim verify` counted such a check on the first version of each entity, and a contract's
  `check` with a band passed or failed on that count. **A bundle that 0.20.0 planned can be refused now**; declare the
  `asOf` entry, and the check is counted on the version valid on the row's date. A table with no date column cannot
  declare one: give it a date column, or take the check out of the contract. A recorded plan runs and replays.
- `fluxsim plan` refuses (`FLX-6106`) the same read inside a window over siblings, such as
  `FIRST_VALUE(subscription.plan) OVER (PARTITION BY customer ORDER BY id)`. A FLUX-side `derive` with one
  set its column from the versions the keys picked.
- `fluxsim plan` refuses (`FLX-3403`) a history with `parent.lifetime: true` whose parent is a history too, when the
  versions of the parent can differ in the lifetime because a `duration` draws its end or a `within` entry sets a date
  of it. `fluxsim verify` could fail a right run there, on the line `history:within_parent`. This closes that known
  issue of 0.20.0. Leave the `duration` out: the end is then drawn once for an entity.
- `fluxsim plan` refuses (`FLX-3402`) a column drawn `given` a column of a linked table with a `history`, when the
  versions of one entity can differ in it: a dependency sets it from a column the history tracks, or it is the
  history's end column. The draw read the version the key picked, with an `asOf` entry on the link as without one.
- `fluxsim init` writes neither such a `within` date nor such a `given`, keeps the history, and lists the statistic
  under `unused` with the reason. It wrote both before.
- `fluxsim init` exits 1 for a contract with such a `check`, where the table that holds the link names no
  `defaultAggTimeDimension`: it has no date for the `asOf` entry. The message names the rule and the link, and says to
  name a date or timestamp column of the table there, or to take the rule out of the contract.
- A run follows the `asOf` entry of a table that has no rule of its own. Where another table read through that link, such
  as a payment that reads `invoice.subscription`, the run read the version the row's key picked, not the one valid on
  the date, and `fluxsim verify` failed it. `fluxsim plan` also refused such a read of a tracked column (`FLX-6106`) and
  asked for the entry the bundle had. This closes the known issue of 0.20.0, and the `check` it advised is no longer
  needed. A required column that such a read sets is refused at `plan` where a date finds no version (`FLX-3202`). A new
  plan with such a read can give other rows than 0.20.0 and says `linkedRows: "named"`; a recorded
  plan without the key replays the rows it was made with (ADR 0017).
- A rule, a copy, a `within` date or a column drawn `given` a linked row's column reads the row the stored key names, where
  the link leaves a table with a history through a foreign key that is not its `parent`. Every version of an entity
  stores the key its first version picked, but a later version read the row of another pick, and `fluxsim verify` failed
  the run. 0.20.0 and earlier do this. Clones, snapshots and change events that take the value from a version follow. A
  new plan with such a read can give other rows than 0.20.0 and says `linkedRows: "named"` too; a recorded plan without the
  key, and a clone of its run, keep their rows (ADR 0017).
- A rule, a copy or a `within` date reads the row the stored key names, where a contract `dependency` sets the foreign key.
  The dependency gives every row of a value the same key, but the link read the row another pick named: over a branch
  that a genre decides, `derive: branch_code, expr: branch.code` was right on one row in five, and `fluxsim verify`
  failed the run. 0.20.0 and earlier do this. A new plan with such a read can give other rows than 0.20.0 and says
  `linkedRows: "named"`. A recorded plan without the key, and a clone of its run, keep their rows (ADR 0022).
- `fluxsim plan` refuses a rule of another table that reads on through a snapshot or a table of change events, over a link
  whose key the projection sets (`FLX-3403`). An audit that read `change.subscription.status` got the value of another
  subscription than the event names, on nearly every row, and `fluxsim verify` failed the run. The refusal names the rule,
  the path and the key, and says what to read instead: the projected table holds its version's values under the
  history's own names. A column of the projected table drawn `given` a column over such a link, or a foreign key it
  copies through one, is refused too. The first followed another row's level, and `verify` did not see it. A bundle that declares such a link and reads nothing through it plans as before, and a
  recorded plan replays as it was made (ADR 0027).
- `fluxsim init` writes a bundle for a contract `derive` whose `percent` band lets some rows violate it when it cannot work out
  the rule's bounds, as for a number that copies a parent's column or a text the profile says nothing of. It refused its own
  bundle (`FLX-6205`), because it left the column nothing to draw those rows from. The column now keeps its own bins or
  levels for the rows that violate the rule, and the summary says so. Where a column of a table it writes has none, `init` names
  it and what the profile lacks. A kept draw also counts as a declared column, so a table `init` left out for declaring none is now
  written, or named in that message.
- `fluxsim init` no longer refuses its own bundle when a joined-row histogram (profile format `1-8-0`) would have a
  rule draw a column the engine cannot draw there: one with NULLs under a rule that allows no violation, one that a
  date statistic, a dependency, a `derive` or a copy already sets, a key, a column in a circle of rules, and a date
  read over an `asOf` link among others. When the plan refuses a bundle and accepts it without such draws, `init`
  leaves out those it refuses and keeps the rest. The ledger lists each histogram left out as unused, with the plan's
  reason. The report names the rule such a draw would have kept, since `fluxsim verify` fails a run in which more rows
  break it than it allows. This comes before a projection or a history is left out, and works with `--history` and
  `--window` too. Where such a draw makes a parent's lifetime differ between the versions of an entity, or the column
  that another one is drawn `given`, the date or the `given` gives way instead: without it only a statistic is unused.
- `fluxsim init` no longer writes a bundle that the plan it makes of it refuses because of a table of periods, events or snapshots.
  It made that plan to count the rows of a periodic table, was refused, and wrote the bundle all the same. That plan still
  stops at a row budget of its own (2,000,000 counted rows), and a bundle it refuses at a smaller scale is planned at its full size only when the
  bundle's tables hold at most 1,000,000 rows together. Beyond either, run `fluxsim plan` as before.
- When `fluxsim init` cannot write a bundle in any way, it reports the refusal of the bundle the profile asks for, without the draws
  above. It reported the last refusal, which could be about what was missing after it had left out the history.
- `fluxsim verify` holds a FLUX-side rule that generates to its band. It read none, so a `derive` generated at a share
  of violating rows failed `verify` on the rows the run had made on purpose. A `derive` whose band asks for violating
  rows that the run did not make passed, and now fails.
- `fluxsim plan` refuses (`FLX-3403`) a table with a `history` whose primary or `unique` column is the foreign key of
  a relationship too, when an entity can have more than one version. A history copies a foreign key on every version
  of an entity, so the versions shared the key: 200 versions of 60 entities held 60 keys. The message names the column
  and the relationship. Declare the key on a column of the version's own. **A bundle that 0.20.0 planned can be
  refused now**; a recorded plan runs and replays as before, and **`fluxsim verify` fails a run that wrote such a
  table**. That of 0.20.0 passed it, unless the relationship was `one_to_one` or another table pointed to the key.
- `fluxsim plan` accepts a rule that reads a tracked column, a validity column or a column a rule sets of a table with
  a `history` through a relationship that names one version: by the version's own primary key, or by the entity's key
  and the validity start together. `plan` refused the rule (`FLX-6106`) with the advice to declare an `asOf` entry,
  and refused that entry too (`FLX-3403`), since an `asOf` link is by the entity's key alone.
- `fluxsim verify --scorecard-out` takes a file in a folder of the bundle, such as `out/scorecard.json` in a project
  `fluxsim init` wrote. It used to refuse every place inside the bundle directory (`FLX-2125`). A file directly beside
  the bundle's documents is still refused, and so is one in a folder the engine reads or fills: `run/`, where the
  evidence pack puts the run, `store/`, which holds stored tables, and the records of earlier runs. `fluxsim ship` packs what lies in the bundle's folders, except the folder it writes to and state directories.
  A name typed inside the bundle directory that a link further up leads out of it is refused (`FLX-2118`): name a file in
  a folder of the bundle that is no link, or a place outside it.
- `fluxsim init --history` no longer refuses its own bundle (`FLX-3403`) when the profile counts a
  column the file tracks by another column of the table, or another column by it, or when the column
  the file ends its entities on would be drawn given another. Such a pair is left out, and the
  ledger lists the statistic as unused, with that reason.
- `fluxsim init` reads the first starts of a history whose earliest or latest start the profile
  withholds. The profile's outer bin then runs to the year 1, or to the year 9999, and `init`
  dropped the whole histogram, so the entities started evenly over the window. The bin is now cut at
  the window and keeps its count, and the report says that the days inside it are not known. A
  histogram of first starts that still leaves the history without a `start` is named in the report,
  with the reason; only `--json` said so before. A new bundle from such a profile differs from the
  one written before.
- `fluxsim init` writes the history of a table whose entity key is a whole number and whose profile
  publishes the key's mean beside its histogram, as a default exact profile does. It cut the key's
  bins to the mean, was left with fewer values than the history has entities and wrote no history.
  Where the cut bins hold too few values, the key now keeps the bins the profile publishes, its
  mean is read and not scored, and the report says so. This holds for `--history` too.
- The refusals `FLX-2118` and `FLX-8003` quote a directory whose name is not plain text, such as one with a line break,
  so the message stays on one line.
- `fluxsim boundary commit` keeps nothing in its state directory when it refuses records whose
  document no reader would take: a level or a name longer than 65,536 characters, or with more than
  30 combining marks in a row. `fluxsim explain FLX-5044` names both limits.
- Text is put in Unicode normal form C by one function, in time that grows with its length. The
  result is the same text, so no digest moves and nothing more is refused.
- `fluxsim verify`, `fluxsim ship` and `fluxsim run` refuse a `--trust-owner-key` of small order
  (`FLX-5046`): such a key identifies no owner.
- A dataset name in the lineage events and in `column-provenance.json` leaves out a credential that its binding location
  carries percent-encoded, as it leaves out one that is written plainly. The location is read decoded as well, and the
  expose is then named by its id. The rules are those for plain text, so an encoded `@` in the path counts, and so does a
  pair whose name ends in `key`; a text encoded more than four times over counts too. A plan whose names change by this
  says `lineageNames: "withoutEncodedCredentials"`, and its `planDigest` moves. Every other plan keeps its bytes, and a
  recorded plan replays as it was made.
  **Upgrading:** plan such a bundle again to drop the credential from these names.

### Known issues

- In a row of more than about 2,000 states, most of them with a share under one millionth, the bundle's own row may be impossible to
  give in whole millionths, so `fluxsim clone entry add` refuses every row there. A row that does pass can still stop the clone.
- A bundle whose own dwell is short can still stop a clone at a tick with `FLX-3406`. The check at the start of a clone compares
  the expected number of steps in one tick with the cap. It leaves no room for chance, and it does not count a lag, or the
  days before the first record when the records are dates and the tick is under a day.
- `fluxsim verify` does not hold a FLUX-side `check` that generates no column to its band: it prints the share of rows that hold,
  and a run outside the band passes. A `check` of the contract with the same band fails the run, so state such a limit there.
- A history whose `parent` is a history too can give records to a parent that its `parentWhen` leaves out by the parent's latest
  version: one version that meets the condition is enough. `fluxsim verify` prints no line for the `parentWhen` or the
  `minChildren` of a history. Name a column in the condition that is the same on every version of the parent.
- `fluxsim verify` can fail a right run in three cases: a copy with `sentinels` whose rule allows violating rows; such a copy on a
  column with a `nullFraction`; and a `derive` from the row itself, followed by one over a link that allows violating rows, on a
  column with a `nullFraction`. Leave out the band or the `nullFraction`.
- `fluxsim init` exits 1 with `FLX-6208` when a profile dates a column through a link into a table with a history and the contract
  names the same column as the table's `defaultAggTimeDimension`. Take that date pair out of the profile request.
- The privacy section of the evidence report says that the engine read no data for a run that pins no profile, also when
  `--committed-slice` gave `run`, `verify` or `ship` a file of records to check against.
- `fluxsim verify` can fail a right run when the column that holds the end date of a history's parent is hidden: the line
  `history:within_parent` then counts versions as outside their parent's lifetime. With a hidden start date the line covers no row
  and reads as met. 0.20.0 does the same. A failure of this line alone says nothing about such a run.

## 0.20.0 - 2026-12-23

A minor release. A living clone's population can grow: a history's `continuation` entry takes `arrivals`, a rate of
new entities a day. `fluxsim clone verify` also checks the privacy receipt of the run a clone started from and, for
each window, that the changes and ends a clone made follow the law its continuation declares. The boundary goes
further: `fluxsim boundary count` writes the directly-follows counts of an event log as one document that may leave
the owner's side, and `verify`, `ship` and `run` take the owner's state document (`--boundary-state`, with
`--trust-owner-key` for a signed one) in place of the owner's records. Identifiers can follow the `identifierFormat`
their contract declares, and `fluxsim init` lists such columns. The Kafka sink can write a table keyed by its primary
entity to a compacted topic and can name the run's lineage in each record's headers. Two paths need less: a run with
workers hands a parent's lifetimes to them as files, and a stored table of conditional weights is held as an array and
may be twice as large. Fixed: `clone export` repeated a primary key when an entity had more than one added version,
since 0.15.0; a Simulation that emits one `exposeId` more than once lost all but one of those streams and exited 0,
and is refused now (`FLX-3105`); a snapshot sent to Kafka under a key that repeats lost rows to compaction, and is
refused now (`FLX-3504`); `ship` reported success for an archive larger than its own check accepts. Upgrading: make an
existing clone export again, into a new folder, since its keys, bytes and run digest change; a clone made from a
bundle that gives one `exposeId` more than once cannot go on under this release; a new bundle of a contract that
declares an `identifierFormat` generates those columns in their format; a rule that sets a column a history sets
itself (its natural entity, its activation, the start or the end of its validity window) is refused by `validate` and
`plan` (`FLX-6210`), where the rule used to write over the history; a run that `fluxsim verify` of 0.19.0 passed can
fail now, and one it failed can pass, since it read the first version of a row linked as of a date, not the one valid
on that date, and it miscounted two `derive` rules on one column; the run itself is as it was, so verify it again;
`apply --run-id` refuses a recorded plan whose generator digest this engine does not work out (`FLX-2126`); an
`events` entry that leaves the event's own key empty is refused (`FLX-3403`); `ship` reads every `--committed-slice`,
which must be a regular file of at most `--max-slice-bytes`, and a second one for the same table is a usage error.
Known gap: `fluxsim verify` does not report a repeated key in a table with versions. The model-assisted mode is being
built in a package that is not published: no command reaches it, and `fidelity: agentic` is refused. Recorded plans
replay to the digests they recorded.

### Added

- `fluxsim boundary count` runs on the owner's side and writes the directly-follows counts of an OCEL 2.0 event log as one JSON document that names its format (`boundary-counts`, version 1-0-0). The owner names the question in a declaration file of object types and activity pairs, which is read as hostile input and refused with the new `FLX-5045`, and the document holds the counts of those edges, the digest of the declaration and the minimum count it was written under, with no id, time, attribute, size or path of the log. `--min-count` (from 1 to 1,000, 5 when not given) refuses the document when a declared edge was taken by 1 to one below it distinct objects, so one object that repeats a step does not pass; an edge no object took passes. The command makes no state directory and keeps nothing. Schemas and examples of both formats are published in `docs/spec`, with a how-to and a reference page. `FLX-5044` is now titled "a boundary document cannot be written or read", since it covers both documents.
- `fluxsim run --sink kafka:` takes `--sink-opt compact.EXPOSE=true`: a table keyed by its
  whole primary entity is written to a compacted topic, which a topic the sink creates gets
  without a retention limit. It is refused for an event history, for a table keyed by other
  columns, and for a table whose rows come from the scenario: their keys can repeat, and
  compaction would shorten them.
- `--sink-opt lineage-headers=true` adds the run's lineage job and the expose's dataset to each
  Kafka record's headers, as the run's OpenLineage event names them and without any credential.
  It is refused for an external audience.
- A stream of 1,000,000 rows or more sent to a Kafka topic of one partition is logged as a
  warning that names the topic and the `partitions` option. Nothing it writes changes.
- The model-assisted mode's skill runner and outcome store, in the unpublished `flux-engine-agentic`
  distribution. Every model call's outcome (the server's bytes, a timeout, a transport error or a
  budget refusal) is stored and synced in the clone's `outcomes/` store and indexed in
  `outcomes.ndjson` before the tick that rests on it is made; each tick leaf of such a clone binds
  its calls; a replay, a resume and a regeneration read the stored outcomes and never ask a model.
  The library functions `start_clone`, `step_clone`, `resume_clone` and `replay_clone` take the
  skills as `agentic`. No command line reaches it yet and `fidelity: agentic` stays refused.
- `FLX-4119` (an outcome store or its index is not valid), `FLX-4120` (a replay or a resume holds
  no outcome that matches a call), `FLX-4121` (a skill call is refused before a request is built)
  and `FLX-4122` (a clone that asks a model is refused by a command that does not read its
  outcomes yet).
- `fluxsim clone verify` checks the privacy receipt of the run a clone started from. It follows the run's digest
  file to the clone's genesis, the plan to that file, and the receipt to the plan, and reports `pass`, `fail`
  (exit 1), `none recorded`, `not applicable` or `not checked`. The report names what it does not check yet, and ends with the
  badge it supports.
- The clone badge re-checks that chain on every read, on every surface. A receipt that holds reads
  `receipt verified; full checks not run on this head`, with its digest. The word `verified` alone is the
  report of `clone verify`, for a full check that passed with a receipt that holds.
- The scenario skill and the archetype skills of the model-assisted mode, in the unpublished
  `flux-engine-agentic` distribution. A call's answer is one whole number for each group of a
  multiplier it may name, one for each target of each group of a row, and nothing else; the kernel
  judges each entry it yields exactly as it judges a person's (the parameter's bounds, the caps in
  nats with the pull-back, `seq`, `from` and `author`), in canonical order, the scenario's first and then each archetype's. An entry the
  kernel takes is written to the entries log and synced before any row of its tick is made, and
  the tick's leaf binds it; an answer that comes to the value in force already writes none. Where
  the scenario and an archetype answer for one group at one tick, the scenario's answer holds
  unless the kernel refuses it. A model that does not answer, or an answer that changes nothing,
  leaves every row as it was.
- A resume, a regeneration and a replay judge the same proposals again from the stored outcomes and
  check that each gives the entry the log holds; none writes an entry a second time, and a replay
  and the regeneration of a committed tick write nothing. A prompt holds the clone's
  own counts, the bounds `open` states and names; it holds nothing of the bundle's rows and rates,
  nor of what the kernel made of an earlier answer. `flux-engine-agentic` also holds the default
  model's lock entry, OLMo 2 1B Instruct at Q4_K_M.
- `FLX-4123` (the entries log of a model-assisted clone does not hold what its stored outcomes
  yield).
- `fluxsim clone verify` checks, for each window, that the changes and ends a clone made follow the law its continuation
  declares. Each window gets up to two statistical lines per continued history: `transitions` (the G statistic of the
  moves of each tracked column, by the level they leave, against the row in force at each change, entries included) and
  `ends` (the ends seen against the hazard each instant at risk carried). A window that holds too little to test, or
  is not complete, says `not-checked`, never a pass, and its counts wait for the next window.
- A line fails the report (exit 1) when a CUSUM over its tests passes a limit that was set by simulating lawful clones
  and rises with the number of tests: over the 1,040 tests simulated, twenty years of weekly windows, at most 1 in 1,000
  lawful clones fails, in every world simulated. Small clones show only large departures: the report gives each window's
  score, CUSUM, limit and counts in a new `statistics` member of `windows[]` in the JSON report.
- The report keeps its list of what it does not check yet: the lengths of versions and the window at the seam, arrivals
  and the population, divergence along entity paths, and entries on dwell and on length rates.
- A string identifier can follow the `identifierFormat` its contract declares. List the column
  under the new `identifiers` key of a Simulation, with the share of rows each pattern takes, and
  its values match the format and never repeat. Foreign keys, histories and their projections hold
  the same keys. `verify` holds every value of a listed column to its format, and reports a
  declared format that no Simulation lists. A history takes a format on its natural key and on a
  key of its versions, and no other column. A bundle without the key keeps every byte. Kernel
  0.2.0 only (ADR 0030, KERNEL-SPEC-2 section 6.4).
- `FLX-3422` refuses, at `plan`, a pattern with fewer values than the rows its share gives it.
- A clone's population can grow. A history's `continuation` entry takes `arrivals`: `perDay`, the rate of new entities, and
  optionally the seasonal factors `month`, `dayOfWeek` and `hourOfWeek`. Each new entity's first event is a `c`, and it then
  changes and ends as every other entity does. The same bundle and seed give the same entities at any tick size, for one run or
  many steps, and after any resume.
- `fluxsim plan` prints the rate of new entities, the rate they are drawn under and how long the natural key has room for.
- `fluxsim clone verify` holds each new entity to one `c`, in the window it comes in, and a `c` of any other entity still fails.
- `fluxsim verify`, `fluxsim ship` and `fluxsim run` take `--boundary-state EXPOSE_ID=FILE`: the owner's state document, compared with in place of the owner's records, so a party that holds the document and not the records can verify and ship against it. A table takes `--committed-slice` or `--boundary-state`, never both (exit 2). Before anything is compared the document is checked against the run's own declarations: a document of another table, a record count outside `records`, a statistic that does not hold exactly the declared properties in their one spelling (rank correlations aside, which a state does not hold), a level a column with a declared support does not declare, column commitments for other columns, or a format 1-0-0 document (write it again) is refused with the new `FLX-5046`, and a document formed under other declarations with `FLX-5011`. The state's age is measured against this host's clock, so `budget.maxStateAge` is checked; a time up to five minutes ahead of the clock counts as age zero, and further ahead is refused. The owner's check budget does not apply, and `checkOrdinal` is 1 for each run.
- `--trust-owner-key PATH` (the owner's ed25519 public key, raw or hex) makes the owner's signature required: a document that is not signed, names another key, or does not verify against that key, is refused, and the option with no `--boundary-state` is a usage error (exit 2). The state directory then remembers, per key and table, the latest state accepted and the declarations it was formed under, in `boundary/consumer.json`, and refuses an older state, or a second document for the same state under the same declarations. The step that accepted a document remembers it: `verify` once its verdict passed, `ship` once it accepted every emit and every grade check passed, before it writes anything. A `verify` that fails, or a `ship` that withholds or fails a grade check, remembers nothing. A failure after that leaves the document remembered, and the memory does not refuse that same document again: a `ship` whose pack is refused or cannot be written, or the sink or the ship of a `run --verify`. The pack's `EVIDENCE.md` says when an emit was checked against the owner's document, and whether a trusted key signed it.
- `ship` writes `recordVersion` 2 for a record formed from a document: its `committedState` names the document's digest, the slice digest and who the consumer found signed the document (`ownerAttestation`, `"none"` without a key), and copies the document's `C1`. Version 1 records are unchanged and both are read.
- `fluxsim boundary commit --signing-key FILE` signs the document with the owner's ed25519 key and prints the key's name and public half, the value a consumer gives `--trust-owner-key`; `--json` reports them as `signed` and `ownerKey`.
- `fluxsim boundary count` takes `--max-log-bytes N`, the most bytes of the event log it reads. The limit was 16 MiB with no way to raise it, and it still is 16 MiB when the option is not given. The refusal of a larger log (`FLX-5043`), the help and the reference page name the limit and the option. The reader's other bounds, such as 2,000,000 opening brackets in one file, stay as they are, and the reference page lists them.

### Changed

- `fluxsim verify`, `fluxsim ship` and `fluxsim run` open a `--committed-slice` the way `fluxsim boundary commit` opens it. The slice must be a regular file: a link, a pipe, a device and a directory are refused with `FLX-5035`, a pipe without waiting on it. At most `--max-slice-bytes` is read (64 MiB unless raised), and a larger file is refused. A line that names a key twice, holds `NaN` or `Infinity`, or nests deeper than 64 levels, is refused instead of being read, and so is a URL that holds a space, a `?` or a `#` (write a space in a name as `%20`). A slice that was a link before now needs the path of the file itself, a `file:` URL with a path that is not absolute is refused, and lines are split on line feeds only, so a file that ends its lines with a carriage return alone is no longer read. A refusal now names the table the slice was given for. The new `--max-slice-bytes` takes a whole number of at least 1, and any other value is a usage error (exit 2) on all four commands; `boundary commit` refused such a value with `FLX-5035` and exit 1 before. The Python API's `verify`, `ship` and `run` take the bound as `max_slice_bytes`. The slice is read in pieces, so a large bound reserves no memory the file does not fill, and `ship` reads the slice only the strict way, also where it checks that the slice is not packed.
- `read_ocel_log` reads an event log in pieces, as every read under a byte bound now does, so an `OcelLimits.max_bytes` too large to reserve reads the log instead of being refused with `FLX-5043`.
- A run with workers hands the slices of a child whose dates fall within a parent's lifetime the lifetimes
  of the parent's rows, where the parent emit is in the pool too. The parent's slices return the two
  columns the child reads (18 bytes a row), the run puts them together in slice order, writes them as
  files into a private directory of the temporary directory, and the child's slices map them read-only
  instead of making the parent rows themselves. The directory is removed when the pool shuts down, also
  after a refusal or a killed worker, and one left by a killed process is swept by the next run that writes
  a table. A run writes at most 64 MiB of tables, first come first served; where no table can be made (a
  `--shard` run, a table that does not fit, a file that fails its check) the child makes the parent rows as
  before. No run, plan or digest changes.
- A run with workers that fails waits a bounded time for its workers to end: they are
  asked to stop, then terminated, then killed, so a worker that ignores SIGTERM can no longer hold the
  run open.
- `--sink-opt retention` applies to the Kafka topics that delete. A snapshot's compacted topic
  is created with `retention.ms=-1` instead of the option's value, which a topic that only
  compacts ignored. A warning names each compacted topic the sink creates without it, and
  each receipt records the retention under `retention` when the option is given.
- A clone checkpoint's header states how many outcomes its clone's outcome index held by its tick,
  and a resume refuses an index that holds fewer. Clones that ask no model keep every byte: their
  leaves, segment manifests and checkpoints are unchanged.
- `fluxsim clone verify`, `clone export` and `clone fork` refuse a model-assisted clone with
  `FLX-4122`; they do not read its outcomes yet. Every other clone is checked as before.
- A clone whose run's plan, run digest file or receipt was edited after the clone started reads
  `unverified: the run's evidence does not hold`, where the edited plan used to give another reading.
- `clone export` and `clone fork` refuse a clone whose receipt line fails, and say so.
- In the JSON report of `clone verify`, a run that pins no profile gives `privacyReceipt.status` `not-applicable`
  where it gave `not-recorded`.
- A clone whose run's digest file cannot be read reads `unverified: not checked` on every surface, where a run that
  pins no profile used to read `declared numbers only`.
- A conditional weight table that a bundle keeps in its store is held as the array its blob holds, eight bytes
  a cell, and a row is spelled only when a reader takes it. It was rebuilt as nested decimal texts and read as
  exact decimals, 188 bytes a cell at its peak on a table of 500,000 cells; a table of 4,000,000 cells now
  loads and is checked at about 9 bytes a cell. The digest of the plan still spells every row, at a peak of
  152 bytes a cell where it was 297 (200,000 cells). A table keeps the rows last drawn from, at most 1,024 of
  them and about 150 bytes a kept cell, so a table with few, wide rows gains less once it is drawn from. The
  rows, plans and digests are those of the bundle before, and a bundle keeps every byte of its files. The
  limit on a stored table is as it was: the parameter register lists every cell, about 500 bytes a cell, and
  still does. Each worker of a run with `--jobs` receives its own copy of the array, so a run with `n` workers
  holds a table `n + 1` times.
- `flux_engine.clone.calls.CadenceDriver.before_tick` takes the tick's `Kernel` as a second
  argument, and the hook gains `require_bound(bound, tick)`, which `resume --from genesis` asks
  before it cuts anything. The hook came in with the skill runner and is in no release, so no
  released interface changes. `resume --from genesis` of a model-assisted clone also cuts the model's entries that no
  committed leaf binds from the entries log, as it cuts the outcomes that yielded them; it refuses
  (`FLX-4123`) when a person's entry follows them.
- `resume_clone` and `step_clone` refuse a clone that asks a model when they are given no skills
  (`FLX-4122`), and `add_entry` takes a person's entries only on such a clone.
- An entry that would take a clone's entries log past the 64 MiB it is read under, or a line past
  64 KiB, is refused, a person's or a model's. Before, it was written and the log could not be read
  again.
- A clone that asks no model keeps every byte: its leaves, segment manifests, checkpoints and
  entries log are unchanged.
- `fluxsim clone export` and `fluxsim clone fork` still refuse a clone that does not hold. One whose rows hold and whose
  statistical lines do not is exported or forked with a warning: the text output names the line and its first failing
  window, and the reports of both, in `--json`, the Python API and the MCP tools, have a new member `statisticalAlarms`,
  `[]` when there is none.
- The JSON report of `fluxsim clone verify` has two new members beside `ok`: `holds`, whether every line but the
  statistical ones holds, and `statisticalAlarms`.
- A verify from a checkpoint runs no statistical line, as it runs no other window line.
- `fluxsim init` lists every identifier column whose contract declares an `identifierFormat`, at
  equal shares, so a new bundle of such a contract generates those columns in their format instead
  of as 32 hex digits, and 0.19.0 does not read that bundle (`FLX-3105`). A contract without a format gives the bundle it gave before, and a format
  the engine cannot use leaves its column out rather than stopping `init`, and the report names
  the column and the reason. So does the format of a column that takes its values elsewhere, unless
  the column it reads declares the same one. With `--clone`, an identifier of the continued
  history's versions or of its events is left out too, and the report says so: a clone adds rows
  past the run, and a format has values for the run's rows alone. The history's natural key and
  every other table keep theirs, except a column that copies one of those identifiers (a foreign
  key, or a snapshot of the history): it has no format either, and the report does not name it
  when it declares the same format.
- `fluxsim boundary commit` writes format 1-1-0 of the state document. It adds `C1`, the per-column commitments, and names the records by a digest keyed by the state's blinding value (`state.slice.digest`, with `digestFunction`) in place of the path of the slice, which no longer leaves the owner. Only the owner can recompute the digest. A signed document carries `signature`. Format 1-0-0 documents are still read.
- A bundle's store holds a conditional weight table of up to 64 MiB, just under 8.4 million cells, where it held
  32 MiB. The parameter register lists a table of more than 4,194,304 cells as blocks, one for the cells each entry
  decides, with their count and the digest of the blob that holds them (register format 1-5-0). It listed every cell,
  about 500 bytes a cell in plan and validate. A smaller table keeps its record, its digest and its plan.
- `fluxsim calibrate --fit` refuses a parameter that names a place in such a table (`FLX-3717`), and a table of that size
  with a name that is not in Unicode NFC, or that holds a NUL, is refused (`FLX-3105`).
- `fluxsim ship` reads every committed slice and compares its bytes with the files it packs, also for a table that declares no fidelity block. A slice it cannot read (a missing file, a link, a pipe, a directory, a file larger than `--max-slice-bytes`, or a `file://` URL that names another host or holds a space, a `?` or a `#`) stops it with `FLX-5035` before it writes anything, and before it reads the run's receipt. For a table with no fidelity block, a slice that was missing, a pipe or a directory was ignored before, and a link to a regular file, a larger file and a file such a URL led to were compared. In the Python API, a value that is not a `file://` URL, a bare path included, stops `ship` too, and was ignored before for such a table; the command line refuses one as a usage error, as before. Name the file a link points to, write a space as `%20`, and raise `--max-slice-bytes` for a slice of more than 64 MiB.
- `fluxsim verify`, `fluxsim ship` and `fluxsim run` refuse a second `--committed-slice` for one table as a usage error (exit 2). The last one was used before and the others were dropped without a word. `--boundary-state` is held to the same rule.
- The refusal of a slice that is too large names `--max-slice-bytes`, and the refusal of one that is a link says to name the file itself.

### Fixed

- When `fluxsim ship` refuses with `FLX-8003` because it would pack a committed slice or a copy of one, the message prints that file's path in printable form, so a control character in the path cannot change what the terminal shows.
- A stream that compaction would shorten is refused before a record of it is sent when its
  existing Kafka topic compacts: an event history (`history`, `events` or `periods`), whose
  earlier events compaction deleted, and a table not keyed by its whole primary entity or
  whose rows come from the scenario, whose repeated keys kept only their last row. A living
  clone's topics are checked the same way.
- `fluxsim ship` refuses a run whose files are more than an evidence archive may hold: 256 MiB before compression, or
  10,000 files. It exits 1, writes no pack, and says which limit was passed; past 256 MiB it names the largest files. It
  printed `shipped` and exited 0 before, and `flux_engine.evidence.pack.verify_evidence`, as well as `flux-spec`'s own
  check, then refused the archive it had written.
- When `fluxsim apply --run-id` generates the rows of a recorded plan, it now refuses a plan whose `generatorDigest` for an emit is not the one this engine works out for it, with the new `FLX-2126`, before it writes the run. Rows that `fluxsim plan` staged, and a committed run that is kept, are taken as they are. Before, a plan recorded by an engine whose generator had since moved without a plan-era key could be written out again with other rows and no word, and only `fluxsim replay --assert-digest` showed it. A recorded plan is built under its own era, so a plan made before a plan-era key keeps its digests, and `fluxsim replay` is unchanged: it reports a moved run as `FLX-2106`.
- An `events` entry that maps the event's own key column, the one that holds the history's
  natural entity, under `before` while `on` keeps `c`, or under `after` while it keeps `d`, is
  refused by `validate` and for a new plan with `FLX-3403`. The key was NULL on every such event,
  so `--verify` refused the run and no sink received a row, while `validate` accepted the bundle
  (#164). An entry under `after` in a history where no entity ends emptied nothing, so its runs
  passed, and it is refused too. The message says what to change. A run or a clone that was made
  with such an entry is read as it was made: `verify` still fails the run whose events lost their
  key, and `replay` and `apply --run-id` still make it again. Another column that reads the
  natural entity, such as `before: {previous_account_id: account_id}`, is read as before.
- `fluxsim clone export` gives each version the clone added a surrogate key of its own. It repeated the key of the
  entity's version before, so an exported history held several rows under one primary key. A version now takes the key
  of its place among the rows the history gains, by start, entity and version, and keeps it in every later export. A
  fork's export has the same keys until the fork takes an entry of its own. An export whose added versions run past the
  room of a short STRING key is refused with `FLX-3403`. Make an existing export again, into a new folder: a new one has
  other keys on those versions, so other bytes and another run digest, under the run id it had. A history keyed by its
  entity and start is not affected.
- A Simulation that emits one `exposeId` more than once, from two contracts or from one under two version ranges, is refused with `FLX-3105`, and the message names each entry with its contract, and the `exposeId`. A run keeps an emit's rows under its `exposeId` alone, so before this `fluxsim run` of two contracts that shared one wrote only the rows of the emit listed last and exited 0, and `verify` and `replay` agreed with it. `validate`, `plan` and `run` refuse such a bundle now, and so do `apply`, `replay`, `verify` and `ship` for a plan or a run made from one before; they leave its files as they are. So do the clone commands that regenerate such a run (`clone start`, `step`, `resume`, `up`, `replay`, `entry add`, `fork`, `export` and `verify`): a clone made from it on 0.19.0 cannot go on under this release, and a changed bundle is not the one it was made from (`FLX-2101`). Keep using 0.19.0 for that clone, or change the bundle, run it again and make the clone again. Keep one of the emits, give the exposes different `exposeId`s, or emit them from separate Simulations.
- A snapshot sent to Kafka with a `--sink-opt key.EXPOSE` that leaves out a column of its
  history's entity is refused (`FLX-3504`) before anything is sent, and the message names the
  key to use. A snapshot's topic is compacted, so with a column whose values repeat only one
  record of each value was kept, with no message. A delivery that 0.19.0 sent, whole or in
  part, with a key that is refused now cannot be taken up again: with the old key it is refused,
  and with another key, while the brokers keep its progress, the sink finds a delivery made with
  other key settings. Deliver it to another topic (`topic-prefix` or `topic.EXPOSE`).
  Only when nothing else on the old topic is needed: delete it, which removes every record on it, other runs' too,
  and the group that holds this delivery's progress, which the refusal names.
- The explanations of `FLX-4119`, `FLX-4120`, `FLX-4121` and `FLX-4123` say that the model-assisted mode is
  planned and in no release, as those of `FLX-4117`, `FLX-4118` and `FLX-4122` do. The pages on a clone's limits,
  on how FLUX compares and on what an installation can do say what of that mode is built, and that installing
  `flux-engine-agentic` does not turn on `fidelity: agentic`.
- `fluxsim verify`, `fluxsim ship` and `fluxsim run` refuse a `--boundary-state` for a table that declares no fidelity block (`FLX-5046`, exit 2), with or without `--trust-owner-key`. Nothing is compared for such a table, so the document was not opened, and a missing file or a wrong key passed. `run` refuses it before it plans, and refuses a `--boundary-state` given without `--verify` or `--ship`, which nothing would read. A `verify` of a run directory that lost the record of a table's fidelity block fails when a document was given for the table, instead of reporting it as not checked.
- `fluxsim verify` and `fluxsim ship` print a note under the fidelity line of a table checked against a state document. It says whether the document carries no signature, carries one that was not checked because no owner key was given, or is signed by the trusted owner key. `EVIDENCE.md` speaks of the owner only when a trusted key signed the document. The note is not part of the `--json` output, whose `stateDocument.ownerAttestation` is as it was.
- `fluxsim verify --update-golden` with `--trust-owner-key` remembers the document when it writes the baseline, as a `verify` that passes does, so an older state of the same table is refused later. It also prints the note.
- A rule that sets a column a history sets itself is refused by `validate` and `plan`
  (`FLX-6210`): its natural entity, the start or the end of its validity window, or its
  `activation` column. Such a rule wrote over the history with no message, so two entities
  could share a key and a version could end before it started. This holds for every form:
  a `dependency` into the column, a contract or FLUX-side `derive` of it, a check with
  `generates` on it, and a `sharedColumns` or `sharedAttribute` copy the run makes into it.
  0.19.0 ran most of them. A copy into the entity is not made, as before, since it is a key.
  Write the rule so that the entity or the date determines the other columns, or leave
  the column out of it, since the history sets it; for an `activation` column that a rule keeps right by itself, take `activation` out of the
  history's entry. A check that only states something about
  these columns is counted as before, and a recorded plan that holds such a rule still replays.
- `init` writes no history for an expose whose contract holds such a rule, and its report says
  why; with the rule on the activation column it writes the history without that member. It no
  longer names a history's own column in a check's `generates` from a statistic over joined rows.
- `fluxsim ship` packs a run whose property is grouped by a column of a linked row (`groupBy: <relationship>.<column>`)
  when the run is checked against its pinned profile. `fluxsim verify` passed such a run, and `ship` then withheld it with
  `FLX-5037`, saying that the profile holds no such column. Nothing wrong was packed. Every release since 0.10.0 does
  this, 0.19.0 included.
- The reader of a state document holds each key and text to its bounds before it normalises it, and before the signature is checked: a key or a text longer than 65,536 characters is refused, and so is one that holds more than 30 combining marks (characters with a combining class other than 0) in a row, the limit of Unicode's Stream-Safe Text Format (`FLX-5044`). `fluxsim boundary commit` refuses to write a document with such a run, since no reader would take it. The reader of a counts document (`fluxsim boundary count`) applies the same rule under its own bound of 1,024 characters. Every other document reads as before, with the same digest and the same signed bytes.
- `fluxsim verify` and `fluxsim ship` read the version of a linked row that is valid on the date in three places where
  they read the first version: a `within` date over a link with an `asOf` entry, a rule that reaches such a link after
  the first link of its path, and a property grouped by a column behind one that differs between versions
  (`groupBy: <relationship>.<column>`). They could pass a run that was wrong, and fail one that was right. **A run that
  an earlier release passed can fail now**, and one it failed can pass, so verify a run with such a link again. No plan,
  row or digest changes.
- A `within` date over such a link that covers no row, since no row reaches a version on its date, is listed as not
  scored. It was checked against the first version.
- A copy over such a link is checked on a row that reaches no version too: it has to hold NULL there. Such a row was
  left out where the link was the first of the path.
- A property grouped by a column that differs between the versions of an entity is refused (`FLX-8001`) when the link
  has no `asOf` entry, since nothing says which version a row reads. Declare one. A column that is the same on every
  version needs none, and is read by the key whatever the date.
- `fluxsim verify` counts a row under the first `derive` rule that covers it, in declared order, when several rules set
  one column, as the run does. It counted the row under every rule whose `when` held, so it was wrong both ways: a right
  run could fail on a later rule, and a run that broke a later rule with a `percent` band could pass, because the rows
  of the first rule diluted its share, and `ship` then packed it. A run that 0.19.0 passed can therefore fail now, and
  it did break its rule. No plan, row or digest changes, no scorecard row does, and a contract or bundle with one
  `derive` rule on each column reads as before.

### Known issues

- A history gains entities only when its natural key has room: a STRING or uuid identifier, or an INT with no declared range
  or bins. Any other key is refused at `plan` by name, the built-in demo world's and one that follows an identifier format
  among them.
- `fluxsim clone export` refuses a clone whose history declares `arrivals`.
- The statistical line `ends` of `fluxsim clone verify` follows the entities a clone started with. The report lists the ends of
  later ones under `notYetChecked`.
- An entry cannot change the rate of arrivals yet. A range opened for it in `spec.clone.open` already sets the rate they are drawn
  under, so with `arrivals` declared that key needs `times` and takes no `by`; `fluxsim plan` refuses it otherwise, and refuses
  any other key under `arrivals`.
- A run ignores the `asOf` entry of a table that has no rule of its own, where another table reads through that link
  (`invoice.subscription` from a payment): it reads the version the row's key picked, not the one valid on the date.
  `fluxsim verify` fails such a run. Give the table any rule: a `check` its contract can state, such as `amount >= 0`,
  is enough. Taking the entry out does not help. 0.19.0 does the same, and its `verify` can pass such a run.
- A `within` date over a link into a table with a history needs an `asOf` entry for that link. `fluxsim plan` accepts
  one without: the run then reads the version the row's key picked and `fluxsim verify` the first one, so `verify` can
  pass a wrong run and fail a right one. Declare an `asOf` entry on the link. 0.19.0 does the same.
- `plan` accepts a `history` on a table whose rows a generator plugin makes. The plugin's values then replace the validity
  dates the history laid out, so versions can overlap, and `fluxsim verify` does not check them and passes the run. Leave
  the plugin off a table that has a history.
- `fluxsim verify` can fail a right run in two cases over a `history`, as in 0.19.0:
  - A rule reads a further table through the history (`subscription.agent.code`), a `links` condition decides per
    version whether the history holds that link, and the link into the history has no `asOf` entry. Declare one: each
    row then reads the version valid on its date.
  - A history keeps to the lifetime of its parent, which is a history too, and a `duration` in the parent's `lifetimes`
    entry draws the end, so it can differ between versions (line `history:within_parent`). Leave the `duration` out: the
    end is then drawn from its column's declared range. An `asOf` entry does not help here.

## 0.19.0 - 2026-12-21

A minor release. A living clone can send its ticks to Kafka: `fluxsim clone up` and `clone resume` take
`--to kafka:HOST:PORT`, one transaction a tick that also holds the clone's progress, and `clone up --local` starts a
broker in Docker for the run and removes it after. `clone try` and `clone up` take `--scale`. The Kafka sink logs in
with a token from an identity provider, presents a client certificate, gives the registry a token or a certificate,
and names each client for its run and slice. `fluxsim boundary commit` writes what a verifier of the statistic needs
from the owner's side for one table. The boundary can read an OCEL 2.0 event log and let only directly-follows counts
leave it; no command uses the reader yet. The per-column commitment `C1` now hides the column's values. Several
generation paths are faster: a date within a linked row's lifetime is set a slice at a time, history rows are made
once per process, and workers read fewer parent rows. A delivery reads a stream's rows about three times faster, and
the Kafka sink writes Avro values and queues records with less work. A run made with `FLUX_CHECK_MEMOS` stops on a
memo mismatch on the column paths too. Upgrading: the `C1` entries of the fidelity record that `ship` writes take the
leaf function `sha256-keyed/2`, and their roots change the next time a state is checked; a registry URL with a control
character, and a login that must stay on this machine to a name that resolves anywhere else, are refused with
`FLX-3504`. No recorded plan, plan digest or run digest moves.

### Added

- The Kafka sink's clients carry a name, `flux-sink.<run id>.<slice>`, as their `client.id`, so a broker's logs, request
  metrics and `client-id` quotas tell one stream of a delivery from another. The producer of an unpaced stream
  reports its statistics every 10 seconds, and the sink keeps the counts and times of the last report (records, requests, retries, errors,
  timeouts, and the 99th percentile of the round trip and the throttle) and never a broker's address or a topic. A
  failure that follows retries, errors or timeouts says how many the client counted. Nothing in a record, a key or a
  digest changes.
- Two tutorials for the living clone, `docs/tutorial/a-living-clone.md` and
  `docs/tutorial/prove-and-fork-a-living-clone.md`. They start a clone of the built-in lending library, step it,
  check its record, prove that one day is in its head, fork it and replay it, and the documentation tests run
  every command in them. `fluxsim clone try`, `up`, `status`, `step`, `resume`, `verify`, `head`, `prove`, `fork`
  and `replay`, and `fluxsim explain`, now have a run example, so the list of commands with no example is down
  from 31 to 20. The `models` and `offline-kit` entries on that list now say that the commands are planned and
  in no release.
- Three explanation pages: what a profile publishes and what a run can claim (the privacy grades, the floors,
  the budget and the ledger, with the code and the test that hold each claim), how dependence is drawn and where
  it stops, and how time works in a run, from lifetimes and histories to the living clone.
- Eleven glossary terms: clique, Gaussian copula, genesis, head, junction tree, leaf, lifetime, living clone,
  privacy ledger, rank correlation and tick.
- The boundary can read an OCEL 2.0 JSON event log from a `file://` URL and count how often one activity directly follows another on the same object, per declared object type and edge. Only those integer counts leave the boundary: no id, time or attribute. An event of an activity that no declared edge names is not counted but still separates its neighbours. The reader opens the file without following a link, bounds its size, containers, events, objects, relationships, nesting and string length before it counts, and refuses `NaN`, the infinities and a repeated key. Counts are keyed in Unicode normal form C, and a declaration whose names collide in that form is refused. A log it cannot read is refused with the new `FLX-5043`, which names the file and the place in it, never a value. Nothing in a run, a plan or a digest changes, and no command or property kind uses the reader yet.
- Three how-to pages and a section that run five more commands. "Decide an AI call against a policy" runs
  `fluxsim gate decide` and `fluxsim gate conform`. "Ask an installation what it can do" runs
  `fluxsim describe --self`. "See which names a rule can use" runs `fluxsim expr model`. A new section of
  "Give every parent its children" runs `fluxsim story` on an invoice and its lines. The documentation tests
  run every command in them, so the list of commands with no example is down from 20 to 15.
- `fluxsim clone try` and `fluxsim clone up` take `--scale F`, which sizes the genesis run as `fluxsim run --scale` does:
  every emit's rows and the span of every integer or decimal key column move together, so `clone up --scale 100 --ticks 30` makes
  the demo world's 1,000 members 100,000 and runs 30 daily ticks of it. The facade callables `clone_try` and `clone_up` take
  `scale`, and so do the server tools `clone_try`, `clone_up_prepare` and `clone_up_complete`; the prepared plan names the
  size and the rows its emits declare, its token is bound to both, and a start that declares more than a million rows is
  refused, so a client of the server cannot start a clone of any size. The result of a sized `clone up` names its `scale`. A try still refuses a genesis of more than a million rows and now says the size it
  was asked for and that `clone up` has no such ceiling. `clone start` takes a recorded run, which records its size, so it
  refuses `--scale` and says so.
- The Kafka sink logs in to brokers with a token from an identity provider. `--sink-opt sasl-mechanism=OAUTHBEARER`
  with `oauth-client-id-env`, `oauth-client-secret-env` and `oauth-endpoint` (an `https` URL), and optionally
  `oauth-scope` and `oauth-ca-location`, uses the client library's OIDC login: it asks the endpoint for a token with the
  client credentials grant and asks again before the token expires. The protocol is `SASL_SSL`, on this machine too,
  because anyone who sees a bearer token can replay it. The sink never reads or logs the token.
- The Kafka sink presents a client certificate (mutual TLS): `mtls-certificate-location` and `mtls-key-location`
  (PEM files), and `mtls-key-password-env` for an encrypted key. The protocol is `SSL` when no SASL option is given.
- The registry takes a bearer token (`registry-token-env`) and a client certificate (`registry-certificate-location`,
  `registry-key-location`, `registry-key-password-env`). Each needs every registry URL to be `https`, and the token and
  `registry-auth-env` are not given together.
- Every secret is the value of an environment variable that an option names, and is scrubbed from every error and log
  line (a secret of three characters or more). A certificate file that is missing, and a private key that cannot be opened (no passphrase, a wrong one, or
  not a PEM key), is `FLX-3504` naming its option, before a client is built. A scope is names of letters, digits and
  `. _ : / -`, because the client library puts it into the token request as it is given.
- `fluxsim boundary commit` runs on the owner's side of the fidelity check and writes what a verifier of the statistic needs from the owner's side for one table as one JSON document: the derived statistic, the commitment to the statistic, the state ordinal, the record count and the commitment time (SEAM-FIDELITY-SPEC section 4). It reads the bundle for the table's declarations and a `file://` slice for the records, and forms the same state `verify` and `ship` form over the same slice and state directory, so one record set has one ordinal and one commitment; writing the document asks nothing of the check budget. The document is in an OpenLineage envelope that names its format and version, with a published schema and example, and each member inside it is what the engine formed before. It is written, mode 0600, to a name that does not exist: a taken name, a link and a directory are refused, and a file system without hard links refuses rather than replacing a name. The slice is opened as a regular file only, so a link, a pipe, a device and a directory are refused, and at most `--max-slice-bytes` (64 MiB unless raised) is read. `--json` reports the path, format, table, ordinal, record count, time, `g` and `c2`. A document that cannot be written or read is refused with the new `FLX-5044`, which names the file and the place in it, never a value. Read what the document carries before it leaves: parts of the statistic are values of the data, the slice reference is a path and the document is not signed. Nothing consumes the document yet, and `verify` and `ship` read a slice as they did.
- `fluxsim clone up` and `fluxsim clone resume` take `--to kafka:HOST:PORT`, with `--to-opt KEY=VALUE` for its
  settings. Each tick goes to the clone's topics, one topic a stream named from the clone's id unless `topic-prefix` says another, as one transaction that also holds the clone's
  progress on a compacted topic of its own, once the tick is committed in the clone directory. A resume fences an earlier
  writer, reads the progress, refuses a record that is another clone's, was made with other settings or does not match the
  clone's leaves, and sends only the ticks Kafka lacks. The audience gate is the Kafka sink's: a clone of a bundle whose
  Simulation pins no profile, the built-in demo world included, is refused with `FLX-3512` before a topic is made.
  A topic the clone makes keeps every record, and an existing topic whose retention would delete the stream is refused
  before anything is sent. Values are plain JSON; a registry is not built for a clone yet.
- Three how-to pages that run the seven living-clone commands that had no example. "Start a clone from a
  recorded run and steer it" runs `fluxsim clone start` and `fluxsim clone entry add`. "Run a clone in the
  background and control it" runs `fluxsim clone speed`, `pause` and `stop`. "Export a clone and clear away
  old forks" runs `fluxsim clone export` and `fluxsim clone gc`. The documentation tests run every command in
  them, so the list of commands with no example is down from 15 to 8. What is left on it is the terminal view,
  the MCP server and the commands that are planned and in no release.
- `fluxsim clone up --local` starts one Apache Kafka broker in Docker for the run, sends the clone's ticks to it as
  `--to kafka:HOST:PORT` does, and removes it when the run ends. It checks that Docker answers, shows the commands and
  asks first (`--yes` agrees, and with no terminal and no `--yes` nothing starts). The broker publishes one port on
  `127.0.0.1`, runs an image pinned by digest on a network made for the run (removed with it), mounts nothing and may not
  gain privileges; it takes plaintext with no login, and Docker lets a container on another network connect to the
  published port by the broker's container address. The audience gate
  is the Kafka target's: with no bundle, the built-in demo world is a usage error that names `FLX-3512`, and a saved copy
  of it is refused with `FLX-3512`, before any container starts, so a bundle whose Simulation pins a profile is
  needed. `--local` and `--to` together are a usage error, and `clone resume --local`
  is refused because the broker is gone with the run.

### Changed

- A run does less work before and around its first row. The FLUX schema that a bundle is validated against, which the
  pinned specification ships, is no longer checked against its own metaschema on every run (about 80 ms); a test checks
  it once. The canonical bytes of a document of plain strings, integers within the JCS range, booleans, nulls, lists and
  dicts with string keys, whose text is ASCII, are written by the standard library's JSON encoder, which writes what
  RFC 8785 does for such a document, in place of the pure Python writer; any other document, and a contract's number
  form, is still written by `rfc8785`. A run's seed path ledger works each path's canonical line out once, for its
  sorted view and for its file together, in place of twice. One job of the related-star fixture at scale 1 takes about
  0.13 s less of about 1.0 s. No run, plan or digest changes.
- A periodic emit reads its history's rows from one table a process holds, where each slice of periods made again
  nearly every row it read (a slice holds pairs of versions all over the history). The process that starts the workers
  makes the table and hands it over with the other per-run tables, and a history over two million cells is read a
  slice at a time, as before. In the history world at scale 30 and 4 jobs the run made 77,712 history rows where one job
  makes 12,959; it now makes 12,959. It draws 1.15 times one job's Philox blocks, where it drew 1.38 times, and reads
  2.1 times one job's parent rows, where it read 2.7 times. The time is the same to within 2% (1.78 s and 1.81 s at one
  job, 1.38 s and 1.35 s at four) and the process that starts the workers holds the table, a few MiB more at peak.
  Bytes are unchanged at every job count and across shards.
- What a run with workers hands to them is bounded to 16 MiB of pickled size in all: the per-run tables, the pairings
  of its associations and the layouts of its histories. Each memo keeps only a few tables at once, but the hand-over
  noted every one the process that starts the workers returned, and each worker held what it was sent until the run
  ended, so a bundle with many large relations or histories held all of them in that process and in every worker. An
  item that would pass the bound is not handed: the process keeps it as its memo allows and each worker works it out
  itself, as before the hand-over. In a trial of 16 tables of 4 MiB each at 4 workers, the processes peaked at
  3,982 MiB together and now peak at 1,320 MiB. The invoice world at scale 300 and the history world at scale 100
  hand 6.9 and 4.0 MiB, so they hand what they did. Bytes are unchanged at every job count and across shards,
  whatever is handed.
- The index of the decision records, `docs/adr/README.md`, is rewritten in short sentences. Each entry now
  says what the record decided, in the words of the record's own heading, and its status, such as accepted,
  built or partly built. The index read at Flesch-Kincaid grade 13.7 and now reads at grade 6.5. ADR 0047
  is also listed under a topic.
- `make docs-prose` and the `Docs` workflow now warn when a page reads above Flesch-Kincaid grade 10. The
  warning covers the pages a newcomer reads first (the top-level README, the landing page, the index of each
  section and the glossary) and the tutorials, the how-to pages and the explanations. Shorter sentences and
  plainer words bring a page down. It is a warning, so it never fails a run, and `make docs-guards` shows that
  it speaks on a hard page at a path of each kind `.vale.ini` names, and stays silent at a path of each kind
  it leaves out.
- A date within a linked row's lifetime is set for a whole slice of rows at a time, in place of one row at a time.
  The parent rows a slice reaches are made together, their lifetimes are read as arrays, the lifetimes of the
  entries that cover each row are intersected, cut at the run's window and at the column's range, and the
  date is drawn with each row's own bound on the same stream position as before. A slice with an entry that
  has an `offset`, a `target` above zero or seasonal `rates`, that reads through more than one link or an as-of
  link, or whose key a rule sets is still set row by row. At `--jobs 1`, a run of the chain of four
  related tables with dates takes about half the time at scale 30 and about a quarter at scale 100. No run,
  plan or digest changes: the bytes are those of the row by row path at `--jobs 1`, `--jobs 4` and `--shard`.
- The Kafka sink writes Avro values faster. A writer built once for each schema now turns a rendered row into
  Avro bytes in one pass, with the same checks and the same refusals as before, and the same bytes fastavro writes.
  A schema with a type, a logical type or a default the writer does not cover is written as before. On the change
  events of the devices bundle the step that serializes a record fell from about 20 to about 5.5 microseconds, and
  on plain rows from about 10.5 to about 3.9.
- The parent rows that a date within a linked row's lifetime reads are made 16384 at a time, and only their two
  date columns are kept, in place of every distinct parent of a slice at once. A large slice holds one block of
  parents, not all that it reaches: in one slice, the payment table of the chain of four related tables with
  dates at scale 100 peaks at 66 MB where it peaked at 84 MB. A whole run of that chain at scale 100 and one job
  peaks at about 210 MiB. No run, plan or digest changes.
- A registry URL that holds a character that cannot be printed (a control character) is refused with `FLX-3504`; it
  was accepted before.
- The Kafka sink queues a stream's records with less work for each record. It hands its producer a chunk of records
  at a time, and the producer calls the client with positional arguments, which the client parses faster than
  keywords. A delivery that fails still stops the stream and the commit at the same record, the client is still
  polled after every 1,000th record, and no record's key, value, timestamp, headers or partition changes. On
  librdkafka's mock cluster the whole sink used 12 to 18% less processor time for each record; against a real broker
  the plain JSON change events of the devices bundle ran 3 to 9% faster in two runs, which is within the spread
  between runs. The Kafka how-to guide has the current figures.
- A summary over children reads each chunk of child rows only as far as the children of the rows its call sets, where
  a chunk ran to a multiple of 4,096 rows however few of its rows the call's parents named, and it kept one chunk, so
  a parent whose children ran across the end of a chunk made both again for each of its summaries. A pass now keeps
  the last two chunks. In the invoice world at 4 jobs the run drew 1.10 times one job's Philox blocks and read 1.17
  times its parent rows; it draws and reads as many as one job does, and one job draws 919,158 Philox blocks where it
  drew 1,210,870. Bytes are unchanged at every job count and across shards.
- A foreign key that picks its parents at random names parent rows all over the parent, so every worker worked most
  of that parent's column out for itself. The process that starts the workers now works the column out once, for every
  row of the parent, and hands it over with the other per-run tables. It does so when the parent has at most 262,144
  rows and no more rows than the children that name it, and a column that does not qualify, or any column in a run with
  one job, is read as before. At 4 jobs the history world reads 0.21 times one job's parent rows where it read 2.86
  times, the chain world 0.34 times where it read 1.14, and the temporal world 0.71 times where it read 1.25. The
  process that starts the workers draws the ids of every parent row once, so the temporal world draws 1.12 times one
  job's Philox blocks where it drew 1.07 times. Bytes are unchanged at every job count and across shards.
- The per-column commitment `C1` now hides the column's values and binds them: every leaf that holds a record is hashed with a mask of the state, the column and its own position, derived from the state's blinding value and never leaving it, under the new function `sha256-keyed/2`. A committed state takes the new commitment the next time it is checked, so the `C1` roots and the `leafFunction` of the fidelity record `ship` writes change; `C2`, the statistic, every plan and every run digest do not, and the vault keeps its format. A vector of the commitment is published in `tests/vectors/column-commitment-vectors.json`.
- A delivery reads the rows of an emitted stream about three times faster. It decoded each line with a call
  that built a new JSON decoder for every line; it now builds one decoder for a stream and gives each line to
  it, and a line that is not exactly one clean value goes to the call it used before, so every row, refusal
  and error is the one it was. Every sink gains: on the scaled devices bundle reading a row fell from about
  2.1 to 2.8 microseconds to about 0.6 to 0.95.
- A parent emit made whole in the run's own process (at `--jobs 1`, or an emit too small to be worth workers)
  keeps the two lifetime columns its children read through a date within a linked row's lifetime, and each
  child's slice reads them in place of making the parent rows again. A kept table holds 18 bytes a parent row,
  and one run keeps at most 64 MiB of them (about 3.7 million parent rows), dropped when the run ends. Workers
  and `--shard` runs keep none, and their children make the parent rows as before. At `--jobs 1` the chain of
  four related tables with dates takes about a third less time at scale 100. No run, plan or digest changes.

### Fixed

- The first delivery to a Kafka cluster that has just started no longer fails with `FLX-3505` and `NOT_COORDINATOR`.
  The brokers build their offsets topic when the first group asks for it, and until a coordinator is elected the read
  of a stream's progress is answered `COORDINATOR_LOAD_IN_PROGRESS`, `COORDINATOR_NOT_AVAILABLE` or `NOT_COORDINATOR`.
  The sink now waits for it, up to `timeout`, as it already waited out a topic whose leader was not yet elected.
- A file clone on Linux (`clone fork`) asks the kernel with the `FICLONE` request number of the machine's architecture:
  `0x40049409` on x86, arm, s390x and riscv, and `0x80049409` on powerpc, mips, alpha and sparc, where the direction
  bits sit elsewhere. A machine whose number is not known gets a plain copy. Before, every machine was sent the first
  number. No byte of a fork changes.
- A Kafka login that must stay on this machine (a password over `SASL_PLAINTEXT`) is now given, by each client when it is
  built, the loopback addresses its target's names resolve to. Before, the client library resolved the names again when
  it connected, so a name that answered differently the second time took the login to another address; a name that
  resolves anywhere else is now refused (`FLX-3504`). The check of the brokers a cluster advertises is unchanged: it
  reads the cluster's metadata when a client opens, after the client library has begun to log in to the brokers that
  metadata names, so it stops the run and cannot stop the first exchange with a broker it refuses, and it does not look
  again at brokers the cluster names later. Its message and the how-to now say so, and name `SASL_SSL` for a cluster
  you do not run yourself.
- A registry subject whose schema nests records more than 64 levels deep, or refers to a record that refers back to
  itself, is refused with `FLX-3515` naming the field. It used to end in a recursion error.
- A run made with `FLUX_CHECK_MEMOS` set stops on a memo whose key misses an input where rules are set on arrays,
  rows are made together, a column pass runs, parent rows are read ahead or made whole, and a parent's values
  are tabled. Those places took the mismatch for an error that sends the slice to the rows' path, so the run went
  on with the memo's value. A run made without the variable is unchanged.

## 0.18.0 - 2026-12-19

A minor release. `fluxsim mcp` returns every tool's document under `result` with the `mcp` 2.4 SDK, as it does with
2.3: 0.17.1 on a fresh install, which resolves `mcp` 2.4.0, returns the document's own keys at the top level. A fidelity
property can state the days between two DATE columns (`daysBetween`), and a scorecard that holds one names format
`1-7-0`; every other scorecard keeps its format and bytes. A rule may determine a foreign key. A living clone takes
entries, gives proofs about its tree head and prints the head signed, verifies from its latest checkpoint, and is
forked, exported and collected through the MCP server and the terminal view. A generator plugin can be handed its model from the artefact
store. Upgrading a Kafka delivery: on a cluster of three brokers or more a topic the sink creates keeps three replicas,
and an existing topic with fewer is refused; an unpaced stream now commits every `commit-every` seconds (20 at the
default `transaction-timeout`, now 60 seconds) where it was one transaction, so a read-committed consumer sees a long
stream in parts, and `--sink-opt commit-every=never` restores one transaction. Two paths are faster: a child reads the
parent rows its rules reach in batches, and the Kafka sink builds its records a column at a time and asks the client
for failed delivery reports only. No recorded plan, golden or digest moves.

### Added

- `fluxsim mcp --allow-writes` serves fork, export and collect for living clones, each as a prepare tool and a complete
  tool: `clone_fork_prepare` and `clone_fork_complete`, `clone_export_prepare` and `clone_export_complete`, and
  `clone_collect_prepare` and `clone_collect_complete`. A fork and an export are planned at a tick and bound to the
  clone's head through it; a collect's plan is a dry run of the sweep, bound to the forks it would remove, and the
  complete step refuses when that set changed. They keep the refusals of `fluxsim clone fork`, `clone export` and
  `clone gc`, read the recorded run only from inside the root, and return no path outside it.
  `clone_collect_complete` is annotated destructive.
- The `:` palette of `fluxsim clone tui` takes `fork NAME [AT] [TTL]`, `export DIR [THROUGH]` and `collect [dry-run]`
  for the selected clone. A fork named by a bare name goes under `.flux/clones` and joins the list; a place that is a
  clone or lies inside one is refused, and `--read-only` and Windows refuse all three, as they refuse every action.
- A living clone takes entries: `fluxsim clone entry add CLONE FILE` (and the Python API's `clone_entry_add`) changes what the
  Simulation's `spec.clone.open` lets change, from the clone's next tick. An entry is a multiplier on a continued
  history's hazard of ending (`<emit>.end.hazardPerYear`) or on the rate of its exponential dwell (`<emit>.dwell.rate`),
  or a row of a tracked column's transitions (`<emit>.transitions.<column>`), for a group of levels. The kernel checks
  it against its bounds: a multiplier outside `times`, or past `klPerDecision` or `klPerWindow`, is refused, and a row
  past `klPerDecision` or what `klPerWindow` leaves is pulled back along the tilt path towards the bundle's row, or
  refused when no row on that path fits. It is written to the clone's `entries.ndjson` and synced before the first row
  it shapes, and the leaf of the tick it takes effect at binds its digest, so `clone replay --entries FILE` gives the
  head again and a deleted entry fails `clone verify` and refuses a resume. `clone verify` reads the log, names each
  entry in force by its digest and holds each window to `klPerWindow`; a fork carries the entries in force by its tick
  and diverges by the ones it is given next. `clone verify --json` gains an `entries` line, `none` with a count of 0 for
  a clone with no entry. An entry is flushed through the drive's cache before the command returns. A clone with no
  entry keeps every byte, and the clone must be one no process runs.
- A rule may determine a foreign key. On kernel 0.2.0 a `derive` whose whole value is a foreign key read through one
  link to the same keys (a return that keeps its sale's customer) copies it, and a bounds form over a foreign key to an
  ordered key laid out densely (a return dated four to a hundred and eighty days after its sale) draws a key the parent
  holds inside its interval, with or without a `distribution`. Both were `FLX-6210`. A rule that reads through a link
  such a rule sets is `FLX-6208` in its own emit and `FLX-6210` from another, a band that asks for a share of
  violating rows, a key with gaps and an identifier key stay `FLX-6210`, and the plan lists `foreignKey` on such a
  rule only, so no existing plan, golden or digest moves (EXPR-SPEC-2 section 6, ADR 0022 amendment of 2026-12-17).
- flux-engine-agentic: a client for a model server on a loopback address, in no release (ADR 0044 section 7). It sends one
  `POST` to the chat route with the standard library, and every request carries a JSON Schema in `response_format`: a
  request cannot be built without one, and its schema may use only objects, strings, integers, enums and required fields.
  The request is canonical JSON whose sha256 is the call's prompt digest, which the client checks before it sends a
  byte. A call has one deadline for the whole exchange and a token budget, follows no redirect, ignores proxy settings,
  stops reading at 16 MiB, takes only a reply that says where its body ends, and reads at most 65,536 values. An API key
  is sent only when `ModelClient.from_environment` reads one from `FLUX_MODEL_API_KEY`, and only in the `Authorization`
  header. A call returns the bytes the server sent as received, or a typed record of a timeout or a transport error that
  holds a kind and a reason and no time. `check_conformance` sends a server two fixed requests before a clone starts and
  refuses it (`FLX-4117`) when it answers in prose or in a code fence, ignores the schema, or rejects it; a refused call
  is `FLX-4118`. Nothing runs it yet: `fidelity: agentic` is still refused.
- A generator plugin can be handed its model. A declaration that names the model by its `digest`, `size` and
  `mediaType` (`application/vnd.cncf.model.weight.v1.raw`, the ModelPack model specification's name for one
  uncompressed weights file) has the engine read it from the artefact store the command names with the new
  `--generator-store DIR` option of `plan`, `run`, `apply` and `replay`, by its size and then its digest, before any
  plugin code runs: a model that is missing, truncated, longer or changed by one byte is refused with FLX-3801. Once
  the plugin's statement is checked, the bytes cross to its sandboxed worker in one frame and the plugin's
  `load_model(data)` takes them there; the plugin never opens the store. New codes: FLX-3128 (a model to hand over
  and no `--generator-store`) and FLX-3129 (a plugin with no `load_model`, or one that raised). `plan.json` records
  the model's descriptor under the plugin's `generators` entry, and `EVIDENCE.md` names the bytes the engine handed
  the plugin. A declaration with the digest alone is handed nothing and keeps every byte, and so does every bundle
  without a model. The artefact store's closed table of media types gains the model type, at 1 GiB, which no reader
  in the engine parses (ADR 0040, ADR 0042 section 4 step 3).
- `fluxsim clone verify CLONE --from-checkpoint` (and `verify_clone(..., from_checkpoint=True)`) restores the latest
  kept checkpoint before `--through` and digests, regenerates and compares only the ticks after it, so the time follows
  the tail and not the clone's age. The ticks up to the checkpoint stand on its receipt and tree edge, which must give
  the recorded head, as a resume trusts them, and the ticks after it are regenerated from the checkpoint's own state.
  The window lines are not run, and the report says what was not checked (`scope`, `skipped` and `fromCheckpoint` in
  `--json`); the command does not say the clone holds. Without the flag verify checks the whole clone as before, and a
  clone with no checkpoint after genesis is checked in full. With or without the flag, `clone verify --json` also
  gains `windowLines` (`checked` or `not-checked`), `order.checkedAfter`, `record.verifiedFrom` and `entries.count`,
  and keeps every key it had.
- A fidelity property can state the days between two DATE columns: `daysBetween` declares `columns: [start, end]`,
  `bins` of whole days, an optional `groupBy` (a support column) and a total-variation tolerance, and counts the days
  `end - start` per bin, group by group (SEAM-FIDELITY-SPEC section 2, ADR 0046). It reads DATE columns only: a
  TIMESTAMP column is refused with `FLX-5030`. The profile format does not change, and every `1-8-0` profile stays
  valid: the property reads the table's `datePairs` histogram for the same two columns, and a profile without that entry
  refuses it with `FLX-5037`. The scorecard gains a `daysBetween` row in the `temporal` dimension, and a scorecard names
  format `1-7-0` only when it holds one; every other scorecard keeps the format it named before, byte for byte. A bundle
  that does not declare the kind keeps its digests and plans. flux-stats gains a registered statistic, `daysBetween/1`,
  so its next release is a minor version (ADR 0009). The how-to
  [check transition counts and day gaps](docs/how-to/check-transition-counts-and-day-gaps.md) also shows how a
  `levelHistogram` grouped by the state a record moves from states a transition count table, which needed no new kind.
- The documentation has a research section, `docs/research/`: the published work the engine builds on and where it
  departs from it, the nearest other tools, benchmark results with the commands and digests that repeat them, and how
  to cite the engine. Its 168 sources are one BibTeX file, `docs/research/references.bib`, from which `make docs-gen`
  writes a references page and a page of sources by decision record. `scripts/research_refs.py --check` holds the
  file to a strict subset and `--online` compares each DOI and arXiv identifier with its source's record.
  `CITATION.cff` also names the package on PyPI and the documentation.
- `fluxsim clone prove` gives and checks proofs about a clone's tree head, and `fluxsim clone head` prints the head
  signed. `clone prove CLONE --leaf TICK` writes a document that shows the leaf of a tick is in the tree, and
  `--consistent-from TICK` one that shows the head at that tick is a prefix of the head now (RFC 9162). `clone prove
  --check FILE` checks a document without the clone, and says whether the head it reaches is anchored: by the clone,
  by `--head`, or by a signed head given with `--checkpoint` and `--trust-key`. `clone head CLONE --signing-key FILE`
  prints the head as a C2SP checkpoint in a signed note, Ed25519, under an origin that names the clone, and
  `clone head --check FILE --trust-key KEY` checks one. The proofs were in the engine and nothing called them. No
  tick, leaf, head or digest changes.
- The documentation is checked on every pull request by a new `Docs` workflow, and on a laptop by `make docs-lint`,
  which runs the same pinned tools: Vale for prose (no em or en dashes, FLUX and FLUID in capitals, no Latin
  abbreviations), markdownlint-cli2 for structure, lychee for every link that stays in the repository and its anchor,
  and `scripts/check_citation.py` with cffconvert for `CITATION.cff`, which has to name the version in `pyproject.toml`
  and the date of the newest changelog section, may not trail a newer release tag, and has to be valid Citation File
  Format. `make docs-guards` shows each check refusing a page written to fail it. Every Monday the workflow also checks
  the links to other sites and the sources in `docs/research/references.bib` against their records. The checks found
  markup that the site drew wrongly, now fixed: a pipe inside a code span ended a table cell, so the generated options
  table of `fluxsim story` escapes it.
- The documentation is easier to find your way through, for readers who write code and readers who do not. The landing
  page opens with what you want to do, one linked page for each goal. A new page, [FLUX in plain
  words](docs/explanation/in-plain-words.md), says what FLUX makes and does not claim with no code, and a
  [glossary](docs/reference/glossary.md) gives 40 terms a short definition and a link to the page that explains each.
  Every tutorial, how-to and explanation page ends with a `## Read next` section, the eight long hand-written pages
  open with a short summary, the how-to index is grouped by job, and the decision-record index gains a guide by topic.
  `tests/docs/test_navigation.py` holds these rules.
- Every `fluxsim` command is now held to the documentation. A command has to be run by a `console` or `bash`
  block of a page that the documentation tests run, or be listed in `tests/docs/cli_coverage.py` with the
  reason no page runs it yet, and the list may only get shorter: 31 of the 48 commands are on it today, among
  them the `clone`, `models` and `offline-kit` commands. A pull request that adds a command adds a block that
  runs it, or a list entry with the reason. `make docs-check` runs the check, `python -m
  tests.docs.cli_coverage --list` shows where each command runs, and `tests/docs/test_cli_coverage.py` holds it
  on every pull request.

### Changed

- `clone fork` makes a fork's stream files as file clones where the filesystem has them (APFS, and btrfs or XFS with
  reflinks), through `fclonefileat(2)` on macOS and `ioctl(FICLONE)` on Linux, so the copy time stays about the same
  as the clone grows: 20 ticks of 21 MB took 51 ms and 20 ticks of 336 MB took 67 ms, against 97 ms and 1153 ms by
  plain copy on APFS, on a loaded machine. A filesystem or a pair of folders that cannot clone gets a plain copy, as
  before, and the files are the same bytes either way. A clone is made only of a stream file that is the file the fork
  checked: one that was written after the check is refused. The fork still verifies its parent through the tick first,
  so that time is unchanged; a fork now flushes the drive's cache once at its end, not once a tick.
- A child's pass over its rows reads the parent rows its `within` and `lifetimes` rules reach in batches, in place of
  one parent row at a time. Where a parent is too large to keep whole, every read made it again as a one-row slice (about
  214,000 slices for 181,000 rows of the chain bundle at scale 100); the rows a chunk of the child reaches are now made
  together, through a new `column_rows_at` and `generate_rows_at`, and kept for the pass. One job of that bundle at
  scale 30 takes about a fifth of the time it took. The text a dates rule is written from is kept per column name.
  No run, plan or digest changes: the bytes are those of the one-row path at `--jobs 1`, `--jobs 4` and `--shard`.
  The rows kept for the pass cost memory: one job of the chain bundle at scale 30 peaks about 5% higher.
- The Kafka sink builds a stream's records up to 4,096 rows at a time (fewer when the rows are wide), a column at a
  time, the way the file sinks render their lines: each column's keys, event times and JSON text are worked out once
  for the batch, through a lookup table where a column repeats its values, and each value's JSON is its column texts
  put into a template made once for the stream. Keys, values, headers and timestamps are the same bytes as before.
  Without a registry, building and queueing a change event takes about a third of the processor time it did. A
  refused row now stops the stream when the batch that holds it is built, at the latest when the stream ends, rather
  than when the row arrives; the refusal, its code and its message, and the records sent before it, are as before. With
  `commit-every`, the last part committed before a refusal can end up to one interval earlier, and a resume sends the
  difference again.
- A pull request records its change as a file under `changes/`, not as lines in `CHANGELOG.md`.
  The release pull request folds every file into the release's section with
  `python scripts/changelog_fragments.py fold <version>`, so pull requests waiting to merge no
  longer conflict over `CHANGELOG.md`. A new `Changelog` check fails a pull request that changes
  `flux_engine/` or the source of `flux-stats` or `flux-engine-agentic` without a fragment, unless
  it carries the `skip-changelog` label, and refuses new lines under `## Unreleased`.
  `CHANGELOG.md` stays the release record, in the same form as before, and what it holds under
  `## Unreleased` is folded first at the next release.
- The Kafka sink's transactions are shorter and its errors are acted on by class. `transaction-timeout` is now 60
  seconds, not 900, so a producer that is killed holds back a read-committed consumer for at most that, plus the
  brokers' sweep, where it held it back for up to 15 minutes. An unpaced stream now commits every `commit-every`
  seconds as it goes, by default a third of `transaction-timeout` and at most 30 (20 at the default timeout), each
  commit recording the stream's progress, so resume and exactly once hold; a stream that finishes sooner is one
  transaction, as before. `commit-every=never` keeps an unpaced stream in one transaction, which is refused at 90% of
  `transaction-timeout`, as before, when it does not fit. A stream that runs past the interval is now visible in parts
  while it is sent, and a refusal part-way leaves the parts committed, which a resume skips. The errors of a
  transaction are sorted as the client sorts them: a retriable error is answered by calling again (three calls in
  all), an error that requires abort aborts the transaction at once, and a fatal error ends the producer, which is not
  asked to abort. The `FLX-3505` message says which class it was and what a new delivery does. No record's bytes, keys
  or timestamps change, and no digest moves.

  Upgrading: a consumer that reads with `isolation.level=read_committed` used to see an unpaced stream whole or not at
  all, and now sees it in parts, each part visible once it is committed, when the stream takes longer than the
  interval. An explicit `commit-every` above a third of `transaction-timeout` (20 seconds at the new default) is now
  refused with `FLX-3504`, as one above a third of 900 seconds was before: raise `transaction-timeout` with it. To get
  the old behaviour back, pass `--sink-opt commit-every=never` (and raise `transaction-timeout`,
  with the brokers' `transaction.max.timeout.ms`, for a stream that needs longer than 54 seconds). A delivery that
  stops part-way and is run again resumes from the last committed part, not from the start: the records of that part
  are not sent again, and the rest are. A topic written before this holds one whole stream, which a resume skips. A delivery that stopped after its first part can be run again only unpaced, as it began: with a `pace` it is refused with `FLX-3504`. The producer also gives up on a record the brokers have not acknowledged within about the transaction timeout, so a stall of the brokers longer than 60 seconds now ends the stream, which a new delivery resumes.
- The Kafka sink spends less CPU on each record it sends. The producer now asks the client for a delivery report only
  when a record fails, so an acknowledged record no longer runs a callback in Python, and the call that queues a record
  is bound once for a delivery instead of once per record. A mixed batch of operations also gathers its tokens for
  each operation in one call. A record that fails still stops the commit, and a delivery's receipt still counts only
  what a `read_committed` reader finds on the topic. No record's bytes, keys or timestamps change, and no digest
  moves. Against a single-node broker, a delivery of plain JSON change events ran about 10% faster in records per
  second and used 8 to 14% less CPU; the Kafka how-to guide has the current figures.

### Removed

- `flux_engine.generators.registry.load`, which imported a generator plugin in the engine's own process, is removed:
  only the plugin's sandboxed worker imports one (ADR 0042).

### Fixed

- `fluxsim clone gc PATH`, where `PATH` is a directory a cut sweep left half removed (`.flux-gc-` and 16 hex digits),
  finishes the removal, as a sweep of its folder does. It was read as a clone, or as a folder once its `clone.json`
  was gone, and was not finished.
- The Kafka sink no longer leaves a committed stream on one broker's disk of a larger cluster. A topic it created took
  the brokers' default replication (one replica unless the cluster says otherwise), and it read neither the replication
  nor `min.insync.replicas` of an existing topic. On a cluster of three brokers or more, a topic the sink creates now
  keeps three replicas and needs two in sync (`min.insync.replicas=2`), a `replication-factor` below 3 is refused with
  `FLX-3504` before the topic is created, and an existing topic with fewer than three replicas or a
  `min.insync.replicas` below 2 is refused with `FLX-3514` before anything is sent. A cluster of one or two brokers is
  unchanged.
- `fluxsim mcp` returns each tool's document under `result` with `mcp` 2.4 too, as it does with 2.3. The SDK's 2.4
  release stopped wrapping a dictionary result, so a client got the document's own keys at the top level and a tool's
  output schema changed with the installed SDK. The server now declares the wrapper itself; with 2.3 the tool list and
  every result are unchanged. The `title` members of a tool's schemas follow the installed SDK: 2.4 leaves them out.
- The `fork` and `export` commands of the `fluxsim clone tui` palette refuse a place whose path
  crosses a link or a file, as the MCP tools refuse such a path, so a link under the root cannot
  lead a fork or an export out of it. A bare fork name goes under `.flux/clones`, so a link there
  refuses it too, and the message names that place. A place through folders alone is taken as
  before.

## 0.17.1 - 2026-12-18

A patch release. A topic that the Kafka sink creates keeps every record it is sent, so a history with old event
times is no longer deleted by the brokers' retention check, and an existing topic whose retention would delete such
a history now refuses it with `FLX-3514`: set `retention.ms=-1` on that topic, or deliver to another one. A living
clone writes its commit points through the drive cache on macOS and follows a clock that steps of the wall clock do
not move. A run with several jobs works each per-run table out once, in the process that starts its workers, and a
key laid out on a grid works out the grid point of a drawn date or decimal faster. Every run, plan and digest is as
it was.

### Changed

- A key laid out on a grid works out the grid point of a drawn date or decimal against the kind names held as module
  constants, as the inverse function already did, in place of two enum lookups for every value. The function takes
  about a tenth of the time it took for a date or an integer. No run, plan or digest changes.
- A run with several jobs works each per-run table out once, in the process that starts its workers, and hands it to
  them with the plans: a counted layout, a history's entities per parent and largest count, a period or event layout,
  the source rows of a projection, the thresholds of a weighted pick and a version view. Each worker used to work out
  every table its slices read, drawing and reading the same parent rows again: at 16 jobs the invoice world built 32
  counted layouts where one job builds 2, and the history world 26 counted layouts, 12 period layouts and 13
  projection sources where one job builds 4, 1 and 3. Each now builds what one job builds, and the invoice world draws
  1.35 times one job's Philox blocks at 4 jobs, where it drew 2.2 times. A period layout pickles without its compiled
  `when`, which a worker compiles again. Bytes are unchanged at every job count and across shards. The tables travel
  in the pickle that carries the plans, once for each worker (about 0.7 MB for the invoice world at scale 30), and a
  worker keeps them until its run ends. The process that starts the workers works them out, one after another,
  before it hands them the plans: for the invoice world at scale 420 (504,000 parents) that is about 1 s of its CPU
  time and about 120 MB more resident memory (270 MB against 150 MB at 4 jobs), while the resident memory of all the
  processes together peaks at 1.2 GB where it peaked at 1.9 GB at 8 jobs. No world measured, at 1, 4 and 8 jobs, is
  slower by more than its own spread.

### Fixed

- On macOS a living clone now asks the drive to write out its own cache at each commit point: a tick's segment
  manifest, the checkpoint receipt and the cut of `leaves.ndjson` at repair (`fcntl(F_FULLFSYNC)`). The flush of a
  manifest takes the tick's stream files before it along. There `os.fsync` hands the bytes to the drive, which can
  still hold them in a volatile cache that a power cut empties. A filesystem without the call (a network mount) gets
  `os.fsync`, as before. Each such flush costs 4 to 7 ms on the Apple SSDs it was measured on, against 0.1 ms or less
  for `os.fsync`, and a tick makes two, one for its manifest and one for the directory that holds the rename, so a
  tick takes about 8 to 14 ms longer there; a checkpoint makes two as well, for its receipt and its directory. Other
  writes, and other systems, are unchanged.
- A `live` clone reads the time of day once at each start and resume, then follows it on a clock that is never stepped
  and goes on counting while the machine sleeps (`CLOCK_BOOTTIME` on Linux, `CLOCK_MONOTONIC` on macOS). A step of the
  wall clock (a time sync, a manual change) no longer moves its ticks: a step forward made every later tick late,
  which `--behind fail` refused, and a step back made the clone wait the step out. After the machine sleeps the clone
  catches up, as before. No tick, row or digest changes.
- The Kafka sink no longer delivers a history that the brokers delete right after. A topic it creates kept the
  brokers' default retention of seven days, and brokers delete by record time, so a stream whose event times were
  older (a history from 2024, say) was committed in full and gone at the next retention check: 1,000 records to 0. A
  topic the sink creates now keeps every record (`retention.ms=-1`, `retention.bytes=-1`); the new option
  `retention=SECONDS` (at least 7200) sets a limit instead. An existing topic with a `retention.bytes` limit is refused
  with `FLX-3514` before a producer opens, and one with a `retention.ms` limit before the first record with less than
  an hour of it left is sent (a paced stream before its first wait). A topic that the sink created before this release
  holds the brokers' default retention, so a history older than that is now refused there, where 0.17.0 delivered it
  and the brokers then deleted it: set `retention.ms=-1` (and `retention.bytes=-1`) on the topic to keep it, or deliver
  to another topic. A compacted topic without `delete` is not held to either, and a topic that reports neither value is
  logged and not refused. The sink's clients no longer ask the brokers to create a topic they are asked about, so on a
  broker with auto-creation on the sink, not the broker, creates the topic. No record's bytes and no digest change.

## 0.17.0 - 2026-12-17

A minor release. Profile format `1-8-0` carries a relationship's statistics over its joined rows, and kernel 0.2.0
generates two more forms of rule from them: a `check` of bounds that the Simulation names a column for, and a `percent`
band on a `derive`, a difference form or a bounds form. `fluxsim init` writes rule settings from such a profile and
names the tier of a profile that is not `full`. The engine requires flux-spec 0.6.1 or later in the 0.6 line, so that a
contract forge-cli 0.50 writes is accepted. No performance work shipped in this release.

### Changed

- The engine requires flux-spec 0.6.1 or later in the 0.6 line (`flux-spec>=0.6.1,<0.7`, which was `>=0.6.0,<0.7`).
  The FLUID 0.7.7 preview that flux-spec 0.6.0 carries refuses a contract that forge-cli 0.50 writes: a consumer's
  `audience` and `clearance`, a `contributorKey` under `policy.privacy`, and the masking strategies `scale`, `shift` and
  `permute` (with flux-spec 0.6.0 installed, `fluxsim init` exited 1 with FLX-3105). flux-spec 0.6.1 accepts them, so
  `init` writes a bundle from such a contract and a profile of any tier, and `plan`, `run --verify` and `replay` accept
  it. flux-spec 0.6.0 is refused at import, like any release outside the range. No run, plan or digest changes.

### Added

- Profile format `1-8-0`: a relationship's statistics over its joined rows, the statistics side of step 3 of
  ADR 0011. A relationship entry may hold `name`, `rules` (a rule's share over the rows of the child that join a
  parent, a `levelHistogram/1` over `["false", "true"]`) and `expressions` (a child column less a parent column, or
  divided by one, counted on declared bins), and a table entry a `unit`, the column whose distinct values its output
  checks count. The tables are counts released without noise, so they leave the owner only by the owner's explicit
  choice, which the document states as `withoutNoise: ["joinedRows"]`: the reader refuses them without it, a document
  with a `privacy` block that names it states `covers: partial`, and a run that pins such a profile is graded `P1`,
  with the choice and the place of each table among the reasons its evidence prints. The schema is
  `docs/spec/profile-1-8.schema.json`, and every earlier format reads as before. A document whose confidentiality
  tier is not `full` may not hold them, since a tier's limits are not checked against joined-row statistics (the
  reader refuses it), and a document holds at most 1024 relationships.
- flux-stats: `flux_stats.relationship_tables.check_relationships`, the rule a profiler applies to every joined-row
  table of one child table at once before any of them leaves (PROFILE-SPEC section 3). Every cell, every class of the
  tables that read a common column, every class across the tables and every class of the parent rows holds at least
  `minimumCell` rows and units; where zeros are disclosive, a class of no rows whose published margins each hold rows
  withholds every table, unless the declarations rule it out; and a margin no count publishes is walked over its whole
  domain, so the decision itself tells nothing of which values hold rows. It takes each relationship's join, and
  refuses a call over several relationships without them: the joins link the tables that read one parent column
  through two relationships to that parent, whichever key each matches on. It withholds every table unless the caller
  states the owner's choice to release them without noise. `flux_stats.expressions` forms an expression exactly on the
  grid, and finds the declared bin that holds it.
- A fidelity block's `relationships` entry declares rules and expressions over one of the expose's relationships
  (SEAM-FIDELITY-SPEC section 2), read against the contract's relationships and invariants. `verify` records each one
  as outside, not compared, until FLUX generates across relationships, which fails the fidelity leg (`verify` exits 1
  and `ship` withholds the pack), and a check against a committed slice refuses the block (`FLX-5039`), since a slice
  holds one table.
- Kernel 0.2.0 generates a `check` of bounds form that the Simulation names a column for (EXPR-SPEC-2 section 6):
  the column is drawn inside the interval its comparisons leave on each row, over the row's own columns and the rows
  its relationships reach, from the column's bins, levels, declared range or normal family, uniformly at its grain, or
  from the rule's new `distribution` setting, a histogram relative to a parent value drawn with one 53-bit uniform on
  exact rationals. A row whose interval is empty keeps its own value and is counted as infeasible.
- Kernel 0.2.0 generates a `percent` band of positive width on a `derive`, a difference form or a bounds form
  (EXPR-SPEC-2 section 7): each covered row holds the rule or breaks it at the rule's new `target` setting, or the
  middle of its band, on the rule's own stream, so the rows are the same for any `--jobs` or slicing. A breaking row
  takes the first of 16 candidates from the column's statistics that breaks the rule. The run's receipt counts each
  rule's rows as held, drawn, infeasible or not violated under `rules`, and the evidence pack counts the violations as
  injected on purpose. Kernel 0.1.0 keeps `FLX-6210` for both, before it reads the column's type, and so do a
  dependency, a summary, a window and a rule that determines a key or a foreign key; under it a rule's setting still
  carries `generates` alone, so `target` and `distribution` are unknown keys (`FLX-3105`). No existing plan, run or
  bundle changes a byte.
- `fluxsim init --contract --profile` writes rule settings from a profile's joined-row statistics when the document
  names `joinedRows` in `withoutNoise`: a rule's published share becomes its `target` where its percent band holds it
  strictly inside, and a published expression becomes the `generates` and `distribution` of the one bounds form that
  bounds its column by its parent column. A statistic it cannot place is listed as unused, so `--strict` names it.
  The parameter register labels each number it writes as resting on the statistic it came from.
- `fluxsim init` names the tier of the profile it writes a bundle from when the tier is not `full`. A profile of format
  1-7-0 can state that its release was coarsened, that columns were transformed, or that statistics were perturbed; the
  output was the same for all of those, for a `full` profile and for a profile with no `confidentiality` block. It now
  holds one line ahead of the `profile:` line, for example `profile tier: distorted (3 columns transformed by scale,
  shift, permute; 1 statistic perturbed)`, and `--json` holds the same facts under `confidentiality`, with the table,
  column, kind and family of each transform. A profile of the `full` tier, and one with no block, gets neither, and no
  file of a bundle changes. The line names no column and no statistic.
- flux-stats: public names for units and for relationships. flux-stats now reads profile format `1-8-0` and the
  `relationships` of a fidelity block, and a release that adds a format or a reader is a new minor line below 1.0
  (ADR 0009, amendment of 2026-11-21, point 1).
  `flux_stats.edge_counts.check_edge_counts` takes `units`, which a profiler passes where the table names a unit
  column: a mapping from each row the check reasons about (`("", "")` for the whole column, `(groupBy, group key)` for
  a group) to a `RowUnits`, so that every threshold counts distinct non-null units as well as records. A row missing
  from it, or a count that cannot be true, is refused with `ValueError`; without `units` the check counts records, as
  before. `RowUnits` holds one row's units in all (`size`), in each partition cell (`cells`) and outside the partition
  (`below`, `above`); `edge_partition` names that partition, so the profiler counts units in the cells it names, in
  order. `EdgeStatistic.witness_units` holds, for a `quantile/1`, each group's units below its witness, holding it and
  above it, and a `quantile/1` given `units` without it is refused. `flux_stats.fidelity.parse_fidelity_block` takes
  `relations`, an object with the `RelationsSchema` shape (the expose's `relationship(name)`, each answering with a
  `RelationshipSchema` that names its parent expose and the parent's column types, and the contract's
  `invariant_ids`); a block that declares a relationship without it is refused. The block it returns holds
  `relationships`, a tuple of `RelationshipDeclaration` with its `RuleDeclaration` and `ExpressionDeclaration`
  entries. `declared_value_domain` says whether a declared column type is read as a number, an instant or neither.

## 0.16.1 - 2026-12-15

A patch release. A binding location that carries a credential no longer puts it in a run's lineage or in its provenance
record, and the check that finds one reads a long location in linear time. `fluxsim sample --view protected` accepts
the three FLUID 0.7.7 `policy.privacy` keys that say how a profile releases the sums of sensitive columns. Schema-driven
properties of `spec.clock` and `spec.clone` join the accuracy tests. No performance work shipped in this release.

### Added

- Schema-driven properties of `spec.clock` and `spec.clone` (FLUX 0.6.0, RFC-11). A `clock` and a `clone` that
  `hypothesis-jsonschema` generates from the published schema never make the reference validator's clone check raise;
  a block built from the Simulation's own emit, columns and skill is accepted; and a block that breaks one of eight
  rules (a stream that is no emit, a window that is not a whole number of ticks, an open key that names no emit, a
  `times` range that does not hold 1, a `by` that names no column, a zero tick, an `agentic` skill that is not in
  `skills[]`, or an `agentic` budget window that schedules more calls than the policy's tokens allow) is refused with
  a message that names it. Three committed regression cases replay on every pull request. Tests only: no run, plan or
  digest changes.

### Fixed

- `fluxsim sample --view protected` no longer refuses a contract that carries the FLUID 0.7.7 `policy.privacy` keys
  `contributorKey`, `sensitiveSums` and `perturbation` (FLX-3415, "has key ..., which FLUID's policy does not
  define"). They say how a profile releases the sums of sensitive columns and how a distortion draws its factors, so
  they change no value a row shows, and the view reads none of them. A misspelt key beside them is still refused, and
  so is a masking strategy `scale`, `shift` or `permute`. No run, plan or digest changes.
- The scan that finds a `scheme://` URL in a text, which refuses a credential in a generator plugin's option and in a
  binding location, took time quadratic in the length of a run of letters, digits and signs: about a second for 40,000
  characters, and four times as long for each doubling. It starts where a run starts and finds the same URLs, in
  linear time. A GitLab personal access token (`glpat-...`) now counts as a pasted key there, as a GitHub or Slack
  token does: a plugin option that holds one is refused, and a path that holds one is named by its id.

### Security

- A binding location that carries a credential no longer puts it in a run's lineage or in its provenance record. The
  dataset an expose is written to was named as `scheme://user:password@host:port`, in every OpenLineage event `apply`
  writes (`lineage.ndjson`, and any receiver) and in `column-provenance.json`. The user information of a URL, a user
  name alone included (`hdfs://hive@namenode:8020/lake/loans`), is now left out of the namespace, as OpenLineage's
  naming leaves it out (`postgresql://host:5432`), and so is the workspace of a OneLake URL, which nothing in the URL
  tells from a pasted key. An Azure storage URL keeps its container
  (`abfss://{container}@{account}.dfs.core.windows.net`) on an account's own host (`dfs` or `blob` under
  `core.windows.net`, `core.chinacloudapi.cn` or `core.usgovcloudapi.net`) when the name is a container's (3 to 63
  lower-case letters, digits and hyphens, or `$root` or `$web`) and not a known pasted-key shape (an access key id, a
  GitLab or Slack token); otherwise, and on any other host (a `-secondary` endpoint, a DNS-zone host, a private
  endpoint such as `account.privatelink.dfs.core.windows.net`), the container is left out like user information. A
  query and a fragment were never part of the name. A location that holds a credential the name cannot drop names the
  expose by its id under the `flux` namespace, as an expose with no location is named: an `@` past a URL's host, an
  `@` in a location that is no URL (a JDBC URL's user information, `//user:password@host`, Oracle's
  `user/password@db`), and a credential-named value or a pasted key (`password=`, the `;password=` of a SQL Server
  URL, an access key id, a GitHub, GitLab or Slack token) in the host or path a name would keep, or anywhere in a
  location that is no URL. A name that ends in `key` counts as a credential's, in a path as in a connection string. So
  is a location given as a mapping or a list, or keyed by a credential's name, which no FLUID binding declares. A plan
  in which a dataset is named by its id, or without the user information, workspace or container its location carries,
  says so with `lineageNames: "withoutCredentials"`, which its digest covers, so its plan digest and run id differ
  from 0.16.0's. A plan whose locations hold none of these keeps its bytes.
  `flux_engine.lineage.emitter.dataset_ref_for_binding` returns `None` for a location it cannot name without a
  credential, where it returned a reference; the engine names the expose by its id then.
  The check fails closed, so a location that only looks like a credential is named by its id too, and its plan digest
  and run id differ from 0.16.0's: an `@` in a directory name (`./out/snapshots@2026/loans`,
  `s3://bucket/reports/q1@v2/loans`), a Snowflake stage reference (`@stage/path`), a folder named `license_key=...`,
  `store_key=42` or `date_key=2026Q4`. One shape that resembles a credential keeps its name and its digests: a
  Hive-style partition folder whose name is time and partition words joined by `_` and ending in `_key`, and whose
  value is a number or a date (`date_key=20260101`, `load_date_key=2026-12-14`).
  A plan recorded before replays as it was made, so its `column-provenance.json` still names the dataset with the
  credential: plan again to drop it, which gives a new plan digest and run id. The lineage events of every run, from
  an old plan or a new one, leave the credential out. A bundle with a `fidelity` block still copies the contract, its
  binding location included, into `fidelity-input-*.json` in the run directory; that file is not part of this change.
  No golden moves.

## 0.16.0 - 2026-12-07

Confidentiality profiles, a contract check, and scorecards for runs without a profile. Profile format 1-7-0 carries a
classification, a tier, each column's sensitivity and the transforms applied before a release (`scale`, `shift` or
`permute`), and the engine plans, runs and verifies from such a profile. `fluxsim validate --contract C --profile P`
checks the grade floor before a bundle exists. `verify` and `ship` score a run that pins no profile against what its
bundle declares, and `verify` leaves the scorecard as `scorecard.json` or where `--scorecard-out` says. The `--json`
result format is 1.3, a DECIMAL written with a precision alone reads with a scale of 0, and a weekly fidelity bench scores generated
worlds. No performance work shipped in this release.

### Added

- Profile format 1-7-0, profile request format 1-5-0 and scorecard format 1-6-0 (PROFILE-SPEC.md section 5c,
  PROFILE-REQUEST-SPEC.md section 10, SCORECARD-SPEC.md section 5a, `profile-1-7.schema.json`,
  `scorecard-1-6.schema.json` and their examples; ADR 0020 amended). A profile may hold a `confidentiality` block: the
  source's classification, a tier (`full`, `coarse`, `distorted`, or the last two together), each column's sensitivity,
  the transforms applied before the release (`scale`, `shift` or `permute`, each with a family and never a parameter; a
  `scale` entry may say `sharedFactor: true`, that the family's positive factor is one factor shared by the family),
  the limits a coarse release kept, and the statistics that involve a sensitive column, with a distortion band for each
  statistic of a scaled column. A profile request may ask for a tier, for limits that tighten the profiler's own, and
  for transforms. The files of a run planned from such a profile carry `flux.classification`, `flux.tier`,
  `flux.transforms` and `flux.sensitivity` in their schema metadata, apart from `flux.header`, for the columns the
  file holds and no other, with `outputDigest` unchanged, and `verify` reports them. A scorecard of a run that pins no profile is scored against what its bundle
  declares and says so in a `reference` member. A key's range is closed, so a range of one key has `min` equal to `max`.
  The grade reads none of the block. Every earlier
  document reads as it did and keeps its digest. No bundle, plan or golden changes.
- Profile format 1-7-0 gains a statistic-level perturbation marker (PROFILE-SPEC.md section 5c,
  `profile-1-7.schema.json` and its example; no new format number). An entry of
  `confidentiality.sensitiveStatistics` may hold `"perturbed": true`, which says that the cells the statistic publishes
  carry keyed cell perturbation. It marks the statistic and no cell, and records no parameter, key or table. A perturbed
  entry holds no `distortion`, needs a tier that names `distorted`, and lets that tier go without `transforms`; a
  distorted profile holds a non-empty `transforms` or a perturbed entry.
- `fluxsim verify` leaves the scorecard it forms. A run whose plan pins a profile, verified with that profile, gets
  `scorecard.json` in its run directory whether it passes or not: the document `--json` carries as
  `artifacts.scorecard.document`, written as `ship` writes it, so the file holds the bytes `ship` packs for the same
  run and profile, at every `--jobs`. `--scorecard-out PATH` writes it there instead and leaves the run directory as
  it was. A run directory that cannot be written is no refusal when no name is given: the write is skipped, one note on
  stderr names the directory, and verify exits as it otherwise would. A run handed none of the profile it pins and a sampled verify form no scorecard and write none. `--scorecard-out` is
  refused before any leg runs when no scorecard would be formed for it (a run that pins a profile it was handed none of, or a run that pins none whose bundle has no property to score) (`FLX-3109`), when its directory is a link
  (`FLX-2118`), and when its name is not a regular file, lies inside the state directory, sits in a directory that cannot be written, or sits in a directory the filesystem cannot examine (a part of the path that is a file, a loop of links, a name that is too long) (`FLX-2125`, new); with `--sample`
  it is a usage error. A link at the name itself is replaced and never followed, unless it links to the state or the
  bundle directory, which is refused. The Python facade's `verify` gains
  `scorecard_out`. A name inside the bundle directory is refused (`FLX-2125`), at any depth, so the path has to lie
  outside it: in a project that `fluxsim init` made, where the bundle is `.`, write `--scorecard-out ../scorecard.json`
  or an absolute path, not `out/scorecard.json`. A name given is checked again just before the write, so a path changed while the legs ran is
  refused.
- `plan` says so when a history's rows cannot be laid out within its declared `versions` per entity. The entities of
  each class are the Largest Remainder Method's, and an entity takes a count from its class's low to its high, so the
  bins span from every entity at its class's low to every entity at its class's high. Rows outside that span
  get one note, in the text and in `--json`'s `period_end_notes`, that names the table, its rows, its entities and the
  rows the bins span: with 1000 entities and bins 1, 2, 3 and 4 at 0.5, 0.3 and 0.2, that is 1700 to 1900
  rows, and 2000 or 1200 rows each get the note. The span is a bound, not a promise: inside it no note is printed, and
  the layout can still leave an entity outside its bin, above the top bin or below its class's low. Before, 2000 rows left 5 versions on an entity above the top bin and 1200 rows left no
  entity in the last bin, and nothing said so. The counts, the rows and every digest are the ones before: the note is
  advice only and is in no plan document.
- `fluxsim validate --contract C --profile P`, with no bundle, checks the grade floor before one exists: it refuses
  (`FLX-4005`) with the columns the FLUID contract labels with a sensitivity whose minimum grade the profile's grade is
  below, as `plan` does (at most ten named, then "and N more"), and says the contract is valid when every labelled
  column meets its floor. The contract is first held to the FLUID schema as a bundle's is, so a label FLUID does not
  define (`PII`) or a malformed expose is refused with `FLX-3105`, and a contract of another shape is a refusal and not a
  traceback. A `--profile` that cannot be read or is not a profile gets the profile reader's own refusal (`FLX-5036`).
  It compiles every expose, labelled or not, so an expose `plan` would refuse is refused here too and is
  not called valid. It reads two files and writes nothing. It holds every expose in the contract to the floor, because with
  no bundle the set a Simulation emits is unknown (`plan` checks only the exposes it emits), so it can refuse a
  contract whose unemitted exposes `plan` would never grade. A column name is read in NFC as `plan` reads it, so a
  label on a name written in decomposed form is refused (`FLX-4005`) here as it is there. A pass does not cover the ceiling on the privacy ledger, a floor a
  Simulation raises (`minimumGrade`), a labelled column of a reference expose or a generator plugin that lowers the
  grade, all of which need a Simulation and stay with `plan`; the result says so with `ledgerCeilingChecked`,
  `raisedFloorsChecked`, `referenceExposesChecked` and `generatorGradesChecked`, each false. A bundle together with
  `--contract`, or `--contract` without `--profile`, is a usage error, and `fluxsim validate` with no bundle and no
  `--contract` now says `give a bundle directory, or --contract and --profile` (exit 2 as before) in place of
  argparse's required-argument text. The same check is `validate_grades(contract, profile)` in
  `flux_engine.stages.validate` and `flux_engine.engine`. The `validate` result schema lists the new artifacts `grade`,
  `labelledColumns` and those four keys, and `formatVersion` is `"1.3"` (RESULT-SPEC.md section 5). No plan, bundle or
  golden changes.
- `fluxsim verify` and `fluxsim ship` score a run that pins no profile against what its bundle declares (scorecard
  format 1-6-0, SCORECARD-SPEC.md section 5a). Each property of the `fidelity` blocks is compared with the statistic
  its column's declarations fix, formed in exact arithmetic as the generator forms the draw: the mean and the
  `marginalHistogram` of an integer or decimal column declared by bins and weights or by levels, the mean of an
  integer column declared by a range alone (drawn uniformly), and the `levelHistogram` and `support` of a column
  declared by levels. Any other property is `censored`, including the properties of a decimal column declared by a
  range alone (a bounded normal) and of a column whose range bound or bin edge is not a point of the column's own grid
  (an integer edge of 2.5, a DECIMAL(8,2) edge of 2.505), which the draw rounds onto the grid. The scorecard names `reference: {"kind": "declarations"}`, holds no `profile` and
  no threshold, reports its shape flags as `not checked`, and a bundle with nothing to score has no scorecard. `verify` leaves it as `scorecard.json` (or where
  `--scorecard-out` says, which a run that pins no profile may now name), the bytes `ship` packs; `ship` accepts a
  `scorecard.json` in such a run's directory when its bytes are the ones formed and refuses any other (`FLX-8001`).
  `--profile` is still refused for such a run (`FLX-3109`). A property that comes out outside or refused
  fails neither `verify` nor `ship`. A run that pins a profile is unchanged.
- `flux-stats` reads profile format 1-7-0 and its `confidentiality` block (PROFILE-SPEC.md section 5c): the
  classification, the tier, each column's sensitivity, the transforms, the coarsening limits and the sensitive
  statistics with their distortion bands or perturbation marker. A document that breaks the rules of the block is
  refused, naming where and never repeating a value; every earlier format reads as it did.
- `fluxsim init`, `plan`, `run` and `verify` take a 1-7-0 profile whose columns were transformed before release. The
  engine assumes nothing about the absolute values, the calendar or the level names of a scaled, shifted or permuted
  column, and plans from the profile as it stands. No bundle, plan or golden changes for a profile without the block.
- `flux-stats` reads profile request format 1-5-0: the `tier` (`full` or `coarse`), the `coarsening` limits and the
  `transforms` of PROFILE-REQUEST-SPEC.md section 10. A request that breaks their rules is refused with `FLX-5038`,
  naming where and never repeating a value; a request without the keys reads as it did.
- A plan from a profile that holds a `confidentiality` block records it under `confidentiality`: the classification,
  the tier, and for each table its class, its transforms (column, family, kind) and the sensitivity of its columns,
  for the columns the plan writes and no other, never a factor, an offset or a measured value. A column the profile
  names and the contract leaves out has no transform or sensitivity entry in the plan or an evidence pack, and a table
  the plan writes no column of keeps its class only. The Parquet and Arrow IPC sinks read that key from the recorded
  plan and write
  `flux.classification`, `flux.tier`, `flux.transforms` and `flux.sensitivity` into each file's schema
  metadata, apart from `flux.header`; `outputDigest` is unchanged. A plan from a profile without the block has no key,
  and every file is what it was.
- `verify` reports the classification, the tier, the transforms (table, column, kind and family) and the JSON pointers
  of the perturbed statistics of a profile that holds a `confidentiality` block, beside the grade and under a
  `confidentiality` key of `--json`. It names no factor, offset, permutation or value, the run is scored as before,
  and a verify of a profile without the block prints and emits what it did.
- `verify` does not run a consumer question against a profile that holds a `confidentiality` block when the question
  reads a transformed column (`permute`, `scale` or `shift`) in any form other than a provably relative one, or names
  an exact count that a perturbed statistic publishes and carries no `tolerance`. The relative forms are a count or
  share of rows, a ratio of two quantities of one `scale` family that says `sharedFactor: true`, an order comparison
  between two columns of one `shift` family, and a `scale` column of a family that says `sharedFactor: true` set against
  an average, sum or extreme of a column of its family (a `shift` column against an extreme) with no literal and no
  arithmetic; a `scale` family that says nothing of its factor may have one for each contributor, so a ratio or an
  extreme of its columns is skipped as an absolute question is; a negation, a function, arithmetic, a case, a cast or a form that cannot be resolved is skipped, so
  the rule fails closed. The scorecard's `queries` dimension names it with the new status `skipped` of scorecard
  format 1-6-0 and a note that names the column or the pointer and no value; it is in no share and a scorecard
  without a skipped row keeps its format and bytes. A profile without the block skips nothing.

### Fixed
- A refusal that quotes a whole number of hundreds of digits quotes its first and last digits and its digit count
  instead of every digit: a seed of 400 digits made `FLX-2202` a line of 499 characters, and a `limits.seconds` or
  `calibration.evaluations` of that length did the same to `FLX-3614` and `FLX-3616`. A number of 40 characters or
  fewer is quoted whole, as before. `FLX-2202` now also states the range, `-9223372036854775808 to
  9223372036854775807`. A number past the interpreter's limit on integer text is named by that limit, where a
  message could have raised. No run, digest or byte changes.
- A key's range is closed. `fluxsim init` declares a one-row table whose profile publishes its key's `min` and `max` as
  one value over that one key, instead of assuming the key spans 1 to the row count: the row takes the value and every
  foreign key that points at the table takes it too. `flux_stats` reads a one-column key's range with `min` equal to
  `max` as one key (an expose read from a contract names its whole keys in `key_columns`), and any other column's
  range still needs `max` above `min`. `--scale` below 1 keeps such a key's one value instead of refusing it with
  `FLX-3405`, and above 1 grows the range from it by whole steps of the column's grid. A column of a key of several
  columns, and a key that is also a foreign key, keep the span `init` gave them before.
- `DECIMAL(p)` reads as `DECIMAL(p,0)`, as the SQL standard and FLUID SQL/1 read an omitted scale, instead of being
  refused with `FLX-3001` (and with `FLX-3412` by `fluxsim sample`). The contract keeps its own spelling and its
  digest. A bare `DECIMAL` is still refused, and so is a precision or scale that is not ASCII digits or that runs past
  eighteen digits once leading zeros go, or whose parameter is longer than thirty-two characters, leading zeros
  included, with `FLX-3001` rather than an uncoded error. Nothing that planned before moves:
  recorded plans and goldens keep their bytes.
- The fidelity bench's unique exact matches gate on the grid sits above the measured run-to-run spread of the
  release's noise, by route: AIM plus 0.86 points for an MST release (the 0.5 margin plus three standard deviations
  of 0.12) and plus 0.56 for an AIM release (three of 0.02), where the old bar of 0.5 sat at the mean of one MST cell
  and turned a run red on noise alone. A route label the bench does not make is refused. A memorising self-test row
  (2% of the real rows copied in) must fail it; a 0.5% copy on tx2019 is below the MST bar (the gate catches 1% or
  more there). The k-marginal bar and the two known gaps are unchanged. No run, plan or digest changes.

### Changed
- The vendored FLUID SQL/1 conformance vectors are the forge-cli file at its latest commit, vectors 1.2.0 with 327
  vectors where the copy had 1.1.0 with 318, and the test pins the file by its digest and its commit as before. Nine
  vectors are new, for a relationship to a table with a validity window read by its entity or as of a date column.
  flux-expr/2 refuses a path across such a relationship, so the three of them that expect that refusal pass, and the
  other six are listed as expected failures that each leave the list when flux-expr/2 reads them (EXPR-SPEC-2
  sections 11 and 13). No expression, run or digest changes.
- The `--json` result format is 1.3, one minor version above 0.15.0's 1.2 (RESULT-SPEC.md section 2): it adds the
  `validate` artifacts above and the `confidentiality` artifact of `verify`, also under a `run`'s `verify`, present
  only for a profile that holds a confidentiality block. A consumer of format 1 reads both as before, since it ignores
  a key it does not know. A test now holds every result schema's keys to the last released format version, so a key
  added without raising the minor, or one removed within a major, fails it.
- A weekly fidelity bench (Sundays, 03:17 UTC, and on dispatch), outside the required checks and outside the engine's
  install
  (`.github/workflows/fidelity-bench.yml`, `docs/accuracy/FIDELITY-BENCH.md`). Its `quality` job scores generated
  multi-table worlds (a gym, a library and a garden) by the SDMetrics 0.33.1 report properties, reimplemented with
  NumPy in `tests/accuracy/fidelity/s_metrics.py` (SDMetrics is MIT licensed and is not a dependency), against a bar
  of 0.90 for each quality property and 1.0 for each diagnostic. Its `crc` job scores excerpts of the NIST CRC archive
  with SDNist in a virtual environment of its own, against the archive's AIM rows re-scored by the same SDNist, on a
  release that forge makes at the rho each epsilon needs. Each job carries a deliberately weakened generator setting
  and must report FAIL for it, and uploads a scored table as an artifact. The CRC job's range reads,
  program runs and unique exact matches are guarded: it refuses a server that ignores `Range`, an
  archive or member whose size is not its pin, and a program past its time limit, it writes the rows
  scored so far when a run stops, and it compares the unique exact matches of both sides on the same
  coarse grid. Two `national2019` cells that miss the bar (epsilon 5 and 10, by 90 and 97 points,
  where AIM clique selection is refused and the route falls back to MST) are listed as known gaps:
  reported as such with their size and green while they miss, and red once one passes, so the list
  cannot go stale. Nothing is committed from CI, no CRC data is
  kept in the repository (only fetch URLs and sha256 pins), and the engine, its extras and the default test run
  import no SDNist. A pull request that changes the bench or its workflow runs the full matrix on every push to it
  (a newer push cancels the stale run), with read-only permissions and no secrets; other pull requests
  do not run it. Every row of the CRC table names the clique method that ran, and a fallback from AIM
  to
  MST is counted in a summary line. No run, plan or digest changes.
- `verify` writes `scorecard.json` into the run directory when it can, and says so on stderr when it cannot. `ship` of
  0.15.0 and earlier refuses a run directory that holds that file (`FLX-8001`), so run `verify` and `ship` from the
  same version.
- A run that pins no profile is gated by its scorecard where it was not before. A measured `minCredibility` floor that a
  declared property misses now fails `verify` (exit 1) and withholds `ship`, as do the lines that fail the run (a
  rule, calendar or exposure line), the last also making `met` false; a bundle that declares a floor and verified
  green on 0.15.0 can now fail.
- The fidelity bench page quotes the CI run's figures for all three CRC excerpts at epsilon 1, 5 and 10, and the
  two `national2019` known gaps read 101 and 110 points below the AIM rows. A known gap reports the size of what it
  misses: k-marginal points below AIM, unique-exact-match points above it, or both, in the row, the `known gaps:`
  summary line and the JSON `gap` field (now a string).

## 0.15.0 - 2026-12-07

Living clones, a privacy ledger, generator plugins in their own directory, and a quicker start. A bundle's world can be
kept running on a clock: `fluxsim clone start`, `step`, `resume`, `up` and `replay` run a history's continuation one
tick at a time past the end of its recorded history, with checkpoints, `clone verify` reads a clone back, `clone export`
writes it as a run, `clone fork` and `clone gc` branch and collect clones, and `fluxsim mcp` and `fluxsim clone tui` show
them to a connected program and in a terminal. The profile reader reads format 1-6-0 and flux-stats reads profile
request format 1-4-0; `fluxsim init` writes histories and periodic tables from a profile, and a clone's continuation.
A run keeps a privacy ledger that composes the loss over a set of records into one total and holds a run that meets a
floor of P3 or P4 to a ceiling, `plan` writes a privacy receipt, and `verify` checks a signed privacy statement offline.
A generator plugin is installed into a plugin directory of its own and runs in a worker process under a sandbox. A bundle
may keep a blob too big for its YAML in an artefact store, `fluxsim sample` has a protected view, every `--json` result
carries a format version, and `plan`, `apply`, `run` and `replay` report their progress as events. A run starts its
worker pool right after the load, takes each slice back as one block, imports only the stages it calls, and can check
every memo it keeps. The entries below state each limit. flux-stats 0.15.0 adds noise merging and the privacy statement
reader and writer.

Breaking for earlier runs: a contract that holds a decimal is now digested as the specification digests it, so the
output and run digests of an unpinned emit differ from 0.14.0 and a run recorded earlier does not replay to its digest;
a reference expose whose contract does not declare it Public is refused (`FLX-3105`) by `validate`, `apply --run-id`
and `replay` as well as `plan`; a pinned release that spends more than rho 1 is refused (`FLX-4010`); and a generator
plugin installed in the engine's own environment is refused (`FLX-3117`), so it must be installed into a plugin
directory with `--generator-path`.

### Changed

- A run with more than one job starts its worker pool right after the bundle is loaded, so the workers start while
  the run compiles, simulates and plans, and each worker takes the plans once, the first time it needs them. The
  pool is sized from the rows the emits declare, by the rule the run sizes it with from the rows they are planned
  to hold; when the two differ, the early pool is closed and the run starts the pool it would have started. A run
  starts its pool early where workers keep the current directory off their path with nothing changed in the
  environment, as under `fluxsim`; a host that runs without `-P` and without `PYTHONSAFEPATH` starts it when the
  rows are made, as before. A run refused before its rows does not wait for a worker to start.
- A worker hands each slice back as one block of framed lines instead of one object a line, and the run digests
  the stream and writes the emit file from those blocks without joining them into one more copy. A one-job run
  frames its rows into one block the same way. The rows, bytes, digests and refusals are the ones before, at
  every job count and shard. On a 16-CPU machine, a run of 2.68 million rows took 1.51 s against 1.63 s at 12
  and at 16 jobs, and its largest process held 240 MiB against 749 MiB at 12 jobs; no benchmark world is slower
  by more than its own spread, at 1, 4, 12 or 16 jobs.
- A run imports less before it starts: `verify` and `ship` load only for a run that asks for them, the
  stored-generator check only for an `apply` of its own plan, and authoring only for `init`. A plain run of the
  related-star fixture loads 231 engine modules instead of 291, and a start-up budget test holds that line. A
  worker's refusal now carries its catalog entry, so the run raises it again even when the module that registers
  its code was never imported in the run's own process. A one-job run of that fixture started in 466 ms instead of
  503 ms; no benchmark world is slower by more than its own spread, at 1 or 16 jobs.
- A run forgets the counted layouts, the association pairings and the entities per parent it worked out when it
  ends, as it already forgot its history layouts, so a long-lived process holds none of them between runs. The run
  hands its pairings over in its result (`PipelineResult.pairings`), as it hands over its history layouts, so the
  plan's association report and notes read them without working them out again. Each was kept under a key that holds
  everything its build reads, so no row, byte or digest changes.
- The profile request specification (PROFILE-REQUEST-SPEC.md section 8) has `fluxsim init` ask for the history of
  every table whose contract declares a validity window, with a profile or without one: the first request, written
  from a contract alone, asks `history: {}` for each such table and so names format 1-3-0, and a request beside a
  bundle asks it of each such table it holds when the profile publishes no history for it, and of every such table
  it holds when the profile is a private release. `nullCount/2` is still asked only for a private release. A request for a contract with no validity window
  keeps its format and its bytes. The `init --history` file may carry `lifetimes` entries, checked as a bundle's are,
  each replacing the one `init` would write for its emit (the entries that read an emit's lifetime are written
  against the one in force), so a history whose parent holds `lifetime: true` can be
  declared in the file.
- `init` reads a periodic table's rows per period and its kinds from the profile. A periods entry used to write one
  row for each (version, period) pair, whatever the table's published size. Its rows per entity (the relationship's
  mean children per entity, else the table's row count over the entities it counts) are now read over the pairs per
  entity a plan of the bundle holds, which gives the rows a pair takes. Each level of the table's one categorical
  column of its own (one the history does not hold, not the period column, no key, and no NULL) is a kind that writes
  its level (`overrides`) and takes its share of the pair's rows, as a count shape over two whole counts with that
  mean. A withheld count keeps one row a pair, a level histogram not published whole keeps one kind, and the notes say
  why. A bundle moves only where its contract has a table init projects as periods and the profile counts its rows per
  entity or publishes the levels of such a column; no plan of an existing bundle and no recorded plan changes.
- The privacy and profiling skill shows the owner's `fluid profile` call as a private release (`--privacy-unit`,
  `--rho 0.25`, `--release-record`) and says that an output-checked profile needs `--allow-non-dp-release`, since
  forge-cli makes a profile a release under differential privacy by default and refuses a rho above 1.
- The engine needs flux-spec 0.6.0 or later, below 0.7 (`flux-spec>=0.6.0,<0.7`), and implements FLUX 0.6.0. An
  audited decision is checked against the newest enforcement schema the installed release carries, so a decision
  with a `windowRemaining` is accepted.
- `fluxsim init` asks the history of every table whose contract declares a validity window: exactly one natural
  entity, and a start and an end of one `DATE` or `TIMESTAMP` type, the test a history is written by. A first
  request written from a contract alone asks `history: {}` of each such table; a request beside a bundle asks it of
  the tables it holds, for an exact release where the profile publishes no history and for a private release of
  every such table. A request that asks a history for a private release, and every first request that asks one,
  holds the default weights of request format 1-4-0: 1 for each other class it asks and, for `history`, the number
  of those classes, so the history members get at least half of the owner's total. A request beside an exact
  release names 1-3-0 and holds no weights. A request beside a private release now asks the history only of tables
  with one natural entity and a start and an end of one type, where it asked any table with both window ends
  before. Requests for contracts with no validity window keep their bytes (PROFILE-REQUEST-SPEC.md sections 8 and 9).
- `fluxsim init --history` gives a declared history entry the contract's lifecycle where the file sets none: the
  natural entity's `lifecycle.activation` as its `activation`, and its `lifecycle.endMarker` as a `finalVersion`
  end whose share is the rows the marker's column holds on its value over the entry's entities, as init's own
  history writer does. A member the file sets keeps the file's value, and each member given says so in the notes.
- `fluxsim init` holds a history it writes inside its parents' lifetimes (`parent.lifetime: true`) where the bundle
  gives the parent expose a `lifetimes` entry and the parent is not itself a history, so a version never starts
  before its parent row or outlives it. The key is written only where the declared numbers prove that no parent row
  can leave an entity no room for a version, at any scale: the parent's start range and lifetime (a duration
  histogram or the end's range), the contract's range rules on the history's validity columns, and the history's
  own window and `until`. A parent
  that is itself a period (the child of a `within` lifetime) and a history a projection copies prove nothing. Where
  they do not, init writes no key and says so in its notes. The authoring check now reads the parent's lifetime as
  `plan` does.
- The parameter register lists a history declared with `fluxsim init --history` one member at a time, as it lists
  a history init writes (`entities`, `versions`, `start`, `length`, `reasons`, `parent/minChildren`, `end/share`
  and each tracked column's `initial` and `transitions`), so `fluxsim fit` can move one member of it.
- Every release of one set of records shares one lifetime budget of rho 1, and no option raises it. Each release
  counts by the rho its loss bounds (a stated rho, a pure-DP or Laplace epsilon as epsilon squared over 2, a Gaussian
  or discrete Gaussian by its noise), a partial release too and `k^2` times at a finer unit, and the releases of one
  set of records may spend at most rho 1 whatever floor the run must meet (`FLX-4010`). A release with no rho bound,
  an approximate-DP event at a delta above 0, is refused, as is a set of records the ledger cannot compose. The
  built-in ceiling is the smaller of epsilon 10 and the ledger's conversion of rho 1 (about 9.52 at `1e-9`), and a
  `maximumLoss` above it, at the built-in delta or its own, is refused (`FLX-3105`). A profile or a `P4` generator
  whose stated loss alone is past the budget is refused when `plan` or `ship` reads it, before any row is made. A run
  that must meet a floor of P3 or P4 is still refused a partial ledger (`FLX-4005`). No recorded plan or golden moves
  (ADR 0041, the amendment of 2026-12-02).
- A generator's account whose `privacyUnit.follows` reaches a table by two relationships, follows one into the
  unit's own expose, starts from a parent the unit does not reach or runs in a cycle is refused (`FLX-3105`), as the
  profile reader already refuses such a profile: a ledger unit names each step by its child table alone.
- `init` writes a reference expose (a table copied whole from a profile's `references`) only where the contract's
  own expose declares `policy.classification: Public`, and generates any other from its statistics; `plan` refuses
  `reference: true` on an expose the contract does not declare public (`FLX-3105`), and so do `validate`,
  `apply --run-id` and `replay`, since they read the same rule. 0.14.0's `init` wrote such bundles, so a recorded
  run of one no longer replays; give its expose the classification and the bundle makes a new run. `ship` refuses (`FLX-8003`),
  before it commits or packs anything, a pack that would carry the committed slice: a slice inside the bundle or the
  run directory, or a file there with a slice's bytes (ADR 0023, the amendment of 2026-12-03).
- Ship leaves the state directory out of the evidence pack, and any state directory an earlier run kept inside the
  bundle, and refuses (`FLX-8003`) a state directory that is the bundle directory itself, or a bundle directory an
  earlier run used as its state directory.
- The privacy ledger keeps the Laplace curve of each scale it has computed, so a plan that composes the same entries
  more than once computes each curve once. The values are the same to the last digit, and no plan or golden moves.
- `fluxsim plugins --json` no longer gives each generator the `editable` and `outside` keys, and gives it `refusal`
  instead: the reason the plugin is refused, empty when it is not. The text marks a refused plugin
  `(refused: REASON)`, and an empty list reads "none found".

### Fixed

- `verify` refused (`FLX-5005`, "the two sides group into different sets") a grouped property whose profile withheld
  a group when the run held no record of that group. A withheld group's count is unknown, possibly zero, so it is no
  count the rows must reach: the group is now left out on both sides, as it already was when the run holds records
  of it, and the other groups are compared, in a full comparison and on a sample alike. A group the profile publishes
  records of that the rows lack is still refused. A profile with noisy cliques beside exact statistics, whose cliques
  draw no record of a level the exact statistics withhold, now passes `run --verify`.
- `init` said "a rule of the contract sets" a column that a noisy clique draws, in the ledger note of a grouped
  statistic it leaves unused because of it. The note now says that a clique draws the column.
- `init` wrote a periods entry that kept writing periodic rows after an entity's end when the contract ends entities
  by a marker (`lifecycle.endMarker`): the marked version is an entity's last and stays open to the window's end, so
  it held every later period. Each kind of the entry now has a `when` that leaves the marked version out, such as
  `status IS DISTINCT FROM 'ENDED'` (a version whose marker column holds no value keeps its rows), joined by `AND` to a `when` the kind already has; the value is written as a literal of the
  column's type, quoted by the expression writer. A marker column the periods cannot read leaves the table
  unprojected, with the reason. A contract without an end marker writes the bundle it wrote before.
- `init` carried a tracked column whose release withholds one row of its moves, or whose every move is a withheld
  cell, so every later version kept the column's first value. A withheld cell of a published row still shares what
  the row's size leaves, and now shows that the column moves when that is more than nothing or the size is withheld
  too. A withheld row is read as an even move to every level the column declares and can move to (not its own
  level, not the end marker's value, not a level the contract drops), as a row with no data reads under a uniform
  prior, when a published row of such a level shows a move and a chain can reach the row's level; where those rows
  could not fit in a bundle file, the column is carried. The ledger note of the column's `transitions` and the notes
  `init` prints name each row read that way, and the register marks each one assumed. Where several columns would
  be tracked and the release publishes no `reasons` to share the changes between them, a column whose reading rests
  on withheld counts (a withheld row, or moves no published count shows) is carried, so the history is still
  written. A `transitions` withheld whole is still carried. A profile that withholds no cell of a tracked column
  writes the bundle it wrote before (ADR 0017, amendment of 2026-12-01).
- A clone directory whose creation was refused after it made the missing directories above it now removes them. A
  reader's check no longer refuses a tick a live writer committed after the reader loaded. A clone directory handle
  whose write failed part way takes no further write until the clone is opened again, which repairs it. A stream
  file of a clone that does not end in a line feed is named as such, and the step-rate refusal of a `dayBefore`
  chain names its extra day instead of saying that records are dates.
- `init` read a noisy history member as withheld when every one of its cells stood inside the noise, and wrote no
  history when the member was `versionLength` and the end column had no histogram to derive the lengths from. Adjacent
  bins of a marginal histogram member that are inside the noise alone are now read together where their sum clears
  the floor of a sum of that many cells (the union bound over every run of bins), and spread over the bins by their
  widths. The members that count the entities (`versionsPerEntity`, `firstStart`, `lastVersion`) and those that count
  the pairs of versions (`versionLength`, `chain`) share one total, the inverse-variance mean of what each states held to
  what the table and its entity key can hold, and each noisy one is projected onto it. Where the lengths stay withheld
  and nothing derives them, they are drawn evenly over the days an entity's versions share, from the mean first start
  to the window's end, and the ledger and the notes say so. The ledger's `noise` entry of a member gains `read`,
  which says what was merged and projected. A release whose members clear the floor and agree on their totals writes
  the bundle it wrote before (ADR 0019, amendment of 2026-12-02 on a noisy history).
- `init` drew a whole-number foreign key into a table the profile publishes whole (a catalogue) by picking a
  catalogue row uniformly, even when the profile counted the key by level over the catalogue's keys. It read the key
  as a number, a placeholder over the span of the key it references, and never as the categorical its level
  histogram names. Such a key now declares those levels, as a text key already did: each catalogue row takes its
  share of the children, withheld cells share what the published counts leave of the total, and noisy counts are
  read through their point estimate. A key whose counts name a level that is no published key, that has no counts,
  or that the profile lists among a table's history columns keeps the plan it had. A bundle moves only where its
  contract has such a key and its profile counts it; no recorded plan changes.
- The exact YAML read (`flux_stats.exact_yaml`, the read a bundle's digests are taken over, and its check before the
  reference validator) kept the last of two equal keys in a mapping and dropped the first with no word, so a digest
  could cover a document other than the one written. A mapping that writes one key twice is now refused
  (`FLX-3105`), naming the key and the line and column of both, never a value. Keys are equal as either the exact
  read or the reference validator builds them: `1`, `0x1` and `true` are one key, and so are `1` and
  `1.0000000000000000001`, which the validator builds as one float. A key written again through an alias is a repeat
  too. A key a merge key (`<<`) copies still gives way to the mapping's own, and a mapping that writes the merge key
  twice is refused: one merge key names several mappings as a sequence. The skills check names a repeated key in
  the reader's words, with both places.
- A clone command killed while genesis regenerated the recorded run (`kill -9`, or a `SIGTERM` Python does not turn
  into an exception) left its `flux-clone-*` scratch directory in the temporary directory, holding a whole run. The
  scratch directory is now held by a `flock` on itself while its owner lives and marked as a scratch directory of
  this host, and every clone command first removes each one whose lock it takes: only a name `mkdtemp` makes, a real
  directory of mode `0700` the user owns, never a link, and never one a living process holds. One with no marker
  (an older engine's), a marker cut short, or a marker naming another host is removed only once it is a day old. Nothing is swept from a temporary directory another user could rename
  entries in, one sweep looks at no more than 256 names, and on a file system with no `flock`, or one that keeps no
  mode or owner, the directory is used unlocked and nothing is swept. Windows keeps the old behaviour. A tick length that is not whole seconds is now
  written with a fraction of a second in a clone's messages, never dropped.
- `fluxsim clone verify` printed the stored head unlabelled when a stored tick was not the one the bundle gives; it
  now says it is the stored head and not the bundle's, and `--json` gives `head` as null with the stored one in
  `storedHead`. A bundle that is not a directory now exits 2, since nothing was checked, and the report gives the
  clone's tick length (`tickMs`, a decimal string as in `clone status`), which the head depends on.
- `init` now keeps a DATE column that only a periodic table declares, such as a billing date, inside its row's period
  and inside the validity of the row's version. It used to fall anywhere in the window, so most rows held a date
  outside their own period. The bundle lists such columns in a new `dates` member of the `periods` entry, and
  `verify` reports `period:dates_within` for it. A bundle without `dates` is read, hashed and generated as before.
- `fluxsim fit` stopped with `FLX-7101` when a candidate moved one share of a list of shares (`levelWeights`,
  `binWeights`, `weights`, a `*WeightsGiven` row), since the list no longer summed to its total. The other elements
  of that list are now scaled by one factor so the list keeps the total it had (1 for shares, the sum of the weights
  for relative weights), in the candidate that is run and in the patch and calibrated bundle written, as plain
  `replace` operations registered as calibrated; every other list keeps its bytes, and so does a list that is not
  plain numbers. A move that leaves the others nothing, a list whose other elements are all 0, or a rescale that
  would write a share below 0 is refused with `FLX-7101`, naming the list. A list another of whose elements is not an
  assumption or default number is refused with `FLX-3705` before the first run, since the fit would rewrite it.
- `fluxsim init` refused its own bundle with `FLX-3105` ("provenance.contractDigest mismatch") for a contract that
  holds a number with a fraction or an exponent, such as `completenessTarget: 0.95` under an expose's `qos`. The
  engine digested such a number as a string, and the specification's validator digests it as a number, so the two
  named the contract by different values. A contract is now digested as the specification digests it
  (`flux_spec.validate.canonical_digest`), each decimal written as the RFC 8785 number it is (`0.50` is `0.5` and
  `1.0` is `1`), by the writer in `init`, the seam, `ship` and the profile request. A decimal that has no such
  number (past what a double holds) is refused with `FLX-1003`. A contract without a decimal keeps its digest, and
  so does every bundle and recorded plan made from one. 0.14.0 and earlier have the same fault. `ship` reads the
  bundle's own contract exactly for its checks, so a contract with a decimal is no longer withheld, and a bundle
  whose contract file is not the one the seam attestation recorded (`0.95` respelled `0.950`) is withheld by
  `contract.inBundle`. An unpinned contract with a decimal beyond what a double holds still resolves, and is
  refused with `FLX-1003` where its digest is wanted. A profiler that checks the digest a request names, or that
  recomputes a recorded private release against a new request, must digest the contract the same way:
  `flux_stats.canonical.canonicalise(contract, decimals_as_numbers=True)`, then RFC 8785. A release recorded with
  the old form of a contract that holds a decimal no longer matches a new request.
  An unpinned emit whose contract holds a decimal now writes the specification's `contractDigest` in its header, so
  its output and run digests differ from 0.14.0, and a run recorded earlier does not replay to its digest.
  `ship`'s `contract.inBundle` check compares the bundle contract's bytes with the attested file digest, so any
  byte change between run and ship, such as rewritten line endings, is withheld.
- `fluxsim init --history` refused a history file that tracks a foreign key into a table the profile releases whole
  (`references`), such as a lease's plant key into a public plant catalogue, with `FLX-3403` ("declares no
  levels"), though `init` declares the table's keys as the column's levels when it infers the history itself. The
  declared history now does the same: such a column with no levels of its own declares the table's keys at equal
  weights, and the file's `initial` and `transitions` are read against them, so every key a run writes is a
  catalogue key. A key into a table not published whole, and a column that keeps the levels its profile counts, are
  written as before, and every other bundle keeps its bytes.
- `fluxsim init` refused its own bundle when a release published a histogram of a history's natural entity grouped
  by a column of its linked row (`groupByLink`), such as the leases' numbers by the gardener's zone: the column was
  drawn given that column, and a key with a given draw repeats values (`FLX-3403`). Such a grouping is now passed
  over, with the reason, and the history is written as it is without the grouping.
- A whole-number foreign key that may hold NULL, into a table the profile releases whole, declares a zero
  `nullFraction` when its profile counts no null in it, publishes no null count, withholds the count, or releases a
  noisy count that stands inside the noise, and that zero share held the key back from a history: `init`
  carried it, and `init --history` refused the file that tracks it. A zero share draws no NULL, so the history now
  tracks the key over the table's keys, and the key declares no `nullFraction`. A published count of no null is
  still read, and the assumption that no NULL is drawn, for a count that is not published, withheld or inside the
  noise, still stands. A key whose profile counts NULL in it clear of the noise is still carried, and a history file
  that tracks it is refused at `init` with the reason, as is one that tracks a key a rule sets or one drawn given
  another column.
- `init` worked out the reason for carrying a column whose contract names an end marker on it by counting the end
  marker's level as a way out of a level, so a level whose other moves out the release rules out was taken for one
  no published transition leaves. The end marker's level is no longer counted. `init` prints no reason for such a
  column, since the history's transitions are read for its end, so its output and the bundle do not change.
- `fluxsim replay` and `fluxsim apply --run-id` on a clone export (a run whose `plan.json` has a `clone` member)
  rewrote its files in place, so an emit could lose the clone's ticks. Both now refuse it (`FLX-2102`) before
  writing anything, and say to check it with `fluxsim verify`, replay the clone with `fluxsim clone replay`, or
  write a new export.
- `fluxsim clone start --run-id` on a clone export named its own files as ones that would be overwritten, with a
  temporary path in the message. It now refuses it (`FLX-3407`) and says that a clone starts from the run it was
  made from, with `fluxsim verify` and `fluxsim clone replay` as what to do with the export.
- `clone up` read the YAML files of a bundle with an unbounded reader to name the clone, so a deeply nested file
  ended in an internal error. They are read through the same bounded reader as `run` and `plan`, within one
  budget, and a file that does not read names nothing, so `run` refuses it with its own, more specific error.
- For a bundle with a YAML file of several documents, `clone up` names the clone's default folder differently. Such
  a file was skipped when the clone was named, so a Simulation in it was not seen and the clone took the bundle
  directory's name; each document is now read, so the clone is named after the Simulation.
- `fluxsim verify --statement-key` given without `--statement` was ignored and the run was verified as if no key
  were given. It is now a usage error (exit 2), and the Python API's `verify` refuses a `statement_key` given
  without a `statement` (`FLX-4011`). `--statement` without a key was already refused, with `FLX-4011` and exit 1.

### Security

- A generator plugin is installed, wheels only, into a plugin directory named with the new `--generator-path DIR`
  flag (`pip install --only-binary :all: --target DIR <plugin>`). The directory is never on `sys.path` and never a
  site directory, so no `.pth` file in it runs. Only the declared plugin and its declared dependencies can be
  imported from it, by any import in the worker; a dependency that duplicates an installed module is imported
  from the environment. A directory that is on `sys.path` or is a site directory, a distribution whose `RECORD`
  lists a `.pth` file, a `sitecustomize` or `usercustomize` module, an unsafe path or cannot be read, an editable
  install, and a plugin installed in the engine's own environment are refused (`FLX-3117`), as is a plugin that
  provides a name the engine can already import. A dependency whose name is a standard-library module, or one the
  engine imports and the environment lacks, is refused too. When a plugin needs such a dependency, install it with
  `--no-deps` and its own dependencies only.
- A generator plugin runs in a worker process of its own, under the platform's deny-default sandbox:
  Seatbelt on macOS (a deny-default profile adapted from an Apache-2.0 policy, credited in `NOTICE`), and on
  Linux bubblewrap 0.12.0 or later when a probe run of it works, else Landlock and seccomp, which the
  worker applies to itself before any plugin code runs (`python -I -S`, so no `.pth` file runs). The
  worker has no network, writes nothing but `/dev/null`, reads only the interpreter, its installation
  directories, the engine's package and the plugin's own directory (read-only to it), sees `PATH`,
  `LC_ALL` and `TZ` alone, and may not execute, fork or signal another process. It is held to an hour
  of wall clock and of CPU and half of the machine's physical memory. Values cross two pipes as
  bounded, typed JSON frames, nothing pickled, and the engine checks every one as before, so a run gives
  the same bytes and every refusal the same code and words.
  `--generator-sandbox auto|seatbelt|bubblewrap|landlock|none` on `plan`, `run`, `apply` and `replay`:
  `auto` is the default and refuses where no sandbox can be applied (`FLX-3126`, Windows among them), and
  a named mechanism that does not work here is refused; `none` runs the same worker as an unconfined
  process of its own, never in the engine's process, with the rights of the person who runs it. The
  worker's standard error goes to a capped file, removed with its directory as soon as the worker runs,
  and a failed worker (`FLX-3127`) quotes its scrubbed tail. The wall clock runs per request. On Linux the
  filter also refuses changes to a file's mode, owner, times and attributes, truncation by path, and
  reaching other processes (their priority, their memory, System V IPC), and allows `prlimit` and the
  scheduling calls only for the worker itself. The plan records,
  for each plugin, the mechanism, the digest of its path-free policy and the limits
  (`generators.<expose>.sandbox`), and `EVIDENCE.md` says it. A bundle that declares no plugin keeps
  every byte. The Python functions take no sandbox keyword, so a caller on Windows, or anywhere no sandbox can be
  applied, gets `FLX-3126` for a plugin; pass `AllowedGenerators(names, sandbox="none")` (from
  `flux_engine.generators.sandbox`) as `allow_generators` to run it unconfined.

### Added

- `fluxsim clone start`, `step`, `status` and `replay` run a bundle's continuation forward on a clock, past the end
  of its recorded history, one tick at a time. Each tick is a leaf, the clone's head is an RFC 9162 tree head over
  the tick leaves, and a clone directory is the record: stepping it on again regenerates its committed ticks after
  its latest checkpoint first and refuses the first leaf that differs, and `replay --assert-head` recomputes a head from the bundle and the run
  alone. The pace and where a run paused are in no digest. No row depends on the tick size, but the head does.
  `plan` prints one clone reach line, the least over the histories, plus each continued history's key room and its
  change rates before and after the end of its history, and accepts the continuation block it used to refuse. A
  step cap (`FLX-3406`) and range checks on the cursor bound a continuation. A clone's record that its
  recomputation does not reproduce is `FLX-3407`, and a clone directory that cannot be used is `FLX-3408`.
  A bad argument of a clone command exits 2.
- The kernel of a history's continuation past its `until` (ADR 0043, KERNEL-SPEC-2 section 8.8), in a new
  `flux_engine.clone` package. Each entity's open version takes a remaining life given its
  age, and later versions take a length, a reason and a next level, with an optional end hazard per year, every draw
  on a new `continue` path addressed by entity and version, so the steps are the same however the time after the
  horizon is cut, and resume from a saved cursor with the steps of one uninterrupted run. Change events take an uncut
  lag and never go before the entity's previous record or on or before the horizon. The rules are
  read from `continuation` under the engine's extension namespace and left out of genesis, so no plan, run or golden
  moves. A continued emit's keys, its reach and the features a
  clone refuses in this version are checked by name. `tests/vectors/kernel2-continuation-vectors.json` pins the path.
- An artefact store. A bundle may keep a blob too big for its YAML under `<bundle>/store/`, laid out as an OCI
  image layout (`oci-layout`, `index.json` and `blobs/sha256/<digest>`) and cited by a descriptor of a media type, a
  digest and a size. The one reader checks the size first and then the digest before any parser sees a byte, and
  refuses a link, a file that is not regular and a store that is not what the descriptor says. `FLX-3800` to
  `FLX-3803` name a descriptor the engine does not accept, a blob that fails a read check, a blob that cannot be
  written and a body its media type refuses. A blob is written readable by its owner only (`0o600`). ADR 0040.
- `fluxsim init` keeps a conditional weight table of 1024 cells or more (`levelWeightsGiven`, `binWeightsGiven`) in
  the bundle's store, as an `int64` `.npy` at one decimal scale, and the Simulation holds its axes, the scale and a
  descriptor. The loader restores the same decimal texts the inline form holds, so a run draws the same rows and
  carries the same generator digest. The plan lists these blobs under `storeBlobs`. A smaller table, a table that
  is not dense or not spelled canonically, one that needs more than 18 decimal places, and one whose blob would pass
  the clique-table cap of 32 MiB (just under 4.2 million cells) stay inline. A stored form that gives more cells
  than the cap holds is refused (`FLX-3105`) before the store is opened, and so is a stored form that would take one
  load past the cells one blob at the cap holds, every citation counted. `fluxsim calibrate` carries into its
  candidates and into the calibrated bundle a store of the blobs the bundle's documents cite, each read and checked as
  on any read, and nothing else under `store/`. A bundle `init` writes from a profile with a large clique now has
  another `inputDigest` and `planDigest` than before, since its Simulation holds descriptors; its rows and
  `outputDigest` are the same.
- `EVIDENCE.md` names, under "Reproducibility", the media type, digest and size of each blob a shipped run read
  from its bundle's store. A run that read none has the section as before.

- Every `--json` envelope carries `formatVersion`, the version of its shape (`"1.2"` in this release), and the result of each of
  `validate`, `plan`, `apply`, `run`, `verify`, `ship` and `replay` has a JSON Schema (Draft 2020-12). A minor
  version only adds keys; a major version is the only one that removes, renames or retypes one, so a caller rejects
  an unknown major and ignores keys it does not recognise (docs/spec/RESULT-SPEC.md). The schemas ship in the
  package (`flux_engine.result_format.result_schema`) and are copied to `docs/spec/`; `self_describe()` names the
  version and every schema's `$id` under `result_format`. `flux_engine.engine.envelope(result)` returns, for any
  result the facade hands back, the document `fluxsim <stage> --json` prints for it, which the command now prints
  through it. A dict key in the artifacts that is not a string is printed as its string, sorted with the others.
- `FLUX_CHECK_MEMOS`: any non-empty value makes every value the generator kept for reuse (counted layouts, entities
  per parent, history layouts, parent lifetimes, pairings, period and event layouts, projection sources, whole
  projected emits, version views and weighted pick thresholds) be built again on each hit and compared with the kept
  one. A difference stops the run with `MemoKeyMismatch`, naming the memo and the first field that differs: a memo key
  that leaves out an input its build reads. The pipeline reads the variable once, when it is imported, and hands it to
  its workers; it is off by default, and no plan, digest or receipt records it; the rows and every digest are the same
  with it on. A new CI job runs the generation suites and the golden fixtures with it on (`make test-memo-check`).
- The arithmetic of a privacy ledger (ADR 0041), in `flux_engine.governance.ledger`, which a run's lifetime budget, above, reads. It
  reads a release's account as dp-accounting's events (zCDP, Gaussian, discrete Gaussian, Laplace, a Poisson-sampled
  Gaussian, and their compositions), turns each into a Renyi curve at the library's 156 default orders, composes the
  curves and converts once to an epsilon at a delta by Canonne, Kamath and Steinke's bound, in 60-digit `decimal` with
  every step rounded toward the larger epsilon. An approximate-DP part adds after the conversion with its delta split
  off, and a zCDP account at a finer unit takes `rho k^2`. An account it cannot recompute, a unit it cannot convert, a
  stated loss below its recomputation and a delta split with nothing left are refused (`FLX-4006` to `FLX-4009`).
  `tests/vectors/privacy-ledger-vectors.json` pins the figures, and `tests/vectors/privacy-ledger-oracle.json` holds
  dp-accounting 0.7.0's, run apart by `scripts/ledger_oracle.py`. The arithmetic alone moves no plan, run or golden.
- Profile format 1-6-0 (`PROFILE-SPEC.md`, `profile-1-6.schema.json` and `profile-1-6-history-example.json`). The
  `privacy` block gains `records` (an identifier the owner chooses for the set of records the release is made from),
  `covers` (`full` or `partial`, required in a 1-6-0 document that holds a `privacy` block) and `leavesOut` (the parts
  of a `partial` release its noise does not bound). A tracked column of a table's `history` gains `structural`: the
  moves the source rules out by a declared rule, whose cells of `transitions` are zero and take no weight. A
  `references` entry no longer keeps a profile from P3 when it is a reference table the unit does not reach and that
  relates into no reached table, since the guarantee treats it as fixed public data, and a release that states
  `covers: partial` is never P3 (ADR 0020, amendment of 2026-12-01). A document of an earlier format reads and is
  graded as before.
- `fluxsim sample` and `flux_engine.engine.sample` make rows with the exact shape of a FLUID contract's ports from
  the contract text and a seed alone: every output port and every stream a build reads, with nested structs, arrays
  and maps in either notation, keys unique, allowed values, ranges, lengths and a regex subset honoured, and an
  input stream's records in an illustrative envelope (key, headers, a CRC-32 partition, offsets in timestamp order).
  Every value is made from integer draws on the seed tree, so the same text, seed, options and as-of day give the
  same bytes everywhere; each port carries the SHA-256 of its rows' RFC 8785 form, and the result its own
  `sampleModeVersion`. No arithmetic reads the caller's decimal context. Every bound (rows, cells, columns, the
  bytes the rows can take, a regex's steps per value) is checked before a row is made and published by
  `self_describe()` under `sample`, and a port's columns are made one at a time, so memory grows with the values and
  not with the columns; the refusals are `FLX-3410` to `FLX-3414` and `FLX-3416` to `FLX-3420`. The result has its
  schema, `result-sample-1.schema.json`, so the result format is 1.1. The rows show shape only, and the result says
  so.
- Profile request format 1-4-0 (PROFILE-REQUEST-SPEC.md section 9, ADR 0019 amended): an optional `weights`
  mapping asks a profiler that releases under differential privacy to divide its total among classes of statistics
  (`cliques`, `columns`, `dates`, `history`, `linked`, `nullCounts`, `queries`, `rankCorrelations`,
  `relationships`) in proportion to whole-number weights. The split is fixed from public inputs before any record is
  read, the owner's total stays the only bound, and the owner may follow, replace or set aside the weights. A request
  still holds no total, scale or absolute share. The specification has `fluxsim init` write weights in a first
  request that asks a history, and beside a bundle of a private release when it asks one, giving the history at least
  half of the budget, and every other request keep its format and its bytes; the reader and `init` are entries below. No profile format, bundle, plan or golden changes.

- A clone keeps checkpoints, and `fluxsim clone resume [--from genesis]` resumes one. A checkpoint is a header and a
  gzip NDJSON body in an artefact store at `checkpoints/` in the clone directory, committed by `checkpoints.json`
  after both blobs: the genesis checkpoint at `start`, one after a committed tick every 100 ticks or 5 wall
  minutes, and one at every stop. Genesis and the last three are kept, and the store is pruned of every other blob
  (`flux_engine.store.prune_blobs`, the one deletion the engine makes in a store). `step` and `resume` restore the
  latest kept checkpoint, check it against the recorded leaves, the kernel, the clone, the plan and the segments'
  row counts, regenerate the ticks after it and check each leaf, then step on; `resume --from genesis` reads no
  checkpoint and starts the checkpoints again from a new genesis checkpoint, as a resume of a clone with no receipt
  does. A checkpoint that does not hold is `FLX-3409`, naming the tick and the check. A header stating a body above
  1 GiB is refused before the body is opened, and a body is inflated to at most the size its header states; a body
  that would pass 1 GiB turns checkpoints off for the run, which says so. The prune removes every entry of
  `blobs/sha256/` the kept checkpoints do not cite, a staged name or a link included and never followed; it reads
  back the receipt it wrote and deletes nothing when it, or a header it keeps, does not read, and says so. `status` lists the kept checkpoints, or says why
  the receipt does not hold, and a step's report names the checkpoint it resumed from and the ticks it regenerated.
  A checkpoint is a cache: no head or row reads it. A body line is about 350 bytes per entity before gzip; for
  100,000 entities a body is 37 MB plain and under 1 MB stored, written in about 6 seconds and read back in about 7.

- A privacy statement, format 1-0-0 (`PRIVACY-STATEMENT-SPEC.md`, `privacy-statement-1-0.schema.json` and
  `privacy-statement-1-0-example.json`): an in-toto Statement v1 whose predicate states the guarantee behind a released
  profile (subjects: the profile and, under a formal guarantee, the owner's record of the release) or a bundle
  (subjects: the bundle and its plan). It carries the profile's `privacy` block as written, the loss as an epsilon at a
  delta with the conversion named, the mechanisms, the ledger of the records with its total (ADR 0041), the policy the
  release was checked against, and each empirical check with its threshold; an output-checked release states that no
  formal guarantee stands behind it, and the owner's opt-in. The page says what a reader checks: the signature offline,
  the subject digests, the copied block, the conversion and the ledger's total recomputed (rounded up to the places the
  statement writes), the ledger's entry for the release, its unit and its `complete`, and each check's result. A ledger
  event is checked against the shape of its dp-accounting class, a formal statement must state its cover, and the
  measure and the ledger fix the conversion method: pure DP is stated as approximate DP with delta 0, and a ledger's
  delta is at most 0.000001. `fluxsim verify --statement` reads one, below.
- `docs/spec/MODEL-LOCK-SPEC.md` fixes, before any of it is built, what the model-assisted mode needs to know
  about a local model and how a person carries one to a machine with no network: model servers on a literal
  loopback address only, with a probe whose ports are configuration (no server's default port is fixed); a model
  lock, format 1-0-0, that pins each model's files by their sha256 with a digest over them, its source and
  revision, its licence (permissive terms or labelled custom terms) and its training data disclosure, and refuses
  a model declared as trained on the records; the CycloneDX 1.7 entry a model-assisted clone records for each
  model it may use and each server; and an offline kit, format 1-0-0, of the engine's wheels, a model server and the model files under one
  manifest, checked with the standard library before anything is installed. No model or model server is ever
  downloaded, the probe sends no key, and the kit builder fetches only the wheels a person lists, pinned by hashes
  they supply. Schemas and examples of both formats are beside the page.
- flux-stats: `noise_merging`, post-processing of a noisy histogram before its noise floor: `run_floor` and
  `merged_runs` read adjacent cells inside the noise together where their sum clears the floor of a run,
  `spread_runs` spreads a run's sum over its cells by width, `pooled_total` is the inverse-variance mean of totals
  that count the same records, and `project_onto_total` moves a member's cells onto a given total (ADR 0019,
  amendment of 2026-12-02 on a noisy history).
- ADR 0045 records how a person or a connected program reaches a living clone: one Python API (governed clone
  records and clone callables on `flux_engine.engine`) under every surface, the clone verbs and a built-in demo world,
  a control file for pausing, resuming, changing the pace and stopping a running clone outside every digest, a
  terminal view and MCP tools in extras, and one privacy badge. ADR 0043 gains an amendment: `--until` becomes the
  stop flag of the clone commands. The README's roadmap says what of the clone is built.

- A privacy statement of an output-checked release names the profile alone: such a release writes no record of the
  release, so only a statement under a formal guarantee names the owner's record beside the profile, and `nonDp` with
  its `optIn` stays required. The schema ties the subjects to `formalDp`, and
  `privacy-statement-1-0-output-checked-example.json` shows the shape. Format 1-0-0 has not been released, so it keeps
  its version.
- A run's privacy ledger (ADR 0041 sections 1, 6, 7, 9 and 10). The profile reader reads format 1-6-0: `records`,
  `covers` and `leavesOut` are checked and read, and so are a tracked column's `structural` pairs (below). A run enters its pinned profile in the ledger from the
  mechanism, scale and sensitivity of each noisy part, never from the loss the profile states, and each generator
  plugin whose `P4` account states an `event` from that event (ADR 0032, amendment of 2026-12-02); the entries of one
  set of records compose into one total. `plan` and `ship` hold a run that meets a floor of P3 or P4 to a ceiling:
  epsilon 10 at delta `min(1/N^2, 1e-6)`, or `1e-9` when the profile states no row count for the unit's table (no
  profile graded P3 states one), which a Simulation may tighten under `privacy.maximumLoss` and never loosen
  (`FLX-3105`); `apply --run-id` reads the grade its run recorded. A total above the ceiling, a ledger that holds a
  partial account, or a `P4` account with no event is refused there (`FLX-4005`), and so is a profile under
  approximate DP whose `cliqueSelection` share names no mechanism (`FLX-4006`). A 1-6-0
  profile that states `covers: partial` is graded P1 and says first that its account covers the noisy parts only; a
  stated full cover the grade contradicts says so and is entered as partial; a 1-6-0 reference table the unit does
  not reach, and that relates into no reached table, is graded as fixed public data and named in `EVIDENCE.md`.
  `EVIDENCE.md` states the ledger beside the grade, in the order of ADR 0041 section 10. A run with no such floor is
  not held to the ceiling, and no recorded plan or golden moves.
- `flux_stats.privacy_statement` reads and writes the privacy statement, on the standard library alone.
  `build_release_statement` makes a release statement from a profile's bytes and the owner's record of the release (the
  profile's digest, its `privacy` block copied as written, the mechanisms its noise blocks name, and the conversion:
  `rho + 2 sqrt(rho ln(1/delta))` at delta 0.000001 rounded up to three places under zero-concentrated DP, the stated
  loss under approximate DP) and refuses by a named event what the specification does not allow: a formal statement
  from a profile with no `covers`, one without a release record, an output-checked release without its opt-in or with
  a release record. `check` returns one named finding for each rule of section 5 that needs only the statement and
  the files the caller holds: the whole shape of the schema, read by hand and anchored at both ends, the subjects and
  the digests, the copied block, the conversion, the order and the bounds, and each audit's result. A statement that
  names a policy is refused as unchecked, since the contract's policy reader is not part of the format's checks yet;
  the ledger's own reader and composition come in through two hooks, and a statement with a ledger that is given none
  is refused, never passed. A formal statement needs a profile of format 1-6-0 or later, the first to state a cover:
  an earlier format is refused by the builder and found by `check`, whatever the profile carries. An argument of the
  wrong kind is refused by name in the builder and raises `TypeError` in `check`. `notes` lists what a reader reports
  beside a passing statement (no formal guarantee, a partial cover, a structure not shown to be public, and each
  audit that failed). `jcs_bytes` is a small RFC 8785 serialiser, tested byte for byte against `rfc8785`.
- `fluxsim clone verify CLONE [--through N] [--bundle B] [--state-dir S] [--json]` reads a clone back without writing to
  it and says whether it holds. It digests the stored ticks again and regenerates them from the bundle and the recorded
  run, so a tick that agrees with the directory but not with the bundle, or whose leaf is not the one the bundle gives,
  fails the record line, naming the tick and the stream (so the head it prints is the bundle's). The report names the
  bundle and state directory it used and whether each came from a flag or the clone, and a relative path in the clone's
  `source.json` is refused. A failing entity is named by its ordinal, never its key. It checks the stored rows of each
  tick are in record order, and, for each window of seven days from `G`, runs the history lines and the change-event
  lines on the versions table as the continuation made it. One violating entity fails the window. The directory's own
  check also covers every committed tick's stored file, its manifest and the head, even with `--through`, and a
  directory that does not hold is refused (`FLX-3408`); the rest runs through `--through`. When a tick is not what the
  bundle gives, later ticks are not checked and the report names them. Exit 0 when the clone holds, 1 when it does not
  (and for `FLX-3408`, `FLX-3407` and `FLX-2110`), 2 for a bad `--through` or a clone with no committed tick. The
  privacy receipt (none recorded, never a pass) and the entries (no entries) are reported and do not yet decide the exit
  code. The same check is `verify_clone` in `flux_engine.clone`.
- Planned, and in no release: groundwork for the model-assisted mode, in `flux-engine-agentic`, a distribution of its
  own that is not published, and a command `fluxsim models` that `fluxsim --help` does not list and that would list
  the models the servers on this machine report. The core loads it only when the command runs, from the
  environment's `purelib` or `platlib` and a file its `RECORD` lists, and refuses an editable install and a directory
  of that name on the current directory or on `PYTHONPATH` without importing it (`FLX-4105`; the distribution is not
  published, so the step installs it from a checkout); `fluxsim --help` imports nothing of it. `fidelity: agentic` and
  the `agentic` capability of `fluxsim describe` now need the installed, checked distribution to declare the mode (an
  entry point `skill-runner` in the group `flux_engine.agentic`), which it does not yet, so a module of that name on
  the path, or the distribution alone, no longer lets `FLX-4101` pass. The command sends one `GET /v1/models` to each
  port of a probe list (`11434`, `1234`, `9931`, `8080`, `8000`, or `--port`, or `FLUX_MODEL_PROBE_PORTS`) on
  `127.0.0.1`, with a `Host` and an `Accept` header and no key, no body, no proxy and no redirect, reads at most 1 MiB
  under one deadline of 2 seconds per port, and prints what each server reported as its own claim, unchecked.
  `--endpoint` probes one endpoint instead, and cannot be combined with `--port`: `http://127.0.0.1:PORT` or
  `http://[::1]:PORT`, never a host name, user information, a zone id, an IPv4-mapped address, another address or
  `https` (`FLX-4106`); a bad port list is `FLX-4107`. When no server answers it prints the steps that would start one
  and exits 0. It downloads nothing, imports the standard library and the engine only, and its tests record every
  connection it opens.
- `fluxsim sample --view protected` (`view="protected"` in `engine.sample`) shows a sample's rows as each output
  port's policy and its columns' `sensitivity` let a reader see them, and `--principal TEXT` (`principal=`) names
  the reader. The rows are made exactly as before, so a seed gives the same base rows in both views, and the view
  draws nothing from the seed tree's streams; then `privacy.rowLevelPolicy` and `authz.rowFilters` choose the rows
  (with no principal a row stays only when every filter selects it), and `privacy.masking` (`mask`, `hash`,
  `tokenize`, `encrypt`), `authz.columnRestrictions` (`allow`, `deny`, and `mask` as `last_four`, `first_four` or
  `nullify`) and a `confidential`, `restricted`, `pii`, `phi` or `cleartext` column withhold or treat the columns. A
  withheld column stays in `columns` and is absent from every row. A hash, token or encrypt value is made with a salt
  and keys derived from the seed, never from the contract's `saltEnv` or `keyEnv`, has the shape the strategy makes,
  and is labelled illustrative; `encrypt` is a keyed transformation, not encryption. The view checks the whole policy
  of every port it samples before any row is made, and refuses a policy it cannot apply (`FLX-3415`: a `k_anonymity`
  or unknown strategy, a column the port lacks, a text treatment on a column that is not text, two filters for one
  principal, a predicate that is not FLUID SQL/1 over the port's scalar columns, an unknown `sensitivity`, a policy
  key FLUID does not define), naming
  the port and the rule and never a value. Who may read the port at all, `classification`, `maskAtIngest` and identifier formats are
  not modelled. The result is format 1.2: `view`, `principal` and `protection` at the top, a `change` on a changed
  column, a `protection` on a port, `rowCount` that may be 0, and the options in `reproducibility`. Four bounds are
  published under `sample.bounds`: `maxKeepCharacters` (64), `maxPolicyEntries` (1,000), `maxPredicateText`
  (200,000) and `maxPredicateWork` (10,000,000). A predicate is parsed once per port however many rules carry it; a predicate
  that holds a negation or a boolean used as a value is refused when it also holds a CASE, a NULL literal, a division
  or a function (the view cannot match SQL's handling of NULL for it), and otherwise drops a row in which a column it
  reads is null, so it never keeps a row SQL's three-valued rule drops; every row filter
  is checked whichever principal is asked for; a column has one masking rule; a principal that has white space around it or holds a character no name shows (a format, filler, unassigned or private-use character, or a variation selector) is refused, as is one
  that equals a declared principal only after compatibility normalisation and case folding; and the text output names the view and the withheld
  columns.
- `fluxsim plan`, `apply`, `run` and `replay` report their progress as events, so a job can follow a long stage
  without parsing its text. `--events PATH` writes one event per line (JSON lines) to a new file, and `--events -`
  writes them to standard error, leaving standard output for the result and for `--json`. The library stages and
  `flux_engine.engine` take `on_event`, a function of one mapping called in order from the stage's own thread. The
  events are CloudEvents 1.0 objects, built with the standard library: `flux.stage.started`, `flux.phase.finished`,
  `flux.stage.finished` (with the `FLX` code of a failure) and `flux.port.emitted` (the synthetic rows an output
  port made). They carry no message, path, value or input count, and `progress-event-1.schema.json` closes their
  keys. The file is created new, mode `0600`, its last path component never a link, and a name already
  taken, a link or a directory is refused before any work with `FLX-3421`, as is a line that cannot be written. A callback that raises
  stops the stage. A run's files and digests are the same bytes with and without events, at any `--jobs`. See
  `docs/reference/events.md`; `fluxsim describe --self` names the schema under `progress_events`.
- `fluxsim clone try` runs a bundle's genesis and the first ticks of a clone of it, prints each tick with its
  rows per stream and a few of its rows, and removes the run and the clone: nothing is sent anywhere and nothing is
  left behind. With no bundle it runs a built-in demo world, a lending library whose memberships change plan and
  end, which needs no data, no model, no network and no container; `--save DIR` writes that bundle out, and
  `--watch` tries a bundle again each time one of its documents or its `flux.lock` changes. `--ticks` runs 1 to 1000
  ticks (default 10), `--rows` prints 0 to 100 rows of each stream per tick (default 3), `--tick` sets a tick's
  length (default `P1D`), and `--json` names the world, each stream's columns in order and every tick's row counts.
  The demo world's genesis run digest and its head after ten ticks are pinned by a test.
- A running clone is steered through one file in its directory. A requester takes `control.lock`, writes
  `control.json` (RFC 8785 JSON: a sequence number, the state asked for, `run`, `pause` or `stop`, a pace and the
  surface that asked) only when the last request written has been acknowledged, and waits a bounded time for the
  writer's answer in `live.json`, which also holds the writer's pace, ticks per second and lag. The writer reads
  the file at each tick boundary and, while it waits for a paced tick or is paused, every 200 ms at most. A pause
  commits the tick in hand, writes a checkpoint and waits with the directory's lock held; a resume and a new pace
  start the pace again from now, so the ticks that follow are not late and `--behind fail` does not fire on them; a
  stop commits the tick in hand, writes a checkpoint and ends the run (`stopped`), and is acknowledged only once that
  checkpoint is written. Each writer start has an identity in `live.json` (with its process id), published before its
  first tick; a request names the writer it read, and one written for another writer is acknowledged as ignored and
  changes nothing, so a request from before a restart never acts on the clone after it. The file is refused, by name
  and in the log, when it is not a regular file, is above 4 KiB, has more than one name, is not owned by the user
  running the clone or grants a group or other permission, and the writer runs on. A requester, the writer's channel
  and a resume refuse a clone directory another user owns or one that grants a group or other write permission, and a
  clone directory is made `0700`, an empty one a clone starts in included whatever its mode. A clone directory made
  earlier with group write (umask 002) must be `chmod go-w` before pause, speed, stop or resume. Neither file is in a leaf, a manifest, a checkpoint or a receipt, so a
  clone paused, resumed and sped up has the head of one that was not, and `replay` and `verify` read neither.
  Whether a clone is running is told by the directory's writer lock alone, which a probe asks for without blocking
  and drops at once; a writer that starts retries the lock for a second, so a probe never makes it fail.
- `flux_engine.api` gains the records of a living clone (`CloneView`, `CloneTick`, `CloneBadge`, `CloneReach`,
  `StreamRows` and `CloneControlResult`, with the closed `CloneState`) and `__api_version__` moves from `"0.1"` to
  `"0.2"`. `flux_engine.engine` gains `clone_try` (with `profile`), `clone_up`, `clone_status`, `clone_pause`, `clone_resume`,
  `clone_speed` and `clone_stop`. `clone_up` without `detach` runs to `ticks` or `until`, and is refused without
  either, since a clone that runs on is never run inside a call. `clone_status` reads the badge from one function
  over the clone's recorded evidence: `declared numbers only` for a bundle that pins no profile,
  `unverified: no privacy receipt` for a pinned profile, since a run records no privacy receipt yet, and
  `unverified: not checked` when the run's plan cannot be read. A clone record has one camelCase JSON form, so the
  envelope of a result holds what the command line prints: `envelope(await clone_status(d))` is what `fluxsim clone
  status d --json` prints.
- `fluxsim clone up [BUNDLE]` runs the bundle's genesis itself (the built-in demo world when there is no bundle, and
  `--profile FILE` for a bundle that pins a profile), records the run in the clone, starts the clone and
  keeps it running until `clone stop`, a signal, `--ticks N` or `--until T`; with neither of the last two it needs a pace other than `max`
  (`--pace x3600`) and is refused before the genesis run without one. The default clone directory is named from the
  Simulation, under `clones/` in the state directory. `--to` names where rows go besides the
  clone directory: `-` for standard output or a file path (a `kafka:` target is refused with a usage error until it
  is built). A target receives a tick only after the tick's manifest is committed, one JSON line per row,
  `{"stream": NAME, "tick": K, "row": {COLUMN: VALUE, ...}}`, with the columns in the stream's order and the line
  written as `clone try` writes a row; a file is owner-only and ends with a progress line naming its last tick and the head
  through it, and `clone resume --to FILE` refuses a file whose progress line the clone's leaves do not match, and
  catches a file up that is behind its clone. A file target must be new (made `0600`) or a regular file with one name,
  owned by the user running the clone, with no group or other permission. `--to -` with `--json` is a usage error. A
  clone directory that holds anything, or that another user owns, an `--until` at or before the demo world's G and a
  `--profile` with no bundle are refused before the genesis run. Two processes that write the demo world at once both
  get it. `clone_up(detach=True)` now starts a real
  `fluxsim clone up` from the install beside the running Python (a bundle named after `--`) and returns once the
  child has written its own first acknowledgement, naming its process id; a child that ends first is reported with
  its exit code and the end of its standard error.
- `fluxsim clone pause`, `speed` and `stop` write one request to a running clone through its control file as the
  `cli` surface and report the state the clone acknowledged, or exit 1 when none came within `--wait SECONDS`;
  `stop` also waits for the clone directory to be released. `--wait` is a number of seconds above 0 and at most 600. `fluxsim clone resume` is told apart by the directory's writer lock: a
  clone whose process holds it is asked to run on (a paused clone runs on, a running one says so), and a clone no
  process runs is resumed from its latest checkpoint or from genesis as before. `fluxsim clone status` adds the
  clone's state from the liveness probe, its pace, ticks per second and lag, the sequence number and surface of
  the last request it acknowledged and its badge, and `--watch` reads again every second until interrupted, after one full reading, from the writer's report and the
  newest committed tick alone, and prints a line with the head through that tick when the tick, the state or the pace
  changes (a stopped clone is said once). A run's summary says why it stopped in words (`stopped after 3 ticks: the --ticks
  count`), and an `--until` at or before the clone's start is a usage error naming it.
- The stop at a date is `--until T` on `clone start`, `step`, `resume` and `up`; `--to` names a target. The date
  flag of the first three was `--to T` and never shipped in a release, so there is no alias.
- `fluxsim init --clone` writes the clone's `continuation` block into the Simulation it writes, from the contract and
  the profile. Each history that an events emit reads gets an entry: its `dwell` is the profile's version lengths and
  its `end.hazardPerYear` is the history's end share turned into a constant hazard over the span an entity is watched
  for (the rows the profile counts per entity times the mean version length); a history with no end share, or one of 0
  or 1, is written with no `end` and the output says so. Each history it cannot continue is left out and named with its
  reason (`FLX-3403`: no events emit reads it, or the plan refuses the block, such as an INT key spread over a range);
  when none can be continued nothing is written and the exit code is 1. The engine's own plan accepts the block before
  anything is written. Without the flag every file is the bytes it was. The Simulation is read back after the
  block is written and must be the original plus the block. The next block ends with `clone try` and `clone up` hints, and `--json` gains `artifacts.clone` with `histories`, `streams`, `refusals` and `next`. `fluxsim clone try`
  gains `--profile FILE` for a bundle whose Simulation pins a profile, which every bundle `init` writes from a profile does.
- `flux_stats.request` reads profile request format 1-4-0 (PROFILE-REQUEST-SPEC.md section 9): a top-level
  `weights` that weighs the classes of statistics a request asks against each other, each a whole number from 1 to
  1 000 000. It names every asked class and no other; an unknown class, a class the request asks nothing of, an asked
  class it does not weigh, a weight out of range, and `weights` in a document that names an earlier format are each
  refused with `FLX-5038`, naming the class. `ProfileRequest.weights` holds them in class name order,
  `asked_classes` says which classes a request asks, and the writer names 1-4-0 only for a request that holds
  weights, so every other request keeps its format and its bytes.
- A `Perfbench` workflow runs `tools/perfbench` on a Linux runner, on demand and on a pull request that changes the
  harness: the ceiling probe over the job-count ladder, the per-PR comparison against a base revision (the latest `v*`
  tag by default) and the ladder sweep judged by `tools/perfbench/targets.json`, whose shares of the runner's own ceiling
  judge a hosted runner and a larger one alike. A `runner` input picks a larger runner. Results go to the job summary and
  an artifact; only a measurement not taken, bytes that differ across job counts or a usage error fail the job.
- A history file (`fluxsim init --history`) may carry `lifetimes` entries, spelled as the bundle's own. Each is checked
  with the bundle's lifetime checks and refused (exit 1) in these cases: an unknown key, an emit init does not write,
  two entries for one emit, a start equal to its end, a column that is not DATE or TIMESTAMP or ends of two types, and
  a lifetime on a history's own emit. Refusals name `lifetimes[i]`; a malformed duration histogram is refused by the
  bundle's own reader, which names the column. A file lifetime replaces the
  one init would write for that emit, and every entry that reads a lifetime (`within`, exposures, rates, the end
  column's range, a history's `parent.lifetime`) is written against the lifetime in force. A file with no
  `lifetimes` writes the bundle it wrote before.
- Planned, and in no release: `fluxsim models lock` and `fluxsim models check`, two commands of the hidden `models`
  command in `flux-engine-agentic`, which is not published. `models lock FILE... --name NAME` hashes model files below
  the lock's directory, opening each without following a link at any step, and adds an entry to a model lock
  (`./flux-model-lock.json`, or `--lock`) with the source, revision, licence and training data disclosure it is
  given; `--not-trained-on-records` is the owner's declaration and is required, a name already in the lock needs
  `--replace`, and one `.gguf` file infers its format. `models check` reads a lock, validates it against its schema
  and the rules a schema cannot state (order, repeats, a path named twice or twice under letter case, a size written
  with a fraction or an exponent, a `trainedOnRecords` of `true`), recomputes each digest, checks the size and sha256
  of every file, and, with `--model local/NAME@DIGEST`, that the lock holds it. It prints the models in the order of
  the specification with custom terms labelled and never the default, and reports a signature as not checked. A lock
  that is not valid is `FLX-4108`, a file or digest that does not match or cannot be read safely `FLX-4109`, a model
  the lock does not hold `FLX-4111`, and input of `models lock` that is refused `FLX-4112`.
- Planned, and in no release: `fluxsim models check --verify-signatures` and `fluxsim models claim`, in
  `flux-engine-agentic`, which is not published. With `--signature-key` (a PEM public key) or
  `--signature-certificate` (with `--certificate-chain` for the roots to trust), `models check` verifies each model's
  model-signing bundle under `signatures/` offline, as the lock's `method` says, with the optional `model-signing`
  extra (`pip install './packages/flux-engine-agentic[model-signing]'`; without it the check is refused, never
  passed). It never uses the keyless method, a transparency log or the network, refuses a model directory that holds a
  file the lock does not name or the bundle itself, and prints `signature verified (key)` or `(certificate)` per
  model; a failed or impossible check is `FLX-4113`. Only bundles that are file-serialized with sha256 are accepted,
  and each signed file's sha256 must equal the sha256 the lock pins for it (the signed set equal to the entry's
  files), so a signature is bound to the pinned bytes. `models claim` writes the owner's training claim, an in-toto
  statement in a DSSE envelope signed with the owner's ed25519 key that the named models were not trained or tuned on
  the records, and `models check --claim PATH --claim-key PATH` verifies it offline against trusted public keys,
  refusing a signature no trusted key verifies, a wrong type, a `trainedOnRecords` that is not `false`, a repeated key
  or a fraction in the payload, and a subject the lock does not hold (`FLX-4114`). The claim is the owner's
  declaration, and a signature shows who made it, not that it is true; `MODEL-LOCK-SPEC.md` section 7 and a schema and
  an example under `docs/spec` define it.
- `fluxsim models bom`: planned, and in no release. Checks a model lock as `models check` does, then writes the
  CycloneDX 1.7 ML-BOM of the models named with `--model local/<name>@<digest>` and of the servers the lock names,
  as RFC 8785 canonical JSON with no timestamp, no prompt and nothing a server reported. The same lock and models
  give the same bytes in any order of `--model`; the serial number is a version 8 UUID of the digest of the BOM.
  An existing file is refused unless `--replace` is given. `MODEL-LOCK-SPEC.md` section 5 defines the fields. The
  distribution is not published.
- `fluxsim offline-kit build` and `fluxsim offline-kit verify`: planned, and in no release, and they need a
  distribution that is not published. `build` makes a directory that carries the wheels of the engine,
  `flux-engine-agentic` and their dependencies for one Python version and platform, by one `pip download
  --require-hashes` from a requirements file that pins every line with `==` and `--hash=sha256:`, and, with
  `--lock`, the model, server and signature files a model lock names, each checked against the lock as it is
  copied. It writes `KIT.json` last, prints its sha256 and the commands to run on the machine the kit goes to,
  downloads no model and no server, and leaves no directory behind when it fails (`FLX-4115`). The kit carries
  `verify_kit.py`, a copy of a checker that needs only Python's standard library; it checks the manifest first,
  then every file, link and unlisted file, the wheels against the requirements and the files of the lock
  (`FLX-4116`). `verify` runs those checks with the installed engine and checks the lock as `fluxsim models check`
  does. `MODEL-LOCK-SPEC.md` section 6 defines the kit. A directory that holds no listed file and a symbolic link
  or junction are refused; a hard link is hashed like any file.
- `plan` writes `privacy-receipt.json` beside `plan.json` for a run that rests on a release with an account: the
  budget, the mechanisms, and per set of records what it spends in rho and its ledger as a privacy statement carries
  it, the pinned release entered with its stated loss, so a statement can carry the ledger unchanged and its reader
  recomputes the total. `plan.json` and the run digest name its digest under `privacyReceipt`, and `apply` refuses a
  run whose receipt is missing, does not hash to it, or could be read two ways, and a receipt beside a plan that names
  none (`FLX-2102`); a replay and a clone carry it into their scratch run. Every plan of a run with no account, and
  every recorded plan, keeps its bytes; a new plan of a run on a private release gains the key, so its run id differs
  from one made before.
- `fluxsim verify --statement FILE --statement-key PEM` checks a bundle's privacy statement (PRIVACY-STATEMENT-SPEC.md)
  against its run, offline: the signature of its DSSE envelope, bare or in a Sigstore bundle of format v0.3, with the
  public key given (Ed25519, or ECDSA over P-256 or P-384), then every rule of section 5 through flux-stats's checker,
  against the bundle's `inputDigest`, the plan's digest and the pinned profile, and the statement's ledger against the
  run's privacy receipt. Any rule broken, or any check that could not be made, is refused (`FLX-4011`) by its name; a
  keyless bundle is refused as unverifiable here. A statement that passes is reported with its notes.
- `fluxsim verify` fails a run whose output leaves a parent with fewer children than a relationship's `minChildren`
  in the contract (FLUID 0.7.7, a whole number of 0 or more, default 0), with `FLX-2124`. Under `--update-golden` a failing run reports the same code as without it, a fidelity refusal ranking above `FLX-2124`. It reads the contract's
  declared minimum, not the bundle's `counts` entry, so a layout that cannot carry a minimum, such as the foreign
  key's spread, is held to it too. For each relationship of an emitted child table whose parent is emitted, it
  counts the child rows of every parent key in the output over the key columns, a parent with no child as none and
  a child row with a NULL key as belonging to no parent. The line names the child expose, the relationship and the
  contract's minimum and holds no count of parents, keys or rows; `--json` carries the code and a
  `minChildrenConformance` key with the problems, present only on a failure. A relationship whose parent the run
  does not emit is skipped, and one whose parent repeats its key by version, or whose rows cannot be read, gets a
  `minChildren ... not checked` line and a `minChildrenNotChecked` key in `--json`, and fails nothing. A parent row
  whose key is NULL is no parent of any child, so it is not held to the minimum. A run below the minimum is not
  met: the scorecard's `met` is false and `fluxsim ship` withholds it. A contract with no `minChildren`, or 0,
  gives the `verify` output it gave before. The contract's minimum is read with the relationship's keys: a value
  that is not a whole number of 0 or more written without a fraction (`2.0` is refused, as the run directory's copy of
  a contract writes every decimal as a string), is above 2^62, or is above 1 on a `one_to_one` relationship is refused
  with `FLX-3005`, naming the relationship. A `one_to_one` relationship with `minChildren` above 1 is refused by
  `plan` and `run`, so a plan recorded from such a contract no longer applies.
- `fluxsim init` writes the `minChildren` a contract relationship declares (`exposes[].semantics.relationships[]`, on
  the child expose) into the bundle: every parent row has at least that many child rows through it. It writes it as the
  `counts` entry's `minChildren`, the larger of the contract's and the 1 that a `childless` class means, with each class
  below the minimum taking no weight and the classes left taking theirs, in the histogram and in each group a column is
  given. A group with no class left takes the whole entry's weights. The register cites such weights as assumed, and
  the minimum as resting on the contract. Where the profile publishes no histogram of the relationship, or none at all,
  the entry holds `minChildren` and the children per parent the foreign key's spread over the parent's keys draws,
  with the parents it would leave below the minimum raised to it and the shape above the minimum kept, and the
  foreign key declares no draw of its own; a `one_to_one` relationship, a key that is not a whole number, or an emit
  projected from a history holds `minChildren` alone. A history's parent over the
  relationship takes it as its `minChildren`, counted over entities. Child rows fewer than the minimum times the parent
  rows, and a histogram whose top count is below the minimum, are refused at `init` (`FLX-3403`), naming the
  relationship and the minimum and no row count. Where the layout may not place the relationship, a note says why the
  minimum is not laid out: among the reasons, a parent that is a reference expose, and a child table the entry would
  leave with no column of its own, which keeps its foreign key's draw and is written. A contract with no
  `minChildren` gives the bundle it gave before. The FLUID 0.7.7 preview schema allows the key on a relationship.
- The profile reader reads a tracked column's `structural` pairs (profile format 1-6-0, PROFILE-SPEC.md sections
  3a and 5), which it refused by name before. A pair is two different levels of the column's `transitions`, no pair
  is named twice, and a column holds at most 65 536. An exact published group states each pair's cell as the count 0
  with status `F`, and a noisy one as the text `0`; anything else, a withheld cell of a published group among them, is
  refused (`FLX-5036`), naming the place and never a count. `HistoryColumn.structural` holds the pairs in the order
  written. `init` never writes a ruled-out move into a tracked column's `transitions`: a published group's
  structural cell takes no weight, and a withheld group's even row goes only to the moves left. A level every move
  out of which is ruled out is one the column never leaves: the contract's end marker holds it, and without one the
  column is carried, with that reason. The noisy point estimate needs no change, since its rule never moves mass
  onto a zero cell. The privacy section of the evidence states, as not checked, that the profiler refuses a release
  when a move it declares structural occurs in the records. A profile with no `structural` pairs writes the bundle it
  wrote before.
- `fluxsim mcp` serves the living clones under one project root over MCP, on the official Python SDK in a new
  `[mcp]` extra. By default it only reads: tools list the clones, read a clone's status, peek at its last committed
  rows and try the built-in demo world. A status or a try returns what `clone status --json` or `clone try --json`
  prints. A peek returns each row as a mapping of column to value and is bounded (5 ticks, 50 rows a stream and
  tick, 20 streams, 64 KiB of JSON, the newest tick first); a listing is bounded in depth, entries, clones and time,
  opens each clone once, and says why when it is truncated. With `--allow-writes` it also offers start (detached),
  pause, resume, speed and stop, each as a prepare tool that changes nothing, refuses what the complete step would
  refuse and returns a plan and a single-use token (120 seconds, kept in memory), and a complete tool that takes the
  token. A start takes a `profile` argument for a bundle that pins one, a file inside the root. The token is bound to
  the arguments and to the bundle's and the profile's digests or the clone's identity and head, and is spent when it
  is presented, a call that fails a tool's argument checks included. A start's complete call waits up to 150 seconds.
  Every path resolves inside `--root` with no link crossed, `--root` refuses a directory wider than one project (the
  top of a file system, the home directory or a directory above it, a dot directory under it), a start refuses a
  clone directory inside another clone, a run, the demo world or the bundle, a listing does not walk the runs in a
  state directory, an `mcp` older than 2.3 is a usage error naming the extra, a peek of a clone whose run is gone gives rows as
  lists of values with `columns` null and a reason, and an error names its code once and no path outside the root.
  Writes are not offered on Windows, where a read tool creates no file either and a clone whose writer is gone or has
  not refreshed its report for 10 seconds reads as stopped. A ninth skill, `flux-living-clone`, covers the clone
  commands and the tools. The detached start of `clone up` passes
  each flag and its value as one argument (`--pace=x60`), and the privacy badge reads a run's plan through a size cap
  (16 MiB) and no link, a larger plan reading `unverified: not checked`. ADR 0045 section 6.
- `fluxsim clone tui` is a terminal view of the clones under `--root DIR` (default the working directory), built on
  Textual in a new `[tui]` extra (`pip install 'flux-sim-engine[tui]'`); without the extra the command is a usage error
  that names that line, and `fluxsim --help` and `import flux_engine.cli` load none of Textual. It finds the clones
  the way every other surface does, `.flux/clones/<name>` included. It lists each clone with its state, tick, ticks per
  second, rows per stream, lag and privacy badge, refreshed about once a second with the cheap glance `clone status
  --watch` uses, and `enter` opens a clone's detail: its view, the last request it acknowledged, its badge and the
  receipt digest when there is one. `:` opens a command line for `pause`, `resume`, `speed PACE` and `stop`, each sent
  through the control file as the `tui` surface; `?` shows the keys in force and a footer keeps the main ones visible.
  `--read-only` (also `--readonly`) hides every action and refuses them, and on Windows actions are refused and the
  view runs read-only. A rescan that a bound cut short keeps the clones the view knew, and every scan that left
  something unread says so. Every name, path and value is escaped when it holds a control or bidirectional character.
- `fluxsim clone export CLONE --to DIR [--through N] [--bundle B] [--state-dir S] [--json]` writes a clone, as of a
  tick, as the run `DIR/runs/<run id>`, which `fluxsim verify BUNDLE --run-id <id> --state-dir DIR` takes. The clone is
  checked first, as `clone verify` checks it, and one that does not hold is refused. The events are the recorded run's
  and the clone's stored ticks, the history is the versions table as of that tick, and the plan gains a `clone` member
  naming the clone, the tick, its head and the run digest of the recorded run it continues. Where the state directory
  holds a golden baseline of that run, `fluxsim verify` holds the export to it: only the emits the bundle continues
  may differ, and when they did the golden leg is not checked rather than reproducible. The folders the export makes,
  and those `clone start` and `clone fork` make above a new clone, are for the owner alone; a `DIR` or `DIR/runs` that
  is already there must be the user's and closed to others' writes, or sticky and owned by the user or root, as `/tmp`
  is. A target that is, or lies under, the clone or the recorded run is refused whatever the case of its letters. What
  `ship` wrote for the recorded run is not copied, and the report names it. `fluxsim clone fork CLONE --clone-dir NEW [--at K] [--ttl DURATION] [--bundle B] [--state-dir S] [--json]` makes a
  new clone with a new id from a clone's first K ticks, on the same recorded run, so on the same privacy receipt and
  budget; `fluxsim clone resume NEW` carries it on. `--ttl`, a duration above zero, only marks when the fork may be collected.
  `fluxsim clone gc PATH [PATH ...] [--dry-run] [--json]` removes the forks whose expiry has passed and nothing else:
  a clone with no expiry, one a process holds, one with a link or a name a clone does not make is kept, with the
  reason. A clone whose name is swapped for another directory while it is removed is put back and kept, and a half
  removed clone a cut sweep left is finished only while it holds `clone.json`, `leaves.ndjson` or `segments`. The
  Python facade gains `clone_export`, `clone_fork` and `clone_gc`.

## 0.14.0 - 2026-11-29

Version counts fitted to each entity's room, changes that move no tracked column, and fixes to the bundles
`fluxsim init` writes from a profile. Each entity of a history with a `versions` shape takes a version count its room
fits, within a budget of work, so a new plan of such a history gives new rows; a recorded plan replays as it was made.
A change may move no tracked column (`history[].untracked`), and `init` writes that share from the profile. A
history's key whose bins weigh versions is laid out, not refused. `init` writes a history whose candidate is drawn
given another column, and a bundle the loader reads for a private release with large cliques, up to a bound `init`
states. Two runs in one process whose plans differ only in a field the run sets no longer share a layout, and building
the parameter register of a wide bundle no longer compares every number with every entry. The fit costs time: a large
history within its budget can take about three times as long as one dealt by rank, 17.1 s against 5.8 s for 200,000
entities over ten years. flux-stats 0.14.0 has no change of its own.

### Added

- `history[].untracked`, the share of a history's ordinary changes that move no tracked column. Those versions
  change only their validity window and keep every column. It is a decimal above 0 and below 1 (`FLX-3403`
  otherwise, and beside no tracked column), works with one tracked column and no `reasons` or with several, and
  is exact like the other shares. The `u` event of such a change takes `type.values["u"]`, and a history that
  tracks no column may now declare `u` there. A history without the key keeps its plan and its bytes. ADR 0017
  and ADR 0027 amendments of 2026-11-27.

### Changed

- Error pages and decision records carry short page titles. An error page is titled with its code and what it
  means (`FLX-3403: the related tables cannot be generated as declared`), where it was titled with the code
  alone. A decision record carries a title of 60 characters at most, such as `ADR 0017: an entity is a chain
  of versions`, and keeps its whole heading, which can pass 200 characters. A test holds both.
- A history's fit is kept to a budget, and a history past it has its counts dealt by rank. When fitting the version
  counts to the rooms could read more lengths than the larger of 2^24 and 512 for each of the history's version rows,
  and never more than 2^30, worked out from declared values before any length is drawn, the counts are dealt by rank, as 0.13.1 deals every
  history, and `plan` and `init` say so in a note. That history's generator digest covers `versionCounts: "rank"`.
  No plan is refused for the fit's work, so every plan 0.13.1 makes is still made. A history past its budget gives up
  the fit's closer start dates: 20,000 entities and 200,000 rows with one long level (`c` = 90,001) on a TIMESTAMP
  chain, with versions of one or two days back to 1900, could read 920,380,000 lengths against a budget of
  102,400,000, so they are dealt by rank. A history within its budget keeps the fit and its bytes: the same shape over three years with versions of 30
  to 90 days could read 720,000 lengths and plans in 0.21 s, and a million entities whose ten-year rooms reach the
  largest count of 521 stay on the fit while they hold more than about 1.02 versions each.

### Fixed

- `init` wrote no history for any table of a bundle when a history candidate was drawn given another column, and
  failed when a window or a history file asked for one. The candidate lost its levels to the grouped draw but was
  tracked all the same, and the seam refused the entry ("not categorical"); a candidate that never moves and is
  drawn given one that does was refused the same way, and which of two was drawn from the other followed the order
  of their names. Such a candidate is now carried, and so is the column another candidate is drawn given: the history
  is written with the rest of its entry, both columns' initial and transitions are listed as unused with the reason,
  and the grouped statistic is read as before. A table whose candidates are drawn from no other column keeps its
  bytes. ADR 0017 amendment of 2026-11-27.
- A history's key whose histogram bins weigh versions, such as a dense whole-number id, is laid out, not
  refused. The profile counts a bin's weight over the table's rows, so a bin whose entities have more versions
  than average took more entities than it has values, plan refused it (`FLX-3403`), and `fluxsim init` wrote no
  history for the table. Over the entities, a bin that would overflow now takes its width and the entities left
  over are shared again over the other bins by their weights, until none overflows; a key whose bins already
  fit keeps its bytes, and a key that is not a history's natural entity keeps its refusal. A key whose bins
  with a weight above zero hold fewer values than the entities is still refused, with a sentence that says so.
  `fluxsim init` does not write the key's histogram or mean property when a bin is filled, since the generated
  rows cannot meet the published share of a filled bin, and a note on the expose says why. ADR 0017 amendment
  of 2026-11-27.
- `fluxsim init` writes `untracked` for a history with one tracked column whose profile counts fewer moves of
  that column than the history has changes. Before, every later version of such a history changed the column:
  a foreign key into a reference table moved in all 850 changes of a history whose profile counts 400. The
  share is the part of the history's changes that the column's transitions do not count. Neither count holds
  the endings an end marker forces, one for each entity that ends, those that begin on the marker too. It is
  written only past the rounding the release declares and where every count it needs is published. A history
  whose column moves in as many changes as the history has keeps its bytes. ADR 0017 amendment of 2026-11-27.
- A layout a process keeps is now kept under every field its run sets and its build reads. Three fields were held by
  some of the keys and not by others: the clip of a periods emit (the range of the period column), what an `end`
  share of a history is a share of, and the budget the periodic rows are refused against. Two recorded plans of one
  bundle that differ only in one of them, for instance one made with `rangeSetters` and one without, or one made
  before the `end` share moved to every entity, could share a layout cut for the other when their runs overlapped in
  one process, so bytes depended on what else ran. They now keep separate layouts, so each gives the bytes it gives
  alone; a run made alone keeps its bytes. The fields are held by one helper, which every memo keyed by a plan's
  digest now holds (the layouts of periods, events, counted relationships and a history's versions, the thresholds
  of a weighted pick, the entity layout of a history under a parent, the lifetimes of a parent's rows, the sources
  of a projected emit and the whole rows of an emit or a projection), and a test fails for a key under
  `flux_engine/` that holds a plan's digest without it. What an `end` share is a share of is read through the plans
  a plan reads, the child plans it sums and the history a projection reads.
- A history gives each entity a version count its room fits. A new plan of a history with a `versions` shape
  records `versionCounts: "fit"`. The counts are the same multiset as before, and each goes to an entity whose own
  drawn lengths fit it before `until`, so the validity start's histogram over versions now follows the profile's
  where the counts do not follow the start (ADR 0017, the amendment of 2026-11-28). A recorded plan without the key
  replays as it was made, and a run with workers works the layout out once. Planning a bundle with a `versions` shape
  again gives a new run id, new rows in the history and in every emit that reads it, and new row counts for its
  periodic projections: the `vehicle_month` periods of the `projected-rules` golden go from 2,209 rows to 2,212. A run
  now keeps up to 64 history layouts and clears them as it ends, where a process kept 4 across its runs, so a run with
  many histories holds more at its peak and a process that runs again works its layouts out again.
- Building the parameter register no longer compares every number with every entry. Each entry is checked with one
  lookup in the set of places the counted numbers lie under, and the entry that decides a number is found by the
  places its pointer passes, from the number's own up to its document. The answers, and every byte of a bundle, a
  plan or a record, are as before. A bundle of 17,222 numbers and 17,219 entries took about 66 seconds of CPU per
  build, and `fluxsim init` builds its register three times; `plan` and `run` of a wide bundle gain the same.
- `fluxsim init` writes a bundle the loader reads for a private release with large cliques. Init wrote one register
  entry for every cell of a weight table a clique draws given other columns, all citing the same clique. A release
  of ten cliques of up to five columns, 15,676 cells in all, made a `simulation.flux.yml` of 6,609,382 bytes, which
  the loader refused as above its 4 MiB bound (`FLX-3105`); with the bound lifted, init took 245 seconds of CPU.
  Init now cites a table once, and each of its rows with no mass once, so every number keeps its source and the
  counts by source are the same. That release inits to 1,245,482 bytes in 15 seconds and draws the same rows. A
  release whose cliques would still write a file past the bound, from about 38,000 to 53,000 cells by its shape,
  is refused by init itself, naming the cliques' cells and asking for fewer or smaller cliques. For each statistic
  that would replace an assumption, init counts the register entries it replaces, now one per such row rather than
  one per cell. A bundle without cliques keeps its bytes. ADR 0021 amendment of 2026-11-28.
- Large version counts no longer take time in proportion to every entity times the largest count. Fitting the counts
  to the rooms read `c - 1` lengths for every entity, `c` being the largest count, so a `versions` shape with one
  long level made a plan of 20,000 entities and 200,000 rows take 255 s in place of 0.10 s (0.21 s now), and one
  entity with a count near ten million held about 1.6 GB. An entity now reads, in blocks, only as far as its room can
  fit: at most twice the lengths that fit and one more. At most 8,192 lengths are held at once, and every sum is
  exact: before, a TIMESTAMP room of thousands of years with tens of thousands of versions could wrap a sum past 64
  bits and give an entity a count its room does not fit. Plans recorded by an unreleased build of the fit replay to
  new bytes when their fit is past the budget or their old sums wrapped; every other history the fit deals keeps its
  bytes.

## 0.13.1 - 2026-11-28

Fixes to the bundles `fluxsim init` writes from a profile. This resolves the three known issues listed for 0.13.0: a
date column's declared range could be widened past the days a `derive` over it keeps in range, a contract check that
orders a termination after an activation could hold on fewer rows than declared (the contract-order fix concerns some
private releases that publish a table's history), and a profile cut by the unused list could give another bundle than
the whole profile. For every case measured, a profile with the listed statistics removed now gives the same bundle;
this is checked in CI over the repository's fixtures, and is not proved for every profile. `init` also writes the end
share of a contract that marks an entity's end by a value. A release that lists a date pair with an order it does not
publish now gets the lifetime of the contract's check of the two dates, so its bundle changes.

### Fixed

- `fluxsim init` writes the end share of a contract that marks an entity's end by a value
  (`lifecycle.endMarker`). A profile of such a table closes no last version, so init read an end share
  of 0, wrote no `end`, and no generated entity ended. The share is now the ended entities over the
  entities: the marker column's first values and changes into the marker where every cell is
  published, else the rows its histogram puts on the marker. A withheld last-version share no longer
  takes the marker's share of rows for the share of entities. A table without an end marker keeps
  its bytes. ADR 0017 amendment of 2026-11-27.
- `init` holds a date column's declared range to the days the contract's derives over it keep in range. A `derive` that
  is `DAYS_BETWEEN`, `MONTHS_BETWEEN` or `YEARS_BETWEEN` of a date literal and the column, whose derived column declares a
  `range` rule, bounds the column as a range of its own does. An end of the range past those days, whether it came
  from a histogram's last edge, the contract or a widening, is cut to them; a range inside them keeps its bytes, and a
  widening that would need an end past them leaves its entry out and lists it as unused. The draw's bins keep the
  profile's shape inside the cut: a bin the cut reaches into has its edge moved and its weight scaled by the share of
  its days kept, a bin wholly outside is left out, and the summary and the register say so. The column's histogram
  property is left out with the reason, and a table left with no property is not scored. Days that leave one day of
  the range, none of it, or no day at all keep the range as published, and the assumptions say that the derive is not
  honoured.
- `init` listed a history entry whole as unused when no statistic of it was read, though its `start` and `end` laid out
  the table's lifetime (a table whose history is not written, because its contract declares no open end, say). A release
  made by dropping the listed statistics lost the entry, and with it the two columns the lifetime was read from, so the
  lifetime fell back to another date pair, the end was laid out from the wrong date, and a share of the versions ended
  before they started. The entry now stays, as it does beside a statistic that is read: the members the reader needs of
  it are not listed, and the others are listed one by one. Each statistic keeps the state the rules gave it, and for
  this shape a release cut by the list gives the same bundle as the whole profile. Because those members are no longer
  listed, an `--allow` naming the history entry now accepts nothing and can be removed.
- `init` listed the published maximum of a key column as unused when the key belongs to an emit projected from a
  history, though its presence is what has the column declare a range (the span of the key is then moved out to the
  bound of a committed state, which hid the reading). A release made by dropping the listed statistic lost the range.
  The maximum is now read, and not listed.
- `init` listed statistics as unused that decide how a table is written, so a release made by dropping the listed
  statistics gave another bundle. This closes three shapes, and the last entry below closes four more.
  - A relationship's histogram of children per parent over an emit projected from a history. The count is refused and
    given to no history parent (the history writes its own, or the emit counts events or periods), but its presence
    has the emit's foreign key follow the history in place of being drawn over the span of the key it references. The
    histogram is now read and not listed; a mean beside it decides nothing and stays listed.
  - A table of foreign keys and nothing else whose counts take every key off its own draw is left with no column to
    declare and is not written, and without the counts it would be. The histogram of each such count is now read.
  - A date pair that dates a child date by a `within` entry can have the plan ask for the date's declared range to
    be widened, and the next pass may lay the table's lifetime out over that date in place of the entry (an open end
    in the year 9999 is the usual case); the range stays widened, but the pair was listed as unused. The statistics of
    the entry that asked for the widening are now read. Such a statistic decides as a pair with its order, not alone.
- `init` keeps a contract's date order on the table of the current rows of a history when the release publishes no
  order for the two dates (the pair is listed with its order withheld, suppressed or noisy, or not listed). A check
  such as `ended_on IS NULL OR ended_on >= began_on`, where a rule sets the end from a version's start or end and the
  beginning is a plain column of the versions, was left to chance: the beginning was drawn apart from the starts, and
  the check held on fewer rows than the contract declares. The history now keeps that column with the entity's first
  start (`activation`, as `lifecycle.activation` does), so every version starts on or after it, the register says so,
  and the column keeps no `within` entry of its own. A release that publishes the order, a column a rule
  sets, a strict order, a history refused because the release publishes a column on the start's day, and a contract
  that declares its own `lifecycle.activation` keep their bytes: the activation read from a check does not lift that
  refusal. A beginning that may be NULL (not required, with a count of NULLs the profile publishes) keeps its own draw
  and the register says so; when two checks qualify, the register names the one it leaves unkept. ADR 0024 amendment
  of 2026-11-27.
- `init`: a release cut by the unused list keeps four more shapes a bundle rests on. For every case measured, a profile
  with the listed statistics removed gives the same bundle; this is checked in CI over the repository's fixtures, and
  is not proved for every profile. The shapes closed:
  - A date column a contract rule sets, whose released histogram is noise everywhere, is still written as one bin over
    the run's window, which the histogram's noise decides. The histogram is now read.
  - The `levelHistogram` property of a column that is later drawn given another column is still scored against the
    column's own histogram once the labels that cited it are gone. The histogram is now read.
  - A date pair that gives no usable duration writes a lifetime with its start only, and the pair's order named that
    start. The order is now read.
  - A pair a table lists with an order that cannot be read (withheld, suppressed or noisy) no longer claims its two
    dates. The contract's own check of them writes its lifetime, as it does for a release that lists no pair, so such a
    release gives a different bundle than before. A pair with a readable order keeps its bytes. The unused lists and
    the ledger's states change for the first three; their bundles generate from the same values. ADR 0014 and ADR 0024
    amendments of 2026-11-27.

## 0.13.0 - 2026-11-27

Profile format 1-5-0 and profile-request format 1-3-0 (a noisy history, a noisy null count and a noisy query rate in a
private release), association tables, the structures a contract declares written by `fluxsim init`, and fixes that keep
the bundles `init` writes from a private release in order: each version ends on or after its start, a validity window
stays ordered, an order lifetime keeps its ends inside their declared range, and a declared snapshot is kept. flux-stats
0.13.0 reads format 1-5-0. A profile whose history entries a release cut in part needs this engine for `fluxsim init`.

### Added

- Association tables (ADR 0039): a table of two foreign keys and no other column is declared under `associations`
  (`{emit, relationships: [a, b], distinct}`) and generated by the bipartite configuration model. Each side's rows
  per parent follow its `counts` shape and sum to the rows; the second side's stubs are paired through `permute/2`;
  with `distinct` (the default) each side is capped at the other's parents, checked against the Gale-Ryser condition
  and repaired by keyed degree-preserving switches and Havel-Hakimi, so no pair repeats, a whole-table layout keeping
  keyed ties so a dense table holds no block pattern. The repair is a global pass over the emit's rows, made once by
  the process that starts the worker pool and handed to the workers: `--jobs` and `--shard` keep the bytes.
  `plan.json` records each side's realised total variation distance from its shape and what the repair did, `plan`
  notes moved rows and a whole-table layout, and `verify` adds the lines `association:<a>,<b>.pairs` and
  `association:<a>,<b>.rows:<side>`, the second met within the side's `counts` tolerance (0.10 by default), a count no
  class of the shape holds adding its whole share. `fluxsim init` writes such a table from the two relationships'
  children per parent in place of leaving it out, with `distinct: true`, or `distinct: false` when the published rows
  are more than the pairs of the two parents; with no published `rowCount` its rows are the inverse-variance mean of
  the two sides' totals, kept within the pairs. A grouping of a side's children by a column of its parent is listed
  unused, as the sides pair stub by stub. Kernel 0.2.0 only; a bundle that declares none keeps its digests.
- Profile format 1-5-0 and profile-request format 1-3-0, written down (PROFILE-SPEC section 3a, PROFILE-REQUEST-SPEC
  section 8, ADR 0019). Each member of a table's `history` may carry a `noise` block, with its groups in the noisy
  form, when the table is one a unit of privacy follows into and is not the unit's own expose; it is charged as a
  count table over that table, L1 = L2 = `m_T`, and its share adds to the budget. A column of any domain may state
  `nullCount/2`, a noisy count of its known and NULL rows, charged the same way. A history whose every member is noisy
  no longer keeps a profile from P3. A request may ask for `history: {}` and for `nullCount/2`. The schema is
  `docs/spec/profile-1-5.schema.json`; documents of format 1-4-0 and earlier read as before.
- flux-stats reads profile format 1-5-0: a noisy history member is charged `m_T` and refused outside a table the unit
  follows into, a column's `nullCount/2` is read into `ColumnEntry.null_counts`, and a history whose every member is
  noisy no longer keeps a run from P3. Before, a `noise` block on any history member was refused in every format.
- The profile-request reader and writer read and write format 1-3-0 (`history` on a table, `nullCount/2` on a column).
  `init` asks for them, in the request it writes beside a bundle, only when the profile it was given is a private
  release, and every other request keeps its format and bytes.
- Profile format 1-5-0 lets a query's rate carry noise: the query states its `unit` (a table's rows, groups of them by the
  child columns of a relationship, or a history's entities), which gives the charge, and flux-stats reads, checks
  and charges it: groups by a followed relationship are charged `m_P`, groups by a relationship into a table the unit does
  not reach `2 m_P` in L1 and `2 m_P^2` in the squared L2, since a group can change cell without leaving. A query
  grouped by child columns that relationships from more than one parent the unit reaches give a charge, on the same
  columns in any order, is refused,
  since one unit's rows of each can move a group and the charges would add. The entity form
  is refused in the unit's own expose, where one unit is one version, and a query over groups of rows is refused a
  `groupBy`. What the profiler owes (a record matches by reading only rows of its own unit and of tables the unit does not
  reach) is stated and not checked. The P3 checks that a noisy statistic still states data (a `groupBy` on a column
  that is not a category, a `sampleSize` band of one size) run on every history member and every query statistic. The
  evidence of a P3 grade for a 1-5-0 profile names it, with the
  obligations of a noisy history, for each part the profile holds. A noisy query in an earlier format is refused as before.
- `fluxsim init` reads a private release's noisy history and noisy null counts (profile format 1-5-0). A noisy history
  member is read through its point estimate, its cells inside the noise (`noise_floor` over all its cells) carrying no
  weight; one with no cell clear of it is read as withheld. A `nullCount/2` gives a nullable column the NULL share its
  estimate states when the NULL cell stands clear of the noise. Otherwise the release cannot tell the count from none,
  and no nulls are drawn, as for a null count withheld as small, with an assumption that names the interval the release
  allows; the column can still be one another is drawn given, a clique column or a tracked one. A column a clique draws
  holds no null, so a released share of one is set aside, named in the ledger with the share, and the cliques are drawn;
  `--strict` refuses it as an unused statistic.
- `fluxsim calibrate --fit` reads a noisy query rate (profile format 1-5-0) through its point estimate. A rate whose
  unit's records, the sum of its two cells, are at most twice the noise floor over every cell of its statistic is left
  out, with a note in the fit's output (`noiseNotes` in `--json`), and a profile whose rates are all inside it gives
  `FLX-3707` naming them. Each query's squared gaps weigh the inverse of its rate's variance, scaled so the least noisy
  weighs 1, as an exact rate does.
- A column of a periodic emit drawn `given` a column a kind of its periods entry overrides is drawn after the
  projection, given the level the row holds (kernel 0.2.0, ADR 0027, the amendment of 2026-11-26); the plan refused it
  before (`FLX-3403`). On a kind's rows the column reads the override's level, and on the rows of a kind that
  overrides nothing the version's, for a column of the version, or the row's own draw, for any other column. An
  override that is no level of the column it sets reads the marginal the declarations imply, else the declared
  `support`, evenly, and is refused (`FLX-3403`) with neither, as a version's value no level names is. A plan with
  such a column says `projectedGivens: "afterOverrides"`; a plan that says `"afterProjection"`, or has no key, replays
  as it was made. A column drawn `given` the period column is still refused.
- `fluxsim init` reads the `lifecycle` a FLUID 0.7.7 contract declares on a versioned table's natural entity. An
  `activation` column that the expose has, at the validity window's type, becomes the history's `activation`, so
  every version of an entity holds its first start. An `endMarker` becomes the history's `end` as `finalVersion`
  with that column and value, at the closed share of last versions that `closeLast` used, and the profile's
  published moves between the column's levels are written without the marker's level, which only the ending
  version holds. A column or value the expose lacks, or an `activation` of another type, keeps what `init`
  wrote before and says why in its assumptions. A `currentFlag` is not written: no construct of the engine puts a
  value on an entity's last version alone, so the column keeps its own draw, and `init` says so. Before, `init` wrote
  neither member and always wrote `closeLast` (ADR 0017, amendment of 2026-11-26).
- `fluxsim init` tracks a whole-number foreign key whose profile publishes it as a category. When the table's
  history lists the column, the profile publishes few whole-number levels for it, and the table it references is not
  released whole and has no published min and max for its key, `init` declares those levels on the column with their
  published weights, so the history writes its `initial` and `transitions`. The referenced key is laid out as the
  published levels, one value per row, so every generated value of the column is a key of that table. When the
  levels span more values than the table writes rows, `init` drops end levels one at a time (the one with the smaller
  published share, the higher value on a tie) until they fit, while the dropped levels hold at most 5 % of the rows
  together; the others take their shares renormalised, the history's first values and moves leave the dropped levels
  out, and the assumptions name them and their share. Past 5 %, or when the key is a foreign key itself, the column
  stays carried and the ledger names what to change (publish fewer levels or more rows). Before, `init` declared
  nothing for such a column and the history carried it (ADR 0017, amendment of 2026-11-26).

- `init` keeps the order a contract's check declares between two dates of a row (`b >= a`, `b > a`, `a <= b` or
  `a < b`, each optionally behind `b IS NULL OR` or `a IS NULL OR`, read from the check's syntax tree). Where the
  profile publishes no date pair for the two columns, as a private release never does, it first estimates, from the
  two histograms the bundle draws the dates from, the share of rows that would break the order if the dates were
  drawn apart, counting the last bin of each histogram closed at its top as the generator draws it. When that share
  and three standard errors of it at the table's planned row count, `sqrt(p (1 - p) / n)`, are within the check's
  tolerance (none, for a check with no percent band; a table with no planned row count compares the share itself),
  both histograms stay, no lifetime is written, and a note says the published dates already keep the check. A check
  kept this way rests on the histograms of both its dates, so no lifetime of the table's other checks ends on either:
  that check is not written as an order, and its note names the check it would have broken. A date a published date
  pair lays out is no histogram's to keep a check. Otherwise, or where either date has no histogram to draw from, it
  writes a `lifetimes` entry from the first to the second, with the days between them drawn evenly from 0 (1 for a
  strict order) up to the days the run's window holds, as an assumption in the parameter register, and where the end
  had a histogram a note says it is traded for the order. The checks of a table are taken in the order of their ids,
  so the order they are listed in decides nothing. Before, each date was drawn on its own and the check held on only
  part of the rows. A published pair is read as before. You can replace the gap with a histogram of your own (ADR
  0024, amendment of 2026-11-26: a check orders two dates).

- `init` names a check that orders two dates and that it did not write as an order. A table that already holds a
  lifetime, a column another entry sets, columns of two kinds, a declared range that cannot hold every end the gap can draw, and a window
  too short for a gap each leave the check unwritten, and the notes now say which check and why. Before, such a check
  was left out without a word.

### Changed

- `init` writes a table of two foreign keys whose relationships are both laid out by counts as an association, where
  it left the table out and took its `counts` entries back (see Association tables under Added).
- The request `fluxsim init` writes names as `cliqueColumns` only the columns the contract requires. A clique column
  holds no null, and a profiler releases a column the contract leaves optional over its known values, outside the
  cliques. A request init writes for a table with optional columns now names fewer columns than before.
- The engine reads a profile that a release step cut by dropping each statistic the `init --json` inventory
  marks unused, when that leaves an entry in part. When one member of an entry is withheld and another unused,
  only the unused one leaves, and the entry keeps the rest: a date pair its `order` and no statistic, an
  exposure one of its counts, a history or a tracked column some of its members. The engine reads each member
  that is left, checked as in a whole entry, and `init` and `plan` accept such a profile, and `init` writes the
  bundle it wrote from the whole one. A citation of a member that is gone is refused as any citation of an
  unpublished statistic is (`FLX-3113`). 0.12.0 refused an entry that a release had cut in part. flux-stats'
  `parse_profile` and `load_profile_text` take `allow_emptied_entries`, off by default, which the engine sets;
  without it each entry is read as the format writes it, and a cut entry is refused naming the member it misses.
- A `within` entry that keeps a history's start inside its parent's life is read as `parent.lifetime: true`: when its
  emit is the history's, its relationship is the history's parent relationship (one hop), its `date` is the history's
  validity start and it carries no `offset`, `target` or `exposure`, the bound is applied once, through the parent's
  lifetime, and the bundle draws the rows the same bundle with `parent.lifetime: true` draws. It was refused at plan as
  `FLX-6203`, two sources for the start. Every other `within` entry on a column the history sets is still `FLX-6203`,
  and the message for a history with no parent now names `parent.lifetime` as the way to say it (ADR 0017, amendment of
  2026-11-26).
- `init` starts a periods entry and limits an events entry where the data does. A `periods` entry carries `from`
  (and `through`) from the contract's declared `range` on the period column, or else from the first and last bin of
  its published histogram, when they lie inside the run's window; a published minimum or maximum is not read for
  periods. Before, periods ran from the window's start whatever the data held, unless the histogram bounded them. An `events` entry for a history that ends no entity carries a `when` on
  the version's validity start that holds the date column's declared range or its published minimum and maximum; before, an event was
  written for every version. A history that ends entities is not limited, and the notes say why. A contract that
  declares no range, with a profile that publishes no span of the column (for periods, no histogram), writes what it
  wrote before.

### Fixed

- A column some kinds of a periods entry override, drawn `given` a column the entry sets, was drawn on the other
  kinds' rows given the level of its parent's own draw, which the entry then replaced with the version's value or
  another kind's override, so the two disagreed. It now reads the level the row holds, and a new plan of such a bundle
  says `projectedGivens: "afterOverrides"`; a recorded plan without that value replays the draw it was made with. The
  `plan` refusal 0.12.1 added for a column drawn `given` a cell only some kinds override is replaced by this rule: such
  a plan is made, and its column follows the row.
- `init` keeps a history, and the snapshot, events and periodic tables projected from it, when the profile counts a
  table's rows per parent over a relationship into the table with the history. It wrote that count as a `counts`
  entry, which the plan refuses over a table with a history, so the bundle lost its projections and then its
  history. No layout reads such a count now: it is listed as unused with the reason, in an events or periodic
  table's case that its rows per entity follow from the history. Only a history that is written holds a relationship
  back (ADR 0027, the amendment of 2026-11-26 about counts per entity). When the plan refuses a history, `init` lists
  each statistic of the history as unused, in the ledger and in the list it prints, with the plan's own reason for the
  refusal, where it gave the text of the `counts` refusal before.
- A sampled `verify` whose run holds a few records of a grouping level that the profile holds no record of, fewer
  than `records.min`, passed where the full `verify` refused the group (`FLX-5005`). The sample now holds such a
  level's records to the floor, as the full comparison does.
- A profile cut in part (see the entry under Changed) was graded as if the cut members had been released without noise:
  a noisy history or date pair with a member gone fell to `P1`. The grade now counts the members that are left. In
  `flux_stats`, `holds_nothing` of a date pair, a relationship's date pair and a history is true only when no member is
  left. A profile entry cut to its names alone is graded by the members it keeps as well, so a fresh plan of such a
  profile can grade higher (`P3` where it was `P1`), and its plan digest changes, since the plan records the grade. A
  recorded plan keeps the grade it records and replays as it was made.
- A table that links to a projected emit (a snapshot or an events emit) read the rows the emit would draw
  without its projection, not the rows it writes, so a `within` entry through a link into a snapshot kept a date
  inside a lifetime the snapshot does not hold, and `verify` reported the entry met on fewer rows than it covers. The
  link now reads the rows the projected emit writes, in a rule, a `within` entry and a column drawn `given` the linked
  row. So does a parent's summary over a child that reads one, and a snapshot, events or periodic emit projected from
  a history that reads one of another history, which is derived from the history as it reads it. A path of two links or
  more that passes through an events emit whose foreign key the projection sets still reads the row that emit would
  draw, not the row its cell names, and `verify` reports a rule over it as violated. A new plan that has such
  a link says `projectedReads: "final"`, and a recorded plan without it replays the link as it was made (ADR 0027, the
  amendment of 2026-11-26 about linked rows).
- A history that keeps to its parent's lifetime (`parent.lifetime`) with a rule that reads `previous` was refused at
  plan (`FLX-3403`, "whose plan this pass does not read"), though each plans without the other. It plans, and
  `verify` holds the rule on every version (ADR 0017 section 7).
- A history whose plan reads a projection of itself, directly or through other emits (a link into the snapshot
  projected from it, a link to a table that links to the snapshot, a summary, a `within` entry, a column drawn
  `given` the linked row, a weighted pick or a `parentWhen`), and two histories that read each other's projections,
  were planned with rows that differed from the projection they read. A new plan for such a bundle is refused at
  plan, up front (`FLX-3403`), naming the history and the emits in order: a plan for it needs a derivation that
  follows the dependencies of each column, which a later change will design. Read a drawn column of the history
  instead. A recorded plan replays as it was made (ADR 0027, the amendment of 2026-11-26 about linked rows).
- `init` draws a DATE column that the profile gives no distribution (a private release that publishes nothing for the
  table, or a released histogram that is noise everywhere) where the contract's derives over it stay inside their
  declared range. A `derive` that is `DAYS_BETWEEN`, `MONTHS_BETWEEN` or `YEARS_BETWEEN` of a date literal and the
  column, in either argument order, whose derived column declares a `range` rule, bounds the draw to the dates the
  engine's own evaluator keeps in that range; the column is declared as one bin over them, cut to the run's window and
  to its own range, and labelled an assumption that names the derive. Two derives intersect; an empty intersection, or
  a bound with no end to draw to, keeps the even draw and the report says why. Before, the column was drawn evenly
  over the whole window and `verify` reported most rows of the derived column outside its range (ADR 0014, the
  amendment of 2026-11-26).
- `init` refused a bundle with `FLX-6204` ("init widened the declared date ranges the plan's check asks for, and the
  plan still asks for them") when an enforced `within` date was drawn by bins alone: a date column whose published
  statistics are quantile bins with no published minimum is declared by its bins and no `range`, the plan reads its
  first and last edges as the range, and the widening wrote only a declared `range`, so it never changed what the plan
  read. The widening now reaches such a column: it declares the range the plan reads, moves its ends as it moves a
  declared range, and takes the outer bin edges along (ADR 0024). A column no entry asks to widen keeps its bytes, and
  a column the contract's range would not hold is left undated as before.
- A validity window's end column that publishes values in the year 9999 stretched the run's window to the year 9999
  when the contract declares no `openEnd` for it. The year 9999 spells an open end and marks no instant, so the window
  now keeps to the dates the data holds, as it does for a declared `openEnd`, and the `time window` note names the
  column and says to declare the `openEnd` on it. Nothing is read as an open end from the profile (ADR 0017, the
  amendment of 2026-11-26 about an undeclared open end). Another date column that reaches the year 9999 still gives
  the window its span.
- A `dependency` whose `from` and `to` name the same column stopped `plan` and `validate` with a bare `ValueError` and
  a traceback. It is `FLX-6208` now, naming the column: a dependency reads its `from` columns to determine its `to`
  columns, so a column on both sides is a cycle of one.
- `init`'s check of the bundle it is about to write built each emit's plan without the columns that a history, a
  projection or a snapshot sets, so a contract date range on such a column that missed its own statistics was refused
  by `init` with `FLX-3403` although `plan` accepts it. The check plans each emit as `plan` does.
- `validate` accepted a date range that holds no value (its low end beyond its high end) when any emit of the bundle
  took its rows from the run, because its relation check builds no plan then; `plan` refused it with `FLX-3403`.
  `validate` reads the range of every drawn emit and refuses it with the same code.
- `calibrate --fit` seeded each candidate from the unpatched bundle's `H` at the run's `--scale` without the rows a
  tracked foreign key's floor raised a parent to, so the unpatched bundle read as a candidate drew other rows than a
  plain run at that scale. The common draws take the floors the run has.
- A tracked foreign key into a parent whose key is an identifier is refused at `plan` (`FLX-3403`) unless the parent
  holds every identifier of its length. The parent's keys are a keyed permutation of the row index, so a parent with
  fewer rows than there are identifiers holds a few of them and no level a contract declares can be shown to be one;
  the plan was accepted before, and cells of the child then named keys the parent lacks (`verify` scored the link far
  below 100 %). A parent whose rows fill the space (16 to the power of `identifierLength` rows at the plan's scale, not
  a UUID) holds every lower case hex identifier of that length, so each level of exactly that form is a key and the link
  is whole; a level of another form is refused, naming it, and so is a parent a `--scale` below 1 cut. A foreign key
  that is not tracked takes a key the parent holds, as before.
- `init` read a number column's released histogram with every bin at face value, so noise in an outer bin drew values
  the column does not hold. An INT or DECIMAL column read from a histogram released with noise is now read as a date
  column is (ADR 0019, the amendment of 2026-11-26): a bin whose count does not exceed `noise_floor` over the
  histogram's cells carries no weight, its register entry says so, and a contract `derive` over the column
  bounds its result by the hull of the bins that carry weight, not the histogram's whole grid. When no bin clears the floor, the column is drawn evenly over its declared range as a noted assumption, which
  `--strict` refuses. The declared range, the histogram's whole grid, and the histogram property stay, so `verify`
  still scores the column. A column the contract makes a key keeps its bins as they stand, since its rows hold
  distinct values. Only bundles written from profiles released with noise change, and only for a number column with a
  bin at or below the floor: an exact histogram, and a release whose bins all clear it, keep their bytes.
- `init` wrote an exposure on two exposes that reach one parent through relationships of the same name, and `plan`
  refused the bundle (`FLX-3403`, "at most one declares it"): the parent's counts cannot tell the two apart. It now
  declares the one whose exposure is published over the most children, the lowest expose id when they are equal,
  whatever order the profile lists them in. The other's exposure statistics are unused, with a reason that names the
  expose that declares it, and its `within` entry is written without `exposure` (ADR 0025, the amendment of
  2026-11-26). An exposure over a relationship whose foreign key `init` leaves drawn is no longer declared either,
  since the plan refused that bundle too. A bundle with no two such exposures keeps its bytes.
- `init` wrote a `counts` entry over a relationship whose pick a `sharedColumns` copy sets, and `plan` refused its own
  bundle (`FLX-3403`, "it is on the counted layout; a copy sets the pick alone"). The contract's copy now stays
  and the relationship is laid out by no counts entry: its foreign key declares no draw of its own, and every
  statistic of its profile entry is unused, with a reason that names the relationship the copy goes through. No
  exposure is declared over that relationship either. A copy of a column that is no other relationship's foreign
  key, and every bundle without `copies: true`, keep their bytes (ADR 0022, the amendment of 2026-11-26).
- `init` left a version's end drawn apart from its start when a release publishes the two as one `history` entry and
  withholds that entry's lengths (and with them, often, the versions per entity, the first starts, the chain and the
  last versions): the history was skipped, the one date pair left became the only lifetime, and the end took its own
  histogram, so a share of the versions ended before they started. The two cases are now read apart. Where the history
  can be written, it is written from what the release does publish: the entities from the natural entity's distinct
  count (the versions spread evenly over them), the first starts from the start column's own histogram, the closed
  share from the open mass of the end column's histogram (or the lifecycle's end marker where that histogram is not
  drawn from), and the length from the two published histograms, as the histogram of gaps that turns the starts into
  the closed ends (Richardson-Lucy updates from an even start, a fixed count, whole-number arithmetic), each an
  assumption in the register. Where it cannot (a required end with no declared open end, a column the release
  publishes on the start's day that no `lifecycle.activation` keeps with it, or an end drawn from no histogram), the
  start and the end of the history entry are laid out as one lifetime with the same derived gaps, or gaps drawn evenly
  over the run's window, and the end's histogram is traded for it with a note; a table with a published date pair on
  that start and end keeps that pair. A histogram property of the end that the derived gaps cannot reproduce within its
  tolerance is left out, with a note. A release whose history `init` already wrote, and one that publishes the pair as
  a date pair, keep their bytes.
- `fluxsim init` keeps the ends of an order lifetime inside the range their contract declares. A check such as
  `returned_on IS NULL OR returned_on >= borrowed_on` becomes a lifetime whose gap is drawn evenly over the run's
  window, and the generator cuts the gap to the end column's declared range. A column the profile gives no
  distribution declares no range, so nothing was cut, and a window wider than the data put most ends outside the
  range the contract holds the column to. `init` now declares the contract's range on such an end (both ends given,
  a strict end moved in) and bounds the gap by it, from the earliest start to the range's last day. With a range
  the lifetime can be shown to hold, a required end or a check with no NULL branch is ordered too, where `init`
  wrote none. An end that already declares a span inside its contract's range keeps its bytes. One whose published
  histogram or range reaches past the contract's range (releases round their extremes outward) takes the part inside it:
  its range is cut to the contract's, the lifetime draws the column, and its histogram, which cannot partition the
  cut range, is traded for the order with a note (ADR 0024, the amendment of 2026-11-26).
- `fluxsim init` no longer writes an association whose pairs rest on an assumed parent row count. A parent the
  profile gives no row count for has an assumed one, and the total of children over it is none: the pairs came out
  of a mean of two totals, one of which was the assumption, and broke the shape of the other side. The pairs now come
  from the side whose parent rows are published, and the assumed parent takes the rows its own mean children per
  parent make of them (both sides of an association count the same pairs). Where both parents are assumed, where a
  side publishes no mean, where another table also refers to the parent, or where the rows derived cannot hold the
  pairs, no association is written, as before associations existed, and a note says why. The assumed parent's mean is
  read over the cells of a noisy histogram that stand clear of the noise, and a histogram with none gives no mean.
  Parents with published row counts keep their bytes (ADR 0039, the amendment of 2026-11-26).
- `init` dropped a snapshot, and every version it could have named with it, when a `counts` entry would have set one
  of its foreign keys and the history is laid out under another parent. The snapshot is the history's current rows, so
  it holds the history's value in that column, and that value is a key of the parent whenever the history declares a
  relationship of its own over the same column to the same keys and requires the column, as the history's picks come
  from the parent's rows. The test asked for a history `parent` over that expose instead, so a table that was also
  counted per a second parent kept its own rows, and its keys and the history's entities no longer matched (a share of
  the table had no version and a share of the versions named no row). The snapshot is now written when the history
  declares that relationship, and so is a change-events or periodic table that is counted the same way. The `counts`
  entry is not written, and its statistic is unused with a reason that names the table and the history. A history
  that declares no such relationship, or does not require the column, keeps the refusal, and every bundle with no
  such counted table keeps its bytes (ADR 0027, the amendment of 2026-11-26).
- `init` left a versioned table's validity window out of order when the release publishes the days between its end and
  another column and none between the window's own two dates: that pair took the table's one lifetime, the end was laid
  out from the other column, the start was drawn on its own, and a share of the versions ended before they started. The
  window the contract declares now takes the lifetime from a start to an end (the window's own pair where the release
  publishes one that holds, and else gaps derived from the two published histograms, or drawn evenly over the run's
  window, as an assumption in the register), and the pair that would have laid the date out is unused, with a reason that
  names the window (or the history, where the release's history entry already gave the window its lifetime). The same holds for a pair between a window date and a column outside it, for a pair of the window
  the release withholds, and for a window whose two histograms would not keep the order drawn apart; a window they
  already keep in order (also where a pair lays out its start), a table whose history `init` writes, a release whose history entry already gave the window its
  lifetime, and a table with no declared window keep their bytes. A nullable end whose declared range stops short of
  the last start is laid out all the same, as an end past the run is NULL and no gap can draw one outside the range (the
  lifetime was declined before, and the end was drawn on its own or laid out by another pair). A column that the other pair tied to a window date
  (the same day, say) is then drawn on its own, since a table declares one lifetime. The lifetime keeps the end inside the
  range its contract declares, as the lifetime of a check does: the gaps are cut to it, and it is declared on the end where
  the published histogram of the end reaches past it. A date pair whose order decides that the window takes the lifetime, or that a column published on the history start's
  day keeps the history out, is listed as used and no longer as unused, so a release made by dropping the unused
  statistics gives the same bundle (ADR 0024, the amendments of 2026-11-27).

### Known issues

Fixes are planned for 0.13.1.

- `fluxsim init` can widen a date column's declared range far back to meet a `within` entry's offset when the contract
  declares no range for the column itself but bounds it through a `derive` (for example a count of months with a
  declared range). The derived column then misses its range on most rows. Declaring a `range` on the date column avoids
  it.
- From some private releases that publish a table's history, a contract check that orders a termination after an
  activation holds on fewer rows than declared.
- A profile cut by the unused list of `fluxsim init --json` can, for a few shapes, give a bundle that differs from the
  whole profile's in some fidelity properties and allocations. One such shape is a history entry whose start and end
  lay out a table's lifetime.

## 0.12.1 - 2026-11-26

Fixes to the bundles `fluxsim init` writes from a private profile release, and a `plan` refusal of a periods
column drawn given a cell that only some kinds override. This resolves the two known issues listed for 0.12.0:
a column's values could fall outside the contract's declared range through a `within` entry `init` wrote, and a
sparse categorical column could make `init` drop every projection.

### Fixed

- `init` keeps a bundle's projections when a column a projection takes from the history is drawn at equal weights
  over the levels its support names (a contract's enum, or the levels the profile lists, with no counts published).
  A projected column declares no support, and the support was all its draw read, so the plan refused the bundle
  (`FLX-3402`) and `init` wrote it without any projection: a table projected from a history then drew keys of its
  own. The column now keeps those levels, at equal weights.
- `init` no longer widens a date column's declared range past the range the contract declares for it. When the
  plan's check of an enforced `within` entry (ADR 0024 section 5) would need that widening, because the parent's
  lifetime can end before the column's range starts, say, the entry is not written, the statistic it rests on is
  listed as unused with the reason, and the column is drawn inside its range. The widened range let most of the
  column's rows fall outside the contract's range. The end column of a period is held to its contract range the
  same way.
- `fluxsim explain FLX-6204` says that `init` refuses with it too when the date ranges it widens for an enforced
  `within` entry do not settle.
- `plan` refuses (`FLX-3403`) a column some kinds of a periods entry override, drawn `given` a cell the entry sets on
  the rows of a kind that does not override it (that kind's override, a column of the version, or the period
  column). On those rows the column was drawn given the level of its parent's own draw, which the entry then
  replaced, so the rows disagreed with the column's table, with no error. A parent held for another column, and one
  the entry sets only on the rows the column is overridden on, are served as before. A recorded plan replays the
  draw it was made with.

## 0.12.0 - 2026-11-26

A Kafka sink, `fluxsim init --window` and `--history`, `validate --profile`, history and periods declarations
on kernel 0.2.0, a declared open end and version chain read by `init`, and fixes to `init`, projections, date
ranges and `verify`. The engine now needs `flux-spec>=0.5.5,<0.6`.

### Added

- flux-stats: `noise.noise_floor(mechanism, scale, cells)`, the count a released cell must exceed to stand clear
  of the noise among `cells` cells, a union bound at the confidence `noise.widening` uses, and `noise.ceil_ln`,
  which it reads `ceil(ln m)` with in exact arithmetic (ADR 0019, the second amendment of 2026-11-25).
- `init --json` carries `ledger.unused`, the list an owner can leave out of the profile: an entry the profile reader
  holds whole (a calendar entry with none of its histograms read, say) is named by its own pointer, so dropping
  exactly that list leaves a profile the reader accepts. `ledger.statistics` still names each statistic on its own,
  with its state; dropping every one it calls unused can leave an entry the reader refuses (`FLX-5036`).
- `FLX-3125`, the refusal of a date or timestamp column that publishes one value the engine cannot yet write on every
  row, when something the bundle writes needs its table.
- `init --window START END` sets the run's time window yourself. The dates are `YYYY-MM-DD` (midnight UTC) or RFC 3339
  timestamps, with START before END, and the output names the window under "time window".
- `init --history FILE` merges a declared history into the bundle: the file's histories, snapshots, events and
  periods, its `asOf` and, optionally, its time bounds. `init` writes the bundle to fit it: no counts entry over a
  projected emit or over the history's parent relationship, no exact allotment on the history's or a projected
  emit's columns, and no weight for the ended status on a carried end column. When `plan` still refuses the bundle,
  `init` says so, names the file, and writes nothing. The numbers of such a history are assumed, for the reason
  "declared by --history", and cite nothing of the profile's history. Without the flag, `init` writes a history from
  the profile as before. `init --json` names the file as `historyFile`.
- `validate --profile FILE` (`profile=` in `flux_engine.engine.validate`) reads the profile a Simulation pins and
  refuses what `plan` refuses about it: a profile that is not the pinned one or cannot be read (`FLX-3109`,
  `FLX-3110`), an overlay that names a table or column the profile lacks (`FLX-3105`), and a profile that lacks a
  table or column the bundle's register cites (`FLX-3113`). A profile given to a Simulation that pins none, and the
  grade floor (`FLX-4005`), are left to `plan`.
- Register format `1-4-0`. A register that counts a new position, or cites a rank correlation or the
  `cliqueMarginal/2` clique definition, names `1-4-0`; any other register keeps the format it had, from `1-0-0` to
  `1-3-0`, and every digest it had. See `PARAMETER-REGISTER-SPEC.md`.
- A history can keep to its parent's lifetime: `history[].parent.lifetime: true` (kernel 0.2.0, ADR 0017, the
  amendment of 2026-11-24). It needs a `lifetimes` entry on the emit the `parent` relationship reaches. An entity's
  first start is drawn inside its parent's lifetime with room for the versions it takes, its versions are fitted to
  end by the parent's last day, and an entity whose parent ended ends: its final version starts, or its last version
  closes, by that day. Those entities count towards the end `share`. `fluxsim verify` adds `history:within_parent`;
  for a history with no `end` it holds a closed last version only when the parent's last day is at most `until`. A
  generated run never writes a version it knows breaks it. An entity whose parent leaves room for fewer
  versions than it was given is capped at that room, and the versions it loses go one at a time to the entities
  with the most room left (the allotment `one_to_one` uses, with a cap for each entity), so the emit keeps its
  declared rows; only when no entity has room left does the history hold fewer rows, and plan, apply and verify
  count the rows it has. That shortfall is recorded: the emit's entry in `plan.json` holds `declaredRows` and
  `shortfall` (only for an emit with a shortfall above zero, so every other plan keeps its bytes and run id; the plan
  digest covers them), and `fluxsim verify` prints one line, `shortfall <emit>: <rows> rows written of <declaredRows>
  declared (<shortfall> short)`, for it (`historyShortfalls` in `--json`). A history under such a history is laid out
  after it. A parent that leaves no room for even one version is `FLX-3403` at plan, naming
  `history(<emit>).parent.lifetime`, how many entities it is and their parents' lifetimes. A history without the
  key keeps every byte. A parent that declares a history of its own must carry the lifetime columns (a column its
  history sets, or a rule sets, can differ between versions): `FLX-3403` at plan names the emit and the columns.
  `plan` notes how many entities were capped, how many versions moved, any shortfall and how many entities end in
  one version with their parent, and the plan-time work of the bound grows linearly with the entities.
- A periods kind's `when` and an events `when` can read the history's end column (`history[].end.column`, such as
  `status`), so a kind can leave out the ending versions: `status <> 'retired'`. On an ending version the column
  holds the end value and on any other a drawn level, so the predicate is known at plan time only where every level
  the column can draw gives the same answer; where they differ it is `FLX-3403`, naming the kind and the column
  (ADR 0027, the amendment of 2026-11-24). A contract rule that sets the end column is `FLX-6203` at `plan`, as a
  rule on a column the projection sets is: the history writes the end value there, and the rows are held to it. A
  `when` that does not name the column keeps its bytes.
- A `sharedColumns` copy into the foreign key of another relationship sets that relationship's pick, under
  `copies: true` on kernel 0.2.0. A trip that copies `depot_id` through its vehicle takes the
  depot the vehicle has, so the two agree on every row and a rule over `depot.<column>` reads that
  depot's row. The copied column must be the source's own foreign key to the same keys, which keeps the
  value a key of the target; what cannot hold is refused before a row is drawn, among it a copy through a table
  that declares a history or is projected from one (a snapshot, events or periods emit), which is `FLX-3403`
  naming the relationship (ADR 0022, the amendment of 2026-11-24). A bundle without `copies: true` keeps every byte.
- `from` and `through` on a `periods` entry (kernel 0.2.0). Both are `YYYY-MM-DD` texts: `from` is the day the first
  period starts on, the anchor every period is counted from; `through` is the last day a period may start on,
  inclusive. The count, the layout, the slices and the kinds follow, a longer window appends no period past
  `through`, and a range outside `timeBounds` is `FLX-3403` at `validate` and `plan` (ADR 0027, the amendment of
  2026-11-24). An entry without the keys keeps its bytes. A period that would start past the calendar (a window or
  a `through` at the end of year 9999) ends the list, in `plan` and in `verify`, where it raised a raw error.
- `fluxsim init` writes a history's `parent` from the history's many-to-one relationship: the relationship, `minChildren`
  and the `children` classes, read from the version rows per parent the profile counts and kept as the shape of
  entities per parent (ADR 0017, the amendment of 2026-11-24). The entities are then grouped under their parent, so
  a projection copies the parent's key consistently. A bundle for a contract without such a relationship is unchanged.
- `fluxsim init` tracks a foreign key into a table the profile releases whole: the column declares the table's keys
  as its levels and takes its `initial` and `transitions` from the history statistic. A key that is not published, or
  a change that names no key, leaves the column carried, with the reason in the ledger (ADR 0017, the amendment of
  2026-11-24).
- A Kafka sink: `fluxsim run --sink kafka:HOST:PORT[,HOST:PORT...]` (and `fluxsim apply --sink`) delivers every stream
  to Kafka topics, from the optional `flux-sim-engine[kafka]` extra. Records are keyed by their entity and partitioned
  as a Java producer would, carry the event's time as their timestamp, and are written as rows or, for a history's
  change events, in Debezium's envelope with tombstones, as plain JSON or through a schema registry (a subject the
  contract names, or one derived from the columns). Each stream is delivered exactly once in one transaction per
  stream, unless `commit-every` is given, that also commits its progress, so a retried delivery resumes where it
  stopped; `transaction-timeout` (900 seconds by default) bounds a transaction, and an unpaced stream that cannot fit
  in one is refused rather than left to the brokers. `pace=realtime` and `pace=xN` send a stream at its event-time
  rate without changing a byte of what it holds. Without a registry a value is compact JSON in the stream's column
  order; with one, Avro and JSON Schema values are written behind the registry's framing without a lookup per record,
  and batches are compressed (`compression=none|gzip|snappy|lz4|zstd`, `lz4` by default). Every target declares its
  audience, `internal` (needs a run graded P1 or better) or `external` (needs P3 or better, worked out from the pinned
  profile, so `--profile` is given to `run` and to `apply --run-id`), and a stream below the minimum, from a run that
  pins no profile and declares no plugin, or from a run whose receipt and streams are not its plan's, is refused before
  anything is contacted (`FLX-3512`); declarations Kafka cannot take are `FLX-3513`, a topic that will not take the stream,
  or a stream this run's `sink-receipts.json` records as having reached the topic, whole or in part, whose progress the
  brokers have since dropped while the topic stayed, is `FLX-3514`, and a registry subject that cannot carry it is
  `FLX-3515`. A receipt records the run's grade, or with `--profile` the weaker of the run's and the profile's, and
  says which (`gradeSource`). No digest moves. See
  [Stream a simulation into Kafka](docs/how-to/stream-a-simulation-into-kafka.md) and [ADR
  0038](docs/adr/0038-a-kafka-sink-keys-records-by-entity-delivers-each-stream-exactly-once-and-sends-only-what-its-audience-may-see.md).
- A sink is now told more about a stream: `StreamContext.privacy_grade`, the grade the run is held to,
  worked out from the run's bound plan, `run-digest.json`, `receipt.json` and bundle as `apply` reads it, and from the
  pinned profile when the command was given it (`RecordedGrade`, which says what is missing or does not check);
  `StreamContext.bundle_directory` and `StreamContext.simulation_id`, which say where the stream's declarations are;
  and `StreamContext.delivered` and `StreamContext.committed`, the receipts the run's `sink-receipts.json` already holds
  for the stream, whole and so far. A sink that commits what it sends keeps a receipt of the stream so far there after
  each commit, through `StreamContext.record_committed` (`write_progress`), until the stream's receipt replaces it.
  Both writers of the file hold an advisory lock on the run directory across each read and write.
  `fluxsim run --sink` and `fluxsim apply --run-id --sink` fill them all; `apply --run-id` takes `--profile` with
  `--sink`, for an external audience. They default to `None` (`delivered` and `committed` to empty), no digest covers
  them, and the existing sinks ignore them. `privacy_grade_of` takes the `receipt.json` document its caller read
  (`receipt=`), so the streams delivered from a run directory are the ones its checks covered.
- The page [Where FLUX fits](docs/explanation/compared.md) says what FLUX is good at, where it is not, and how it
  compares with 24 other synthetic and test data tools, with the roadmap for many-core speed, a living clone and
  learned generators. The README gains a short Roadmap section that links to it.

### Changed

- The engine needs `flux-spec>=0.5.5,<0.6` (was `>=0.5.4`). 0.5.5's FLUID 0.7.7 preview declares a versioned
  table's open end and version chain (`validityParams.openEnd` and `chain`), which `fluxsim init` reads into a
  history; under 0.5.4 a contract that declared either was refused by validation.
- The engine reads a profile in which an entry holds only the keys that name it, as when a release step drops
  every statistic the `init --json` inventory marks unused, as an entry that holds nothing, kept in its place:
  `init` and `plan` accept it, and a citation at or under such an entry is still refused (`FLX-5036`). The entries
  are a calendar entry, a date pair, a relationship's date pair, an exposure, a history and a tracked column of
  one. An entry that holds some of its statistics, but not all, is refused as before. flux-stats' `parse_profile`
  and `load_profile_text` take `allow_emptied_entries`, off by default, which the engine sets.
- A profile's `privacy` block may state more loss than its noisy statistics and cliques spend, including when none
  remain; a stated loss is an upper bound, and a total below what they spend is still refused (`FLX-5036`). The grade
  comes from the statistics alone, so a block that nothing spends earns no grade, and `init` notes the stated and
  spent figures when they differ (`privacyLoss` under `--json`). ADR 0019 is amended.
- `flux_engine.author.author_bundle` takes one `AuthorInputs` instead of separate arguments.
- `flux_engine.author.replace` exports `ASSUMPTIONS_REQUEST_PATH` (`requests/assumptions.profile-request.yml`, inside
  the bundle directory) in place of `ASSUMPTIONS_REQUEST_SUFFIX`.
- `init --window` refuses a window that does not hold the range of a date column, whether the profile publishes it or
  the contract declares it, a loose range such as `between '1900-01-01' and '2100-12-31'` included. The message names
  each column, its range and the window. A range is not cut, since the bins of a property partition it. A contract
  range that ends in the year 9999 is not read as a range, so it neither widens nor refuses a window.
- `calibrate --fit` reads no held-out profile for a bundle that declares no held-out query: a profile given with
  `--held-out` is not read, where it was refused with `FLX-3702`, and the note says so.
- `flux_engine.calibrate.fit.run_fit` raises `HeldOutNeeded`, a usage error with no `FLX` code, when the bundle
  declares a held-out query and the request names no held-out profile. `calibrate --fit` reports it with exit status
  2, as it reported a missing `--held-out` before.
- A history's `end.share` is now a share of every entity. It was a share of the eligible ones, so a declared share
  on a history whose `end` has a column (entities of two versions or more) ended fewer entities than it named.
  The ended entities are still chosen among the eligible ones; when fewer are eligible than the share asks for,
  every eligible entity ends and `plan` notes the share yielded (ADR 0017, the amendment of 2026-11-24).
  A plan that allots it so says with `historyEndShare: "entities"` in `plan.json`, which the plan digest covers, and
  a recorded plan without the key replays the old allocation: **a plan made by 0.11.1 or earlier replays to the run
  digest it recorded, and planning the same bundle again moves the plan digest, the run id and the bytes of such a
  history and of every projection of it**. A history with no `end`, and a `closeLast` end without a column, whose
  every entity is eligible, keep their bytes, their plan digest and their run id, since their plan carries no key.
  Kernel 0.2.0 is unchanged, so an engine without this change ignores the key and replays a plan that carries it
  to other bytes.
- Under `copies: true` on kernel 0.2.0, a `sharedColumns` entry that names a foreign-key column of another
  relationship was listed as declared and not generated. It now sets that relationship's pick, so **the bytes of
  that foreign-key column move** and a rule that reads through the relationship reads the copied row, or the plan is
  refused (`FLX-3403` or `FLX-6210`, naming the column and the relationship) where the copy cannot be carried out
  (ADR 0022, the amendment of 2026-11-24). A bundle without `copies: true`, and kernel 0.1.0, keep their bytes.
- `fluxsim init` projects a snapshot, events or periodic table that is also a counted child of a parent: the table's own
  `counts` entry is dropped. For a snapshot, which has one row per entity, its children per parent are entities per
  parent and go to the history's `parent` when the history has none of its own; for an events or periodic table they
  count events or periods, so the statistic is unused, with that reason, whatever the order of the exposes (ADR 0027,
  the amendment of 2026-11-24). The ledger names where each statistic went. A table whose foreign
  key the history holds without writing a `parent` over the same parent stays unprojected, with the reason in the
  ledger, since it would copy values that are no keys of the parent.
- In a history bounded by its parent's lifetime, an entity the parent's end forces to end keeps one version as its
  ending version from its first start (ADR 0017), and its periodic rows stay inside the parent's life.

### Fixed

- An instant before the year 1000 is written with a four-digit year on every platform, as RFC 3339 writes it
  (`0001-01-01T00:00:00.000Z`). Below 1000 the engine used the platform's `strftime`, and glibc writes the year 1 as
  `1`: on Linux a TIMESTAMP cell then held no RFC 3339 instant, and `fluxsim init` failed on a run window that starts
  before 1000, such as one a profile's year grid gives when its first bin, from 0001-01-01, holds records. macOS
  wrote four digits already, so its output does not change.
- `plan` refused (`FLX-3403`), and `validate` warned of, a date column whose declared range reaches past the run's
  window even when its draw stays inside it, as a range read from a profile does (its full year grid, with weight only
  in the bins inside the window). Both now read the edges the draw can reach: the weighted bins' hull, or the declared
  range when the column has no bins. A bin outside the window that carries weight is still refused (ADR 0017, the
  amendment of 2026-11-25).
- `verify` no longer refuses (`FLX-5037`) a histogram of a DATE column whose profile grid ends at the calendar's last
  instant, 253402300799999 milliseconds. A profile spells the last edge of a year grid there and a declaration spells
  it as the day 9999-12-31; they are one edge. An edge that is not a whole day still matches no declared edge.
- `verify` no longer refuses (`FLX-5005`, "the two sides group into different sets") a property grouped by a column
  because a noisy profile lists a level whose noisy counts project to no record and the generated rows hold none of
  it. A level the profile holds no record of is left out on both sides, as a suppressed group is, and the other groups
  are compared. A level the profile holds records of that the rows lack is still refused.
- A column of an events or periods emit drawn `given` a column the entry sets (a column of the version, an image,
  the op) read the level its own draw made and not the cell the row holds, so the two disagreed on most rows. A
  column drawn `given` a column of the version is now drawn after the projection, given the level the version
  holds, so `tier` given `model` follows the `model` each row carries; a plan with such a column says
  `projectedGivens: "afterProjection"` (plan.json states only that key; the generator document the plan's digest
  covers names the held columns as `heldGivens`), and a recorded plan without the key replays the draw it was made
  with. Where the column of the version holds a value no level of the emit's names (a `nullFraction`, a rule, a
  relationship or the history's `end` sets it, or the history draws other levels), the column drawn `given` it is
  drawn from the marginal the declarations imply: its parent's level weights (the emit's, else the history's) taken
  through its table, summed exactly and normalised, with no new declaration and nothing fitted. Where the parent
  declares no level weights it is drawn from its own declared `support`, equal weights, which must name the levels its
  table names (and `maxCardinality` with it). The plan prints one note for each such column saying which, and
  `fallbackGivens` and `fallbackMarginals` in the generator document name the parents and the shares, so the digest
  covers them. The plan refuses, `FLX-3403` naming both columns and the entry, what that cannot serve: a column drawn
  `given` the `op`, `at`, `date`, `type` or period column, a kind's override or an image, one with `allocation: exact`,
  and one drawn `given` a column of the version the history may fill with such a value when neither level weights for
  the parent nor a support naming its table's levels serve (ADR 0027, the amendments of 2026-11-24 and 2026-11-25).
- The run's window now covers the whole range of every date column, the date range the contract declares, and the bins
  the column is drawn from (those that carry weight), so `init` no longer cuts a column at a window that other columns
  imply. A column's bins are cut only at a window you pass with `--window`. A contract range that ends in the year
  9999, like a column whose every value is in that year (an open end of 9999-12-31 on every row), says only that the
  column holds a date and gives the window nothing, nor need a window you pass hold it: a run's periods step past the
  window's end, and a window that ends in that year cannot be planned. A window that a contract range widens beyond
  every span the profile and the bundle give (a loose range such as `between '1900-01-01' and '2100-12-31'`), or that
  comes only from a contract range because neither gives a span, is named under "time window", a gap at
  `/spec/timeBounds` that `--strict` refuses; a date column the profile publishes no order statistic for is drawn
  evenly across the whole window.
- The parameter register counts the numbers under the namespace keys beside `emits` (`facts`, `links`, `counts`,
  `history`, `events`, `periods`, `lifetimes`, `within`, `rates`, `conditions`) and of the copula, and `init` gives
  each one a source. A copula's values cite the rank correlation of their pair, and a binned clique's numbers cite the
  clique marginal. A bundle that declares none of these keys keeps its register and its digests. One that declares
  any of them plans with a new register, plan digest and `runId`; in a bundle `init` wrote before this release, their
  numbers have no register entry, so they count as defaults and the bundle's share of defaults rises until `init`
  writes it again. A register entry names its number by position, so a hand edit that removes such an entry (a
  `rates` entry, say) removes the register entries that point into it too; `plan` refuses an entry that reaches
  nothing (`FLX-3105`).
- `calibrate --fit` on a bundle that declares no held-out query runs, says that no held-out check was made, and exits
  1 with `FLX-3712`, since such a fit is never called calibrated. The JSON report carries the note as `heldOutNote`.
- `init` writes the assumptions request inside the bundle directory, as `requests/assumptions.profile-request.yml`,
  so it is created and removed with the bundle. The loader and `inputDigest` do not read it, and `ship` packs it.
- The ledger records a published end that a window or a range cut relies on (the last edge of a quantile ladder, for
  example) as read, not as unused.
- The rules of a change-events or periodic emit run after the projection has set its cells. A derive that read the
  period column, a column of the version the row carries, a kind's override, or an event's `op`, `at`, `date` or
  image read the drawn value that the row then lost, so `fluxsim verify` failed a run that `plan` and `apply` had
  made (ADR 0027, the amendment of 2026-11-24). **The rows of such an emit change, because they were wrong
  before**; an emit without rules, and every other emit, keeps its bytes. A rule that sets a column the projection
  sets is now `FLX-6203` at plan, and a rule that reads through a relationship whose foreign-key column the
  projection sets (a derive over `relationship.column`, a copy, a conditional link) is `FLX-3403` at plan, since
  it would read the row the relationship drew rather than the row the cell names.
- A snapshot emit whose `fidelity.columns` declares no column validates and plans. Its rows are its history's last
  versions, so it draws no column; `validate` and `plan` refused it with `FLX-5034`, and a key column with no
  statistics with `FLX-3403`. flux-stats' `parse_fidelity_block` takes `allow_no_columns`, which the engine sets for
  an emit a `snapshots` entry names. Every other emit keeps both refusals.
- `init --window` no longer writes a register with two entries for one number (`FLX-3105`, "by the same pointer")
  when the window cuts a date column whose weights rest on one assumption, such as a withheld minimum. The column's
  one entry names both reasons.
- A date or timestamp column whose profile publishes one value is drawn as exactly that value on every row, where it
  was drawn within the day that starts there, so its rows took that day and the next. The register says every row
  takes it. A DATE column whose one value is 9999-12-30 or 9999-12-31 (the end of every open version, say), or a
  TIMESTAMP within two milliseconds of the last instant, cannot be written on every row yet. When a relationship, a
  history or a projection needs its table, `init` refuses before it writes anything (`FLX-3125`), names the table and
  the column, and says to write the open end as NULL, or to make the column a TIMESTAMP; before, it left the table out
  and its own check then refused the whole init ("the bundle written from these inputs does not validate",
  `FLX-3403`), writing no bundle. When nothing needs the table, it is left out, as before, and its statistics are
  listed unused with the reason.
- `init` no longer writes a bundle the plan refuses with `FLX-6204` when an enforced `within` date's parent has a
  lifetime whose start declares no range: no widening of the date's range can meet the plan's check then, so the
  entry is left out and its pair is listed unused, with the reason.
- `init` no longer names the profile's file in the header of each document it writes, so the same contract and
  profile give the same bytes, plan digest and `runId` wherever the profile is saved. Every bundle `init` writes from
  now on differs by that header line, and so by its digests, from one it wrote before for the same inputs; one whose
  unused list names a whole entry (see below) differs by that list too, and its register is format `1-4-0`. A bundle
  already written keeps its own.
- A refused `init` reports its refusal even when a file it wrote cannot be removed while it cleans up, rather than a
  permission error, and a line after it names each file or directory left behind (a directory once, for what lies
  in it). With `--overlay`, the directory `init` made for the bundles is removed with them.
- `init` leaves out a history the plan refuses, and lists its statistics unused, when the bundle holds no
  projection too. It did so only after leaving out a projection first; with none, it reported the history's
  refusal and exited 1.
- `init` refuses a contract's declared date range that would make the run's window longer than 300 years, naming
  the column, its range and the window, before writing anything. Such a range marks no data (an open end spelled
  before the year 9999, or a placeholder such as 0001-01-01); write an open end in the year 9999, which no window
  reads. A shorter range that widens the window is still a note and a gap at `/spec/timeBounds`.
- `init` writes the open end and the chain a contract declares on its validity window's end (FLUID 0.7.7
  `validityParams.openEnd` and `chain`) into the table's history (ADR 0017, amendment of 2026-11-25). A required end
  column no longer keeps the history out when the contract declares its open end, and open versions end on exactly
  that value, `9999-12-31` included; an end column that publishes only that value is written by the history. The
  open end gives the run's window nothing. A declared `chain` sets the entry's chain, and `none` writes no history,
  with the reason. Without an open end, a required end column's reason says to declare one, and `FLX-3125` names
  declaring it first.
- `init` reads a date or timestamp histogram released with noise only where its counts stand clear of the noise,
  above `sqrt(2v(5 + ceil(ln m)))` for Gaussian noise of variance `v` over `m` bins (ADR 0019, the second amendment
  of 2026-11-25). A bin below that floor carries no weight in the draw, and the run's window is the hull of the
  bins above it. When no bin is above it, the column is drawn evenly within the window, inside its range, as a
  noted assumption; when its range and the window do not meet, it is drawn evenly over the whole range, and the
  column's note says so. The declared range, the histogram's whole grid, and the histogram property stay, so `verify`
  still scores the column. Before, noise in a year grid's empty bins drew dates across the calendar and stretched
  the window to 0001-01-01 and 9999-12-31. Only bundles written from profiles released with noise change.
- A run window that the profile's own spans make longer than 300 years is now a `time window` note, naming the
  columns that reach its ends, and a gap at `/spec/timeBounds` that `--strict` refuses. Before, `init` wrote such
  a window without a word.
- `init --window` refuses an END in the year 9999, and `init --history FILE` refuses a file whose `timeBounds` end,
  an entry's `until` or a `start` bin falls there, naming the value and its place. The year 9999 spells an open
  end, which gives the window nothing, as in a declared range; before, the window reached the end of the calendar,
  and a plan with periods failed past it.
- `init` no longer turns a table's date pair into a lifetime or a `within` entry on a column the table's history sets
  (its validity start, its validity end or its activation column). With `--history FILE` it refused with `FLX-6203`
  ("has more than one source"), and a history the profile carries could be dropped, its statistics listed unused. The
  pair is now listed unused, since the table's history sets the column, and the history is written. The same holds
  for a column a history's `events` or `periods` entry sets (an event's date, op, type, image or carried columns, a
  period's column, overrides or carried columns), and for a relationship whose foreign key such an entry sets, which
  `plan` refused with `FLX-3403`: the pair is listed unused, naming the entry.
- `init` no longer gives a parent a start-only lifetime from a relationship date pair that it lists unused: one whose
  child date a key or a rule of the contract sets, or whose `within` entry it refuses (the child's date ends the
  child's own lifetime, say). Dropping the listed pair now leaves the bundle as it is.
- `init` lists a calendar entry, a date pair, an exposure or a history that it reads nothing of as one unused item,
  at the entry's own pointer, and never lists a member the profile reader requires beside one that it reads. Dropping
  exactly the listed statistics now leaves a profile the reader accepts (`FLX-5036` refused one before). A register
  whose unused list names such an entry is format `1-4-0`. An `--allow` that names a member of an entry listed whole
  no longer matches it: name the entry, or a pointer above it. One that names a required member beside one that is
  read (a date pair's `order`, an exposure's counts) matches nothing now, since that member is no longer listed, and
  `--strict` refuses it as stale: drop it.
- A contract `dependency` beside a history `parent` is accepted when it holds by construction: its `to` columns are
  all foreign-key columns of the `parent` relationship and its `from` columns include the history's natural entity
  column. The parent layout gives every version of an entity one parent, so the dependency is true, draws nothing
  and sets nothing, and `verify` scores it at 100 %. It was `FLX-3403` ("a dependency sets its columns, which the
  layout sets"). Any other dependency on a counted relationship is refused as before, and every emit of a bundle
  with such a dependency keeps the bytes the bundle without it has (ADR 0017, the amendment of 2026-11-25).
- A tracked foreign key's levels are keys its parent holds. A tracked column writes its level as the cell and takes
  no parent row, so `--scale` below 1 cut a catalogue's rows and keys and left the levels: `plan --scale 0.25` exited
  0 and `verify` scored the link at about a quarter. Below 1 a drawn parent now keeps the fewest rows whose keys hold
  every level its children track (its key range and `records` bounds move in proportion), `plan` prints a note naming
  the parent, the rows and the scale, and `plan.json` says `scaleFloors: "trackedLevels"`. A recorded plan with the
  key replays floored; one without it replays with neither the check nor the floor, byte for byte as it was made, and
  any other value is `FLX-2102`. A level that is no key of the parent at any row count (off its range, before its
  first key), a parent that is not a drawn whole-number key over a declared range and a plan at scale 1 are
  `FLX-3403`, naming the expose, the column, one such level and the keys the parent holds in that plan. A foreign key
  that is not tracked takes the nearest key the parent holds and is not refused. Every bundle whose levels are all
  keys, at any scale, keeps its bytes, and so does every other bundle. A floor always keeps more rows than the scale
  gives the parent (the note and `scaleFloors` appear only then), and `ship`'s EVIDENCE note counts a conditioned
  floored parent's groups at the rows the run holds.
- A DATE or TIMESTAMP column is drawn inside the range its contract declares (`validationRules: [{type: range,
  constraint: "between '2001-01-01' and '2005-12-31'"}]`), and `verify` checks the range. Before, a column whose bins
  ran past its range wrote rows outside it and `verify` said `rows: ok`. On kernel 0.2.0 the
  column's declared statistics are cut at the range before the draw: a `range` is intersected, a bin is cut at the
  range's ends and keeps weight in proportion to the width it keeps, and a bin outside is dropped. `plan` prints one
  note for each cut column. A range that holds none of the column's dates is refused (`FLX-3403`), as is a cut of the
  bins of a column another column is drawn given. A column whose statistics lie inside its range keeps its bytes, and
  so does a run on kernel 0.1.0; a column the cut changes has a new `generatorDigest`, plan digest and `runId`. `verify`
  counts the rows of a DATE, TIMESTAMP, INT or DECIMAL column outside the range its contract declares and fails with a
  `ranges:` line naming the expose, the column, the rows and the range (and `rangeConformance` in `--json`). A run with
  no declared range, or none outside it, prints exactly what it printed before (ADR 0024, the amendment of
  2026-11-25). A strict end (`>`, `<`) is kept strict, one unit inward: `>= '2001-01-01' and < '2006-01-01'` draws
  and accepts up to 2005-12-31, and `verify` names each end with its own `>`, `>=`, `<` or `<=`. A strict range that holds no
  day is refused at `plan` (`FLX-3403`). A range with one end (`>= '2024-01-01'`), and one whose high
  end is in the year 9999 (the open-end spelling), is cut and verified at the end it declares. A range whose ends meet (`between 'A' and 'A'`) holds that one day, or one instant, and is cut and verified like any other; an empty range (the low end beyond the high end, or equal ends with one strict) is refused at `plan` (`FLX-3403`) naming the column and both ends, whatever sets the column, while a recorded plan without `dateRanges` still replays as it was written. A TIMESTAMP low end between two milliseconds rounds up to the next whole millisecond, so the cut and `verify` never accept an instant below it; a high end between two milliseconds is the millisecond at or below it, whatever its operator, so `< '10:00:00.0005'` holds 10:00:00.000. A low end past the last instant (`>= '9999-12-31T23:59:59.9995Z'`, a strict `> '9999-12-31'` on a DATE) holds no value and is refused at `plan` (`FLX-3403`) like an empty range. `init` reads a range whose ends meet as one unit for its window (one day for a DATE, one millisecond for a TIMESTAMP) instead of refusing the contract, and starts its window at a low end between two milliseconds where `plan`'s range starts. `verify` says which declared ranges it did not check: a key column the scale widens (`ranges: depot.depot_id: not checked at --scale 2: ...`), and, once, the whole run's when its artifacts do not reproduce or the bundle is not the run's (`ranges: not checked: <why>`); neither fails the run, and `--json` lists them under `rangesNotChecked` only when there is one. A run planned before the cut (a plan without `dateRanges`) or on kernel 0.1.0 whose rows lie outside a declared range now fails `verify` where it passed before. An INT or DECIMAL column whose contract name is not in NFC keeps its range. A plan that cut a column says so with `dateRanges: "cut"` in `plan.json`; a recorded plan without the
  key (every plan written before this change) replays with no cut, so its rows and `replay --assert-digest` keep what
  they were, and a plan that cut nothing keeps its bytes and its run id. A column another construct sets (a history's validity start and end, the cells
  an events or periods entry sets, a snapshot's columns, a key, a column a rule, `lifetimes`, `within` or `rates` sets)
  is not cut and is never `FLX-3403`: `plan` prints one note naming what sets it, and `verify` still counts its rows
  outside the range.
  At `--scale` above 1 `verify` does not count the contract's range of a key column the scale widens, and `plan` prints
  one note naming the column, its range and the scale; a column the scale does not widen stays checked.
- `init` no longer refuses its own bundle (`FLX-3105`) when it leaves out a table made only of foreign keys, which
  gives its fidelity block nothing to declare: the `counts` entries into that table are taken back, and the
  statistics of those relationships are listed unused with the reason. The table is not written, and `init` says so.
- `init` no longer places a counted child by a parent column that is itself drawn given a column of a linked row,
  which `plan` refuses (`FLX-3403`): that grouping is listed unused with the reason, and the next usable column, or
  none, places the child.
- `init` no longer writes a property over a column that declares neither the range nor the levels it compares over,
  which `verify` refuses (`FLX-5034`): a grouped histogram or a rank correlation over a number column drawn evenly
  over its contract's range, or a histogram grouped by a boolean column. The column is drawn as before, and its notes
  say which property is left out.

- A history's `openEnd` could be a value a closed version ends on, and `verify` read NULL and the value alike as
  open, so an end column that mixed the two, or a closed version that held the value, passed. `plan` now refuses
  (`FLX-3403`) an `openEnd` before `until` and, under `nextStart`, one inside `timeBounds`; a value in the year 9999
  or later is after every window. `verify` adds `history:open_end`: with an `openEnd`, no end is NULL and only an
  entity's last version carries the value; without one, the line is present only when some end is in the year 9999
  or later, and such an end fails it (ADR 0017, the amendment of 2026-11-25). No generated row moves. A plan
  recorded before this change whose `openEnd` is before `until` is refused when `apply --run-id` or `replay` runs
  it, since its rows could hold a closed version that reads as open; plan it again with an `openEnd` after `until`.
- A history's `until` in the year 9999 is now refused at `plan` (`FLX-3403`): a day in that year is the open-end
  spelling, which a contract's range reads as an open end, and a periodic step past it leaves the calendar. The
  message says to set `until` to the last instant a version may start and to write the open end with `openEnd`.
- A periodic emit over a long window made `plan` generate every row before any bound applied: five thousand years
  of months for a thousand entities took gigabytes. `plan` now estimates each periods entry's rows from its versions
  before it lists a period (at most two periods more than a version's span holds, times the most rows a pair takes)
  and refuses (`FLX-3403`) an estimate above the budget, 50,000,000 rows a periodic emit by default, naming the emit,
  the grain, the window, the estimate and the budget. A count class's high level is taken for every pair however
  rare it is, and the refusal then names that level. `--max-rows N` on `plan`, `run` or an `apply` that takes a
  fresh plan sets another budget, up to 10,000,000,000, which `plan.json` records as `maxRows`. The estimate runs
  only while a plan is made: `apply --run-id` and `replay` run a recorded plan, which states its rows, with no
  estimate. A plan with the default budget keeps its bytes (ADR 0027, the amendment of 2026-11-25).
- A contract's date range on a history's validity column, or on a column that copies a version's start or end (an
  events entry's `at`, and its `date` without a `lag`), was only noted: the history wrote versions outside it and
  `verify` failed the run. The range is now a bound every entity of the history shares, as a parent's lifetime is:
  every start and closed end lies inside it, an open last version stays open, and rows no entity has room for are a
  recorded shortfall. A range on a periods entry's period column keeps the periods whose first day lies in it.
  Only a range that does not meet the window is refused (`FLX-3403`). Such a plan records `rangeSetters: "held"`;
  a recorded plan without it replays as it was made (ADR 0024, the amendment of 2026-11-25).
- In a history kept to its parent's lifetime (`parent.lifetime: true`), the periodic rows of an entity that ends
  with its parent stay inside the parent's lifetime. Under `finalVersion` that entity's ending version is open, and a
  periods projection held it up to the window's end, long after the parent had ended; its periods now stop at the
  parent's last day (ADR 0017, the amendment of 2026-11-26), even where a range on the validity columns ends before
  it, since the range closes no version. Only a bundle that declares the key changes bytes, and no released version
  has it; every other bundle and every recorded plan keeps its bytes.
- As intended, an entity of such a history ends when its parent's lifetime ends inside the horizon, even when the
  declared end `share` is 0: under `finalVersion` its final version carries the end value, and an entity with one
  version carries it from its first day, so the share a run reaches can be above the declared one.
- An events entry with a `when` no longer holds its history to the range on the columns it copies. The entry
  records only the versions its condition holds for, yet the range on its `date` or `at` was read as a bound on
  every version, so every entity's first start was moved to the range's low end, and in a history kept to its
  parent's lifetime the entities of a parent that closed before that day had no room and `plan` refused the bundle
  (`FLX-3403`). The range on such a column is noted again, and `verify` counts the events outside it. When a range
  on the validity columns does leave a parent's entities no room, the refusal now names the range and says to
  widen it (ADR 0024, the amendment of 2026-11-26).
- `init` left out the history's parent when a contract dependency sets the parent's key from the natural entity,
  although the plan accepts that dependency beside a parent. With no parent, the expose keyed by the natural entity
  was no snapshot of the history: it was drawn apart, with keys of its own, and many of its rows had no version.
  `init` now writes the parent for such a dependency; a dependency from other columns, or to another column too,
  still leaves it out (ADR 0017, the second amendment of 2026-11-26).
- A periods entry `init` wrote had no `from` or `through`, so its periods ran over every month of every version,
  years before the months the data holds. When the period column publishes its histogram, `init` now bounds the
  entry by it: `from` opens the period that holds the first edge and `through` is the last bin's start, both held
  to the window and the history's `until`. A withheld histogram, or none, writes the entry as before (ADR 0027,
  the amendment of 2026-11-26).
- `init` wrote a lifetime over a snapshot's two dates although the history sets both, so `verify` failed the
  lifetime on the entities whose history ended otherwise. A date pair of a snapshot whose columns both come from
  the history is now unused, for the reason "the history sets both dates"; a pair one of whose dates a rule sets
  keeps its lifetime (ADR 0024, the second amendment of 2026-11-26).
- When the plan kept asking for the same wider date ranges after `init` had written them, `init` ran every pass
  and stopped with no code and no column named. It now stops at the first pass that asks for nothing new and
  refuses with `FLX-6204`, naming each column and the span the plan asks for.

### Known issues

Both are fixed in 0.12.1. Both affect bundles that `fluxsim init` writes from a private profile release.

- **Unbounded invoice months.** When a release publishes a relationship-date statistic as a single wide bin, `init` writes it as a `within` offset that can override the period column's own published range. The column's values can then fall outside the contract's declared range. Declaring the column's range, or reviewing the `within` that `init` writes, avoids it.
- **No projections from one sparse column.** When a release withholds the level histogram of a sparse categorical column, `init` can drop every projection it would otherwise write, rather than only the one that fails. The snapshot table's keys then no longer all match the history's versions.

## 0.11.1 - 2026-11-24

Fixes for the findings of the 0.11.0 inspection. No digest moves, except for a bundle that hit the copula overflow
described first under Fixed, whose outputs were wrong before.

### Fixed

- A copula column whose bin holds more than 2^62 grid values (a `DECIMAL(38,10)` bin from 0 to 6e8, for example) no
  longer wraps in the column path's bisection. The sum `lo + hi` overflowed int64, so values fell below the declared
  range and the column path stopped matching the row path, which made the run digest depend on the path. **The outputs
  of a bundle that hit this change, because they were wrong before**; every other bundle keeps its bytes.
- A copula column with a bin of 2^63 grid values or more no longer fails `validate`, `plan` and `run` with a raw
  `OverflowError`. Such a column is located in Python integers, as the row path always did.
- The grid cache of a copula column no longer grows without bound (about 20 entries per row for a wide column, about
  30 GB at 10 million rows). It is a least-recently-used cache of fixed size over a pure function, so no value moves.
- `verify` and `run --verify` exit 1 when a children-per-parent row of a relationship whose `counts` entry has `given`
  is outside the entry's tolerance, in the whole or in one class of the `given` column, which is what the assertion for
  the row (`success: false`) already said. The text names the failing group by its ordinal. `ship` withholds the emit
  for the same row. The row of any other relationship informs and fails nothing, as before.
- A `BrokenPipeError` from a sink socket, an upload or a plugin is an error with its message on stderr, not a silent
  exit 141. Only a stdout that fails to flush is treated as a closed stdout.
- A refusal is written to stderr when stdout has already gone, so `fluxsim validate DIR --json 2>err | true` leaves
  `FLX-3108` in `err`.
- A relationship's `structural` member counts as structure for the privacy grade only from profile format `1-4-0`. A
  profile of an earlier format with `statistics: []` and `structural: ["childless"]` grades P1 again, as it did in
  0.10.0.
- A scorecard whose only `1-5-0` row is a censored or a refused `rankCorrelation` row names `1-5-0` and validates
  against its schema. It named `1-4-0` and failed that schema, because the format was decided by whether a rank had
  been measured and not by the row's kind.
- The groups of a children-per-parent row grouped by `groupByBins` are numbered in the order of the bins, as
  SCORECARD-SPEC.md states and every property row does, and no longer in the text order of the profile's keys (`0`,
  `200`, `50`). **The group order of such a scorecard changes** to the order the specification states, and with it
  each group's `ordinal` and the `outside` list; a grouping by a column keeps its order.
- `init` no longer widens a clique column's range beyond the contract's. Bin edges that reach past a bound the contract
  declares are refused with `FLX-3402`, naming the edge and the bound, where they used to become the column's range and
  let a run emit values the contract forbids. A date or timestamp column is held to a numeric range rule in the units
  its edges are written in.
- T-SQL `DATEDIFF(week, a, b)`, `DATEDIFF(wk, ...)` and `DATEDIFF_BIG(week, ...)` count the Sunday-start week
  boundaries crossed, as T-SQL does, where they ran as DuckDB's `DATE_DIFF('WEEK', ...)`, which counts whole seven day
  spans (Saturday to the next day is 1, not 0). Snowflake's Monday rule is unchanged.
- `accuracy register` with a malformed `run_digest` is a `FLX-7005` refusal that names the key, where it was a bare
  `ValueError`.
- A Ctrl-C in the first half second of `fluxsim run --jobs N` no longer prints a `KeyboardInterrupt` traceback from
  the early forkserver.

### Changed

- The failure line of a `rankCorrelation` property names the run's value, the profile's value, their distance, the
  margin and the reach, and the line of a property grouped by `groupByBins` names that column, the margin and the
  failing groups by ordinal. Both used to say only `outside the declared margin`.
- `fluxsim explain FLX-5036` and its page cover the refusals of format `1-4-0`: followed relationships that are not a
  tree (two into one table, an unreached parent, a cycle), estimated cliques and the clique work limit. A clique that
  carries `measurements` or `published: estimated` gets the same message as one that carries an `estimate`.
- `fluxsim forecast score --help` gives the `FLX-7013` horizon rule next to the `FLX-7001` registration rule for
  `--observed-at`.
- `fluxsim init` says, in one short line for each pair, that a noisy rank correlation released outside -1 to 1 was held
  at the end of the range, and its note on the copula is four short sentences.
- `fluxsim run --help` describes the `childrenPerParent` row and the `rankCorrelation` and `groupByBins` property
  kinds.
- The integrity line of `verify` words the `nulls` check as `non-null`, which is what its share counts. The `checks`
  keys of the JSON and every digest are unchanged.

## 0.11.0 - 2026-11-24

This release makes generation, rendering and `verify` faster, bit for bit, and fixes the known issues the 0.10.0
changelog listed: the same plan, the same run digest and the same bytes in every emitted file, at every `--jobs`, at
`--scale` below 1, under `apply --shard` and for kernel 0.1.0 replays.

It also lets number columns be drawn together through a Gaussian copula of published rank correlations and given each
other through cliques over number bins, lets a relationship's children per parent depend on a parent column, and lets
a profile's unit of privacy follow its child rows. It moves three formats, each additively, so a document of the
earlier format reads as before and a run that uses nothing new keeps its format and its digests: profile `1-4-0`
(flux-stats), profile request `1-2-0` and scorecard `1-5-0`. The parameter register stays at `1-3-0`. The kernel does
not change: the new seed path is read only by a bundle that declares a copula (KERNEL-SPEC-2 section 12). flux-stats
0.11.0 is released with it, and the engine requires the line `>=0.11,<0.12`.

### Added

- A Gaussian copula draws number and timestamp columns together (ADR 0035). `fidelity.copula` in an emit's fidelity
  block names 2 to 64 columns drawn from `bins` and `binWeights` and a rank correlation for each pair, Kendall's tau or
  Spearman's rho. The plan makes the latent matrix valid in pinned decimal arithmetic, shrinking every correlation
  towards zero when it has to, and states `copula: { alpha, factor }` in the emit's plan entry; the draw is binary64
  on the new seed path `("sim", sim_id, "gen", exposeId, "copula", row)`, so a bundle without a copula keeps every
  byte. Kernel `0.1.0` refuses the key with `FLX-3105`. The column keeps its histogram, and the place inside a bin
  comes from the copula's own residual. `EVIDENCE.md` names the copula and says when the matrix was shrunk.
- A profile of format `1-4-0` may publish `kendallTau/1` and `spearmanRho/1` in a `columnPairs` entry, exact or, with
  a public `rowFloor`, with noise charged `4 / (f + 1)` and `9 / (f + 1)` in L1 and L2. Unlike `correlation/1`, a rank
  correlation does not depend on the margins of its columns, reads the same for a date in days or milliseconds, and
  can be noisy, so a profile that holds one can still be graded P3.
- A `rankCorrelation` property scores a run's rank correlation against a profile, in the `joint` dimension, with a
  tolerance of 0.05 by default that is widened by the noise of the reference and by the size of the run
  (SCORECARD-SPEC.md section 9b). A committed slice and a sampled `verify` name it and compare nothing. A scorecard
  that holds one names format `1-5-0`.
- `cliqueMarginal/2`, a clique over one to 32 columns that may be categories, numbers or timestamps, the last two by
  their bins, and the one-way and two-way marginals the reader forms from it. A table may state `cliqueSelection`, how
  its cliques were chosen (`aim`, `mst`, `fixed` or `other`), by what tool, and the shares spent choosing them and
  releasing their levels or edges, which now enter the account. A document holds at most 1,024 cliques and 10,000,000
  cells over a table. Cliques estimated from measurements are not read: `estimate`, `measurements` and
  `published: estimated` are refused with `FLX-5036`.
- `groupByBins` groups a column statistic, or a property, by the bins of another number or timestamp column, which is
  how a profile publishes a two-way table of two number columns. A scorecard row that holds it names format `1-5-0`.
- A column may be drawn given the bin of another number column: `given` names a column drawn from `bins` with no
  `nullFraction`, and `levelWeightsGiven` or `binWeightsGiven` are keyed by the text of each lower edge. No seed path is
  added. A `conditions` group that fixes a category drawn given a bin changes the weights of the bins to their
  posterior.
- A profile may state a unit of privacy that follows its child rows: `privacyUnit.follows` lists relationships, each
  with a fixed public cap `maxChildren`, and they must form a tree rooted at the expose, so that the stated reach never
  understates what one unit changes (ADR 0037). A noisy statistic of a followed table is charged its reach times the
  sensitivity of one row. A relationship's statistics may be grouped by a parent column and its histogram may carry
  noise, and a statistic grouped by a link may too, where the profile states what one unit changes. Any labelled
  column of a table the unit does not reach counts as P1 for the minimum grade, and `EVIDENCE.md` names the tables the
  unit treats as fixed.
- Profile request format `1-2-0` asks for rank correlations (`rankCorrelations`) and the columns a profiler may join
  into cliques (`cliqueColumns`) in a table, and for a relationship's statistics grouped by parent columns
  (`groupBy`) and child columns grouped by a parent column (`linked`).
- A relationship's number of children per parent may depend on a column of the parent. A `counts` entry gains `given`,
  a category column with declared levels or a column drawn from bins, and `childrenGiven`, a list of weights for each
  of its classes over the classes of `children`; a class with no list takes `children`'s weights, and the emit's plan
  entry states which did under `countsGiven`. The layout splits the eligible parents by class and lays each out by the
  largest remainder (KERNEL-SPEC-2 section 8.1). No seed path is added, kernel `0.1.0` refuses the keys with `FLX-3105`,
  and an entry with neither key lays out as before.
- A children-per-parent row of the scorecard is scored class by class when the relationship's entry has `given` and the
  profile holds a histogram of children per parent grouped by that column, each group widened by the noise of its own
  reference (SCORECARD-SPEC.md section 3). A scorecard that holds one names format `1-5-0`.
- `fluxsim init` reads a profile's rank correlations into one `fidelity.copula` for each table, over the number and
  timestamp columns it draws from bins (Kendall's tau when any pair publishes it, otherwise Spearman's rho), and leaves
  to the cliques a column that ties often. It draws the number and timestamp columns of a `cliqueMarginal/2` clique over
  the clique's bins. It writes a relationship's grouped histogram of children per parent as the `given` of its `counts`
  entry, and reads a relationship's noisy histogram as its point estimate. Its profile request asks for what these
  need (PROFILE-REQUEST-SPEC.md section 7), and a request that asks for none keeps its bytes.
- Two how-to pages, [Draw number columns together](docs/how-to/draw-number-columns-together.md) and
  [Draw a column given the bin of another](docs/how-to/draw-a-column-given-the-bin-of-another.md), and a note for the
  authors of a profiler, `docs/spec/clique-selection-for-profilers.md`, which requires float-safe noise samplers.
  ADRs 0035, 0036 and 0037 are accepted.
- `tools/perfbench/perfbench.py` runs the `fluxsim` command line on representative bundles at any `--jobs` and records wall and CPU seconds, peak memory, rows per second and the serial phases. It fingerprints every run (the plan and run digests and the sha256 of every emitted file); `--against` replays a saved baseline and exits 2 on any difference, and `--tree` and `--tree-b` alternate two source trees run by run.

### Changed

- Generation, rendering, `verify` and the worker pool are faster, and every run is byte for byte what it was. Measured on an Apple M4 Max with 16 CPUs, best of 2, in wall seconds on 0.10.0 and on this release: counts (145,800 rows) 2.36 and 1.73 on one job, 1.28 and 0.88 on 16; links (536,500 rows) 5.17 and 3.64, 1.53 and 1.09; temporal (181,000 rows) 1.97 and 1.27, 7.03 and 0.66; history (54,954 rows) 2.63 and 1.40, 2.40 and 1.04; a large world (416,000 rows) 4.65 and 3.12, 1.28 and 0.85.
- `verify` parses its bundle once instead of three times and uses a pool only when the rows outside the largest emit reach 400,000, decided from the receipt so no verdict moves. At scale 1, on one and four jobs, `verify` takes 0.70 and 1.03 seconds before and 0.54 and 0.52 after on the counts world, 0.75 and 1.16 against 0.54 and 0.54 on links, and 0.86 and 1.21 against 0.59 and 0.58 on history, so more jobs no longer make a small `verify` slower.
- Timestamp and string columns render per distinct value, foreign and key-part values are looked up a column at a time, contiguous random draws come from numpy's own Philox generator (every process checks it against the engine's implementation and falls back on any difference), and the clock spells four-digit years without `strftime`. That last call cost 130 to 280 microseconds in a forked worker on macOS, which made a temporal run slower with more jobs.
- `fluxsim` starts the worker pool's server as soon as `--jobs` asks for more than one process, so its preload overlaps the parent's own work, and the preload imports 422 modules where it imported 609.
- `flux_engine.stages` and `flux_engine.concordance` export their names lazily, so the error catalog holds only the codes of the modules a process has imported until `flux_engine.core.errors.ensure_core_codes_loaded()` runs, as the command line already does for `fluxsim explain`. A library caller that wants the whole catalog calls it first.
- The privacy grade counts the parts of a profile's account from the profile reader's own list, once each, so a
  statistic the grade did not know about can no longer be missing from the spent figure, and a profile whose only noisy
  statistics are rank correlations or relationship histograms is graded on them. A `columnPairs` entry is noisy when
  every statistic in it carries `noise`. The grade fails closed on a key it does not know at the top of a profile or in
  its `privacy` block.
- For a profile that names `1-4-0`, the declaration `publicStructure` covers more: the bins of every `groupByBins`, the
  group keys of grouped noisy statistics, the `sampleSize` bands, every `rowFloor` and every `maxChildren`. A profile of
  an earlier format keeps the declaration it had.
- flux-stats: `read_noise` takes the L1 and the squared L2 sensitivity as required keywords, so a statistic whose
  sensitivity is not one cannot be charged as a count table by a caller that forgot them.
- KERNEL-SPEC-2 sections 8.1 and 8.3 say that a plan using a counted layout or an exact allocation replays only on engine 0.10.0 and later, and why the kernel version did not move.

### Security

- The release workflow builds and smoke-tests the distributions in a read-only job that installs only from hash-checked files (the build toolchain and an export of `uv.lock`); the job that attests and publishes holds the write and OIDC permissions, installs nothing, and checks the distributions, the SBOM and the release body against the digests the build job recorded.
- A plan that records, for a run whose Simulation pins a profile, a grade such a run cannot have (`P0`, `P4`, anything but `P1`, `P3` and `P5`) is read as `P1`, so a hand-edited `plan.json` can no longer claim a stronger grade for a pinned run.
- A profile that declares `publicStructure` grades P1, not P3, when a noisy statistic is grouped by a number or timestamp column or through a link, or carries a `sampleSize` band whose `min` equals its `max`; EVIDENCE.md gives a fixed reason.
- `fluxsim verify` and `fluxsim ship` compare the receipt's simulation id and emit ids with the run's plan and refuse a run directory where they differ (`FLX-2122`), so a hand-edited receipt can no longer name a simulation or an emit the plan does not.
- `fluxsim verify` and `fluxsim ship` refuse a committed run directory that holds a file the run did not write, such as an extra `emits/<id>.ndjson` (`FLX-2123`), because `ship` packs the directory whole; a `.DS_Store` that a file manager leaves is neither refused nor packed.
- A calibrated register entry records the digest of the profile it was fitted to (`calibration.targets`), and the register note in EVIDENCE.md now says when that digest is not the pinned profile's.
- `verify` and `ship` accept a share stream or share record only when it is the share of the whole stream the receipt binds and matches the plan, and refuse a `seed-paths.ndjson` that does not digest to the plan's `seedTreeDigest` (`FLX-2108`); `sink-receipts.json` and `calibration-provenance.json` are carried as the run directory holds them.

### Fixed

- `fluxsim forecast make` checks every forecast against the store before it registers any, so a conflict (`FLX-7007`) or a malformed record on one item leaves nothing registered, as its message says; a write that fails part way names what was registered.
- `fluxsim accuracy register` and `forecast make` refuse an interval whose low is above its high (`FLX-7012`), `forecast score` refuses a stored record that holds one, and it refuses an `--observed-at` earlier than the sealed horizon end (`FLX-7013`).
- `calibrate --fit` leaves no `.patch.json` behind when a held-out profile is refused after the fit.
- The calibration search evaluates its start point as well as its budget and keeps it unless a candidate is strictly better; a fit that moves no value writes no bundle and ends in `FLX-3712`.
- `validate` refuses, as `plan` does and naming the expose, column or option at fault, a generator plugin's expose that an aggregate or a counts `parentWhen` reads, a plugin column declaring `allocation: exact`, and a plugin `options` integer above 2^53.
- `validate` refuses an `allocation: exact` on a key, a `nullFraction` on a required column and a table that declares no rows, with the codes `plan` gives.
- `verify` accepts a correct run whose string link sentinel is written in a form other than NFC: the sentinel is compared in NFC, like the cells the writer emits.
- The Population section of EVIDENCE.md keeps the letters and numbers of any script in a label, replaces characters that render as nothing, and ends a label that needed a replacement or a cut in a short stable hash of its text, so two different labels never print the same and none prints blank.
- `plan` and `run` say on stderr, and `plan --json` lists under `period_end_notes`, when a period end declares a `nullFraction` under a parent that can close: the end is cut at a closed parent's end, so the generated NULL share can be lower than declared. No digest moves.
- A T-SQL integer given to `YEAR`, `MONTH`, `DAY` or `DATEPART` in a consumer query is read as days after 1900-01-01, as T-SQL reads it, and a number that no dialect reads as a date is refused when the query is compiled (`FLX-3622`).
- T-SQL `DATEDIFF` with `GETDATE()`, BigQuery `DATE_TRUNC(x, WEEK)` and Snowflake `LEN` are accepted in consumer queries with the value their dialect gives; `GETDATE()` reads the registry's `asOf`, like `NOW()`.
- Weekday and week parts of consumer queries in T-SQL, BigQuery, Snowflake and MySQL are mapped to the value they have in that dialect under its default settings, and a part with no exact mapping is refused, naming the dialect and the part.
- `fluxsim plan` on a bundle whose plugin run is already committed asks the plugin for no rows and writes nothing, and says the run keeps its stored plugin output.
- `fluxsim apply --run-id` on a committed run whose bundle changed after the run was made names the run and says so in its `FLX-2101` refusal.
- Two deliveries through one `uri-env` variable name no longer share a key in `sink-receipts.json` when the variable holds a URL: the receipt carries a `targetId`, a short digest of the URL without its user information, query or fragment, and a value that is not such a URL gets none, so no digest of a password is written.
- The Azure Data Lake Storage Gen2 form `abfs://CONTAINER@ACCOUNT.dfs.core.windows.net/PREFIX` is accepted as an object store target.
- Object store uploads by the `parquet` and `arrow-ipc` sinks take `request-timeout`, `connect-timeout`, `max-retries` and `retry-timeout` as `--sink-opt` keys, `FLX-3505` says how to shorten the wait for an endpoint that never answers, and a failed upload deletes, best effort, the data objects it had written and names any that remain, unless the manifest of the stream is in place or its state cannot be checked.
- When a sink delivery fails partway, the error names the stream that failed and says how many streams were delivered.
- Under `--json`, every `story` refusal carries its code in `artifacts.code`, as the refusals of the other commands do.
- Refusals read "1 child" and "1 bin" in the singular, `FLX-3403` names key and bridge columns as plain text, a links `when` error names its `links[...].when` key, `fluxsim verify --help` names the `counts:` rule lines and the `childrenPerParent` row, and SEAM-FIDELITY-SPEC lists every namespace key the engine reads.
- Under a `parentWhen`, the `FLX-3403` note below `--scale 1` is decided from the eligible parents, and is given only when scale 1 would not fall short the same way.
- A generator plugin whose import or factory raises ends in a coded refusal, `FLX-3124`, that names the expose, the plugin, the phase and the error, and a missing module is named, with whether it is the own module of the plugin; an entry point that cannot be imported moves from `FLX-3118` to `FLX-3124`.
- A T-SQL date part that the query parser reads differently from T-SQL (`w` and `y` in every date function, `m` in `DATETRUNC`, `dy` in `DATENAME`) is refused with `FLX-3622` however it is quoted or commented, and a day count too long for any date is refused rather than raised.
- `validate` refuses a profile overlay that names a table or column the pinned contract does not have, with the `FLX-3105` that `plan` gives; a name the contract has but the profile lacks is still refused by `plan`.
- `fluxsim` no longer ends in a `BrokenPipeError` traceback and exit 1 when the reader of its output closes the pipe early (`fluxsim plan ... | head -1`): it stops writing and exits quietly, with the status of the command when its work was done and with 141 when the pipe broke while it was still working.
- The text a generator plugin supplies to a refusal is scrubbed before it is quoted: what an import or a factory raised (`FLX-3124`), the name of a module it lacks and what it stated (`FLX-3120`). A URL is written as its label, and the value of a credential-named environment variable and the secret of a `password=` or `token=` pair or of `user:PW@host` become `***`, in the whole message before its first line is picked and cut, so a secret across the cut leaves no piece of itself.
- A bad value of an object store tuning option (`request-timeout`, `connect-timeout`, `max-retries`, `retry-timeout`) is no longer printed back: the message names the option and the range it allows.

### Known issues

These are logged for the next release.

- On a world of 536,500 rows, 16 jobs are about 3.5 times faster than one, and on a world of 2.68 million rows 16 jobs are no faster than 12: the serial start-up, load, simulate and digest phases (about 0.6 seconds) and the generation phase itself stop scaling past 8 to 12 workers.
- `fluxsim run` at 16 jobs spends about 0.4 seconds more than `fluxsim plan` on the same world.
- `MOST_TABLE_WORK` (40 million) refuses a legitimate clique of about 1 million cells over about 20 columns.
- `fluxsim init`'s parameter register leaves out the rank-correlation and `cliqueMarginal/2` identifiers, so a number drawn from a binned clique carries no register entry.
- `verify` scores rows grouped by bins one row at a time, which is slow on very large runs.
- `fluxsim apply --run-id` does not apply the P1 floor of a fixed table again. `plan` refuses such a run, and `ship` grades it again.
- `story --depth` keeps looping after the frontier is empty, so a very large depth costs time in proportion to it.
- A shaped counted layout costs about 390 MB per million parents, as measured on 0.10.0, and, like a windowed table, is rebuilt in every `--jobs` worker.
- `lifetimes` and `within` cost about 2 ms per child row at plan time, as measured on 0.10.0.
- Two `uri-env` deliveries through one variable name still share one key in `sink-receipts.json` when the variable holds something that is not a URL showing more than its scheme, such as a connection string with its password inline, because no digest of a password is written.
- `validate` still says valid for a bundle whose profile lacks a table or column the contract has, which `plan` refuses.
- A period end's `nullFraction` is met only under open parents, so the share generated can be lower than declared. `plan` and `run` now say so, and generation is unchanged because changing it would move the digests of bundles written for 0.10.0.
- A counted plan or an exact allocation replays only on engine 0.10 and later, though kernel 0.2.0 is unchanged. An engine already released cannot be changed, and KERNEL-SPEC-2 now says so.
- The parameter register does not count the numbers of namespace keys outside `emits`, such as `counts`, `history`, `lifetimes` and `conditions`, as its specification says.
- Generator plugins are unsandboxed user code, and `--allow-generator` is the only gate.
- The `adbc` sink and Iceberg catalogues take their settings from the user's own configuration, and the rule against metadata endpoints does not cover them. The page on running offline says where to set it.
- `init` leaves out an exposure when customers still open at the end of the profile's window are not drawn as open, so the bundle holds fewer exposures than the profile publishes.
- The trial run `init` makes does not allow for its own sample size, so a large bundle can lose a `rates` entry that the full run would pass.
- Planning a bundle whose time bounds pass the year 9999 raises a plain `ValueError` rather than an `FLX` code.
- A fidelity property that `init` leaves out is reported in its output and in `--json`, not in the register's `unused` list.

## 0.10.0 - 2026-11-23

This release lets a Simulation link tables, copy a column from a linked row and publish a catalogue whole; lay a
relationship's child rows out by exact counts per parent and allot a column's classes exactly; give dates a lifetime,
seasonal rates and a calendar; give an entity a history that projects into other tables; declare the SQL its consumers
run, check it and calibrate to it; make and score forecasts of the next state; overlay a profile with a named scenario;
and generate through a plugin, publish to object stores, Iceberg and Delta Lake, and tell one entity's story from a run.
It also ships eight agent skills with a plugin that installs them. flux-stats 0.10.0 is released with it, and the engine
requires the line `>=0.10,<0.11`.

It moves four formats, each additively, so a document of the earlier format reads as before and a run that uses nothing
new keeps its format: profile `1-3-0` (flux-stats), profile request `1-1-0`, scorecard `1-4-0` and parameter register
`1-3-0`.

### Added

- The repository holds eight agent skills that drive the `fluxsim` command line (ADR 0033), in `skills/`, and a plugin
  that installs them, `flux-engine`, from the marketplace at `.claude-plugin/marketplace.json`. `flux-docs-lookup`
  answers from the engine's offline help first, then the docs folder of a clone, then the docs of the installed
  release. `flux-run-and-verify` runs `plan`, `apply` and `verify` or `run`, and explains the run summary, the
  scorecard and every refusal with its remedy from `fluxsim explain`. `flux-author-bundle` writes a bundle with
  `fluxsim init` and adds module declarations. `flux-privacy-and-profiling` chooses the grade each column's
  sensitivity needs and writes the profile request. `flux-scale-and-ship` covers `--scale`, `--shard`, `--jobs`, the
  sinks, `ship` and the evidence pack. `flux-relational-modeling` covers links, copies, sentinels, bridges, a
  catalogue and an exact number of children per parent. `flux-consumer-queries` registers, checks and calibrates to
  the SQL consumers run. `flux-forecasts` makes forecasts of the next state and scores them. The skills pre-approve
  nothing, so an agent asks before every command it runs. The plugin's version is the engine's, and its documentation
  links name the tag of that version.
- `make skills-check` (`scripts/check_skills.py`) keeps the skills in step with the engine. It holds every `fluxsim`
  command and option a skill names to the engine's own parser, every FLX code to the catalogue, every link to the docs
  and every declaration to the schemas, and it refuses what a skill must never tell an agent to do. It runs in
  `make check`, `make ci-local` and CI, and the release guard requires all eight skills of ADR 0033 at a tag.
- Python 3.14 is supported, for the engine and flux-stats: CI runs the fast suite, the pinned digests and the coverage measurement on it, and `tests/cli/help-snapshots/py3.14` holds its help text.
- Three checks keep the promise that FLUX needs no internet to produce results. Every pytest run in CI blocks sockets except loopback and Unix sockets (the `OFFLINE` flags in the Makefile). A CI job, "Offline journey", runs `scripts/offline_journey.sh` (`init` from a contract and a profile, `plan`, `run --verify --ship`, `story` and a consumer query check) inside `sudo unshare --net`, and every command must exit 0. `tests/test_offline_guard.py` scans the source for a network or model client outside the sinks and the OpenLineage emitter.
- The page [Runs offline: your data and your model stay yours](docs/explanation/offline.md) lists every place the network can be touched, how to keep each off, how object store targets treat instance metadata, that a generator plugin is not sandboxed, and the limits of the checks. The README and the agent skills say the same in short.
- Parameter register format `1-3-0` also adds `replacedBy` to an `assumption` or `default` entry, `{pointer, definition}`:
  the statistic a profile of the contract would publish for the number (ADR 0030 section 8). It is a request for a
  measurement, read for its form alone: `plan` never reads it in the pinned profile, and the shares are the same with or
  without it. `fluxsim init` writes it for each number it assumes that a statistic would answer (a row count, a
  column's metric such as `nullCount`, a level or marginal histogram) and for no setting (a tolerance, the bounds of a
  committed state), so the registers `init` writes are format `1-3-0`. The ledger lists the statistics, and `init` writes
  `<name>.assumptions.profile-request.yml` beside the bundle, a profile request in format `1-0-0` for exactly those
  statistics, which it never writes over a file. Running `init` again with a profile that publishes them turns each of
  those assumptions into a profile citation. The evidence names the statistic that would replace each assumption.
- `fluxsim init --contract C --profile P --overlay FILE`, repeatable, writes one bundle for each profile overlay (ADR 0030
  sections 7 and 8), each in a directory of the one given named after the overlay. A file holds `name` and `patch`, and is
  read with the reader the namespace key uses. Each bundle is written from the overlaid profile, declares the overlay in
  its Simulation beside the pin of the profile as published, and its register cites the overlay (`source: overlay`) for
  the numbers whose statistic the patch changed and the profile for every other number. Every overlay is read and every
  bundle checked before anything is written, and a directory that cannot take its bundle removes the ones written before
  it. An overlay that gives a table with a `history` another `rowCount` is refused with `FLX-3105`, because the entities
  are read from a history no overlay can patch, so the rows would only lengthen each chain. A `mean/1` that differs from
  `sum` over `count` by more than a grid step, as an overlay's restated mean does, is the mean the column is drawn to, so
  the run passes the `mean` property that same statistic gives. An overlay that restates a `mean/1` beyond what the
  column can reach, the mean of its published quantiles, minimum and maximum, or histogram at their upper or lower edges
  (69 against a highest of 51.25, say), is refused by `init` and by `plan` with `FLX-3402`, naming the bound it breaks,
  since no run drawn to the profile could pass that mean. Without `--overlay`,
  `init` writes the bytes it wrote before. The API gains
  `flux_engine.seam.overlay.read_overlay_file` and an `overlay` argument of `flux_engine.author.author_bundle`.
- Parameter register format `1-3-0` adds `source: overlay`, with `overlay`, the name of the Simulation's overlay, and
  `statistic`, a citation into the overlaid profile in the form a `profile` citation takes (schema
  `docs/spec/parameter-register-1-3.schema.json`). `plan` reads a `profile` citation in the pinned profile and an
  `overlay` citation in the overlaid one, and refuses, with `FLX-3113`, a `profile` citation of a number the patch
  changed, so every number an overlay changed names it. A register that cites no overlay stays at the format and the
  bytes it had; the format is shared within the release, and later additions extend it. `verify` and `ship` score the
  run against the overlaid profile, and scorecard format `1-4-0` gains the top-level `overlay` member, `{name, digest}`
  (a scorecard with no overlay is byte for byte what it was). `EVIDENCE.md` names the overlay and says its numbers are
  the maintainers' scenario, not measured, and the plan's line counts the numbers that come from the overlay. The register's spec now names the namespace keys
  whose numbers it does not count (`counts`, `history`, `lifetimes`, `conditions` and the like), as the code never did.
- A Simulation can declare a profile overlay under the new top-level namespace key `overlay`, `{name, patch}`: a named
  RFC 7396 merge patch over the profile it pins (ADR 0030 section 7). `name` matches `[a-z][a-z0-9-]*` and has at most
  63 characters. The patch may touch only a table's `rowCount`, a column's `metrics` and `statistics`, a table's
  `columnPairs` and `periods`, and the top-level `relationships` and `invariants`; anything else, a statistic it
  restates with `noise`, a table or column the pinned profile does not hold, and an overlay in a Simulation that pins no
  profile are `FLX-3105`. `plan` reads the overlaid profile, `MergePatch(profile, patch)`, with flux-stats' profile
  reader at the pinned profile's format, records the overlay in `plan.json` as `overlay`, and still grades the run from
  the pinned, unpatched profile. Each emit's `H` gains an `overlay` member, the `jcs-document` digest of `{name, patch}`,
  only when the overlay is declared, so a bundle that declares none keeps every digest; kernel 0.1.0 refuses the key
  with `FLX-3105`. The API gains `flux_engine.seam.overlay` and `declared_overlay`.
- A Simulation can declare the SQL its consumers run, under `extensions['com.agentics.flux/1'].consumers`
  (`dialect`, `asOf`, `tables`, `prefixes`, `columns`, `views`, `queries`, `limits`, `calibration`). A query has an
  `id`, its `sql`, and optionally a `unit` whose rows its rate counts, a `groupBy`, `heldOut`, a `tolerance` and
  `parameters`. The block is read exactly and bounded (at most 1,024 queries, 256 views, 64 KiB of SQL a query), it
  changes no generated row, and a bundle without it has the bytes and digests it had. Kernel 0.1.0 refuses it with
  `FLX-3105`, naming the kernel. The rules are CONSUMER-QUERIES-SPEC.md; the design is ADR 0028.
- Consumer SQL is checked with sqlglot before anything runs, when a bundle is validated, planned, verified or shipped.
  A text must be one query, every node and function must be on a closed list the specification names (a test holds the
  page to `flux_engine/consumers/_allow.py`), every table and column must resolve to the bundle, a placeholder must
  have its value, the current time reads the registry's `asOf`, and `LIMIT`, `OFFSET` and an ordered window need a
  total order. The query is rewritten on the tree to one DuckDB text, the canonical text, which is parsed and checked
  again, and its digest is what the scorecard and the profile request carry. No alias is ever expanded: a column
  that reads a projection alias of its own select is refused, and the columns its stars become and the projections
  its positional `GROUP BY` keys copy are counted before sqlglot writes them out, more than 100,000 nodes refused. A
  `LIKE` pattern holds at most 512 characters. Each refusal is a named code from `FLX-3601` to `FLX-3637` or
  `FLX-3713` to `FLX-3715`, and a text that raises inside sqlglot is refused, never raised. The two node classes
  sqlglot writes for `YEAR`, `MONTH` and `DAY` in MySQL, T-SQL, Spark, Hive and Databricks and for integer division in
  PostgreSQL, Redshift, T-SQL, SQLite, Trino and Drill are admitted with checked arguments; weekday and week date
  parts are refused in every dialect but duckdb, whose numbering the canonical text follows (`FLX-3622`); and a query
  over a hidden table is refused at validate and plan, naming the table (`FLX-3624`). Without the `[sql]` extra
  a bundle is not refused: the queries are reported as not checked, with the command that installs it.
- `fluxsim verify` and `fluxsim ship` count every consumer query on the run in a locked DuckDB, in a process of its own
  (`python -I -m flux_engine.consumers._child`) that starts with only `PATH`, `LC_ALL` and `TZ`, lowers its own
  resource limits before it imports DuckDB, and opens an in-memory database with external access, extension loading,
  secrets and configuration changes all off. It reads the run's tables as Arrow IPC bytes over a pipe, never a
  pickle, runs only the engine's own `count(*)` over a canonical text, and returns whole numbers, so no value of the
  run is printed or logged. A query that passes its seconds is `timedOut`, one that passes its memory is
  `outOfMemory`, one DuckDB refuses is `error`, and one whose process dies is `crashed`; the others still run. The
  locks are defense in depth and not a sandbox: a bundle from someone else runs in a container. A bundle may only lower
  the ceilings of 30 seconds and 1GiB; `--max-query-seconds` (to 600) and `--max-query-memory` (to 16GiB) raise them
  for one command.
- A query's rate is its rows over its unit's rows, an exact fraction, set against the target the profile states for
  the query of that name (the `true` count over `k` of its `levelHistogram/1`, per group for a `groupBy`). `verify`
  and `ship` report each rate, its target, its gap and its status (`measured`, `noRows`, `notARate`, `noTarget`,
  `withheld`, `timedOut`, `outOfMemory`, `error`, `crashed` or `versionsDiffer`). The calibration queries take their
  targets from the profile the bundle pins and the held-out queries from `verify --held-out FILE`; the pinned profile
  may not name a held-out query (`FLX-3701`) and the held-out profile may not name a calibration query
  (`FLX-3702`). The held-out profile is graded under ADR 0020's rule 2 beside the pinned one. `ship --held-out`
  states the weakest grade of every profile it read in "Privacy Grade", with or without forecasts, and holds each
  labelled column's minimum to it (`FLX-4005`, naming the held-out profile); a ship that reads one profile keeps its
  `EVIDENCE.md`.
- Every consumer query is read for what it needs the copy to hold: a level (`plan = 'premium'`), a value, a pattern
  (`LIKE`), nulls and a range. `fluxsim init --consumers FILE` embeds the registry, declares each needed level of a
  categorical column with ADR 0014's share and the query as its reason in the register, and reports every
  requirement as met, unmet or left to `verify`; it refuses nothing for an unmet one. `verify` counts the rows that
  meet each requirement on the run. A requirement compiled under another sqlglot version is `versionsDiffer`, never
  compared silently. A query derives at most 256 requirements and a registry 10,000 (`FLX-3715`).
- `fluxsim init --consumers FILE`, given a contract and no profile, writes a profile request that asks for the
  rate of each calibration query and lists, per table, the sets of categorical columns the queries read together (a
  `workload` of `{ columns, weight }` that holds no value). The held-out queries go in a separate
  `<directory>.held-out-request.yml`, whose answer only `verify` and `calibrate` read. The request's specification
  states what a profiler owes the entries: check each query again, run it under locks at least as strong, and judge
  disclosure over the whole set of queries.
- `fluxsim calibrate --fit BUNDLE --profile PROFILE --held-out FILE --out DIR` fits the numbers a `calibration` block
  names (a document, an RFC 6901 pointer, a range and a step; at most 64, each a value the parameter register lists as
  an assumption or a default) to the calibration queries' rates with CMA-ES. It runs the bundle once per candidate at
  the block's `scale`, every candidate and the held-out check on the same draws, seeded from the unpatched bundle's
  `H`, so the fit follows the parameters and not the seed; it minimizes the sum of the squared gaps to the pinned
  profile's targets, and writes the result as
  a calibration patch, `DIR.patch.json`: the method `flux.calibration.cma/1`, the library versions, the seed, the
  evaluations, the pinned profile's digest, each query's gap and RFC 6902 `replace` operations. The same engine,
  cma version and platform give the same patch, and no seed-tree path is added. The declared mode, `fluxsim
  calibrate BUNDLE`, is unchanged. `--max-evaluations` raises the ceiling of 64 to at most 4,096.
- A fit is called calibrated only when the held-out queries hold. The patch is written, and its digest taken, before
  the held-out profile is opened. The calibrated values then run at the block's scale, and each held-out query that
  has a target is set against its own tolerance or the block's `heldOutTolerance`. Only when at least one has a target
  and every one that has one is within does the fit write the calibrated bundle at `DIR`: the input bundle with each
  operation spliced into the text of its document, every other byte as it was, and each moved value in the register
  with the source `calibrated` and a `calibration` member. Otherwise it writes the patch and its report, names each
  query that missed, writes no bundle and exits 1 (`FLX-3712`). A register entry with the source `calibrated` whose
  held-out gap is larger than its tolerance is refused (`FLX-3716`), and `EVIDENCE.md` says that the bundle declares
  its calibrated values, with the digests it names.
- A Simulation can declare `conditions`, per emit, a list of groups of rows that hold fixed values, with the rest of
  each row drawn given them. A group has `values` and a `count`; groups take their rows in the order listed, a seed row
  is a group of one, and the counts are the emit's rows. The draw is exact: the junction tree (ADR 0021) or the
  Chow-Liu forest is conditioned by setting the cells that disagree with the values to zero and passing messages, in
  rational arithmetic, with no rejection and no seed-tree path. `--scale` and `--shard` scale and share the groups.
  Kernel 0.1.0 refuses the key with `FLX-3105`. A key, an identifier, a column a rule or a link sets, a column that
  is not categorical, a column with a `nullFraction`, and a column whose sensitivity needs grade P3 are refused
  (`FLX-3640` to `FLX-3647`), and a group the weights make impossible is refused at `plan`, naming it. Groups on an
  emit that declares a history, on a projected emit, and next to an `allocation: exact` column (joined to a fixed
  column by a `given` edge) are refused at validate and plan (`FLX-3643`), so no group the rows would not hold is
  ever reported applied. A number
  column is refused as not categorical, whether or not it declares a `nullFraction`. No group can leave rows free, so
  a seed row beside a level group for each other level, as the how-to shows, keeps the rest of the rows as declared.
  `EVIDENCE.md` names each conditioned emit under "What Was Not Proven" with its groups' row counts and fixed
  columns, never a fixed value.
- A Simulation can declare response families under `responses` and forecasts under `forecasts` (ADR 0029). A family
  names a treatment, an experiment, a journey and a segment for each group of a grouped query, and reads from a
  profile each segment's control rate and the treatment's effect, with an interval, by an exact two-proportion
  readout; the journey applies them to the subjects whose experiment variant names the treatment. A withheld cell
  gives its segment no estimate. `fluxsim forecast make BUNDLE --registered-at T --horizon-end T` runs the
  Simulation's sweep (at least 20 runs at a confidence of 0.9; a confidence that needs more than 100,000 is
  refused, `FLX-3674`), takes the effect at the midpoint of each
  replicate's share of its interval, and registers each forecast, the median with an interval, in the
  outcome-accuracy store, sealed and write-once under the item's id and the first 16 hexadecimal digits of the
  pinned profile's digest; when that id is sealed by another bundle that pins the same profile, `FLX-7007` names
  both input digests and asks for the item's own id. Kernel 0.1.0 refuses the keys with `FLX-3105`.
- `fluxsim forecast score BUNDLE --profile STATE --next NEXT --observed-at T` reads the next state's profile and gives
  every registered forecast a verdict, none skipped: inside or outside its interval, the absolute error and the
  interval score of Gneiting and Raftery, in exact decimals, with the grade of both profiles. A withheld cell leaves
  its forecast not scored, with the reason. It also compares the two states over every statistic both hold with the same
  definition, by the metric (`psi`, `kl` or `ks`) and threshold of the Playback that `forecasts.playback` names, and
  flags the calibration on the earlier state stale when one statistic drifts (a statistic with no records in either
  state is left out and listed with the reason, as a withheld cell is); with `onBreach: fail` it exits 1 after it
  has written every verdict (`FLX-7146`).
- `EVIDENCE.md` gains a "Forecast Accuracy" section after "Fidelity" when the outcome-accuracy store holds a forecast
  registered for the run's input digest: each forecast with its metric, state, registration time, interval,
  observation, verdict, scores and drift, hit or miss or pending, the measured interval coverage beside the one the
  Playback declares (the engine never rewrites the declared figure), and the weakest grade of every profile the run
  read. `forecast-accuracy.json` in the run directory holds the same rows. A run with no such forecast keeps its
  `EVIDENCE.md` and its pack as they were.
- Format versions, each one new version for the release, optional and additive, so a document without the addition
  keeps its format, its bytes and its digest: profile `1-3-0` lets a query's `levelHistogram/1` carry `groupBy`
  (its groups keyed by the column's levels, the disclosure rules applied group by group); profile request `1-1-0`
  adds `queries` and `tables.<exposeId>.workload`, and the held-out request; scorecard `1-4-0` adds the `queries`
  member of the `queries` dimension (per-query rows, requirements, the shares of calibration and held-out queries
  within tolerance, versions and grades; the dimension's score is the smaller share that exists); parameter register
  `1-3-0` adds the source `calibrated` and its `calibration` member, and the entries for each response estimate and
  the cells it was read from. The Simulation's namespace gains the keys `consumers`, `conditions`, `responses` and
  `forecasts`.
- Two new extras. `[sql]` installs `sqlglot==30.33.0`, `duckdb>=2.0.1,<2.1` and `pyarrow>=18`, and `[calibrate]`
  adds `cma==4.6.0`, pinned exactly so a fit replays. The engine imports none of them unless a command needs them:
  generation reads no SQL, so a bundle that declares `consumers` plans and applies without either extra, and `verify`
  then reports the queries as not measured, with the command that installs `[sql]`. Only the consumer-query package
  may import sqlglot, and only the sinks may import pyarrow.
- Documentation: CONSUMER-QUERIES-SPEC.md fixes the rules of consumer queries, the calibration patch and conditions,
  and three how-to guides run end to end under the docs tests: "Check consumer queries and calibrate to them", "Fix
  values and seed rows" and "Forecast the next state and score it".
- A Simulation can give the entities of a versioned table a history under the new top-level namespace key `history`, a
  list of `{emit, entities, parent, versions, start, length, until, chain, openEnd, activation, tracked, reasons, end}`.
  Under kernel 0.2.0 each entity has a chain of versions on its own streams: a first start, whole-day lengths drawn from
  `length`, and versions that meet end to start (`chain: nextStart`) or the day before (`dayBefore`), the last one open
  at `until`. The entities per parent and the versions per entity are two counted layouts, one inside the other, so a
  `parent` takes `minChildren`, `parentWhen` and `children` as a `counts` entry does and `versions` is met class for
  class. Each later version changes one `tracked` column along its `transitions`, `reasons` gives the share of the
  changes each column makes, and every other column is carried from the entity's first version. An `end` of
  `closeLast` or `finalVersion` ends an exact share of the entities. `--scale` scales the entities, and the natural
  key's range with them. The rows come grouped by parent, then entity, then version. Nothing in a history reads
  `spec.timeBounds.end`: a history stops changing at `until`, and a longer window rewrites no row. EVIDENCE.md's
  Column Provenance says where each column of a history and of its projections comes from: the `history` entry, a
  tracked column's transitions, the entity's key, or the version a row reads. The key is bound into the emit's `H`
  and refused under kernel 0.1.0 with `FLX-3105`, so a bundle that declares none keeps every digest.
- A FLUX-side rule on a history's emit may read `previous.<column>` and `previous.<relationship>.<column>`, the
  previous version's final value, NULL on an entity's first version. A plan works each row's final values out once
  and replays each entity's chain once, so the cost of `previous` grows with the rows. An `asOf` list of
  `{emit, relationship, date}` makes a path through a to-one relationship into a history read the version valid on
  the row's date, in a contract-side invariant and a FLUX-side rule alike, found by bisection over the entity's
  starts; a row dated outside the entity's life reads NULL. Without an `asOf` entry a path into a history reads only
  what is the same on every version, and a tracked, validity or rule column stays `FLX-6106`, now naming `asOf`.
- A history can be projected into other tables of the same contract with three more namespace keys, `snapshots`,
  `events` and `periods`. A snapshot holds each entity's last version (`ended: keep` or `drop`); events are one row for
  each change, `c`, `u` and `d` as Debezium writes them, with `before` and `after` columns, an optional `lag` from the
  change to its recording date, a `type` text for each change reason, for `c` and `d` and for a `closeLast` ending,
  whichever entities end, and a `when` condition; periodic rows are one row for each entity and period while a
  version is valid (`match: overlap`, `end` or `start`, `grain` from day to year, `kinds` with a count, a condition
  and overrides), laid out from the window's start. A projected emit declares no
  `rows`: `fluxsim plan` works its count out from the history and records it in `plan.json` as `rows`, with `rowsFrom`
  naming the history and the projection, in the plan digest only. Rows come in the history's order for a snapshot, by
  entity for events, and period by period for periodic rows; a periodic emit's key is laid out one step for each row,
  so a longer window appends periods and every earlier row, and every snapshot and event row, keeps its bytes. Each
  key is refused under kernel 0.1.0 with `FLX-3105`.
- `fluxsim verify` checks a history and its projections on the run's rows. It adds the enforced lines
  `history:no_gaps_no_overlap`, `history:one_current` and `history:ended_is_last`, `snapshot:equals_last_version`,
  `event:matches_transition` and `event:transition_matches`, and `period:within_validity` and
  `period:matches_valid_version`, and the measured `asOf:<relationship>.<date>`, how many rows read a version. Events
  that map only some tracked columns, or that show a `closeLast` ending neither in `end.column` nor as a type text,
  pass `event:transition_matches` on the rows the engine wrote. A bundle that declares none of it prints the lines it
  printed. The scorecard format does not change.
- New refusals, all under existing codes and all at plan time: `FLX-3105` for each new key under kernel 0.1.0 and for
  an unknown key inside an entry; `FLX-3403` for a history on a table without a validity window, a `parent`, `versions`,
  `until`, `start`, `length`, `chain`, key, tracked, end or activation setting that cannot be laid out, a date column of
  a history or projected emit that declares no range or lies outside the window, a projected emit that declares `rows`,
  a `before` or `after` column the contract requires, a missing `type` text, a `when` that reads a drawn column, a
  parent that is a periodic emit, and a required column an `asOf` link would leave NULL; `FLX-6203` for a `lifetimes` or
  `within` entry on a history's start, end or activation column; `FLX-6210` for a rule that reads `previous` with a
  window over siblings. `fluxsim explain` names each of these causes under its code.
- `fluxsim init` writes a `history` entry for a table with a validity window when the profile publishes its `history`,
  an `asOf` entry for a relationship into it from a table with a default time dimension, and a `snapshots`, `events` or
  `periods` entry for a table whose contract reads the history (no lag, one row for each pair). A bundle made again from
  the same contract and profile can differ from one made before, and one that declares these keys plans only under
  kernel 0.2.0. A column of a projected emit that holds the history's values (every column of a snapshot, the columns
  an event maps or names like the history's, the columns a periodic row carries) declares no `range`, `support` or
  `maxCardinality` and no property of the table's own statistics, which the history's values may leave (`FLX-5005`);
  a table left with no property says so.
- flux-stats, released with the engine: profile format `1-3-0` adds `tables.<id>.history` for a table with a validity
  window, optional and additive: `versionsPerEntity`, `firstStart`, `versionLength`, `chain`, `lastVersion`, and for each
  candidate tracked column `initial` and `transitions`, and `reasons`, each a statistic kind the reader already knows,
  with its disclosure rules and noise. A profile without it reads as before. The API gains `TableEntry.history`,
  `HistoryEntry` and `HistoryColumn`. No scorecard format changes: scorecard `1-4-0` keeps its members, and the new
  checks are lines of the rules.
- Engine modules can give the counted layout a parent's expected number of children through
  `flux_engine.generator.counts.ExpectedCountHook`, registered with `register_expected_count_hook` (it returns the
  function that unregisters it). A hook's `member` binds what it declares into the child plan's document, and its
  `expected` returns a parent's exact, non-negative expected count; with no shape the children are allotted in
  proportion to the counts, and with a shape the parents take the shape's slot values in the order of their expected
  counts, so the histogram is still met class for class. A hook draws nothing and moves no position. A count that is
  negative or not exact, and two hooks for one relationship, are `FLX-3403`. None is registered in this release, and a
  bundle cannot load one.
- A `one_to_one` relationship may have a `counts` entry. No parent has more than one child: a `children` shape that
  allows a count above one, or a `minChildren` above one, is `FLX-3403` at plan time, and so is an expected count above
  one when the layout is worked out. `fluxsim init` writes such an entry with `levels: ["0", "1"]`.
- `fluxsim verify` checks a counted layout on the run's rows. Each `counts` entry adds the enforced rules lines
  `counts:<relationship>.minChildren` (the eligible parents with at least the minimum) and
  `counts:<relationship>.parentWhen` (the parents outside the condition with no child), and a contract `derive` with
  `aggregate` over a counted relationship is checked on every parent and enforced. A bundle that declares none of it
  prints the lines it printed.
- The scorecard gains a `childrenPerParent` row under `crossTable` for each relationship the pinned profile describes
  with a `marginalHistogram/1` of children per parent: the run's parents counted into the profile's bins by their
  children, within when the total variation distance is at most the entry's `tolerance` (default `0.10`), with
  `propertyId` `children:<child exposeId>.<relationship>`. Scorecard format `1-4-0` (schema
  `docs/spec/scorecard-1-4.schema.json`) adds the row and the `widening.sampling` member of a property row; a
  scorecard with neither names `1-3-0` and is byte for byte what that format wrote.
- A distance tolerance in a fidelity block may declare `sampling: true`. `fluxsim verify` then widens its margin, group
  by group, by the sampling error of the run's rows in the group (SCORECARD-SPEC section 9a), so a small table is not
  judged by a margin only a large one can meet; for a column under `allocation: exact` only the rounding term remains.
  A tolerance without the key is compared as before, and a non-boolean value, or the key on a tolerance that is not a
  distance, is `FLX-5030`.
- `fluxsim init` writes the counted layout from a profile. For each relationship it can place, with a published
  `marginalHistogram/1` of children per parent, it writes a `counts` entry whose `children` are the histogram's classes
  and no longer spreads the foreign key over the parent's keys; the class of none is read as published, and a
  relationship the profile marks `structural: [childless]` takes `minChildren: 1`. A `one_to_one` relationship takes
  `levels: ["0", "1"]`, unless its histogram has parents in a class above one, which keeps the spread with a note.
  Every distance tolerance it writes declares `sampling: true`, and every column `allocation` can read in a small table
  (one whose sampling widening at its rows exceeds the default tolerance) declares `allocation: exact`, except
  a column that a guarded `derive` or aggregate (one with a `when`) sets. A bundle made
  again from the same contract and profile differs from one made before, and one that declares these keys plans only
  under kernel 0.2.0.
- A `counts` weight or count that needs too many digits, such as `1E-999999999`, is refused with `FLX-3403`, read as a
  fidelity block reads its numbers, where it used to stall the plan or raise an overflow; an exact-allocation weight
  whose exponent is beyond 4096 is refused with `FLX-5020`. No row or digest moves.
- flux-stats, released with the engine: profile format `1-3-0` adds `structural` to a `relationships` entry, a
  non-empty list of `childless` and `orphan`, optional and additive. The fidelity block gains the column key
  `allocation` and the distance tolerance key `sampling`, both refused as unknown before. The API gains
  `RelationshipEntry.structural`, `flux_stats.noise.sampling_widening` (the widening beside the noise widening),
  `Tolerance.sampling`, and `ColumnDeclaration.allocation` and `ColumnDeclaration.given`.
- Under kernel 0.2.0 a column that declares `allocation: exact` gives each class exactly its share of the expose's
  rows, the Largest Remainder count over the rows after `--scale`, in place of a class each row draws for itself. The
  classes are a categorical column's levels, or a histogram's bins drawn from `bins` and `binWeights`; with a
  `nullFraction` above 0, NULL is one more exact class. Each row takes the class of its slot of a permutation keyed by
  a new path, `("sim", sim_id, "gen", exposeId, "allocate", column)`, so a different seed moves which rows hold which
  class and never a count. Every cell still makes the draws it made and leaves them unread, a bin's value inside the
  bin is the draw it always was, and a plan that declares no `allocation` keeps its digests. A column drawn from
  `levelWeightsGiven` or `binWeightsGiven` given one exact column may declare it too: the rows of each parent level
  are the slots of that level's class, and the level's own counts and permutation over those rows give each row its
  class, so each pair of a parent level and a child level holds exactly its share. A column given a linked row's
  column, given a column that is not exact, given several columns or given an exact column that is itself given
  another, a key column, a column a rule sets, any other family and kernel 0.1.0 are refused, and a value other than
  `exact` is. A column drawn `given` an exact column reads the level the exact column holds. flux-stats reads
  `allocation` as a column key, which it refused as unknown before.
- Under kernel 0.2.0 a contract `derive` with `aggregate` (`count`, `sum`, `min` or `max` of a child's column, with
  `filter` and `ifNone`) generates when its `via` relationship has a `counts` entry: the parent's value is the summary
  of its children, the run of child rows the counted layout gives it, as the child's own pass writes them, so every
  parent holds its summary exactly. The parent's plan document gains `sums`, the `generatorDigest` of each summed child
  plan, only when it has one; a child that reads a summary through a link, or a column computed from one, is `FLX-6208`.
  Over a relationship with no `counts` entry, and on kernel 0.1.0, it stays `FLX-6210`, and the message names the key.
- A Simulation can lay a relationship out by counts under the new top-level namespace key `counts`, a list of
  `{emit, relationship, minChildren, parentWhen, children, tolerance}`. Under kernel 0.2.0 the child's rows take their parents from the counted
  layout of KERNEL-SPEC-2 section 8.1 in place of a pick for each row: every parent has a whole number of children,
  in a run of consecutive child rows, the histogram of children per parent is the declared `children` shape class
  for class, the counts total the child rows exactly, and the foreign key column draws nothing. The key is read and
  refused like `links` (`FLX-3105`) and bound into the emit's `H`, so a bundle that declares none keeps every digest.
  A relationship that is `distinct`, part of a key, implied by another, a bridge side or a self-relationship, a first
  column that declares a `nullFraction` or a draw, a `links` condition or weight on it, a dependency that sets it, and
  a shape that is not strictly ascending whole counts with weights that sum to 1 are `FLX-3403`; kernel 0.1.0
  refuses the key with `FLX-3105`. `minChildren` (a whole number, default 0) gives every parent at least that many
  children, so a class of none in `children` folds into it; a `minChildren` above the shape's top count, and child rows
  fewer than `minChildren` times the parent rows, are `FLX-3403` at plan time, and the second names `--scale`
  only when the scale causes the shortfall, never when scale 1 falls short the same way. `parentWhen`, a FLUID
  SQL/1 predicate over the parent's own columns, leaves every
  parent whose final row does not make it TRUE with no children; it is worked out once per process over every parent
  row, the child's plan digest holds the parent's, and child rows too few for the eligible parents are `FLX-3403` when
  the layout is first worked out, which `plan`, `apply` and `--shard` report with the same note about `--scale` when
  it applies. A `links` condition or weight on a counted relationship is refused once, with a message that names the
  relationship and its `counts` entry, or the expected count a hook declares, and never first as advice about
  `joinType`. A required `sum`, `min` or `max` with no `ifNone` over parents a `parentWhen`
  leaves childless is `FLX-3403` at `plan` and `validate`, whatever the `minChildren`.
- A hidden column: an emit's `hiddenColumns` lists `{name, type}` entries, columns the expose's
  contract does not declare that are planned and drawn as a contract column is, after the contract's
  columns, and never written (ADR 0024 section 2). A hidden column has statistics in the emit's
  `fidelity` block, a rule may set it or read it, and a path through a link may read a parent row's.
  It is in no stream, header, `outputDigest` or sink, and `fluxsim verify` does not expect it in the
  run's rows. The key is part of the emit's block and so of `H`, and `G` leaves it out. Kernel 0.2.0
  only: kernel 0.1.0 refuses it (`FLX-3105`). A bundle that does not declare it plans, generates and
  digests as before. A history emit that declares `hiddenColumns` can now carry the hidden column's
  `fidelity.columns` statistic: the date check of a history reads the emit with its hidden columns,
  as the plan does, so `validate` no longer refuses the statistic with `FLX-3402` as naming a column
  the expose lacks, and the refusal for a missing statistic is one that can be satisfied.
- A hidden table: an emit's `hidden: true` makes the emit a hidden table (ADR 0024 section 3).
  It is planned and generated as any emit, and a path through a link reads its rows, but it has
  no stream, file, sink, `outputDigest` or entry in the receipt, the run digest or the staged
  files. Its plan entry says `hidden: true` and keeps its `generatorDigest`. `fluxsim verify` and
  `ship` pass over it, and a fact or rule that reads it is not scored. `hidden` takes only `true`,
  needs a `fidelity` block, and is refused (`FLX-3105`) when no written emit reads the table
  through a relationship, and on kernel 0.1.0. The key is in `H` and `G` leaves it out.
- The namespace keys `lifetimes` and `within` (ADR 0024 sections 4 and 5): `lifetimes` lists, per
  emit, a start column, an optional end column, an optional `duration` histogram, an `endPastWindow`
  and a `target`; `within` lists dates, or periods (`lifetime: true`), that lie within the lifetime
  of the row a to-one relationship, or a chain of them, reaches. Both are read and checked against
  the contract (the columns exist and are DATE or TIMESTAMP, the end is the start's kind, `open` is
  not declared on a required end, the relationships are the contract's, the last target declares a
  lifetime, entries for one column lie on one chain with at most one offset), each refused with
  `FLX-3105`, and bound into `H` of the emit that declares them, as written. `G` leaves both out.
  Kernel 0.2.0 only: kernel 0.1.0 refuses each (`FLX-3105`), naming kernel 0.2.0 and kernel 0.1.0 before anything
  checks what the declaration holds, as it does for `rates`, `hiddenColumns` and `hidden`, so a `within` with no
  lifetime to follow reports the kernel first. A bundle that declares neither plans,
  generates and digests as before. A `lifetimes` entry whose `start` or `end`, or a `within` entry
  whose `date`, is the start, the end or the activation column of a history emit is now refused with
  `FLX-6203` at `validate` and at `plan`, naming the column, the history and the entry, as the
  history documentation promises; before, the bundle validated and the run broke its own
  `no_gaps_no_overlap` history check. A how-to page,
  `docs/how-to/keep-dates-inside-their-parents-lifetime.md`, walks through the temporal features
  that `fluxsim init` writes from a profile with date pairs, calendars and exposure (`lifetimes`
  with a duration histogram or a dwell family, `within` entries with their offset, target and
  widened declared range, `rates`, and `exposure: true`), shows the unused register and its reasons,
  reads the `lifetime:`, `within:` (with chain lines), `calendar:` and `exposure:` lines of `fluxsim
  verify` and what a failure means, and says how to change a fact; every command on the page runs in
  the docs test.
- A lifetime's end is drawn as a duration (ADR 0024 section 4): a `lifetimes` entry with a
  `duration` makes its end column one a rule determines, set per row after the row's cells from
  the row's own start. The end is the start plus a number of whole days drawn from the histogram
  as EXPR-SPEC-2 section 6 draws a `distribution`, on integer thresholds and one `uniform53`, at
  the end column's grain (a day for a DATE, a millisecond for a TIMESTAMP); the optional `open`
  weight is one more slot, which gives NULL. An end after the run's window is NULL under
  `endPastWindow: open` and the drawn date under `kept`. A column that declares a `nullFraction`
  keeps its own NULLs first, and a row whose start is NULL keeps the end its cell drew. The draw
  is on the dates stream `<row path> + ("rule", R)` with `R` the canonical JSON of
  `["dates", <column>]`, at position 1; its key, counters and blocks are pinned in
  `tests/vectors/kernel2-dates-vectors.json`, and no existing vector moves. The step enters the
  plan's rules and `generatorDigest` only for an emit whose lifetime has a duration. A `target`
  beside a `duration` is refused (`FLX-3105`) until violating rows are generated. A duration's bins start at 0 or later, since an end drawn before its start would break the lifetime on a row the generator made (`FLX-3105`). Kernel 0.2.0
  only. A bundle without a duration plans, generates and digests as before.
- The dates steps keep to the column's own declared range (kernel 0.2.0, only where a bundle
  declares `lifetimes`, `within` or `rates`). A `within` date or a period start is drawn in the
  parent's lifetime cut at the window and cut again to the date column's declared range (`range`, or
  a `marginalHistogram`'s first and last edges), and a duration's end is cut so that start plus
  duration stays inside the end column's range (a histogram through the cut arithmetic of `within`,
  an exponential exactly); so `fluxsim ship` no longer withholds such a bundle with `FLX-5005`. A
  row where the lifetime and the range do not meet keeps the value its own cell drew and counts as
  `infeasible` in the receipt's `dates` tally; a nullable end under `endPastWindow: open` with no
  value that fits is NULL. `plan` refuses with `FLX-6204` an enforced `within` entry whose declared
  ranges allow such a row (widen the column's range or give the entry a `target`), and a duration
  whose end column's range some row's start leaves no value in. A bundle without the temporal keys
  keeps every byte and digest. ADR 0024 sections 4 and 5, ADR 0025 section 3 and SEAM-FIDELITY-SPEC
  say so.
- The exposure hook is bounded in memory and in what it keeps. A `rates` weight is read with at most
  30 digits (`FLX-3105`, naming the key; `init` writes six), the table of a window holds at most 1
  000 000 cells (`FLX-3403`) and the last two tables are kept, and the hook keeps its declarations
  under the simulation, the relationship and the parent expose, overwritten by each plan and capped
  at 1 024. Two exposes of one plan that reach one parent through a relationship of one name are
  refused at plan time (`FLX-3403`, naming both).
- A `within` entry may carry `exposure: true` (ADR 0025 section 4): the number of children a parent
  has follows the days it is active inside the run's window, weighted by the child column's seasonal
  rates, through the expected-count hook of the counted layout. Without a `children` shape the child
  rows are allotted in proportion to each parent's exposure, and with one the parents are ranked by
  it. Kernel 0.2.0 only; an entry without it keeps every digest. `fluxsim verify` adds a line
  `exposure:<relationship>` for each such entry whose relationship the pinned profile publishes an
  `exposure` for: the run's children per active day against the profile's, within the relative
  tolerance of a `facts` entry that names the line, or 10 %.
- `fluxsim init` no longer crashes on a profile whose timestamp `max` is in December 9999 (the
  `9999-12-31` open-end sentinel): calendar level occurrences are counted on integer epoch days and
  hours, only when a calendar becomes `rates`, and a window longer than a year now sums each month's
  days across years. A suppressed calendar cell takes the smallest positive weight the histogram
  publishes instead of 1. An exponential dwell whose mean puts the rate outside `[2^-900, 2^900]` is
  refused with `FLX-5021` instead of raising `OverflowError`, and a `Rates` entry parses its weights
  once when built, so an emit with more than 256 rated columns is no longer slow; a dwell family
  looks a state up in a dict.
- Dates follow seasonal rates (ADR 0025 section 2). The namespace key `rates` lists `{emit, column,
  month, dayOfWeek, hourOfWeek}` entries, at most one per column of an emit, for a DATE or TIMESTAMP
  column that a `within` entry sets, a period's start, or the end of a lifetime with a `duration`;
  any other column, and `hourOfWeek` on a DATE column, are `FLX-3105`. Each factor is a list of
  decimal weights of at least zero, not all zero: `month` (12, January first), `dayOfWeek` (7,
  Monday first) and `hourOfWeek` (168, Monday 00:00 UTC first). The intensity of a value is the
  product of the factors read in UTC, and the step's own draw becomes proposal 0 of 128 of a
  thinning on the column's dates stream: proposal `k` is drawn at position `1 + 2k` and tested by
  one `uniform53` at position `2 + 2k`, accepted when `a * lambda_max < lambda(value) * 2^53` on
  exact rationals, and the value is the first proposal accepted (a NULL proposal at once, proposal 0
  when none is, counted as a rates fallback). A violating row's value is never thinned. The entry is
  bound into `H` of the declaring emit and left out of `G`, kernel 0.1.0 refuses the key, and a
  bundle without it keeps every row and digest. The receipt's `dates` member is also present for an
  emit with `rates`, and counts `ratesFallbacks`. The thinning positions are pinned in
  `tests/vectors/kernel2-dates-vectors.json`.
- A lifetime's `duration` may be an exponential or a dwell family (ADR 0025 section 3), besides the
  histogram. An exponential is `{mean, open}`, a mean in days above zero and an optional share of
  rows with no end, from 0 up to below 1; it draws one `uniform53` at position 1 of the end's dates
  stream, as KERNEL-SPEC-2 section 5.4's exponential at the end column's grain. A dwell family is
  `{given, states, otherwise}`: the dwell, a histogram or an exponential, is chosen by the text of
  the row's final value of `given` (a column of the emit, hidden or not, other than the start and
  the end), `otherwise` is the dwell of a NULL or unlisted state, and without it such a row keeps
  the end its own cell drew. The end is set after `given`, and a `given` the end decides is
  `FLX-6208`. The forms are told apart by their keys, a mix or an unknown key is `FLX-3105`, and so
  is an `open` share on a `kept` end. A plain histogram plans, draws and digests as before.
- Lifetimes and `within` entries are bounded and no longer crash or stall: a bin edge of more than 7
  digits, a weight or a `target` of more than 1 000 digits, and a `relationship` of more than 32
  hops are refused with `FLX-3105` naming the key; the implied outer lines of a long period chain
  are planned in polynomial time (a 24-level chain was exponential); and `verify` scores a TIMESTAMP
  against a DATE end of 9999-12-31 (or any bound at either end of the calendar) in integer
  microseconds instead of raising `OverflowError`.
- A temporal golden pins the fixture bundle without `lifetimes`, `within`, `hiddenColumns` or
  `hidden` to the digests origin/main gives, under kernel 0.1.0 and kernel 0.2.0 and with `--jobs 1`
  and `--jobs 4`, and pins the bundle with lifetimes and `within` dates under kernel 0.2.0 as a
  guard; kernel 0.1.0 refuses the keyed bundle with FLX-3105.
- A date within its linked row's lifetime: a `within` entry that names a `date` column now sets it
  (ADR 0024 section 5), through one relationship or a chain (`account.customer`), and with several
  entries for one column along a chain. The date is drawn per row, after the row's cells, inside the
  parent's final lifetime, closed so its last day is included and open when the parent has no end, a
  NULL end or an end before its start; the entries' lifetimes are intersected and cut at the run's
  window (the whole lifetime when it ended before the window, its start alone when it starts after).
  With an `offset` the date is the value of the histogram cut to that interval on integer
  thresholds, one `uniform53` at position 1 of the column's dates stream; without one, or where no
  bin keeps a value inside, it is uniform over the interval, one `bounded`. A DATE bounds a
  TIMESTAMP from its midnight and up to the end of its last day, and a TIMESTAMP bounds a DATE by
  its day. A row whose link reaches no row, or whose parent has no start, keeps the value its own
  cell drew, and a column keeps its declared NULLs first. A `within` entry on a column a rule or a
  duration also sets is `FLX-6203`; a duration may start at a date a `within` entry sets. Without
  `spec.timeBounds` an entry that has no `offset` with weight on a day from 0 up is `FLX-6205` (a
  new code, the interval open on one side with nothing declared), and several entries for one date
  along a chain need the first middle expose tied to the next level by an entry on its start or a
  period, and every deeper one tied by a period (`FLX-6204` otherwise, so a chain of three levels
  waits for periods). A period (`lifetime: true`) and an entry with a `target` are refused
  (`FLX-3105`) until later changes generate them. The step is listed in the plan, and in
  `generatorDigest`, only for an emit that declares an entry, and coverage names the column
  `bundle.within.<column>`. Kernel 0.2.0 only; a bundle without the keys plans, generates and
  digests as before. The draws are pinned in `tests/vectors/kernel2-dates-vectors.json`, which gains
  entries and changes none. `fluxsim verify` makes a chain's implied outer line only through period
  ties, since a tie on a middle row's start alone does not keep a date before the outer row's end.
- Measured violation shares of dates: a `target` on a lifetime with a `duration` and on a `within`
  entry, a date or a period, now generates violating rows instead of `FLX-3105` (ADR 0024 section
  7). On a covered row whose own value is not NULL, position 0 of the column's dates stream draws
  `bernoulli(1 - t / 100)`, exactly; a row that does not hold takes the first of 16 candidates,
  drawn from the column's own statistics at `257 + j * m`, that lies outside the fact's interval and
  inside every other entry's, else the first end of the column's declared range that does, else it
  keeps the value that holds and is counted as not violated. A lifetime's violation is an end before
  its start; a period's is drawn on its start, and its end is then not cut at the parent's end. At
  most one entry for a column carries a target (`FLX-3105`), and a middle expose's tie with a target
  needs a target on every entry further out on the chain (`FLX-6204`); rows whose levels do not meet
  are drawn inside the nearest link's interval and counted as `infeasible`. The receipt's emit entry
  gains a `dates` member, only for an emit whose facts carry a target above zero, with the counts of
  rows that held, were violated (`drawn`, `infeasible`), were `notViolated` or fell back from an
  offset, per fact, and the evidence pack lists the violations injected on purpose. A value a dates
  step sets outside the milliseconds a TIMESTAMP holds is `FLX-6112` instead of a crash when it is
  rendered. A bundle without a target plans, generates and digests as before; `fluxsim init` no
  longer plans its bundle without the targets it declares. The new draws are pinned in
  `tests/vectors/kernel2-dates-vectors.json`, whose existing entries are unchanged.
- A period (`lifetime: true` in a `within` entry) now generates under kernel 0.2.0: the emit's
  lifetime start is drawn as a date within the linked row's lifetime, like a date entry on that
  column, and its end is drawn as the lifetime draws it, then cut at the end of each linked row that
  has ended, so a child ends with its parent; only where no parent has ended does `endPastWindow`
  apply. Chains of periods of three levels generate and hold at every level, DATE and TIMESTAMP
  mixed, `fluxsim init` no longer strips periods before its pre-flight, and a bundle without a
  period gives the rows it gave before.
- `fluxsim verify` scores every temporal fact and every level of a chain, as facts and invariants
  (ADR 0024 section 8). Each `lifetimes` entry with an end is the line `lifetime:<start>.<end>`,
  each `within` entry is `within:<relationship>.<column>` (`within:<relationship>.lifetime` for a
  period), and for each chain the outer level is `within:<r1>.<r2>.<column>`, scoring the date
  against the lifetime of the row the whole chain reaches, with the units the ADR fixes (a lifetime
  includes its last day, a DATE bounds a TIMESTAMP by its midnight UTC). A line is named
  `<exposeId>.<ruleId>`, so a `facts` entry may give it a tolerance and the profile's `invariants`
  and the scorecard's `invariants` dimension score it. A line with no `target` is enforced: one
  violating covered row fails the run. A line with a target fails when its violating share exceeds
  the target by more than the allowance, which is the fact's tolerance when it has one and otherwise
  four standard deviations of a draw at that target; an implied outer level is held to the sum of
  its levels' targets, zero when every level is enforced, unless an entry states that level itself.
  A fact that reads a hidden column or a hidden table is listed by `verify` (`facts: not scored`,
  and `rules.notScored` in its result) and by `EVIDENCE.md`, with the reason, and never counts as
  passing. A bundle that declares neither key verifies as before.
- The scorecard's `temporal` dimension now scores a date column's calendar. For each `calendar`
  histogram of the pinned profile that `verify` scores (month, day of week, hour of week), the
  scorecard gains a `calendar` row in the column's table: the score is one minus the total variation
  distance the `calendar:<column>` line already prints, within when the distance is at most the
  tolerance (0.10, widened by the noise of a noisy profile histogram). A histogram the profile
  withheld is `censored` and one the comparison refused is `refused`; a calendar entry `verify`
  lists as not scored has no row. The rows are scorecard format 1-4-0, extended and not renamed
  (`scorecard-1-4.schema.json` gains the `Calendar` definition, SCORECARD-SPEC states it), and a
  scorecard without a calendar row names the format it did before and keeps its bytes. A threshold
  on `temporal` is now accepted, and is not met when no calendar was scored; `ship` reads the same
  rows for its gate.
- `fluxsim verify` scores a date column's calendar against the pinned profile (ADR 0025 section 8).
  Each `calendar` entry of the profile is the line `calendar:<column>` for the emit whose expose is
  that table: the run's non-NULL values counted by month, ISO day of week and, for a TIMESTAMP, hour
  of week in UTC, each compared with the published `levelHistogram/1` by the total variation
  distance a level histogram is scored with (suppressed cells left out on both sides, a noisy
  histogram's margin widened as for a column statistic) within the tolerance a distance is written
  with, `0.10`. The line prints each histogram's distance and tolerance and fails the run when one
  is outside; the result document gains a `calendar` key. A published `hourOfWeek` of a DATE column,
  and a calendar of a hidden column or hidden table, are listed as `facts: not scored`, with the
  reason. A run whose profile publishes no calendar verifies byte for byte as before. `verify` and
  `ship` fail a run on a `calendar:<column>` line only for a column a `rates` entry shapes. A
  profile calendar on any other column (a root date that no `within` entry or duration sets, which
  `fluxsim init` lists as unused) is still computed and printed with its distances, marked `not
  gated: no rates entry shapes this column`; its scorecard rows keep their outcome, and the result's
  calendar line carries `"gated": false`. `fluxsim ship` no longer packs a run that `fluxsim verify`
  fails. It forms the rule, integrity, calendar and exposure lines with the functions `verify` forms
  them with and withholds (`FLX-8001`) every emit a failed line is about, naming each line as
  `verify` prints it (`run.rules`, `run.calendar`, `run.exposure`). The scorecard's `met` is false
  when any such line failed, so a scorecard never reads `met: true` beside a failed check, and a
  withheld ship's `--json` result carries that scorecard. `ship` also refuses (`FLX-2101`) a bundle
  that is not the run's, as `verify` does, and writes nothing.
- Profile format `1-3-0` gains two optional members, `tables.<id>.datePairs` and
  `relationships[].dates`: the whole days between two date columns of a table, or between a parent's
  and a child's, as a histogram or quantile and an `order` over `["after", "before", "same"]`, each
  read under the disclosure rules of a column statistic. An exact date-pair statistic or order grades the profile
  `P1`, with a reason that names the section; a section grades `P3` only when every statistic in it carries noise. The profile request gains format `1-1-0`,
  which asks for them (`datePairs` per table, `dates` per relationship); a request that asks for
  neither is still written as `1-0-0`, byte for byte as before.
- `fluxsim init` writes lifetimes, `within` entries and their targets from a profile's `datePairs`
  and relationship `dates`, and asks for those pairs in its request. It declares an order only where
  the profile shows it holds on at least 90 % of the rows where both dates are known
  (`ORDER_HOLDS_AT_LEAST`): a table's lifetime from the pair that holds on the most rows, oriented,
  with the pair's histogram cut at day 0 as its `duration`, the share that breaks the order as its
  `target` and `endPastWindow: kept` when the end column's published maximum lies after the window;
  a start-only lifetime for a parent date that a child is ordered after; and a `within` entry per
  relationship pair, with its `offset` and a target summing the share before the parent's start and
  after its end. Every published pair it does not use is recorded as unused with its reason. The
  profile request `fluxsim init` writes asks for the `calendar` of every date and timestamp column
  of every table, and for the `exposure` of every relationship, for each pair of the parent's date
  columns that its `datePairs` asks for and for each of the parent's date columns alone, up to the
  request format's bounds; a contract with no date column keeps a format 1-0-0 request, byte for
  byte. `fluxsim init` keeps an enforced `within` entry when the date column's declared range could
  leave a row with no value inside its parent's lifetime: it runs the plan's own check on the bundle
  it writes and widens that column's declared `range` (and, for a period, its end column's minimum)
  just enough to meet it, clipped to the run's time bounds, and says so in the used note of the
  statistic ("declared range widened to the parent's lifetime so every child date can lie inside
  it"), so the bundle plans, applies and verifies instead of init exiting 1 with `FLX-6204`.
  `fluxsim init` no longer writes a widened child date whose histogram `verify` refuses
  (`FLX-5037`): the widened column keeps its draw, loses the histogram property that cannot
  partition the new range, and, when that leaves the table no property to verify, the `within` entry
  is left out and recorded as unused with the reason.
- `fluxsim init` writes `exposure: true` on the first `within` entry over a relationship whose
  profile publishes an `exposure` for the lifetime it writes for the parent (the same start, the
  same end or none, both counts published, an active day above 0), and records every other published
  exposure as unused with its reason (ADR 0025 section 7). A profile without exposure members gives
  the bytes it gave before. `fluxsim init` no longer writes an exposure that its own bundle fails in
  `verify`: the exposure line now counts a run's active days over the profile's window clipped to
  the run's time bounds, and an exposure over a lifetime cut to its parent's lifetime that a trial
  run of the bundle scores outside its tolerance is left out and recorded as unused with the trial's
  numbers. An exposure no trial run can check (the run is refused, or forms no line for it) is
  left out too, with the reason, and the trial runs at a plain decimal scale `run` accepts.
  `fluxsim init` trials every exposure and every `rates` entry it writes, a root lifetime's
  included, and leaves out, with the trial's numbers, the ones the run does not reproduce. A trial
  whose plan holds more than 60000 rows, the rows a history projection derives included, is not run,
  and its items are left out with that reason.
- `fluxsim init` writes a `rates` entry (ADR 0025 section 7) for each date column a `within` entry
  or a duration it writes sets, when the profile publishes a `calendar` for that column: each
  published histogram is divided level by level by the number of times the level occurs inside the
  window `init` writes (the days of each month, the days of each weekday, the hours of each hour of
  the week), scaled so its largest weight is 1 and written to six significant digits; a suppressed
  level or one the window does not hold weighs 1. A noisy or withheld histogram, one with no usable
  weight, a DATE's `hourOfWeek`, and a calendar for a column no entry sets are recorded as unused
  with their reasons, and the ledger now lists published calendars. A profile without calendars
  gives the bundle `init` wrote before. `fluxsim init` writes the `month` and `hourOfWeek` rates of
  a timestamp column when the profile publishes `hourOfWeek`, and leaves `dayOfWeek` out with the
  reason "hourOfWeek already carries the weekday", so the weekday is counted once and the bundle
  passes its own `calendar:` verdict; a date column, or a profile without `hourOfWeek`, keeps
  `month` and `dayOfWeek`.
  A `rates` entry whose gated `calendar:` line a trial run of the bundle scores outside its
  tolerance, or forms no line for, is left out and recorded as unused with the trial's distances,
  and the column's calendar line is then printed and does not gate.
- `fluxsim init` writes a lifetime's `duration` as a dwell family when its date pair also publishes
  a histogram of the days grouped by a column of the table: one histogram per published group as
  `states`, the ungrouped histogram as `otherwise`, a withheld group or one with no day from 0 up
  left out and recorded. A pair with no usable duration now gives a lifetime with its start only,
  never an end drawn apart from its start, so `verify` no longer fails the lifetime's order on
  generated rows.
- Profile format 1-3-0 gains two optional members: `tables.<id>.calendar`, a timestamp column's
  known values counted by month, day of week and hour of week over fixed zero-padded levels, and
  `relationships[].exposure`, the children and the active days inside a stated window of a parent's
  lifetime columns, each count a `count/1` metric under the profile's disclosure rules. An exact calendar histogram
  or exposure member grades the profile `P1`, with a reason that names it, and the grade reads any member of a table,
  column or relationship it does not know as released without noise. The example profile
  `docs/spec/profile-1-3-example.json` counts only the months that its `min` and `max` span, so a bundle `init` writes
  from it passes `run --verify`. Request
  format 1-1-0 asks for them with `tables.<id>.calendar` and `relationships[].exposure`; a request
  that asks for none of the 1-1-0 members is still written as 1-0-0, byte for byte as before.
- `RelationReader.parent_row` names the row of a relationship's target that a foreign key
  took at a row, or none when the key is NULL. Every pick records its parent row in a bounded
  cache (ADR 0022 section 2), and a row not recorded is computed with the same draws. Internal
  machinery: no row and no digest changes.
- `RelationReader.parent_row` also answers for a relationship absorbed into a several-column
  key, from the part's index in the key's decoded point. Internal machinery: no row and no
  digest changes.
- `GeneratorPlan` has an optional `reads`, the plans of the exposes its paths reach, which
  puts each reached plan's `generatorDigest` in the plan document only when it is not empty;
  every existing plan document and digest is unchanged. `RelationReader.final_row` makes a
  row of such an expose exactly as its own pass writes it, with its rules, dependencies and
  `given` columns. Nothing sets `reads` yet.
- PROFILE-SPEC format `1-3-0` adds, all optional, a `references` section (the rows of a table
  the owner releases whole), a `groupBy` on a number column, `groupByLink` (a statistic grouped
  by a column of the row a relationship names; a `noise` block on one is refused with `FLX-5036` naming
  `<path>.noise`, since removing one row moves every row that links to it) and `per` (a statistic counted once per
  entity).
  Its schema is `docs/spec/profile-1-3.schema.json`; the schema of `1-2-0` is kept as published.
- EXPR-SPEC-2 section 8 says that a trait stable per entity is a contract `dependency` from the
  entity's key, and that a profile publishes its shares as a statistic `per` that key.
- `flux_stats.profile` reads profile format `1-3-0` and its `references` section, the rows of a
  table released whole, as `Profile.references` (a `ReferenceTable` per `exposeId`, empty for an
  earlier format). It refuses a cell that is not a string or null, a row of the wrong width,
  repeated column names, an unknown disclosure rule and a table beyond the bounds, with `FLX-5036`.
- `fluxsim init` passes over a statistic of profile format `1-3-0` that no rule reads yet (grouped
  by a linked row, grouped by a number column, or counted per entity) and lists it among the
  statistics it does not use, with the reason. The bundle it writes is the one written without it.
  `flux_stats.profile` reads those forms: `StatisticEntry.group_by_link` (a `LinkGrouping`) and
  `StatisticEntry.per`, and refuses a link to an unknown table or column, a link whose two keys
  differ in width, `groupBy` with `groupByLink`, `per` beside either, a `per` naming its own
  column or a column twice, and a group key that is not the canonical text of its value. A profile
  that holds `references` is no longer graded P3.
- Kernel 0.2.0 generates a rule that reads its parent's column through a link. A contract `derive`
  with `expr` over `<relationship>.<column>`, a FLUX-side `derive` that follows a chain of to-one
  relationships, and a difference form in days whose `k` and `x` read a link, hold the value the
  linked row ends with: its draw, its own rules and dependencies, and a column drawn `given`
  another. A NULL key gives NULL, and a column that declares a `nullFraction` keeps its own NULLs.
  The plan lists each rule's `paths` and each reading plan's `reads` (the digests of the plans it
  reaches) only when it has any, so every plan without such a rule keeps its bytes and digests.
  A cycle among the exposes that rules read through, a path into an expose the Simulation does not
  generate, a rule over a link that determines a key or foreign key, and a bounds form or a share
  below 100 % over a link stay `FLX-6210`, and so does every rule over a link on kernel 0.1.0, whose
  message now says that kernel 0.2.0 generates it. A column whose rule's whole value is a path is
  `copied` by `rule` in the coverage, and `verify` reads the rows of every expose a path crosses,
  and the bundle's own rules, when it scores a rule.
- `fluxsim init` declares an INT column as a categorical over its integer levels when the profile
  groups another column by it and lists at most 64 whole numbers of it (a `levelHistogram/1` or
  a `support/1`, each level canonical decimal text inside the contract's range), so the grouped
  column is drawn `given` it under the rules that apply to a categorical parent. A statistic
  grouped by a number column of the profile stays unused, with a reason that says a number
  column publishes bins, not levels. To score such a column, flux-stats and `verify` read a whole
  number of a categorical column as the category of its decimal text, as they read a boolean.
- `fluxsim init` draws a column a contract `dependency` sets from the profile's statistic counted
  per the `from` columns (profile format `1-3-0`, `per`), when those columns are a key of the
  table or a relationship's foreign key, in place of the statistic that counts rows, because the
  dependency draws once per key. The column then has no mean or histogram property, since a
  run's properties count rows and the statistic counts entities, and the bundle's choices say so.
  A statistic counted per entity of a column no such dependency sets stays unused, with the
  reason that a stable trait is a contract `dependency` from the entity key, to declare in the
  contract. `init` never writes the contract.
- Kernel 0.2.0 generates a FLUX-side `derive` whose value holds `ROW_NUMBER`, `RANK` or
  `DENSE_RANK` over the row's siblings (EXPR-SPEC-2 sections 5 and 6, ADR 0022 section 7).
  An expose with such a rule is made whole in each process that needs any of its rows: its
  cells, then the rule steps in order, each over every row before the next, so a window sees
  every sibling's final values, with the rows with a NULL link as one partition. The whole is
  kept per process for its plan and run, and a slice is cut from it, so `--jobs`, chunking and
  `--shard` give the same bytes; that costs one pass over the expose in each process that
  writes a slice of it. The other window functions stay `FLX-6210`, and kernel 0.1.0 refuses a
  window and says kernel 0.2.0 generates it. A plan with no window is generated as before.
- Kernel 0.2.0 generates `FIRST_VALUE`, `LAST_VALUE`, `LAG` and `LEAD` over siblings the same
  way as the ranks (EXPR-SPEC-2 section 5): `FIRST_VALUE` and `LAST_VALUE` over the whole
  partition, `LAG` and `LEAD` with a positive integer literal offset and a default literal, and an
  argument may read through a link of the sibling. The order must still be total (`FLX-6108`).
  Every FLUX-side window now generates on kernel 0.2.0.
- `fluxsim verify` checks each `sharedColumns` entry and each non-owner `sharedAttribute` member of a
  Simulation that declares `copies: true` as a copy through its link. A Simulation that does not has no copy
  line, scored or reported. Its line in the `rules` of the emit has the form `derive`, the origin `shared` and the
  copy's name; the covered rows are those whose link reaches a row, and a row holds when the column is the
  source's value. A copy the run made is enforced: one violating row fails the run. A copy the run did not
  make (a key or foreign key member, a relationship of the expose to itself) is
  reported as a share and fails nothing, read from the run's recorded plan. A copy whose parent expose the
  run does not emit is named in the module notes as one that cannot be checked, and it no longer hides the
  emit's other rules.
- A Simulation can give a relationship a condition under the new top-level namespace key `links`, a list of
  `{emit, relationship, when}` entries (`sentinels` and `weight` are refused in this version). Under kernel
  0.2.0 the plan gets a step, ordered with the rules, that sets the relationship's `fromColumns` to NULL on a
  row where the `when` predicate, over the emit's own columns, is not TRUE; the foreign key's own draws
  are unchanged on every row, the step runs before any copy, window partition or rule that reads the link,
  and a copy through the link reads NULL there. The entry is bound into the emit's `H` and left out of `G`, so a
  bundle that declares none keeps every digest and plan document. A read beyond the row is `FLX-6210`,
  a condition on an `inner` relationship, on one whose columns are a key or part of one, or on one another
  relationship implies is `FLX-3403`, and kernel 0.1.0 refuses the key with `FLX-3105`, naming the kernel.
- A `links` entry can declare `sentinels`, a mapping from a column its relationship copies (a
  `sharedColumns` column of it, a `sharedAttribute` copy through it, or a `derive` whose whole value is a path
  that starts with it) to the text of its sentinel. The text is read as the column's type and must fit it
  (`FLX-3105` otherwise). Under kernel 0.2.0, on a row whose path reaches no row (a NULL key, a key that matches
  nothing, a condition that cleared the link) the copy writes the sentinel instead of NULL; a row whose path
  reaches a row whose value is NULL keeps NULL, and so does a row whose own value is NULL under NULLs first. A
  rule's document records the sentinel only when declared, and kernel 0.1.0 refuses the key as for a condition.
  `fluxsim verify` now covers a copy with the rows whose link reaches a row, as the copy line was documented to,
  so a row with no link, which holds NULL or its sentinel, no longer counts for or against it.
- `fluxsim verify` checks each conditional link and each declared sentinel as a line of the emit's `rules`, of
  form `check` and origin `bundle`. `link:<relationship>` covers the rows whose link reaches a row and holds
  where the condition is TRUE; `sentinel:<relationship>.<column>` covers the rows whose path reaches no row
  and holds where the column is the sentinel. Both are enforced when the run generated them, so one violating
  row fails the run, and a conditional link whose parent expose the run does not emit is named in the notes as
  one that cannot be checked.
- A Simulation can declare a bridge table under the new top-level namespace key `bridges`, a list of
  `{emit, relationships: [a, b]}`: two distinct relationships of one emitted expose. Under kernel 0.2.0 the
  two are laid out together as one key of two parts, the point `permute/2(k, rows_a * rows_b, rowIndex)` decoded
  in mixed radix with `a` first, `k` the layout key of the label `("sim", sim_id, "gen", exposeId, "pair", a, b)`,
  so no pair repeats and each side names a row its parent holds, and a copy through either side works. The key
  is read and refused like `links` (`FLX-3105`) and bound into the emit's `H`, so a bundle that declares none
  keeps every digest. More rows than pairs, a `nullFraction` on either side's first column, a side that is
  `one_to_one`, whose columns are a key, that is already part of a key or that another relationship implies, a
  `links` condition on a side, and one relationship in two bridges are `FLX-3403`; kernel 0.1.0 refuses the key
  with `FLX-3105`. `fluxsim verify` adds the line `bridge:<a>,<b>` for each bridge, covering every row and
  holding where the row's pair occurs once; it is enforced.
- An emit's block may declare `reference: true`, and kernel 0.2.0 then makes the expose from the
  rows the pinned profile publishes for it (profile format `1-3-0`, `references`): one row per
  published row in published order, each cell read as its contract column's type, and no draw, so
  its bytes do not depend on the seed. The block carries no other key, the Simulation pins a
  profile that holds the expose, and kernel 0.1.0 refuses it (`FLX-3105`). Every contract column
  is published, every cell fits, every key is unique and never NULL, and a relationship points at
  a reference expose that holds the keys it uses (`FLX-3403`). A foreign key into it picks a row as
  any foreign key does, and a `declared` pick takes the row whose key equals the drawn level, a
  level that is no key being refused at plan time (`FLX-3403`). A published `0` is accepted in a `DECIMAL(p,p)`
  column such as a rate or a fraction, which has no integer digit. A column with a FLUID `sensitivity`
  that sets a minimum grade is refused (`FLX-4005`), since the expose is released whole;
  `EVIDENCE.md` lists each reference expose as released outside the run's guarantee. `plan.json`
  records the published rows, so `apply --run-id` and `verify` need no profile for them, and
  `verify` checks that the output equals them. A bundle with no reference expose plans, runs and
  digests as before. See [Publish a catalogue whole](docs/how-to/publish-a-catalogue.md).
- Kernel 0.2.0 draws a column given a column of a linked row: `given: <relationship>.<column>` with
  `levelWeightsGiven` or `binWeightsGiven` keyed by that column's levels, as `given` keys them for a
  column of the same row. The level a row draws given is the level of the parent's final value at
  the parent row the relationship names, so an order line's price can follow the price of the
  product it names. The cell is drawn on its own path at the index it always takes, so no seed-tree
  path is added and every other draw is the byte it was. It is `FLX-3402` at plan time unless the
  relationship is a to-one one that reaches a row on every row (its first column declares no
  `nullFraction`), no rule sets its columns, the parent column is a categorical drawn from its own
  declared levels with no `nullFraction`, the `to` column of a contract dependency, or a column of a
  reference expose, no `derive` or check rule sets it, and the weight tables name exactly its
  levels; a path of two links, a list of given columns that holds a path and kernel 0.1.0 are
  refused too. The plan lists the plan it reads, only when it has such a column, and the column
  path leaves such a plan to the per-row path.
- `fluxsim verify` checks a property grouped by a link: `groupBy: <relationship>.<column>` groups the
  property's column by a column of the row a to-one relationship of the expose names. Each row of the
  emit is joined to the row of the relationship's target that its key columns name, in the target's
  emitted rows, and that row's value is the group key; a row whose link reaches no row has no group
  and is never compared. The column is declared in `fidelity.columns` under the same dotted name with
  its `support`, and the reference is the profile's statistic of format 1-3-0 grouped by the same
  link (`groupByLink`), where a profile that holds no such statistic is `FLX-5037`. `ship` compares
  the same way; a committed slice and `--sample`, which hold one emit's rows, refuse such a property.
  An existing bundle declares none, so its rows, digests and verdicts are unchanged. See
  [Draw a column given another](docs/how-to/draw-a-column-given-another.md).
- `fluxsim init` writes a catalogue and the rows that follow it from a profile of format 1-3-0. A
  table the profile publishes whole under `references` is written as `reference: true` with no
  fidelity block. A column whose statistic is grouped by a linked row (`groupByLink`) is drawn
  `given: <relationship>.<column>` with the grouped counts as `levelWeightsGiven` or
  `binWeightsGiven`, and scored by a property grouped by the same link, when the contract
  declares one relationship over the grouping's columns, the foreign key reaches a row on every
  row, no rule sets the column and the parent column is text drawn from its own levels or a
  column of a reference expose; otherwise the statistic is listed as unused with the reason the
  generator would refuse it for. A foreign key into a reference expose declares the levels its
  `levelHistogram/1` counts over the catalogue's keys, and one counted over other values draws
  a catalogue row uniformly.
- A `links` entry's `weight` names a number column of the relationship's target, and the
  relationship's parent row is then picked by the weights of the parent's final rows (kernel
  0.2.0): the first row `i` with `u < T_i`, `u` one `uniform53` at the draw index the uniform
  pick takes and `T_i` the exact integer thresholds of the running weights, a NULL weighing zero.
  A weight that names no number column, or sits on a one-to-one or key relationship, a declared
  pick, a bridge side or a reference expose is `FLX-3403`, as is a negative weight or weights
  that total zero (at plan time for a reference parent, at the first pick for any other). A
  plan with such a pick is generated on the per-row path. An existing bundle declares none, so
  its rows, digests and verdicts are unchanged.
- A Simulation that declares `copies: true` (the top-level key
  `extensions['com.agentics.flux/1'].copies`, whose only value is `true`, anything else `FLX-3105`)
  has kernel 0.2.0 generate a relationship's `sharedColumns`. Each listed column is the copy
  `derive: <column>` with `expr: <relationship>.<column>` and no `when`, on every row: a row holds the
  value the row its link names ends with, and a row whose key is NULL holds NULL. Without the key
  nothing changes, under either kernel: the declaration stays listed as declared and not generated,
  and every plan, row and digest keeps its bytes, which a contract that already declared
  `sharedColumns` needs to replay a kernel 0.2.0 plan written before (KERNEL-SPEC-2 section 12). The
  key is bound into `H` of each emit that lists something to copy, only when declared, and kernel
  0.1.0 refuses it (`FLX-3105`, naming the kernel). A column that is a key or a foreign key of the
  copying expose stays listed, now with its reason, and a column another source also sets (a
  `derive`, a dependency, a FLUX-side rule, a mapping) is `FLX-6203`. The copy is named in the
  coverage and `column-provenance.json` by its relationship and column
  (`semantics.relationships.<relationship>.sharedColumns.<column>`), `fluxsim verify` scores it as a
  rule of origin `shared`, and `fluxsim init` writes `copies: true` for a contract that declares a
  `sharedColumns` or a `sharedAttribute`, and no draw for a copied column. The text of `plan`'s
  `--strict-coverage` help and of `FLX-3305` names what each kernel leaves out.
- With `copies: true`, kernel 0.2.0 generates a column's `sharedAttribute`. The members of an attribute
  (columns of exposes of one contract that carry it) are read together: the owner is the member every
  other member reaches by following relationships, on exactly one path, and keeps its own draw, and
  every other member is a copy of the owner's column along that path, named by the attribute. A member
  holds the owner's value on every row whose path reaches an owner row and NULL elsewhere. No owner,
  two paths to it, and a path through an expose the Simulation does not generate are `FLX-6210`,
  naming the attribute and its members, and a member that is a key or a foreign key stays listed as
  declared and not generated, with its reason. `fluxsim verify` scores each copy as a rule of origin
  `shared`, the coverage names it by its attribute (`contract.sharedAttribute.<attribute>`), and
  `fluxsim init` writes no draw for a member that copies. Without `copies: true` a bundle that
  declares `sharedAttribute` keeps every plan and digest it had.
- A column that a rule over a link determines (a copy from `sharedColumns` or `sharedAttribute`, or a
  contract or FLUX-side `derive` over a path), whose rule allows no violating row (no band, or a
  band of zero violations), and that declares a `nullFraction` above zero is `FLX-6204` at plan time
  under kernel 0.2.0, in every run, naming the emit, the column and the rule. The column's own NULLs
  come first and would violate the rule, which `fluxsim verify` counts, so `plan`, `apply` and
  `verify` agree; drop the `nullFraction`, or give the rule a `rows` band that admits the NULLs,
  which then keep coming first.
  A bundle that declares no such column is unchanged.
- Every sink refuses an option named like a credential (`FLX-3508`) and a URL target that
  carries user information, a query or a fragment (`FLX-3509`) before any sink runs, and a
  writer's error is reported scrubbed of URL credentials and of the values of credential
  environment variables, without the writer's traceback (ADR 0031 section 5); the working
  directory variable `PWD` is not read as a credential, so a path in an error stays readable.
- `flux_engine.generators` lists generator plugin entry points without importing them, resolves
  a declared plugin to exactly one entry point of a pinned distribution installed where its
  code is, and loads it only after those checks (`FLX-3114` to `FLX-3118`, ADR 0032 section 3);
  `fluxsim plugins` and its `--json` list them, marked `editable` or `outside an installation
  directory`. A generator plugin's options refuse a credential-shaped value (a URL with user
  information or a signature, an access key id, a private key block), and a key ending in `-env`
  is allowed for plugin options as for sink options.
- `fluxsim story --run-id RUN --emit EXPOSE --key VALUE` tells one entity's history from a
  committed run: the rows that link to it and the rows it links to, to `--depth` hops and at
  most `--limit` rows, in time order, read only from streams that match the receipt's
  `outputDigest`, with control and bidirectional characters escaped (ADR 0031 section 3). It
  starts from every row that matches `--key` and says how many matched on its first line, the
  entity's own rows come first, and every row carries `hop` and `relationship` (the relationship
  it was reached by, null at hop 0), in the text lines and in the `--json` rows. Under `--json`
  a refusal is the usual envelope with exit code 1: an unknown run id is `FLX-2109`, an expose
  the run does not emit is `FLX-2111`, and a key that matches no row or is malformed is
  `FLX-2121`; a mistyped column in `--key` is named, with the columns the expose has.
- `EVIDENCE.md` gains a Population section after Fidelity that charts each scored histogram
  property, the profile's shares against the run's, as Mermaid `xychart-beta` text with the
  same numbers in a table; titles and labels are cut to a safe character set, and
  `scorecard.json` keeps its bytes (ADR 0031 section 1). It draws a children-per-parent histogram,
  the profile's bins as bars and the run's as a line, for every `childrenPerParent` property the
  scorecard scores; its "left out" line counts every scored property it did not draw against the
  scorecard's own total and names a left-out property outside its tolerance with its distance and
  tolerance. A level or column name in the data that holds a word the report reserves is printed
  as `cell N` or `column`, as the Provenance section withholds a name, so `ship` is not refused
  with `FLX-8030`; the data keeps the real name.
- The `parquet` and `arrow-ipc` sinks take an `s3://`, `gs://`, `az://` or `abfs://` target and
  upload their files with obstore, from the new `[publish]` extra (pyiceberg, deltalake,
  obstore and the ADBC driver manager), with credentials and endpoints taken only from the
  environment; a bucket or prefix that could leave its place is refused (`FLX-3510`, ADR 0031
  section 4). The `delivered` line names the real key directory once, and a failed upload or
  setup names the settings to check for its scheme (`AWS_*` and `AWS_ALLOW_HTTP`, `GOOGLE_*`,
  `AZURE_*`), never their values; an Azure target with no account fails before the run starts.
  When a sink fails after the run was written, `fluxsim run` and `fluxsim apply` say the run was
  kept and print the `fluxsim apply --run-id ... --sink ...` command that publishes it again,
  with credentials removed from each `--sink` and `--sink-opt` value. `FLX-3505` covers object
  stores and says objects can stay behind without a manifest. A target written as a URL that is not an object store
  URL (`file://`, `memory://`, `ftp://`) is refused up front with `FLX-3504`, before any row is generated and without
  leaving a directory behind; a local directory is given as a plain path.
- A bundle may declare generator plugins under the namespace key `generators` (kernel 0.2.0
  only): a pinned entry point, distribution and version, a grade of `P4` (a differentially
  private model, with its account and model digest) or `P5` (a learned model with no account),
  and its reproducibility. The run's grade is the weakest of the profile's and every plugin's,
  and the governance gate checks it at `plan` before any plugin code would load; `P5` is below
  every sensitivity floor (ADR 0032 sections 2 and 4, amending ADR 0020).
- `--sink iceberg:CATALOG/NAMESPACE` and `--sink delta:URL-OR-DIRECTORY` write one Iceberg or
  Delta Lake table per stream through pyiceberg and deltalake (`[publish]`), with `mode` the
  only option, a table named by a tuple so a dotted `exposeId` stays one name, and credentials
  and catalogue configuration only from the environment and the home directory; a
  `.pyiceberg.yaml` in a current directory that is neither the home directory nor
  `PYICEBERG_HOME` is refused (`FLX-3511`, ADR 0031 sections 4 and 5).
- `--allow-generator NAME` on `plan`, `run`, `apply` and `replay` lets a generator plugin the
  bundle declares be imported; without it the command is refused (`FLX-3119`) before anything
  is imported, and the plugin's statement must equal its declaration (`FLX-3120`, ADR 0032
  section 3). `FLX-3119` says that only the person running `fluxsim` decides whether a plugin
  runs, after reviewing it, and that an agent stops and asks them, naming the plugin.
- A generator plugin generates the columns of its expose that the engine does not derive, once
  per expose and `--shard` range, from a seed of its own (KERNEL-SPEC-2 section 6.3); the
  engine checks each value against its column and the contract's checks (`FLX-3121`), renders
  every line itself, and refuses at `validate` the constructs a plugin expose cannot combine
  with yet (ADR 0032 section 5). A bundle with no plugin keeps every digest.
- A bundle that declares `generators` is planned with a stage always and applied from it only:
  `plan --no-stage` (`FLX-3122`) and an `apply --run-id` with no usable stage, another
  `--simulation-id` or `--zone`, or `--strict-coverage` (`FLX-3123`) are refused. `plan.json`
  records each plugin's reproducibility and the engine-measured environment digest, `replay`
  generates again, into a scratch directory and never over the stored run, only for `bytes`, or
  `environment` in the same environment with an install that is not editable, and otherwise is
  refused (`FLX-3123`) saying the bytes are stored and it verified nothing; whether a run's
  plugin bytes are stored is decided from the bundle's declaration, and a `plan.json` whose
  `generators` record differs from it is refused by `apply`, `replay` and `ship`; and
  `EVIDENCE.md` says which exposes were stored (ADR 0032 section 6). `run`, `apply` (with or
  without `--run-id`) and the Python facade never ask a plugin again, or write over the run
  directory, when the run is already committed: the stored output is kept, one line says so,
  and `--verify`, `--ship` and `--sink` go on against it. `apply --run-id RUN_ID --sink`
  delivers a committed plugin run from its files, which is how a failed delivery is retried. A
  committed run whose files no longer match its receipt is refused (`FLX-2110`), never generated
  again, and `FLX-3123` gives a working remedy for every cause it keeps.
- Generator plugin, sink and `fluxsim story` refusals quote any text that comes from a bundle,
  a contract, a run directory or installed metadata, an editable plugin's module must lie under
  the source directory its install records (`FLX-3117`), and `apply --run-id --shard` of a run
  with stored plugin bytes is refused (`FLX-3123`).

### Changed

- An S3, GCS or Azure object store target with no explicit credentials is now refused before the run with `FLX-3505`, and nothing is contacted, unless you pass `--sink-opt instance-identity=true`. Before, the store's credential chain could ask the cloud's instance metadata service. This is a behaviour change for anyone who relies on an instance or workload role (an EC2, ECS or pod role, an Azure managed identity, a GCE service account): add the option and the run behaves as it did. The `parquet`, `arrow-ipc` and `delta` sinks accept it. The `adbc` sink and Iceberg catalogues are unchanged.
- flux-stats and `fluxsim verify` read a whole number of a categorical column as the category of its
  decimal text (`7`, `-3`), in every format, as they read a boolean (`flux_stats.reading.category`,
  and the readers of the shape flags and of the decoded rows). 0.9.0 refused it with `FLX-5005`
  (`value class 'int'`), so a property that read an `INT` column drawn over a few integer levels, such as
  a `support` or a `levelHistogram`, failed `fluxsim verify`, and the shape of the column was not read.
  The same property now compares. A run made before reads the same rows, and its `runDigest` and
  its golden baseline do not change: the reproducibility check compares the digest and no verdict.
  Any other class that is not a string, a boolean or a whole number still refuses.
- A name with a dot that is exactly a column of the expose is that column and never a link, wherever a
  declaration reads a dotted path: `given`, a `fidelity.columns` key for a column of a linked row, a
  property's `groupBy`, and what `fluxsim init` writes for them, so a column named `tier.code` keeps the
  meaning it had in 0.9.0 when a link form `<relationship>.<column>` is read beside it. A dotted name is a
  link only when no column of the expose has that exact name and its first part names a relationship the
  contract declares. `fluxsim init` lists a link grouping as unused,
  with that reason, when the name it would write is the name of a column of the child.
- A sink factory's own error that is not an engine error is reported as `FLX-3504`, scrubbed,
  instead of reaching the caller unchanged, and an ADBC option named like a credential, such as
  `db.password`, is refused with `FLX-3508` rather than `FLX-3504`.
- flux-stats refuses a `noise` block on a statistic that has `per` and on every statistic of a table's
  `history` (`FLX-5036`): one changed row can move an entity between two cells, and the reader charges a
  noisy statistic a sensitivity of 1.
- The grade of a run reads `history` too: its statistics are exact, so a profile that holds one is graded `P1` with a
  reason that names the history, and its account does not charge them. A table, column or member name from the
  profile never forges a heading, a table row or a comment in a grade reason of `EVIDENCE.md`: such a name is quoted,
  or shown as withheld when it is not plain text.
- The engine requires `flux-stats>=0.10,<0.11`, where 0.9.0 required `>=0.9,<0.10`. flux-stats 0.10.0 is built and
  released from the same tag.
- Release tags are annotated and not signed, and the release's GitHub attestations prove which workflow built the
  files. `docs/RELEASING.md` says how to check one with `gh attestation verify`.
- The profile text reader refuses a document nested more than 128 levels with `FLX-5036`, on every Python. It used to rely on `json.loads` raising `RecursionError`, which Python 3.14 no longer does for a deeply nested array, so the same text was refused on 3.11 to 3.13 and read on 3.14.

### Fixed
- `fluxsim verify` and `fluxsim ship` refuse a run directory whose `receipt.json` names a simulation id or an
  expose id that is not an identifier (`FLX-2112`), before a path is built from it. A `simulationId` such as
  `../../../victim` made `verify --update-golden` write its baseline to a file outside `golden/`, and an expose id
  with a separator named an emit, seam attestation or fidelity file outside the run directory. A run that
  `fluxsim apply` wrote never holds either, because the bundle's schemas pin both ids to the identifier grammar, so
  no run made before is refused and no digest or golden baseline moves.
- The profile reader checks the share of every pairing of a noise mechanism and a measure, where it checked two before
  (a Gaussian under zero-concentrated DP and a Laplace under approximate DP). A Laplace under zero-concentrated DP must
  state a rho of at least `(1 / scale)^2 / 2`, and a Gaussian or discrete Gaussian under approximate DP a delta above
  zero and an epsilon of at least `rho + 2 sqrt(rho ln(1 / delta))` with `rho = 1 / (2 scale^2)`, computed in
  fixed precision decimals rounded up (Bun and Steinke 2016, Propositions 1.3 and 1.4). A profile that stated a loss far
  below what its noise spends, a Gaussian of scale 0.001 stated as epsilon 0.0001 and delta 0 for instance, was read and
  graded `P3`; it is now refused with `FLX-5036`. A tighter stated share than the reader can confirm is refused, so the
  check fails closed: a tight but valid approximate-DP statement may be refused, and zero-concentrated DP is the
  measure to state such a release under.
- The register note of `EVIDENCE.md` says what the register counts, as section 2 of the parameter register
  specification names it: the numbers under `spec` in the documents the run reads and the numbers at the positions the
  Simulation's `com.agentics.flux/1` namespace names, but not seeds, a sweep, `encoding` and `budget`, or the
  namespace's own declarations of how rows relate and fall in time. It read "this run reads N declared numbers", which
  said more than the register counts.
- `--sink adbc:...` with `uri-env=VAR` shows its target as `driver:$VAR` in the `delivered` line, errors,
  receipts and the envelope, where it printed the variable's value.
- An ADBC `uri` with a credential named query parameter (`sig`, `sas`, `X-Amz-Signature`, `access_token`) is
  refused as an inline password is (`FLX-3504`, pass it through `uri-env`), and an option key is read as a
  credential whatever its separators and case: `db.accesskey` is refused with `FLX-3508`, like `db.access-key`.
  The refusal covers every connection string form: `//user:PW@host` and `user:PW@account/db`, pairs in a query
  split on `?`, `&` or `;`, a fragment such as `#access_token=...`, a libpq `password='...'` string and an ODBC
  `PWD=...;` string. Sink targets are printed and stored only as a label of their non-secret parts (the `delivered`
  line, the `FLX-3505` re-publish command, receipts, errors): a URL keeps its scheme, host, port and path (a host
  that is not a plain name, a port that is not digits and a path holding `%`, `=`, `@` or `;` are shown as `…`, and
  a `/` before the last `@` leaves `scheme://…`), a connection string its `host`, `database` and similar pairs with
  a count of the rest, a local path is shown whole only for a sink that writes a directory, and anything else,
  an ADBC `uri` or a `db.*` value that is no URL included, a short digest, so a secret in a form the refusal misses
  is never echoed. A message a library wrote is cleaned of a known string in its percent-encoded and quoted forms
  too, and an option's validation error names the option, never its value. Plugin and sink option names `secretaccesskey`, `authkey`,
  `passphrase`, `authorization` and `bearer`, and plugin values that are a `Bearer` token, a JWT, a `password=`
  pair, `//user:PW@host`, a PGP private key block or an AWS access key id in lower case or with the `A3T`, `ABIA` or
  `ACCA` prefix, are refused too.
- `fluxsim init --profile` no longer writes a `marginalHistogram` property over a column the profile gives only
  order statistics, such as a timestamp's `min` and `max`, when the table has a check the profile can score: that
  property could only be refused by `verify --profile` (`FLX-5037`), so a bundle `init` wrote failed its own verify.
  The table's one check is then the assumed `mean` of a number column whose `mean/1` the profile publishes, which
  `init` counts as scorable. A table with no such column gets `properties: []` instead (see the empty property list
  below).
- A fidelity block may list no property: `properties: []` is a table with nothing to score, where an empty list was
  refused with `FLX-5034` before (a missing section, or one that is not a list, still is, and a block with no empty list
  reads and digests as it did). `verify` reports such a table as not scored, in its fidelity line, in the scorecard's
  table line and in `EVIDENCE.md`, and never as passed or within tolerance: no score forms from it, so it meets no
  threshold or `minCredibility`. When the pinned profile publishes a statistic a property of that table could be scored
  against, `verify` prints a note naming it and still exits 0. `fluxsim init --profile` writes the empty list for a
  table whose columns the profile gives only order statistics, such as a timestamp's `min` and `max`, keeps the ranges
  and lifetimes in the block, and says the table has nothing to verify. It writes no property the profile has no
  statistic to score, for any table, so a bundle it wrote now passes its own `run --verify` where it failed with
  `FLX-5037` before: a table that would have kept an assumed `mean` or a histogram the profile cannot answer, such as
  the orders table of a profile with no `mean/1`, or the keys-only table of a history, gets the empty list, and the
  report names what was left out under `leftOut` of the table, with the reason.

### Known issues

These are logged for the next release.

- The release job installs its dependencies before it attests the build, and does not pin them with hashes.
- `fluxsim verify` does not yet compare the receipt's simulation id with the plan's.
- `recorded_grade` reads a forged P0 grade for a pinned run.
- A P3 profile can hold the group keys of a number `groupBy` and `groupByLink`, and an exact `sampleSize` band, under `publicStructure`.
- A calibrated register entry does not carry the digest of the profile it was fitted to.
- `fluxsim plan` on an already committed plugin run still asks the plugin for rows, and writes only the generation time to `plan.json`.
- A file added to a committed run's directory is not caught by the receipt check of `verify` and `ship`.
- Under `--json`, a `story` refusal also prints its message on stderr, and only the `FLX-2109` envelope carries `artifacts.code`.
- Two `uri-env` deliveries that use the same variable name share one key in `sink-receipts.json`.
- The note about too few child rows below `--scale 1` is given even when scale 1 fails the same way, and never under a `parentWhen`.
- `apply --run-id` on a bundle edited after its run was made reports the run as kept and exits 0; a delivery from it is still refused.
- A generator plugin whose import or factory raises ends in an uncoded crash message, and `FLX-3118` does not name a missing module.
- A plugin expose read by an aggregate or a `parentWhen`, an `allocation: exact` column of a plugin and an `options` integer above 2^53 pass `validate` and are refused by `plan` with a message that names nothing useful.
- `validate` still says valid for some bundles that `plan` refuses (key allocation, `nullFraction` givens, zero declared rows, counted layout arithmetic, an overlay that names an unknown table).
- An `abfs://container@account.dfs.core.windows.net/prefix` target is refused as naming no usable bucket.
- Object uploads cannot be tuned, an endpoint that never answers takes about 3 minutes before `FLX-3505`, and a failed upload leaves data objects without a manifest.
- When `apply --sink` fails partway, the message names neither the failing stream nor how many streams were delivered.
- `story --depth` keeps looping after the frontier is empty, so a very large depth costs time in proportion to it.
- Population labels turn every non-ASCII character into `_`, so labels such as 東京 and 大阪 read the same.
- A link sentinel of a string column that is not in NFC form makes `verify` refuse a correct run.
- A period end's `nullFraction` is met only under open parents, so the share generated can be lower than declared.
- `calibrate --fit` leaves its `.patch.json` behind when a held-out profile is refused after the fit, and the calibration search never evaluates its start point.
- `forecast make` registers item by item, so a conflict (`FLX-7007`) on one item leaves the items before it registered while the message says nothing was written.
- `accuracy register` accepts an `interval_low` above `interval_high`, and `forecast score` does not compare `--observed-at` with the sealed horizon end.
- A shaped counted layout costs about 390 MB per million parents and, like a windowed table, is rebuilt in every `--jobs` worker.
- `lifetimes` and `within` cost about 2 ms per child row at plan time.
- A counted plan replays only on engine 0.10 and later, though kernel 0.2.0 is unchanged.
- A few messages read roughly ("1 children", "1 bins", a Python list in `FLX-3403`, some validation errors with no key path), and a few documentation pages and skills lag the engine (the seam fidelity key list, the `verify` help for `counts:` lines).
- A T-SQL `YEAR(0)` in a consumer query fails at runtime, and the query is refused safely.
- The parameter register does not count the numbers of namespace keys outside `emits`, such as `counts`, `history`, `lifetimes` and `conditions`, as its specification now says.
- Some dialect spellings of a consumer query stay refused with `FLX-3622`: T-SQL `DATEDIFF` with `GETDATE()`, BigQuery `DATE_TRUNC(x, WEEK)` and Snowflake `LEN`.
- Weekday and week parts of a consumer query are refused outside the duckdb dialect, rather than mapped between dialects.
- Generator plugins are unsandboxed user code, and `--allow-generator` is the only gate.
- The `adbc` sink and Iceberg catalogues take their settings from the user's own configuration, and the rule against metadata endpoints does not cover them.
- `init` leaves out an exposure when customers still open at the end of the profile's window are not drawn as open, so the bundle holds fewer exposures than the profile publishes.
- The trial run `init` makes does not allow for its own sample size, so a large bundle can lose a `rates` entry that the full run would pass.
- Planning a bundle whose time bounds pass the year 9999 raises a plain `ValueError` rather than an `FLX` code.
- A fidelity property that `init` leaves out is reported in its output and in `--json`, not in the register's `unused` list.

## 0.9.0 - 2026-11-22

What 0.9.0 does not reach, first:

- **16 jobs are not 8 times faster than one.** The speedup target of 8 times at 16 jobs is not
  met. Planning the related-star fixture's `store_sales` at 400,000 rows with `--no-stage`, best
  of five, on a shared 16-core macOS arm64 machine at a load average of 7 to 30, with Python
  3.13.14 and numpy 2.4.6: kernel 0.1.0 takes 64.48 s on one job and 8.73 s on 16, 7.39 times
  faster, and kernel 0.2.0, the default from this release, takes 3.27 s on one job and 1.27 s on
  16, 2.58 times faster. About 1.2 s of start-up and compile time does not shrink with the number
  of jobs, and it is most of a kernel 0.2.0 run. The machine was not idle, so these are not the
  figures of an idle one.
- **`verify --jobs` does not speed up a run whose rows sit in one emit.** On a world of 462,865
  rows in which one emit holds 90 % of them, `verify --jobs 4` took 1.67 s and `--jobs 1` took
  1.36 s. Each emit is verified in one worker, so a large emit gets no help from the others, and
  starting the pool costs more than the other emits save. Rows, verdicts and every scorecard byte
  are the same for any number of jobs.
- **One test depends on the order tests run in.**
  `tests/stages/test_parallel.py::test_workers_spawn_where_there_is_no_forkserver` sets
  `sys.platform` to `win32` before the standard library has imported `multiprocessing.reduction`,
  and fails with `No module named '_winapi'` when no earlier test of its process has imported
  it, as when it is run alone. The gates run the file in order and pass. The defect is in the
  test, not in the engine.
- **Four CodeQL alerts are open on main.** The rule is `py/overly-permissive-file`, at the calls
  that create a file with mode 0o666 in `flux_engine/safeio.py` (two) and
  `flux_engine/accuracy/_entries.py` (two). The mode is left to the process's umask, so the files
  are not writable by group or others under the usual umask of 022, and are writable by everyone
  under a umask of 0. The engine does not set the mode itself. The alerts have been open since
  2026-11-19.

### Added

- `--timings` on `plan`, `apply` and `run` prints where the time went (load, compile,
  simulate, each emit, framing, digests, attestation, writes) and adds it to the `--json`
  envelope. The numbers are written to no plan, receipt, digest or run file.
- `--scale F` on `plan`, `apply` (fresh plan) and `run` multiplies every emit's rows, the `records`
  bounds of its fidelity block and the span of every integer or decimal key column that declares a
  range. A table built from the run's events keeps the rows its events give it, and its summary line
  says so (`--scale leaves a table built from events as it is`) when the scale is not 1. `F = 1`
  keeps every digest; any other value is recorded in `plan.json` as `scale`, and `apply` and
  `replay` read it back. `F` is a plain decimal above 0 and at most 1000000 (`FLX-3405`: "a scale is
  above 0 and at most 1000000"). `--json` carries the code in `error.code`, and the message points
  to its catalog entry with a `more:` line, as for every catalogued refusal. Below 1, a key column's
  bin edges are cut by the rule that cuts its range end and every edge is held to the new end; a
  scale that leaves a key column no value, or fewer values than its bins, is refused as `FLX-3405`
  naming `--scale` and the column. A key that a scale leaves fewer values than rows is refused as
  `FLX-3403` with a note that names `--scale` and which way to move it: below 1 a key over two or
  more key columns loses values faster than rows, and above 1 a key with no column that grows with
  the rows falls short. Kernel 0.2.0 only. `fluxsim run --help` shows an example.
- `--shard I/N` on `apply` makes the I-th of N contiguous shares of every emit's rows and writes
  `emits/<exposeId>.shard-I-of-N.ndjson` and `shard-I-of-N.json`. The shares joined in order are the
  bytes of one run's stream. A share writes no run digest and no receipt, so a joined set of shares
  is not a run: check a split run by applying it whole and comparing its streams with the joined
  shares, or by verifying the whole run. The share files stay in the run directory beside the whole
  streams, and a share's summary line labels its counts as the share's own
  (`(this share: date_dim: 912 rows; ...)`). `verify` and `ship` on a run directory that holds only
  shares say so and say to apply without `--shard` (`FLX-2109`), and `--shard` with `--sink` says to
  apply the run whole, without `--shard`: a sink takes a run, and joined shares are not one. `I` is
  1 to `N` (`FLX-3404`), carried into `error.code` and pointed to by the `more:` line in the same
  way. `plan --shard` and `run --shard` say that `--shard` belongs to `apply`: a flag that a command
  beside the one typed takes is named with that command, in the message and under `--json`. Kernel
  0.2.0 only. `fluxsim apply --help` shows an example.
- `fluxsim apply` takes `--sink` and `--sink-opt`, as `run` does. With `--run-id` it writes the sink
  from the run directory's files after digesting each stream and comparing it with the receipt. The
  Parquet and Arrow IPC sinks write an integer column at the width its contract names (`tinyint`,
  `smallint`, `integer`, `bigint` and their aliases; a bare `INT` stays an int64), a decimal at its
  precision and scale, and the receipt records the Parquet writer and its version.
  `fluxsim apply --help` shows a `--sink parquet:` example.
- `verify` reads the run's emits in parallel with `--jobs N` (or `FLUX_JOBS`): each emit
  is decoded, checked for row conformance, compared with the profile and counted for
  shape in one worker, and the results are joined in the order of the emits, so the
  verdicts and every byte of the scorecard are the same for any number. `verify` is
  now a sequence of named steps, one function each, which a new leg or a new dimension
  of the scorecard joins without reading the rest.
- The Simulation's `scorecard` block takes `shape: { maxFlags: n }` (SCORECARD-SPEC.md §4
  and §6), the most shape flags a run may show over every column of every emit. Past it
  `verify` fails and the scorecard's `met` is false, and `ship` withholds each emit with a
  flagged column (the check `scorecard.shape`). It is opt-in: without the key the flags
  inform and withhold nothing, and the plan holds the bytes it did. The limit is recorded in
  `plan.json` as `scorecard.shape`.
- `verify` checks every rule of every emit on the run's rows, the contract's and the
  bundle's own, and reports each as the share that holds, `satisfied` of `total` rows it
  covers (`derive`, `check` and `dependency`). A rule with a band fails the run outside it,
  and so does a rule the engine enforces; the share of any other rule is reported. A
  bundle that declares no rule adds nothing to `verify`.
- `verify` checks every relationship the contract declares on the run's rows, as four shares that
  hold: each child key is found in its parent, parent keys are unique, nulls appear only where
  `joinType: left` allows them, and a `one_to_one` parent has at most one child. One broken key
  shows as a share under 100 % and fails the run. Keys are read as they are decoded, whatever they
  are: a negative key and a key near 1e13 are counted over dense codes of the parent and child keys
  together, and give the shares the row path gives, and a table with no rows (`rows: 0`) that a
  relationship reads counts as empty columns.
- Scorecard format 1-3-0: the `invariants` dimension scores each fact, a rule of an emit,
  against the share the profile measured (`1 - |profile share - run share|`, within the fact's
  tolerance), and `crossTable` scores the referential integrity of every declared
  relationship. A fact the profile gave no share for is censored. A scorecard with neither
  keeps format 1-2-0 and its bytes, and a threshold on `invariants` or `crossTable` is
  accepted without a declared property.
- ADR 0018: module facts are declared in the FLUX bundle, under the Simulation's
  `extensions['com.agentics.flux/1']`, never in the FLUID contract. A profile
  request tells the profiler what to measure.
- `fluxsim init --contract C` with no profile writes the profile request: the statistics, column
  metrics and fact shares a profiler must measure for that contract
  (`docs/spec/PROFILE-REQUEST-SPEC.md`). `init` then runs a second time with `--profile`. The file
  starts with two comment lines that name what it is and its format, lists each table's columns in
  name order, and sits beside the directory `init` was given, named after it, however the directory
  is spelled (`init .` and `init ..` too). It is created readable and writable by its owner only.
  flux-stats gains `flux_stats.request`, which takes the text of a document (the caller opens the
  file) and reads it exactly and within bounds (`FLX-5038`); the change is additive. `init` applies
  the reader's own rules before it writes, and refuses, as `FLX-5038` naming the table, column or
  fact, a name the reader would refuse: a separator other than U+0020, a control character, more
  than 512 characters, a duplicate. `_schemaURL` is compared as a string, and no JSON Schema
  document is published for it.
- Profile format 1-2-0, read beside 1-0-0 and 1-1-0, adds the `invariants` section: for
  each declared fact, the rows that do and do not satisfy it, as one `levelHistogram/1`
  over `false` and `true`. A profile of an earlier format keeps its bytes and its digest.
  flux-stats reads it additively (`InvariantEntry`, `Profile.invariants`).
- A Simulation can declare facts under its namespace's `facts` key: the rules of an emit,
  each with an optional tolerance (`{emit, rule, tolerance}`). A fact with a tolerance is
  part of the run's fidelity predicate, so it is bound into `H` before any row is drawn. `G`
  leaves it out, and a bundle that declares no fact keeps every digest.
- ADR 0003 is amended for an opt-in noise mode. A profile may carry marginals released under
  differential privacy, and a run built from them carries that release's guarantee, as stated
  by the profiler, for the stated unit of privacy, as post-processing of it; the engine checks the
  accounting, not that noise was applied. The amendment lists what is not covered:
  a statistic released without noise, hand-written bundle parameters, a unit larger than the
  stated one, and any other release of the same data.
- ADR 0019 decides one privacy budget per profile release, split across the statistics the
  profile request asks for. Rho adds under zero-concentrated DP, and epsilon and delta add
  under basic composition. The engine checks that the parts add up to no more than the stated
  total and refuses a profile whose parts exceed it.
- Profile format 1-2-0 can state that a profile was released under differential privacy
  (PROFILE-SPEC.md sections 3a and 5a). A `privacy` block holds the measure (approximate DP or
  zero-concentrated DP), the total privacy loss and the unit of privacy, an expose id, with OpenDP's
  vocabulary as words only. A count statistic can carry a `noise` block, its mechanism (Gaussian,
  discrete Gaussian or Laplace), scale and share of the budget, and write its `noisyCounts` as
  decimal strings. A table can carry `cliques`, the joint noisy counts of two or more categorical
  columns, which must agree on the columns they share. The reader refuses (`FLX-5036`) a release
  whose parts add up to more than its total (rho adds, and epsilon and delta add), a share below
  what its mechanism spends on a count table (sensitivity 1: rho at least `1 / (2 scale^2)`, epsilon
  at least `1 / scale` for Laplace), a noisy statistic outside the unit's expose, and cliques that
  disagree, naming them. The block may declare `publicStructure`, `true` or `false` (any other
  present value is refused, as the profile schema refuses it), that levels, bin edges and
  `sampleSize` bands were chosen without the data. A noisy group reads as a point estimate that is
  made a distribution by one exact rule, and a clique answers the one- and two-way level histograms
  of its columns. A document with none of it reads as it did.
- `fluxsim init` reads a noisy statistic of a profile released under differential privacy as a
  point estimate with a variance. The noisy counts become a distribution by one exact rule
  (projected onto the non-negative vectors that add up to their noisy total, then normalised, as
  whole counts that add up to the estimated records), a table with no `rowCount` takes its rows
  from the larger estimate of the records, a register citation of a noisy cell points at the
  profile's `noisyCounts`, and the output and the ledger record each statistic's mechanism,
  scale and per-cell variance. The spread of a foreign key laid out from a relationship's children
  per parent now cites that histogram in the register, as a number that rests on the profile.
- `fluxsim init` compiles the noisy cliques of a profile into a junction tree: the maximum
  spanning forest of the cliques by the columns they share (the Chow-Liu forest is its
  degree-one case), refused when the cliques lack the running intersection property, naming
  them. The root is the clique with the most columns, the first by name among equals, and the
  walk and the order do not depend on the order the profile lists the cliques in. Each column is
  written drawn given its separator, its weights the point estimate of the clique's noisy counts,
  and the run is scored on the level histograms the cliques answer. ADR 0021 records the rule and the
  Private-PGM receipts. A clique that needs a column drawn given several columns is
  refused until the generator reads one.
- A column can be drawn given several columns. `given` may be a list of two or more names, and
  `levelWeightsGiven` or `binWeightsGiven` then nests one mapping per given column, keyed by the
  combination of their levels. The column path of kernel 0.2.0 searches each row's uniform in the
  cumulative table of its combination, and the per-row path is the oracle it is tested against.
  The draw is on the column's own seed path, so no path is added and no kernel version moves:
  every existing plan, digest and golden is unchanged, and a run has the same bytes on every
  platform and for any `--jobs`. A list of one name is refused, so is one of more than 8, a cycle
  through any parent is refused, the register counts every weight of a nested table, and
  `fluxsim init` now writes a clique of three or more columns this way.
- `verify` and `verify --sample` widen the tolerance of a property compared with a noisy statistic by
  a bound derived from the statistic's noise variance (SCORECARD-SPEC.md section 9): `w = sqrt(m) *
  (sqrt(m v) + sqrt(10 v)) / T + m / (2 K)` for `m` cells of variance `v`, noisy values adding up
  to `T` and whole counts over `K` records, roots rounded up in exact integers. A column drawn from a
  clique and compared with another noisy statistic of its own widens by both noises. A run whose rows match the profile passes at least 95
  of 100 noise seeds (100 of 100 measured, against 14 of 100 unwidened). The scorecard row of such a
  property carries `noise` (the mechanism, the cell variance and the widening), and a scorecard that holds one
  names format 1-3-0. An exact reference is compared as before.
  `tests/fixtures/private-telco` is a profile released under differential privacy that `init` compiles,
  the run draws and `verify` scores within its noise-derived tolerances, with its rows pinned by their
  sha256 for every platform and any `--jobs`.
- `EVIDENCE.md` has a seventh section, "Privacy Grade", between "Fidelity" and "Column Provenance"
  (ADR 0020). A run has one grade, read from the profile its Simulation pins and from nothing the
  bundle says about itself: P0 assumed (no profile pinned, every parameter declared by hand; the engine
  read no data and cannot confirm that none shaped the numbers), P1 checked (a profile of aggregates
  under output checks, no formal guarantee) or P3 differentially private marginals (the profile states
  one release under differential privacy, declares `publicStructure`, and holds only noisy statistics:
  no row count, no metric, no exact statistic, no pair, period, relationship, query or fact section).
  P4 is reserved and P2 unassigned. A profile that is not P3 is P1, and the section lists why. For P3
  it states the guarantee as the profile's own ("the engine checks that the stated shares add up, not
  that noise was applied") in the terms NIST SP 800-226 asks for: the unit of privacy, the privacy
  loss (epsilon and delta, or rho) and the accounting. A grade for each column is a later refinement.
  Any `EVIDENCE.md` shipped before this section is unchanged.
- A column's FLUID `sensitivity` (`exposes[].contract.schema[].sensitivity`) sets the minimum
  privacy grade of the run (ADR 0020). `pii`, `phi`, `restricted`, `pseudonymized` and `tokenized`
  require P3 or stronger (P0, no data read, also meets it), `confidential` and `internal` require P1
  or stronger, and every other label allows any pattern. Each column's minimum is compared with the
  run's one grade. `plan` refuses a run with a column below its minimum, `FLX-4005`, in the
  governance gate beside the sovereignty check (`FLX-4001`), before any row is drawn and before
  anything is written. A plan that pins a profile records its grade (`privacyGrade`), and `apply` (a
  fresh plan, `apply --run-id`, and so `replay`) and `ship` enforce the minimum again: from the
  recorded grade, and for a plan that pins a profile and records none, from P1. A Simulation may
  raise a floor under `extensions['com.agentics.flux/1'].privacy.minimumGrade` and never lower one:
  a lowered floor, a label FLUID does not define and the unassigned P2 are `FLX-3105`. The "Privacy
  Grade" table of `EVIDENCE.md` lists every column with its sensitivity, its minimum and whether the
  run meets it. The `FLX-4005` message names up to ten columns below their minimum and then "and N
  more", and ends with what leads out: release every statistic of the profile under noise and run
  `init` again with that profile, write the bundle by hand without a profile (a run that pins none
  grades P0), or correct the label. `fluxsim init` says so before `plan` does. With no profile, when
  a column's sensitivity sets a floor above what a profile of exact statistics grades (`pii` needs
  P3), the request step prints a `grade:` line naming each such column, its label and its minimum,
  and that `plan` refuses the bundle (`FLX-4005`) unless the profile releases every statistic under
  noise. With `--profile`, it warns in a `grade:` line and in the `grade` artifact when the
  profile's grade is below the floor a labelled column sets, and prints no `next:` run command that
  `plan` would refuse.

### Changed

- Kernel 0.2.0 is the default for new plans (ADR 0010, amended). A plan made with no
  `--kernel` now draws on counter-based streams, so every new plan's digests change, and
  the goldens of the sets that plan with the default move with their GOLDEN-CHANGELOG rows.
  A recorded plan, a run directory and an evidence pack replay on the kernel they name, to
  the digests they had, and `fluxsim plan --kernel 0.1.0` plans on the first kernel.
  KERNEL-SPEC-2 now says that a seed path only an opt-in declaration reads is additive.
- `fluxsim plan` stages its execution under the run directory (`.stage/`) and
  `fluxsim apply --run-id` commits it after checking the plan, the bundle's bytes and every staged
  file, so planning and applying cost one generation instead of two (ADR 0015). `plan --no-stage`
  keeps the plan that writes only `plan.json`. A staged file that is a link, a path that leaves the
  run directory, bytes that no longer match the record, and an emit entry of `stage.json` whose
  `source`, `rows` or `processes` is not what `apply` reads are refused (`FLX-2120`) before anything
  is written, and the message ends with what to do: delete the run's `.stage` directory and apply
  again, or plan again. `plan.json`, every digest and every run file are unchanged.
- A run starts one pool of worker processes for all its emits, not one per emit.
  The pool starts from a forkserver on POSIX with the engine already loaded (spawn
  elsewhere), each worker receives every plan once through the pool's initializer,
  and the slices of the emits that are worth workers are submitted together. The
  workers hand back framed lines and keep the rows, which nothing downstream reads
  (`EmitOutcome.rows` is empty for an emit made by worker processes), and the run
  works out the trace's component digests in one pass instead of five. Rows,
  lines and digests are the same for any `--jobs`.
- Kernel 0.2.0 draws a column given another on the column path. Each row's uniform is searched in
  the cumulative table of its parent's level, so a plan whose profile-driven bundle writes `given`
  no longer takes the per-row path whole. The rows are the rows the per-row path draws. A level name
  that holds a NUL character is refused where the bundle is read (`FLX-3402`), in `levels`,
  `support.values`, `levelWeightsGiven` and `binWeightsGiven`: a numpy string array drops a trailing
  NUL, so two parent levels that differed only by one would be a single key on the column path and
  two on the per-row path.
- Kernel 0.2.0 sets a contract's `derive` rules on scaled integers where the rule's
  numbers are whole units at their columns' scales and every result fits an int64:
  `+`, `-`, `*`, comparisons, `ROUND` in both modes, `COALESCE`, `CASE`, `IN`,
  `BETWEEN` and the NULL rules of each. A dependency draws once per distinct key.
  Division, dates and anything the evaluator does not take stay on the exact
  per-row path, rule by rule, and so do results that would leave int64. Every row
  and every digest is unchanged.
- `flux_engine.seam.emit.frame_rows` renders and frames a slice a column at a time:
  levels, dates and booleans through a lookup table of each distinct value, integers
  and decimals (at their scale) by formatting, then each line is its tokens joined.
  The lines are the bytes `row_line(render_row(row))` writes, and a slice it does
  not take, or that the row renderer refuses anything of, is rendered row by row so
  the refusal is the same. `EmitWriter.write_all` uses it when no sink reads a
  rendered row.
- `verify` decodes each emit once. The lines are parsed in one call, and each column
  becomes exact integers: decimals as units at their scale, dates as days, instants
  as milliseconds, categories as level codes. The properties the profile is compared
  on (mean, histogram, quantile with or without bins, level histogram, support) and
  the shape counts are formed from those arrays with numpy, with the integers exact
  and no sum allowed to wrap. A cell the fast reading does not take is read by the
  row reader as before, so every verdict, refusal and scorecard byte is unchanged.
- The rule shares, the referential-integrity checks and the `invariants` and `crossTable`
  dimensions read the columns `verify` decoded for each emit, in the emit's own worker, and
  join the emits in their order, so the shares and every scorecard byte are the same for any
  `--jobs`. A key or an emit the decoded reader does not take is read by the row path.
- `verify --sample` estimates marginal histograms and quantiles with bins as well as
  means, with the cluster ratio estimator and its 95 % interval. A histogram's bins
  are shares of the group's records, and the two bounds the intervals put on the total
  variation distance decide it against its margin; a binned quantile is decided by the
  two shares its rank test reads. A sample of every block gives the full comparison's
  own answer. Quantiles without bins, level histograms and supports are still named as
  not estimated.
- A boolean reads as the category `"false"` or `"true"`, in flux-stats and in the shape
  flags. A `BOOL` column could not be checked before: its cells were refused as a value of
  class `bool` (`FLX-5005`), and a `support` or `levelHistogram` over it, or its shape
  flags, were not read. A boolean is still no number.
- The engine requires flux-stats as a range, the line it is tested with
  (`flux-stats>=X.Y,<X.Z`), in place of one exact release. flux-stats is versioned by its
  own format and API (ADR 0009, amended), so an environment can hold the engine and a later
  release of that line, and the engine and forge-cli's profiler can share one. One tag still
  releases both distributions. The release guard now checks that the requirement is a plain
  range with a floor and a ceiling that admits the flux-stats version in the tree, where it
  checked that three strings agreed.

### Fixed

- `fluxsim validate` refuses a column whose bins leave its declared range (`FLX-3402`). A last bin
  closed at an edge above `range.max` drew that edge on about 7 % of rows, on both kernels. It also
  refuses a range or bin edge a contract's integer width cannot hold (`smallint`, `integer`,
  `bigint` and their aliases; a bare `INT` names no width), and a count is held to the width, on
  kernel 0.2.0's column path as on the per-row path: a `smallint` or `tinyint` with a mean at or
  past its width no longer draws values outside it. A DATE or TIMESTAMP range or bin outside
  `timeBounds` is reported as a warning.
- `fluxsim init` keeps what it writes inside those rules: a histogram or a rule
  that leaves one grid value in the last bin no longer writes a half-step edge
  past the range (the bin joins the one before it, as an assumption), bins of a
  date or timestamp column are cut at the run's time window, and a published
  value beyond a column's integer width is not declared.
- Every reader of a JSON-lines file ends a line at a newline and nowhere else. The writers
  emit U+2028, U+2029 and U+0085 raw inside a string, and `str.splitlines` ended a line at each,
  so a level holding one made `fluxsim verify` reject a correct run ("line N is not JSON"),
  read a ledger as tampered (`FLX-2110`), made `ship` refuse (`FLX-8001`) and a committed slice
  read as `FLX-5035`. The sampled and the full readers split the same way, so a sample counts
  the same records.
- `fluxsim verify` and `fluxsim ship` refuse an emit that is not UTF-8 text with a code (a
  problem with the rows, `FLX-8001`), and a committed slice that is not UTF-8 is `FLX-5035`;
  both stopped with an uncaught `UnicodeDecodeError`.
- `plan.json`, `receipt.json` and `run-digest.json` that are truncated, not UTF-8 or not a
  JSON object are refused by code, naming the file and what to do, by `apply`, `verify`,
  `ship` and `deliver` (`FLX-2102` for the plan, `FLX-2109` for the receipt, `FLX-2110` for
  the run digest). They stopped with `JSONDecodeError` or `AttributeError`.
- `verify` and `ship` no longer call a refused property "not within the declared margin": a refused
  property was never compared, and the line reads `refused, not compared (FLX-5037)` with the code
  of its refusal. The `FLX-5037` message now names which of `groupBy`, `bins`, `levels` or `level`
  the profile lacks, as its page says. A `verify` that fails only on refusals carries the first
  refusal's code, so `--json` `error.code` is filled and the `more: fluxsim explain` line prints.
- `fluxsim ship` withheld output says why. It renders a refusal as `FLX-5037: <reason>`, where it
  printed a Python dict, and calls a property that a refusal is about "refused", where it read
  "outside the declared margin" with a margin nothing had compared. Its last line,
  `FLX-8001: withheld orders`, and `--json` `error.message` carry the first check that failed, what
  to do about it and how many more there are; the reasons list above it is unchanged. The `FLX-8001`
  page says what to do.
- `fluxsim run ... --verify --ship` prints the `parameters: N declared ...` line once. It
  appeared after plan, again under verify, and a third time after ship; each command still prints
  it when run alone.
- `FLX-2112` says what a run id is: "--run-id is 16 lowercase hex characters, as `fluxsim plan`
  prints", where it printed `run_id='deadbeef'` and not the shape expected.
- `FLX-2101` from `fluxsim verify` prints the resolved path of the bundle ("this run was not
  produced from /work/bundle"), where `verify .` ended "not produced from .".

## 0.8.0 - 2026-11-19

- `fluxsim init` reads `quantile/2`, the binned quantile `fluid profile` publishes
  by default: each group is two points of a number, date or timestamp column's
  distribution, and the bins are laid over them. A withheld `min` or `max` beyond
  such a point is closed by a maximum-entropy tail with the published mean, or by
  the next bin of the profile's ladder, and each is an assumption. A published
  `distinctCount` is checked against the bins' span.
- `fluxsim init --contract --profile` keeps a ledger of the profile (ADR 0014):
  every statistic and metric, by its JSON Pointer, is used, unused with the
  reason no rule reads it, or withheld. The command prints the counts and every
  unused statistic, and the Simulation lists the unused ones under
  `extensions['com.agentics.flux/1'].unused`, beside the register. `--json`
  carries the whole ledger and the gaps.
- Parameter register format 1-2-0 (PARAMETER-REGISTER-SPEC section 1.1): a
  Simulation may list the statistics of its pinned profile that no number rests
  on, each with its reason. `plan` reads each citation in the profile
  (`FLX-3113`), the record carries the list, the `parameters:` line counts it,
  and `EVIDENCE.md` names each one under "What Was Not Proven". A register that
  lists none keeps its format 1-0-0 or 1-1-0 record, bytes and digest.
- `fluxsim init --strict` writes nothing, and exits 1, when a statistic of the
  profile is unused or an assumption stands in for something the profile did
  not publish, a gap. `--allow POINTER`, repeatable, accepts the
  findings at or below a profile pointer or a Simulation pointer, and one that
  accepts nothing is refused too.

- `fluxsim init` never draws a column as one value unless its profile shows one
  (ADR 0014). A lone published `min` or `max` is a bound: with a mean it is
  filled by the distribution of largest entropy from it, a geometric tilt over
  bins found in exact fractions, whose mean as drawn is the published one; with
  `distinctCount` alone, that many grid values from it. A mean with no spread
  and no bound is filled from 0 on its side. A column with nothing published,
  or with values beyond what a row carries, is a placeholder spread rather than
  0 on every row, and a number foreign key with no spread of its own is drawn
  over its parent's keys, never under one parent.
- A declared level that a level histogram does not list, and a withheld cell,
  share what the published counts leave of the group's `k`; a cell withheld as
  small takes no more than half the minimum cell. The 0.7.0 rule, the mean of
  the published cells, holds only when the group publishes no `k`. A histogram
  whose levels are a subset of the contract's `enum` now weighs the draw, and the
  message names the levels it did not list.

- `fluxsim init` reads grouped statistics (ADR 0014 section 4). A level or
  marginal histogram grouped by a categorical column is a two-way table; each
  is scored by its mutual information, and the Chow-Liu forest under the
  generator's rules decides which column is drawn `given` which. The child
  declares `levelWeightsGiven` or `binWeightsGiven` from the group counts, a
  withheld cell filled from its group's `k`, and a grouped property the run is
  scored on. A grouping the forest leaves out is unused in the ledger, with the
  reason. `calibrate.structure.spanning_forest` is the selection step of
  `suggest_tree`, callable with scores of the caller's own.
- A categorical column is written with no assumed `nullFraction`, and none for a
  published null count of zero: an absent one draws no null, and a declared one
  kept the column from being drawn on (`FLX-3402`).

- `fluxsim init` reads a profile's `relationships` (ADR 0014 section 5). For a
  one-column number foreign key the contract declares, the classes of a
  children-per-parent histogram are laid over the parent's key range, each a
  share of the keys equal to its share of the parents (the Largest Remainder
  Method) and weighted by its parents times their mean number of children, the
  class of none at 0; the open class's mean is solved from the relationship's
  mean. With a histogram of the foreign key's own values the classes are laid
  inside each of its bins, so both hold. A mean alone leaves the spread even.
  The approximation is documented: about `e^-m` more parents of a class of mean
  `m` receive no child.

- `fluxsim init` never draws a column a contract `derive` sets, and never gives
  it its own profiled range, which made `verify` refuse the run (`FLX-5005`)
  once a property read the column (ADR 0014 section 6). Its range is the exact
  bounds of the rule over the ranges of the columns it reads, an interval in
  fractions over the expression's syntax tree (`+`, `-`, `*`, `/` away from
  zero, `ROUND`, `COALESCE`, `CASE`), or its published histogram's edges when
  they hold those bounds, widened to the column's own published `min` and `max`
  when they lie beyond, since the check reads those against the range too; its
  published mean becomes a property the rule's values are scored on. Bounds
  pass down a chain of rules, and a guarded `derive` leaves its column drawn.
- A column a contract `dependency` sets gets no `mean` property from `fluxsim
  init`: the run draws it once for each value of the columns it follows, so
  its mean rests on those few draws, and a tenth of the mean is no margin.
- A DATE column is spelled one way. Its fidelity `range` and `bins` can be
  `YYYY-MM-DD` (a whole number of days since 1970-01-01 still works), where a
  fidelity block that spelled them as dates was refused at `fluxsim validate`
  with `FLX-5022`. `verify` reads the column's rows as dates, so a value
  outside its range is refused as it is for an INT. A DATE column bounded by
  RFC 3339 instants reads them as before, as a timestamp column in
  milliseconds, so a block a profiler declares with instants still reads.
- A profile holds a DATE column as a timestamp in milliseconds, and `verify
  --profile` now scores a mean, a marginal histogram and a quantile over it
  against that profile, where it refused every such property with `FLX-5037`.
  The check converts the profile's numbers to days exactly and refuses one that
  is not a whole day. The shape flags read a `YYYY-MM-DD` value against a
  profile's timestamp column. No profile format, digest or golden baseline
  changes.
- `fluxsim init` spells a DATE column's bounds `YYYY-MM-DD`, and a DATE column
  now carries the properties a number or a timestamp does, scored against the
  profile's dates.
- The scorecard states how much of the contract its score speaks for. Per table
  and for the run, `coverage` counts the contract's columns that carry at least
  one scored property, and the relationships the contract declares (the child
  expose's `semantics.relationships`, FLUID 0.7.7) that the profile constrains:
  its `relationships` list holds an entry for that parent and child with at
  least one published statistic. No property scores children per parent yet, so
  a relationship is counted as constrained, not scored. The overall line of
  `verify`, `ship` and `EVIDENCE.md` prints it with the score, for example
  `scorecard: overall 0.93 against profile sha256:... (covers 12 of 20 columns, 0 of 3 relationships)`,
  and each table's line ends with its own counts. A table with no fidelity
  block records no contract, so it is left out of the run's coverage and the
  line says how many tables are.
- The `scorecard` block of a Simulation may floor the coverage:
  `coverage: {columns: "0.8", relationships: "0.5"}`. A run below a floor is
  withheld as a score below a threshold is, and the plan records the floors
  beside the thresholds as `coverage.columns` and `coverage.relationships`.
  A plan whose Simulation declares none keeps its bytes and its `planDigest`.
- The scorecard record is format 1-2-0, which adds `coverage`. Its schema is
  `docs/spec/scorecard-1-2.schema.json`; `docs/spec/scorecard-1.schema.json`
  stays as published for the documents of formats 1-0-0 and 1-1-0, and a test
  pins its bytes. No digest of a bundle, a plan or a golden moves.
- `fluxsim plan` names what a bundle declares and the run does not
  generate. Three declarations are accepted and were drawn as if absent: a
  relationship's `sharedColumns` (and a column's `sharedAttribute`), a `check`
  that determines no column (a contract `check` with no `generates` setting, or
  a FLUX-side `check`), and a `check` that reads another row through a
  relationship. `plan` names each per expose after the coverage lines and in a
  `declared_not_generated` artifact, the evidence report lists them under "What
  Was Not Proven", and `--strict-coverage`, or `strictCoverage: true` in the
  Simulation's extensions, refuses the run before any row exists with the new
  `FLX-3305`, which says what is not generated and what to do. `ship` works the
  list out again from the bundle, so no plan, record or digest of any bundle
  moves.
- Migration: a Simulation with `strictCoverage: true` (or a run with
  `--strict-coverage`) whose contract has a `check` with no `generates`
  setting, `sharedColumns`, `sharedAttribute` or a check over a link planned
  before and is now refused with `FLX-3305`. Drop strict coverage, or the
  declaration, or set `generates` on the check.
- `e2e/roundtrip` is a local round trip against a generated truth, run by hand with no
  cloud. It draws three related business-to-business tables from a contract and
  a bundle it knows, profiles them with `fluid profile`, writes a bundle back
  with `fluxsim init --contract --profile`, runs it with `--verify`, and judges
  the copy against the truth: the scorecard and its coverage, a k-marginal
  score, childless and top 1 % shares per relationship, grouped shares and
  Cramér's V, the contract derives, init's unused statistics and any `CONSTANT`
  shape flag. Each target prints PASS or FAIL, and `--record` appends one
  line to a committed `history.jsonl`. It is its own uv project and no CI job
  runs it.
- `fluxsim init` keeps a column inside the range its contract declares: a
  `validationRules` entry of type `range` (`between A and B`, or `>=`, `>`, `<=`,
  `<` joined by `and`) bounds the bins, the levels and the maximum-entropy tail of a
  drawn number column (the check's range and a property's bins keep the profile's
  edges), and a column the profile publishes nothing for is drawn
  evenly over it instead of a placeholder. A range that leaves the profile no weight is
  drawn evenly within what it leaves, one that leaves a single grid value gives that
  value, and one that lies wholly outside the profile's values is drawn evenly over the
  range, each statistic the draw had read then unused with that reason. A range the
  column's type cannot hold keeps the placeholder and says so.
- `fluxsim init` reads a key's own statistics: with its `min` or `max` withheld the
  keys are centred on the published mean, a `count` or `distinctCount` equal to the
  rows is checked as one value per row, and a published mean, `min`, `max` or `quantile/2`
  is checked against the even layout of the keys, unused with the reason when it
  disagrees. The checks run on the span the bundle ends with, after the foreign keys
  that reference a key have widened it.
- `fluxsim init` reads the statistics of a foreign key that a relationship gives a
  spread: its binned quantiles cut the parent's keys when it has no histogram, its mean
  is read from `sum` and `count` and a `mean/1` that agrees, and a published `min` or
  `max` is checked against the parent's key span.
- `fluxsim init` checks the level histogram of a column that another is drawn given
  against the sizes of the groups its weights come from, so it is used when they agree
  and unused with the differing counts when they do not.
- `fluxsim init` checks each binned quantile a profile publishes for a column a contract
  `derive` sets against the range the rule gives: the quantile is used when the bin that
  holds it overlaps that range and unused with the reason when it lies outside. It also
  checks a published `distinctCount` of that column against the grid values the range holds.
  A column under a range its contract declares is not clipped: the rule's values are, and
  an assumption says so when they can pass it. A quantile's bin is checked against the
  range the rule gives and the contract's range together.
- `fluxsim init` no longer fails on a foreign key whose binned quantile has one cut: it
  bounds no bucket, so the keys are laid out as without it and the statistic is unused.
- `fluxsim init` reads the binned quantiles of a number foreign key that has no relationship
  in the profile, like any other number column's, and checks a level histogram of a column
  drawn given another against the sums of the groups it is drawn from. Both statistics were
  left unused.
- A contract's texts take `ADD_DAYS`, `ADD_MONTHS` and `ADD_YEARS`, with
  flux-expr/3's meaning, parser, checker, evaluator and canonical text (a month or
  year move clamps the day, and a result outside 0001 to 9999 is NULL), so a
  contract `derive` such as `ADD_DAYS(issued_on, 30)` generates on every row and
  its check holds. `EXTRACT` and `||` stay flux-expr/3's, `FLX-6103` in a
  contract's text, and a FLUX-side flux-expr/2 text still refuses all of them. A
  derived date's bounds follow the move.

## 0.7.0 - 2026-11-19

flux-stats exports the read of a FLUX bundle that the engine takes its digests
over, so forge-cli's profiler can read a Simulation the way the engine does,
and that read is now bounded. A quantile can be published as the bin that
holds it, so a profile can answer a quantile property on a continuous column.
A bundle within the bounds reads to the same documents as before, a profile
that ran before compares as it did, and no digest or golden moves. The engine
now needs flux-spec 0.5.4, which reads a bundle's files as UTF-8 whatever the
locale, as the engine's own pre-reads of them do.

### Added

- `docs/spec/profile-1-0.schema.json` keeps the profile schema of format 1-0-0, unchanged, beside format
  1-1-0 (`docs/spec/profile-1.schema.json`), as the parameter register keeps both of its formats. A profile
  written before this release names the 1-0-0 `$id` in its `_schemaURL`, so that id still resolves.

- FLUX reads FLUX-side rules from a bundle, at `extensions["com.agentics.flux/1"].emits[<exposeId>].rules`
  (a new per-emit key, EXPR-SPEC-2 §1), and generates from the `derive` rules among them whose reads stay
  in the row, in flux-expr/2 or flux-expr/3 (ADR 0011 step 1, ADR 0013). Their ids are unique across a
  Simulation's emits (`FLX-6201`), a column has one source (`FLX-6203`), and the columns of the contract's rules and the
  FLUX-side rules are set in one order (`FLX-6208`), so a calendar's day of the month, first day of the
  month, same day a year back and quarter name follow the date. A FLUX-side rule that reads `previous`, a
  path, children or siblings, and a FLUX-side `check` that would generate, are `FLX-6210`. Coverage names
  such a column's source `bundle.rules.<ids>`, and the plan records each rule with its origin and language.
  A bundle that declares no FLUX-side rule keeps every byte and digest.
- FLUX generates a contract's one-way `dependency` (ADR 0011 step 2, EXPR-SPEC-2 section 8): each key gets its
  `to` values once, on a stream keyed by the key, and every row of the key copies them, whatever the slicing or
  `--jobs`, under kernel `0.1.0` and `0.2.0`. A `to` column that is a single foreign key draws the foreign key's own
  statistics on that stream and takes the parent's nearest key, so it always names a row the parent holds. A
  dependency with `bothWays` or a band with a lower bound above zero, a `to` column that is a key, a composite or
  one-to-one foreign key, an identifier, a column drawn `given` another or one with no draw that is not a foreign
  key, a column another is drawn `given`, and an emit with no `fidelity` block are `FLX-6210`; a column another
  rule also determines is `FLX-6203`, and a cycle through rules and dependencies is `FLX-6208`. The band decides a
  `to` column's NULLs. No band or zero violations draw them per key, so a key's rows agree. An upper bound draws
  them per row, on NULL rows: a share of the covered rows the plan reads off the band, so that every column keeps
  its declared null fraction while the share of rows the NULLs make violate stays four standard deviations inside
  the band, as on a source whose NULLs fall on the same lines; an emit with no declared row count takes the fewest
  violating rows for a `percent` band, and a `rows` band there, or any upper bound in a strict run, is `FLX-6204`
  until the emit declares its `rows`. A band below what the column with the most NULLs can give alone, or below
  zero, is `FLX-6204` in every run, and so, in a strict run, is one that leaves less than the four deviations above
  it. A dependency none of whose `to` columns declares a NULL takes no NULL rows, whatever its band. The plan records
  the share as the dependency's `nullRows`. Coverage names such a column `derived` by `dependency`, with the source `contract.invariants.<id>`,
  and the plan records each dependency with its id, `from`, `to` and origin. `fluxsim validate` builds the
  generator plan of an emit whose rules determine columns, so it refuses what `plan` refuses about those columns.
  A bundle with no dependency keeps every byte and digest.
- The model FLUX checks rule texts against now knows which exposes have versions, so a contract text whose
  path crosses a relationship into an expose with a validity window is `FLX-6106`, as RFC-data-rules.md
  section 2.2 and EXPR-SPEC-2 section 3 say. It used to pass, because the model left versions out.
- Kernel `0.2.0` runs beside kernel `0.1.0` (ADR 0010, step 3;
  docs/spec/KERNEL-SPEC-2.md). `fluxsim plan --kernel 0.2.0` plans a run under
  it, and `apply`, `replay`, `verify` and `ship` run the kernel the plan names.
  Its streams are Philox4x64-10, keyed by a path with its ordinals left out and
  counted by those ordinals, a draw index and an attempt. A bounded draw takes
  Lemire's test on the draw's own attempts, and `poisson` searches integer
  thresholds of kernel `0.1.0`'s sums. The truncated normal and the exponential
  are binary64, every operation written out and none fused. Generated
  identifiers and `permute/2`'s round function come from Philox, and key layouts
  are labelled `flux-key/2`. `flux_engine.core.kernel2` holds it, and
  `tests/kernel2/test_engine_conformance.py` holds it to the vector files. A
  process that flushes subnormal results to zero is refused before a kernel
  `0.2.0` run draws anything (`FLX-5050`). Kernel `0.1.0` stays the default and
  byte-identical: none of its digests or goldens moves. The new golden set
  `tests/golden/related-star-v2/`, and the determinism manifest's new `run2.*`
  and `kernel2.*` digests, each have a `GOLDEN-CHANGELOG.md` row.
- `flux-expr/3`, the expression language of FLUX-side rules with a date part, date
  arithmetic and string concatenation (ADR 0013, accepted, and EXPR-SPEC-3). It is
  flux-expr/2 plus `EXTRACT(YEAR|MONTH|DAY FROM d)`, `ADD_DAYS`, `ADD_MONTHS` and
  `ADD_YEARS` (a month or year move clamps the day, and a result outside 0001 to
  9999 is NULL), and `a || b` over strings and integers (a NULL operand gives NULL).
  `flux_engine.expr2.parse` takes `language="flux-expr/3"`, and a text that names no
  language is flux-expr/2, whose texts, canonical forms and vectors are unchanged.
  The new forms are `FLX-6103` under flux-expr/2 and in a contract's text, a
  concatenation derived into an enum column is `FLX-6110`, `check_language` accepts
  `flux-expr/3`, and a flux-expr/3 rule that uses none of the seven extensions is
  `FLX-6209`. A bundle's FLUX-side rules are read in either language (see the
  FLUX-side rules entry above), and a bundle that declares none keeps every byte,
  digest and golden.
- `flux_stats.canonical` is the canonical form a digest is taken over
  (KERNEL-SPEC §2.1), standard library only. `flux_stats.exact_yaml` is the
  exact read of a bundle's YAML text, behind a new `yaml` extra
  (`pip install 'flux-stats[yaml]'`, which adds PyYAML). It reads text and opens
  no file. `import flux_stats` loads nothing outside the standard library.
  `flux_engine.core.canonical` and `flux_engine.seam.resolve` re-export them,
  and `FLX-1001`, `FLX-1003` to `FLX-1007` and `FLX-3105` move with them.
- A `quantile` fidelity property may declare `bins`, under a
  `marginalHistogram`'s rules. It is then formed and compared by a new
  statistic, `quantile/2` (ADR 0012): a group states the declared bin that
  holds the order statistic and the records below and through that bin, never
  the order statistic itself, and the check passes when the synthetic order
  statistic lies within the margin of that bin. The scorecard scores the
  distance from the bin. A quantile without bins is `quantile/1`, unchanged.
- Profile format `1-1-0` carries `quantile/2`. The reader reads formats
  `1-0-0` and `1-1-0` (`flux_stats.profile.SCHEMA_URL_1_1_0`), and refuses a
  document that names `1-0-0` and holds a `quantile/2` statistic.
- `flux_stats.definition_for_property` picks a property's registered
  definition from its declaration, and `definition_for_kind` takes `binned=`.
- `flux_stats.edge_counts.check_edge_counts` applies ADR 0012's publication
  rule to every statistic of a column that counts records between edges
  (`marginalHistogram/1`, `levelHistogram/1` over its declared levels,
  `quantile/2` and `quantile/1`), so a profiler implements none of its own:
  - a quantile group's cells below, in and above its bin, or its witness, each
    hold at least `minimumCell` records, or none at the ends of the range (for
    a `quantile/1`, none only where zeros are not disclosive);
  - the column's statistics share one partition, and a `quantile/1`, which
    counts at its witness, is published only as the column's one such
    statistic;
  - a group of too few records, or of none where zeros are disclosive, is
    withheld with every group of its groupBy;
  - more is withheld until no cell a reader can form by adding or subtracting
    is small, a cell of no records included where the rule holds zeros
    disclosive (`zeros_disclosive`);
  - only then are the counts rounded.
  It refuses counts that cannot describe one set of records, such as groups
  that do not add up to the column.
- A count table's withheld groups and cells (`marginalHistogram/1`,
  `levelHistogram/1`, `quantile/2`), and a `quantile/1`'s withheld groups, are
  all published `C`, whatever withheld them (PROFILE-SPEC §3, ADR 0012): an `A` told a reader that a cell holds
  fewer than `minimumCell` records, which a known total could turn into the
  count. `check_edge_counts` publishes only `F` and `C`, and returns the reason
  for the profiler's report. A profile that marks a count table's cell `A` or
  `D` still reads.

- FLUX generates columns from a FLUID contract's rules (EXPR-SPEC-2 §6) for the
  two forms whose value is a function of the row alone: a `derive` with `expr`
  that reads only the row's own columns, and a `check` of difference form over
  days whose column the Simulation names under
  `extensions["com.agentics.flux/1"].emits[<exposeId>].invariants.<id>.generates`.
  Determined columns are set after the row's own cells are drawn, in the order
  their rules read each other, and the coverage report and
  `column-provenance.json` name them as derived by `rule`. Every other rule that
  would determine a column is refused at plan time with the new `FLX-6210`, and
  `FLX-6202`, `FLX-6203`, `FLX-6204` and `FLX-6208` join the catalog. A bundle
  whose contracts declare no rule keeps its bytes and every digest; a rule of any
  kind, a check included, is part of its contract, and the plan of an emit that
  generates its rows records it.
  `fluxsim init`'s pre-flight reads the rules as `fluxsim run` does.

### Changed

- The seam's pre-check, the evidence packer's archive pre-read and the position a broken
  document's message names decode a bundle's files as UTF-8, whatever the locale, as flux-spec
  reads them from 0.5.4. They mirror its read and decoded in the locale's encoding, as flux-spec
  0.5.3 does, so under a locale whose encoding is not UTF-8 a file flux-spec reads as written
  is no longer refused or misplaced.
- Under kernel `0.2.0` the generator computes a slice a column at a time
  (ADR 0010, step 4), so `fluxsim plan` and `fluxsim apply` on one job run about
  ten times faster than under kernel `0.1.0`: 9.0 to 9.5 s of CPU time against
  97.8 to 104.9 s on the related-star fixture scaled to 216,065 rows. A
  column's draws for every row of a slice are one Philox call over the rows'
  counters, and `flux_engine.core.kernel2` has an array twin of each draw, of
  generated identifiers and of `permute/2`, each held to its scalar function
  bit for bit. A related plan works out its keys, its foreign keys' nulls and
  picks, and the parent rows they name, for a whole slice at once. A plan with
  a column drawn `given` another, and a slice in which anything is refused,
  keep the per-row path, so a refusal is raised as before, and the rules, a
  contract's and a bundle's FLUX-side ones, still set their columns on each row
  after it is drawn. The rows are the same: no digest or golden moves, and
  `GOLDEN-CHANGELOG.md` has no new row.
  Kernel `0.1.0` is unchanged and stays the default for this release; a minor
  release of its own switches it. ADR 0010's last amendment records the
  measurement, decides step 5 (no compiled accelerator) and the default.
- `flux_stats.exact_yaml` says where YAML it cannot read goes wrong. `load_documents`
  named only PyYAML's error type (`unreadable YAML (ParserError)`), and
  `check_documents` the first line of its message, with no place. Both now name
  PyYAML's problem and its line and column: `unreadable YAML: expected ',' or
  ']', but got ':' (line 3, column 2)`. A character YAML does not allow, which
  PyYAML places by an offset rather than a mark, is placed by line and column,
  counting line breaks as YAML does. A scalar its explicit tag cannot build,
  such as `!!bool maybe`, for which PyYAML raises a `KeyError` with no place,
  is refused by its position, as `check_documents` refuses it. forge-cli's
  profiler reads a bundle through this read once it adopts it, and so keeps the
  line numbers its own reader gave.
- A bundle's files are held to two size caps before any is read (ADR 0009,
  amendment of 2026-11-18, item 6): 4 MiB for one file and 256 MiB for its
  documents and lockfile together. Every read of a bundle file took it whole,
  the validator's, the exact read and the digests, so a multi-gigabyte
  `.flux.yml` was read into memory before any bound applied.
  - `load_bundle` takes every file's size with `stat` before it opens any.
    Each read, through `flux_engine.seam.resolve.read_bundle_file`, takes the
    file's `stat` again and reads at most one byte past the cap.
  - The same read refuses a path that is not a regular file, such as a FIFO or
    a device, with no byte read. That covers `fluxsim ship`'s read of the
    bundle's contract, which `/dev/zero` behind a `.fluid.yml` link could keep
    reading without end, and `fluxsim init --contract`'s read of its contract.
  - `load_bundle`, `fluxsim ship` and `fluxsim init` refuse a file or a bundle
    past a cap with `FLX-3105`, naming the file and its size, or the total.
  - In an evidence archive, `verify_evidence` holds each document, lockfile and
    pack product (the manifest, which flux_spec reads whole) to the file cap by
    the size its header declares, before flux_spec reads it. flux_spec's own
    cap, the same 256 MiB, holds the archive's members together.

  `MAX_FILE_BYTES` and `MAX_BUNDLE_READ_BYTES` are constants, with no override.
  The largest bundle file in this repository holds 4,895 bytes.
- Every stage runs and stamps the kernel its plan names (ADR 0010, step 2).
  `plan.json` records `kernelVersion`, and `apply`, `replay`, `verify` (with
  `--update-golden` too) and `ship` now take the kernel from it rather than
  from one constant, so a plan recomputes the same `inputDigest`, and every
  digest after it, whatever kernel a new plan takes. `flux_engine.core.kernels`
  lists the kernels this engine implements, kernel `0.1.0` alone, and
  `DEFAULT_KERNEL` is the one a new plan takes. A plan that names a kernel this
  engine does not implement is refused with the new `FLX-2119`, and a
  `run-digest.json` that names a different kernel from its plan's with
  `FLX-2113`. `flux_engine.stages.pipeline` no longer has `KERNEL_VERSION`,
  `SEED_TREE_VERSION` or `TRACE_VERSION`. A new plan's versions are
  `DEFAULT_KERNEL`'s, and the kernel registry takes the seed tree and trace
  versions from `flux_engine.core.seedtree` and `flux_engine.core.trace`, which
  own them, so the release guard no longer compares copies of them.
  `pipeline.input_digest_of` and `verify.recompute_input_digest` take the
  kernel as a keyword, and the `FLX-4103` refusal names no kernel version. No
  digest or golden moves, and `GOLDEN-CHANGELOG.md` has no new row.
- ADR 0012, amended 2026-11-18, records two ways a profile says that a range
  holds no record which lie outside the publication rule: the declared levels
  missing from a `support/1` or from a grouped statistic's groups, and the
  part of the declared range beyond a published `min` or `max`. PROFILE-SPEC
  §3 already named the first and now names the second: where zeros are
  disclosive, the rule withholds a `quantile/1` whose witness is the column's
  smallest or largest value, though a published `min` or `max` already shows
  that no record lies beyond it. Nothing a profiler publishes changes.

### Fixed

- flux-stats' refusal of a document that writes out too many values through
  its aliases stopped mid-sentence: "writes out more than 1000000 values once
  its aliases are". It now ends "once its aliases and merge keys are written
  out", as `flux_stats.exact_yaml`'s docstring names the bound.
- `fluxsim ship` and `verify_evidence` hold a bundle's documents to the exact
  read's bounds before flux_spec's validator reads them. Both handed a bundle to
  flux_spec's own read, a plain SafeLoader that bounds nothing, so a document of
  a few hundred bytes made of aliases stood for millions of values, which the
  schema check then walked. The seam already held its own reads to the bounds,
  and these two did not; an archive verified from anywhere is the likelier
  case. `pack_evidence` checks the staged tree it packs, so nothing can change
  between the check and the pack. `verify_evidence` reads the archive's
  documents and lockfile once, front to back, within flux_spec's own member and
  byte caps, decoded as the validator will decode them, and refuses one past the
  bounds with `FLX-3105` before flux_spec reads any. It takes a member for the
  lockfile under any name a case-insensitive filesystem opens for `flux.lock`,
  such as `FLUX.LOCK` on macOS. Both check the lockfile whenever it is there,
  though flux_spec reads it only for a versioned ref, so a lockfile past the
  bounds, or one that does not decode, is refused even then. Otherwise a bundle
  within the bounds packs and verifies as before.
- A bundle's YAML is read within bounds:
  - a document may write out at most 1,000,000 values and 64 MiB of characters
    once its aliases and merge keys are written out, and nest at most 64
    levels;
  - the merge keys of one document may name at most 1,000,000 mappings;
  - a number may need at most 1,000 digits written out, a zero counting the digits its scale spells;
  - the merge keys of one bundle read may copy at most 100,000 pairs.
  A string is one value however long it is, so its characters are counted too:
  2,000 aliases of one 50,000 character string, 58 KB of text, write out 100
  MB. So is a number, which is spelled in full: it counts as the digits its
  decimal is spelled in when that is more than its text, so `1.e+999` is a
  thousand characters, and about 320 bytes of aliases of it write out 200 MB. A merge
  key that names empty mappings writes out nothing, yet building the document
  visits each of them for every mapping that holds the key, so they are counted
  too: an empty mapping, a list of 4,000 aliases of it and 4,000 mappings that
  each merge the list are 56 KB, 8,007 values and 16 million visits. What a
  merge key names is worked out once however many mappings hold it. The measure
  walks a document with a stack of generators, as PyYAML's constructor does, so
  how deep a document is does not use the interpreter's stack.
  Past a bound the read refuses with `FLX-3105`, naming the file and the line.
  So does a document that holds itself through an alias, and one nested too
  deeply to parse. No released FLUX reference validator bounds its read. Its main
  branch has held a document to the same four bounds, on values, levels,
  mappings named and characters, since 2026-11-19 (Agenticstiger/flux#37), and
  counts a number as its text, so it accepts what only a number spelled in full
  makes too long. Every file is still checked against these bounds first,
  decoded as the validator decodes it. Before, a kilobyte of aliases, or a few
  hundred bytes of merge keys, could take minutes and gigabytes, and a deep
  document ended the run with a `RecursionError`.
  The canonical form keeps the scale a number was written with, so a zero
  counts the digits its scale spells: `0.e-10000000` was read, and then spelled
  in 10,000,002 characters, and is refused now as a zero of a scale of ten
  million digits, as `1.0e-10000000` is. The count is the one the fidelity
  block's readers and the parameter register share, so a quoted `"0e-10000000"`
  there, which was spelled in full, is refused too (`FLX-5030`).
- A bundle file that is not text in the locale's encoding, or that holds a
  character YAML does not allow, is refused with `FLX-3105` before the
  validator reads it. The validator meets either only where the file holds
  it, after building every document before it, and a file that did not
  decode ended the run with a `UnicodeDecodeError`. A path that is not a
  regular file, such as a FIFO or a device, is refused without being read.
- A scalar in a bundle file that its explicit tag cannot build
  (`!!bool maybe`, `!!float ZZZ`) is refused with `FLX-3105` by its position,
  where the validator's read raised a bare `KeyError` or `ValueError`.
- `fluxsim init --contract` reads the contract within the same bounds. A
  contract nested too deeply to parse, or with a scalar its explicit tag
  cannot build (`!!bool maybe`), is refused with `FLX-3105` instead of a bare
  Python error.
- A FLUID column declared `decimal(p,s)` with leading zeros in p or s, such as
  `numeric(000012, 00002)`, had no FLUID SQL/1 type once a part ran past four
  characters, because the four-digit cap counted the zeros, so every text
  naming it was `FLX-6111`. p and s are now read by value, as the SQL standard
  reads an unsigned integer and forge-cli's reader does: that column is
  `numeric(12, 2)`. The bounds are unchanged, a type only when
  1 <= p <= 1,000 and 0 <= s <= p. The shared vectors, re-vendored from
  forge-cli, gain 13 cases at those bounds, from `decimal(1)` and
  `decimal(1000, 1000)` to `decimal(0)` and `decimal(1000,1001)`. No digest or
  golden moves.

## 0.6.2 - 2026-11-18

Related tables are generated together, `fluxsim init --contract --profile`
writes a bundle from a FLUID contract and a profile, and a FLUID 0.7.7 enum
level reads as written. The engine now needs flux-spec 0.5.3.

Two bundles that the FLUX reference validator accepts and this engine cannot
run are now refused with an `FLX` code at `fluxsim validate`, instead of
stopping `plan` with a Python `KeyError`. The FLUX specification's quickstart
bundle declares neither key. A bundle that ran before plans to the same bytes,
and no digest or golden moves.

### Added

- `fluxsim init <dir> --contract <file> --profile <file>` writes a bundle for
  your own data: the FLUID contract, copied unchanged, the least World and
  Persona a run needs, and a Simulation with one generator emit per expose the
  profile describes. It reads the two documents and no record. The Simulation
  pins the profile's digest, and its parameter register labels every number it
  declares: a published aggregate of the profile (cited by a JSON Pointer), a
  fact of the contract, an assumption with its reason, or a template default.
  A statistic of the profile is used first, then the column metrics, then the
  contract; a column's `range` and `support`, which the fidelity check reads,
  come only from published values or the contract. A count withheld as small
  (status `A`) is assumed to be half the disclosure rule's minimum cell, a
  cell withheld under any other status the mean of the published cells, and a
  withheld null count no nulls. A published mean shapes the histogram on the
  grid the generator draws on (each bin keeps its share of the rows), a
  histogram's draw keeps to the published `min` and `max`, and a `mean/1` over
  a number column whose range is published becomes a `mean` property, so a run
  made from a profile `fluid profile` writes can pass `verify --profile` and
  ship. A boolean or a date column carries no property, since the check cannot
  read one against a profile. Keys come from the contract and are never
  restated: a number key lies between its published `min` and `max`, or over
  an assumed span that covers the foreign keys that reference it and lies
  inside the key it references, down a chain of keys, and a foreign key the
  profile says nothing of is drawn over the span of the key it references. A
  column of a key over several columns spans its rows too, and a composite
  foreign key takes its nulls from its first column. An integer column whose
  published values pass 2^53, which a run's rows cannot hold exactly, is a
  labelled placeholder. The bundle is checked as `validate` and `plan` check
  it from the documents alone before a file is written, and nothing either
  refuses is written, such as a foreign key into a table the command leaves
  out (`FLX-3403`). See `docs/how-to/write-a-bundle-from-a-profile.md`.
- Parameter register format 1-1-0 adds the `contract` source: a number the
  FLUID contract fixes, such as the number of levels an `enum(...)` type
  declares, cites the contract by its `productRef` and a JSON Pointer into it.
  `validate` and every other command refuse a citation that names no contract
  the run emits from, or reaches nothing in it (`FLX-3105`). A register with
  no contract entry keeps format 1-0-0, so no existing record, plan or digest
  moves. The plan, verify and ship lines and the evidence report give the
  contract's share when there is one. The 1-1-0 schema is
  `docs/spec/parameter-register-1-1.schema.json`.
- Related tables are generated together. For the exposes a Simulation generates
  from statistics, every key a FLUID 0.7.7 contract declares is unique, and every
  foreign key value is a key its parent's rows hold, with nothing held in memory,
  so `--jobs` gives the same bytes. A one-column number or date key is laid out in
  ascending order over its declared range or bins; a text key, and a key of
  several columns, is a keyed permutation of the row index, so it never repeats at
  any length. A foreign key that declares a draw keeps its shape and takes the
  parent's nearest key; one that declares none picks its parent uniformly; a
  `one_to_one` relationship references each parent row once. An optional foreign
  key keeps its `nullFraction` when the relationship's `joinType` is `left`. What
  cannot hold is refused before any row exists (`FLX-3403`). Contracts without
  keys, and every existing golden, are unchanged. KERNEL-SPEC sections 4.1 and 8.2,
  a vector file for the permutation, and a new golden set,
  `tests/golden/related-star`.

- flux-stats: `flux_stats.fidelity`, the fidelity-block grammar. It parses
  the block a Simulation declares (`parse_fidelity_block`) against the expose
  it names, refuses what SEAM-FIDELITY-SPEC section 2 refuses with `FLX-5030`
  to `FLX-5034`, and reads a `support: declared` column's levels from its
  `enum(...)` type (`declared_enum_values`, `FLX-3001`). It also holds
  `measure_group`, which forms one group of a property from the parsed
  declaration, so a profiler forms each group with the check's own function.
  The module moved from the engine: every engine name is an import of the
  same object, the codes keep their titles and explanations, and the engine's
  behaviour is unchanged.

### Changed

- The engine needs flux-spec 0.5.3 or later (`flux-spec>=0.5.3,<0.6`). Its
  FLUID 0.7.7 preview, re-pinned to forge-cli `e88301f7`, accepts every enum
  level the engine reads: a quoted level may hold any character but a control
  character, its own quote doubled. `docs/reference/schemas.md` now describes
  FLUX 0.5.3.

### Fixed

- A World with no `spec.vertical`, or one naming a pack this engine does not
  ship, passed `fluxsim validate`, and `fluxsim plan`, `run` and `expr` then
  stopped with a `KeyError` (`unknown vertical ''` for a World with none) and
  the generic "run again with FLUX_DEBUG=1" hint, even when a fidelity block
  declared every column.
  `validate` now refuses it with the new `FLX-5042`, and `plan`, `run` and
  `expr` give the same refusal. The message names the World, the missing key
  and the packs this engine ships, for example `vertical: telco`.
- A Simulation with no `spec.timeBounds` passed `fluxsim validate`, and
  `fluxsim plan` and `run` then stopped with `KeyError: 'start'`. `validate`
  now refuses it with the new `FLX-5023`, and `plan` and `run` give the same
  refusal, before the population is built. The message names the Simulation
  and the missing key, with an example window.
- The README, the architecture page and the how-to "Score a run against a
  profile" said that `fluid profile` writes no statistics, so a run checked
  against its profile is always refused. From data-product-forge 0.31.0 it
  writes an ungrouped `mean/1` for each number column, unless the output checks
  withhold it, and a `mean` property over such a column is scored. The pages
  now say so, and which properties such a profile cannot answer.
- A FLUID 0.7.7 enum level reads as written. A quoted level may hold any
  character but a control character, a comma, a parenthesis, a dot and `>`
  among them, and a doubled quote inside it now reads as one quote (`'O''Brien'`
  is `O'Brien`, where it used to read `O''Brien`). A level holding a comma used
  to be cut in two, and one holding a parenthesis read as no levels or made the
  engine refuse the contract. A list the grammar refuses, such as
  `enum('a' 'b')`, is refused with `FLX-3001`, and so is an unquoted level that
  is not a word list of ASCII letters, digits, `_` and `-`, such as `enum(1.5)` or
  `enum(a.b)`, which used to read as written: quote it, as in `enum('1.5')`.
  `flux_stats.fidelity.split_type_params` is new and splits a column type the
  way forge-cli does.
- A FLUID SQL/1 text can name an enum column whose quoted level holds a
  parenthesis, such as one typed `enum('a (b)', 'c')`. The column-type table
  read a type up to its first `)`, so the column had no FLUID SQL/1 type and
  every text naming it was `FLX-6111`. It now cuts the type with
  `split_type_params`, as the seam and forge-cli's FLUID SQL/1 reader do, and
  only a type whose parameter list holds a parenthesis inside quotes reads
  differently. The shared vectors, re-vendored from forge-cli, gain three cases:
  a level holding a parenthesis, one holding a comma and a doubled quote, and a
  mistyped level that is still refused. No digest or golden moves.

## 0.6.1 - 2026-11-17

A documentation release: nothing the engine writes changes.

### Added

- An architecture page (`docs/explanation/architecture.md`), linked from the
  README and both documentation indexes: what crosses over from the data, the
  parts you install, the packages inside the engine and the import rules
  between them, the life of a run, the design patterns behind it, and how
  quality is kept. Its diagrams are Mermaid flowcharts. The documentation
  harness now accepts a `mermaid` block and holds it to a flowchart subset
  that GitHub and the site both draw, and a test checks that every repository
  path a page names exists.
- Documentation: how-tos for scoring a run against a profile, in full or
  sampled, and for sealing and scoring a prediction; indexes for the
  specifications and the decision records; a tutorial that reads its run id
  instead of printing a fixed one; and a plain statement that a profile from
  `fluid profile` cannot score a run yet, because it carries metrics but no
  statistics (`FLX-5037`).

## 0.6.0 - 2026-11-17

Every column of every exposed table now has a recorded producer, the columns
that have none are reported, and the plan holds a digest of that record. The
digest is a new key in `plan.json`, so it moves the `planDigest` of every
bundle, and with it every run id, the `lineage` ledger and every `runDigest`
(`GOLDEN-CHANGELOG.md` has two new rows for it). The rows, every component
digest, `run-digest.json` once its plan digest is masked and every seam
attestation are the bytes they were. `KERNEL_VERSION`, `SEED_TREE_VERSION` and
`TRACE_VERSION` keep their values.

Upgrading moves every run digest once, so a golden baseline recorded with
`fluxsim verify --update-golden` holds the old value, and so does a
`spec.golden.baselineDigest` a bundle declares. The first `verify` then reads
the golden leg as moved while every component reproduces. Check that no other
leg failed and record the baseline again with `--update-golden --reason
"<why>"`.

### Added

- Sample-based verification (`docs/spec/SAMPLE-SPEC.md`). `fluxsim verify
  --profile PATH --sample FRACTION` compares each emit's means with the
  pinned profile on a sample of whole blocks of records (`--sample-block`,
  1000 by default) chosen by a seeded hash of the run, the emit and the
  block (`--sample-seed`), and decodes only those blocks for the
  comparison; the digests and the rows' conformance still read every
  record. Each `mean/1` group is estimated with the one-stage cluster ratio
  estimator and carries its sample size and a 95 % interval, exact and
  widened only by rounding a t table up and a square root up
  (`flux_stats.sampling`). The interval decides: `within` inside the
  property's band, `outside` wholly beyond it, and `undecided` across an
  edge, which fails the check as `outside` does. The full comparison's
  floors and refusals hold on the sample, and a refusal names a row by its
  place in the emit (`flux_stats.reading`'s `group_keys` and `read_column`
  take a `first_row`). The other kinds are named as not estimated, a
  sampled verify forms no scorecard, and `ship` still reads every record. A
  five per cent sample covers the full mean at least ninety times in a
  hundred (the tests).
- Keys from the FLUID contract (KERNEL-SPEC section 8.1, `flux_engine.seam.keys`). A contract on FLUID 0.7.7
  declares its primary and foreign keys as `exposes[].semantics.relationships` (a composite key is one relationship)
  and as primary, unique and natural entities, and the engine reads them instead of a FLUX declaration. A
  relationship's `toColumns` are a key of its target; in a generator-driven emit a one-column STRING key is
  generated as an identifier with no fidelity `unique` and no tag. Three codes are new: `FLX-3005` refuses a key the contract declares that does not
  resolve, `FLX-3111` refuses a Simulation that restates a key (a key block in its extensions, or a fidelity
  `unique` that contradicts the contract), and `FLX-3112` refuses an emit of a keyed contract that pins no
  `provenance.contractDigest`, so a moved key stops the seam. A contract on FLUID 0.7.6 or earlier is read as
  before, and no golden moved; a key-like entry in a Simulation's extensions, refused before as `FLX-3105`, is
  now `FLX-3111` whatever the contract's version. A keyed contract cannot carry a YAML float, or text not in Unicode
  NFC, yet: the reference validator and the engine canonicalise those differently, so no one pin satisfies both. Until a flux-spec release carries FLUID 0.7.7, the engine builds against
  Agenticstiger/flux#23 through a uv git source.
- A parameter register (docs/spec/PARAMETER-REGISTER-SPEC.md). A Simulation can declare, under the new
  top-level `parameters` key of its `com.agentics.flux/1` namespace, what each number its run reads rests on: a
  statistic of the profile it pins (a JSON Pointer into the profile and the statistic's registered definition), an
  assumption with its reason, or a default. Entries name numbers by document id and RFC 6901 pointer, a pointer to a
  mapping or a list names every number under it, and the most specific entry decides. The register counts every JSON
  number under `spec` in the run's cast and in the Playbacks bound to its World, and the numbers the namespace's
  fidelity block and scorecard thresholds declare; seeds, the sweep and the fidelity block's `encoding` and `budget`
  are not counted, and a number no entry names is a default. `apply` writes `run/parameter-register.json`, the plan
  holds its digest as `parameterRegisterDigest`, `verify` and `ship` read it only through that digest, `ship` packs
  the bytes it checked, and `plan`, `verify` and `ship` report the shares on a `parameters:` line. `EVIDENCE.md`
  states them under "What Was Not Proven" and lists every assumption with its reason. `plan` refuses a citation the
  pinned profile does not publish (`FLX-3113`), and a record that is missing, moved or not bound by the plan is
  `FLX-2116`. A Simulation that declares no register plans to the same bytes as before: no golden, digest or
  report moves.
- Shape flags (`docs/spec/SCORECARD-SPEC.md` §6). `fluxsim verify`
  and `fluxsim ship` read every emit whose table the pinned profile
  describes, column by column, whether or not a fidelity property is declared
  on it, and flag what the profile makes unlikely: `EMPTY_BINS`, cells the
  profile publishes a count for that the run leaves empty, when the exact
  chance of an empty cell, `(1 - p)^n`, is at most the test level, a record
  outside every cell counting against every cell; `IMBALANCE`, each value
  holding at least a tenth of a column's records that the profile's share of
  its cell cannot explain (Chernoff's bound on the binomial tail); `CONSTANT`,
  one distinct value where the profile makes that too unlikely; and
  `HIGH_CARDINALITY` or `LOW_CARDINALITY`, a distinct count above twice the
  most, or below half the fewest, distinct values the profile allows a run of
  that size. The names are ydata-profiling's where one fits. The level is `1/1000` per run, split
  across every test (Bonferroni); a count a disclosure rule rounded is read as
  the share least favourable to a flag, and a withheld cell is never tested.
  The document carries the run's counts and the profile's cells by ordinal,
  and no count of the profile.
  The flags inform: they are in the scorecard's `shapeFlags`, `verify`'s lines
  and `EVIDENCE.md`, and withhold nothing. The scorecard format is `1-1-0`,
  which adds `shapeFlags`' status `checked` and changes nothing format `1-0-0`
  says, so a pinned run's `scorecard.json` changes once. A run that pins no
  profile is unchanged, and no golden moves.
- `flux_stats.tails` (flux-stats): exact decisions about binomial tails
  without writing them out, from binary bounds rounded outwards and, where
  those cannot tell, the exact `Fraction`.
- flux-expr/2, the language of the rules about valid data (EXPR-SPEC-2, ADR 0008), as `flux_engine.expr2`. Its core is
  FLUID SQL/1 (forge-cli's `RFC-data-rules.md` §2), the text of a contract's invariants, and a FLUX-side text may also
  use the previous version of an entity, paths over several links, aggregates over a parent's children and windows
  over a row's siblings. The package parses a text (no parser library: the core gains no dependency), checks its names
  and types against the expose's row scope, gives its static scale and what it reads, writes its canonical text, and
  evaluates it exactly: numbers are `Fraction`s, `x / 0` is NULL, truth is two-valued, `ROUND` rounds ties away from
  zero or to the even neighbor, and `DAYS_BETWEEN`, `MONTHS_BETWEEN` and `YEARS_BETWEEN` count whole units. Sixteen
  codes are new: `FLX-6101` to `FLX-6113`, `FLX-6201`, `FLX-6206` and `FLX-6209`. A text is at most 4,096 code points
  and 64 levels deep, where every operator, call, `CASE` and parenthesis is a level, and `ROUND`'s scale is at most 38.
  The core passes every vector of forge-cli's `fluid-sql-vectors.json` (251, vendored unchanged as
  `tests/vectors/fluid-sql-vectors.json`), and reads FLUID SQL/1 as that file does where the RFC leaves a reading open:
  a NULL literal takes its type only from a typed operand beside it, `timestamp with time zone` is `timestamptz`, and a
  string column's placeholders are exempt from its enum. `tests/vectors/expr2-core-vectors.json` (175 vectors, in the
  same shape) and `expr2-vectors.json` (77) pin further trees, types, canonical texts and values, and DuckDB checks
  every aggregate, window and date difference among the three files in the test suite, except `AVG` and division,
  which DuckDB computes in `DOUBLE` and the vectors pin as exact rationals. flux-expr/1 is unchanged, and nothing
  reads flux-expr/2 yet, so no bundle, digest or golden moves.
- Column coverage (SEAM-FIDELITY-SPEC §1). A column is `declared` (its entry
  under `fidelity.columns`), `copied` (a runtime attribute, named by the emit's
  `mapping` block, the vertical's alias table or the column's own name),
  `derived` (an identifier, from the seam digest and the row index) or
  `default`. `profile` is in the set for later and nothing produces it yet. A
  `default` is an optional column nothing maps onto, which renders `null`, or a
  DATE or TIMESTAMP column that declares no draw of its own, which is drawn
  uniformly within the simulation's time bounds. `fluxsim plan` names every
  such column and goes on.
- `--strict-coverage` on `plan`, `apply` and `run` (`strict_coverage` in the
  library) refuses a run in which a column fell back to a type default. The
  new `FLX-3304` names every such column of every emit in one table, before any
  row is drawn, the shape dbt gives a failed enforced model contract, and says
  how to cover a column of each kind of emit: a mapping for a scenario-driven
  one, a range, a rate, or bins with `binWeights` under `fidelity.columns` for
  a generator-driven one. The setting changes whether a run is accepted and
  never what an accepted run produces. A Simulation can declare it as well
  (the `strictCoverage` entry below).
- `apply` writes `column-provenance.json` into the run directory: per expose,
  each column's origin, its source and who chose it, with an OpenLineage
  `ColumnLineageDatasetFacet` (1-2-0) that gives each copied column its source
  attribute as the input field. `flux_engine.lineage.emitter` builds the facet
  with no OpenLineage import, and `tests/lineage` reads it with the client's own
  classes when the `lineage` extra is installed. `apply` writes it through a
  staged rename, so a link planted at its name is replaced and not written
  through.
- `plan.json` records `columnProvenanceDigest`, the `raw-bytes` digest of that
  file, the way it records `seedTreeDigest` for `seed-paths.ndjson`. Any change
  to the file moves it, reformatting and a repeated key included. `ship` and
  `verify` read the record only through it: a record that is missing, is not a
  regular file, no longer hashes to the plan's digest, or is not one this build
  can read ends the command with the new `FLX-2115`, and a ship packs nothing.
  The pack carries the bytes `ship` checked, not whatever the file holds by the
  time the directory is copied. `apply` makes the same comparison on the record
  it is about to write and refuses before it writes a row when the plan names a
  different one. A record edited on its own, for a generator-driven emit as for
  a scenario-driven one, can no longer reach a pack. Both `ship` and `verify`
  also refuse a `run-digest.json` that names a different plan from the
  `plan.json` beside it (`FLX-2113`), the link between the plan's digest and the
  run digest the runtime statement names. A plan written before this carries no
  digest and binds no record, so `ship` says that no column provenance is bound
  to the run, says to plan and apply again, and believes nothing of a file it
  cannot check.
- `EVIDENCE.md` has a sixth section, "Column Provenance", before "What Was Not
  Proven", and that last section names the columns that fell back to a type
  default, or says none did, or says that no record is bound to the run. The
  sentence for each column comes from a fixed table keyed by origin and
  producer, and a row whose origin, producer and source do not fit together is
  refused, so the file supplies no wording. The section says that the plan holds
  a digest of the record and that `ship` checked the record against it, and that
  `ship` does not work out again how a column was produced.
- The design of flux-expr/2 (`docs/spec/EXPR-SPEC-2.md`, ADR 0008). Its core
  is FLUID SQL/1, the SQL expression subset that the FLUID RFC
  `RFC-data-rules.md` defines for the rules about valid data a contract
  declares: invariants with a band of violating rows, dependencies and shared
  attributes, which FLUX reads, never restates, and uses both to generate the
  rows and to check them. On top of the core, FLUX adds the previous version,
  paths over several links, aggregates over a parent's children and SQL
  windows over a row's siblings, for the rules only a generator needs.
  flux-expr/1 is unchanged and stays a language of its own. Nothing is
  implemented yet, and no code changed.
- The profile document (`docs/spec/PROFILE-SPEC.md`, with its JSON Schema
  `docs/spec/profile-1.schema.json` and an example). A profile carries
  aggregate statistics of the data a bundle imitates, computed where the data
  lives: per column, per column pair, per relationship (children per parent),
  per period (counts and sums per month) and per query (rates). Every
  statistic names its registered definition, a sample-size band and the
  disclosure rule applied to it, and a group or cell the rule withheld carries
  its SDMX `CL_CONF_STATUS` code and no value. Counts are integers and every
  other number is a decimal string. The envelope (`_producer`, `_schemaURL`)
  and the column metric names (`count`, `nullCount`, `distinctCount`, `sum`,
  `min`, `max`, `quantiles`) are OpenLineage's, and the bin layout is
  mostlyai-qa's. `flux_stats.profile` reads a profile whole or refuses
  it with the new `FLX-5036`. The format grows by minor versions that only
  add, and the spec says how the planned additions fit that rule: uncertainty
  inputs, statistics by period and as series, query-result cells, and the
  share of rows that satisfy each declared invariant.
- A Simulation pins a profile by its digest, under the new top-level
  `profile` key of the `com.agentics.flux/1` namespace. `fluxsim plan
  --profile PATH`, and `run` and `apply` when they take a fresh plan, refuse a
  pin with no profile, or a profile with no pin, with the new `FLX-3109`, and
  a profile whose digest is not the pinned one with the new `FLX-3110`, before
  anything is written. `apply --run-id` refuses `--profile`: the recorded plan
  was paired with its profile when it was taken. A bundle that pins no profile
  plans exactly as before.
- The fidelity property kinds can read their expected statistics from a
  profile instead of a committed slice, compared by the same registered
  definitions (`flux_engine.concordance.verifier.ClearProfile`). A group or a
  count-table cell the profile withheld is censored, never scored as zero: a
  count table is compared over the cells it published, each side renormalised
  to them. A profile that holds no statistic of a property's shape, or holds
  one that depends on the grid (a sum, a moment, an order statistic, a bin
  count) formed on another grid, is refused with the new `FLX-5037`. A
  profile formed over a committed slice gives the slice path's outcomes on
  every vectors case. The record of SEAM-FIDELITY-SPEC §6 is still written for
  committed states only.
- A Simulation can declare strict coverage itself: `strictCoverage: true` at
  the top level of its `com.agentics.flux/1` extensions refuses a run in which a
  column fell back to a type default, with the same `FLX-3304` and table as
  `--strict-coverage`, before any row is drawn. The run is strict when the flag
  or the declaration asks, and the flag cannot turn the declaration off: it is
  part of the bundle `inputDigest` covers. The refusal names which one asked.
  The value is a boolean (anything else is `FLX-3105`, `validate` included);
  `false` and a null declare nothing. The key is a bundle edit, so it moves
  `inputDigest`, but `plan.json` has the same keys with it as without, and a run
  it accepts makes the rows, the column provenance record and every component
  digest it makes without it. No bundle in the repository declares it, so no
  golden moves.
- The scorecard (`docs/spec/SCORECARD-SPEC.md`, with its JSON Schema
  `docs/spec/scorecard-1.schema.json` and an example). `fluxsim verify` and
  `fluxsim ship` take `--profile PATH`, pair it with the pin the run's plan
  records (`FLX-3109`, `FLX-3110`, `FLX-5036`), compare every emit that
  declares a fidelity block with the profile, and score the run per property,
  per table, per fidelity dimension and overall. A property scores the exact
  similarity of its scored groups to the profile, SDMetrics' measures formed
  from the comparison's own integer quantities: one minus the total variation
  for a count table, the share of records on the support for a support, one
  minus the difference over the declared range for a mean and a quantile, and
  an exact lower bound of one minus half the difference for a correlation. A
  table and a dimension score the mean of their scored properties, and the run
  the mean of its measured dimensions. A censored or refused property is shown
  and left out of every mean, and a score that was never formed is `null`,
  never a default number. The eight dimensions are `structure`, `marginals`,
  `joint`, `crossTable`, `temporal`, `invariants`, `queries` and `defects`;
  this release scores the first three. Each table carries an OpenLineage
  `DataQualityAssertionsDatasetFacet` (1-1-0) with one assertion per compared
  property. Groups are named by ordinal, and no value of the data appears in
  the document. `ship` withholds an emit whose comparison with the profile is
  not within, packs `run/scorecard.json` when the run ships, and summarises it
  in `EVIDENCE.md`. `fluxsim run --profile` hands the profile to `--verify`
  and `--ship`. The slots for the shape flags and the sample-based intervals say
  `not checked` and `not computed`.
- Thresholds on the scorecard, under the new top-level `scorecard` key of the
  `com.agentics.flux/1` namespace: a floor on the overall score, on a
  dimension or on a table, written with ODCS's `mustBeGreaterOrEqualTo` or
  `mustBeGreaterThan`. A missed threshold withholds every emit whose
  properties feed the score, with a check that names the lowest-scoring
  property. An emit's `minCredibility` is read against its table's computed
  score wherever the table was measured, which replaces the Playback's
  declared credibility as its basis. A threshold that could only withhold (in
  a Simulation that pins no profile, on the overall score, a dimension or a
  table no declared property is scored in, or `mustBeGreaterThan 1`) is
  refused with `FLX-3105` by every command, before anything is written.

### Security

- The files `plan`, `apply`, `ship` and `verify` write under the state directory no longer follow a link. They
  go through `flux_engine.safeio`: a file written whole is staged beside its name and renamed over it, so a link
  planted at the name is replaced and its target is not touched; the lineage ledger is appended to through an
  open that refuses a link, a directory or a pipe (`FLX-2117`); and the files `ship` and `verify` read back to
  digest or report on are opened without following a link. `RunLayout.ensure` refuses a `runs/`, run or
  `emits/` directory that is itself a link, and a run directory that already holds a link, and `verify
  --update-golden` does the same for `golden/` (`FLX-2118`). A link at the name of a file `apply` writes was
  replaced before and is refused now, with nothing written. The same rule covers the boundary vault
  (`<state>/boundary/`: its directory, its lock and its store), the four outputs of an evidence pack (packed in
  a private directory and moved into the output directory by a staged rename, which must not itself be a link)
  and the file sinks' stream directory and manifest. A file is written with the mode the umask leaves, and its
  directory is synced after the rename. A `.<name>-XXXX.tmp` file a killed write left behind is not packed. A
  read that meets a link is `FLX-2117`, which is also an `OSError`. What is left open (checks that run before
  the use, the Windows fallback) is recorded in the `flux_engine.safeio` docstring. No output byte moves: no
  golden, digest or pinned file changes.

### Changed

- **flux-stats, a second distribution.** The statistic registry, the column
  metrics, the profile document reader, the fixed-point grid and the
  `FLX-nnnn` catalog are now the `flux-stats` distribution (import
  `flux_stats`), built from `packages/flux-stats` in this repository and
  released from the same tag at the same version (ADR 0009). It depends on
  the Python standard library alone, runs on Python 3.10 or newer (one release
  below the engine, for forge-cli's profiler) and imports nothing of the engine,
  so a profiler can form the fidelity statistics where the data lives without
  installing the engine. flux-sim-engine depends on exactly the flux-stats of
  its own release (`flux-stats==X.Y.Z`), so `pip install flux-sim-engine`
  installs both and the engine's core gains no third-party dependency.
  `flux_engine.core.fixedpoint` is now `flux_stats.fixedpoint`, with no alias.
  `flux_engine.core.errors` stays and re-exports the same catalog and the same
  `FluxError` class, so a sink plugin's imports keep working. Every FLX code
  and message, every digest and golden, and `KERNEL_VERSION`,
  `SEED_TREE_VERSION` and `TRACE_VERSION` are unchanged.
- **The record reader is flux-stats's too** (ADR 0009, amended 2026-11-17).
  `flux_stats.reading` reads a record the way the fidelity check does: a
  number as the exact rational it spells, an RFC 3339 instant as integer
  milliseconds, a category as its NFC string, each column's null policy, the
  groups, and the refusals `FLX-5005`, `FLX-5022` and `FLX-5031`. A profiler
  calls it with its own column objects, and the check calls it with the
  engine's. `FLX-5022` and `FLX-5031` are registered there now, with the same
  titles and explanations, and the engine's names for the moved functions and
  enums (`flux_engine.core.clock.parse_rfc3339_ms`,
  `flux_engine.core.canonical.nfc`, `NullPolicy` and `ValueDomain` in
  `flux_engine.concordance.predicate`, and the boundary's `encode_value` and
  `level_cells`) are the same objects. Every digest and golden is
  byte-identical.
- `parse_rfc3339_ms` no longer calls `datetime.fromisoformat`, whose accepted
  forms differ between Python versions, so an instant reads the same on every
  Python: on 3.11 to 3.13 every value and every refusal is the one it was, and
  3.14 no longer accepts hour 24. A date-time whose instant falls outside the
  years 1 to 9999 once moved to UTC, such as `0001-01-01T00:00:00+00:01`, is
  refused with `FLX-5022` where it used to escape as an `OverflowError`.
- `plan.json` records `profileDigest`, and any scorecard thresholds as
  `scorecard`, when the Simulation pins a profile, so `verify` and `ship` read
  both through the plan's digest. A pinned bundle's `planDigest`, run id and
  `runDigest` therefore move once against a plan taken before this change; a
  plan whose Simulation pins none keeps its bytes and its `planDigest`, and no
  golden moves (no golden bundle pins a profile).
- `ship`'s withheld summary no longer lists a censored property as a failure.
- `fluxsim plan` plans every emit before it draws the rows of any of them, so
  a refusal in a later emit no longer waits for the earlier emits' rows.
- The `com.agentics.flux/1` namespace is closed: a key other than `emits`,
  `profile`, `scorecard` and `strictCoverage` at its top level is refused with
  `FLX-3105`, where it was ignored.
- `fluxsim verify` refuses a run directory that has no plan (`FLX-2107`), as
  `ship` and `apply` do. Without a plan it used to skip the checks that run
  through one, which now include the record's digest. Every `apply` reads a plan
  before it writes anything, so a run an engine wrote always has one.
- ADR 0003 is amended (2026-11-16). The engine never reads a record of the
  data a bundle imitates: a separate profiler package reads records only
  where they live and emits only aggregates. Its disclosure defaults take
  their values from ACRO: cells with fewer than 10 records suppressed, zero
  cells disclosive, counts rounded to a multiple of 5, and no noise by
  default. These are output-checking conventions only; no privacy or
  anonymity guarantee is made or implied. A fidelity check's result states a
  statistical relation and nothing more. Today `--committed-slice` is the one
  path that reads records, and it applies none of these defaults; it moves
  into the profiler package when that package ships. No code changed.

- One definition per statistic. `flux_stats` is a registry that maps a
  stable identifier (`mean/1`, `marginalHistogram/1`, `levelHistogram/1`,
  `support/1`, `correlation/1`, `quantile/1`) to the quantities the statistic
  keeps, the pure function that forms them, their spelling in `S` and the
  comparison SEAM-FIDELITY-SPEC §5 gives them. The fidelity check's statistic
  and verifier now go through it, and the profiler that comes next will share
  it: it imports the standard library alone, and a test pins that. Each identifier and each property kind
  has exactly one definition. The pattern is Deequ's single `Analyzer`, which
  feeds both its profiles and its checks. Nothing a run computes changed:
  every digest and golden is byte-identical.
- flux-sim-engine no longer depends on pydantic. No module imported it, so
  `pip install flux-sim-engine` stops installing pydantic and the three
  packages only it needed: pydantic-core, annotated-types and
  typing-inspection.
- The vendored copy of `flux_spec` under `flux_engine/_vendor/` is gone
  (ADR 0005, amended 2026-11-17). The `flux-spec` distribution, already a
  declared dependency, is the only source of the document validator, the
  RFC-04 enforcement decision, the evidence bundler and the schemas they read.
  An environment without it now fails with a `ModuleNotFoundError` that names
  the install command, where the engine used to run on its copy. `fluxsim
  describe --self` reports `spec_source: flux_spec` and the installed version
  as before. `flux_engine.describe.VENDORED_SPEC_VERSION` and its older
  spelling `SPEC_VERSION` are removed. `docs/reference/schemas.md` is
  generated from the installed distribution, chosen by the floor of the
  `flux-spec` requirement, so it reads the same wherever it is built. Every
  digest and golden is byte-identical.

### Fixed

- A record's number can no longer stall the fidelity check or a profiler. A
  cell such as `"1E+99999999"`, eleven characters naming a number of a hundred
  million digits, was formed as an exact rational before anything bounded it,
  which took minutes and gigabytes. `flux_stats.reading.exact` now refuses a
  number that needs more than 1000 digits written out (`FLX-5005`, value class
  `over-long number`, with no count in the message) before forming it. The
  count is the one a fidelity block's numbers are bounded by (SEAM-FIDELITY-SPEC
  §2: no exponent, a leading `0.` not counted), now
  `flux_stats.reading.digits_written_out`, which the engine's declaration
  reader imports, so one rule bounds every number read. A cell of at most 1000
  digits reads as before, and every digest and golden is unchanged.
- The outcome-accuracy store keeps the seal it writes. A second `fluxsim
  accuracy register` of a prediction id replaced the sealed record and exited
  0, so a claim could be swapped after its outcome was known. A record is now
  written once: registering the same claim again (a document that seals to the
  same digest) succeeds and writes nothing, and the `--json` result says so
  with `created: false`; a different claim under a registered id is refused
  with the new `FLX-7007`, which names the record and both digests.
- `fluxsim accuracy score` and `fluxsim accuracy record` used a sealed
  prediction without checking it against its `sealDigest`, so a record edited
  by hand was scored, and published with a digest recomputed from the edit.
  Every read now recomputes the seal from the record's fields and refuses a
  record that does not match it, is not a sealed PredictionRecord, or is the
  record of another id than its file's name, with the new `FLX-7008`. `record`
  checks every record in the store, not only those registered at
  `--registered-at`, because an edited `registered_at` would move a record out
  of its registration, and it names every record that fails in one refusal.
  Two ids that differ only by case are one file on a filesystem that ignores
  case (macOS's default): registering the second replaced the first's record,
  and is now refused with `FLX-7008` naming the first.
- The accuracy store no longer follows a symbolic link. A link planted at a
  record's name inside the store sent `register` through it, so it could
  replace another prediction's sealed record. Records are now read and written
  relative to their directory, and the store's directory
  (`<state-dir>/accuracy`) and the `predictions` and `verdicts` directories in
  it are opened with `O_NOFOLLOW`; a link, or the wrong type of file, where a
  record or one of those directories belongs is refused with the new
  `FLX-7009`, wherever the link points, and the file it points at is not
  touched. The state directory itself may still be reached through a link. A
  sealed record is published with `link` from a staged file, so it appears
  whole or not at all; a verdict is written through a staged file and one
  `os.replace`, which replaces a link at its name instead of writing through
  it. Records written by earlier builds keep their bytes and verify.
  The seal is a digest, not a signature: the check catches a record changed
  without being sealed again, and the digest `register` prints is what a third
  party checks a record against.

### Development

- An import-linter contract forbids `flux_stats` the whole engine, and the
  modules the kernel may not use (`random`, `uuid`, `socket`, `time`, `os`,
  `secrets`, `hashlib`), so the profiler can import it alone. The kernel's AST
  scan reads it too. The CI job `flux-stats alone` installs its wheel and its
  test group where no engine is installed and runs its tests, and
  `make packaging-smoke` installs the flux-stats wheel alone, with no index,
  and reads the example profile.
- The release workflow builds, attests and attaches four files, the wheel and
  the sdist of each distribution, and uploads flux-stats to PyPI before the
  engine. `scripts/release_guard.py` refuses a tree or a tag where the engine's
  version, flux-stats's version and the engine's `flux-stats==` pin disagree.
  The first-run check runs the engine wheel it builds with the flux-stats wheel
  built beside it.
- The weekly mutation run covers the statistic registry, at a 95% floor for
  each of its two modules. `tests/concordance/test_statistic_diagnostics.py`
  pins every refusal the record reader can raise, column, row and value class
  included, which took `statistic.py` from 90.6% to 97.8% once the arithmetic
  had moved out, so its floor went up from 90% to 95%.
- The weekly mutation run covers `flux_stats.reading` at the reader's 95%
  floor, held by flux-stats's own tests (`packages/flux-stats/tests/test_reading.py`),
  which pin every refusal the reader raises and compare the instant parser
  with the `datetime.fromisoformat` reading it replaced, on Python 3.11 to 3.13.

- The sinks tests skip where pyarrow cannot import. pyarrow 26 needs NumPy 2.0
  or newer, raises `ImportError` at import on NumPy 1.x, and does not declare
  the requirement in its wheel, so pip installs the pair without a word. The
  nightly's NumPy 1.26.0 determinism cells install `.[dev]`, pin NumPy and
  collect the whole tree for `make test-vectors`. pytest 9.1 skips only on
  `ModuleNotFoundError`, so the sinks modules failed at collection and the
  step that holds the pinned digest set exited non-zero. `pyarrow_or_skip`, in
  `tests/sinks/conftest.py`, skips below NumPy 2 and lets an import failure
  stand from NumPy 2 on, where a pyarrow that will not import is a broken
  environment. `dev` asks for pytest 8.2 or newer, the first release whose
  `importorskip` takes `exc_type`. No engine code, digest or golden moved.
- The empty `flux_engine.accuracy._scoring` package is gone, with the
  import-linter contract that fenced it ("accuracy scoring mechanism is not
  wired until v0.3") and the test that pinned it empty. It held a place for a
  proper scoring rule planned for v0.3, which no release has built; the
  engine scores a prediction by plain containment.
- The CLI is one module per command. `flux_engine/cli/__init__.py`, 2,368
  lines, keeps the parser's root, `main` and the dispatch; each command, its
  `configure(sub)`, its worked examples and the functions `main` calls, is a
  module under `flux_engine/cli/commands/`, listed in the order `--help` shows;
  the parser class, the shared flags and the output are `cli/_parser.py`,
  `cli/_args.py` and `cli/_output.py`. `tests/cli/test_help_snapshots.py` holds
  every parser's arguments and every command's `--help`, recorded before the
  split, and `make help-snapshots` rewrites them after a deliberate change. The
  help, the usage errors with and without `--json`, `--version`,
  `describe --self --json` and both entry points print the same bytes as
  before on Python 3.11 to 3.14.

## 0.5.0 - 2026-11-14

A FLUID `INTEGER` column takes a drawn count, a fidelity column can be drawn
given another, the fidelity check counts two categorical columns together,
`validate` and `plan` check a fidelity block before any run exists, and
`plan.json` records every fidelity block's epsilons. That last change moves
the `planDigest` of every bundle that declares a fidelity block, and
`GOLDEN-CHANGELOG.md` has one new row for it. A bundle without a block keeps
every digest. `KERNEL_VERSION`, `SEED_TREE_VERSION` and `TRACE_VERSION` keep
their values.

### Added

- A fidelity column can be drawn given another column of the same expose
  (SEAM-FIDELITY-SPEC §2). `given` names that column, and one weight table per
  level of it takes the place of the column's own weights. A histogram column
  declares `binWeightsGiven`: one `binWeights` list per level, which a grouped
  `marginalHistogram`'s (group, bin) counts state directly. A categorical
  column declares `levelWeightsGiven`: one mapping of level to weight per
  level. The links form a forest: a column has at most one `given`, a cycle is
  refused, a histogram column is a leaf, and each column is drawn after the
  column it is given, whatever the declared order. Every cell keeps its own
  stream, so column-first generation and slices are unchanged, and a root
  column (one drawn given nothing) draws exactly the values it drew without
  the links. A declaration the generator cannot draw is refused at plan
  time with `FLX-3402`. A plan without `given` documents none of the new keys,
  so its rows and its `generatorDigest` do not move.
- `flux_engine.calibrate.structure` suggests which column each column is drawn
  given, offline and from two-way count tables alone. It builds a Chow-Liu tree
  (Chow and Liu, 1968), the selection step of the MST synthesizer (McKenna,
  Miklau and Sheldon, 2021) without its privacy noise, with every numeric
  column a leaf, and `declarations` writes the matching `columns.<name>`
  entries.
- A how-to, "Draw a column given another", declares `given` from a grouped
  histogram's counts and shows the fidelity gate catch the link missing.
- A `levelHistogram` fidelity property (SEAM-FIDELITY-SPEC §2, §4 and §5)
  counts a support column's records per declared level. Grouped by a second
  support column, it commits a two-way count table of two categorical columns
  into S, and the check compares the synthetic table with it group by group,
  in the total-variation form. Its cells are the declared levels, so a value
  outside either column's declared support is refused with `FLX-5005`, and a
  group below `records.min` is refused as every group is.
  `pair_table_from_level_groups` reads its counts back as a two-way table for
  `suggest_tree` and `declarations`. A bundle that declares no
  `levelHistogram` keeps its S, its digests and its rows.
- What the fidelity check covers: every declared link. A histogram drawn given
  a categorical is checked by a grouped `marginalHistogram`, and a categorical
  drawn given a categorical by a grouped `levelHistogram`.
- `fluxsim verify --json` names each declared property of a fidelity check that
  did not land within its margin, under `artifacts.fidelity.<exposeId>.outside`:
  `propertyId`, `property`, `columns` and `refused`, and for a grouped
  property `groupBy` and `groupOrdinals`, the zero-based ordinals of the groups
  that landed outside, in the sorted group order that the `group #N` of an
  `FLX-5005` refusal uses. A property the check refused is listed too, as the
  fidelity record's `outside` row lists it, with `refused` true, and its
  `refusals` entry says why. A group is named by its ordinal and never by its
  key. Before, a property outside its margin left only `"status": "failed"`.
  The list is there whenever the check ran, and empty when it passed.
- The published fidelity vectors, `tests/vectors/fidelity-vectors.json`, are
  `vectorsVersion` 2. `kinds.levelHistogram` is a block of its own, with a
  contract, a committed slice, the digests, plan fragment, counts and
  commitment they pin, and nine evaluation cases for the ungrouped and the
  grouped property: a total variation exactly on the margin and one record
  past it, a link lost with the channel counts intact, a declared level a group
  never holds, a null level under `null: exclude`, and the two refusals. Every
  version 1 key but `vectorsVersion` itself is what it was, and a test pins
  them by digest. A kind is a block of its own because a property added to
  version 1's block would move every digest that block pins. The coverage test
  now asks that the published blocks together name every property kind, and the
  exception that pinned `levelHistogram` outside the file is gone.

### Changed

- `fluxsim describe --self` no longer reports a `synth` capability. ADR 0003
  rules record-level synthesis out, its 2026-11-11 amendment removed the
  `[synth]` extra, and nothing in the engine could use synthcity, so an
  installed copy read as a feature.
- A FLUID `INTEGER` column of a scenario-driven emit takes a drawn count, such
  as the towers `tenancyCount`. Whether the column's source is always a whole
  number is decided at plan time from the declared families: a rate count, a
  bounded normal at scale 0, a constant whole number, or an integer scalar such
  as `moment.eventCount`. A source that is not, such as an amount, stops
  planning with the new `FLX-3303`, where before the run failed on its first
  row with `FLX-3003`, or passed when it had no rows. The renderer still
  refuses a `Decimal` in an `INT` column from every other caller. KERNEL-SPEC
  §9 states the rule.
- `fluxsim validate --json` names the code of a refusal found in one
  Simulation, such as `FLX-4103` for `fidelity: stochastic`, as it already did
  for a refusal of the whole bundle, and the text output points to the code's
  page. It reported `null` before. Problems with different codes still report
  `null`.
- `fluxsim plan` writes every fidelity block it compiles into `plan.json`, as
  SEAM-FIDELITY-SPEC §3 says: "Both `H` and `G` and every `ε` are written to
  `plan.json`." The emit's entry carries the block under `fidelity`, the key
  the block is declared under: `exposeId`, `H`, `G`, the `encoding`,
  `fieldCapacityBits`, and per property its `epsilon`, `margin`,
  `maxNonMembers` and `magnitudeBits`. That is
  `CompiledFidelity.plan_document()`, the fragment the published vectors pin
  as `expect.plan`. Before, `plan` compiled the block and dropped the result,
  so a plan recorded no epsilon, and a reader checking a fidelity record later
  had no planned number to hold it against. The key moves the `planDigest` of
  a bundle that declares a block, and so its run id: a fresh plan lands in a
  new run directory. Its run's `runDigest` moves too, because `run-digest.json`
  records `planDigest`, so a `replay --assert-digest` pin taken from a fresh
  plan needs the new value. A recorded run replays to the `runDigest` it had.
  An emit without a block gets no key, so its `plan.json` and its digests stay
  as they were. A plan recorded by 0.4.0 still applies,
  verifies, replays and ships under this version, under its own run id: no
  stage after `plan` reads the key.
- The failed fidelity leg of `fluxsim verify` names the property. It printed the
  expose id and nothing else, on stdout and on stderr. It now prints one line
  per property that did not land within its margin, worded after `ship`'s
  lines, such as `property 003:mean:amount@market (mean of amount, grouped by
  market): outside the declared margin in group #1`, under the leg line and on
  stderr after `<exposeId>: fidelity check failed`, then one line per refusal
  with its code and reason. A line names fields, codes and group ordinals,
  never a record value. The `error.message` of the `--json` envelope is the
  same text. The refusal of `--update-golden` over a failed leg names them on
  its one line, and in `artifacts.golden.problems`, as `<exposeId>: fidelity
  check failed: property ...`.

### Fixed

- A group whose category is the empty string was held to the ungrouped floor
  of one record rather than to `records.min`, in every grouped fidelity
  property, because the ungrouped group's key is the empty string too. A
  one-record group could reach S. Whether a property is grouped is now read
  from its `groupBy`, so that group is refused below `records.min` with
  `FLX-5005` and named by its ordinal, as every group is.
- Two kinds of fidelity weights that sum to one failed on every draw with
  `FLX-5021` ("categorical weight ... is negative"): a histogram whose
  `binWeights` render to a little more than one in total and whose last bin
  is `0`, such as twelve bins of `2`, one of `13` and a last bin of `0`; and
  `levels` within `1e-9` of one whose NFC-last level is `0`. The rounding
  residue went to that last level, which had no mass to give. It now goes to
  the NFC-last level that can take it. A plan that generated before
  generates the same rows and the same plan digest.
- `binWeights` that are all zero are refused with `FLX-3402` when the plan
  is formed. Before, the refusal came on the first row drawn, so a plan with
  no rows passed.
- A categorical level that cannot be read as its column's type, such as `p`
  on a `DECIMAL(18,2)` column, is refused with `FLX-3402` when the plan is
  formed, whatever its weight. Before, the plan passed, and the first row
  that drew the level raised a bare `decimal.InvalidOperation`, or a
  `ValueError` for `NaN` on an `INT` column. A plan whose bad level is
  declared at `0` used to generate rows and is now refused too. Such a level
  is outside the column's domain, and when it is the NFC-last level it takes
  any positive rounding residue, so a row can still draw it. A `BOOL` level
  other than `true` or `false` follows the same rule and keeps its message.
- `fluxsim validate` checks a fidelity block's properties, as
  SEAM-FIDELITY-SPEC §2 says it does. It read only the block's columns, so a
  malformed property of any kind, such as a `levelHistogram` that carries
  `bins` or a `marginalHistogram` over a `support` column, passed it and was
  refused only by `verify` or `ship`, once a run and a committed slice
  existed. It now runs the parser `verify` uses, offline, and refuses the
  property with the code and the message `verify` gives (`FLX-5030`,
  `FLX-5032`, `FLX-5033` or `FLX-5034`), under the Simulation's id.
- `fluxsim plan` compiles every declared fidelity block before the population
  exists, as SEAM-FIDELITY-SPEC §3 says it does. A malformed property is
  refused there too, with the code and the message `verify` gives; so is a
  tolerance no larger than its encoding error (`FLX-5002`) and a comparison
  wider than its field (`FLX-5001`). `apply` and `run` plan the same way.
  Before, `plan` passed all of these, and the run wrote rows that no check
  could accept. A bundle that planned before still plans, to the same rows.
  Its `plan.json` also records the compiled block now: see Changed.
- A number in a fidelity block that has more than 1000 digits written out,
  such as a range bound of `"1E+99999999"`, is refused with `FLX-5030` by its
  length, before its value is formed. Forming it exactly took minutes, so
  `validate`, `plan`, `verify` and `ship` each stalled on twelve characters.
  1000 is jackson-core's default longest number. It also keeps what an
  accepted number becomes inside CPython's 4300-digit limit on printing an
  `int`: a `maxStateAge` or a tolerance of about 4300 digits made `ship` or
  `plan` stop with a bare `ValueError` in place of its refusal. A block whose
  numbers all have 1000 digits or fewer reads exactly as before. A range
  bound that a property reads already failed the field-capacity check
  (`FLX-5001`) long before that length, but a tolerance or a quantile `level`
  that long used to compile, and is now refused.
- An unquoted integer of more than 4300 digits in a bundle document, or in
  the `flux.lock` that a versioned ref makes the validator read, is refused
  with `FLX-1003`, the code an integer outside the JSON safe-integer domain
  already gets when its digest is taken. PyYAML builds an integer with
  `int()`, and CPython converts at most 4300 digits, so `validate` and `plan`
  stopped with a bare `ValueError` before any reader ran. A value that long
  spelled in hex loaded, and then broke the first message that printed it; it
  is refused the same way. The refusal names the file, the line and the
  column, never the value. A scalar that YAML reads as an integer but that
  has no integer value, such as `0b_` or `!!int ''`, is refused with
  `FLX-3105` in place of a bare `ValueError` or `IndexError`. A lockfile the
  validator never reads still has no say in whether a bundle loads.
- A draw parameter that only the generator reads, such as
  `mean: "1E+99999999"`, is refused by `plan` with `FLX-5030`, by the same
  1000-digit rule and with the same message as a number the check reads.
  Before, the check never saw it, and `plan` stopped in about a second on an
  uncaught `decimal.Overflow` while it drew rows. `validate` does not read
  draw parameters; `plan` is the first command that does.
- A `fidelity` value that is not a mapping, such as `fidelity: oops`, is
  refused with `FLX-5030` ("fidelity must be a mapping") by `validate`, `plan`
  and every command after them. It counted as no block: `validate` passed it,
  and `verify` reported the emit `not declared`. A null value still declares
  no block, as a null extension namespace or entry does.

## 0.4.0 - 2026-11-12

A second vertical, `towers`, and FLUID 0.7.6. No telco digest moved:
`GOLDEN-CHANGELOG.md` gains one row, for the new `tests/golden/towers-public/`
set, and `KERNEL_VERSION`, `SEED_TREE_VERSION` and `TRACE_VERSION` keep their
values.

### Added

- The `towers` vertical pack: a tower company whose subjects are its tenants,
  one operator in one market. Subject attributes `tenancyCount`,
  `monthlyRecurringCharge`, `slaTargetPct`, `chronicSlaBreaches` and
  `monthsToLeaseExpiry`; the signals `sig-sla-breach`, `sig-site-outage` and
  `sig-billing-dispute`; emit aliases for the `tenant_renewal_risk_moment`
  contract; and markets named by ISO country code, so a tenant's market is its
  country. Its derivation draws more chronic breaches and fewer months to lease
  expiry for at-risk and notice-giving tenants. `fluxsim plugins` lists it.
- Arrival shapes per vertical (`flux_engine.runtime.signals.ARRIVAL_MODELS`). A
  tower tenant's breaches arrive days apart, so the towers gap mean is nine
  days. A vertical with no row, telco among them, keeps the default.
- FLUID 0.7.6. The vendored specification (`flux_engine/_vendor/flux_spec`) is
  re-synced to FLUX 0.5.1, which accepts an exact `fluidVersion: "0.7.6"` pin
  and vendors the FLUID 0.7.6 schema. An installed `flux-spec` still takes
  precedence: running a 0.7.6 contract needs a `flux-spec` that carries
  FLUID 0.7.6.
- A golden baseline for the FLUX repository's `examples/towers-tenant-renewal`
  bundle, including the `runDigest` that `fluxsim replay --assert-digest` must
  reproduce.

### Changed

- `fluxsim describe --self` reports `0.5.1` when the vendored specification is
  the one running, and `docs/reference/schemas.md` links each schema family's
  current file (FLUX 0.5.1 kept the 0.5.0 enforcement and manifest schemas).
- CI installs `flux-spec` from the sibling FLUX checkout in the jobs that read
  its example bundles, so an example and the validator that checks it come
  from one commit.
- The `flux-spec` floor is `0.5.1` (`flux-spec>=0.5.1,<0.6`), the first
  release that carries FLUID 0.7.6. An older installed `flux-spec` refuses the
  towers example's `fluxVersion: "0.5.1"` documents (`FLX-3105`).

## 0.3.1 - 2026-11-12

A fix for the HTTP lineage emitter. No pinned digest moved:
`GOLDEN-CHANGELOG.md` has no new row, and `KERNEL_VERSION`, `SEED_TREE_VERSION`
and `TRACE_VERSION` keep their values.

### Fixed

- `OpenLineageHttpEmitter` delivers its events. Since 0.2.0 it handed the
  OpenLineage client a plain dict, which the client refuses, and swallowed
  the error, so with the `[lineage]` extra installed no event reached the
  receiver: `failed` counted each one and `flush()` returned `False`. Events
  now go through the client's HTTP transport, and the body leaves out null
  values, which the NDJSON lines keep. `OPENLINEAGE_DISABLED` still turns
  delivery off.

### Development

- A `Lineage extra` CI job, and `make lineage-extra`, run the lineage tests
  against the real client. `make ci-local` runs that target first and needs
  the extra: `uv sync --extra dev --extra lineage`.

## 0.3.0 - 2026-11-12

Output sinks, and generation several times faster. No pinned digest moved:
`GOLDEN-CHANGELOG.md` has no new row, and `KERNEL_VERSION`, `SEED_TREE_VERSION`
and `TRACE_VERSION` keep their values. Every row, line and digest is the one
0.2.1 produces.

### Sinks

- `fluxsim run --sink NAME:TARGET` writes every stream of a run to a sink,
  after verify and before ship, and records each delivery in
  `sink-receipts.json`; `--sink-opt KEY=VALUE` passes a sink its settings, and
  `fluxsim plugins` lists the sinks.
- `parquet:DIR` and `arrow-ipc:DIR` write files named by the stream's
  `outputDigest`, behind the new `[arrow]` extra.
- `adbc:DRIVER` loads a stream into a database through ADBC, behind the new
  `[adbc]` extra; `uri-env=VAR` keeps a connection string off the command line.
- A how-to, "Load a simulation into a database", and `make bench`, which
  measures what each sink adds to a run.

### Faster generation

- One process makes the same rows in under half the time and a fraction of
  the memory: 100,000 rows of the small telco fixture took 21.4 s and 511 MB,
  and now take 8.3 s and 127 MB.
- `--jobs N`, or `--jobs auto`, on `plan`, `apply`, `run` and `replay` (and
  `FLUX_JOBS`, and `jobs=` in the Python API and the async facade) makes an
  emit's rows in up to N processes and joins them in row order, so the output
  is the one a single job gives. The same 100,000 rows take 1.8 s with 12 jobs.
  Runs in one process share one worker per CPU, a small emit stays in one
  process, and the run summary says how many processes made an emit.
- Workers start with the current directory off their import path and end
  with the process that started them. A script that passes more than one job
  needs an `if __name__ == "__main__":` guard. `fluxsim` sets
  `PYTHONSAFEPATH` for its whole process, so a Python script that a sink or
  plugin starts as a child process does not have its own directory on its
  import path either.
- New public helpers: `core.canonical.canonical_array_bytes`,
  `core.seedtree.stream_entropy_of_label` and `stream_of_label`,
  `core.rng.equal_weights` and `clear_memos`, `generator.paths.CellStreams`,
  `generator.generate_row_slice` and `seam.emit.EmitWriter.from_framed`.

## 0.2.1 - 2026-11-11

Docs and wording fixes; no behaviour change. No pinned digest moved:
`GOLDEN-CHANGELOG.md` has no new row, and `KERNEL_VERSION`, `SEED_TREE_VERSION`
and `TRACE_VERSION` keep their values.

- The README and the tutorial no longer say the package is unpublished or that
  you need a clone and a built wheel, so the PyPI page shows the install line
  that works.
- `fluxsim explain FLX-8030` and its page say "generated evidence prose contains
  a reserved word" and point at the list in `flux_engine/_vocabulary.py`. The
  check itself is unchanged.
- The specifications under `docs/spec/`, the ADR status lines and a few
  comments lose wording that was only meant for the people building the engine.
- The accuracy report links the nightly workflow instead of a run that no longer
  exists.
- `SECURITY.md` supports 0.2.x, `docs/RELEASING.md` describes Trusted Publishing
  as live, the release notes template has one Install section, and
  `CONTRIBUTING.md` says the sibling FLUX clone is optional.
- Packaging metadata: `Documentation` and `Issues` project URLs, and
  `CITATION.cff` carries the version, the release date and the licence.

## 0.2.0 - 2026-11-11

The command is now `fluxsim`, the distribution is now `flux-sim-engine`, and
the licence is Apache-2.0. The engine also gets documentation and an accuracy
program, which found four defects; all four are fixed here. No pinned digest
moved: `GOLDEN-CHANGELOG.md` has no new row, and `KERNEL_VERSION`,
`SEED_TREE_VERSION` and `TRACE_VERSION` keep their values.

- Renamed the distribution from `flux-simulation-engine` to `flux-sim-engine`.
  The import package stays `flux_engine`, and the product keeps its name, the
  FLUX Simulation Engine.
- Changed the licence to Apache-2.0, declared with PEP 639 metadata (`license`
  and `license-files`). `LICENSE`, `NOTICE` and the notice of the vendored
  `flux_spec` copy go into the wheel and the sdist.
- The engine now depends on `flux-spec>=0.5,<0.6` from PyPI instead of a pinned
  git commit, so the package can be installed from an index. The pin-drift
  alert in CI went with the pin.
- Renamed the command from `flux` to `fluxsim`, with no alias. `flux` is the
  command line of Flux CD, and the two collide on a shared `PATH`. The console
  script, `--help`, error messages, the docs and the examples all say
  `fluxsim`. The `FLUX_*` environment variables, the `.flux/` state directory
  and the `flux_engine` package keep their names: they name the engine and the
  specification, not the command. Nothing digest-bearing changed, so no golden
  moved. Text that names the command moved with it, so a host that matches on
  it should expect that: the `stage` of a `--json` envelope for a usage error
  at the top level, before any subcommand, is now `fluxsim`; the
  `error.message` of a usage error starts `fluxsim ...:` instead of
  `flux ...:`; the remediation text in error messages and in `fluxsim explain`
  entries says `fluxsim` where it said `flux`; and so do the `help` strings in
  the command tree of `fluxsim describe --self --json`. The `FLX-nnnn` codes
  themselves did not change.
- Added `fluxsim init <dir>`. It writes a small FLUX bundle (nine documents)
  and its FLUID contract into a directory that is missing or empty, and never
  overwrites anything, so a first run needs no sibling checkout of the
  specification. `fluxsim run . --verify --ship -o out` inside it gives a
  verified run and an evidence pack in seconds. The starter ships as package
  data (`flux_engine/starter/`), and its result is pinned by
  `tests/starter/test_starter_bundle.py`.
- Added `make first-run` and a `First run` workflow. They build the wheel and
  run that path through `uvx` from outside the checkout, with an empty uv
  cache, then check the evidence pack and record the time to first success.
  Linux runs on every pull request; macOS runs weekly. The job is advisory: it
  is not one of the jobs `CI gate` waits for.
  `make packaging-smoke` now also runs `init` and the run from the installed
  wheel.
- Fixed the evidence report naming no bundle when the bundle was given as `.`:
  it began `# Evidence: ` with a blank where the name goes.
- Fixed `-o` pointing at a directory inside the bundle (`fluxsim run . --ship
  -o out` from the bundle directory): the next archive packed the previous
  one, and every re-run grew it. The output directory is left out of the
  staged copy.
- Removed the `calibrate` and `synth` extras. Nothing in the engine imported
  what they installed, except that the default experiment readout used `gbstats`
  whenever it happened to be installed, so the same run could read out
  differently on two machines. `GbstatsReadout` is gone. The readout is now
  always the exact two-proportion interval, with no switch that depends on which
  packages are installed.
- Fixed: `accuracy score` read a registered interval bound of the JSON
  number `0` (or `0.0`) as no bound, so the prediction was scored
  `not-scored` instead of `within-interval` or `outside-interval`. It
  now reads the bounds the way `accuracy register` does.
- Fixed: `accuracy record` published, for every prediction with an
  interval, a digest that was not the `sealDigest` `accuracy register`
  returned, so the record could not be matched to its seals. It now
  rebuilds each prediction with its interval before digesting it.
- Fixed: a run read the caller's ambient `decimal` context in three
  places (the arrival gap rate, a scalar Persona trait's quantisation
  and the equal Persona share). A library caller at a precision other
  than 28 got different events and a run digest that did not replay,
  and at precision 5 the run raised. Those sites now use the kernel's
  pinned context, and `stages.pipeline.execute` runs the whole pipeline
  inside it. Under the default context nothing moves.
- Fixed: a draw whose value or bounds need more digits than the kernel's
  50-digit working precision at the declared scale (for example a
  Persona trait `{dist: normal, stddev: 1.25e43}`) raised a bare
  `decimal.InvalidOperation`. It is now refused with `FLX-5021`.
- Reworked `--help` after clig.dev. Examples come first, printed verbatim (a
  long one continues with a backslash, so it can be pasted), then the options,
  then a link to the command's reference page; the top level also says where to
  report a problem. A typo in a command name suggests the command, a missing
  argument shows that command's worked example, and leftover arguments are now
  reported by the command they were typed to rather than by the program: the
  `stage` of a `--json` usage error for `fluxsim validate . --bogus` is
  `validate`, not `fluxsim`. The command tree of `describe --self --json` is
  unchanged except for one full stop that became a semicolon in the help of
  `--committed-slice`.
- A failing command now says where to read more. A catalogued failure prints
  `more: fluxsim explain FLX-nnnn` and the address of that code's page; any
  other failure says how to get the traceback (`FLUX_DEBUG=1`) and where to
  report it. `fluxsim explain FLX-nnnn` ends with the same address. The
  `--json` envelope is unchanged. **The addresses point into the engine's
  documentation, which is published with the specification's site at
  https://agenticstiger.github.io/flux/engine/.**
- On a terminal, a command in the six-step loop now ends with `next:` and the
  command to run after it, built from the bundle and run id it just used, with
  the flags the next command needs again (`--simulation-id`, `--zone`,
  `--committed-slice`). The lines go to stderr only, never under `--json`, and
  `FLUX_NO_PROGRESS` silences them like the progress lines.
- Added the reference pages for the command line and for every `FLX-nnnn` code
  under `docs/reference/`, generated from the argparse tree and the error
  catalog (`make docs-gen`). `tests/docs/test_generated_docs.py` fails when a
  page is stale, when a code has no page, and when an address the CLI prints
  names a page that does not exist.
- `scripts/register_lint.py` now requires a worked example for every command,
  where it used to require an epilog.
- Added the rest of the documentation under `docs/`, in the Diátaxis layout: a
  tutorial, five how-to guides and four explanations, beside the reference. The
  README is now a front door that points into them. The examples in the
  documentation and in the README run as tests in CI (Sybil), so a page that
  stops working fails the build.
- Added the accuracy program under `tests/accuracy/`: nine families of tests
  that measure whether what the engine does is right, not only whether it
  repeats itself. They cover fidelity metrics on aggregates, goodness of fit for
  every sampler and declared distribution, the fidelity gate's own accuracy,
  metamorphic and schema-driven properties, seed-tree stream quality, journey
  conformance, a determinism matrix and speed, and the last family renders the
  report. A pull-request tier runs at fixed seeds; a nightly tier runs at fresh
  ones. The design is `docs/accuracy/DESIGN.md` and the committed report is
  `docs/accuracy/REPORT.md`. The program is test-only and changes nothing at
  runtime. It found the four engine defects fixed in this release.
- Added a CycloneDX SBOM of the installed wheel to the release assets, and a
  release job that publishes to PyPI through Trusted Publishing, with
  attestations. It runs only when the repository variable `PYPI_PUBLISH` is
  `true`. Every action in the workflows is pinned by commit, and
  `tests/test_workflow_pins.py` keeps it that way.
- Added the community files (`CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`,
  `SECURITY.md`, issue and pull request templates), a DCO sign-off check and
  `make check`, a quick local run of the checks a pull request goes through.

## 0.1.0 - 2026-11-08

First release.

- Added a release pipeline: `.github/workflows/release.yml`,
  `scripts/release_guard.py` with its self-test, `tests/release/` and
  `docs/RELEASING.md`.
- Removed the `tags: ["v*"]` push trigger from `.github/workflows/ci.yml`.
  A tag now reaches the six-cell whole-suite matrix through that file's
  `workflow_call` hook, which the release workflow calls, so one tag runs
  the matrix once rather than twice.
