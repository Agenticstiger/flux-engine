### Changed

- `fluxsim init` declares the statistics over a relationship's joined rows that it writes a rule's `target` or draw from
  (profile format `1-8-0`) in the child's `fidelity.relationships`, each with the default tolerance, so `fluxsim verify`
  compares the run with them. A run of a bundle written from such a profile can therefore fail `verify` where it passed
  before: a run draws one difference or ratio for every parent alike, cuts it to the rule's bounds, and draws a row that
  violates the rule or is not covered by it from the column's own statistics. So its histogram is outside where the difference is
  commonly a large share of the parent's value, or where many rows are of the last two kinds. `init` says so, and the how-to on
  scoring a run says what to do. A statistic that `verify` would refuse whatever the run holds is left out, and `init` prints it with
  the reason. A committed slice cannot answer such a block (`FLX-5039`); the reference page on `init` says how to take the
  entry out. A profile without these statistics gives the same bundle as before.

### Fixed

- `fluxsim init` no longer refuses its own bundle (`FLX-6210`) for a small table when a profile publishes both a column's
  histogram and the joined-row histogram a rule draws that column from. The column's rows are then not allocated exactly.
- `fluxsim init` takes a rule's `target` from the first relationship whose joined rows publish its share. When two
  relationships published one, the last silently replaced the first.
- `fluxsim init` no longer refuses its own bundle (`FLX-6210`, `FLX-3402`, `FLX-3403`) when a joined-row histogram would have a
  rule draw a column that another statistic ties: a grouped statistic, to another column of its table, to a column of a linked
  table, or to a linked row while the rule's band allows violations; the number of a row's children, which is drawn given the
  column; or the table's copula. The column keeps that tie, and the ledger names the histogram as unused with the reason.
