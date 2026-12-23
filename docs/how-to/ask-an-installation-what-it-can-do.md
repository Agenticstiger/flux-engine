---
title: "Ask an installation what it can do"
description: "Read which engine and specification versions are installed, which optional features are on, and which commands exist, from a terminal or from a script."
---

# Ask an installation what it can do

Use this page when a script, a tool or an agent skill needs to know what the engine on this machine can do before it calls the engine. `fluxsim describe --self` answers from the installation itself. It reads no bundle and writes nothing, and it needs the `--self` flag: the command refuses to run without it.

## Read it in a terminal

```console
$ fluxsim describe --self
component: FLUX Simulation Engine
version: ...
pythonVersion: ...
specSource: flux_spec
specVersion: ...
capabilities: ...
...
```

Each line answers one question:

- `version` is the version of the engine, and `pythonVersion` is the Python it runs on.
- `specSource` and `specVersion` name the package that holds the FLUX specification, `flux_spec`, and its installed version.
- `capabilities` lists what is on.
- `not available` appears when some capability is off, and lists those.
- `commands` lists the top-level commands. Add `--json` to get the whole tree, with the options of every command.

## What a capability means

The engine's own capabilities are always on, because their code comes in the same package. A few more depend on a separate package, and are on only when it is there:

- `agentic` needs the separate `flux-engine-agentic` package, installed and checked by the engine. That package is not published and does not provide the mode yet, so this one is off even where it is installed.
- `calibrate_abc` needs `pyabc` to be installed.
- `lineage_transport` needs `openlineage` to be installed.

A capability that is off shows under `not available`. Check it before you rely on the feature it names.

## Read it from a script

With `--json`, the answer is the usual envelope, and the description is in `artifacts`. Its keys use underscores, as in `spec_source`:

```console
$ fluxsim describe --self --json | python3 -c "import json, sys; d = json.load(sys.stdin)['artifacts']; print(d['spec_source'], d['capabilities']['gate'])"
flux_spec True
```

`capabilities` maps each name to true or false. The `commands` tree holds, for every command, its `options` and its `subcommands`, so a tool can show the commands and flags without keeping a list of its own, which would go stale:

```console
$ fluxsim describe --self --json | python3 -c "import json, sys; d = json.load(sys.stdin)['artifacts']; print('decide' in d['commands']['subcommands']['gate']['subcommands'])"
True
```

The same document holds three more things for a program:

- `result_format` gives the `formatVersion` that every `--json` result carries, and the identifier of the schema of each stage's result.
- `progress_events` gives the version of the events that `--events` writes, and the identifier of their schema.
- `sample` gives the limits that `fluxsim sample` works within, so a tool can read them and not hard-code them.

## Read next

- [The `--json` result document](../spec/RESULT-SPEC.md): what `result_format` points to.
- [Progress events](../reference/events.md): the events that `progress_events` describes.
- [Sample a contract](./sample-a-contract.md): what the limits under `sample` bound.
