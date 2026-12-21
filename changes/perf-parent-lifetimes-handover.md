### Changed

- A parent emit made whole in the run's own process (at `--jobs 1`, or an emit too small to be worth workers)
  keeps the two lifetime columns its children read through a date within a linked row's lifetime, and each
  child's slice reads them in place of making the parent rows again. A kept table holds 18 bytes a parent row,
  and one run keeps at most 64 MiB of them (about 3.7 million parent rows), dropped when the run ends. Workers
  and `--shard` runs keep none, and their children make the parent rows as before. At `--jobs 1` the chain of
  four related tables with dates takes about a third less time at scale 100. No run, plan or digest changes.
