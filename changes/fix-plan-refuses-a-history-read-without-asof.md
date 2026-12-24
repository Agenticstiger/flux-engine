### Fixed

- `fluxsim plan` refuses (`FLX-6106`) a path into a table with a `history` that does not say which version it reads: a
  `within` date over such a link, and a rule or a `within` date that goes on through it to a further table, when the
  versions of one entity can differ in what is read there (the lifetime's start or end, or the key of the further
  link). The message names the link and the `asOf` entry to declare. The run read the version the row's key picked and
  `fluxsim verify` the first one, so `verify` could pass a run that broke the date and fail one that was right. This
  closes the known issue of 0.20.0 about a `within` date without an `asOf` entry, and the one about a rule that reads
  a further table through a history whose link a `links` condition decides per version. No entry is needed where the
  declarations show that every version holds the same, or where the link names a version by its own key. **A bundle
  that 0.20.0 planned can be refused now.** A recorded plan runs and replays as before; do not trust a `verify` of
  such a run.
- `fluxsim plan` refuses (`FLX-6106`) a `check` that sets no column when it reads a column that the versions of one
  entity can differ in, with no `asOf` entry for the link. It was accepted, while a rule that sets a column from the
  same path was refused. `fluxsim verify` counted such a check on the first version of each entity, and a contract's
  `check` with a band passed or failed on that count. **A bundle that 0.20.0 planned can be refused now**; declare the
  `asOf` entry, and the check is counted on the version valid on the row's date. A recorded plan runs and replays.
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
