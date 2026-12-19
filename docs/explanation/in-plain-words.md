---
title: "FLUX in plain words"
description: "What FLUX makes, where its numbers come from, what you get from a run, what it does not claim, and who does what, explained without code."
---

# FLUX in plain words

This page is for anyone who wants to know what FLUX is without running a command. It has no code to run, and it explains the terms it uses. The [glossary](../reference/glossary.md) lists every term in one place.

## What it makes

FLUX makes **synthetic data**: tables of made-up customers, accounts, orders and events. They look like the tables of a real business, but FLUX makes them from what a bundle declares, not by copying records.

You say what you want in a **bundle**, a folder of plain text files. A bundle says how many customers there are, what kinds of customer, how they behave over time, and which numbers each column should follow. It also names a **data contract**: the agreed shape of the tables, with their columns, types and keys. The contract is written in a standard called FLUID, and FLUX writes rows that follow it.

The program that does the work is `fluxsim`, the **engine**. It reads a bundle and writes the rows.

```mermaid
flowchart LR
  numbers["Numbers a person declares,<br/>or a data owner's summary"]
  bundle["Bundle<br/>plain text files"]
  engine["fluxsim"]
  rows[("Synthetic rows")]
  pack["Evidence pack"]
  numbers --> bundle --> engine
  engine --> rows
  engine --> pack
```

*A bundle goes in. Rows come out, and so can an evidence pack that says what was checked.*

## Where the numbers come from

A person can write the numbers in a bundle by hand. Or the **data owner**, the team that holds the real data, can run a tool called the **profiler** next to the data and publish a **profile**: a small file of summary numbers, such as how many rows a table has and how common each value is. A profile holds counts and shares, not a person's record. The one exception is a small public reference table, such as a product catalogue, which a profile may publish whole. A bundle can also keep a register that says what each number rests on.

The engine takes in summary numbers and non-personal reference data, never a person's record, and it never fits a model to records (the project's written decision is [record 0003](../adr/0003-sdv-bsl-and-aggregate-only-rule.md)). Two things can still bring records into the picture:

- A **fidelity check** compares statistics of the rows with the same statistics from a profile, or from a slice of data that you supply. A run that fails a check is not packed.
- A **generator plugin** is an add-on that supplies the values of some columns, for example a model that was trained on records elsewhere. The report of an evidence pack says when a run uses one.

## What you get from a run

- **Rows**: the synthetic tables, as files.
- **The same rows every time.** The same bundle and the same **seed** give the same rows on every system the project tests. A seed is a number that fixes every random choice. A few files, such as the time a report was written, may differ, and a run that uses a generator plugin repeats only as far as the plugin says it does ([what legitimately differs](./determinism-and-the-seed-tree.md#what-legitimately-differs-between-runs)).
- **An evidence pack**, if you ask for one: an archive that holds the bundle, the rows, a record of the run and a report. Anyone can check offline that its files match the list of fingerprints packed with them.

FLUX needs no internet to make rows or a pack, has no telemetry, so it sends no usage data back to anyone, and has no AI model inside it. It touches a network only when you name a destination yourself, such as a database or a message stream ([runs offline](./offline.md) lists every place).

## What it does not claim

The report in every evidence pack ends with a section called **What Was Not Proven**. In plain words:

- **It does not say the made-up customers behave like real ones.** The engine runs the scenario you described, exactly and repeatably. Whether the description matches the world is a separate question, and the report says it makes no such claim.
- **The numbers are the author's.** Each number in a bundle was declared by whoever wrote it, or taken from a profile. The engine itself does not measure the world.
- **It makes no privacy claim.** The report gives each run a **privacy grade**: a label for what its numbers rest on, such as numbers typed by hand, or a profile that passed the profiler's checks. A grade is a label, not a guarantee ([the evidence pack](./the-evidence-pack.md#which-privacy-pattern-the-run-rests-on)).
- **It reproduces only the patterns it is given.** FLUX reproduces the dependence between columns that a profile publishes or a bundle declares. A pattern that nothing publishes or declares is not reproduced ([where FLUX fits](./compared.md)).

## Who does what

| Who | What they do |
|---|---|
| The **data owner** | Holds the real data. Runs the profiler, the tool that writes a profile, next to it, and publishes only the profile. |
| Whoever writes the bundle | Writes it by hand, or drafts it from a profile. |
| Whoever runs it | Runs `fluxsim`, checks the result, and packs the evidence. |
| Whoever receives the pack | Checks it offline, and reads what it does and does not claim. |

One person can do all four jobs.

## Read next

- [First evidence pack in five minutes](../tutorial/first-evidence-pack.md): do it once, with a small project.
- [The evidence pack, and what it does not claim](./the-evidence-pack.md): what a reviewer can check, and what the pack leaves unsaid.
- [Where FLUX fits](./compared.md): what it is good at, where it is not, and how it compares with other tools.
- [Architecture and patterns](./architecture.md): how the parts fit together, for readers who build with it.
