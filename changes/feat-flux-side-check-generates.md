### Added

- A FLUX-side `check` in a Simulation generates a column: `generates` names it, as a FLUX setting does for a contract's
  check, with `target` and `distribution` beside it. A date can be drawn between two dates several links away
  (`account.customer.since`), and a number up to `EXTRACT(DAY FROM ...)`, which a contract cannot write. It was refused
  with `FLX-6210`. A bounds form, and any form that reads a link, needs kernel 0.2.0.

### Changed

- An invariant and a FLUX-side rule of one table may no longer share an `id` where a run counts the rows of both by it
  (`FLX-6201`): a bounds form that generates its column, or a rule generated at a target share of violating rows. The
  receipt and the evidence gave one count for the two. Change one of the two ids; the FLUX-side one moves no contract
  digest. A recorded plan that holds such a pair still replays.

### Fixed

- `fluxsim verify` holds a FLUX-side rule that generates to its band. It read none, so a `derive` generated at a share
  of violating rows failed `verify` on the rows the run had made on purpose. A `derive` whose band asks for violating
  rows that the run did not make passed, and now fails.
