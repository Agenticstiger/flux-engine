### Fixed

- `fluxsim init` writes the history of a table whose entity key is a whole number and whose profile
  publishes the key's mean beside its histogram, as a default exact profile does. It cut the key's
  bins to the mean, was left with fewer values than the history has entities and wrote no history.
  Where the cut bins hold too few values, the key now keeps the bins the profile publishes, its
  mean is read and not scored, and the report says so. This holds for `--history` too.
