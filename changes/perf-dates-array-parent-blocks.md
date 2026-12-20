### Changed

- The parent rows that a date within a linked row's lifetime reads are made 16384 at a time, and only their two
  date columns are kept, in place of every distinct parent of a slice at once. A large slice holds one block of
  parents, not all that it reaches: in one slice, the payment table of the chain of four related tables with
  dates at scale 100 peaks at 66 MB where it peaked at 84 MB. No run, plan or digest changes.
