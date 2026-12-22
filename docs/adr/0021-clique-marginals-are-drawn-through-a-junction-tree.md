---
title: "ADR 0021: noisy clique marginals through a junction tree"
---

# ADR 0021: noisy clique marginals are drawn through a junction tree

## Status

Accepted 2026-11-21. Builds on [ADR 0019](./0019-one-privacy-budget-per-profile-release.md), which
lets a profile carry noisy clique marginals and checks that they agree, and on
[ADR 0014](./0014-init-reads-every-statistic-a-profile-publishes.md), whose Chow-Liu forest is the
degree-one case of this record. **Amended 2026-11-28:** a weight table a clique draws given other
columns is cited once in the register, and each of its rows with no mass once
([the amendment](#amendment-of-2026-11-28-a-weight-table-is-cited-once)).

**Amended 2026-12-17:** the status says what is built and what is not.

**Amended 2026-12-22:** a stored table is held as its array, which takes its load and the generator's read of it from
188 to 9 bytes a cell and leaves the limit where it is ([the amendment](#amendment-of-2026-12-22-a-stored-table-is-held-as-its-array)).
A second amendment of that date lists a large stored table in the register as blocks, and raises the cap of a stored
table to 64 MiB ([the amendment](#second-amendment-of-2026-12-22-the-register-lists-a-large-stored-table-as-blocks)).

**Built:** the junction tree and its draw, a weight table cited once in the register, and, from [ADR 0040](./0040-an-artefact-store-read-by-size-then-digest.md), a table of at least 1,024 cells kept in the bundle's store, so the 4 MiB file bound no longer limits it. A stored table is held in memory as the array its blob holds, at about 9 bytes a cell. The register lists a stored table of more than 4,194,304 cells as blocks, and a load restores at most the cells one blob at the cap (64 MiB, about 8.4 million cells) holds. **Not built:** seam digests and a fidelity input that hold a table as its blob. They spell every cell, which is what the cap now bounds. A table past the cap, or spelled to more than 18 places, stays in the Simulation, where the 4 MiB bound still applies.

## Context

Borrow-before-build search: "private-pgm junction tree synthetic data" (2026-11-21); fetched
https://github.com/ryan112358/private-pgm (Apache-2.0) and its `src/mbi/junction_tree.py`
(https://raw.githubusercontent.com/ryan112358/private-pgm/master/src/mbi/junction_tree.py).
Private-PGM measures marginals of cliques of columns under noise, and builds a junction tree
over them: a graph of the maximal cliques with edges weighted by the number of columns two
cliques share, whose maximum spanning tree is the tree. Its construction chooses no root. The
repository was read for the pattern. No code of it is used, copied or depended on, and it is not
a dependency of either distribution. The Chow-Liu forest of `flux_engine.calibrate.structure` is
the degree-one case of the same construction (cliques of two columns), so the machinery is
reused: Kruskal's rule with deterministic ties and a walk from a root.

## Decision

1. **The tree.** `fluxsim init` arranges the cliques of one table into the maximum-weight
   spanning forest of the graph of its cliques, each weighted by the number of columns two cliques
   share (`flux_engine.calibrate.junction`). The cliques have a junction tree exactly when this
   forest has the running intersection property: for every column, the cliques that hold it
   are connected. A set of cliques that fails is refused (`FLX-3402`), naming two cliques that
   hold one column with nothing between them that does.
2. **The root and the order are chosen without a choice.** Each tree's root is its clique with
   the most columns, and of those the one whose sorted column names come first. The walk is breadth
   first from the root, children in the order of their rank by the same key, so the profile's
   order of cliques changes nothing.
3. **Each column is drawn given its separator.** A clique introduces the columns its parent does
   not hold, in the table's declared order. The column at position `j` is drawn given the
   separator and the columns the clique introduced before it (`new[:j]`), so the product of the
   conditionals is the joint the cliques describe.
4. **A conditional is a distribution by one rule.** For each combination of levels of the
   columns it is given, the vector of the clique's noisy counts, summed over the clique's other
   columns, is made a distribution by the rule of PROFILE-SPEC.md section 3a (projected onto the
   non-negative vectors that add up to the vector's noisy total, then normalised). A vector whose
   total is not above zero has equal shares, which the bundle states as an assumption.
5. **Scope.** The columns are categorical. A column that a rule of the contract sets, a key, or a
   column with a declared null fraction is not drawn from a clique. The levels a clique lists for
   a column are the levels the contract declares for it, when it declares them.

## Consequences

- The chain of conditionals reproduces each clique's own distribution when the cliques agree on
  their separators, which the profile reader checks (PROFILE-SPEC.md section 5a). The projection of
  a negative count is the one place where it need not.
- A table with cliques and a table with grouped statistics are drawn by separate rules: columns
  in a clique are never drawn by the Chow-Liu forest.

## Amendment of 2026-11-28: a weight table is cited once

### Context

`fluxsim init` wrote one register entry for every cell of a weight table that a clique draws given
other columns, and every one of them cited the same clique. A private release of ten cliques of up
to five columns, 15,676 cells in all, made a `simulation.flux.yml` of 6,609,382 bytes. Of those, the
register's 17,219 entries took 5.75 MB and the weight tables 0.85 MB. The loader refuses a bundle
file above 4 MiB (`FLX-3105`). The register was also built by comparing every number with every
entry, so its cost grew with their product: about 66 seconds per build for that bundle, which init
builds three times and `run` builds again.

### Decision

1. **A table is cited once.** A column a clique draws given other columns cites the clique's noisy
   counts once, at its whole weight table (`levelWeightsGiven`, or `binWeightsGiven` for a binned
   column). A combination whose counts hold no mass is cited once more, at its row, as an
   assumption with the reason the record gives for it, equal shares. The most specific entry
   decides a number (PARAMETER-REGISTER-SPEC.md section 1), so every number keeps the source it
   had, and the register's counts by source do not change. A table whose every row has no mass
   rests on no count, so it cites the clique nowhere.
2. **Nothing else moves.** The weight tables, the draws and the formats stay as they are: no key and
   no counted position is added. A bundle without cliques keeps its bytes. The first column of a
   root clique, drawn given nothing, still cites its levels one by one: they are few.
3. **The register is found by lookup.** The entry that decides a number is found by the places its
   pointer passes, from the number's own up to its document, one lookup each: a longest-prefix
   match. Whether an entry names a counted number is one lookup in the set of places the counted
   numbers lie under. The answers are those of the comparison they replace, since no two entries may
   share a pointer.
4. **A Simulation too large to load is refused by init.** When the profile holds cliques and the
   Simulation's file would be past the bound the loader holds it to, init refuses it before checking
   the bundle, naming the bytes, the cliques' cells and the remedy: release fewer or smaller cliques. A
   profile without cliques meets the check that follows, as before.

### Consequences

- The release above inits to a `simulation.flux.yml` of 1,245,482 bytes with 1,039 register entries,
  in 15 seconds of CPU, where the bundle written before took 245 with the bound lifted. Its run
  draws the same rows as the run of that bundle, and its run digest is the same at one job and at
  four.
- The register grows with a table's rows that have no mass and with the properties the cliques
  answer, not with every cell. The Simulation still grows with the cells: that release's holds about
  80 bytes a cell, 54 of them in the weight tables, and a release of twelve cliques with more rows
  of no mass about 110. At those rates the 4 MiB bound is reached near 53,000 and 38,000 cells,
  which init now refuses, as the last point above says. Lifting it takes a denser form for the
  tables, under a key present only when cliques are, which is left for a later change.
- For each statistic that would replace an assumption, init counts the register entries it would
  replace. For a clique's table that count is now one per row with no mass, not one per cell.

## Amendment of 2026-12-22: a stored table is held as its array

### Context

A stored table was read back as nested decimal texts, and the generator then read every text as a `Decimal`.
Measured on a table of 500,000 cells, the two forms together held 188 bytes a cell at their peak, over the load and
the generator's read.

### Decision

1. **A stored table is held as the array its blob holds.** The loader keeps the read-only `int64` array, its axes and
   its scale (`flux_engine.store.dense`), and a row is spelled when a reader takes it: the texts of the nested form for
   the readers of the document, and `Decimal` values for the generator. Every text and every key is the one the nested
   form gives, so every reader sees what it saw. The array is the buffer the blob was read into: it is not copied. A row
   the generator reads by its key is kept, up to 1,024 of them for a table, because a cell drawn on its own reads its
   row again; a pass over the whole table keeps none.
2. **The generator reads the array as it read the nested table.** The checks that were made cell by cell are made on
   the array at once, and refuse the same tables with the same text: a binned table whose rows do not hold one weight
   for each bin, and a row with no weight, named by its first key. A table with fewer or more axes than the column has
   given columns is refused at its first row, so that row alone is handed, as nested texts, to the readers of the
   nested form, and the text is theirs. A weight below zero is refused when the blob is read (`FLX-3803`), as before. A table whose names
   are not in NFC, or hold a NUL, is rebuilt as nested texts, where the generator normalises them as it always did.
3. **The limit stays.** The cap of the clique-table type, 32 MiB, and the cells one load restores, 4,194,304, are
   as they were. The parameter register lists every number of a Simulation, and so every cell of a stored table, at
   about 500 bytes a cell in plan and validate (100,000 cells measured, 500.7 bytes a cell with the nested form and
   501.7 with the array), and the record `apply` writes holds one entry for each. Lifting the limit takes a form in
   which the register holds a stored table as a block, which is left for a later change.
4. **Nothing else moves.** The rows a run draws, the digest at one job and at four, the register's citations, the plan
   and the formats are as they were: a run of a stored bundle gives the digest of the same profile written inline.

### Consequences

- A table of 4,000,000 cells, just under the limit, loads and is checked for the generator at about 9 bytes a cell at
  its peak, which includes the buffer the blob is read into. The nested form took 188 at 500,000 cells.
- **The rows a table keeps cost about 150 bytes a kept cell**, 131 to 163 measured on rows of 100 and of 4,000 cells: at
  most 1,024 rows for a table, whatever their width. So a table of 1,000 rows, once every row has been drawn from, is
  back near the cost of the nested form. A draw needs most of that anyway: the generator's memo of drawable rows, 1,024
  over all tables, takes 340 to 380 bytes a cell and holds the same `Decimal` values, and beside it the kept rows add
  0 to 34.
- `generatorDigest` still spells every row of a table: with a level table of 200,000 cells the peak of that step is 152
  bytes a cell, where it was 297, and the digest is the same. The register is unchanged,
  and is now the larger part of a run's memory on a table at the limit.
- **The bound is for one process.** A worker of a run with `--jobs` receives the plan, so it holds its own copy of the
  array at eight bytes a cell: a run with `n` workers holds the table `n + 1` times. Sharing the blob between the
  processes by mapping it, as the two-phase pool does for the lifetime tables, is a later change.
- `fluxsim init` still builds a table as nested texts before it stores it.
- A binned column whose edges a declared range cuts is rebuilt row by row from its table, which holds that column's
  `Decimal` values as before; the bound above does not cover it.

## Second amendment of 2026-12-22: the register lists a large stored table as blocks

### Context

The amendment above left the cap where it was because the parameter register lists every cell of a stored table, at
about 500 bytes a cell in plan and validate. A clique's table is cited by few entries, one for the table and one for
each row that rests on something else, so the source of every cell follows from those entries and the axes.

### Decision

1. **A stored table of more than 4,194,304 cells is listed as blocks**, in register format 1-5-0
   ([PARAMETER-REGISTER-SPEC.md](../spec/PARAMETER-REGISTER-SPEC.md) section 4.1). A block stands for the cells one entry
   decides: its count, its source, its entry and the digest of the blob the cells are in. What the register declares and
   its counts by source are those of the cells listed one by one. The blocks are worked out from the entries and the
   lengths of the axes, so no cell is visited.
2. **The threshold is the most cells a bundle could store before**, and a constant of its own that does not follow the
   cap. A table at or under it is listed cell by cell as before, so every bundle that ran keeps its record, its
   `parameterRegisterDigest` and its plan, and no plan needs a key that says which form it was made with. The tables
   listed cell by cell in one load keep the total they had, 4,194,304 cells together.
3. **A block repeats no value.** The blob's digest is in the plan and is checked before a cell is read, and the
   specification says how a cell's place and its value are read from the blob. A digest of the texts beside it would
   bind the same numbers twice.
4. **A calibration does not move a number in a block** (`FLX-3717`). A fit rewrites a number where the Simulation spells
   it, and a stored table is not spelled there.
5. **A table past the threshold with a name that is not in NFC, or that holds a NUL, is refused** (`FLX-3105`). Such a
   table is rebuilt as nested texts, which no block can stand for.
6. **The cap of the clique-table type is 64 MiB**, just under 8.4 million cells, and a load restores at most 8,388,608.

### What bounds a table now

Every cell is still spelled out in three places, which the cap has to allow for:

- **The digests.** `H` and `G` are taken over the canonical text of the Simulation's block, about 127 bytes a cell at
  their peak (100,000 cells with distinct weights measured), and `generatorDigest` over every row, 152 as measured
  above. For a table at the cap that is about 1.3 GB, at those rates.
- **The fidelity input** of a run holds the block as JSON, about 40 bytes a cell on disk, and `verify` and `ship` read
  it back.
- **An evidence archive** holds at most 256 MiB before compression. The fidelity input and the blob take about 48 bytes a
  cell of it, so a run of a table past about 5.5 million cells, or of fewer with many rows, plans, applies and
  verifies, and does not ship: `ship` refuses it, with the size and the names of the largest files.

Raising the cap to 256 MiB takes these three in a form that holds the table as its blob, which changes what the digests
are taken over and is left for a later change.

### Consequences

- A table of 4,198,400 cells, just past the threshold, with 200,000 rows, was planned, applied, verified and shipped.
  Its register takes 89 kB, where a cell takes about 500 bytes when it is listed. The run digest and the register are
  the same with one job and with four.
- The most memory one process of that run took was 432 MB in `validate`, 765 MB in `plan` with one job, 969 MB in `run`
  with one job, 1,341 MB in `verify` and 1,466 MB in `ship`. The fidelity input is 168 MB, and the archive holds 216 MB
  before compression.
- A worker of a run with `--jobs` still holds its own copy of the array, at eight bytes a cell.
- `fluxsim init` still builds a table as nested texts before it stores it, and a clique over a binned parent meets the
  4 MiB bound on the Simulation file at tens of thousands of cells, so a table of millions of cells is written by a tool
  that writes the blob itself.
- A binned column whose edges a declared range cuts still holds its table as `Decimal` values.
