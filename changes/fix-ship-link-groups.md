### Fixed

- `fluxsim ship` packs a run whose property is grouped by a column of a linked row (`groupBy: <relationship>.<column>`)
  when the run is checked against its pinned profile. `fluxsim verify` passed such a run, and `ship` then withheld it with
  `FLX-5037`, saying that the profile holds no such column. Nothing wrong was packed. Every release since 0.10.0 does
  this, 0.19.0 included.
