### Added

- `fluxsim clone verify` checks the privacy receipt of the run a clone started from. It follows the run's digest
  file to the clone's genesis, the plan to that file, and the receipt to the plan, and reports `pass`, `fail`
  (exit 1), `none recorded`, `not applicable` or `not checked`. The report names what it does not check yet, and ends with the
  badge it supports.
- The clone badge re-checks that chain on every read, on every surface. A receipt that holds reads
  `receipt verified; full checks not run on this head`, with its digest. The word `verified` alone is the
  report of `clone verify`, for a full check that passed with a receipt that holds.

### Changed

- A clone whose run's plan, run digest file or receipt was edited after the clone started reads
  `unverified: the run's evidence does not hold`, where the edited plan used to give another reading.
- `clone export` and `clone fork` refuse a clone whose receipt line fails, and say so.
- In the JSON report of `clone verify`, a run that pins no profile gives `privacyReceipt.status` `not-applicable`
  where it gave `not-recorded`.
- A clone whose run's digest file cannot be read reads `unverified: not checked` on every surface, where a run that
  pins no profile used to read `declared numbers only`.
