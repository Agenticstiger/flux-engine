---
title: "How dependence is drawn, and where it stops"
description: "How FLUX makes columns and tables that go together, through cliques, rank correlations, given columns and counted children, and which patterns it does not reproduce."
---

# How dependence is drawn, and where it stops

FLUX draws the links between columns that a [profile](../reference/glossary.md#profile) publishes or a [bundle](../reference/glossary.md#bundle) declares, and no others. This page covers four ways to draw a link between the columns and tables of a run, and each covers one kind of link. It says what each needs, what you give it and what you get, and then lists what FLUX does not reproduce. A bundle can declare other kinds of dependence too: dates that follow a parent's lifetime or an entity's history ([Time](./time-in-a-run.md)), and columns that a rule sets from others ([ADR 0008](../adr/0008-flux-expr-2-derived-columns-and-rules.md)). The research page [Foundations](../research/foundations.md) says the whole in one line: the rows reproduce only the dependence a profile publishes or a bundle declares.

## The example this page keeps using

Take a table of customers with three columns: plan, market and spend. In real data they go together. Premium plans are common in one market, and big spenders sit on premium plans. A second table holds invoices, and each invoice has line items. Business customers have more invoices than personal ones.

**Dependence** means this: knowing one value changes what you expect for another. If FLUX drew each column on its own, every column would keep its own [histogram](../reference/glossary.md#histogram) (a count of values per range or category) and every link would be lost.

## Four ways to draw a link

### Way 1: columns in a clique are drawn together

A **clique** is a small set of columns whose joint counts a profile publishes, for example plan and market together. FLUX arranges the cliques of a table into a **junction tree**, a tree that fixes an order of the columns (a forest, if the cliques fall into separate parts). Each column is then drawn given the columns its clique shares with the clique above it in the tree, and the columns of its own clique that were drawn before it. The order does not depend on the order of the cliques in the profile ([ADR 0021](../adr/0021-clique-marginals-are-drawn-through-a-junction-tree.md)).

You give it: cliques in a profile. A number column joins a clique as its bin, the range it falls in, and that needs a profile of format 1-4-0 ([ADR 0036](../adr/0036-binned-number-columns-join-clique-marginals.md)). A clique that holds a binned column also needs kernel 0.2.0: under kernel 0.1.0, `init` passes it over. You get: rows whose joint counts follow each clique. The code is `flux_engine/calibrate/junction.py` (`junction_tree`) and `flux_engine/author/cliques.py` (`draw_cliques`). A set of cliques with no junction tree is refused (`FLX-3402`), which `tests/calibrate/test_junction.py::test_cliques_around_a_cycle_have_no_junction_tree_and_the_refusal_names_them` holds.

### Way 2: number columns get a stated rank correlation

A **rank correlation** says how far two columns rise and fall together, whatever their histograms are. FLUX draws number columns together through a **Gaussian copula**, a method that links columns by their ranks while each keeps its own histogram ([ADR 0035](../adr/0035-number-columns-are-drawn-through-a-gaussian-copula-of-published-rank-correlations.md)).

You give it: one measure, Kendall's tau or Spearman's rho, with a value for each pair you want linked, from a profile of format 1-4-0 or typed into the bundle. A pair left out is held at 0. It needs kernel 0.2.0: under kernel 0.1.0 the plan is refused with `FLX-3105`. You get: columns that each keep their histogram and carry that correlation. `verify` scores the match within a tolerance, 0.05 by default, and ties in a column weaken it. If the pairs cannot all hold at once, the plan shrinks the latent correlations towards zero by one factor and records it as `alpha`, and `verify` does not widen its tolerance for it. The code is `flux_engine/core/copula.py` (`plan_copula`, `shrink`), and `tests/kernel2/test_copula.py::test_an_infeasible_matrix_is_shrunk_to_the_edge_of_passing` holds the shrink. Steps are in [Draw number columns together](../how-to/draw-number-columns-together.md).

### Way 3: a column is drawn given another, or given the bin of a number

Here each value of one column gets its own histogram for another. Each market gets its own histogram of spend, so spend follows the market. The parent can be a category or one bin of a number column ([ADR 0036](../adr/0036-binned-number-columns-join-clique-marginals.md)).

You give it: weights per parent value, counted from a grouped table. A binned parent needs kernel 0.2.0, and under kernel 0.1.0 it is refused with `FLX-3105`. You get: rows where the child follows the parent. `fluxsim init` writes a column given a category from a profile's grouped statistics, choosing the links by mutual information with a Chow-Liu forest, a tree with at most one parent per column ([ADR 0014](../adr/0014-init-reads-every-statistic-a-profile-publishes.md) section 4, `flux_engine/calibrate/structure.py`). A column given a bin comes from a clique, or from a bundle you write. Steps: [Draw a column given another](../how-to/draw-a-column-given-another.md) and [Draw a column given the bin of another](../how-to/draw-a-column-given-the-bin-of-another.md). The tests are `tests/calibrate/test_structure.py::test_chain_recovers_channel_market_amount` for the forest and `tests/seam/test_binned_given_block.py` for a binned parent.

### Way 4: children are counted per parent, and child columns follow the parent

A foreign key that picks a parent for each child on its own leaves some parents with no child, such as an invoice with no line ([ADR 0016](../adr/0016-children-per-parent-are-counted.md)). FLUX decides how many children each parent has first, then lays the child rows out parent by parent. A parent's number of children can follow one of the parent's columns ([ADR 0037](../adr/0037-child-columns-and-child-counts-follow-their-parent-and-a-unit-can-follow-its-children.md)). A child column can copy a parent's value or be drawn given it ([ADR 0022](../adr/0022-rows-read-their-linked-rows.md), [ADR 0023](../adr/0023-a-catalogue-and-the-rows-that-follow-it.md)). A table of two foreign keys, such as enrolments, pairs two counted sides ([ADR 0039](../adr/0039-an-association-table-pairs-two-counted-sides.md)).

You give it: a shape of children per parent, with a minimum if you want one. It needs kernel 0.2.0: under kernel 0.1.0 a counted key is refused with `FLX-3105`. You get: parents that hold the number of children the layout allots them. The code is `flux_engine/generator/counts.py` (`counted_layout`), held by `tests/generator/test_counted_picks.py::test_every_parent_holds_the_children_the_layout_allots_it_and_they_are_consecutive`. Steps: [Give every parent its children](../how-to/give-every-parent-its-children.md).

## Where it stops

Each item names its source.

### What a profile does not publish

- A statistic the profile withholds is not drawn from. `fluxsim init` assumes instead, says what it assumed, and never draws a column as one value unless its profile shows one value; `--strict` refuses the gap ([ADR 0014](../adr/0014-init-reads-every-statistic-a-profile-publishes.md), `tests/author/test_ledger.py::test_strict_writes_nothing_and_names_each_finding`).
- A rank correlation for a pair the profile did not publish is held at zero, and the bundle states it as an assumption ([ADR 0035](../adr/0035-number-columns-are-drawn-through-a-gaussian-copula-of-published-rank-correlations.md) section 3, `tests/author/test_init_copula.py::test_a_pair_the_profile_withheld_is_held_at_zero_and_stated_as_an_assumption`).

### What init records as read but not used

- Every statistic of a profile is listed as used, unused with a reason, or withheld. A grouping the Chow-Liu forest leaves out is unused ([ADR 0014](../adr/0014-init-reads-every-statistic-a-profile-publishes.md) sections 1 and 4). A plain `correlation/1` is passed over, because the copula reads rank correlations ([ADR 0035](../adr/0035-number-columns-are-drawn-through-a-gaussian-copula-of-published-rank-correlations.md)).
- A number column that ties often is left out of the copula, because the rank statistics have no tie correction. A clique draws it only if the profile publishes one (`flux_engine/author/copula.py`, `tie_share`; `tests/author/test_init_copula.py::test_a_tie_heavy_column_is_left_to_the_cliques_and_the_ledger_says_so`).

### Limits on the kind of dependence

- A column has one joint. A copula column is drawn independently of the categorical columns, it cannot be drawn given another column, and it cannot be a `given` parent ([ADR 0035](../adr/0035-number-columns-are-drawn-through-a-gaussian-copula-of-published-rank-correlations.md) section 9, `tests/seam/test_copula_block.py::test_a_column_given_another_is_not_a_copula_column` and `test_a_column_another_is_given_is_not_a_copula_column`). A Gaussian copula also has no tail dependence: the extremes of two columns come together less often than in a heavy-tailed source ([how-to](../how-to/draw-number-columns-together.md)).
- Inside a bin, a number column drawn through a clique or given another column takes its place on its own, independent of every other column ([ADR 0036](../adr/0036-binned-number-columns-join-clique-marginals.md) consequences). A copula column is the exception: its rank correlation holds across bins and inside them ([ADR 0035](../adr/0035-number-columns-are-drawn-through-a-gaussian-copula-of-published-rank-correlations.md)).
- From grouped statistics, `init` writes a tree of two-way links, with one `given` per column, and a binned parent is not read there ([ADR 0014](../adr/0014-init-reads-every-statistic-a-profile-publishes.md), [ADR 0036](../adr/0036-binned-number-columns-join-clique-marginals.md) section 4). Three-way links come from a clique, or from a bundle you write.
- Cliques hold categorical and binned columns. A key, a column a rule sets, a column with a null fraction you declare by hand and a copula column are not drawn from a clique: `init` refuses a clique over the first three, and the plan refuses a copula column in one (`FLX-3402`). A NULL class in a clique is not built, so a column that holds nulls is refused (`FLX-3402`). The one exception is a noisy `nullCount/2` share (profile format 1-5-0), which is set aside and listed as passed over, and `--strict` refuses it ([ADR 0021](../adr/0021-clique-marginals-are-drawn-through-a-junction-tree.md) point 5, [ADR 0036](../adr/0036-binned-number-columns-join-clique-marginals.md) section 6).
- Cliques estimated from measurements are not read (`FLX-5036`), and a copula over categorical columns is not built ([ADR 0035](../adr/0035-number-columns-are-drawn-through-a-gaussian-copula-of-published-rank-correlations.md), `packages/flux-stats/tests/test_profile_cliques_v2.py`).
- Across a link, a child column given its parent's column and other child columns together is not built. Nor is a column given two parents' columns or a grandparent's, or a number of grandchildren ([ADR 0037](../adr/0037-child-columns-and-child-counts-follow-their-parent-and-a-unit-can-follow-its-children.md) section 9).
- A relationship the counted layout cannot place keeps an approximation, in which about `e^-m` of the parents of a class with mean `m` get no child ([how init reads a profile](../reference/how-init-reads-a-profile.md)).
- An association table lays out each side's counts, and the plan records any rows it moves to fit the caps. A profile's joint of the two sides' degrees would need a layout that does not exist ([ADR 0039](../adr/0039-an-association-table-pairs-two-counted-sides.md), what would change this decision). A side cannot take a given column there (`FLX-3403`).

### Limits on size and on order

- A clique holds at most 1,000,000 cells. In a profile of format 1-4-0 a clique holds 1 to 32 columns, a table holds at most 1,024 cliques, and a table's cliques hold at most 10,000,000 cells and ask for at most 40,000,000 cell visits to sum and compare. A profile over a limit is refused (`FLX-5036`). [ADR 0035](../adr/0035-number-columns-are-drawn-through-a-gaussian-copula-of-published-rank-correlations.md) section 10 states the first four limits, and `flux_stats/cliques.py` holds the fifth as `MOST_TABLE_WORK`. The tests are in `packages/flux-stats/tests/test_profile_cliques_v2.py` (`test_the_cells_of_one_clique_are_limited_before_any_count_is_read`, `test_a_clique_of_thirty_two_columns_is_read_and_one_of_thirty_three_is_not`, `test_a_table_holds_at_most_1024_cliques_and_the_limit_is_read_before_any_clique` and `test_a_table_s_cliques_hold_at_most_ten_million_cells_together`) and `test_clique_work.py` (the cell visits). A copula holds 2 to 64 columns, and beyond 64 the columns with the fewest published pairs are left out.
- `init` sends a weight table of at least 1,024 cells to the bundle's store, which holds a table of up to about 8.4 million cells. A larger table, or one spelled to more than 18 places, stays in the Simulation file, where a bound of 4 MiB refuses it (`FLX-3105`). A stored table is loaded and held as its array, at about 9 bytes a cell, and the parameter register lists one of more than 4,194,304 cells as blocks. The digests of a run still spell every cell, at up to about 150 bytes a cell at their peak, which is what the limit bounds. A run of a table past about 5.5 million cells does not ship: its files pass the 256 MiB an evidence archive may hold, and `ship` refuses it and names the largest ([ADR 0021](../adr/0021-clique-marginals-are-drawn-through-a-junction-tree.md#second-amendment-of-2026-12-22-the-register-lists-a-large-stored-table-as-blocks), amended 2026-12-22).
- The copula draws its columns in the order you list them, and a copula check is not scored on a committed slice or a `--sample` verify ([ADR 0035](../adr/0035-number-columns-are-drawn-through-a-gaussian-copula-of-published-rank-correlations.md) sections 6 and 7).
- In an association table the first side follows its parents in row order, and the second side is spread through a permutation ([ADR 0039](../adr/0039-an-association-table-pairs-two-counted-sides.md) consequences).
- A row can read a linked row only under kernel 0.2.0: under kernel 0.1.0 a rule over a link is refused (`FLX-6210`). Under 0.2.0 a rule that sets a key, or a foreign key in any way but a copy or a bounds form over an ordered key laid out densely, is still refused. Even a copy and a bounds form are allowed only on a foreign key whose pick is `uniform` or `declared`, and a rule that sets a foreign key takes no share of violating rows ([ADR 0022](../adr/0022-rows-read-their-linked-rows.md), [rules over a relationship](../spec/EXPR-SPEC-2.md#rules-over-a-relationship)).

## Read next

- [Draw number columns together](../how-to/draw-number-columns-together.md): the steps for a rank correlation, and what its check allows for.
- [How init reads a profile](../reference/how-init-reads-a-profile.md): what each published statistic becomes, and what stays unused.
- [FLUX in plain words](./in-plain-words.md): the wider picture, including what a run does not claim.
