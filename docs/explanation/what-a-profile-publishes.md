---
title: "What a profile publishes, and what a run can claim"
description: "Where the numbers in synthetic rows come from, whether anyone's record was used, what privacy grade a run carries, and what FLUX does not tell you."
---

# What a profile publishes, and what a run can claim

FLUX builds most rows from summaries: its built-in generator and its calibration read aggregate statistics only. Two kinds of rows are not built that way. A reference table is copied from the profile that published it whole, and a generator plugin draws rows from a model trained elsewhere. Separately, one path hands the fidelity check real records, and it is named below. A run carries one privacy grade, a label for what its numbers rest on. At P3 and P4 the label names a stated privacy loss, which FLUX checks only as arithmetic. A grade is never a finding that the rows cannot be traced to a person. The last section lists what a run does not claim.

## What a profile is

A [profile](../reference/glossary.md#profile) is a file of summary numbers, such as row counts, histograms and shares. The [data owner](../reference/glossary.md#data-owner) makes it with the [profiler](../reference/glossary.md#profiler), a separate tool that reads the records where they live and lets out aggregates. If the owner asks, a profile can also carry reference tables published whole, such as a product catalogue ([ADR 0003](../adr/0003-sdv-bsl-and-aggregate-only-rule.md)).

Before a number leaves, the profiler applies disclosure rules. Its defaults suppress a cell of fewer than 10 records and round counts to a multiple of 5. They are output checks, and the spec says they make no privacy claim ([PROFILE-SPEC.md](../spec/PROFILE-SPEC.md)). Each published number names the rule applied to it, and a rule can be empty, which means nothing was applied. A `quantile/2` is published as the bin that holds it ([ADR 0012](../adr/0012-a-quantile-is-published-as-the-bin-that-holds-it.md)). A `quantile/1`, a minimum and a maximum are data values. A profiler that applies its rules lets one out only when enough records hold it, and FLUX cannot check that.

FLUX reads that file, and the grading code is written to read the profile's document only (`flux_engine/evidence/grades.py`, `grade_profile`). That FLUX reads no record is a design rule of ADR 0003. Nothing in the code or the tests enforces it.

One path reads real records. `--committed-slice` on `run`, `verify` and `ship` hands the fidelity check a file of real records, and the engine reads that file (`flux_engine/concordance/boundary/slice.py`, `read_slice`). ADR 0003 names it as the one exception and says it is to move into the profiler. It applies none of the profiler's defaults: its counts are exact, its support list names every category it saw however few records hold it, and a quantile witness is a value read from one record. The fidelity record that ships carries the exact number of the slice's records and a commitment over the values of each column, and no record ([SEAM-FIDELITY-SPEC.md](../spec/SEAM-FIDELITY-SPEC.md) section 4). None of that falls under a grade, and the slice does not change the run's grade.

## Where each kind of number comes from

`fluxsim init --profile` turns the published statistics into the numbers of a [bundle](../reference/glossary.md#bundle), and each number carries a source in the bundle's parameter register ([how init reads a profile](../reference/how-init-reads-a-profile.md), [ADR 0014](../adr/0014-init-reads-every-statistic-a-profile-publishes.md)). `init` writes four of the register's six sources:

- **Profile.** A statistic the profile published, such as a row count or a share of each level.
- **Contract.** A fact of the data contract, such as an enum's levels or a range rule.
- **Assumption.** A number `init` had to supply because the profile withheld it or said nothing. Each comes with a reason. A cell withheld as small is assumed to be at most half the minimum cell.
- **Default.** A value the engine fills in when nothing else applies.

A profile overlay and `fluxsim calibrate` write the other two, `overlay` and `calibrated`. A person can also type any number by hand. The register records where a bundle says a number comes from, and the engine does not use it to grade the run.

## The grades

The run's grade is read from the profile the Simulation pins by digest, and from any generator plugin the bundle declares. It is not read from the register's labels. A plugin's grade is what the bundle declares for it, and FLUX checks the form of its account and, when it states an event, the arithmetic of that event ([ADR 0020](../adr/0020-privacy-grades.md), `grade_profile`, `RunGrade.pattern`).

```text
P0 assumed
    No profile pinned. Every number is declared by hand. No profile
    was read, and FLUX cannot say whether data shaped the numbers a
    person typed. No guarantee stated.
P1 checked
    A profile pinned that does not meet P3, or was not at hand. Its
    statistics went through whatever output checks the profile
    states, possibly none, and FLUX does not check them. No formal
    guarantee.
P3 differentially private marginals
    A profile pinned that states one release under differential
    privacy and holds only noisy statistics, with one exception below.
P4 differentially private model
    A learned model from a generator plugin whose bundle declares an
    account of its training.
P5 learned model, no privacy account
    A learned model from a plugin with no such account. The weakest
    pattern.
```

P2 is not assigned. The numbers stay fixed so that a grade keeps its name.

A profile earns P3 only when all of these hold: it states an account of a release under differential privacy; it declares that its levels, bin edges and sample-size bands were chosen without the data (`publicStructure`); and every statistic the engine can read from it carries noise. Other checks can keep a profile from P3 too, and the report names each. One exact row count, one exact column metric, one statistic without a `noise` block, or one unknown member makes the profile P1, and the report lists why (`tests/evidence/test_grades.py::test_anything_the_engine_can_read_that_is_not_noisy_makes_the_run_p1` and `test_an_unknown_member_makes_the_profile_p1_and_is_named`; `test_a_profile_of_noisy_statistics_with_an_account_is_p3` holds the P3 case). A release that states `covers: partial` is never P3 (`tests/evidence/test_grades_1_6.py::test_a_partial_cover_is_p1_and_says_first_that_the_account_covers_the_noisy_parts_only`).

There is one exception. A P3 profile of format 1-6-0 or later can also publish a reference table whole, when its relationships show that the unit does not reach that table and the table is not a child of one it reaches (`tests/evidence/test_grades_1_6.py::test_a_reference_table_the_unit_does_not_reach_no_longer_keeps_the_profile_from_p3`). That such a table holds nothing about the records is the owner's word. Numbers that an overlay or a person writes are outside the guarantee.

A run's grade is the weakest of its profile's and every plugin's, in the order P5, P1, P3, P4, P0 (`flux_engine/core/grades.py`, `weakest`). P0 comes last: no profile informs the run, and every floor admits it.

## What a floor refuses

A column's sensitivity label sets a minimum grade. A `pii`, `phi`, `restricted`, `pseudonymized` or `tokenized` column needs P3 or stronger. P0 also meets it, since no profile was read, though a person may have typed numbers taken from data. A `confidential` or `internal` column needs P1. The other labels, `none`, `cleartext`, `treated`, `anonymized` and `encrypted`, and a column with no label set no floor.

Three more refusals come from the same gate. A column with a label that sets a floor, in a reference table that a run writes out as the profile published it, is refused at any grade, because no noise covers that table. A labelled column of a table that the profile's unit of privacy does not reach counts as P1, so a `pii` column there is refused even at P3: the guarantee treats those rows as fixed and says nothing about them. A labelled column that the run does not emit is refused, because the gate cannot place its label. A floor of P3 or P4 is also met only when the privacy ledger below is complete and within its ceiling, and a P4 account has to state an event.

A run below a minimum is refused at `plan`, before the plan is written, and again at `apply` and `ship` ([FLX-4005](../reference/errors/FLX-4005.md), `flux_engine/governance/privacy.py`, `BUILT_IN_FLOORS`, `tests/governance/test_privacy.py::test_the_built_in_floors_are_the_ones_the_adr_states`).

`fluxsim explain` prints a refusal in full:

```console
$ fluxsim explain FLX-4005
FLX-4005  [governance/sovereignty]
the run's grade is below the minimum a column's sensitivity sets
...
```

## What the budget and the ledger count

Differential privacy adds noise to each published number, so that one unit's presence changes the output only a little. The unit might be one row of a table, or one customer and their rows. The privacy loss is the measure of that change. A profile states one total loss for its release, and each noisy statistic states its share. FLUX adds the shares exactly and refuses a profile whose parts exceed the total, or whose part is below what its noise spends ([ADR 0019](../adr/0019-one-privacy-budget-per-profile-release.md), [FLX-5036](../reference/errors/FLX-5036.md)).

The ledger covers a wider case. A data owner may make several releases from the same records, and their losses add up. The ledger collects the releases a run rests on that name the same records (a release that names none joins the pinned profile's ledger), adds them in one currency, and converts to an epsilon and delta once ([ADR 0041](../adr/0041-one-privacy-ledger-per-set-of-records.md), `flux_engine/governance/ledger.py`, `compose`). A release whose account covers only part of what it published is listed apart, never counts toward a floor, and grades the run P1.

FLUX holds every set of records that a run rests on to one lifetime budget, rho 1, whatever floor the run must meet, and a release past it is refused ([FLX-4010](../reference/errors/FLX-4010.md)). A release whose loss is an approximate differential privacy event at a delta above zero has no bound in rho, so the budget cannot hold it, and it is refused the same way. A release the run does not carry is not counted.

A run that meets a floor of P3 or P4 must also keep its ledger within a ceiling: epsilon 10, or the conversion of rho 1 if that is smaller, at a delta of the smaller of 1 over N squared and one in a million. N is the exact row count of the unit's table when the pinned profile states one, and the delta is one in a billion when it states none. A P3 profile states none, since every statistic of it is noisy. A ledger past the ceiling, or one that holds a partial entry, is refused with `FLX-4005`. A bundle may only tighten the ceiling, and a looser one is refused with `FLX-3105` (`tests/governance/test_lifetime_budget.py::test_the_built_in_ceiling_is_rho_one_where_that_is_below_epsilon_ten`, `tests/governance/test_ledger_wiring.py::test_a_total_above_the_ceiling_is_refused_by_the_floor_gate`, `test_a_maximum_loss_that_loosens_or_is_malformed_is_refused` and `test_a_total_with_a_partial_entry_never_meets_the_ceiling`).

## What the evidence pack prints

The report's Privacy Grade section gives the run's grade and why. For P3 it states the guarantee in the terms of NIST SP 800-226: the definition, the unit of privacy, the total loss and how the parts add. It says: "Formal guarantee, as stated by the profile's release. The engine checks that the stated shares add up, not that noise was applied." For P1 it lists the reasons and says no guarantee is stated (`flux_engine/evidence/report.py`, `tests/evidence/test_grades.py`, `tests/stages/test_privacy_grade.py`). When the run rests on a release with an account, a ledger block follows the grade, the account and the plugins. It states its total first, and the report says it covers only the releases listed ([the evidence pack](./the-evidence-pack.md#which-privacy-pattern-the-run-rests-on)).

## What a run does not claim

- **Noise was applied.** The engine reads numbers, not the sampler. It checks the arithmetic of the account, not that a mechanism of the stated kind made the numbers (ADR 0020, ADR 0019).
- **The profile's structure was chosen without the data.** The engine cannot check the `publicStructure` declaration. It is the profiler's statement.
- **Every release was counted.** The ledger covers the releases the run carries. Another release of the same records is its owner's to declare, and a second identifier for the same records is taken on the owner's word (ADR 0041).
- **No record was ever read.** A P0 report says that the engine generated the rows without reading any data. A check that was handed real records with `--committed-slice` did read them, after the rows existed. The report says that such a check reads records, not whether this run made one.
- **Hand-typed numbers came from no data.** At every grade, hand-written numbers are outside any account, and the numbers of an overlay are hand-written too. The P3 report lists hand-written parameters as not covered, and it does not name an overlay. A number typed after looking at the records is outside any guarantee.
- **Anything about re-identification, fairness or the world.** "What Was Not Proven" is a template that the run fills in. It says the bundle asserts no privacy or re-identification claim about any source data (or, for P3 and P4, none beyond the stated guarantee), no fairness claim about any source system, and no claim about any system trained or tested on the output. It also says the validity of the predicted outcomes is not asserted, unless the bundle records a supported claim for a named outcome, and then only for that outcome (`flux_engine/evidence/report.py`, `_render_not_proven_section`).
- **That the data is anonymous.** A grade says what the numbers rest on. It is not an assessment against legal criteria such as the EDPB's, and it is not a level on the ONS closeness spectrum (ADR 0020). A differential privacy bound speaks only to the stated unit and loss.
- **That a learned model's output is covered beyond what its bundle declares.** The engine fits no model to records, and a plugin's training is checked for the form of its account and the arithmetic of its stated event only.

## Read next

- [The evidence pack, and what it does not claim](./the-evidence-pack.md): the whole report, and how a recipient checks it offline.
- [FLUX in plain words](./in-plain-words.md): the same ground without the grade table.
- [Write a bundle from a private release](../how-to/write-a-bundle-from-a-private-release.md): the steps for a profile released under noise.
