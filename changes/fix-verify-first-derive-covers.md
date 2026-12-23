### Fixed

- `fluxsim verify` counts a row under the first `derive` rule that covers it, in declared order, when several rules set
  one column, as the run does. It counted the row under every rule whose `when` held, so it was wrong both ways: a right
  run could fail on a later rule, and a run that broke a later rule with a `percent` band could pass, because the rows
  of the first rule diluted its share, and `ship` then packed it. A run that 0.19.0 passed can therefore fail now, and
  it did break its rule. No plan, row or digest changes, no scorecard row does, and a contract or bundle with one
  `derive` rule on each column reads as before.
