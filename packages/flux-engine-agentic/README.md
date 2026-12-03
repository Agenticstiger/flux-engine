# flux-engine-agentic

Groundwork for a planned model-assisted part of the FLUX Simulation Engine (`flux-sim-engine`), as a distribution of its own. It holds what the engine would need in order to work with a language model that a person runs on their own machine.

The model-assisted mode is planned and ships in no release, and this distribution is not published. A deterministic run, a clone in the deterministic mode and every other `fluxsim` command read none of this package, need no model and import nothing from it. The core loads it only when a command that needs it runs, and only after checking that it is installed in the environment: a directory of the same name on the current directory or on `PYTHONPATH` is refused and never imported. Without the distribution such a command is refused with the step that installs it, and `fluxsim --help` imports nothing from it.

## What it holds so far

- `fluxsim models`, a planned command that `fluxsim --help` does not list: asks each port of a probe list on `127.0.0.1` for `GET /v1/models` and prints what each server reported, labelled as the server's own claim and unchecked. With `--endpoint URL` it asks one endpoint instead. When no server answers, it prints the steps that would start one and exits 0.
- `fluxsim models lock FILE...`, a planned command, in no release: hashes model files below a lock's directory, through no link, and adds an entry for them to a model lock (`flux-model-lock.json` by default), with the source, revision, licence and training data disclosure you state and your declaration, which the engine cannot check, that the model was not trained or tuned on the records. It prints the entry's name and digest.
- `fluxsim models check`, a planned command, in no release: reads a model lock and checks it as `docs/spec/MODEL-LOCK-SPEC.md` section 3.3 gives, up to resolving `local/<name>@<digest>` (`--model`): the lock's own rules, each model's digest, and the size and sha256 of every file. It prints the models in the order of section 4 with their terms (custom terms are labelled and never the default), their training data disclosure, their digest, and whether they name a signature, which is reported and not checked. Exit 0 when every check passes, 1 on a refusal; `--json` prints a document.
- `fluxsim models check --verify-signatures`, also planned and in no release: with `--signature-key` (a PEM public key) or `--signature-certificate` (and `--certificate-chain` for the roots to trust), checks each model's model-signing bundle under `signatures/` offline, never with a transparency log or the network. It needs the optional library: `pip install './packages/flux-engine-agentic[model-signing]'`; without it the request is refused, never passed. A model directory that holds a file the lock does not name, or the bundle itself, is refused.
- `fluxsim models bom`, planned and in no release: checks a model lock as `models check` does, then writes the CycloneDX 1.7 ML-BOM of the models you name with `--model local/<name>@<digest>` (repeatable) and of the servers the lock names, to `--out` as RFC 8785 canonical JSON with no timestamp (`docs/spec/MODEL-LOCK-SPEC.md` section 5). The same lock and models give the same bytes, in any order of `--model`. An existing file is refused unless `--replace` is given. It prints the path, the serial number and the component count.
- `fluxsim models claim`, planned and in no release: writes the owner's training claim, a statement in a signed envelope (`docs/spec/MODEL-LOCK-SPEC.md` section 7) that the named models were not trained or tuned on the records. `fluxsim models check --claim PATH --claim-key PATH` verifies it offline against trusted ed25519 public keys. It is the owner's declaration: a signature shows who made it, not that it is true.
- `fluxsim offline-kit build OUT`, planned and in no release: builds an offline kit (`docs/spec/MODEL-LOCK-SPEC.md` section 6), a directory that carries the engine, this distribution and their dependencies as wheels for one Python version and platform, made by one `pip download --require-hashes` from a requirements file you give with `==` and `--hash=sha256:` on every line, and, with `--lock`, the model, server and signature files the lock names, each checked against the lock as it is copied. `OUT` must not exist, and a failed build leaves nothing. `KIT.json` is written last, and the command prints its sha256 and the commands to run on the machine the kit goes to. It downloads no model and no server. `fluxsim offline-kit verify KIT` checks a kit with the installed engine; the kit also carries `verify_kit.py`, which needs only Python's standard library. Its tests build a kit from a directory of wheels they write, and open no connection.
- `flux_engine_agentic.lock`, the reader and writer of a model lock the two commands use, and `flux_engine_agentic.lock_cli`, the commands themselves.
- `flux_engine_agentic.endpoint`: the loopback rule. An endpoint is `http://`, a literal `127.0.0.1` or `[::1]`, and a port. A host name (`localhost` included), user information, a zone id, an IPv4-mapped address, any other address and `https://` are refused.
- `flux_engine_agentic.probe`: the probe, and the probe list (`11434`, `1234`, `9931`, `8080`, `8000`, or `--port`, or the environment variable `FLUX_MODEL_PROBE_PORTS`).

## What it never does

- It contacts a loopback address and no other. The probe sends one `GET` to each port, with a `Host` and an `Accept` header and nothing else: no API key, no body. It uses no proxy, follows no redirect and reads at most 1 MiB, under one deadline of 2 seconds per port.
- It downloads nothing: no model and no model server. Where a model is missing, it prints the steps and stops, and the person runs them.
- It reports nothing anywhere: no usage report, no crash report and no update check, and no setting turns one on.

It imports the Python standard library, the engine and flux-stats (which the engine depends on), and nothing else. Its tests read the source of every module and fail on any other import, and record every connection the command opens.

## Install

This package is not published yet, so `pip install flux-engine-agentic` does not get it. Install it from a checkout of the repository, into the environment that runs `fluxsim`:

```text
pip install ./packages/flux-engine-agentic
```

It needs Python 3.11 or newer and a `flux-sim-engine` of the same release line. Install it as a regular, not editable, install: the engine refuses an editable one.

Installing it does not turn on `fidelity: agentic`. A bundle that declares it is still refused (`FLX-4101`) until this package declares the mode it runs, which it does not yet; a directory named `flux_engine_agentic` on the path is never enough.
