---
title: "How to cite"
description: "How to cite the FLUX Simulation Engine: the exact release you used, from CITATION.cff, as BibTeX, and the plan for a DOI per release."
---

# How to cite

Cite the release you ran, not the project in general. Two runs of the same bundle and seed give the same bytes
only on the same engine version, so a reader who wants to repeat your result needs that version. `fluxsim
--version` prints it.

## The citation file

The repository's root holds
[`CITATION.cff`](https://github.com/Agenticstiger/flux-engine/blob/main/CITATION.cff), in the [Citation File
Format](https://citation-file-format.github.io/) 1.2.0. It names the title, the authors, the licence, the
repository, the package on PyPI, and the version and date of the latest release. Each release changes the
version and the date in the same commit as the changelog, and a test fails when the file and
`pyproject.toml` name different versions.

GitHub reads the file and shows a **Cite this repository** link on the repository's page, with the citation as
APA and as BibTeX. For a release other than the latest, read the file at that release's tag, for example
`https://github.com/Agenticstiger/flux-engine/blob/v0.17.1/CITATION.cff`.

## BibTeX

```bibtex
@software{flux_sim_engine,
  author  = {{The FLUX Project authors}},
  title   = {{FLUX Simulation Engine}},
  version = {X.Y.Z},
  date    = {YYYY-MM-DD},
  url     = {https://github.com/Agenticstiger/flux-engine},
  license = {Apache-2.0},
}
```

Put the version you ran in `version`, and the `date-released` of that release's `CITATION.cff` in `date`.
The entry uses the `@software` type of biblatex; with plain BibTeX, use `@misc` and move the version into
`note`. [cffconvert](https://github.com/citation-file-format/cffconvert) converts the file itself to BibTeX
(`cffconvert -f bibtex -i CITATION.cff`); its entry carries no version, so add the one you ran.

To cite a method the engine uses, cite its source too: the [references](./references.md) page has an entry
for each, and [`references.bib`](https://github.com/Agenticstiger/flux-engine/blob/main/docs/research/references.bib)
holds them all as BibTeX.

## A DOI for each release (planned)

The engine has no DOI yet. The plan is to archive each release in [Zenodo](https://zenodo.org/), which gives
two kinds of DOI: one per version, and one concept DOI that stands for every version and always resolves to
the latest.

1. A maintainer of the GitHub organization enables the repository in Zenodo's GitHub integration. This is a
   one-time step, and only an owner of the organization can take it.
2. From then on, each GitHub release, which the release workflow already publishes, is archived by Zenodo
   and given a version DOI. Zenodo reads `CITATION.cff` for the record's metadata; the repository keeps no
   `.zenodo.json`, which would replace the file for Zenodo.
3. Once the first DOI exists, `CITATION.cff` gains the concept DOI as `doi`, this page gives both, and a
   citation names the version DOI of the release it ran.

Until then, cite the version and the repository as above.

## A paper (a later option)

A paper in the [Journal of Open Source Software](https://joss.theoj.org/) would give the engine a citable
article, as Mesa has done ([ter Hoeven and others 2025](./references.md#terhoeven2025)). JOSS asks that the
software be open source under an approved licence, have an obvious research application, and have been
public for more than six months with active development, and that the paper state the need for the software
and its place among the alternatives. The repository's history starts on 23 November 2026, so the
earliest submission would follow late May 2027. The [prior art](./prior-art.md) page already answers the
question JOSS asks of the alternatives: why build rather than contribute. If a paper is published,
`CITATION.cff` gains a `preferred-citation` that points to it, as Mesa's does.
