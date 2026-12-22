---
title: "Foundations"
description: "The published work the engine builds on, topic by topic, where it follows that work and where it departs from it, each with its decision record."
---

# Foundations

This page walks through the ideas the engine is built from. Each line names the source, the decision record
that cites it, and what the record does with it, in the words of the [references](./references.md) page:
**adopts** (uses the method as published), **adapts** (takes the pattern and changes it), **diverges** (looked
at it and chose differently), **compares** or **context**. The decision record holds the full reasoning; this
page is the map.

One rule shapes most of what follows. The engine never fits a model to records
([ADR 0003][adr0003]). Rows come from numbers a bundle declares or from aggregates a data owner publishes.
So where a published method learns from records, the engine takes its definitions or its sampling step, and
leaves the fitting to the data owner's side or out altogether.

## Determinism and random numbers

The same bundle and seed give the same bytes on every system CI checks
([determinism and the seed tree](../explanation/determinism-and-the-seed-tree.md)). That rules out shared
random streams and any arithmetic whose last bit depends on the machine.

- **A scheduler of its own.** The engine does not use Mesa's scheduler and random streams
  ([ter Hoeven and others 2025][terhoeven2025]): it writes its own scheduler, clock and seed tree, so every
  decision is reproducible from a seed and hashed into a run digest ([ADR 0001][adr0001], diverges). A living
  clone departs from Mesa for the same reason: each draw is addressed by entity and version, not taken from a
  shared stream ([ADR 0043][adr0043], diverges).
- **Counter-based generators.** The second kernel's streams are Philox4x64-10 from Random123
  ([Salmon and others 2011][salmon2011]), as NumPy ships it ([Harris and others 2020][harris2020]), so a draw
  is addressed by its counter and needs no new dependency ([ADR 0010][adr0010], adopts). Seasonal dates use
  the same addressing, so a fixed count of proposals keeps every position fixed ([ADR 0025][adr0025], adopts).
  OpenRAND ([Khan and others 2023][khan2023]), Squares ([Widynski 2020][widynski2020]) and JAX's key
  splitting ([JAX PRNG design][jep263]) were compared; NumPy's policy on stream stability is
  [NEP 19][nep19].
- **Every operation one correctly rounded IEEE operation.** The second kernel's transforms use only basic
  binary64 operations, which [IEEE 754][ieee754] rounds correctly, so each has one answer on every machine
  ([ADR 0010][adr0010], adopts). The normal quantile is Wichura's AS 241 ([Wichura 1988][wichura1988]), the
  logarithm follows fdlibm's method ([fdlibm][fdlibm]), and a bounded integer takes Lemire's test
  ([Lemire 2019][lemire2019]). Karney's exact normal sampler ([Karney 2016][karney2016]) was not chosen: it
  does not map one uniform to one value, so truncation would need rejection. Correctly rounded libraries
  ([Ziv 1991][ziv1991], [Daramy and others 2003][daramy2003], [Sibidanov and others 2022][sibidanov2022])
  were compared.
- **Tested as a generator.** Random123's generators pass TestU01's BigCrush ([L'Ecuyer and Simard
  2007][lecuyer2007]); the engine's own stream battery runs [PractRand][practrand] on both kernels
  ([ADR 0010][adr0010]; [the accuracy design](../accuracy/DESIGN.md)).

## Canonical bytes, digests and evidence

A digest is only as stable as the bytes under it, so every document the engine hashes has one canonical form.

- **JSON.** Canonical JSON is [RFC 8785][rfc8785] ([ADR 0009][adr0009], adopts;
  [KERNEL-SPEC](../spec/KERNEL-SPEC.md)). A profile is one [RFC 8259][rfc8259] JSON object
  ([PROFILE-SPEC](../spec/PROFILE-SPEC.md)), and an integer that may pass 2^53 is written as a decimal
  string, since I-JSON warns that such a number is not read back exactly ([RFC 7493][rfc7493];
  [KERNEL-SPEC-2](../spec/KERNEL-SPEC-2.md)). A Kafka record's value is the exception to sorted keys: it keeps
  the stream's declared field order ([ADR 0038][adr0038], diverges).
