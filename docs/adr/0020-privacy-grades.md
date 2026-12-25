---
title: "ADR 0020: a run is graded from the profile it pins"
---

# ADR 0020: a run is graded from the profile it pins

## Status

Accepted 2026-11-21. Builds on the second amendment of
[ADR 0003](./0003-sdv-bsl-and-aggregate-only-rule.md) (what a run built from a differentially
private release carries) and [ADR 0019](./0019-one-privacy-budget-per-profile-release.md) (how the
release is accounted for). Amended by
[ADR 0032](./0032-a-generator-plugin-is-declared-graded-and-stored.md): `P4` is a differentially
private model from a generator plugin and no longer reserved, `P5` is added, and the run's grade is
the weakest of the profile's and every declared plugin's.

**Amended 2026-11-29:** a floor of `P3` or `P4` is met only within a ceiling, and a release whose account covers part of it is graded `P1` with its account stated ([ADR 0041](./0041-one-privacy-ledger-per-set-of-records.md); see the last amendment).

**Amended 2026-12-01:** in profile format `1-6-0`, a reference table the unit does not reach and that relates into no reached table, and a tracked column's structural moves, no longer keep a profile from `P3`; a release that states `covers: partial` is never `P3` (see the last amendment).

**Amended 2026-12-06:** a profile of format `1-7-0` may state the confidentiality of its source: a classification, a tier and the transforms its owner applied. These are a separate axis from the grade, and neither is read from the other (see the last amendment).

## Context

Borrow-before-build search: "NIST SP 800-226 differential privacy guarantees" (2026-11-21); fetched
https://csrc.nist.gov/pubs/sp/800/226/final (NIST Special Publication 800-226, Guidelines for
Evaluating Differential Privacy Guarantees, final, March 2025) and its PDF
(https://nvlpubs.nist.gov/nistpubs/SpecialPublications/NIST.SP.800-226.pdf). It asks that a
guarantee be stated with its privacy parameters (epsilon and delta, or the value of rho under
zero-concentrated differential privacy), its unit of privacy (the definition of neighboring
datasets) and the way the loss was accounted for (the variant and how the parts compose), and it
warns that guarantees with different units or different delta values are not directly comparable.

Search: "ONS synthetic data spectrum" (2026-11-21); fetched
https://www.ons.gov.uk/methodology/methodologicalpublications/generalmethodology/onsworkingpaperseries/onsmethodologyworkingpaperseriesnumber16syntheticdatapilot
(Office for National Statistics, Methodology Working Paper 16, Synthetic data pilot). Its spectrum
has six levels, from structural data that keeps a format and data types to a replica that keeps joint
distributions and missingness, and the closer the synthetic data is to the original, the more
analytic value and the more disclosure risk it has. It orders data by closeness. It does not say
what stands behind a number.

Search: "EDPB anonymisation singling out linkability inference" (2026-11-21); fetched
https://www.edpb.europa.eu/system/files/2026-09/edpb_guidelines_202602_anonymisation_v1_en_0.pdf
(European Data Protection Board, Guidelines 02/2026 on anonymisation, version 1.0, adopted on 7 July
2026 for public consultation). Its framework tests whether data is anonymous with three criteria: no
record isolation (singling out), no linkage (linkability) and no inference. The three risks come from
the Article 29 Working Party, Opinion 05/2014 on Anonymisation Techniques (WP216), adopted on 10 April
2014. The guidelines were adopted for consultation, so both the criteria and the document may change.

FLUID 0.7.6's published schema, `$defs/sensitivityLevel`, names the twelve sensitivities a column may
carry (`none`, `internal`, `confidential`, `restricted`, `pii`, `phi`, `cleartext`, `treated`,
`anonymized`, `pseudonymized`, `tokenized`, `encrypted`) at `exposes[].contract.schema[].sensitivity`.

A reader of an evidence pack is told how close a run is to a profile (the scorecard) and, since
ADR 0003's second amendment, can be told a formal bound. What it lacks is one word for what the run
rests on, so that a data owner can set a floor on it and a reviewer can see it. NIST says what a
formal statement contains, the ONS spectrum says that closeness and risk rise together, and the EDPB
criteria say what a risk assessment tests. None says what stands behind a number.

## Decision

1. **Five patterns.** A run rests on one of:
   - **P0, assumed.** No profile was pinned and every parameter is declared by hand. The engine read
     no data. It cannot confirm that no data shaped the numbers a person typed, and it states no
     guarantee.
   - **P1, checked.** A profile of aggregates under the profiler's output checks (ADR 0003's first
     amendment). The checks carry no formal guarantee.
   - **P3, differentially private marginals.** A profile that states one release under differential
     privacy (ADR 0019) and holds only noisy statistics, as below.
   - **P4, a differentially private model** (amended by ADR 0032: this was reserved). A learned model
     from a generator plugin, whose bundle declares the account of its training.
   - **P5, a learned model with no privacy account** (added by ADR 0032). The weakest pattern.

   P2 is not defined. The numbers are stable, so a pattern keeps its number whatever is added, and
   P2 is unassigned.
