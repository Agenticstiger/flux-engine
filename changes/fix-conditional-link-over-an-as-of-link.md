### Fixed

- `fluxsim verify` counts, under the line `link:<relationship>` of a `links` condition, every row whose key names a row
  of the target. Where the link has an `asOf` entry too, it left out a row whose key it holds and for whose date no
  version is valid, so a run that had left such a key on a row the condition excludes could pass. Every run `fluxsim`
  is known to write clears the key by the condition alone, so its result does not change; only the count can grow. No
  plan, row or digest changes.
