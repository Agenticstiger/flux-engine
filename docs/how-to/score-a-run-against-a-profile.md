---
title: "Score a run against a profile, in full or sampled"
description: "Pin a data owner's profile in the Simulation, score a run against it with verify --profile, and check its means, histograms and quantile bins on a sample of blocks with verify --sample."
---

# Score a run against a profile, in full or sampled

Use this page to check a run against a profile, first on every record
and then on a sample of them.

A profile is a JSON document of aggregates about the data a bundle imitates: a row count
per table and, per column, metrics such as a count or a maximum, and statistics such as a
mean ([PROFILE-SPEC.md](../spec/PROFILE-SPEC.md)). The data owner makes it where the data
lives, with [`fluid profile`](https://github.com/Agenticstiger/forge_docs/blob/main/docs/cli/profile.md)
from forge-cli's `profile` extra, so only aggregates leave and the engine never reads a
record of the real data.

**What a profile from `fluid profile` can score.** The fidelity check and the scorecard
compare the statistics that the bundle's declared properties read. From data-product-forge
0.31.0, `fluid profile` writes one: an ungrouped `mean/1` for each number column, unless
the output checks withhold it. A `mean` property over such a column is scored when the
fidelity block's `encoding.fractionalBits` equals the profile's (16, unless
`fluid profile --fractional-bits` set another), and `ship --profile` packs a run that
passes. A property that reads another statistic, such as a support or a mean over a date
column, is refused: `verify --profile` fails the check with
[FLX-5037](../reference/errors/FLX-5037.md), and `ship --profile` withholds the emit with
[FLX-8001](../reference/errors/FLX-8001.md). A mean that the output checks withheld is
censored: it is left out of the score, and when every declared property is censored,
nothing is scored and `ship --profile` withholds the emit too. The example on this page
writes its profile by hand, with one `mean/1` of the kind `fluid profile` writes, to show
the check.

The engine scores a run against a profile. It does not draw rows from one: the numbers
that shape the rows, such as a column's range, are the Simulation's own. `fluxsim init
--contract --profile` writes them from a profile ([Write a bundle from a
profile](./write-a-bundle-from-a-profile.md)), and this page writes them by hand. The
profile is what the run is then checked against.

## 1. Start a project

```console
$ fluxsim init demo
created demo with a small FLUX bundle and its FLUID contract (10 files):
...
$ cd demo
```

## 2. Get the profile

The data owner sends the profile. Keep it outside the bundle directory, which may hold
only the bundle's documents ([FLX-3108](../reference/errors/FLX-3108.md)). This page
writes one by hand, so it runs anywhere. It says the real table has 3980 rows and that
their mean `amount` is about 49.33:

```console
$ cat > ../source.profile.json <<'EOF'
{
  "_producer": "https://example.com/hand-written-profile",
  "_schemaURL": "https://agenticstiger.github.io/flux/engine/spec/profile/1-0-0/FluxProfile.json",
  "encoding": { "fractionalBits": 16, "rounding": "floor" },
  "disclosureRules": {
    "acro-default": {
      "minimumCell": 10,
      "zerosDisclosive": true,
      "roundingBase": 5,
      "dominance": { "n": 2, "k": "0.90" },
      "pRatio": "0.10"
    }
  },
  "tables": {
    "payment_recovery_moment": {
      "rowCount": 3980,
      "columns": {
        "amount": {
          "domain": "number",
          "statistics": [
            {
              "definition": "mean/1",
              "sampleSize": { "min": 3978, "max": 3982 },
              "disclosure": "acro-default",
              "groups": [{ "group": "", "k": 3980, "Sx": "12866905702", "status": "F" }]
            }
          ]
        }
      }
    }
  }
}
EOF
```

A mean is written as `k`, the number of values, and `Sx`, their sum on the grid that
`encoding` names: each amount times 2^16, rounded down. `Sx / k / 65536` is the mean,
49.33.

The `mean` property below reads this `mean/1` statistic. The seven metrics `fluid profile`
writes per column (counts, sum, minimum, maximum and quartiles) are read by the shape flags
in step 4, not by a property, and the FLX-5037 message says which statistic a property was
missing.

## 3. Pin the profile and declare the check

Replace `simulation.flux.yml`. Two things are new beside the starter:

- `profile.digest`, under `extensions` and `com.agentics.flux/1`, beside `emits`, pins the
  profile by its digest. The pin is part of the bundle, so the run is bound to that exact
  profile. `fluid profile` prints the digest when it writes the file. For a profile made
  another way, pin any digest and run `plan`: [FLX-3110](#flx-3110-the-profile-is-not-the-pinned-one)
  names the digest of the file you passed.
- A `fidelity` block for the emit. Its `amount` range, 20 to 80, is written by hand to
  suit what the owner says about real amounts; the engine draws the rows from it. The
  `mean` property is what the profile checks: the run's mean `amount` must be within 2 of
  the profile's.

```yaml
# simulation.flux.yml
fluxVersion: "0.5.0"
kind: Simulation
id: sim-payment-recovery
name: Payment Recovery Simulation
metadata:
  owner:
    team: growth-lab
extensions:
  com.agentics.flux/1:
    profile:
      digest: sha256:a9e72d36cacdb20d8f59617b2ae7df825ccfed288e876548234bc494fa32f86c
    emits:
      payment_recovery_moment:
        rows: 4000
        fidelity:
          encoding: { fractionalBits: 16, rounding: floor }
          records: { min: 1000, max: 100000 }
          columns:
            amount:
              range: { min: "20", max: "80" }
              null: exclude
            market:
              support:
                values: ["IE", "GB", "FR", "DE"]
              maxCardinality: 8
              null: fail
            aborted_at:
              range: { min: "2026-07-01T00:00:00Z", max: "2026-09-30T23:59:59Z" }
              null: fail
          properties:
            - property: mean
              column: amount
              tolerance: { type: absolute, value: "2" }
          budget: { maxChecksPerState: 20, maxStateAge: P30D }
          failureAction: withholdBundle
spec:
  worldRef: q3-retention-world
  fidelity: deterministic
  seed: 42
  timeBounds:
    start: "2026-07-01T00:00:00Z"
    end: "2026-09-30T23:59:59Z"
  personaRefs: [persona-pragmatic-family]
  signalRefs: [sig-payment-aborted]
  moduleRefs: [module-payment-recovery]
  emits:
    - productRef: telco.gold.payment_recovery_moment
      exposeId: payment_recovery_moment
      fluidVersion: "^0.7.3"
      provenance:
        contractDigest: "sha256:b9b5ee575a8b313f6f72d039653d8be5d76e7ecc0012d7bd6ad2d37e0e60435d"
```

## 4. Run it and score it in full

`fluxsim run --verify` is the one-pass path: it plans, applies and scores the run in one
command, and the rows are drawn once.

Hand the profile to the run with `--profile`. `plan` pairs the file with the pin, and
`verify` and `ship` compare the run with it:

```console
$ fluxsim run . --profile ../source.profile.json --verify
plan written to .flux/runs/.../plan.json (runId=..., planDigest=sha256:...)
applied to .flux/runs/... (runDigest=sha256:...)
emitted payment_recovery_moment: 4000 rows (generator)
reproducible: not checked | validity: not asserted
...
  fidelity payment_recovery_moment: passed -- 1 of 1 declared property within the margin against the pinned profile
  scorecard: overall 0.9880 against profile sha256:... (covers 1 of 4 columns, 0 of 0 relationships)
    dimensions: marginals 0.9880; not measured: structure, joint, crossTable, temporal, invariants, queries, defects
    table payment_recovery_moment: 0.9880 (1 of 1 property scored); covers 1 of 4 columns, 0 of 0 relationships
    shape: no flags in 1 profiled column (no count table to test)
run ... complete
```

The fidelity line is the check: the run's mean `amount`, 50.04, is within 2 of the
profile's 49.33, so the property passes. The scorecard says how close the two are, on a
scale where 1 is the same value. For a mean it is one less the gap between the means over
the width of the column's declared range: 1 - 0.72 / 60 = 0.9880. The table and overall
scores gather the properties' scores, and the dimensions say which kinds of check were
measured ([SCORECARD-SPEC.md](../spec/SCORECARD-SPEC.md)). The shape flags check every
column the profile describes for cells the run leaves empty, one value holding an unlikely
share of the rows, a constant column, and a distinct count far from the one the profile
predicts. They withhold nothing unless the Simulation's `scorecard` block declares `shape: { maxFlags: n }`; then `verify` fails, and `ship` withholds, a run with more than `n` flags (SCORECARD-SPEC.md §4 and §6).

The overall score speaks only for what was scored. The parenthesis after it says how much
of the contract that is: the run scored one property, over one of the contract's four
columns, and the contract declares no relationship. A column counts when a scored
property covers it, and a declared relationship counts when the profile constrains it
(the number of child rows per parent). Coverage is a count, not a score; a relationship whose children per parent the profile describes is also scored, as its own `childrenPerParent` row. A high score
over a low coverage is a high score about little, so declare a property for each column
that matters, and see [SCORECARD-SPEC.md](../spec/SCORECARD-SPEC.md) §4 to floor the
coverage.

`verify` leaves the scores as `scorecard.json` in the run's directory, whether the run
passes or not, in the bytes `ship` packs for the same run and profile; `--scorecard-out PATH`
writes them to a file of your own instead. That file may lie in a folder of the bundle, such as
`out/scorecard.json`, but not directly beside the bundle's documents, in its `run/` or `store/` folder,
or among the records of earlier runs ([FLX-2125](../reference/errors/FLX-2125.md)). `ship` packs
what lies in the bundle's folders, except the folder it writes to and state directories. `ship` needs the profile too, and packs the scores
as `run/scorecard.json`. A property
outside its margin withholds the ship ([Ship with
evidence](./ship-with-evidence.md#score-against-a-pinned-profile) has thresholds on the
scores).

## 5. Check the mean on a sample

`verify --sample FRACTION` compares the run with the profile on a share
of each emit's blocks instead of every record. A block is `--sample-block` records in a
row, 1000 when not given, and `--sample-seed`, 0 when not given, picks which blocks are
read: the same run, emit and seed always read the same ones. Only the comparison is
sampled. The digests and the rows' conformance still read every record, and `ship` always
reads every record ([SAMPLE-SPEC.md](../spec/SAMPLE-SPEC.md)).

Keep the run's id in a variable. Then read half of the run's 4000 records, in blocks of
500:

```console
$ RUN=$(ls .flux/runs)
$ fluxsim verify . --run-id $RUN --profile ../source.profile.json --sample 0.5 --sample-block 500
reproducible: not checked | validity: not asserted
...
  fidelity payment_recovery_moment: passed -- sampled 4 of 8 blocks (2000 of 4000 records): means 1 within, 0 outside, 0 undecided by the 95 % interval
  scorecard: not checked -- a sampled verify forms no scorecard; verify without --sample for it
```

A sample cannot give the run's mean exactly. It gives an estimate and a 95 % interval
around it: a range made so that, over many samples drawn this way, about 95 in 100 hold
the mean of every record. `--json` shows both:

```console
$ fluxsim --json verify . --run-id $RUN --profile ../source.profile.json --sample 0.5 --sample-block 500 > ../sampled.json
$ grep -m 1 -A 4 '"estimate"' ../sampled.json
                "estimate": "50.2320060882568359375",
                "group": 0,
                "interval": [
                  "49.9722851302...",
                  "50.4917270462..."
```

The estimate is 50.23, and the interval runs from 49.97 to 50.49. The property allows 2 either side of the profile's
mean, so its band runs from 47.33 to 51.33. The interval decides, not the estimate:

- **within**: the interval lies inside the band, as here.
- **outside**: the interval lies wholly below or wholly above the band.
- **undecided**: the interval crosses an edge of the band. Only more records can settle
  it, so it fails the check as outside does.

Fewer blocks give a wider interval. With a quarter of the blocks, two are read (here
those that seed 1 picks), the interval runs from 46.09 to 54.10, and it crosses both edges:

```console
$ fluxsim verify . --run-id $RUN --profile ../source.profile.json --sample 0.25 --sample-block 500 --sample-seed 1   # exit 1
reproducible: not checked | validity: not asserted
...
  fidelity payment_recovery_moment: failed -- sampled 2 of 8 blocks (1000 of 4000 records): means 0 within, 0 outside, 1 undecided by the 95 % interval
    property 000:mean:amount (mean of amount): undecided at the 95 % interval
...
```

Read more blocks, or verify without `--sample`. This release estimates means, marginal histograms
and quantiles with bins (a histogram from each bin's share, a quantile from the two shares its
rank test reads, each with its interval): a property of another kind is named as not
estimated under `--sample`, and is checked by a `verify` without it. A sampled verify forms no scorecard either; `verify` without
`--sample`, and `ship`, do.

A property can also be grouped by a column of a linked row, `groupBy: <relationship>.<column>`. `verify` then joins each
child row to the row of the parent's emit that its link names, and compares each group with the profile's statistic
grouped by the same link. A child whose link reaches no row belongs to no group. See
[Draw a column given another](./draw-a-column-given-another.md).

## 6. Rules and relationships on the rows

`verify` also reads the run's rows back and checks every rule of the contract, and every
relationship it declares, as the share of rows that holds. A rule is `derive`, `check` or
`dependency`; a relationship is checked for four things: each child key is found in its parent,
parent keys are unique, nulls appear only where `joinType: left` allows them, and a
`one_to_one` parent has at most one child. Each is `satisfied` of `total`, so one broken key
reads as a share under 100 %:

```text
  rules date_dim: date_of_key 365 of 365 (100.00%); year_of_date 365 of 365 (100.00%)
  integrity store_sales.item -> item: found 4000 of 4000 (100.00%); unique 200 of 200 (100.00%)
```

Every other key the contract keeps unique is counted too, once for each table that holds it: the key of a table no
relationship targets, a second key of one that is targeted, and the surrogate key of a table with versions. One line
gives how many are unique, and a key that repeats is named after it and fails the run:

```text
  integrity keys: 5 of 6 unique; membership_version key (membership_version_id): unique 7000 of 7149 (97.92%)
```

A table with no `fidelity` block takes its rows from the run's moments, and nothing lays its key out: one subscriber has
a row for each moment. The same goes for a key with a column that a history or a projection of one sets, such as a
version's start date. A snapshot has one row for each entity, so it holds its entity's key, and not, say, an email
address that two entities may share in its history. These keys are counted and a repeat is named with
`(not enforced: ...)`, and it fails nothing. Any other key is enforced, one that is a foreign key of a table with a
history included, since the versions of an entity must not share it: in a table generated from statistics or by a
plugin, and in one that holds the owner's published rows. The `unique` and `oneToOne` shares of a relationship are
enforced in every table.

A key that is unique only at each point in time, such as the natural key of a table with versions, is held by the lines
of its history instead.

A column a relationship's `sharedColumns` or a `sharedAttribute` copies, in a Simulation that
declares `copies: true` under its `com.agentics.flux/1` namespace (kernel 0.2.0), is scored as a rule of
origin `shared`, named `<relationship>.<column>` or by its attribute: its covered rows are those whose
link reaches a row (a row with no link holds NULL or its sentinel and is not the copy's to decide), and
each holds when the column equals the source. Over a link with an `asOf` entry, a copy with no sentinel also
covers the rows that reach no version, which have to hold NULL. A run that made the copy
enforces it; a copy the run did not make (a key column) is reported with
`(not enforced)` and fails nothing. A Simulation that does not declare `copies: true` has no copy
to score or to report: its `sharedColumns` and `sharedAttribute` are listed as declared and not generated.

A Simulation's `counts` entries are scored the same way: `counts:<relationship>.minChildren` is the share of eligible parents with at least the minimum number of children, and `counts:<relationship>.parentWhen` the share of parents outside the condition with no child. An entry gets a line only for the one it states, and both are enforced. The `parent` of a `history` entry has the same two lines, `history:min_children` and `history:parent_when`, over entities instead of rows. A relationship the profile describes with a histogram of children per parent also gets a `childrenPerParent` row under `crossTable`, within when the total variation distance is at most the entry's `tolerance`. See [Give every parent its children](./give-every-parent-its-children.md).

A Simulation's `links` entries are scored the same way, with the origin `bundle`. A conditional link is the
line `link:<relationship>`: of the rows whose key names a row of the target, the share on which its condition holds.
An `asOf` entry does not decide it: a row that holds the key and finds no version on its date is counted. A
sentinel is `sentinel:<relationship>.<column>`: of the rows whose path reaches no row, the share whose column is
the sentinel. Both are enforced, so one violating row fails the run.
A bridge is the line `bridge:<a>,<b>`: of every row, the share whose pair of parent keys occurs once. It is
enforced too.

A rule with a band fails the run outside it, and so does a rule the engine enforces. With a
pinned profile of format 1-2-0 that holds an `invariants` section, each rule is also scored
against the share the profile measured, under the `invariants` dimension, and every
relationship under `crossTable` ([SCORECARD-SPEC](../spec/SCORECARD-SPEC.md) section 3). A
Simulation can allow a gap with a tolerance, which is bound into the run's digest before any
row is drawn:

```text
extensions:
  com.agentics.flux/1:
    facts:
      - { emit: orders, rule: paid_after_placed, tolerance: "0.02" }
```

**A statistic across two tables.** A profile of format 1-8-0 can also publish statistics over the
*joined rows* of a relationship, the child rows that find their parent row: how many of them hold a
contract rule, and a histogram of a child column less, or over, a parent column. `fluid profile` does not
write them yet; a profiler built on `flux-stats` can. `fluxsim init` declares the ones it writes a rule's
settings from, and prints each one it leaves out with the reason ([a histogram can fail](#a-histogram-over-joined-rows-is-outside)). Declare any other to check in the child's
`fidelity` block, each with a tolerance:

```yaml
          relationships:
            - relationship: sale                 # the relationship's name in the contract
              rules:
                - { rule: returned_after_sale, tolerance: { type: distance, measure: totalVariation, max: "0.05" } }
              expressions:
                - expression: { difference: { column: sr_returned_date_sk, parent: ss_sold_date_sk } }
                  bins: ["0", "10", "20", "30", "60", "90", "190"]
                  tolerance: { type: distance, measure: totalVariation, max: "0.05" }
```

`verify` counts each one on the run's own joined rows, and `ship` counts it again over the rows it packs. Each
is one more declared property of the table's fidelity line. A note says how many rows a statistic leaves out, and
why, beside what the profile counted. It fails nothing, but the comparison does not see those rows, so look at it when
the two sides count very different shares:

```text
  fidelity store_returns: passed -- 4 of 4 declared properties within the margin against the pinned profile
    note: relationship:sale:rule:returned_after_sale counts 294 of the run's 300 rows; left out: 6 not covered by the rule. The profile counts 294 of its 300 rows
    note: relationship:sale:expression:0 counts 119 of the run's 300 rows; left out: 13 with an unknown operand, 168 outside the bins. The profile counts 119 of its 300 rows
```

A statistic that has no one answer is refused, and that fails the check: the parent repeats a key, the rule is a
dependency, or the profile holds no such statistic. [SEAM-FIDELITY-SPEC](../spec/SEAM-FIDELITY-SPEC.md) section 2
lists every case with its code.

## 7. A run that pins no profile

A Simulation that pins no profile has no profile to be close to, and `--profile` is still
refused for it ([FLX-3109](#flx-3109-the-pin-and-the-profile-do-not-pair)). `verify` scores
such a run against what its bundle declares instead. Each property of its `fidelity` blocks
is compared with the statistic that the declarations of its column fix, under the same
similarity and tolerance as against a profile, and the scorecard says so:

```text
  scorecard: overall 0.9637 against what the bundle declares (covers 2 of 4 columns, 0 of 0 relationships)
```

The document names `reference: {"kind": "declarations"}` and holds no `profile`. It is
written to `scorecard.json` beside the run, or to the file `--scorecard-out` names, and
`ship` packs the same bytes. It measures how close the run is to the assumptions the bundle
declares, not to any data, so it is no claim about a source.

A declaration fixes the statistic of a property only for these columns, where the column's
draw is its own declared distribution and nothing else:

| Property | Scored when the column |
|---|---|
| `mean` | is an integer or a decimal that declares `bins` with `binWeights`, or levels, or is an integer that declares a range alone (drawn uniformly) |
| `marginalHistogram` | is an integer or a decimal that declares `bins` with `binWeights`, or levels |
| `levelHistogram` | declares `levels` and a `support` |
| `support` | declares `levels` and a `support` |

Every other property is `censored`: a decimal column drawn from a range alone (a bounded
normal), a rate, a column drawn given another, a date or a timestamp, an identifier, a key or a column
that a rule decides, a column whose range bound or bin edge is not a point of the column's own
grid (an integer edge of 2.5, a DECIMAL(8,2) edge of 2.505), a `quantile`, a `correlation`, a
`rankCorrelation`, a property grouped by another column, and every property of an emit whose rows a condition, a history, a
projection, an association or the like reshapes. A censored property is left out of the
score, and the scorecard's coverage says how much of the contract the declarations let it
score. No fact row or relationship row is formed, the Simulation's `scorecard` thresholds are
still refused, the shape flags read `not checked`, and a bundle with no property to score has
no `scorecard` key. The scorecard informs and does not gate: a property outside or refused
fails neither `verify` nor `ship`; only a measured `minCredibility` floor and the lines that
fail the run (a rule, calendar or exposure line, which also make `met` false) do. The statistic is formed in exact arithmetic; the rounding of the 53-bit
uniform a draw reads, below one part in 2^53 of a share, is not modelled.

## Troubleshooting

### FLX-3109: the pin and the profile do not pair

`plan`, and `run`, refuse a Simulation that pins a profile when no `--profile` is given, a
`--profile` when the Simulation pins none, and a profile file they cannot read. `ship`
refuses a pinned run without its profile the same way:

```console
$ fluxsim ship . --run-id $RUN -o ../out   # exit 1
FLX-3109: the profile the Simulation pins and the profile supplied do not pair -- sim-payment-recovery: the Simulation pins profile sha256:...; pass that profile with --profile
more: fluxsim explain FLX-3109  ...
```

Pass the profile file the Simulation pins, or pin the digest of the one you mean to use,
or drop whichever of the two is not wanted. Nothing was written. Without `--sample`, `verify` does not
refuse a pinned run handed no profile: it reports the fidelity check as `declared, not
checked` and the scorecard as `not checked`, and names the profile to pass. A sampled verify
compares with the profile, so `--sample` without `--profile` is refused with FLX-3109 too. `apply --run-id` refuses
`--profile` with exit status 2, because the recorded plan was paired with its profile when
it was taken; `apply` reads `--profile` only when it takes a fresh plan.

### FLX-3110: the profile is not the pinned one

The digest of the file you passed differs from the pin. The message names both:

```console
$ sed 's/12866905702/12866905703/' ../source.profile.json > ../other.profile.json
$ fluxsim verify . --run-id $RUN --profile ../other.profile.json   # exit 1
FLX-3110: the supplied profile is not the one the Simulation pins -- sim-payment-recovery: the Simulation pins profile sha256:..., and other.profile.json is sha256:...
more: fluxsim explain FLX-3110  ...
```

Either the profile changed after it was pinned, or it is another profile. Pin the new
digest only once you know the change is meant.

### A histogram over joined rows is outside

```text
property relationship:plot:expression:0 (relationship plot, difference of weight_kg and yield_kg): outside the declared margin
```

The run's differences, or ratios, are spread otherwise than the profile's. The rule draws them from the profile's
histogram, one draw for every parent alike, and three kinds of rows do not come out as published. Where the parent's value
leaves no room, the draw is cut to the rule's bounds. A row that violates the rule takes a value of the column's own
statistics, and so does a row that the rule's `when` leaves out. So the line fails when the difference is commonly a large
share of the parent's value, such as a refund against its order, or when many of the counted rows violate the rule or are not
covered by it, and more often on a large table, where `sampling` widens the tolerance less.

- **If the difference does not matter to your use,** raise the statistic's `max` under the child's
  `fidelity.relationships`; at `"1"` no run is outside. Then run again: `verify` refuses a run made before the edit
  (`FLX-2101`).
- **If it does, state the relation itself.** Where the contract knows it, replace the rule's bounds with a `derive` from the
  parent's column, and write the bundle again with `fluxsim init`. The `derive` has to take the place of the `check`: a column has one rule that
  sets it (`FLX-6203`).

### A number too long to read

A profile writes every number but a count as a decimal string, at most 1000 digits long,
and a longer one refuses the whole profile with
[FLX-5036](../reference/errors/FLX-5036.md). In the records the fidelity check reads, such
as a committed slice, a number that needs more than 1000 digits written out, for example
`"1E+99999999"`, is refused before it is read, with
[FLX-5005](../reference/errors/FLX-5005.md) and the value class `over-long number`. `fluid profile` refuses one the same way.

## Read next

- [Ship with evidence](./ship-with-evidence.md): pack the scored run and hand it on.
- [Calibrate from aggregates: declare a scorecard](./calibrate-from-aggregates.md): declare where a number came from and read its scorecard back.
- [Scorecard: normative specification](../spec/SCORECARD-SPEC.md): the exact scores and their rules.
