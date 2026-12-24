### Fixed

- `fluxsim init` writes a bundle for a contract `derive` whose `percent` band lets some rows violate it when it cannot work out
  the rule's bounds, as for a number that copies a parent's column or a text the profile says nothing of. It refused its own
  bundle (`FLX-6205`), because it left the column nothing to draw those rows from. The column now keeps its own bins or
  levels for the rows that violate the rule, and the summary says so. Where a column of a table it writes has none, `init` names
  it and what the profile lacks. A kept draw also counts as a declared column, so a table `init` left out for declaring none is now
  written, or named in that message.
