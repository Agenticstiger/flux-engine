### Changed

- A summary over children reads each chunk of child rows only as far as the children of the rows its call sets, where
  a chunk ran to a multiple of 4,096 rows however few of its rows the call's parents named, and it kept one chunk, so
  a parent whose children ran across the end of a chunk made both again for each of its summaries. A pass now keeps
  the last two chunks. In the invoice world at 4 jobs the run drew 1.10 times one job's Philox blocks and read 1.17
  times its parent rows; it draws and reads as many as one job does, and one job draws 919,158 Philox blocks where it
  drew 1,210,870. Bytes are unchanged at every job count and across shards.
- A foreign key that picks its parents at random names parent rows all over the parent, so every worker worked most
  of that parent's column out for itself. The process that starts the workers now works the column out once, for every
  row of the parent, and hands it over with the other per-run tables. It does so when the parent has at most 262,144
  rows and no more rows than the children that name it, and a column that does not qualify, or any column in a run with
  one job, is read as before. At 4 jobs the history world reads 0.21 times one job's parent rows where it read 2.86
  times, the chain world 0.34 times where it read 1.14, and the temporal world 0.71 times where it read 1.25. The
  process that starts the workers draws the ids of every parent row once, so the temporal world draws 1.12 times one
  job's Philox blocks where it drew 1.07 times. Bytes are unchanged at every job count and across shards.
