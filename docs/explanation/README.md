---
title: "Explanation"
description: "Background in plain words, on the architecture and its patterns, the six-step loop, determinism and the seed tree, how columns go together, time and clones, the FLUID seam, the evidence pack, privacy grades, running offline, and where FLUX fits among other tools."
---

# Explanation

These pages answer "why is it like this?". They connect ideas rather than give steps; for
steps, see the [how-to guides](../how-to/README.md). If a word is new, the
[glossary](../reference/glossary.md) defines it.

- [FLUX in plain words](./in-plain-words.md): what FLUX makes, what you get from a run and what it does not claim, with no code. Start here if you do not write code.
- [Architecture and patterns](./architecture.md): how the parts fit together, the rules between them, the life of a run, and the design patterns behind it. Start here for the whole picture.
- [The six-step loop](./the-six-step-loop.md): what validate, plan, apply, run, verify and ship each do, and why they are separate.
- [Determinism and the seed tree](./determinism-and-the-seed-tree.md): why the same bundle and seed give the same bytes, and what can still differ.
- [How dependence is drawn, and where it stops](./how-dependence-is-drawn.md): how FLUX makes columns and tables go together, through cliques, rank correlations, given columns and counted children, and which patterns it does not reproduce.
- [Time: lifetimes, versions, rates and clones](./time-in-a-run.md): how dates stay in order, how an entity changes over time, busy and quiet seasons, a world that carries on past its history, and what none of it does.
- [The FLUID seam](./the-seam.md): why a simulation refers to a contract and never restates it.
- [The evidence pack, and what it does not claim](./the-evidence-pack.md): what `ship` writes, what a recipient can check, and what it leaves unsaid.
- [What a profile publishes, and what a run can claim](./what-a-profile-publishes.md): where the numbers come from, whether anyone's record was used, what each privacy grade means, and what a run does not claim.
- [Runs offline: your data and your model stay yours](./offline.md): where the network can be touched, how to keep it off, how object store targets treat instance metadata, and how CI checks it.
- [Where FLUX fits](./compared.md): what FLUX is good at, where it is not, how it compares with other synthetic data tools, and the roadmap.
