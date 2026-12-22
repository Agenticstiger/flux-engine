### Added

- `fluxsim clone verify` checks, for each window, that the changes and ends a clone made follow the law its continuation
  declares. Each window gets up to two statistical lines per continued history: `transitions` (the G statistic of the
  moves of each tracked column, by the level they leave, against the row in force at each change, entries included) and
  `ends` (the ends seen against the hazard each instant at risk carried). A window that holds too little to test, or
  is not complete, says `not-checked`, never a pass, and its counts wait for the next window.
- A line fails the report (exit 1) when a CUSUM over its tests passes a limit that was set by simulating lawful clones
  and rises with the number of tests: over the 1,040 tests simulated, twenty years of weekly windows, at most 1 in 1,000
  lawful clones fails, in every world simulated. Small clones show only large departures: the report gives each window's
  score, CUSUM, limit and counts in a new `statistics` member of `windows[]` in the JSON report.
- The report keeps its list of what it does not check yet: the lengths of versions and the window at the seam, arrivals
  and the population, divergence along entity paths, and entries on dwell and on length rates.

### Changed

- `fluxsim clone export` and `fluxsim clone fork` still refuse a clone that does not hold. One whose rows hold and whose
  statistical lines do not is exported or forked with a warning: the text output names the line and its first failing
  window, and the reports of both, in `--json`, the Python API and the MCP tools, have a new member `statisticalAlarms`,
  `[]` when there is none.
- The JSON report of `fluxsim clone verify` has two new members beside `ok`: `holds`, whether every line but the
  statistical ones holds, and `statisticalAlarms`.
- A verify from a checkpoint runs no statistical line, as it runs no other window line.
