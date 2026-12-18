---
title: "Prior art and comparison"
description: "The tools nearest to the engine, what each is, what the engine took from it and where it departs, with versions and licences read from each project."
---

# Prior art and comparison

These are the projects the decision records name most often: the nearest synthetic data tools, the
simulation frameworks the engine chose not to build on, and the privacy libraries whose methods it follows.
For each, the table says what the project is, what the engine took from it, and where it departs. The
reasoning is in the decision record each line links to.

[Where FLUX fits](../explanation/compared.md) compares the engine with 24 other tools, feature by feature,
including commercial products. This page is narrower: only the projects the engine's own decisions read, and
only what the decisions say about them.

## The nearest projects

Versions are the latest release on PyPI, and licences are as PyPI or GitHub state them, both read on
18 December 2026. [Where FLUX fits](../explanation/compared.md) gives the versions it read on 27 November 2026,
so a version there can be older than the one here (Faker is an example).

| Project | What it is | Latest release | Licence | What the engine took | Where it departs |
|---|---|---|---|---|---|
| [SDV][patki2016] | Synthesizers trained on real records: a Gaussian copula, GANs and other deep models | 2.2.0 (6 November 2026) | BUSL-1.1 | Patterns only: one concept carried across tables ([ADR 0022][adr0022]), child parameters on the parent row ([ADR 0023][adr0023]), and an end drawn as a positive gap from its start ([ADR 0024][adr0024]) | Never fits a model to records, and depends on no record-level library ([ADR 0003][adr0003]) |
| [SDMetrics][sdmetrics] | Metrics for the quality of synthetic data | 0.33.1 (25 November 2026) | MIT | The definitions of the cardinality checks ([ADR 0016][adr0016]) and of the fidelity bench's properties ([fidelity bench](../accuracy/FIDELITY-BENCH.md)) | Takes definitions, not code ([ADR 0003][adr0003]) |
| [synthcity][qian2023] | A library of trained generative models, some with privacy guarantees | 0.2.12 (8 May 2025) | Apache-2.0 | Nothing | Fits on records, so it is not a dependency in any extra ([ADR 0003][adr0003]) |
| [DataSynthesizer][ping2017] | A Bayesian network over one table, with differential privacy | 0.1.13 (18 October 2023) | MIT | Nothing | Compared as a fitted route that rows following a parent did not take ([ADR 0011][adr0011]) |
| [Mesa][terhoeven2025] | The standard Python framework for agent-based modelling | 3.5.4 (26 November 2026) | Apache-2.0 | Nothing | A scheduler, clock and seed tree of its own, so every decision is reproducible byte for byte ([ADR 0001][adr0001]); draws addressed by entity and version, not shared streams ([ADR 0043][adr0043]) |
| [Concordia][vezhnevets2023] | Generative agent-based modelling, with a game master that resolves actions through a language model | 2.4.0 (6 March 2026) | Apache-2.0 | The game-master pattern: a model proposes, the kernel decides ([ADR 0004][adr0004], [ADR 0044][adr0044]) | No dependency, and no model call on replay |
| [TinyTroupe][salem2025] | Persona simulation driven by a language model | not read | MIT | Its replay cache, made an outcome store written ahead of use ([ADR 0044][adr0044]) | No dependency ([ADR 0004][adr0004]) |
| [mbi][mbi] (formerly private-pgm) | Estimates a distribution from noisy marginals | 2.1.0 (6 November 2026) | Apache-2.0 | The junction tree pattern for clique marginals ([ADR 0021][adr0021]) and for conditioning ([ADR 0028][adr0028]) | No code used or depended on; the profiler fits, the engine draws |
| [OpenDP][opendp] and [SmartNoise][smartnoise] | A library of differential privacy algorithms, and synthesizers such as MST and AIM built on it | 0.17.0 (17 December 2026); smartnoise-synth 1.0.8 (15 April 2026) | MIT | The bin pattern for number columns ([ADR 0036][adr0036]) and the privacy filter's fixed budget ([ADR 0041][adr0041]) | Compared for composition and units of privacy, not used ([ADR 0019][adr0019], [ADR 0037][adr0037]) |
| [Tumult Analytics][berghel2022] | A framework for differentially private queries | 0.21.0 (30 June 2026) | Apache-2.0 | Nothing | Compared for sensitivity and units of privacy ([ADR 0019][adr0019], [ADR 0037][adr0037], [ADR 0041][adr0041]) |
| [dp_accounting][dpaccounting] | Google's privacy accounting library | 0.7.0 (10 November 2026) | Apache-2.0 | The event vocabulary and Rényi composition, as a test reference that runs apart ([ADR 0041][adr0041]) | The ledger's own accounting is in the standard library |
| [ACRO][acro] | Tools for checking research outputs before they leave a secure environment | not read | MIT | The disclosure thresholds and rounding of the profile's rules ([ADR 0003][adr0003], [ADR 0012][adr0012]) | Counts rows where output-checking guidelines count units ([ADR 0011][adr0011]) |
| [Faker][faker] | Fake values from field providers | 40.83.0 (17 December 2026) | MIT | Plausible text cells, at a pinned version, with its random source replaced by the engine's streams ([ADR 0030][adr0030]) | Not used for event times: it has no seasonal draw ([ADR 0025][adr0025]) |
| [Synthea][walonoski2018] | Synthetic patients and their health records | not read | Apache-2.0 | The dwell pattern of a state ([ADR 0025][adr0025]) | Context only for a living clone's states ([ADR 0043][adr0043]) |
| [dbldatagen][dbldatagen] and [Snowfakery][snowfakery] | Rule-based generators of related tables | 0.4.0.post1 (26 July 2024); 4.2.1 (9 January 2026) | Databricks License; BSD-3-Clause | Patterns only: rules ordered by the columns they read, a unique pair as a unique pick, and weights or odds per value ([ADR 0022][adr0022], [ADR 0023][adr0023]) | Nothing of their code; Snowfakery's repository is archived ([ADR 0022][adr0022]) |