- **Addresses and patches.** A statistic is addressed by an [RFC 6901][rfc6901] JSON Pointer; a calibration
  writes [RFC 6902][rfc6902] patches ([ADR 0028][adr0028], adopts); a profile overlay is an
  [RFC 7396][rfc7396] merge patch ([ADR 0030][adr0030], adopts).
- **Time and identifiers.** Timestamps are [RFC 3339][rfc3339] and weekdays and weeks follow
  [ISO 8601][iso8601]; a key written as a UUID is an [RFC 9562][rfc9562] version 8 UUID
  ([KERNEL-SPEC-2](../spec/KERNEL-SPEC-2.md)).
- **Logs and statements.** A living clone's entries are hashed as a Merkle tree in the form of
  [RFC 9162][rfc9162], checked against [transparency-dev/merkle][merkle] ([ADR 0043][adr0043], adopts).
  Privacy statements and model training claims are [in-toto][intoto] statements, and borrow the versioned
  predicate type and resource descriptors of [SLSA][slsa] provenance
  ([PRIVACY-STATEMENT-SPEC](../spec/PRIVACY-STATEMENT-SPEC.md)). Scorecards and the parameter
  register use [OpenLineage][openlineage] facets, [W3C PROV-O][w3cprovo] and [SDMX][sdmx] status codes
  ([PARAMETER-REGISTER-SPEC](../spec/PARAMETER-REGISTER-SPEC.md)).
- **Stored artefacts.** The artefact store takes the layout and descriptors of the [OCI image
  specification][ocispec] and checks a blob's size before its digest; a model's weights take the media type
  of [ModelPack][modelpack] ([ADR 0040][adr0040], adopts).
- **One generation per run.** A plan is reviewed and then applied without planning again, the pattern of a
  saved [terraform plan][terraformplan] ([ADR 0015][adr0015], adapts).

## Privacy: accounting and disclosure control

The engine does not add noise to records; a profiler does. The engine checks what a profile states, grades it
and keeps the account ([the evidence pack](../explanation/the-evidence-pack.md)).

- **Stating a guarantee.** A guarantee is stated with its privacy parameters, its unit of privacy and how the
  loss was accounted for, as [NIST SP 800-226][nistsp800226] asks ([ADR 0019][adr0019], [ADR 0020][adr0020],
  adopts).
- **Composition.** The budget is zero-concentrated DP, in which rho adds under composition
  ([Bun and Steinke 2016][bun2016]; [ADR 0019][adr0019], adopts). The privacy ledger composes Rényi DP at each
  order ([Mironov 2017][mironov2017]), converts a Rényi curve to (epsilon, delta) by Proposition 12 of
  [Canonne and others 2020][canonne2020], ports the subsampled Gaussian's curve of
  [Mironov and others 2019][mironov2019], and takes the event vocabulary of Google's
  [dp_accounting][dpaccounting] ([ADR 0041][adr0041]). Its fixed budget follows diffprivlib's
  accountant and OpenDP's privacy filter ([Holohan and others 2019][holohan2019], [OpenDP][opendp]); the
  subsampled Gaussian also follows [opacus][yousefpour2021].
- **Bounds on the noise.** The checks of a noisy statistic use tail bounds from
  [Laurent and Massart 2000][laurent2000], [Hsu and others 2012][hsu2012] and [Chernoff 1952][chernoff1952]
  ([ADR 0019][adr0019], adopts), and a scorecard bound from [Hoeffding 1963][hoeffding1963]
  ([SCORECARD-SPEC](../spec/SCORECARD-SPEC.md)). A model that sees only a profile's output leaves its grade
  unchanged, by the post-processing theorem ([Dwork and Roth 2014][dwork2014]; [ADR 0044][adr0044]).
- **Shares of a budget.** Each level's share of a total is fixed before any record is read, the shape of the
  2020 Census TopDown algorithm ([Abowd and others 2022][abowd2022]; [ADR 0019][adr0019], adapts). How an
  owner divides one budget among analysts ([Pujol and others 2020][pujol2020]) is left to the owner.
