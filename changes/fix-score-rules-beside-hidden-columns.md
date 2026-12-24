### Changed

- `fluxsim verify` and `fluxsim ship` leave out only the rules that read a hidden column, and score the other rules of
  the table. Until now one such rule left all rules of its table unchecked: contract rules, copies, conditional links,
  sentinels, bridges, `counts` minimums and history lines, with one note under `checks: not run`. Each rule left out
  is now named with the hidden columns it reads, as `rules: not scored -- <exposeId>.<ruleId>`, in `rules.notScored`
  of `fluxsim verify --json`, and beside the scorecard in `EVIDENCE.md`. The first line of `verify` says how many
  there are. When upgrading: a run with a rule on a hidden column can fail `verify`, and `ship` can withhold a table,
  where another rule of that table is broken and was not checked. With a pinned profile, its scorecard gets a row for
  each rule now scored, so its score, its coverage and a declared threshold can come out differently. A run in which
  no rule and no parent's lifetime reads a hidden column keeps its output.

### Fixed

- A history that keeps to its parent's lifetime (`parent.lifetime: true`) no longer fails `fluxsim verify` when the
  parent's end date is a hidden column. The missing date was read as an open end, so `history:within_parent` failed a
  healthy run. With a hidden start the line covered no row and read as met. Both are now listed as not scored.
