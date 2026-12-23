### Added

- `fluxsim verify` and `fluxsim ship` compare the statistics a fidelity block declares over a relationship (`relationships`,
  with its `rules` and `expressions`) with the pinned profile's. Each is counted on the run's joined rows, the child rows
  that find their parent row, and compared as a column's histogram is. Until now every such statistic was recorded as
  outside, so a block that declared one could never pass. `verify` also notes how many rows a statistic leaves out, and
  why, beside what the profile counted.
- A statistic over a relationship that has no one answer is refused, which fails the check: the parent repeats a key or
  keeps versions under it, the rule is a dependency or a summary over child rows, or the run did not write a table or a
  column it reads.