"Not read" means the version was not read from a package index for this page: TinyTroupe, ACRO and Synthea
are installed from their repositories.

## Build or contribute

A project that reuses nothing of a neighbour should say why it did not contribute to it instead. The
decision records give these reasons:

- **Mesa.** The engine needs a closed scheduler whose every step is hashed into a run digest and is free of
  floating-point accumulation. Adapting Mesa's model and scheduler classes to a determinism contract they
  were not designed to hold was judged more costly than writing a few hundred lines ([ADR 0001][adr0001]).
- **SDV, synthcity and other trained models.** They fit models to records, which the engine rules out for
  every route, and SDV's licence, BUSL-1.1, is source-available rather than open source ([ADR 0003][adr0003]).
- **Concordia and TinyTroupe.** Both call a language model at run time. Concordia has no seed or replay
  mechanism for those calls; TinyTroupe caches them for replay. The engine keeps both patterns, turns the cache
  into an outcome store written ahead of use, and never calls a model on replay
  ([ADR 0004][adr0004], [ADR 0044][adr0044]).
- **mbi and the DP synthesizers.** MST and AIM measure noisy marginals of the records and fit a model to them
  with mbi, on the data owner's side. The engine draws from the noisy marginals a profile publishes, through a
  junction tree of its own: it takes the pattern, not the code ([ADR 0021][adr0021]).

## What differs, and what it costs

What the engine does that the projects above do not, and what that costs, is written out in [Where FLUX
fits](../explanation/compared.md): no real records, the same bytes every time, evidence with every run,
governance by a contract, and depth on time and relations; against that, realism only on the dependence a
profile publishes, more work to start, and less breadth of models.

[adr0001]: ../adr/0001-diverge-from-mesa.md
[adr0003]: ../adr/0003-sdv-bsl-and-aggregate-only-rule.md
[adr0004]: ../adr/0004-concordia-tinytroupe-adapt-the-pattern.md
[adr0011]: ../adr/0011-rows-follow-their-key-entity-and-parent.md
[adr0012]: ../adr/0012-a-quantile-is-published-as-the-bin-that-holds-it.md
[adr0016]: ../adr/0016-children-per-parent-are-counted.md
[adr0019]: ../adr/0019-one-privacy-budget-per-profile-release.md
[adr0021]: ../adr/0021-clique-marginals-are-drawn-through-a-junction-tree.md
[adr0022]: ../adr/0022-rows-read-their-linked-rows.md
[adr0023]: ../adr/0023-a-catalogue-and-the-rows-that-follow-it.md
[adr0024]: ../adr/0024-dates-follow-their-parent-rows-lifetime.md
[adr0025]: ../adr/0025-dates-follow-seasonal-rates-dwell-times-and-exposure.md
[adr0028]: ../adr/0028-consumer-queries-run-locked-compile-requirements-and-calibrate.md
[adr0030]: ../adr/0030-identifier-formats-text-cells-and-profile-overlays.md
[adr0036]: ../adr/0036-binned-number-columns-join-clique-marginals.md
[adr0037]: ../adr/0037-child-columns-and-child-counts-follow-their-parent-and-a-unit-can-follow-its-children.md
[adr0041]: ../adr/0041-one-privacy-ledger-per-set-of-records.md
[adr0043]: ../adr/0043-a-living-clone-runs-a-world-forward-on-a-clock.md
[adr0044]: ../adr/0044-a-model-proposes-to-a-clone-the-engine-decides.md

[acro]: ./references.md#acro
[berghel2022]: ./references.md#berghel2022
[dbldatagen]: ./references.md#dbldatagen
[dpaccounting]: ./references.md#dpaccounting
[faker]: ./references.md#faker
[mbi]: ./references.md#mbi
[opendp]: ./references.md#opendp
[patki2016]: ./references.md#patki2016
[ping2017]: ./references.md#ping2017
[qian2023]: ./references.md#qian2023
[salem2025]: ./references.md#salem2025
[sdmetrics]: ./references.md#sdmetrics
[smartnoise]: ./references.md#smartnoise
[snowfakery]: ./references.md#snowfakery
[terhoeven2025]: ./references.md#terhoeven2025
[vezhnevets2023]: ./references.md#vezhnevets2023
[walonoski2018]: ./references.md#walonoski2018