2. **One grade for the run, from the pinned profile.**
   - No profile pinned: **P0**.
   - A profile pinned: **P3** only when it states an account of a release under differential
     privacy and declares `publicStructure` (the levels of its histograms, their bin edges and its
     `sampleSize` bands were chosen without the data, or are part of the release), and **every**
     statistic the engine can read from it is noisy under that account. That is: no `rowCount`, no
     column metric (counts, sums, minima, maxima, quantiles), no statistic without a `noise` block,
     and no pair, period, relationship, query or fact statistic, none of which can be released with
     noise in format 1-2-0.
     A noisy statistic that states data is P1 as well: one grouped by a column that is not
     categorical (its group keys are data values), one grouped through a link (in format 1-4-0
     only a link to a category column of a profile table is exempt), and one whose `sampleSize`
     band has `min` equal to `max`. The check covers column, date pair, column pair and
     relationship statistics.
   - Otherwise **P1**, and `EVIDENCE.md` lists why the profile is not P3.

   The bundle's register, its labels and its assumptions do not enter the grade. A pinned profile
   whose document is not at hand cannot be shown to be better than P1.
3. **What P3 rests on, said plainly.** The engine checks the account's arithmetic, that no share is
   below what its mechanism spends, and that the cliques agree. It does not check that noise was
   applied, and it does not check the declaration about the structure. Both are the profiler's
   statement, and the report says so: "Formal guarantee, as stated by the profile's release. The
   engine checks that the stated shares add up, not that noise was applied."
