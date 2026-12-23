### Added

- A string identifier can follow the `identifierFormat` its contract declares. List the column
  under the new `identifiers` key of a Simulation, with the share of rows each pattern takes, and
  its values match the format and never repeat. Foreign keys, histories and their projections hold
  the same keys. `verify` holds every value of a listed column to its format, and reports a
  declared format that no Simulation lists. A history takes a format on its natural key and on a
  key of its versions, and no other column. A bundle without the key keeps every byte. Kernel
  0.2.0 only (ADR 0030, KERNEL-SPEC-2 section 6.4).
- `FLX-3422` refuses, at `plan`, a pattern with fewer values than the rows its share gives it.

### Changed

- `fluxsim init` lists every identifier column whose contract declares an `identifierFormat`, at
  equal shares, so a new bundle of such a contract generates those columns in their format instead
  of as 32 hex digits. A contract without a format gives the bundle it gave before, and a format
  the engine cannot use leaves its column out rather than stopping `init`, and the report names
  the column and the reason. So does the format of a column that takes its values elsewhere, unless
  the column it reads declares the same one. With `--clone`, an identifier of the continued
  history's versions or of its events is left out too, and the report says so: a clone adds rows
  past the run, and a format has values for the run's rows alone. The history's natural key and
  every other table keep theirs, except a column that copies one of those identifiers (a foreign
  key, or a snapshot of the history): it has no format either, and the report does not name it
  when it declares the same format.
