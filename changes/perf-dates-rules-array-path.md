### Changed

- A date within a linked row's lifetime is set for a whole slice of rows at a time, in place of one row at a time.
  The parent rows a slice reaches are made together, their lifetimes are read as arrays, the lifetimes of the
  entries that cover each row are intersected, cut at the run's window and at the column's range, and the
  date is drawn with each row's own bound on the same stream position as before. A slice with an entry that
  has an `offset`, a `target` above zero or seasonal `rates`, that reads through more than one link or an as-of
  link, or whose key a rule sets is still set row by row. At `--jobs 1`, a run of the chain of four
  related tables with dates takes about half the time at scale 30 and about a quarter at scale 100. No run,
  plan or digest changes: the bytes are those of the row by row path at `--jobs 1`, `--jobs 4` and `--shard`.
