### Fixed

- `fluxsim plan` refuses (`FLX-3403`) a table with a `history` whose primary or `unique` column is the foreign key of
  a relationship too, when an entity can have more than one version. A history copies a foreign key on every version
  of an entity, so the versions shared the key: 200 versions of 60 entities held 60 keys. The message names the column
  and the relationship. Declare the key on a column of the version's own. **A bundle that 0.20.0 planned can be
  refused now**; a recorded plan runs and replays as before, and **`fluxsim verify` fails a run that wrote such a
  table**. That of 0.20.0 passed it, unless the relationship was `one_to_one` or another table pointed to the key.
