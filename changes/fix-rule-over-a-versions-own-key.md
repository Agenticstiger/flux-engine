### Fixed

- `fluxsim plan` accepts a rule that reads a tracked column, a validity column or a column a rule sets of a table with
  a `history` through a relationship that names one version: by the version's own primary key, or by the entity's key
  and the validity start together. `plan` refused the rule (`FLX-6106`) with the advice to declare an `asOf` entry,
  and refused that entry too (`FLX-3403`), since an `asOf` link is by the entity's key alone.
