### Added

- `fluxsim plan` and `run` print a note when a date they draw can take a column derived from it out of
  the range the contract declares for that column. It names the column, its range, the derive and how
  many of the drawn days leave the range. `verify` counted such rows only after the run. A long window
  is looked at on 1,000 days, and the note says so. Nothing is refused, and no plan or digest changes.