- **Profilers.** A profiler must sample noise without floating-point leaks ([Mironov 2012][mironov2012]),
  for example with the exact discrete samplers of [Canonne and others 2020][canonne2020], and may choose its
  cliques with MST or AIM ([McKenna and others 2021][mckenna2021], [McKenna and others 2022][mckenna2022])
  ([clique selection for profilers](../spec/clique-selection-for-profilers.md)).
- **Disclosure control.** The profile's disclosure rules take ACRO's thresholds ([ACRO][acro]; [ADR 0003][adr0003],
  adopts). A quantile is published as the bin that holds it because output-checking guidelines class an order
  statistic as unsafe unless enough units hold it ([Bond and others 2015][bond2015]; [ADR 0012][adr0012],
  adopts; [Statistics Iceland][statice] compares). Linked tables need more than per-table suppression
  ([Handbook on Statistical Disclosure Control][sdchandbook], [sdcTable][sdctable], [tau-Argus][tauargus],
  [ONS 2024][ons2024]; context).
- **Grades, not a spectrum.** The privacy grades say what stands behind a number. The ONS synthetic data
  spectrum orders data by closeness to the original instead ([ONS working paper 16][ons2018]; [ADR 0020][adr0020],
  diverges). The EDPB's criteria ([EDPB 2026][edpb2026]) and their source ([WP 216][wp216]) are context.

## Statistics: from published aggregates to rows

The rows reproduce only the dependence a profile publishes or a bundle declares. Each method here draws from
numbers, not from records.

- **Which columns depend on which.** `fluxsim init` scores every pair of columns by mutual information and
  keeps the maximum spanning forest, the Chow-Liu tree ([Chow and Liu 1968][chowliu1968]; [ADR 0014][adr0014],
  adopts), built by Kruskal's rule with deterministic ties ([Kruskal 1956][kruskal1956]; [ADR 0021][adr0021]).
  A mean with no spread is filled with the maximum entropy distribution ([Conrad][conrad]).
- **Clique marginals.** Noisy multi-column marginals are drawn through a junction tree, the pattern of
  [mbi][mbi] (formerly private-pgm), with no code used ([ADR 0021][adr0021], adapts). A consumer query's
  constraint enters as evidence propagated through the tree ([Dawid 1992][dawid1992]; [ADR 0028][adr0028],
  adopts), so a conditioned draw needs no rejection. Binned number columns join the cliques through the bin
  pattern of [OpenDP][opendp] and [SmartNoise][smartnoise] ([ADR 0036][adr0036], adapts).
- **Rank correlations.** Number and timestamp columns are drawn together through a Gaussian copula of
  published Kendall's tau and Spearman's rho, with Kruskal's bivariate-normal relations
  ([Kruskal 1958][kruskal1958]) and the noise pattern of DPCopula ([Li and others 2014][li2014])
  ([ADR 0035][adr0035]). A matrix that is not positive definite is shrunk towards the identity
  ([Higham and others 2016][higham2016]); the nearest-correlation-matrix iteration ([Higham 2002][higham2002])
  was not used, because its eigendecompositions differ between builds. Kendall's statistic is counted in
  O(n log n) on the verify side ([Knight 1966][knight1966]); margins with ties are left to cliques ([Genest and Nešlehová
  2007][genest2007]).
- **Versions and gaps.** A gap histogram is recovered from starts and ends by a fixed number of
  Richardson-Lucy updates ([Richardson 1972][richardson1972], [Lucy 1974][lucy1974]; [ADR 0017][adr0017],
  adopts), and a withheld transitions row is the even row of a Dirichlet prior ([Pasanisi and others
  2012][pasanisi2012]). The Iman-Conover coupling ([Iman and Conover 1982][iman1982]) was not chosen.
- **Counts.** Children per parent are counted in integers first, then the rows that take them, the pattern
  of truncate, replicate, sample ([Lovelace and Ballas 2013][lovelace2013]) and of humanleague
  ([Smith 2018][smith2018]) ([ADR 0016][adr0016], adapts). An association table meets the Gale-Ryser
  condition ([Gale 1957][gale1957], [Ryser 1957][ryser1957]) and repairs a repeated pair by double edge
  swaps ([Sjöstrand 2019][sjostrand2019]) ([ADR 0039][adr0039]); a Chung-Lu generator
  ([Chung and Lu 2002][chung2002]) holds degrees only in expectation, so it was not used.
