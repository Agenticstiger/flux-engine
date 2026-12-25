### Fixed

- A correct run could fail `fluxsim verify` when a rule counts a table's rows and no other rule reads a column of it.
  `verify` compared the rule with a count of 0 instead of the real one. For a `count` aggregate of the contract, every
  parent with a child was then a violation, and the run failed with a line such as `account_invoice_count 60 of 300
  (20.00%) (violated)`. For `COUNT(CHILDREN.<table>)` in a `check` of the bundle, the line showed a wrong share and failed
  nothing. A path inside an aggregate's argument could miss a table it crosses in the same way. Every release since 0.10.0
  has this. No row and no digest changes: run `fluxsim verify` on the run again.
  **Upgrading:** a rule that held only because it saw a count of 0, such as `COUNT(CHILDREN.<table>) <= 3`, is now scored on
  the real rows, and a run can fail over the limit it states.
