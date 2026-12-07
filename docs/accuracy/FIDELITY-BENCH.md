# The fidelity bench

The accuracy program ([DESIGN.md](DESIGN.md)) asks whether the engine's samplers and its
fidelity check are right. The fidelity bench asks a different question, from the outside:
when the engine generates data from a profile of some real data, how close is that data to
what it was profiled from, scored by tools other people built and use?

It runs once a night, on its own workflow (`.github/workflows/fidelity-bench.yml`), and it is
optional. It is not part of the pull-request checks, it installs nothing into the engine's
package or its extras, and it never commits anything. Each night's result is a scored table,
as Markdown and as JSON, uploaded as a workflow artifact.

There are two bars.

| Bar | Data | Scored by | Job |
|---|---|---|---|
| 1. Utility against a published reference | Three American Community Survey excerpts from the NIST Collaborative Research Cycle (CRC) archive | SDNist's k-marginal score and unique exact matches, against the archive's own AIM rows | `crc` |
| 2. Multi-table quality | Three small neutral worlds drawn by NumPy: a gym, a library, a garden | The SDMetrics 0.33.1 report properties | `quality` |

Both bars carry a cell that degrades the generator on purpose, and the bench must report
FAIL for it. A bar that cannot fail measures nothing.

## Bar 2: multi-table quality

Each world is two or three related tables whose rows are drawn from stated parameters. A
profile of those rows is written the way a profiler writes one: every column's histogram,
the histogram of a column given another, and the number of children per parent. The bench
runs `fluxsim init --contract C --profile P` and `fluxsim run` on the contract and the
profile alone, then scores the generated rows against the real rows.