- **Time.** Seasonal rates are drawn by thinning ([Lewis and Shedler 1979][lewis1979]; [ADR 0025][adr0025],
  adapts) in a fixed-count form; an expected count is proportional to exposure as in
  [statsmodels][seabold2010]; seasonal factors follow the product form of [Prophet][taylor2018] and dwell
  times the pattern of [Synthea][walonoski2018].
- **Forecasts.** Each forecast is scored with the interval score ([Gneiting and Raftery 2007][gneiting2007])
  and sealed before its target, as forecast hubs do ([Bracher and others 2021][bracher2021];
  [ADR 0029][adr0029], adopts).

## Relational data: keys, links and histories

- **Rows that follow a parent.** Record-fitted relational models ([SDV][patki2016], [ClavaDDPM][pang2024],
  [REaLTabFormer][solatorio2023], [RC-TGAN][gueye2023], [IRG][li2023irg]) are ruled out by ADR 0003, whatever
  their licence ([ADR 0011][adr0011], diverges), as record-level fitting such as [CTGAN][xu2019] is in
  ADR 0003 itself. A latent type per parent row ([PrivLava][cai2023]) and query-cardinality fitting
  ([SAM][yang2022]) were compared. The record also notes that no method it found reaches 10% on unseen
  [TPC-DS][tpcds] or JOB ([Leis and others 2015][leis2015]) queries from aggregates alone.
- **Private relational releases.** A child column can follow its parent under the neighbouring relation of
  PrivLava ([Cai and others 2023][cai2023]) with a public bound per relationship ([ADR 0037][adr0037], adapts),
  not R2T's ladder of thresholds ([Dong and others 2022][dong2022]). PrivateSQL's truncation of join keys
  above a threshold ([Kotsogiannis and others 2019][kotsogiannis2019]) was read too.
- **Rule-based generators.** dbldatagen, Snowfakery, Misata and SDV's constraints were read for patterns
  only: one concept carried across tables, rules ordered by the columns they read, an end drawn as a
  positive gap from its start ([dbldatagen][dbldatagen], [Snowfakery][snowfakery], [Misata][misata];
  [ADR 0022][adr0022], [ADR 0024][adr0024], adapts).
- **Histories.** An entity is a chain of versions with the end modes of dbt snapshots
  ([dbt][dbt]; [ADR 0017][adr0017], adopts). An as-of read is covered by its parent's period, as SQL:2011
  temporal referential integrity and PostgreSQL 18 define it, with one stated difference: a lifetime here
  includes its end ([ISO/IEC 9075-2:2011][iso9075], [PostgreSQL][postgresql]; [ADR 0024][adr0024], adopts). A history's change events take Debezium's
  `c`, `u` and `d` envelope ([Debezium][debezium]; [ADR 0027][adr0027], [ADR 0038][adr0038], adopts).

## Expressions and queries

- **A closed grammar.** `flux-expr/1` is a small grammar of its own rather than CEL ([CEL][cel];
  [ADR 0002][adr0002], diverges). `flux-expr/2` takes a subset of SQL and checks what it borrows against
  DuckDB ([Raasveldt and Mühleisen 2019][raasveldt2019]; [ADR 0008][adr0008], [ADR 0013][adr0013], adopts),
  with rules that hold on a declared share of rows in the pattern of Great Expectations and Deequ
  ([Great Expectations][greatexpectations], [Schelter and others 2018][schelter2018]; adapts) and violation
  bands in [ODCS][odcs] operators.
- **Consumer queries** run DuckDB in a locked child process, following DuckDB's guidance for untrusted SQL
  ([ADR 0028][adr0028], adopts).

## Streams and living clones

- **Exactly once.** The Kafka sink keys records by entity, commits a stream with its progress in the
  pattern of exactly-once source connectors ([KIP-618][kip618]), and places a key where a Java producer
  would ([librdkafka][librdkafka]; [ADR 0038][adr0038], adopts). A living clone commits one Kafka transaction
  per segment ([KIP-98][kip98]; [ADR 0043][adr0043], adopts). Registry integration is tested against
  [Karapace][karapace]; the sink runs on [Apache Kafka][kafka].
