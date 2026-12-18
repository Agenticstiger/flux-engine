### Changed

- A periodic emit reads its history's rows from one table a process holds, where each slice of periods made again
  nearly every row it read (a slice holds pairs of versions all over the history). The process that starts the workers
  makes the table and hands it over with the other per-run tables, and a history over two million cells is read a
  slice at a time, as before. In the history world at scale 30 and 4 jobs the run made 77,712 history rows where one job
  makes 12,959; it now makes 12,959. It draws 1.15 times one job's Philox blocks, where it drew 1.38 times, and reads
  2.1 times one job's parent rows, where it read 2.7 times. The time is the same to within 2% (1.78 s and 1.81 s at one
  job, 1.38 s and 1.35 s at four) and the process that starts the workers holds the table, about 2 MiB more at peak.
  Bytes are unchanged at every job count and across shards.
