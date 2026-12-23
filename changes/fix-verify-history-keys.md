### Fixed

- `fluxsim verify` and `fluxsim ship` check that every key the contract keeps unique is unique in its table. They
  checked only the key another table points to, so a repeated primary key passed in a table nothing points to and in a
  table with versions.

### Changed

- Runs that passed `fluxsim verify` with 0.20.0 or earlier and fail now, with exit 1 and a line that names the table and
  the columns:
  - an export of a clone whose history gained versions, when it repeats a key. One made by 0.19.0 or earlier repeats the
    surrogate key: make the export again. One whose history declares another `primary` or `unique` key repeats that key
    in every release, since `fluxsim clone export` copies it from the version before.
  - any other run whose contract declares FLUID 0.7.7 and a `primary` or `unique` entity, and whose rows repeat that key
    in a table generated from statistics or by a plugin, or in a reference expose. Generation lays such a key out so
    that none repeats, so no such run is known; the check now says so of each run.
- `verify` says how many rows repeat a key that nothing holds, with `not enforced`, and such a run passes as before.
  Those are the keys of a table with no `fidelity` block, whose rows are the run's moments, and a key with a column that
  a history or a projection of one sets: a version's dates, the natural key and the references every version of an
  entity shares, and the values an event or a period copies. A snapshot has one row for each entity, so it is held to
  the keys that include the entity or a key its history holds, and to no other.
- `fluxsim verify` prints how many of the keys are unique (`integrity keys: 6 of 6 unique`), and its JSON result lists
  them under `integrity.keys`.