- **On a clock.** A living clone keeps SimPy's real-time pacing and strict mode on the engine's own scheduler
  ([SimPy][simpy]; [ADR 0043][adr0043], adapts).
- **A model proposes, the engine decides.** The kernel keeps the game-master role of Concordia
  ([Vezhnevets and others 2023][vezhnevets2023]); TinyTroupe's replay cache becomes an outcome store written
  ahead of use ([Salem and others 2025][salem2025]); and, as in Temporal's event history, a replay that
  leaves its recorded history is refused ([Temporal][temporal]) ([ADR 0004][adr0004], [ADR 0044][adr0044],
  adapts). AgentTorch was not taken as a dependency, since it is AGPL-3.0; the record leaves its
  archetype-sampling idea open ([AgentTorch][agenttorch]; [ADR 0004][adr0004], diverges). The bound on each proposed row is the KL-constrained tilt that TRPO and DPO share
  ([Schulman and others 2015][schulman2015], [Rafailov and others 2023][rafailov2023]; context), and the
  documented default model is OLMo 2 1B ([OLMo 2][olmo2024]; [MODEL-LOCK-SPEC](../spec/MODEL-LOCK-SPEC.md)).

## Measuring fidelity

The [accuracy record](../accuracy/REPORT.md) and the [fidelity bench](../accuracy/FIDELITY-BENCH.md) hold the
results; these are the sources of their methods.

- The fidelity bench scores runs with SDNist's k-marginal ([SDNist][sdnist]) on survey excerpts from the
  NIST Collaborative Research Cycle archive ([NIST CRC][nistcrc2024]), and takes property definitions from
  [SDMetrics][sdmetrics], with no code imported. The round-trip harness under `e2e/` uses the same score
  ([ADR 0014][adr0014], adopts).
- The seam's fidelity reference is the MST synthesizer without its noise ([McKenna and others
  2021][mckenna2021]; [SEAM-FIDELITY-SPEC](../spec/SEAM-FIDELITY-SPEC.md)).
- An optional privacy judge runs Anonymeter's singling-out, linkability and inference attacks
  ([Giomi and others 2023][giomi2023]; [architecture](../explanation/architecture.md)).
- Parameters say where each number came from, as the ODD protocol asks ([Grimm and others 2020][grimm2020];
  [PARAMETER-REGISTER-SPEC](../spec/PARAMETER-REGISTER-SPEC.md)).

Every source above, and those cited only for context, is on the [references](./references.md) page; the
[sources by decision record](./by-decision.md) page lists them from each record's side.