4. **`EVIDENCE.md` states it.** A section, "Privacy Grade", gives the run's grade and what it rests
   on. For a run graded P3 it states the guarantee in the terms NIST SP 800-226 asks for: the unit of
   privacy, the privacy loss (epsilon and delta, or rho), and the accounting, which is the definition
   and how the parts compose (ADR 0019), with what is not covered (ADR 0003's second amendment).
   The mandatory last section, "What Was Not Proven", then opens with "Beyond the guarantee stated
   under Privacy Grade, ...". A run that is not P3 says why, and a profile that carries an account
   but is not P3 says that the account gives the run no guarantee.
5. **What a grade is not.** It is a statement about what the run's numbers rest on. It is not a
   finding that the data is anonymous, which is a controller's assessment against criteria such as
   the EDPB's three, and it is not an ONS level: the spectrum orders data by closeness to the
   original, and the patterns say what stands behind a number. A bound of differential privacy limits
   what any analysis of the output, singling out, linkage and inference included, can learn about
   whether one unit was in the data, for that unit and loss only. Nothing here says more.
6. **Per-column grading is a later refinement.** A column's grade could follow the statistics that
   inform it (its own marginal, any clique or `given` it is in, the inputs of a derive), and a run
   with one exact statistic would then grade its other columns higher. It needs the number-to-statistic
   link to come from the profile and not from the bundle, and this release does not build it. Today the
   run has one grade, and each column's minimum is compared with it.

7. **Sensitivity sets a minimum grade.** A column's FLUID `sensitivity` sets the minimum grade a
   run needs to emit it: `pii`, `phi`, `restricted`, `pseudonymized` and `tokenized` require `P3` or
   stronger, and `P0` meets it too, since the rows were generated without reading any data;
   `confidential` and `internal` require `P1` or stronger; every other label, and a column with no label, allows any pattern. Each labelled
   column's minimum is compared with the run's one grade. P0 is not a formal guarantee: it is the
   engine's statement that it read no data to generate the rows, and the table says so. A check against
   records (`--committed-slice`) reads them, changes no row and moves no grade.
8. **Which gate.** Governance refuses a run in this engine today at `plan`, before anything is written:
   the sovereignty gate refuses a zone outside `allowedZones`
   (`FLX-4001`), and the skill bindings are checked against `agentPolicy` beside it. The minimum grade
   is one more check of that gate, in `flux_engine.governance.privacy`, called from `plan` after the
   parameter register is read against the pinned profile, and it refuses with a new code,
   **`FLX-4005`**, which names every labelled column below its minimum with the run's grade. A plan
   that pins a profile records the grade as `privacyGrade`. `apply` enforces the minimum too, from
   the recorded grade, so a fresh plan, `apply --run-id` and `replay` meet it, as does a plan made by
   an engine that did not check: a plan that pins a profile and records no grade is read as `P1`.
   `ship` is handed the profile and grades it again, and it takes the weaker of that and the recorded
   grade. A labelled column that is not a column of the run is refused, not skipped. The AI-call
   gate (`AIGate`, `FLX-4002`) is a different gate and is not touched.
9. **A bundle may only tighten the mapping.** A Simulation can raise a label's minimum under
   `extensions['com.agentics.flux/1'].privacy.minimumGrade`, for instance `confidential: P3`, or ask
   for `P4` or `P0`. A value below the built-in floor of its label is refused with `FLX-3105`, the
   namespace's own refusal, by `validate` and by every command that reads the bundle. A label that is
   not one of FLUID's and the unassigned `P2` are refused the same way. The declaration is a bundle
   edit, so `inputDigest` covers it.

## Consequences

- Every evidence pack states a pattern. A pack shipped before this section existed is unchanged.
- A profile that mixes noisy and exact statistics is P1 for the whole run, however much of it is
  noisy. It is conservative, and a profiler that wants P3 releases everything it publishes under
  noise, or publishes less.
- The grade reads the profile alone. A bundle cannot change it by what it declares about itself:
  relabelling the numbers that cite the profile as assumptions leaves the grade and the refusal as
  they were.
- A contract that labels a column `pii` and is generated from a profile that holds one exact
  statistic is refused until the profile is released wholly under noise, or the label is corrected.
  That is the gate working, and it is blunt: every column pays for one exact statistic, until
  per-column grading exists.
- Unpinning the profile yields P0, and P0 meets every floor. The engine cannot tell whether numbers
  written by hand came from data, so it states no guarantee for them and does not refuse them. A
  data owner who needs to know where hand-written numbers came from sets that outside the engine.
- A plan that pins a profile records one more key, `privacyGrade`, so the plan digest of such a plan
  differs from one made before. A plan that pins none is unchanged.

## Alternatives considered

- **One flag, formal or not.** Rejected: it hides the difference between a run that reads no data
  (P0) and one that reads a noisy release (P3), which a data owner may treat differently.
- **Grade each column from the register.** Rejected: the register records where a bundle says each
  number comes from, and a bundle writes it as it likes. Relabelling the numbers that cite the
  profile as assumptions graded the run P0 and cleared a floor it should not have. The grade is
  read from the one input a bundle cannot rewrite, the profile its Simulation pins by digest.
- **Refuse at `ship` only.** Rejected: a refusal after the run is drawn spends the work and leaves a
  run directory that was never allowed. `plan` refuses before anything is written, and `apply` and
  `ship` repeat it.
- **Let a bundle lower a floor.** Rejected: the declaration is read by the people a refusal would
  stop.
- **Map patterns to the ONS spectrum.** Rejected: the spectrum measures closeness to the original,
  which a scorecard already reports, and a mapping would imply a risk statement this engine does not
  make.

## Amendment of 2026-11-29: a ceiling, and the grade of a partial account

[ADR 0041](./0041-one-privacy-ledger-per-set-of-records.md) changes two things here. A run meets a floor of `P3` or
`P4` (section 7, or a floor a bundle raised under section 9) only when its ledger's full-cover total is within a
ceiling: the bundle's `privacy.maximumLoss`, or epsilon at most 10 at delta at most `1/N^2`; a bundle may only
tighten it. And a release whose account covers only part of what it published is graded `P1`, with the account
stated beside the grade, never `P3`. `FLX-4005` refuses a run outside the ceiling as it refuses a floor today.
Since ADR 0041's amendment of 2026-12-02 the built-in ceiling is the smaller of epsilon 10 and the ledger's
conversion of rho 1, the records' lifetime budget, at that delta.

## Amendment of 2026-12-01: what profile format 1-6-0 changes in the grade

Profile format `1-6-0` (PROFILE-SPEC.md, sections 3a, 5 and 8) changes three things in a document that names it. A
document of an earlier format is graded as before.

1. **A reference table treated as fixed.** A `references` entry whose table the unit of privacy does not reach
   (`m_T = 0`) and that relates into no reached table no longer keeps a profile from `P3`. Section 2 lists the
   `references` section among what `P3` forbids because a table published whole holds exact data; a table the unit
   never reaches is the same in every neighbouring data set, so the guarantee already treats it as fixed public data
   and publishing it spends no budget. The rest of section 2 stands: a reached table, one that relates into one, and a
   table that holds keys of a unit's rows still keep a profile from `P3`, and the last is the owner's declaration,
   which the evidence names entry by entry.
2. **Structural moves.** The cells of a tracked column's `structural` pairs are zero by a rule the source declares, not
   by a count, as a relationship's `structural` class is. They carry no noise and never keep a profile from `P3`. The
   pairs are part of the declaration about structure; a pair chosen because its count was zero is not structural.
3. **The cover.** A release that states `covers: partial` is never `P3`, as the amendment of 2026-11-29 says for a
   partial account. A release that states `covers: full` and holds a statistic the grade counts as exact is not `P3`
   either; the evidence states the contradiction.

The Consequences' "a profile that mixes noisy and exact statistics is `P1`" reads, for `1-6-0`, with the two
exceptions above: the fixed reference tables and the structural cells are neither noisy nor exact statistics of the
records.

## Amendment of 2026-12-06: confidentiality is a separate axis from the grade

Profile format `1-7-0` (PROFILE-SPEC.md, sections 5c and 8) lets a profile state the classification of its source, the
sensitivity of its columns, its tier and the transforms its owner applied before releasing it. The grade and these
statements answer different questions, and neither is read from the other.

1. **Two axes.** The grade says what a release guarantees about the records it was made from: differential privacy at
   `P3`, exact statistics under disclosure rules at `P1`. A tier says how much of a source's confidential figures a
   release gives to whoever may read the profile. A coarse or a distorted profile is graded as any other, by the
   statistics it holds, and never higher for being coarse or distorted. A release that holds noisy statistics keeps the
   grade its noise earns, and the tier changes none of it. A statistic marked perturbed earns no grade for that mark.
2. **The floor is read from the contract.** A column's sensitivity sets the minimum grade of a run that generates it,
   as point 7 of the Decision says: `pii`, `phi`, `restricted`, `pseudonymized` and `tokenized` need `P3` or stronger, or `P0`, and
   `confidential` and `internal` need `P1`. A tier meets no floor: a `restricted` column is generated from a private
   release or from no data, whatever tier a profile states. The block repeats what the owner took from the contract. It never raises or
   lowers a floor, and a block that disagrees with the contract is the profiler's statement and nothing more.
3. **What the engine does with the block.** It carries the classification, the tier and the transforms to the files of a
   run and to `verify`'s report, which also names the statistics marked perturbed, and it assumes nothing about the absolute values, the calendar anchor or the level
   names of a transformed column. It grades on none of it, and it refuses nothing for it beyond the profile's own
   consistency (`FLX-5036`).
4. **Why a separate axis.** One mechanism for both would make the grade carry a claim it cannot check. The grade of a
   release rests on a noise scale the reader verifies in exact arithmetic (ADR 0019). A transform's size rests on a
   secret the profile never holds, so the reader can check what the document shows and cannot check how far a figure
   was moved. The block states what the owner did, as the cover of a release does (ADR 0041), and a clearance check
   that compares a tier with an audience belongs to the tools that know the audience.
