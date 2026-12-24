### Fixed

- `fluxsim init` writes a bundle where the contract dates a table by a column (`defaultAggTimeDimension`), a link of the
  table goes to a history, and the profile publishes the days between a date of the linked row and the same column. It
  wrote both an `asOf` and a `within` entry on the column, which the plan refuses as a cycle, and exited 1. The `asOf`
  entry stays, and the pair of dates is listed as unused with the reason.
- `fluxsim init` ends a history on the contract's `lifecycle.endMarker` also where the profile counts the marker's column
  by another column of the table, or another column by it. It left the marker out, with a note, so no entity ended on
  it. The pairs of the column are now left out and listed as unused. **A new bundle from such a profile differs from
  the one written before**; a contract without an end marker gives the same bundle.
- `fluxsim init --history` no longer ends in a refusal of its own bundle where a column of another table is counted by a
  column the file tracks, through a link, or where a noisy release holds such a column in a clique. The statistic is
  listed as unused with the reason.
- A lifetime whose end can only fall after the year 9999 is refused with its code (`FLX-6204`) and what to change. The
  commands ended in `year 10000 is out of range`, without a code.
- The refusal of a rule that reads a column which differs between the versions of an entity (`FLX-6106`) names the rule.
  `fluxsim init` adds which time column the contract can name, for a `derive` as it did for a `check`.
