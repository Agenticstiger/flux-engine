### Fixed

- A correct run could fail `fluxsim verify` when a rule counts a table's rows and no other rule reads a column of it.
  `verify` compared the rule with a count of 0 instead of the real one. For a `count` aggregate of the contract, every
  parent with a child was then a violation, and the run failed with a line such as `account_invoice_count 60 of 300
  (20.00%) (violated)`. For `COUNT(CHILDREN.<table>)` in a `check` of the bundle, the line showed a wrong share and failed
  nothing. A path inside an aggregate's argument could miss a table it crosses in the same way. Every release since 0.10.0
  has this. No row and no digest changes: run `fluxsim verify` on the run again.
  **Upgrading:** a rule that held only because it saw a count of 0, such as `COUNT(CHILDREN.<table>) <= 3`, is now scored on
  the real rows, and a run can fail over the limit it states.

### Changed

- `fluxsim verify` holds a rule of the bundle to the limit it states, also when the rule generates no column: a `check`
  under `rules` with `mustBe`, `mustBeLessThan` or another band, and no `generates`, now fails the run when its violating
  rows are outside the band. Until now the line showed the share alone. A `check` with no band is still reported and
  fails nothing. This closes the known issue of 0.21.0.
  **Upgrading:** a run that passed can fail now, because its rows are outside a limit its own bundle states. Correct the
  limit, or remove it where the share alone is of interest.
- `fluxsim plan` and `fluxsim validate` refuse (`FLX-3403`) a history whose `parent` is a history too and whose
  `parentWhen` reads a column that can differ between the versions of one parent. Until now one version that met the
  condition was enough, so a parent could get records although its latest version was left out. This closes the known
  issue of 0.21.0.
  **Upgrading:** let the condition read a column that every version of a parent holds alike, or let the relationship
  reference the key of one version, the parent's primary key. Each version is then a parent of its own, and `minChildren`
  holds for each. A plan recorded before applies and replays to the same digest.

- The privacy section of `EVIDENCE.md` no longer says that the engine read no data for a run that pins no profile (`P0`).
  It says that the rows were generated without reading any data, and that a check against records (`--committed-slice`) or
  their counts (`--boundary-state`) reads them and changes no row. The sentence was untrue for a run checked so. The grade
  and its order do not change. This closes the known issue of 0.21.0.
- `fluxsim clone --help` no longer says that any tool can verify a clone's record: a tool has to implement the formats of
  RFC-11 in the FLUX specification.

### Added

- `fluxsim verify` has two more lines for a history with a `parent`: `history:min_children`, the share of eligible parents
  with at least `minChildren` entities, and `history:parent_when`, the share of the other parents with none. Both fail the
  run when a parent breaks them. For a run recorded with a condition that is now refused, the lines say that a parent
  counts as eligible when any one of its versions meets it. When the parent table is hidden the two lines are left out, with
  a note.
