---
title: "Research"
description: "What the engine builds on and where it departs from it, how it compares with other tools, how its measurements can be repeated, and how to cite it."
---

# Research

The engine is engineering, not a research result of its own. Nearly every decision in it rests on published
work: papers, standards and other tools. This section gathers that work in one place. It says where the engine
follows the work and where it departs from it, how the engine's own measurements can be repeated, and how to
cite the engine.

| Page | What it holds |
|---|---|
| [Foundations](./foundations.md) | The ideas the engine builds on, topic by topic, and where it departs from them. |
| [Prior art and comparison](./prior-art.md) | The nearest other tools, what the engine took from each, and what it did not. |
| [Benchmarks and reproducibility](./benchmarks.md) | Measured results, each with the command, the code and the digests to repeat it. |
| [How to cite](./cite.md) | `CITATION.cff`, BibTeX for a release, and the plan for a DOI per release. |
| [References](./references.md) | Every source, one entry each, with the decision records that cite it. Generated. |
| [Sources by decision record](./by-decision.md) | The same sources, read from each decision record's side. Generated. |

The [decision records](../adr/README.md) say why each choice was made, and the [accuracy
record](../accuracy/REPORT.md) says how close the rows come to what a profile publishes. This section links
to both rather than repeating them.

## How the sources are kept true

Every source is one entry in
[`docs/research/references.bib`](https://github.com/Agenticstiger/flux-engine/blob/main/docs/research/references.bib),
a plain BibTeX file that any BibTeX tool reads. The two generated pages are made from it, and nothing about a
source is written anywhere else.

- **Read from the source, never typed from memory.** An entry is started from the source's own record:
  `python scripts/research_refs.py --suggest doi:10.1145/2063384.2063405` (or `arxiv:2004.00010`) prints an
  entry made from what Crossref or arXiv holds. A page, a standard or a package is read on the day the entry
  gives as `urldate`.
- **Held offline on every change.** `python scripts/research_refs.py --check`, and `make docs-check`
  with it, refuse a file that is not in the subset the generator reads: a key that is not lower case or not
  unique, entries out of key order, an unknown field, a missing required field, a malformed DOI or arXiv
  identifier, a decision record or page that does not exist, or an entry nothing cites. `make docs-check` also
  fails when the two generated pages differ from the file.
- **Compared with the source again.** `python scripts/research_refs.py --online` reads every DOI from
  Crossref (or DataCite) and every arXiv identifier from arXiv, and compares the title, the first author and
  the year with the entry. An identifier that points at another paper is found this way. A source that cannot
  be reached is reported apart from a mismatch.

The two fields `adr` and `doc` are this project's own; BibTeX tools ignore them. `adr` names the decision
records that cite a source and what each does with it (`0010 adapts; 0035 compares`), and `doc` names other
pages that cite it. A relation is one of five words:

- **adopts**: uses the method as published;
- **adapts**: takes the pattern and changes it;
- **diverges**: looked at it and chose differently, or does not depend on it;
- **compares**: set beside the engine for comparison;
- **context**: cited for a definition or a fact.

## Adding a source

1. Start the entry from the source's record with `--suggest`, or, for a page, a standard or a package, from
   the page itself. Give it a key made of the first author's surname (or the project's name) and the year,
   in lower case, such as `salmon2011`.
2. Add `adr` and `doc` for whatever cites it, and put the entry in key order.
3. Link to it from the page that cites it, as `[Salmon and others 2011](../research/references.md#salmon2011)`.
4. Run `make docs-gen`, then `python scripts/research_refs.py --check` and `--online`.
