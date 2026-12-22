---
title: "Reference"
description: "A glossary, the command line, every error code, the Python API and the schemas this version validates against."
---

# Reference

Lookup pages. Most are generated from the code, so they cannot drift from it.

- [Glossary](./glossary.md): short definitions of the words these docs use, each with a link to the page that explains it.
- [Command line](./cli/README.md): every `fluxsim` command, its options, exit codes and environment.
- [Error codes](./errors/README.md): every `FLX-nnnn` code, one page each. `fluxsim explain FLX-nnnn` prints the same text offline.
- [Python API](./python-api.md): `flux_engine.api` and `flux_engine.engine`, name by name.
- [Schemas](./schemas.md): the FLUX and FLUID schemas this version validates against, pinned to a specification version.
- [The plan and the run directory](./plan-and-run-directory.md): what `plan.json` holds, the keys that appear only when a plan needs them, the files of a run directory and the ledger in `init --json`.
- [The boundary counts document](./boundary-counts.md): what `fluxsim boundary count` writes for the owner of an event log, the declaration it reads, the minimum count, and its output and exit codes.
- [The boundary state document](./boundary-state.md): what `fluxsim boundary commit` writes for the owner of the records, what it carries, how a reader refuses it, and the `--json` output, exit codes and error codes of the command.
- [The sample mode](./sample.md): what `fluxsim sample` reads, the value rules, its bounds and refusals, and the result it prints.
- [The MCP tools](./mcp.md): what `fluxsim mcp` serves for living clones, the two-step writes, the bounds on a peek and the rules that keep a client inside one project.
- [Progress events](./events.md): the events a plan, apply, run or replay reports as it works, `--events`, `on_event`, their schema and failure rules.
- [How init reads a profile](./how-init-reads-a-profile.md): the rules `fluxsim init` applies to a contract and a profile, and the register source each gives.
- [Specifications](../spec/README.md): the rules behind the engine, one document each: the kernel, the seam, the expression languages, the profile and its request, the parameter register and the scores.
