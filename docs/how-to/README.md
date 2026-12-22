---
title: "How-to guides"
description: "Steps for one job each, in six groups: get started, shape the data, start from real statistics, check the result, run a living clone, and ship the rows."
---

# How-to guides

Each guide gets one job done and assumes you have already done the
[tutorial](../tutorial/first-evidence-pack.md). They are independent: each guide starts
from a fresh project, made with `fluxsim init` unless the guide says otherwise. Pick the group that matches your job. If a
word is new, the [glossary](../reference/glossary.md) defines it.

## Get started

- [Model your customers](./model-customers.md): change the population, add a persona and add a segment.
- [Add a journey](./add-a-journey.md): add a signal and a journey, and wire them in through a module.
- [Use the FLUID seam](./use-the-fluid-seam.md): change the contract the rows follow, and keep its pinned digest honest.
- [Sample a contract](./sample-a-contract.md): make rows in the exact shape of a contract, from the contract alone.
- [Ask an installation what it can do](./ask-an-installation-what-it-can-do.md): read the engine and specification versions, which features are on, and the commands, from a terminal or a script.

## Shape the data

- [Draw a column given another](./draw-a-column-given-another.md): draw a column from a histogram that depends on a category, and see the fidelity gate check the link.
- [Draw a column given the bin of another](./draw-a-column-given-the-bin-of-another.md): draw a column that depends on the range of a number column that the row falls in.
- [Draw number columns together](./draw-number-columns-together.md): draw two number or date columns with a stated rank correlation.
- [Fix values and seed rows](./fix-values-and-seed-rows.md): hold some rows to fixed values, and draw the rest of each row around them.
- [Give every parent its children](./give-every-parent-its-children.md): state how many children each parent has, so that no invoice is without a line, and read one invoice with its lines.
- [Publish a catalogue whole](./publish-a-catalogue.md): publish a small table, such as a product list, row for row.
- [Give an entity a history](./give-an-entity-a-history.md): give each entity a chain of dated versions.
- [Project a history](./project-a-history.md): turn a history into a snapshot, a stream of changes or periodic rows.
- [Keep dates inside their parent's lifetime](./keep-dates-inside-their-parents-lifetime.md): keep a child's dates inside its parent's life, and adjust a fact that fails.
- [See which names a rule can use](./see-which-names-a-rule-can-use.md): print the names an expression may read, and fix a condition that the plan refuses.

## Start from real statistics

- [Write a bundle from a profile](./write-a-bundle-from-a-profile.md): turn a contract and a profile of the data into a bundle that runs, with every number labelled by what it rests on.
- [Write a bundle from a private release](./write-a-bundle-from-a-private-release.md): read a profile that was released with added noise, and declare a history yourself.

## Check the result

- [Score a run against a profile, in full or sampled](./score-a-run-against-a-profile.md): pin a data owner's profile and score a run against it, in full or on a sample of blocks.
- [Calibrate from aggregates: declare a scorecard](./calibrate-from-aggregates.md): declare where a number came from and read its scorecard back. This path fits nothing. For fitting, see the next guide.
- [Check consumer queries and calibrate to them](./check-consumer-queries.md): declare the SQL your consumers run, count it on a run, and fit declared numbers to the rates of those queries.
- [Check transition counts and day gaps](./check-transition-counts-and-day-gaps.md): check a table of moves from one state to another, and the days between two date columns.
- [Seal and score a prediction](./seal-and-score-a-prediction.md): record a prediction before its outcome is known, then score it against what was seen.
- [Forecast the next state and score it](./forecast-the-next-state.md): make forecasts before the next profile exists, then score them against it.
- [Decide an AI call against a policy](./decide-an-ai-call-against-a-policy.md): ask the enforcement gate whether one AI call is allowed, and run the specification's test cases for the gate.

## Run a living clone

- [Start a clone from a recorded run and steer it](./start-a-clone-from-a-recorded-run.md): start a clone from a run you already have, open one parameter, and change it with an entry.
- [Run a clone in the background and control it](./run-a-clone-in-the-background.md): keep a clone running, then change its pace, pause it, run it on and stop it.
- [Export a clone and clear away old forks](./export-a-clone-and-clear-away-forks.md): write a clone as a run that `verify` reads, and remove the forks whose expiry has passed.

## Ship the run and move the rows

- [Count an event log](./count-an-event-log.md): write the directly-follows counts of an event log as one document, with a minimum count and no record in it.
- [Ship with evidence](./ship-with-evidence.md): pass the fidelity gate, sign the record, and send the evidence pack on.
- [Load a simulation into a database](./load-a-simulation-into-a-database.md): write the rows to files (Parquet, Arrow, Iceberg or Delta), to an object store, or into SQLite, DuckDB, PostgreSQL, Snowflake or BigQuery.
- [Stream a simulation into Kafka](./stream-a-simulation-into-kafka.md): send each stream to Kafka topics, keyed by entity, with exactly-once delivery.
- [Size a run, split it and time it](./size-and-split-a-run.md): plan a bigger run, make it in shares, and see where the time went.

For why things work the way they do, see [Explanation](../explanation/README.md).
