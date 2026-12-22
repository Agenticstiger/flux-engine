### Changed

- A run with workers hands the slices of a child whose dates fall within a parent's lifetime the lifetimes
  of the parent's rows, where the parent emit is in the pool too. The parent's slices return the two
  columns the child reads (18 bytes a row), the run puts them together in slice order, writes them as
  files into a private directory of the temporary directory, and the child's slices map them read-only
  instead of making the parent rows themselves. The directory is removed when the pool shuts down, also
  after a refusal or a killed worker, and one left by a killed process is swept by the next run that writes
  a table. A run writes at most 64 MiB of tables, first come first served; where no table can be made (a
  `--shard` run, a table that does not fit, a file that fails its check) the child makes the parent rows as
  before. No run, plan or digest changes.
- A run with workers that fails waits a bounded time for its workers to end: they are
  asked to stop, then terminated, then killed, so a worker that ignores SIGTERM can no longer hold the
  run open.
