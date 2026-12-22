---
title: "FLUX Simulation Engine"
description: "Documentation for the FLUX Simulation Engine: run a FLUX bundle deterministically against a FLUID contract, and pack the evidence."
---

# FLUX Simulation Engine

FLUX makes synthetic data: tables of made-up customers that have the shape of a real
business's tables. The FLUX Simulation Engine, run with the command `fluxsim`, does the
work. You describe the world in a **bundle**, a folder of plain text files. The engine makes
the rows from what the bundle declares, and it makes no privacy claim about them. If the run
passes its checks, it can also be packed into an **evidence pack**: an archive whose files
anyone can check offline against its list of fingerprints, with a report that says plainly
what the run does not show.

The same bundle and the same **seed**, a number that fixes every random choice, give the
same bytes on every system the project's CI checks (Linux on Python 3.11 to 3.14, and macOS on
3.11 to 3.13, with determinism checked on 3.12 for each change). Technically, the engine
runs a [FLUX](https://agenticstiger.github.io/flux/) bundle, a declared universe of
synthetic customers, against the [FLUID](https://open-data-protocol.github.io/fluid/)
contract it refers to: the agreed shape of the tables. The [glossary](./reference/glossary.md)
gives a short definition of each main term.

## What do you want to do?

- **Understand what FLUX is, with no code.** Read [FLUX in plain words](./explanation/in-plain-words.md): what it makes, what you get from a run, and what it does not claim.
- **Try it in five minutes.** Follow [First evidence pack in five minutes](./tutorial/first-evidence-pack.md): make a small project, run it, and pack the evidence. It needs [uv](https://docs.astral.sh/uv/) and nothing else.
- **See a world carry on, day by day.** Follow [A living clone, tick by tick](./tutorial/a-living-clone.md): start a clone of a small lending library, step it forward and check its record. It needs the `fluxsim` command and an empty directory.
- **Check what a run can and cannot claim.** Read [The evidence pack, and what it does not claim](./explanation/the-evidence-pack.md): what a reviewer can check offline, and what the pack leaves unsaid. [What a profile publishes, and what a run can claim](./explanation/what-a-profile-publishes.md) says what a privacy grade means.
- **Build or change a bundle.** Open the [how-to guides](./how-to/README.md): one guide for each job, from modelling customers to shipping a run. To see how the parts fit first, read [Architecture and patterns](./explanation/architecture.md).
- **Look something up.** Use the [reference](./reference/README.md): the command line, every error code, the Python API, the schemas and the [glossary](./reference/glossary.md).
- **See the sources and the measurements.** Open the [research section](./research/README.md): the published work the engine builds on, benchmark results with the commands to repeat them, and how to cite the engine.

## All the sections

| You want to | Go to | It is |
|---|---|---|
| Learn by doing | [Tutorial](./tutorial/README.md) | Lessons that work the first time. |
| Get a job done | [How-to guides](./how-to/README.md) | Steps for one goal, for a reader who knows the basics. |
| Look something up | [Reference](./reference/README.md) | The command line, every error code, the Python API, the schemas. |
| Understand why | [Explanation](./explanation/README.md) | Background: the architecture, the loop, determinism, how columns go together, time and clones, the seam, the evidence pack, privacy grades, running offline, and where FLUX fits among other tools. |
| Read the rules | [Specifications](./spec/README.md) | What the engine must do, rule by rule: the kernel, the seam, the expression languages, the profile and the scores. |
| See why it was decided | [Decision records](./adr/README.md) | One record per design decision, with what else was considered. |
| Read the sources | [Research](./research/README.md) | The published work the engine builds on, how it compares, measured results with the commands to repeat them, and how to cite it. |

Every command and file on the tutorial, how-to and explanation pages is run by the
project's tests, so what you read is what the engine does. The exceptions are the lines
that install the engine: they install the published package, or `main` from GitHub, so
they cannot test this checkout, and the First run workflow runs the tutorial's first
commands from a built wheel instead.

## Which version these pages describe

The docs site carries the pages of the latest release tag, so what it says matches the
release you install from PyPI. The `docs/` folder in the
[Agenticstiger/flux-engine](https://github.com/Agenticstiger/flux-engine) repository
describes the `main` branch, which can be ahead of the latest release. A feature that `main`
has and the latest release lacks is marked where a page first mentions it, with the release
it came after, for example *(added after 0.6.0)*. A build from `main` reports the version
number of the last release, so `fluxsim --version` does not tell the two apart.

To follow the pages on the site, install the latest release:

```text
pip install flux-sim-engine
```

To try what the repository's `docs/` folder describes, install `main` instead. With uv:

```text
uv tool install git+https://github.com/Agenticstiger/flux-engine
```

uv builds it with the `flux-stats` in the same repository, which `main` names as a member
of its uv workspace. pip does not read that, so with pip, install `flux-stats` from the
same repository first:

```text
pip install "flux-stats @ git+https://github.com/Agenticstiger/flux-engine#subdirectory=packages/flux-stats" "flux-sim-engine @ git+https://github.com/Agenticstiger/flux-engine"
```

## What it is, and what it is not

It is a deterministic runtime: it takes a declared scenario and produces rows, run
records and an evidence pack, and it refuses to ship a bundle whose declared fidelity
checks fail.

It is not a claim that the simulated customers behave like real ones. Every evidence
pack ends with a section that says so, and in this release the engine always reports
`validity: not asserted`.

[Where FLUX fits](./explanation/compared.md) says what FLUX is good at, where it is not, and how it
compares with other synthetic data tools.
