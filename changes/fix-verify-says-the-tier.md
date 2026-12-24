### Added

- `fluxsim plan` and `fluxsim run` name the tier of the pinned profile in one line when it is not `full`, in the words
  `fluxsim init` uses: `profile tier: distorted (3 columns transformed by scale, shift, permute)`. Until now only
  `init` and `verify` said that a profile had been coarsened or distorted before its release.
- `fluxsim verify` says how far the published figures of a scaled column lie from the measured ones, as the profile
  states it: the widest band of the column's statistics (`under2`, `2to5` or `5andOver`), on the column's `transform`
  line and as `distortion` in `--json`. `fluxsim init --json` holds it too. Plans, digests, rows, scores and scorecards
  do not change.

### Fixed

- `fluxsim verify --scorecard-out` takes a file in a folder of the bundle, such as `out/scorecard.json` in a project
  `fluxsim init` wrote. It used to refuse every place inside the bundle directory (`FLX-2125`). A file directly beside
  the bundle's documents is still refused, and so is one in a folder the engine reads or fills: `run/`, where the
  evidence pack puts the run, `store/`, which holds stored tables, and the records of earlier runs. `fluxsim ship` packs what lies in the bundle's folders, except the folder it writes to and state directories.
  A name typed inside the bundle directory that a link further up leads out of it is refused (`FLX-2118`): name a file in
  a folder of the bundle that is no link, or a place outside it.
