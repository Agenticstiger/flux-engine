### Changed

- A summary over children reads each chunk of child rows only as far as the children of the rows its call sets, where
  a chunk ran to a multiple of 4,096 rows however few of its rows the call's parents named, and it kept one chunk, so
  a parent whose children ran across the end of a chunk made both again for each of its summaries. A pass now keeps
  the last two chunks. In the invoice world at 4 jobs the run drew 1.10 times one job's Philox blocks and read 1.17
  times its parent rows; it draws and reads as many as one job does, and one job draws 919,158 Philox blocks where it
  drew 1,210,870. Bytes are unchanged at every job count and across shards.
