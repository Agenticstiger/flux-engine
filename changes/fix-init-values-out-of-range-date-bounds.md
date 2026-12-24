### Fixed

- A `DATE` bound of a fidelity block may be a quoted number of days since 1970-01-01, such as
  `"20454"`, for the generator as it already was for the check. `fluxsim validate` and `run` refused
  it with `FLX-3402`.
- A `range` whose `min` equals its `max` is a range of one value on any column, and every row holds
  that value. Only a one-column key could have one; any other was refused with `FLX-5030`. A
  `flux-stats` of 0.21 or older still refuses such a bundle, so a profiler or a verifier that reads
  one needs the `flux-stats` of this release.
