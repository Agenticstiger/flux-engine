### Fixed

- `fluxsim init` keeps a number column that is drawn given another inside the range its contract
  declares. The bins of the grouped histogram reached past it, so `verify` failed the run. They are
  cut at the range, and each group keeps its weights inside it. A new bundle whose grouped bins reach
  past the range differs from the one written before.
- `fluxsim init` writes no histogram property that the contract's range puts out of reach. A range that
  leaves few of the records the profile counts keeps the run far from the published histogram, so
  `verify` failed every run. The report names the column and the reason.
