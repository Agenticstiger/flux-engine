---
title: "Where FLUX fits"
description: "What FLUX is good at, where it is not, how it compares with other synthetic data tools, and where it is heading."
---

# Where FLUX fits

FLUX makes synthetic rows from numbers a bundle declares, under a FLUID data contract, and never by fitting a
model to real records. Most synthetic data tools take the opposite route: they train a model on real data and
sample from it. This page says what FLUX is good at, where it is not, and how it compares with the other tools,
so you can pick the right one for the job.

The facts about FLUX were checked on 24 December 2026 against FLUX 0.21.0, and the other facts on 27 November 2026
against the [sources](#sources) at the end. They are checked again at each FLUX release.

## What FLUX is good at

- **No real records.** Rows come from numbers a bundle declares, or from a profile of aggregates the data owner
  publishes. FLUX never fits a model on records ([ADR 0003](../adr/0003-sdv-bsl-and-aggregate-only-rule.md)), so
  there is nothing to memorise. One optional check, `--committed-slice`, still reads a file of records you pass.
- **The same bytes every time.** The same bundle and seed give the same rows and digests on Linux and macOS, which
  CI checks on every change, and `replay` refuses a run that misses the digest you give it. A generator plugin
  declares its own reproducibility. See [determinism and the seed tree](./determinism-and-the-seed-tree.md).
- **Evidence with every run.** Each shipped run carries `EVIDENCE.md`, which ends in "What Was Not Proven", a
  privacy grade that states what was checked ([ADR 0020](../adr/0020-privacy-grades.md)), the privacy ledger beside
  it ([ADR 0041](../adr/0041-one-privacy-ledger-per-set-of-records.md)), and two unsigned in-toto statements.
  See [the evidence pack](./the-evidence-pack.md).
- **Governed by a contract.** A bundle names a FLUID data contract and pins its bytes, so the rows have the shape
  the contract expects. See [the FLUID seam](./the-seam.md).
- **Deep on time and relations.** It covers lifetimes, seasonal rates, versioned entities with as-of reads, and
  snapshots and change events. It also covers counted children that can follow a parent column, linked rows, and
  association tables that pair two counted sides
  ([ADR 0039](../adr/0039-an-association-table-pairs-two-counted-sides.md)). Consumer-query calibration and sealed
  forecasts complete the list. A bundle's history can also be continued past its end as a living clone, on a clock
  ([ADR 0043](../adr/0043-a-living-clone-runs-a-world-forward-on-a-clock.md)).
- **Offline by default.** No network is needed to produce results, there is no telemetry, and no AI model is
  embedded. CI blocks sockets, runs a journey with no network, and scans the source for network and model clients.
  See [runs offline](./offline.md).

## What FLUX is not good at

- **Realism on complex correlations.** Trained models learn joint patterns of any order from the data. FLUX reproduces
  only the dependence a profile publishes or a bundle declares. This covers noisy multi-column marginals from a
  differentially private profile, and number and timestamp columns through a Gaussian copula of published rank
  correlations. It also covers a column drawn given another, children per parent that follow a parent column, and the rule shares and
  expressions over a relationship's joined rows that a profile of format 1-8-0 releases. A
  pattern that nothing publishes or declares is not reproduced.
- **Getting started.** Point a trained-model tool at a table and it learns. FLUX needs a contract and a bundle,
  written by hand or drafted by `fluxsim init` from a profile
  ([write a bundle from a profile](../how-to/write-a-bundle-from-a-profile.md)).
- **Breadth.** No GANs, VAEs, diffusion models or LLM text generation in the core. Since 0.21.0 a string column can hold
  names, addresses and sentences from a pinned Faker, each made without a look at the row's other columns. A learned
  generator plugin, `flux-learned`, is designed but deferred.
- **Many-core scaling.** A run is quick on one core, but extra workers stop paying off. The 536,500-row links world
  takes 3.64 seconds on one job and 1.09 on 16. On 2.68 million rows, 16 jobs are no faster than 12.
  About 0.6 seconds of every run does not split across workers. 0.15.0 and 0.17.1 moved some of that work, 0.16.0,
  0.16.1, 0.17.0 and 0.21.0 shipped no performance work, 0.18.0 made one generation path faster, 0.19.0 several more
  and 0.20.0 one more, and the figures here were measured on 0.11.0 and not taken again. The other tools have not been
  benchmarked on the same worlds. The [speed roadmap](#roadmap-faster-on-many-cores) says what changed and what is still open.
- **Not evidence, and not a privacy tool by itself.** The rows reproduce the scenario you describe, not the real
  world. Only a P3 run carries a formal privacy guarantee: the profiler adds the noise, and FLUX checks the stated
  budget.
- **Unfinished parts.** A bundle asking for `fidelity: stochastic` is refused, and so is `fidelity: agentic`:
  the model-assisted mode is in no release. Plain `validate` still reads no profile, so it passes a bundle that `plan`
  refuses for the profile the bundle pins. `validate --profile FILE` (added in 0.12.0) refuses what `plan` refuses
  about that profile; `validate --contract FILE --profile FILE` (added in 0.16.0), with no bundle, checks the grade
  floor of the contract's labelled columns before a bundle exists. See [`validate`](../reference/cli/validate.md). A profile that a private release published
  with a noisy history, a noisy `nullCount/2` or noisy query rates (profile format 1-5-0) can stay at grade P3, but a
  release that states `covers: partial` (profile format 1-6-0), or that releases joined-row tables without noise
  (profile format 1-8-0), is graded P1;
  see [write a bundle from a private release](../how-to/write-a-bundle-from-a-private-release.md).
  The three 0.13.0 known issues are fixed in 0.13.1; see the [0.13.1 changelog](https://github.com/Agenticstiger/flux-engine/blob/v0.13.1/CHANGELOG.md).

## The comparison

As published on 27 November 2026 (the FLUX row on 24 December 2026), from each project's own documentation and, for
commercial products, the vendor's. **Yes** means documented, **partly** means documented for some cases only, **no**
means documented as absent, **unverified** means no fetched source says either way, and **n/a** means the question
does not apply. In the "Needs real records" column, every cell starts with yes, partly or no, and "no" is the good
answer: it means no real records are needed. The words in brackets say when. **Kind** tags a tool as a trained model,
privacy-first, rule and schema, or commercial; one tool can carry two tags. FLUX carries its own tag, declared rules
and aggregates, since its numbers are declared or published as aggregates and none is fitted to records.
**Reproducible** means documented to give identical output for the same inputs and seed. **Claimed** means advertised
but not documented. None of the tools was run offline for this page. The notes under the table give the evidence
behind each cell.

| Tool | Kind | Approach | Licence | Needs real records? | Reproducible | Formal privacy (DP) | Multi-table | Time and sequence | Audit evidence | Runs offline |
|---|---|---|---|---|---|---|---|---|---|---|
| **FLUX** 0.21.0 | declared rules and aggregates | Declared rules and published aggregates | Apache-2.0 | no (never to generate) | yes | via profile | yes, with association tables | yes | yes | yes |
| **SDV** 2.2.0 | trained model | Copula, GAN and deep models | BUSL-1.1 | yes (to train) | resampling | no | yes | yes | quality score | yes |
| **synthcity** 0.2.12 | trained model, privacy-first | GANs, VAEs, flows, diffusion | Apache-2.0 | yes (to train) | unverified | some models | not stated | yes | metrics | yes |
| **MOSTLY AI SDK** 6.2.1 | trained model, privacy-first | Deep model (TabularARGN) | Apache-2.0 | yes (to train) | unverified | option | yes | yes | reports | local mode |
| **NeMo Data Designer** 1.0.1 | trained model | LLM with samplers | Apache-2.0 | no (none needed) | not documented | no | not stated | not stated | validators | not by default |
| **NeMo Safe Synthesizer** 0.2.0 | trained model, privacy-first | Fine-tuned LLM | Apache-2.0 | yes (to train) | unverified | opt-in | not stated | experimental | report | local GPU |
| **Gretel** 0.22.20, archived | trained model, commercial | LSTM and GANs | source-available | yes (to train) | unverified | option | unverified | yes | unverified | unverified |
| **fg-data-synthetic** 2.1.0 | trained model | GANs and Gaussian mixtures | MIT | yes (to train) | unverified | none documented | not stated | yes | unverified | yes |
| **DataSynthesizer** 0.1.13 | privacy-first | Bayesian network | MIT | yes (to describe) | seeded | noise | no | no | none | yes |
| **SmartNoise Synth** 1.0.8 | privacy-first | DP marginals and GANs | MIT | yes (to train) | unverified | epsilon | not stated | no | none | yes |
| **private-pgm** mbi 2.1.0 | privacy-first | Model from noisy marginals | Apache-2.0 | partly (noisy marginals only) | unverified | caller's job | not stated | no | none | yes |
| **REaLTabFormer** 0.2.4 | trained model | GPT-2 transformer | MIT | yes (to train) | unverified | none documented | two tables | not stated | none | yes |
| **GReaT** 0.0.14 | trained model | Fine-tuned small LLM | MIT | yes (to train) | mock only | no | not stated | not stated | metrics | yes |
| **Faker** 40.63.0 | rule and schema | Field providers | MIT | no (none needed) | same version | n/a | no | date fields | none | yes |
| **Mimesis** 22.2.0 | rule and schema | Field providers and schemas | MIT | no (none needed) | seeded | n/a | yes | date fields | none | yes |
| **Hypothesis** 6.170.17 | rule and schema | Test-data strategies | MPL-2.0 | no (none needed) | per version | n/a | composite | date fields | counterexamples | yes |
| **dbldatagen** 0.4.0.post1 | rule and schema | Spark rules | Databricks License | partly (optional) | seeded | n/a | yes | date ranges | none | needs Spark |
| **Synth** 0.6.9, dormant | rule and schema | Declarative schema | Apache-2.0 | partly (on import) | seeded | no | yes | series | none | yes |
| **Snaplet Seed** 0.98.0 | rule and schema | Database seeding | MIT | no (none needed) | claimed | n/a | yes | unverified | none | mostly |
| **Mockaroo** hosted | rule and schema, commercial | Field types and formulas | Proprietary | no (none needed) | unverified | n/a | datasets | date fields | unverified | claimed |
| **Tonic** | commercial | Masking, subsetting, generators | Proprietary | partly (most modes) | seeded | some generators | yes | unverified | privacy report | self-hosted |
| **Synthesized** 1.187 | commercial | Masking and generation | Proprietary | partly (optional) | seeded | unverified | yes | unverified | audit log | documented |
| **SAS Data Maker** | commercial, privacy-first | Bayesian network, MST, SMOTE | Proprietary | yes (to train) | unverified | listed | claimed | claimed | unverified | unverified |
| **K2view** TDM 10.1.1 | commercial | Masking, rules, trained model | Proprietary | partly (AI mode) | unverified | unverified | claimed | unverified | reports | unverified |
| **MOSTLY AI platform** 5.10.0 | commercial, privacy-first | Deep models per table | Proprietary | yes (to train) | unverified | Opacus | yes | sequences | QA reports | claimed |

<details>
<summary>Notes behind each cell</summary>

- **FLUX** (flux-sim-engine 0.21.0)
  - Approach: Declared rules and statistics from a contract and an aggregate profile. Joint patterns come from a DP profile's noisy multi-column marginals through a junction tree. Number and timestamp columns are drawn together through a Gaussian copula of published rank correlations.
  - Needs real records: Generation reads only the bundle or an aggregate profile; fitting on records is ruled out (ADR 0003). An optional check, `--committed-slice`, reads a file of records you pass; ADR 0003 moves it into the profiler. `--boundary-state` runs the same check from the owner's state document, without the records.
  - Reproducible: Every run is fingerprinted, and `replay` refuses a run that does not reach the digest you give it. A generator plugin declares its own reproducibility, and a plugin run that cannot be generated again is refused. A plugin runs in a sandboxed worker of its own.
  - Formal privacy (DP): Grade P3 only when the profile states one DP release, declares its public structure and holds only noisy statistics, with a few more conditions (ADR 0020); anything else grades P1. A noisy history, a noisy `nullCount/2` and noisy query rates (profile format 1-5-0) do not stop a profile from P3 (ADR 0019). The profiler adds the noise, and its unit of privacy, such as a customer, can cover that unit's child rows too. FLUX checks the stated budget.
  - Multi-table: Keys, links, counted children whose number can follow a parent column, and association tables that pair two counted sides (ADR 0039); a child reads its parent's values through links and conditions. Patterns across tables come only from what the profile publishes or the bundle declares.
  - Time and sequence: Lifetimes, rates, versions, as-of reads, snapshots and events, and a history continued past its end on a clock as a living clone, whose population can gain entities at a declared rate.
  - Audit evidence: EVIDENCE.md with "What Was Not Proven", two unsigned in-toto statements, a privacy grade, and the privacy ledger. `plan` writes a privacy receipt for a run on a release with an account, and `verify` checks a signed privacy statement offline.
  - Runs offline: Network is used only for destinations you configure, such as a Kafka sink ([stream a simulation into Kafka](../how-to/stream-a-simulation-into-kafka.md)). CI blocks sockets in tests, runs a journey with no network, and scans the source.
- **SDV** (2.2.0; CTGAN 0.13.0 is the latest)
  - Approach: Trained models: Gaussian copula, CTGAN and other deep models
  - Licence: Source-available; each version becomes MIT after 4 years.
  - Needs real records: Train once on real data, then sample from the saved model.
  - Reproducible: A fitted synthesizer repeats its output after `reset_sampling()`; fitting is not documented as deterministic.
  - Formal privacy (DP): None in the open-source package; a paid Enterprise bundle adds DP (DPGCSynthesizer).
- **synthcity** (0.2.12)
  - Approach: Many trained models: GANs, VAEs, flows, diffusion, PrivBayes
  - Formal privacy (DP): DP-GAN, PATE-GAN, PrivBayes; accounting detail unverified.
  - Time and sequence: Time series and survival data.
  - Audit evidence: Fidelity and privacy metric suite.
- **MOSTLY AI SDK** (mostlyai 6.2.1)
  - Approach: Trained deep model (TabularARGN); an LSTM, or optionally a fine-tuned language model, for text
  - Formal privacy (DP): DP training listed; details unverified.
  - Audit evidence: Fidelity and privacy HTML reports.
  - Runs offline: Local is the default; an air-gapped install is documented.
- **NeMo Data Designer** (NVIDIA, data-designer 1.0.1)
  - Approach: LLM and sampler pipeline with column dependencies
  - Needs real records: Seed data optional.
  - Audit evidence: Validators, LLM judges and a column-statistics report (HTML or SVG).
  - Runs offline: Default providers are hosted APIs. Its README documents `NEMO_TELEMETRY_ENABLED=false` to turn telemetry off.
- **NeMo Safe Synthesizer** (NVIDIA, nemo-safe-synthesizer 0.2.0)
  - Approach: Fine-tunes an LLM on tabular data after PII replacement
  - Formal privacy (DP): DP-SGD, off by default; epsilon defaults to 8, delta is set automatically, Rényi DP accounting.
  - Time and sequence: Event sequences and time series; its docs mark temporal support experimental.
  - Audit evidence: HTML report plus quality and privacy scores.
  - Runs offline: NVIDIA A100 class or larger; local vLLM by default.
- **Gretel** (gretel-synthetics 0.22.20, archived)
  - Approach: LSTM, ACTGAN, and a DoppelGANger time-series GAN
  - Licence: Repository archived 18 Feb 2026. NVIDIA reportedly acquired the company in March 2025, and gretel.ai now redirects to NVIDIA.
  - Time and sequence: Time-series DGAN (DoppelGANger).
- **fg-data-synthetic** (2.1.0; formerly ydata-synthetic)
  - Approach: GANs, Gaussian mixtures, TimeGAN, DoppelGANger
  - Licence: The LICENSE file and GitHub say MIT; the PyPI classifier says GPLv3+.
- **DataSynthesizer** (0.1.13)
  - Approach: Describes the data, then samples (independent or Bayesian network)
  - Reproducible: A seed parameter seeds Python's and NumPy's generators; identical output is not promised. It is 0 by default in 0.1.13; the development branch's DataDescriber defaults it to None.
  - Formal privacy (DP): Laplace noise under an epsilon (0.1 by default; 0 turns it off), documented in its code rather than its README.
- **SmartNoise Synth** (OpenDP, 1.0.8)
  - Approach: Marginal (AIM, MST, MWEM), neural (DP-CTGAN, PATE-CTGAN and others) and hybrid DP synthesizers
  - Formal privacy (DP): Takes an epsilon; its docs show a spent-budget tracker; the composition method is not described.
- **private-pgm** (mbi 2.1.0 on PyPI)
  - Approach: Graphical models estimated from noisy marginals; a building block
  - Needs real records: Closest in spirit to FLUX: works from measurements, not rows.
- **REaLTabFormer** (0.2.4)
  - Approach: GPT-2; Seq2Seq for parent and child tables
- **GReaT** (be_great 0.0.14)
  - Approach: Small LLM fine-tuned on rows written as text
  - Needs real records: `fit()` trains on real rows; `mock()` needs none.
  - Reproducible: Only `mock()` documents a seed.
  - Formal privacy (DP): Distance and membership metrics.
  - Runs offline: Downloads models.
- **Faker** (40.63.0)
  - Approach: Per-field providers
  - Reproducible: Its docs warn output may change across patch versions.
- **Mimesis** (22.2.0)
  - Approach: Per-field providers and schemas
  - Reproducible: Its docs warn that some provider methods cannot be seeded.
  - Multi-table: Related schemas with foreign keys (SchemaBuilder, since 20.0.0).
- **Hypothesis** (6.170.17)
  - Approach: Property-based test data strategies
  - Reproducible: Replay blobs are tied to one version; derandomized runs hold until Hypothesis, Python or the test changes.
- **dbldatagen** (Databricks Labs, 0.4.0.post1)
  - Approach: Spark data generator
  - Licence: Use is limited to Databricks Services; not OSI-approved.
  - Needs real records: An experimental mode generates from an existing dataset or schema.
  - Reproducible: "Repeatable, predictable data".
  - Multi-table: Keys, CDC, merge scenarios.
- **Synth** (v0.6.9, 2022, dormant)
  - Approach: Declarative schema (Rust CLI)
  - Needs real records: Can infer distributions from a real database.
  - Reproducible: Default seed 0.
  - Time and sequence: Incrementing, Poisson and cyclical series generators.
  - Runs offline: Telemetry is on by default; `synth telemetry disable` turns it off.
- **Snaplet Seed** (0.98.0, 2024; repo under supabase-community)
  - Approach: TypeScript seeding for databases
  - Licence: The repository LICENSE says MIT; the npm package metadata says FSL-1.1-MIT.
  - Reproducible: README says "fully deterministic".
  - Runs offline: Its AI feature needs a hosted API key.
- **Mockaroo** (hosted; private-cloud image)
  - Approach: Schema and field types, with formulas and uploaded datasets; web and API
  - Needs real records: Its generators need none. It also lists a De-Identify feature, whose page could not be read.
  - Reproducible: No seed option found in its docs.
  - Multi-table: Keys shared through uploaded datasets; no relational generation documented.
  - Time and sequence: Date formulas only.
  - Runs offline: A Docker image for private clouds is advertised; setup docs not found.
- **Tonic** (Structural, Textual, Fabricate)
  - Approach: Masking and de-identification with column generators, and subsetting; Fabricate drafts generation rules from prompts with an LLM
  - Needs real records: Structural transforms source data; its data-free generators need none.
  - Reproducible: A statistics seed gives consistent values across runs, for generators with consistency enabled.
  - Formal privacy (DP): A DP option on the categorical generator, documented as off by default; the continuous generator has the option too, with no default stated (epsilon 1, delta 1/(10n)); data-free generators always apply DP. No privacy accounting described.
  - Multi-table: Subsetting keeps foreign keys, including virtual ones.
  - Audit evidence: A privacy report per job (CSV and PDF), an audit-event API for user access and permission changes, and audit logs in Fabricate and Textual.
  - Runs offline: Self-hosted on Docker or Kubernetes; air-gapped use not documented.
- **Synthesized** (platform 1.187)
  - Approach: Masking, subsetting, and generation from learned column distributions or from a schema and parameters
  - Needs real records: Learns from input data, or generates from a schema and user parameters.
  - Reproducible: A global seed gives the same output for the same input, configuration and version.
  - Formal privacy (DP): Not found in its docs.
  - Multi-table: Foreign keys point to existing parent rows.
  - Audit evidence: Audit and activity logs; SOC 2 Type 2 in progress, with the report expected in December 2026.
  - Runs offline: A documented offline installation; the licence is checked offline.
- **SAS Data Maker** (includes Hazy technology, acquired Nov 2024)
  - Approach: Trained generators: Bayesian network, MST, SMOTE
  - Needs real records: Its listed methods are all fitted on source data.
  - Formal privacy (DP): Differential privacy is listed among its methods; mechanism and accounting not found.
  - Multi-table: Advertised in its November 2025 launch release: multitable data.
  - Time and sequence: Advertised in its November 2025 launch release: time-series data.
  - Runs offline: Its product page describes it on Microsoft Azure; no offline install found.
- **K2view** (TDM 10.1.1)
  - Approach: Masking and entity-based subsetting; rule-based generation, and AI generation from a model you train on source entities
  - Needs real records: The AI mode trains on source entities; the rule mode's needs are not stated.
  - Multi-table: Cross-application integrity is described; the mechanism is not.
  - Audit evidence: Masking execution reports are off by default (`MASKING_REPORT_FLAG`).
- **MOSTLY AI platform** (5.10.0, Jan 2026; Syntho bought the MOSTLY AI trademark and related assets in June 2026)
  - Approach: Trained generative models per table; language models for text
  - Needs real records: Trains on source tables.
  - Formal privacy (DP): Training uses the Opacus library, with a maximum epsilon as a stopping threshold and a delta (default 1e-5); the training log shows epsilon and delta.
  - Audit evidence: Model and data QA reports with distance-to-closest-record and identical-match checks, which are not DP.
  - Runs offline: Its privacy and security page advertises on-premises, air-gapped and private-cloud installs; the install docs read for this page do not mention air-gapped use.

</details>

## Roadmap: faster on many cores

A run is already quick on one core. What holds it back is the part of a run that does not split across workers,
so extra jobs stop paying off, and the smaller the world, the sooner. Measured on 0.11.0, and not taken again
after 0.16.0, on an Apple M4 Max with 16 CPUs, best of 2, in wall seconds:

| World | Rows | 1 job | 16 jobs | Faster by |
|---|--:|--:|--:|--:|
| links | 536,500 | 3.64 | 1.09 | 3.3× |
| large world | 416,000 | 3.12 | 0.85 | 3.7× |
| temporal | 181,000 | 1.27 | 0.66 | 1.9× |
| counts | 145,800 | 1.73 | 0.88 | 2.0× |
| history | 54,954 | 1.40 | 1.04 | 1.3× |

The 0.11.0 changelog names the causes. 0.15.0 is the first release since 0.11.0 to change them, a little. A run with
more than one job starts its worker pool right after the bundle is loaded, so the workers start while the run
compiles. A worker hands each slice back as one block, and on a 16-CPU machine a run of 2.68 million rows took 1.51 s
against 1.63 s at 12 and at 16 jobs. A run imports only the stages it calls, so the related-star fixture starts in
466 ms against 503 ms on one job. `FLUX_CHECK_MEMOS` adds a check of every memo a run keeps, off by default. No
benchmark world is slower by more than its own spread. 0.17.1 changes one more cause: a run with several jobs works
each per-run table out once, in the process that starts the workers, and hands it to them, where each worker used to
draw and read the same parent rows again. At 16 jobs the history world worked out 26 counted layouts, 12 period layouts
and 13 projection sources across all processes, where one job works out 4, 1 and 3, and now works out the same as one
job; the changelog counts that work and gives no wall-clock figure. 0.18.0 changes one more: a child's pass reads the
parent rows its `within` and `lifetimes` rules reach in batches, where a parent too large to keep whole was made again
as a one-row slice for every read, and one job of the chain bundle at scale 30 takes about a fifth of the time it
took, with the same bytes. 0.19.0 changes more. A date within a linked row's lifetime is set for a slice of rows at a
time, so that at one job the chain bundle takes about half the time at scale 30 and about a quarter at scale 100, and
a child reads its parent's lifetimes from the parent's own emit when that emit was made whole. A run with workers
makes each history row once per process and works a random pick's parent column out once, where each worker made them
again; the changelog counts that work, and the history world takes the same time to within 2%. A run also does less
work before its first row. 0.20.0 hands the lifetimes of a parent's rows to the workers as files, where each worker
made those parent rows itself: the chain bundle at 16 jobs takes 0.76 s against 0.95 s, with the same bytes. It also
holds a stored table of conditional weights as an array, which takes about 9 bytes a cell to load where it took 188.
The rest is still open, and the version counts
0.14.0 fits to a large history's rooms can take about three times as long as counts dealt by rank. The target is about
8 times faster at 16 jobs, with every run still byte for byte what it was. It is a target with no date, not a
commitment. 0.16.0, 0.16.1, 0.17.0 and 0.21.0 shipped no performance work, so the list below is as 0.15.0, 0.17.1,
0.18.0, 0.19.0 and 0.20.0 left it.

- **Shrink the serial phases.** Start-up, load, simulate and digest take about 0.6 seconds on one process whatever the
  job count, and generation itself stops gaining past 8 to 12 workers. 0.19.0 does less work before and around a run's
  first row: one job of the related-star fixture at scale 1 takes about 0.13 s less of about 1.0 s.
- **Stop rebuilding layouts in every worker.** Done in 0.17.1 for the per-run tables its changelog entry lists: the
  process that starts the workers works each out once and hands it to them. 0.19.0 does the same for a history's rows
  and for the parent column of a random pick, and bounds what it hands over to 16 MiB. A shaped counted layout still
  costs about 390 MB per million parents (measured on 0.10.0, not measured again), and a worker now receives it from
  that process instead of building it.
- **Cut the run overhead.** At 16 jobs, `fluxsim run` spends about 0.4 seconds more than `fluxsim plan` on the
  same world.
- **Plan time rules faster.** `lifetimes` and `within` cost about 2 ms per child row at plan time (measured on
  0.10.0).
- **Verify large runs faster.** `verify` scores rows grouped by bins one row at a time.

Available today: `apply --shard I/N` makes the I-th of N shares of every emit's rows. The shares joined in
order are the bytes of the run's emits, so a large world can be split across machines. A share carries no run
digest or receipt of its own. See [size and split a run](../how-to/size-and-split-a-run.md).

Not planned: a compiled accelerator. A Rust line renderer was built and measured. Rendering is 12.4 % of a run,
and fed the engine's rows, the Rust renderer took 1.788 µs a row against the engine's 1.218. It is revisited only
if the engine comes to hold columns as arrays
([ADR 0010](../adr/0010-faster-generation-through-a-second-kernel.md)).

## Roadmap: from a static dataset to a living clone

This part is partly built. Every tool in the table above produces a dataset: a snapshot that stops the moment it is
written. FLUX goes further and runs a **living clone** of the specs. The clone is the
contract's world kept moving on a clock. Its entities age, change state, produce events and react to
scenarios. The clone is replayable to the byte.

FLUX already holds most of the pieces. Lifetimes, rates, versions and as-of reads describe how entities move
through time. Overlays describe scenarios. Sealed forecasts and outcome scoring describe how a prediction is
checked against what happened. The seed tree makes every draw replayable. What is missing is the clock that keeps
the world running.

A bundle says which mode its clone runs in. The deterministic mode needs nothing beyond FLUX. The model-assisted
mode adds a small language model (SLM) of your own for more fidelity. The two share the clock and the contract;
the model-assisted mode is a separate package, and removing it leaves the deterministic mode untouched.

### Deterministic mode: the highest sovereignty

Rules and declared statistics only, as every FLUX run without a generator plugin is today
(`fidelity: deterministic`).

- No model and no network. It keeps FLUX's offline guarantee, which CI checks today by running FLUX with the
  network removed.
- A run is fully determined by its bundle and seed: rerun it on any system CI checks and the bytes are identical.
- Nothing leaves your machine unless you name a sink that writes elsewhere, and nothing in a run depends on
  anyone's model.

### Model-assisted mode: more fidelity, opt-in

Your SLM proposes what rules can only approximate; the engine keeps every proposal within the bounds it enforces,
and only the engine changes the world's state (`fidelity: agentic`).

- The model is yours, and pinned. FLUX ships no model and calls no hosted service unless you name one; run the
  model locally and the clone stays offline.
- Prompts carry the contract and the clone's own synthetic state, never real rows.
- Every call a skill makes passes a gate with a hard token budget, and each tick with a call due binds the digest of
  its decisions.
- Each answer is stored under the call's seed path, the model's pin, the prompt's digest and the policy's digest, so a
  replay reads it back without calling the model
  ([ADR 0044](../adr/0044-a-model-proposes-to-a-clone-the-engine-decides.md)). Without recorded answers a rerun
  can differ: a model can answer the same prompt differently from one call to the next, even at temperature 0.

| What you can rely on | Deterministic mode | Model-assisted mode |
|---|---|---|
| A model in the loop | None | Your SLM, pinned |
| Network | Never needed | Not needed when the model runs locally |
| Rerun from bundle and seed alone | Byte-identical | Can differ, because model output varies |
| Replay of a recorded run | Byte-identical | Designed to be byte-identical, from the recorded answers |
| What can change the world's state | Only the bundle's rules and statistics | Only the engine, which may accept a model's proposal within the contract's bounds |
| Where a run may execute | The bundle's sovereignty zones (`allowedZones`), enforced today | The same zones |

A run that declares a zone outside its `allowedZones` is blocked or audited, as the bundle says.

Status: deterministic runs ship today, and so does the clock, for the history continuations a clone accepts in 0.15.0
(`fluxsim clone`, [ADR 0043](../adr/0043-a-living-clone-runs-a-world-forward-on-a-clock.md)), with checkpoints,
`verify`, `export` and `fork`, a terminal view and an MCP server. Since 0.20.0 a history can gain new entities at a declared
rate. A clone sends its ticks to Kafka, to brokers you
name or to one that `clone up --local` starts in Docker for the run. Scenarios on a running clone are not built. The
model-assisted mode is partly built and in no release
([ADR 0044](../adr/0044-a-model-proposes-to-a-clone-the-engine-decides.md)). The core has the gate with its token
budgets and the sovereignty zones. A separate package, `flux-engine-agentic`, has the client for a model server on
your own machine, the skill runner, the store of recorded answers and the first skills. That package is not
published, no `fluxsim` command uses its skills yet, and today's engine refuses `fidelity: agentic` whether or not the
package is installed.

Borrowed patterns: Temporal replays a workflow by reading recorded results instead of calling out again.
TinyTroupe caches model calls and simulation state so a rerun can skip calls it has already made. Concordia has a
game master entity that resolves the players' actions. The FLUX engine plays that role itself, without a model.

The proposal would run in four steps. The decisions behind them are in the ADRs
([0003](../adr/0003-sdv-bsl-and-aggregate-only-rule.md), [0004](../adr/0004-concordia-tinytroupe-adapt-the-pattern.md)
and [0032](../adr/0032-a-generator-plugin-is-declared-graded-and-stored.md)).

1. **Deterministic mode: the clock (built in 0.15.0, for the history continuations a clone accepts).** Integer ticks
   join the time model, so a clone emits events and state changes continuously, ordered by time and then by id, and
   replays from its bundle and seed.
2. **Deterministic mode: scenarios on a running clone.** Overlays could apply while the clone runs (a price change,
   an outage, a new product), and its forecasts could be scored against what it then produces.
3. **Model-assisted mode: your SLM proposes, the engine decides (partly built, in no release).** A separate package
   holds the client for a model you run yourself. Each proposal stays within bounds the engine enforces, and each call
   is budgeted, gated and recorded.
4. **Model-assisted mode: agents with memory and goals.** Entities could act as agents with their own memory and
   goals, in the style of Concordia. The same rules would hold: proposals only, a hard token budget, and a replay that
   reads the recorded answers.

Risks, stated up front:

- Model output can change with server load, because inference servers batch requests differently; the recorded
  answers, not pinning the model, are the guarantee.
- Cost: calling a model at every step is expensive. The rule-only mode costs nothing extra, and the SLM mode calls
  the model only for the decisions rules cannot make well.
- Privacy: a hosted model would send contract text off the machine, so hosted backends stay off unless named.

## Roadmap: learned generators, kept inside your boundary

For data whose patterns are too rich to declare by hand, FLUX plans an optional plugin, `flux-learned`: a
separate package that trains inside the data owner's own environment under differential privacy. Installing the
engine installs none of it.

- **Kept out of the engine.** The engine never fits a model to records and takes no dependency on one; the plugin
  is installed beside it.
- **Declared and stored.** Like any generator plugin, it declares its grade, its privacy account, the digest of
  its model and how reproducible it is
  ([ADR 0032](../adr/0032-a-generator-plugin-is-declared-graded-and-stored.md)).
- **Graded honestly.** A differentially private model from a plugin is grade P4, and a learned model with no
  privacy account is P5 ([ADR 0020](../adr/0020-privacy-grades.md)). The engine's own guarantees do not reach the
  rows it draws, which are a function of the records; what the plugin says about its output is its own.

Status: designed and deferred; the build is not yet scheduled
([ADR 0003](../adr/0003-sdv-bsl-and-aggregate-only-rule.md), amended 23 November 2026).

## Sources

Fetched on 23 November 2026; FLUX and the tool rows re-checked on 27 November 2026, and FLUX again on 24 December 2026.

The sources of the engine's own methods and standards are on the [references](../research/references.md) page, and
[prior art](../research/prior-art.md) says what the engine took from the nearest projects.

- FLUX, at release 0.21.0: the README, the explanation pages ([determinism](./determinism-and-the-seed-tree.md), [the evidence pack](./the-evidence-pack.md), [offline](./offline.md)), ADRs [0003](../adr/0003-sdv-bsl-and-aggregate-only-rule.md), [0010](../adr/0010-faster-generation-through-a-second-kernel.md), [0014](../adr/0014-init-reads-every-statistic-a-profile-publishes.md), [0019](../adr/0019-one-privacy-budget-per-profile-release.md), [0020](../adr/0020-privacy-grades.md), [0021](../adr/0021-clique-marginals-are-drawn-through-a-junction-tree.md), [0022](../adr/0022-rows-read-their-linked-rows.md), [0032](../adr/0032-a-generator-plugin-is-declared-graded-and-stored.md), [0035](../adr/0035-number-columns-are-drawn-through-a-gaussian-copula-of-published-rank-correlations.md), [0036](../adr/0036-binned-number-columns-join-clique-marginals.md), [0037](../adr/0037-child-columns-and-child-counts-follow-their-parent-and-a-unit-can-follow-its-children.md), [0038](../adr/0038-a-kafka-sink-keys-records-by-entity-delivers-each-stream-exactly-once-and-sends-only-what-its-audience-may-see.md), [0039](../adr/0039-an-association-table-pairs-two-counted-sides.md), the [profile specification](../spec/PROFILE-SPEC.md), the [profile request specification](../spec/PROFILE-REQUEST-SPEC.md), the [`replay`](../reference/cli/replay.md), [`apply`](../reference/cli/apply.md) and [`validate`](../reference/cli/validate.md) references, and the changelog
- [SDV sampling](https://docs.sdv.dev/sdv/single-table-data/sampling/sample-realistic-data), [SDV DP bundle](https://docs.sdv.dev/sdv/explore/sdv-bundles/differential-privacy), [github.com/sdv-dev/SDV](https://github.com/sdv-dev/SDV), [pypi sdv](https://pypi.org/pypi/sdv/json), [pypi ctgan](https://pypi.org/pypi/ctgan/json)
- [github.com/vanderschaarlab/synthcity](https://github.com/vanderschaarlab/synthcity)
- [github.com/mostly-ai/mostlyai](https://github.com/mostly-ai/mostlyai), [pypi mostlyai](https://pypi.org/pypi/mostlyai/json)
- [github.com/gretelai/gretel-synthetics](https://github.com/gretelai/gretel-synthetics), [TechCrunch, 19 Mar 2025](https://techcrunch.com/2025/03/19/nvidia-reportedly-acquires-synthetic-data-startup-gretel)
- [github.com/NVIDIA-NeMo/DataDesigner](https://github.com/NVIDIA-NeMo/DataDesigner) (README, telemetry), [github.com/NVIDIA-NeMo/Safe-Synthesizer](https://github.com/NVIDIA-NeMo/Safe-Synthesizer), [Data Designer analysis report](https://github.com/NVIDIA-NeMo/DataDesigner/blob/main/packages/data-designer-config/src/data_designer/config/analysis/utils/reporting.py), [Safe Synthesizer data synthesis](https://nvidia-nemo.github.io/Safe-Synthesizer/latest/product-overview/data_synthesis/)
- [github.com/Data-Centric-AI-Community/fg-data-synthetic](https://github.com/Data-Centric-AI-Community/fg-data-synthetic), [pypi fg-data-synthetic](https://pypi.org/pypi/fg-data-synthetic/json)
- [github.com/DataResponsibly/DataSynthesizer](https://github.com/DataResponsibly/DataSynthesizer), [DataSynthesizer 0.1.13 on PyPI](https://pypi.org/project/DataSynthesizer/0.1.13/) (DataDescriber.py, also on the [development branch](https://github.com/DataResponsibly/DataSynthesizer/blob/master/DataSynthesizer/DataDescriber.py))
- [github.com/opendp/smartnoise-sdk](https://github.com/opendp/smartnoise-sdk)
- [github.com/ryan112358/mbi](https://github.com/ryan112358/mbi) (formerly private-pgm), [pypi mbi](https://pypi.org/pypi/mbi/json)
- [github.com/worldbank/REaLTabFormer](https://github.com/worldbank/REaLTabFormer)
- [github.com/tabularis-ai/be_great](https://github.com/tabularis-ai/be_great)
- [Faker docs](https://faker.readthedocs.io/en/master/), [github.com/lk-geimfari/mimesis](https://github.com/lk-geimfari/mimesis) ([relational data](https://github.com/lk-geimfari/mimesis/blob/master/docs/relational.rst))
- [github.com/shuttle-hq/synth](https://github.com/shuttle-hq/synth) ([series](https://github.com/shuttle-hq/synth/blob/master/docs/docs/content/series.md)), [Hypothesis API](https://hypothesis.readthedocs.io/en/latest/reference/api.html)
- [github.com/databrickslabs/dbldatagen](https://github.com/databrickslabs/dbldatagen) ([generating from existing data](https://databrickslabs.github.io/dbldatagen/public_docs/generating_from_existing_data.html)),[github.com/supabase-community/seed](https://github.com/supabase-community/seed), [npm @snaplet/seed](https://registry.npmjs.org/@snaplet/seed), [Mockaroo help](https://www.mockaroo.com/help)
- Tonic: [differential privacy](https://docs.tonic.ai/app/generation/generators/generator-characteristics/differential-privacy), [privacy report](https://docs.tonic.ai/app/generation/privacy-report), [subsetting](https://docs.tonic.ai/app/generation/subsetting/subsetting-about), [self-hosted deployment](https://docs.tonic.ai/app/admin/on-premise-deployment), [statistics seed](https://docs.tonic.ai/app/workspace/workspace-configuration-settings/advanced-overrides), [Fabricate](https://docs.tonic.ai/fabricate/about-fabricate/data-agent-about), [audit-event API](https://docs.tonic.ai/app/admin/tonic-monitoring-logging/audit-event-api-endpoint), release notes for [Fabricate](https://www.tonic.ai/product-release-notes/fabricate) and [Textual](https://www.tonic.ai/product-release-notes/textual)
- Synthesized: [how generation works](https://docs.synthesized.io/tdk/latest/user_guide/030_core_concepts/how_generation_works), [offline installation](https://docs.synthesized.io/tdk/latest/user_guide/050_deployment_operations/production_setup/offline), [security and compliance](https://docs.synthesized.io/tdk/latest/user_guide/060_security_compliance/), [FAQ](https://docs.synthesized.io/tdk/latest/faq/synthesized-platform), [compliance](https://docs.synthesized.io/tdk/latest/user_guide/060_security_compliance/compliance), [Governor changelog](https://docs.synthesized.io/tdk/latest/changelog/governor)
- SAS Data Maker: [support page](https://support.sas.com/en/software/data-maker-support.html), [product page](https://www.sas.com/en_ie/software/data-maker.html), [Hazy acquisition, Nov 2024](https://www.sas.com/en_gb/news/press-releases/2024/november/hazy-syntheticdata.html), [Microsoft Marketplace launch, Nov 2025](https://www.sas.com/en_ca/news/press-releases/2025/november/data-maker-launches-on-microsoft-marketplace.html)
- K2view: [TDM overview](https://support.k2view.com/Academy/articles/TDM/tdm_overview/01_tdm_overview.html), [synthetic data generation](https://support.k2view.com/Academy/articles/TDM/tdm_gui/19_task_synthetic_data_generation.html), [TDM 10.1.1 release notes](https://support.k2view.com/Academy/Release_Notes/TDM-V10.1/TDM_Release_Notes_V10_1_1.pdf.html), [TDM 10.1 release notes](https://support.k2view.com/Academy/Release_Notes/TDM-V10.1/TDM_Release_Notes_V10_1.pdf)
- MOSTLY AI platform: [differential privacy](https://mostly.ai/docs/generators/configure/enable-differential-privacy), [quality reports](https://mostly.ai/docs/generators/evaluate-quality), [release notes](https://mostly.ai/docs/whats-new), [privacy and security](https://mostly.ai/privacy-and-security), [Syntho acquires the MOSTLY AI brand](https://www.syntho.ai/syntho-acquires-mostly-ai-trademark-and-related-assets/)
- NVIDIA: [NeMo data synthesis](https://docs.nvidia.com/nemo-platform/documentation/synthesize-safe-data/about/data-synthesis), [Data Designer docs](https://docs.nvidia.com/nemo/datadesigner/getting-started/welcome)
- [github.com/google-deepmind/concordia](https://github.com/google-deepmind/concordia), [pypi gdm-concordia](https://pypi.org/pypi/gdm-concordia/json)
- [github.com/microsoft/TinyTroupe](https://github.com/microsoft/TinyTroupe), [Temporal event history](https://docs.temporal.io/encyclopedia/event-history/event-history-python), [Defeating Nondeterminism in LLM Inference](https://thinkingmachines.ai/blog/defeating-nondeterminism-in-llm-inference/) (Thinking Machines, 10 Sep 2025)
- FLUX: [ADR 0004](../adr/0004-concordia-tinytroupe-adapt-the-pattern.md), at release 0.21.0
- [github.com/mesa/mesa](https://github.com/mesa/mesa), [SimPy time and scheduling](https://simpy.readthedocs.io/en/latest/topical_guides/time_and_scheduling.html)
- [github.com/AgentTorch/AgentTorch](https://github.com/AgentTorch/AgentTorch), [github.com/tsinghua-fib-lab/AgentSociety](https://github.com/tsinghua-fib-lab/AgentSociety), [github.com/joonspk-research/generative_agents](https://github.com/joonspk-research/generative_agents)

## Read next

- [Prior art and comparison](../research/prior-art.md): the nearest tools, with sources, and what the engine took from each.
- [First evidence pack in five minutes](../tutorial/first-evidence-pack.md): try FLUX on a small project, in five minutes.
- [The evidence pack, and what it does not claim](./the-evidence-pack.md): what a run can show, and what the pack leaves unsaid.
