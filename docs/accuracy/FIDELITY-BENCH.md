# The fidelity bench

The accuracy program ([DESIGN.md](DESIGN.md)) asks whether the engine's samplers and its
fidelity check are right. The fidelity bench asks a different question, from the outside:
when the engine generates data from a profile of some real data, how close is that data to
what it was profiled from, scored by tools other people built and use?

It runs once a week (Sundays, 03:17 UTC), on its own workflow (`.github/workflows/fidelity-bench.yml`), and it is
optional: no job of it is a required check. It also runs on a pull request that changes
`tests/accuracy/fidelity/` or the workflow file, on every push to that pull request (a newer
push cancels the stale run), and by hand. A pull request that touches neither does not run it.
It installs nothing into the engine's package or its extras, and it never commits anything.
Each run's result is a scored table, as Markdown and as JSON, uploaded as a workflow
artifact.

There are two bars.

| Bar | Data | Scored by | Job |
|---|---|---|---|
| 1. Utility against a published reference | Three American Community Survey excerpts from the NIST Collaborative Research Cycle (CRC) archive | SDNist's k-marginal score and unique exact matches, against the archive's own AIM rows | `crc` |
| 2. Multi-table quality | Three small neutral worlds drawn by NumPy: a gym, a library, a garden | The SDMetrics 0.33.1 report properties | `quality` |

Both bars carry a cell that degrades the generator on purpose, and the bench must report
FAIL for it. A bar that cannot fail measures nothing. The two jobs label that cell
differently, and the label is not a verdict on the job:

- `quality` writes two tables. `quality.md` is the real run and must pass. `quality-weakened.md`
  is the weakened run, and its rows for Column Pair Trends and Intertable Trends read FAIL in
  every world: that is the expected result, and the job's self-test exits 0 only when they do.
- `crc` writes one table, with the weakened cell as a row of it. That row reads `caught` when
  the weakened release failed the scoring, as it must, and FAIL when it did not (the bench has
  no bar then, and the job fails).

## Bar 2: multi-table quality

Each world is two or three related tables whose rows are drawn from stated parameters. A
profile of those rows is written the way a profiler writes one: every column's histogram,
the histogram of a column given another, and the number of children per parent. The bench
runs `fluxsim init --contract C --profile P` and `fluxsim run` on the contract and the
profile alone, then scores the generated rows against the real rows.

