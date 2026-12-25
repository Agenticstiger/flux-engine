### Fixed

- `fluxsim verify` scores the rules of a table whose parent table is hidden (`hidden: true`). One line that needs the parent's
  rows was enough for none of the table's rules to be scored: the `minChildren` or `parentWhen` of a `counts` entry, a
  history with `parent.lifetime`, a conditional link, an `asOf` link or a rule over a path. A run whose rows broke another
  rule of that table passed, with a note. Now only the lines that need the hidden table are left out, and `rules.notScored`
  lists each with the table. A copy through a hidden table is listed there too, no longer in the notes, and so is its
  sentinel, which was not named at all.
  **Upgrading:** a run that passed can fail now, also one made by an earlier version when it is verified again. Its rows did
  not change: they break a rule that was not scored before. `verify` names that rule on its `rules <table>` line, with the
  share of rows that hold it and `(violated)`, `(outside its band)` or `(outside its target)`, and `--json` lists it in `rules.emits` with
  `met: false`. Correct the rule or its limit, or make a new run.
