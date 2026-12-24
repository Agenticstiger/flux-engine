### Fixed

- `fluxsim init` no longer refuses its own bundle when a joined-row histogram (profile format `1-8-0`) would have a rule draw a
  column the engine cannot draw there: one with NULLs under a rule that allows no violation, one that a date statistic, a
  dependency, a `derive` or a copy already sets, a key, a column in a circle of rules, and a date read over an `asOf` link among others. When the plan
  refuses a bundle and accepts it without such draws, `init` leaves out those it refuses and keeps the rest. The ledger lists
  each histogram left out as unused, with the plan's reason. This comes before a projection, a history or a date
  within its parent's lifetime is left out, and works with `--history` and `--window` too.
- `fluxsim init` no longer writes a bundle that the plan it makes of it refuses because of a table of periods, events or snapshots.
  It made that plan to count the rows of a periodic table, was refused, and wrote the bundle all the same. That plan still
  stops at a row budget of its own (2,000,000 counted rows), and a bundle it refuses at a smaller scale is planned at its full size only when the
  bundle's tables hold at most 1,000,000 rows together. Beyond either, run `fluxsim plan` as before.
- When `fluxsim init` cannot write a bundle in any way, it reports the refusal of the bundle the profile asks for, without the draws
  above. It reported the last refusal, which could be about what was missing after it had left out the history.
