### Fixed

- `fluxsim init` reads the first starts of a history whose earliest or latest start the profile
  withholds. The profile's outer bin then runs to the year 1, or to the year 9999, and `init`
  dropped the whole histogram, so the entities started evenly over the window. The bin is now cut at
  the window and keeps its count, and the report says that the days inside it are not known. A
  histogram of first starts that still leaves the history without a `start` is named in the report,
  with the reason; only `--json` said so before. A new bundle from such a profile differs from the
  one written before.