[adr0001]: ../adr/0001-diverge-from-mesa.md
[adr0002]: ../adr/0002-flux-expr-diverges-from-cel.md
[adr0003]: ../adr/0003-sdv-bsl-and-aggregate-only-rule.md
[adr0004]: ../adr/0004-concordia-tinytroupe-adapt-the-pattern.md
[adr0008]: ../adr/0008-flux-expr-2-derived-columns-and-rules.md
[adr0009]: ../adr/0009-flux-stats-distribution.md
[adr0010]: ../adr/0010-faster-generation-through-a-second-kernel.md
[adr0011]: ../adr/0011-rows-follow-their-key-entity-and-parent.md
[adr0012]: ../adr/0012-a-quantile-is-published-as-the-bin-that-holds-it.md
[adr0013]: ../adr/0013-flux-expr-3-date-parts-date-arithmetic-and-concatenation.md
[adr0014]: ../adr/0014-init-reads-every-statistic-a-profile-publishes.md
[adr0015]: ../adr/0015-one-generation-per-run.md
[adr0016]: ../adr/0016-children-per-parent-are-counted.md
[adr0017]: ../adr/0017-an-entity-is-a-chain-of-versions.md
[adr0019]: ../adr/0019-one-privacy-budget-per-profile-release.md
[adr0020]: ../adr/0020-privacy-grades.md
[adr0021]: ../adr/0021-clique-marginals-are-drawn-through-a-junction-tree.md
[adr0022]: ../adr/0022-rows-read-their-linked-rows.md
[adr0024]: ../adr/0024-dates-follow-their-parent-rows-lifetime.md
[adr0025]: ../adr/0025-dates-follow-seasonal-rates-dwell-times-and-exposure.md
[adr0027]: ../adr/0027-a-history-projects-snapshots-events-and-periods.md
[adr0028]: ../adr/0028-consumer-queries-run-locked-compile-requirements-and-calibrate.md
[adr0029]: ../adr/0029-response-families-forecast-the-next-state-and-every-forecast-is-scored.md
[adr0030]: ../adr/0030-identifier-formats-text-cells-and-profile-overlays.md
[adr0035]: ../adr/0035-number-columns-are-drawn-through-a-gaussian-copula-of-published-rank-correlations.md
[adr0036]: ../adr/0036-binned-number-columns-join-clique-marginals.md
[adr0037]: ../adr/0037-child-columns-and-child-counts-follow-their-parent-and-a-unit-can-follow-its-children.md
[adr0038]: ../adr/0038-a-kafka-sink-keys-records-by-entity-delivers-each-stream-exactly-once-and-sends-only-what-its-audience-may-see.md
[adr0039]: ../adr/0039-an-association-table-pairs-two-counted-sides.md
[adr0040]: ../adr/0040-an-artefact-store-read-by-size-then-digest.md
[adr0041]: ../adr/0041-one-privacy-ledger-per-set-of-records.md
[adr0043]: ../adr/0043-a-living-clone-runs-a-world-forward-on-a-clock.md
[adr0044]: ../adr/0044-a-model-proposes-to-a-clone-the-engine-decides.md