The properties are those of SDMetrics 0.33.1 ([SDMetrics](https://github.com/sdv-dev/SDMetrics),
MIT licence), written again in the records half of `tests/accuracy/fidelity/s_metrics.py` with
NumPy alone (the file's first half ports SDMetrics 0.33.0 for the profile-only fidelity check, a
separate use):

| Property | Scores |
|---|---|
| Column Shapes | each column's distribution: KSComplement for numbers, TVComplement for categories |
| Column Pair Trends | each pair of columns of a table: CorrelationSimilarity for two numbers, ContingencySimilarity otherwise |
| Cardinality | the children per parent of each relationship, by KSComplement |
| Intertable Trends | each pair made of a parent column and a child column, on the join |
| Data Validity, Data Structure, Relationship Validity | the share of rows that hold a rule: keys unique, values inside the real categories and range, column names, foreign keys that reach a parent |

SDMetrics itself is not used. Its package requires `copulas`, which is under the Business
Source License 1.1, a licence this project cannot depend on, and it reads records through
pandas and scikit-learn. So the definitions are reimplemented and each is pinned by
a hand-worked case in `tests/accuracy/fidelity/test_quality_report_definitions.py`. The
reimplementation follows the published definitions; it has not been cross-checked against the
package's output, and a column with missing values is refused rather than scored.

**Bar.** Each quality property scores at least 0.90, and each diagnostic property exactly 1.0.
Every row of the table also shows the ceiling: the score a second draw of the same world earns
against the first. A world too small for the bar would show a ceiling under it.

**Spread of the unique exact matches share.** A release draws fresh noise each time, so the share on the
grid of an MST cell moves from run to run with nothing changed (tx2019 at epsilon 5 read 0.26% and
0.54% in two runs of the same code). Generation is seeded (`seed: 42` in the bundle), so this spread
comes from the release; a different generation seed from one release adds a smaller spread of its
own (mean standard deviation 0.05 to 0.08 points). The AIM rows read 0.00% in every cell, so the
share is the route's excess over AIM. Measured over the four earlier CI runs (one draw each) and
repeated local releases (up to five of each of ma2019 and tx2019 at epsilon 5 and 10, two of
national2019, each read at the bundle's seed and at two more):

| Cell | Draws | Mean | Standard deviation | Min | Max |
|---|---|---|---|---|---|
| ma2019 eps 5 (MST) | 9 | 0.36 | 0.14 | 0.21 | 0.62 |
| ma2019 eps 10 (MST) | 8 | 0.35 | 0.13 | 0.16 | 0.53 |
| tx2019 eps 5 (MST) | 10 | 0.36 | 0.09 | 0.26 | 0.54 |
| tx2019 eps 10 (MST) | 9 | 0.46 | 0.10 | 0.30 | 0.62 |
| national2019 eps 5 (MST) | 6 | 0.03 | 0.01 | 0.02 | 0.05 |
| national2019 eps 10 (MST) | 6 | 0.03 | 0.01 | 0.02 | 0.05 |
| eps 1, AIM (ma2019, tx2019) | 4 each | 0.00 to 0.01 | at most 0.01 | 0.00 | 0.02 |
| national2019 eps 1 (AIM, one MST fallback run) | 4 | 0.21 | 0.12 | 0.04 | 0.31 |

The pooled standard deviation of one draw over the four ma2019 and tx2019 MST cells is 0.116
points (32 degrees of freedom). The k-marginal moves by 1 to 5 points (standard deviation) in the
same cells, far inside its 75-point margin, so its bar is unchanged.

The AIM-route cells (epsilon 1) were measured at far less: the pooled standard deviation of
ma2019 and tx2019 at epsilon 1 and of the three `national2019` epsilon 1 draws that AIM made
(0.31, 0.24, 0.24) is 0.02 points, and their highest draws are 0.01, 0.02 and 0.31.

The old bar (AIM plus 0.5) sits at the mean of tx2019 at epsilon 10 (0.46), so a single draw
crossed it about one time in three there, and a draw of 0.54 turned a run red. Averaging
over several releases per cell would cost a release, a generation and a scoring each (about
2 minutes per cell per draw) and still sits at the mean, so the bench widens its tolerance from
the measured spread instead, per route, as the margin (0.5) plus 3 standard deviations:

| Route of the release | sd | Tolerance above the AIM row |
|---|---|---|
| MST (a fallback after an AIM refusal included) | 0.12 | **0.86 points** (0.5 + 3 x 0.12) |
| AIM | 0.02 | **0.56 points** (0.5 + 3 x 0.02) |

They are `UEM_NOISE_SD_MST`, `UEM_NOISE_SD_AIM`, `UEM_NOISE_Z` and `uem_tolerance` in
`crc_bench.py`; the route is the one the cell's release used, as the table's `Cliques` column
names it. `--uem-margin` overrides both with one explicit margin. The highest MST draw seen, 0.62,
is 0.24 under its bar, and the MST cell with the highest mean (0.46) is 3.5 standard deviations
under it; the highest AIM draw, 0.31, is 0.25 under its. The k-marginal bar (AIM less 75) and the
two strict known gaps (`national2019` at epsilon 5 and 10) are unchanged.

**Memorising cell.** Beside the weakened cell, the bench scores a route that copies 2% of the
real rows into the generated rows (`MEMORISED_SHARE`, drawn with a fixed seed, from the first
scored cell's generated rows) and must report FAIL for it; the row reads `caught` when the gate
failed it. Copying a share of the rows adds about that share to the unique exact matches share, in
points. Measured on real generated rows of tx2019 and ma2019 against the MST bar of 0.86, a 1% copy was
caught on tx2019 (1.30% and 1.32%) and a 0.5% copy was caught on ma2019 (0.92%), while a 0.2% copy
(0.51% to 0.65%) and a 0.5% copy on tx2019 (0.79% and 0.81%) were not. 2% reads 2.3% to 2.4%, more than twice the tolerance, so
the self-test row does not depend on the draw. To be plain about what the MST bar does not see: a 0.5%
copy on tx2019 (0.79% to 0.81%) is below it, and the gate catches a copy of 1% or more there (0.5% or
more on ma2019).
At epsilon 1 on the AIM route the base share is near zero, so the AIM bar (0.56) catches a copy of
about 0.6% or more (not measured on real rows). The row's k-marginal is held at the AIM row's, so only
the unique exact matches share can catch it, and no SDNist run is added for it.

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
   (`data-product-forge[privacy]`), under differential privacy. The job needs forge 0.40.0 or
   later, the first release with the privacy flags and `--clique-method` that this route uses
   (every release from then on bundles the FLUID 0.7.7 schema the contract declares). The install is
   the latest release on purpose, so the bench follows what users get, and each artifact
   records the versions that ran (forge and SDNist, in the table's notes).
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
of 25. A value is written as the lower edge of its bin, and a null (`N`) is left as the text
`N`, unchanged, in every coarsened column. `POVPIP` tops out at 501 in the data (the archive's
own top code), and 501 stays a bin of its own instead of falling into the 500 to 524 bin.
SDNist cuts the same columns into bins of its own before it scores the k-marginal, so that
score stays comparable, but the archive's AIM run did not coarsen the data this way, and that is
a difference between the two sides of the table. The differences from the archive's AIM run, in
full:

- the generated rows are on the coarse grid above, and the AIM rows (made with SmartNoise's own
  binning preprocessor) are not: their `AGEP` takes 89 distinct values and their `PINCP` 100;
- delta, which the archive does not state, is 1e-9 here.

**Unique exact matches and the grid.** SDNist 2.4 computes the unique exact matches on raw values:
`report/score/privacy.py` (line 23) hands the cleaned, unbinned frames to
`unique_exact_matches` in `metrics/unique_exact_matches.py` (line 10), and binning is applied to
the k-marginal only. A generated record on the coarse grid can therefore equal fewer raw target
records than an AIM record can, which would flatter the generated side of the table. The bench
does not leave that as it is: it scores the unique exact matches itself too, with the same
definition (unique in the target, equal to a deduplicated generated record), after reading the
target, the AIM rows and the generated rows at the same grid, so the two sides are handicapped
alike. That share is the one the criterion uses, and the row also shows SDNist's own raw-value
share. The CI run measures it on all three excerpts. On the grid, this route's share against the AIM
rows' (0.00% at every cell) is 0.00%, 0.31% and 0.16% on ma2019, 0.01%, 0.26% and 0.47% on
tx2019, and 0.24%, 0.03% and 0.02% on national2019, at epsilon 1, 5 and 10. The bar (AIM plus half
a point) held in those runs, with thin headroom for tx2019 at epsilon 10 (0.47 against 0.5); the gate
the bench uses now is the one set out under "Spread of the unique exact matches share" above.

Delta is 1e-9. It sits far below 1/n, where n is the number of rows of the excerpt: 7,634 for
ma2019 (1/n is about 1.3e-4), 9,276 for tx2019 (about 1.1e-4) and 27,253 for national2019
(about 3.7e-5), so delta is four to five orders of magnitude under 1/n, the usual guide for how
small it should be. The archive states no delta for its AIM rows, so this is the bench's own
choice. Epsilon becomes rho by the formula above: rho about 0.0118 at epsilon 1, 0.27 at
epsilon 5 and about 0.98 at epsilon 10.

**Bar.** The k-marginal score is at least the AIM row's less 75 points, and the unique exact
match share (on the grid, above) at most the AIM row's plus 0.56 points for an AIM release and 0.86 for an MST release (half a
point plus three spreads of the route's noise, see above). The margin is a
proposal read from the measured rows, which sit 24, 58 and 62 points below the AIM rows
at epsilon 1, 5 and 10, not a claim of parity with AIM, and it is meant to tighten as the gap
closes. The margin was calibrated on ma2019 and then confirmed there. The workflow scores ma2019, tx2019
and national2019 at epsilon 1, 5 and 10, and the CI run is the source of the figures below. They
vary slightly from run to run: an earlier run on the same code measured 736 and 740 for the two
known-gap cells. Each cell reads route against AIM, as k-marginal and UEM on the grid.

| Excerpt | Epsilon | k-marginal (route / AIM) | UEM on the grid (route / AIM) | Cliques |
|---|---|---|---|---|
| ma2019 | 1 | 831 / 855 | 0.00% / 0.00% | AIM |
| ma2019 | 5 | 847 / 905 | 0.31% / 0.00% | MST |
| ma2019 | 10 | 856 / 918 | 0.16% / 0.00% | MST |
| tx2019 | 1 | 825 / 859 | 0.01% / 0.00% | AIM |
| tx2019 | 5 | 851 / 901 | 0.26% / 0.00% | MST |
| tx2019 | 10 | 852 / 909 | 0.47% / 0.00% | MST |
| national2019 | 1 | 788 / 772 | 0.24% / 0.00% | AIM |
| national2019 | 5 | 728 / 829 (known gap, 101 points below) | 0.03% / 0.00% | MST |
| national2019 | 10 | 732 / 842 (known gap, 110 points below) | 0.02% / 0.00% | MST |

A run with every clique removed scores 353 on ma2019, 328 on tx2019 and 18 on national2019 at
epsilon 1.

**Known gaps.** Two cells miss the bar today: `national2019` at epsilon 5 (this route 728 against
the AIM row's 829, 101 points below) and at epsilon 10 (732 against 842, 110 points below), both
made by MST. They are listed in `KNOWN_GAPS` in `tests/accuracy/fidelity/crc_bench.py`, each with
the reason "AIM clique selection fails in OpenDP 0.16.0 at this rho; the route falls back to MST".
The bar stays the AIM row less 75 points for every cell. A listed cell that fails the bar is
reported as `KNOWN GAP` instead of FAIL, with the gap in its row and in a summary line
(`known gaps: 2 (...)`): k-marginal points below AIM, UEM points above AIM (for example
`0.7 points above AIM on UEM`), or both, and the job stays green. The list is strict: a listed cell that
passes the bar turns the run red with "known gap closed: remove the entry". To remove an entry,
delete its line from `KNOWN_GAPS` (and the sentence here). A cell that is not listed and fails
is a FAIL, as before, and the weakened cells are not affected.

**Clique selection.** Forge chooses a release's cliques with AIM by default. On this table
OpenDP 0.16.0's AIM released at rho 0.0118 (epsilon 1) and refused at rho 0.27 and 0.98 (forge
reports `profile_release_selection_failed`, after minutes of work). The bench therefore uses AIM
up to rho 0.1, MST above it, and MST again if AIM is refused below it. Every row of the table
and of the JSON names the method that ran in a `Cliques` column (AIM, MST, or "MST (after AIM
refusal)" for a fallback, and "none" for the weakened cell), and each table opens with one line
such as `cliques: 1 AIM, 2 MST (fallback after refusal: 0)`. A fallback is never silent. MST scores lower than AIM does, so part of the gap at epsilon 5 and 10 is the method.

**Weakened cell.** After the first scored row the bench regenerates from the same release with
every clique removed, so the generator holds each column on its own and no relation between two
columns, and the bench must report FAIL for that cell. The table marks that row `caught` when the
scoring failed it, as it must, and FAIL when it did not.

**Time limits and partial results.** Each program the bench starts has a time limit: 25 minutes
for a release, 10 for an SDNist scoring and for anything else. A program past its limit is
killed, its output so far is appended to `bench.log`, and the run stops with an error. Every
command's output is logged as it ends, whether it passed or failed. A run that stops partway
still writes the table and the JSON with the rows scored so far and the error, so the artifact
and the job summary show where it stopped.

**Schedule and cost.** The scheduled run (weekly, Sundays 03:17 UTC) scores all three
excerpts, as does a pull request that changes `tests/accuracy/fidelity/` or the workflow file,
where both jobs run in full. A manual run scores `ma2019`, the smallest excerpt, alone unless
`weekly` is set, so a release check can dispatch it on a candidate commit. That run has read-only permissions and no secrets, so it can neither
push nor publish, and a fork's pull request runs the same way; its output is the artifact and
the job summary. Each job has a timeout (20 minutes for `quality`, 60 for `crc`), and a newer
push to the pull request cancels the older run. A scheduled or manual run is never cancelled. Measured on one laptop with other work running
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
columns, which the archive's own AIM run did not (the unique exact matches are compared on that
grid for both sides, but the k-marginal is not), and its delta is a convention of the bench.
A pass on either bar is a measurement at the stated sizes, not a guarantee.

## Credit

SDMetrics (MIT licence, copyright MIT Data To AI Lab) defines the quality and diagnostic
properties of bar 2. SDNist (NIST, public domain) and the NIST CRC Data and Metrics Archive
(NIST) define the scores and supply the data and the reference rows of bar 1.
