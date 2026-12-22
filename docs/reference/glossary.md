---
title: "Glossary"
description: "Short definitions of the words these docs use, from aggregate to What Was Not Proven, each with a link to the page that explains it."
---

# Glossary

Short definitions of the words these docs use. Each entry says what the thing is in a sentence or two, and points to the page that explains it. If you are new, start with [FLUX in plain words](../explanation/in-plain-words.md), which explains each term as it goes.

## Aggregate

A number that sums up many records, such as a count or a share. A [histogram](#histogram) is a set of such counts. A [profile](#profile) is made of aggregates.

See [How init reads a profile](./how-init-reads-a-profile.md).

## Apply

The step after plan. It writes the rows the plan staged into the run directory, and records how each column was produced.

See [the six-step loop](../explanation/the-six-step-loop.md#walking-the-steps-one-at-a-time).

## Bundle

A folder of plain text files, written in YAML, that declares a synthetic world: a population, what it does, and what the business does about it.

See [Words this page uses](../explanation/architecture.md#words-this-page-uses).

## Clique

A small set of columns whose joint counts a profile publishes, such as plan and market together. FLUX draws the columns of a clique together, so that their joint counts follow the profile.

See [How dependence is drawn](../explanation/how-dependence-is-drawn.md#way-1-columns-in-a-clique-are-drawn-together).

## Contract

A FLUID document that describes a data product: its tables, with their columns, types and keys. A [Simulation](#simulation) names the contract its rows must follow. Also called a FLUID contract.

See [the FLUID seam](../explanation/the-seam.md).

## Data owner

The team that holds the real data. It runs the [profiler](#profiler) next to the data and publishes only the [profile](#profile).

See [FLUX in plain words](../explanation/in-plain-words.md#who-does-what).

## Determinism

The same bundle and the same [seed](#seed) give the same bytes on every system the project's tests cover. Files that carry a clock or a key differ, and a generator plugin repeats only as far as it declares.

See [Determinism and the seed tree](../explanation/determinism-and-the-seed-tree.md).

## Digest

A SHA-256 fingerprint of some bytes. Change one byte and the digest changes.

See [Words this page uses](../explanation/architecture.md#words-this-page-uses).

## Emit

One table that a [Simulation](#simulation) writes. A run writes one stream of rows for each emit.

See [Architecture and patterns](../explanation/architecture.md#what-a-run-can-generate).

## Evidence pack

The archive that `fluxsim ship` writes. It holds the bundle, the whole run, a [manifest](#manifest) of fingerprints, and a report that says what the run does not claim.

See [The evidence pack, and what it does not claim](../explanation/the-evidence-pack.md).

## Expose

FLUID's word for a table in a data product. A [contract](#contract) lists its exposes with their columns.

See [the FLUID seam](../explanation/the-seam.md#what-the-contract-contains).

## Fidelity check

A test that a bundle declares: chosen statistics of the rows must fall within stated margins of the same statistics from a profile or from a slice of data that you supply. If one fails, `ship` packs nothing.

See [Ship with evidence](../how-to/ship-with-evidence.md).

## FLUID

The specification for data products. The name stands for Federated Layered Universal Build Interchange Definition. FLUX writes rows that follow a FLUID [contract](#contract).

See [Words this page uses](../explanation/architecture.md#words-this-page-uses).

## FLUX

The specification for declared synthetic customer universes. The name stands for Flow Language for Universe eXperimentation. The FLUX Simulation Engine, `fluxsim`, runs a FLUX [bundle](#bundle).

See [Words this page uses](../explanation/architecture.md#words-this-page-uses).

## Foreign key

A column whose value names a row of another table, such as the customer an order belongs to. The engine fills it with a key from the parent table.

See [Give every parent its children](../how-to/give-every-parent-its-children.md).

## Gaussian copula

A method that links number columns by their ranks while each keeps its own histogram. FLUX uses it to give two columns a stated rank correlation.

See [How dependence is drawn](../explanation/how-dependence-is-drawn.md#way-2-number-columns-get-a-stated-rank-correlation).

## Generator plugin

An add-on that supplies the values of some columns, such as a model trained elsewhere. It declares its privacy grade, and the engine runs it in a confined worker process by default.

See [ADR 0032](../adr/0032-a-generator-plugin-is-declared-graded-and-stored.md).

## Genesis

The recorded run that a living clone carries on from. Tick 1 is the first step of the clone's clock after the genesis.

See [A living clone, tick by tick](../tutorial/a-living-clone.md).

## Golden baseline

The [run digest](#run-digest) of an earlier run, kept so that a later run can be compared with it. `verify --update-golden` records one.

See [the six-step loop](../explanation/the-six-step-loop.md#why-verify-has-five-legs).

## Head

One fingerprint, a Merkle root, that stands for every tick of a living clone so far. It changes when a tick is added, and when any earlier tick differs.

See [Prove, fork and replay a living clone](../tutorial/prove-and-fork-a-living-clone.md).

## Histogram

A count of how many values fall in each range, or in each category. A [profile](#profile) holds histograms, and a bundle can declare them to shape a column.

See [Draw a column given another](../how-to/draw-a-column-given-another.md).

## Journey

A rule in a bundle for what happens when a [signal](#signal) fires. An intervention is offered, and each kind of customer may succeed with a stated chance and move to a new state.

See [Add a journey](../how-to/add-a-journey.md).

## Junction tree

A tree that FLUX builds over the cliques of a table. It fixes the order in which the columns are drawn, each given the columns it shares with the clique above.

See [How dependence is drawn](../explanation/how-dependence-is-drawn.md#way-1-columns-in-a-clique-are-drawn-together).

## Kernel

The six core packages of the engine, held to the determinism rules so that a run repeats exactly.

See [Words this page uses](../explanation/architecture.md#words-this-page-uses).

## Leaf

The record of one tick of a living clone: the digest and row count of each table, plus any entries that took effect. Leaf 0 is the genesis. The head is built from the leaves.

See [Time: lifetimes, versions, rates and clones](../explanation/time-in-a-run.md#a-world-that-keeps-going-the-living-clone).

## Lifetime

The span from a row's start date to its end date. A row with no end is open. A `within` entry in a bundle keeps a date inside the lifetime of the row it links to.

See [Time: lifetimes, versions, rates and clones](../explanation/time-in-a-run.md#a-date-follows-the-lifetime-of-its-parent).

## Living clone

A run carried on past its last day, one tick of a clock at a time, with a head built from one leaf per tick. A clone can be paused, forked and replayed.

See [A living clone, tick by tick](../tutorial/a-living-clone.md).

## Manifest

The list of every file in an [evidence pack](#evidence-pack) with its [digest](#digest). The digests are rolled into one [Merkle root](#merkle-root).

See [The evidence pack, and what it does not claim](../explanation/the-evidence-pack.md#what-is-in-it).

## Merkle root

One digest that covers the digests of many files, so that a change to any file changes it.

See [The evidence pack, and what it does not claim](../explanation/the-evidence-pack.md#what-a-recipient-can-check).

## Persona

A kind of customer in the simulated world, described by demographics, named traits and a worldview.

See [Model your customers](../how-to/model-customers.md).

## Plan

The step that runs the simulation once and writes down what it saw, in `plan.json`. The run's id is taken from the plan's digest.

See [The plan and the run directory](./plan-and-run-directory.md).

## Privacy grade

The label a report gives a run for the privacy pattern its numbers rest on, such as P0 (assumed by hand) or P1 (aggregates that passed the profiler's checks). It is a label, not a guarantee.

See [The evidence pack, and what it does not claim](../explanation/the-evidence-pack.md#which-privacy-pattern-the-run-rests-on).

## Privacy ledger

The total of the privacy losses of the releases a run rests on that name the same records. FLUX adds them, converts the sum once, and holds the records to a lifetime budget. A partial release is listed apart.

See [What a profile publishes, and what a run can claim](../explanation/what-a-profile-publishes.md#what-the-budget-and-the-ledger-count).

## Profile

A JSON file of [aggregate](#aggregate) statistics about real data, such as counts, shares of nulls and histograms. It is not a copy of the records. It may also hold reference tables, such as a product list, published whole.

See [How init reads a profile](./how-init-reads-a-profile.md).

## Profiler

The tool, `fluid profile`, that reads real data where it lives and writes a [profile](#profile).

See [Architecture and patterns](../explanation/architecture.md#the-big-picture).

## Rank correlation

A number that says how far two columns rise and fall together, whatever their histograms are. Kendall's tau and Spearman's rho are two of them.

See [How dependence is drawn](../explanation/how-dependence-is-drawn.md#way-2-number-columns-get-a-stated-rank-correlation).

## Replay

Running a recorded plan again to check that it gives the same [digest](#digest). The command is `fluxsim replay`. For a living clone, `fluxsim clone replay` recomputes the head.

See [the replay command](./cli/replay.md) and [Prove, fork and replay a living clone](../tutorial/prove-and-fork-a-living-clone.md).

## Run

One pass of the engine over a bundle. `fluxsim run` plans and applies in one call. A run has an id taken from its plan's digest.

See [the six-step loop](../explanation/the-six-step-loop.md).

## Run digest

One digest that covers the parts of a run, such as its rows and records. If a part changes, the digest no longer matches.

See [the six-step loop](../explanation/the-six-step-loop.md#why-verify-has-five-legs).

## Scorecard

The exact scores of a run against its profile, or against what its bundle declares: per property, per table, per dimension and overall.

See [the scorecard specification](../spec/SCORECARD-SPEC.md).

## Seam

The point where a [Simulation](#simulation) meets its [contract](#contract). A Simulation refers to the contract and never restates it.

See [the FLUID seam](../explanation/the-seam.md).

## Seed

A number that fixes every random choice in a run, so that the run can be repeated exactly.

See [Determinism and the seed tree](../explanation/determinism-and-the-seed-tree.md#the-seed-tree).

## Ship

The last step. It checks the run again, runs the [fidelity checks](#fidelity-check) and, if none fails, packs the [evidence pack](#evidence-pack).

See [Ship with evidence](../how-to/ship-with-evidence.md).

## Signal

An event that the simulated customers send, such as a support call. A [journey](#journey) starts from a signal.

See [Add a journey](../how-to/add-a-journey.md).

## Simulation

The bundle document that ties a world to a [contract](#contract). It names the world, its personas and their behaviour, and the contract its rows are for.

See [Words this page uses](../explanation/architecture.md#words-this-page-uses).

## Sink

A destination for the rows of a run, named with `--sink`, such as a folder of files, a database, an object store or Kafka.

See [Load a simulation into a database](../how-to/load-a-simulation-into-a-database.md) and [Stream a simulation into Kafka](../how-to/stream-a-simulation-into-kafka.md).

## Synthetic data

Made-up data with the shape of real data. FLUX makes no privacy claim about it.

See [FLUX in plain words](../explanation/in-plain-words.md).

## Tick

One step of a living clone's clock. A tick is one day unless you set another length. Each tick adds one leaf to the record, and may add rows.

See [A living clone, tick by tick](../tutorial/a-living-clone.md).

## Validate

The first step. It checks that a bundle is well formed and writes nothing.

See [the six-step loop](../explanation/the-six-step-loop.md#walking-the-steps-one-at-a-time).

## Verify

The step that re-checks an applied run without running it again: its files, its recorded baseline, its row counts and its declared checks.

See [the six-step loop](../explanation/the-six-step-loop.md#why-verify-has-five-legs).

## What Was Not Proven

The last section of every evidence report, written from a fixed template. It lists what the run does not claim.

See [The evidence pack, and what it does not claim](../explanation/the-evidence-pack.md#what-the-pack-does-not-claim).