[abowd2022]: ./references.md#abowd2022
[acro]: ./references.md#acro
[agenttorch]: ./references.md#agenttorch
[bond2015]: ./references.md#bond2015
[bracher2021]: ./references.md#bracher2021
[bun2016]: ./references.md#bun2016
[cai2023]: ./references.md#cai2023
[canonne2020]: ./references.md#canonne2020
[cel]: ./references.md#cel
[chernoff1952]: ./references.md#chernoff1952
[chowliu1968]: ./references.md#chowliu1968
[chung2002]: ./references.md#chung2002
[conrad]: ./references.md#conrad
[daramy2003]: ./references.md#daramy2003
[dawid1992]: ./references.md#dawid1992
[dbldatagen]: ./references.md#dbldatagen
[dbt]: ./references.md#dbt
[debezium]: ./references.md#debezium
[dong2022]: ./references.md#dong2022
[dpaccounting]: ./references.md#dpaccounting
[dwork2014]: ./references.md#dwork2014
[edpb2026]: ./references.md#edpb2026
[fdlibm]: ./references.md#fdlibm
[gale1957]: ./references.md#gale1957
[genest2007]: ./references.md#genest2007
[giomi2023]: ./references.md#giomi2023
[gneiting2007]: ./references.md#gneiting2007
[greatexpectations]: ./references.md#greatexpectations
[grimm2020]: ./references.md#grimm2020
[gueye2023]: ./references.md#gueye2023
[harris2020]: ./references.md#harris2020
[higham2002]: ./references.md#higham2002
[higham2016]: ./references.md#higham2016
[hoeffding1963]: ./references.md#hoeffding1963
[holohan2019]: ./references.md#holohan2019
[hsu2012]: ./references.md#hsu2012
[ieee754]: ./references.md#ieee754
[iman1982]: ./references.md#iman1982
[intoto]: ./references.md#intoto
[iso8601]: ./references.md#iso8601
[iso9075]: ./references.md#iso9075
[jep263]: ./references.md#jep263
[kafka]: ./references.md#kafka
[karapace]: ./references.md#karapace
[karney2016]: ./references.md#karney2016
[khan2023]: ./references.md#khan2023
[kip618]: ./references.md#kip618
[kip98]: ./references.md#kip98
[knight1966]: ./references.md#knight1966
[kotsogiannis2019]: ./references.md#kotsogiannis2019
[kruskal1956]: ./references.md#kruskal1956
[kruskal1958]: ./references.md#kruskal1958
[laurent2000]: ./references.md#laurent2000
[lecuyer2007]: ./references.md#lecuyer2007
[leis2015]: ./references.md#leis2015
[lemire2019]: ./references.md#lemire2019
[lewis1979]: ./references.md#lewis1979
[li2014]: ./references.md#li2014
[li2023irg]: ./references.md#li2023irg
[librdkafka]: ./references.md#librdkafka
[lovelace2013]: ./references.md#lovelace2013
[lucy1974]: ./references.md#lucy1974
[mbi]: ./references.md#mbi
[mckenna2021]: ./references.md#mckenna2021
[mckenna2022]: ./references.md#mckenna2022
[merkle]: ./references.md#merkle
[mironov2012]: ./references.md#mironov2012
[mironov2017]: ./references.md#mironov2017
[mironov2019]: ./references.md#mironov2019
[misata]: ./references.md#misata
[modelpack]: ./references.md#modelpack
[nep19]: ./references.md#nep19
[nistcrc2024]: ./references.md#nistcrc2024
[nistsp800226]: ./references.md#nistsp800226
[ocispec]: ./references.md#ocispec
[odcs]: ./references.md#odcs
[olmo2024]: ./references.md#olmo2024
[ons2018]: ./references.md#ons2018
[ons2024]: ./references.md#ons2024
[openlineage]: ./references.md#openlineage
[opendp]: ./references.md#opendp
[pang2024]: ./references.md#pang2024
[pasanisi2012]: ./references.md#pasanisi2012
[patki2016]: ./references.md#patki2016
[postgresql]: ./references.md#postgresql
[practrand]: ./references.md#practrand
[pujol2020]: ./references.md#pujol2020
[raasveldt2019]: ./references.md#raasveldt2019
[rafailov2023]: ./references.md#rafailov2023
[rfc3339]: ./references.md#rfc3339
[rfc6901]: ./references.md#rfc6901
[rfc6902]: ./references.md#rfc6902
[rfc7396]: ./references.md#rfc7396
[rfc7493]: ./references.md#rfc7493
[rfc8259]: ./references.md#rfc8259
[rfc8785]: ./references.md#rfc8785
[rfc9162]: ./references.md#rfc9162
[rfc9562]: ./references.md#rfc9562
[richardson1972]: ./references.md#richardson1972
[ryser1957]: ./references.md#ryser1957
[salem2025]: ./references.md#salem2025
[salmon2011]: ./references.md#salmon2011
[schelter2018]: ./references.md#schelter2018
[schulman2015]: ./references.md#schulman2015
[sdchandbook]: ./references.md#sdchandbook
[sdctable]: ./references.md#sdctable
[sdmetrics]: ./references.md#sdmetrics
[sdmx]: ./references.md#sdmx
[sdnist]: ./references.md#sdnist
[seabold2010]: ./references.md#seabold2010
[sibidanov2022]: ./references.md#sibidanov2022
[simpy]: ./references.md#simpy
[sjostrand2019]: ./references.md#sjostrand2019
[slsa]: ./references.md#slsa
[smartnoise]: ./references.md#smartnoise
[smith2018]: ./references.md#smith2018
[snowfakery]: ./references.md#snowfakery
[solatorio2023]: ./references.md#solatorio2023
[statice]: ./references.md#statice
[tauargus]: ./references.md#tauargus
[taylor2018]: ./references.md#taylor2018
[temporal]: ./references.md#temporal
[terhoeven2025]: ./references.md#terhoeven2025
[terraformplan]: ./references.md#terraformplan
[tpcds]: ./references.md#tpcds
[vezhnevets2023]: ./references.md#vezhnevets2023
[w3cprovo]: ./references.md#w3cprovo
[walonoski2018]: ./references.md#walonoski2018
[wichura1988]: ./references.md#wichura1988
[widynski2020]: ./references.md#widynski2020
[wp216]: ./references.md#wp216
[xu2019]: ./references.md#xu2019
[yang2022]: ./references.md#yang2022
[yousefpour2021]: ./references.md#yousefpour2021
[ziv1991]: ./references.md#ziv1991