The properties are those of SDMetrics 0.33.1 ([SDMetrics](https://github.com/sdv-dev/SDMetrics),
MIT licence), written again in `tests/accuracy/fidelity/s_metrics.py` with NumPy alone:

| Property | Scores |
|---|---|
| Column Shapes | each column's distribution: KSComplement for numbers, TVComplement for categories |
| Column Pair Trends | each pair of columns of a table: CorrelationSimilarity for two numbers, ContingencySimilarity otherwise |
| Cardinality | the children per parent of each relationship, by KSComplement |
| Intertable Trends | each pair made of a parent column and a child column, on the join |
| Data Validity, Data Structure, Relationship Validity | the share of rows that hold a rule: keys unique, values inside the real categories and range, column names, foreign keys that reach a parent |

SDMetrics itself is not used. Its package requires a library under a licence that does not
allow this project to depend on it, so the definitions are reimplemented and each is pinned by
a hand-worked case in `tests/accuracy/fidelity/test_quality_report_definitions.py`. The
reimplementation follows the published definitions; it has not been cross-checked against the
package's output, and a column with missing values is refused rather than scored.

**Bar.** Each quality property scores at least 0.90, and each diagnostic property exactly 1.0.
Every row of the table also shows the ceiling: the score a second draw of the same world earns
against the first. A world too small for the bar would show a ceiling under it.

**Weakened cell.** The same rows are profiled with every dependency between columns and tables
left out. Each column keeps its own histogram, and the relations are gone. The bench must pass
the real run and report FAIL for this one (`--self-test`, and
`tests/accuracy/fidelity/test_quality_bench.py`).

```text
python -m tests.accuracy.fidelity.quality_bench --out out --self-test
```

Measured so far: at 51 seeds of the real rows (every day of December 2026 and the first twenty
of January 2027), every case passed in every world, with the lowest quality score 0.9155
(library, Intertable Trends). The weakened run failed Column Pair Trends and Intertable Trends
at every seed in every world, and Cardinality at every seed in the library and at 47 of 51 in the
gym, and at none in the garden. The self-test therefore requires only the first two.

What the engine reads from a profile bounds what a world can hold. A column drawn given a
column of the parent row cannot itself be the column a child is drawn given, so the worlds
avoid that chain.

## Bar 1: SDNist against the CRC's AIM rows

The NIST CRC Data and Metrics Archive ([doi 10.18434/MDS2-3024](https://doi.org/10.18434/MDS2-3024))
holds the excerpts `ma2019`, `tx2019` and `national2019`, and for each the deidentified data
that AIM from SmartNoise produced at epsilon 1, 5 and 10. The bench scores the archive's own
AIM data with [SDNist](https://github.com/usnistgov/SDNist) 2.4 and scores this project's
output with the same SDNist in the same job, so the two rows are measured alike.

The route for one excerpt and one epsilon:

1. Read the pinned archive members by HTTP range requests. The archive is about 710 MB; the
   bench reads a few megabytes. Each member is checked against its sha256 in
   `tests/accuracy/fidelity/crc_pins.json`, and no CRC data is kept in the repository.
2. Write a FLUID contract for the archive's "simple" feature set, with every column over the
   levels the excerpt holds. Three numeric columns are read at a coarser grid, as the lower
   edge of a bin: `AGEP` in fives, `PINCP` in steps of 20,000 and `POVPIP` in steps of 25
   (see "Coarsened columns and delta" below).
3. Release a profile with `fluid profile --privacy-unit ... --rho ...` from forge
   (`data-product-forge[privacy]`, the latest release), under differential privacy.
4. `fluxsim init --contract --profile`, then `fluxsim run`, and write the rows as a CSV in the
   excerpt's column order.
5. Score that CSV and the archive's AIM CSV with `python -m sdnist.report`, and read the
   k-marginal score (0 to 1000, higher is better) and the unique exact matches (the share of
   generated records that equal a target record unique in the target, lower is better) from
   `report.json`.

SDNist pins old NumPy and pandas, so it runs in a virtual environment of its own and the bench
starts it as a program. The bench imports no SDNist, and the engine's package, its extras and
the default test run do not either.

**From epsilon to rho.** Forge states a release as a zero-concentrated loss rho. A rho release
is (epsilon, delta)-DP for `epsilon = rho + 2 sqrt(rho ln(1/delta))` (Bun and Steinke, 2016),
which solves to

```text
rho = (sqrt(epsilon + ln(1/delta)) - sqrt(ln(1/delta))) ** 2
```

The bench takes delta = 1e-9, because the archive does not state one for its AIM rows, and
rounds rho down to ten decimals so the stated loss never exceeds the target. Forge refuses a
rho above 1. An archive row whose epsilon needs more is listed in the table as outside the
release range and is not scored.

**Coarsened columns and delta.** The release reads each column as a declared set of levels,
like an enumeration, and its cost grows with the size of those sets. A numeric column such as
`AGEP` (age), `PINCP` (personal income) or `POVPIP` (income as a percentage of the poverty
line) has far more distinct values than a categorical column, so left as it is, its domain is
too large for a release built over enumeration-style domains. The bench therefore reads those
three at a coarser grid: `AGEP` in steps of 5, `PINCP` in steps of 20,000 and `POVPIP` in steps
of 25. SDNist cuts the same columns into bins of its own before it scores them, so the scores
stay comparable, but the archive's AIM run did not coarsen the data, and that is a difference
between the two sides of the table.

Delta is 1e-9. It sits far below 1/n, where n is the number of rows of the excerpt: 7,634 for
ma2019 (1/n is about 1.3e-4), 9,276 for tx2019 (about 1.1e-4) and 27,253 for national2019
(about 3.7e-5), so delta is four to five orders of magnitude under 1/n, the usual guide for how
small it should be. The archive states no delta for its AIM rows, so this is the bench's own
choice. Epsilon becomes rho by the formula above: rho about 0.0118 at epsilon 1, 0.27 at
epsilon 5 and about 0.98 at epsilon 10.

**Bar.** The k-marginal score is at least the AIM row's less 75 points, and the unique exact
match share at most the AIM row's plus half a point. The margin is a proposal read from the
first measured rows, not a claim of parity with AIM, and it is meant to tighten as the gap
closes:

| ma2019, simple features | AIM row (k-marginal, unique exact matches) | This route (k-marginal, unique exact matches) | Cliques |
|---|---|---|---|
| epsilon 1 | 855, 0.00% | 832, 0.01% | AIM |
| epsilon 5 | 905, 0.11% | 850, 0.10% | MST |
| epsilon 10 | 918, 0.28% | 854, 0.11% | MST |

A run with every clique removed scores 345 at epsilon 1.

**Clique selection.** Forge chooses a release's cliques with AIM by default. On this table
OpenDP 0.16.0's AIM released at rho 0.0118 (epsilon 1) and refused at rho 0.27 and 0.98 (forge
reports `profile_release_selection_failed`, after minutes of work). The bench therefore uses AIM
up to rho 0.1, MST above it, and MST again if AIM is refused below it. Every row of the table
and of the JSON names the method that ran in a `Cliques` column (AIM, MST, or "MST (after AIM
refusal)" for a fallback, and "none" for the weakened cell), and each table opens with one line
such as `cliques: 1 AIM, 2 MST (fallback after refusal: 0)`. A fallback is never silent. MST scores lower than AIM does, so part of the gap at epsilon 5 and 10 is the method.

**Weakened cell.** After the first scored row the bench regenerates from the same release with
every clique removed, so the generator holds each column on its own and no relation between two
columns, and the bench must report FAIL for that cell.

**Schedule and cost.** `ma2019`, the smallest excerpt, runs every night. `tx2019` and
`national2019` run on Mondays (UTC), on a manual run with `weekly` set, and on a pull request
that changes `tests/accuracy/fidelity/` or the workflow file, where both jobs run in full, all
three excerpts included. That run has read-only permissions and no secrets, so it can neither
push nor publish, and a fork's pull request runs the same way; its output is the artifact and
the job summary. Each job has a timeout (20 minutes for `quality`, 60 for `crc`), and a newer
push to the pull request cancels the older run. Measured on one laptop with other work running
at the same time:

| Excerpt | Rows | Wall time | What was run |
|---|---|---|---|
| ma2019 | 7,634 | about 8 minutes | epsilon 1, 5 and 10, and the weakened cell |
| tx2019 | 9,276 | about 4 minutes | epsilon 1 and the weakened cell |
| national2019 | 27,253 | about 7 minutes | epsilon 1 and the weakened cell |

Most of the time is the release at epsilon 1 (about 1.5 to 5 minutes) and SDNist, which scores
a CSV in about 25 seconds. Epsilon 5 and 10 each add about a minute for MST and half a minute
for each SDNist run. The first epsilon 1 rows of the other two excerpts, against the archive's
AIM rows, were 821 against 859 (tx2019) and 786 against 772 (national2019).

```text
python -m tests.accuracy.fidelity.crc_bench --excerpt ma2019 --workdir work --out out \
    --fluxsim path/to/fluxsim --forge path/to/fluid --sdnist-python path/to/sdnist-env/bin/python
```

## What the bench does not show

The worlds of bar 2 are small, drawn by NumPy from simple parameters, and the same family of
dependencies is in the profile and in the real rows, so the scores say how well the engine
carries what a profile states, not how it fares on any particular real data. Bar 1 coarsens three
columns, which the archive's own AIM run did not, and its delta is a convention of the bench.
A pass on either bar is a measurement at the stated sizes, not a guarantee.

## Credit

SDMetrics (MIT licence, copyright MIT Data To AI Lab) defines the quality and diagnostic
properties of bar 2. SDNist (NIST, public domain) and the NIST CRC Data and Metrics Archive
(NIST) define the scores and supply the data and the reference rows of bar 1.
