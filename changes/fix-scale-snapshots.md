### Fixed

- `--scale` keeps the place of the children among the parents when a foreign key declares `bins` and no `range`. The
  parent's keys moved with the scale and the bins stayed: at scale 2 the children named the first half of the parents, at
  0.5 one parent could take half of them, and `verify` passed. `init` writes such a foreign key for a number column when
  the profile gives neither its values nor the children per parent. The bins now move as the span of the referenced key
  moves, and stay where it stays. Measured in 0.15.0 and 0.21.0. A run made at a scale other than 1 from such a bundle
  is wrong where the parent's keys moved: plan it again. A living clone started at such a scale (`clone up --scale`) has
  to be made again. A recorded plan replays as it was made, and `verify` now names each foreign key it left behind. A
  foreign key that a `counts` entry is `given` keeps its bins, and `plan` and `verify` say so.
- `--scale` above 1 works for a key of one column that declares `bins` and no `range`. It was refused (`FLX-3403`), since
  the bins held the rows of scale 1 only. The keys of events and periodic tables stay as they are declared. The key of a
  snapshot of a history is scaled as before: a range is, `bins` alone are not, and one that declares nothing counts its
  rows. A bundle whose snapshot declares it with `bins` and no `range` can still be refused above 1, and its `verify` can
  fail, above 1 as well as below, when children of the snapshot name keys the history does not hold.
- `--scale` above 10 works on a bundle `init` wrote. The bundle's wide `records` bound was multiplied like a number of
  rows and refused (`FLX-3405`); it now stops at the most rows a table may have. The refusal of a scale that makes too
  many rows names the table.
