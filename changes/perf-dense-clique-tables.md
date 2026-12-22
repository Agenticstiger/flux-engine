### Changed

- A conditional weight table that a bundle keeps in its store is held as the array its blob holds, eight bytes
  a cell, and a row is spelled only when a reader takes it. It was rebuilt as nested decimal texts and read as
  exact decimals, 188 bytes a cell at its peak on a table of 500,000 cells; a table of 4,000,000 cells now
  loads and is checked at about 9 bytes a cell. The digest of the plan still spells every row, at a peak of
  152 bytes a cell where it was 297 (200,000 cells). A table keeps the rows last drawn from, at most 1,024 of
  them and about 150 bytes a kept cell, so a table with few, wide rows gains less once it is drawn from. The
  rows, plans and digests are those of the bundle before, and a bundle keeps every byte of its files. The
  limit on a stored table is as it was: the parameter register lists every cell, about 500 bytes a cell, and
  still does. Each worker of a run with `--jobs` receives its own copy of the array, so a run with `n` workers
  holds a table `n + 1` times.
