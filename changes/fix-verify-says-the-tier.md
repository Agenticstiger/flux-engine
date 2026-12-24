### Added

- `fluxsim plan` and `fluxsim run` name the tier of the pinned profile in one line when it is not `full`, in the words
  `fluxsim init` uses: `profile tier: distorted (3 columns transformed by scale, shift, permute)`. Until now only
  `init` and `verify` said that a profile had been coarsened or distorted before its release.
- `fluxsim verify` says how far the published figures of a scaled column lie from the measured ones, as the profile
  states it: the widest band of the column's statistics (`under2`, `2to5` or `5andOver`), on the column's `transform`
  line and as `distortion` in `--json`. `fluxsim init --json` holds it too. Plans, digests, rows, scores and scorecards
  do not change.
