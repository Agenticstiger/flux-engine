### Fixed

- `fluxsim clone export` gives each version the clone added its own value of every key its contract keeps unique. It did
  so for the surrogate key only, so a history with a `unique` entity beside its primary one repeated that key from the
  version before. The value goes on from the column's layout, as the surrogate key does. Make an existing export of such
  a clone again, into a new folder.

### Changed

- `fluxsim plan`, `fluxsim clone start` and every command that plans a bundle (`run`, `apply` without `--run-id`,
  `clone try`, `clone up`) refuse (`FLX-3403`) a continued history with a unique key that cannot go on past its recorded
  rows, and an events emit that reads another unique key of its history. A key can go on when it is a STRING or UUID
  identifier, or an INT with no declared range or bins. The message names the column. Declare the key so, or take the
  `unique` entity off it. A clone that was started before still resumes and verifies, and `fluxsim clone export` refuses
  it with the same message. A short STRING key has room for a limited number of rows, and an export whose versions run
  past it is refused, as it is for the surrogate key.
