### Fixed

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
