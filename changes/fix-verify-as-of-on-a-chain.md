### Fixed

- `fluxsim verify` and `fluxsim ship` read the version of a linked row that is valid on the date in three places where
  they read the first version: a `within` date over a link with an `asOf` entry, a rule that reaches such a link after
  the first link of its path, and a property grouped by a column behind one (`groupBy: <relationship>.<column>`). They
  could pass a run that was wrong, and fail one that was right. **A run that an earlier release passed can fail now**,
  and one it failed can pass, so verify a run with such a link again. No plan, row or digest changes.
- A `within` date that covers no row, since no row reaches a version on its date, is listed as not scored. It read as
  met.
- A property grouped by a column that differs between the versions of an entity is refused (`FLX-8001`) when the link has
  no `asOf` entry, since nothing says which version a row reads. Declare one. A column that is the same on every version
  needs none.
