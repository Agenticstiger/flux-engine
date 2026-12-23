### Fixed

- `fluxsim verify` counts each row of a column with several `derive` rules and a link's sentinel in one line only: that of the
  first rule that covers it, or the sentinel's when that rule is the copy and the link reaches no row. It counted a row an
  earlier rule sets under the sentinel as well, so a right run failed. An earlier rule that reads the link without being a
  plain copy, such as `COALESCE(account.score, 0)`, was taken for the copy: its rows without a link were in no line of its own,
  and one that held the sentinel instead of its value passed. No plan, row or digest changes, and a column with one
  `derive` rule that is a plain copy, or that reads no link, reads as before.
