### Fixed

- `fluxsim init --history` no longer refuses its own bundle (`FLX-3403`) when the profile counts a
  column the file tracks by another column of the table, or another column by it, or when the column
  the file ends its entities on would be drawn given another. Such a pair is left out, and the
  ledger lists the statistic as unused, with that reason.
