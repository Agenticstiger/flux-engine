# Local models, the model lock and the offline kit: normative specification (format 1-0-0)

A model-assisted clone ([ADR 0044](../adr/0044-a-model-proposes-to-a-clone-the-engine-decides.md)) asks a
language model to propose bounded entries. This page fixes what the engine needs to know about that model and
how a person carries it to a machine with no network: the servers it talks to, the model lock that pins the
model's files, the CycloneDX entry that records the model beside a run's evidence, and the offline kit, one medium
holding the engine's wheels, a model server and the model files.

All of it is planned for the `flux-engine-agentic` distribution, beside the core, which no release carries yet.
The model-assisted mode will be off by default: a deterministic run, a clone in the deterministic mode and every
other command read none of this, need no model, and import nothing from that distribution. The core `fluxsim` names
the commands this page describes (`fluxsim models`, `fluxsim offline-kit`) and, only when one of them runs, loads
`flux_engine_agentic`, the name
`fidelity: agentic` already checks, as ADR 0032 section 3 loads a plugin: the `flux-engine-agentic` distribution must
be installed, and the module's file must lie under the environment's `purelib` or `platlib` and be listed in that
distribution's `RECORD`, so a directory of that name on the current directory or on `PYTHONPATH` is refused, never
imported. Without the distribution the command is refused with the step that installs it, and `fluxsim --help`
imports nothing from it. This page fixes the formats and the rules ahead of the commands it names; `fluxsim
models` (with `lock`, `check`, `claim` and `bom`) and `fluxsim offline-kit` (with `build` and `verify`) are built so far, all still planned and in no release.

Normative files beside this page:

- [`model-lock-1-0.schema.json`](model-lock-1-0.schema.json): the JSON Schema of a model lock, whose `$id` is
  `https://agenticstiger.github.io/flux/engine/spec/model-lock/1-0-0/FluxModelLock.json`, and
  [an example](model-lock-1-0-example.json).
- [`offline-kit-1-0.schema.json`](offline-kit-1-0.schema.json): the JSON Schema of an offline kit's manifest,
  whose `$id` is `https://agenticstiger.github.io/flux/engine/spec/offline-kit/1-0-0/FluxOfflineKit.json`, and
  [an example](offline-kit-1-0-example.json).
- [`model-training-claim-1-0.schema.json`](model-training-claim-1-0.schema.json): the JSON Schema of the owner's
  training claim (section 7), whose `$id` is
  `https://agenticstiger.github.io/flux/engine/spec/model-training-claim/1-0-0/FluxModelTrainingClaim.json`, and
  [an example](model-training-claim-1-0-example.json).

The examples' digests are computed by the rules below over placeholder bytes; they name no real file.

## 1. What never happens

- **Nothing is downloaded on its own.** No command fetches a model or a model server. Where a model is missing,
  the engine prints the steps that would get it and stops; the person runs them. The one command that uses a
  network beyond loopback is `fluxsim offline-kit build` (section 6.2), which the person runs on a connected machine
  to download the wheels they list, pinned by hashes they supply.
- **Nothing else leaves the machine.** Apart from that build, the engine speaks only to a model server on a loopback
  address (section 2). It sends no usage report, no crash report and no update check, and no setting turns one on.
- **No model is trusted for what it says about itself.** The lock pins the bytes of the files; what a server
  reports about the model it serves is recorded as the server's claim (ADR 0044 section 7).

## 2. Model servers

### 2.1 What is supported

Any server that offers the OpenAI-compatible routes `GET /v1/models` and `POST /v1/chat/completions` on a loopback
address. The engine ships no server and depends on none; these are the ones its documentation covers:

| Server | Licence | Listens by default on | Offline use |
|---|---|---|---|
| llama.cpp's `llama-server` | MIT | `127.0.0.1:9931` in its current documentation; `8080` in older releases | `--offline` forces the local cache and prevents network access; `--api-key-file` sets the key |
| Ollama | MIT | `127.0.0.1:11434` | `OLLAMA_NO_CLOUD=1` turns its cloud features off; a local GGUF file is imported with a Modelfile, with no pull |
| LM Studio's server | its own terms | port `1234` in its documentation | detected only, never recommended or carried on a kit |
| vLLM's OpenAI-compatible server | Apache-2.0 | its documentation sets the port at start | for a GPU server |

A server's default port is the server's own and changes between its releases, so the engine fixes none. The probe
list is configuration (section 2.3), and a clone's endpoint always names its port.

### 2.2 The loopback rule

An endpoint is `http://`, a literal loopback address, `127.0.0.1` or `[::1]`, and a port. A host name, `localhost`
included, is refused, so name resolution cannot move it; so are userinfo, a zone id, an IPv4-mapped form such as
`[::ffff:127.0.0.1]`, any other address, and `https://`, which on loopback protects nothing the loopback trust
assumption of ADR 0044 section 7 does not already name. There is no setting that allows another address: hosted
endpoints are a later amendment, with an allowlist and a pinned certificate.

The client sends no proxy (environment proxy settings are ignored), follows no redirect, reads at most 16 MiB of a
response and gives the whole exchange one deadline.

### 2.3 The probe

`fluxsim models` lists the models the servers on this machine offer. It sends `GET /v1/models` to each port of its
probe list on `127.0.0.1`, one request per port with a deadline of 2 seconds, and nothing else. The probe is not a
clone's client: it sends no API key, no body and no header but `Host` and `Accept`, follows no
redirect, uses no proxy and reads at most 1 MiB, so a process that happens to hold one of those ports learns nothing
but that it was asked; no request reaches a route that loads, pulls or deletes a model. The probe list defaults to
`11434, 1234, 9931, 8080, 8000` and is set by `--port` (repeatable) or `FLUX_MODEL_PROBE_PORTS` (comma-separated
port numbers; anything else is refused).

It prints two lists and never joins them. First, what each server reported: the port, each model id and, where the
server gives them, the size and the parameter count, all marked as the server's claim. Second, when a model lock is
given (section 3), each locked model with its licence, its terms and its training data disclosure, a model whose
terms are `custom` labelled so, and whether its files on disk match the lock. A model id that equals a lock entry's
name proves nothing about the weights a server runs, so the probe never prints a server's model as locked, and the
model-assisted mode uses a model only through the lock (section 3.3).

When no server answers, it prints the steps to start one and to make the default model available (section 4), and
exits with status 0: having no model is a normal state.

## 3. The model lock

### 3.1 The file

A model lock is a JSON document, conventionally `flux-model-lock.json`, in a directory below which every file it
names lives: an offline kit's root (section 6) is the usual one, with the model files under `models/`. Each entry of
`models` names one model:

| Member | Holds |
|---|---|
| `name` | The model's name in this lock. `agentPolicy.allowedModels` names a locked model as `local/<name>@<digest>`. |
| `digest` | `sha256:` and the hex sha256 of the canonical form of `files` (section 3.2). |
| `format` | `gguf` (one file) or `safetensors` (weights with their configuration and tokenizer files). |
| `files` | Each file's `path` relative to the lock's directory, the hex `sha256` of its bytes and its `size` in bytes, in code point order of path. |
| `parameters`, `quantization` | As the publisher states them; shown to the person, never checked. |
| `source` | `uri`, where the files were published, and `revision`, the commit or tag they were taken at, or `null` when the publisher gives none. |
| `provider` | Who published the weights. |
| `licence` | `terms`: `open` for one of Apache-2.0, MIT, BSD-2-Clause, BSD-3-Clause and ISC, named by `spdx`; `custom` for any other terms, with the `uri` of their text and, where they have one, their `spdx` identifier. `terms` alone decides how a model is treated. |
| `trainingData` | `disclosure`: `full` when every dataset is published, `partial` when some are named or published, `none` otherwise; an optional `uri`; and `trainedOnRecords`, the owner's declaration, which may only be `false`. |
| `signature` | Optional: a model-signing bundle over the model's files, `bundle` its path under `signatures/` and `method` `key` or `certificate`. |

`runtimes`, optional, names model servers carried with the models, such as a server binary on an offline kit, with
the same `files`, `source` and `licence` members and a `version`.

Names in `models` and in `runtimes` are unique and in code point order, and so are the paths of each `files`. A
path never holds `.` or `..` as a segment and never starts a segment with a dot. A path is named once in the whole
lock, so two models that share a file, a tokenizer say, each carry a copy under their own path, and two paths that
differ only in letter case are refused, since a filesystem that ignores case would read one file for both. A `size`
is written as a plain integer, with no fraction and no exponent.

### 3.2 The digest

A model's digest is computed over `files`, never over a server's report: the array, with each member's keys in
code point order, serialised as RFC 8785 canonical JSON (with the characters a path may hold, this is Python's
`json.dumps(files, sort_keys=True, separators=(",", ":"))`), then hashed with sha256. A model of one file has a
digest that differs from that file's own sha256, so the two are never confused.

### 3.3 What a reader checks

A reader of a lock, before any model it names is used:

1. Validates the lock against its schema, which refuses a `trainedOnRecords` of `true` by name, then checks what a
   schema cannot state (section 3.1): the order of names and paths, which refuses a repeated one, a path named
   twice in the lock or two that differ only in case, and a `size` written with a fraction or an exponent.
2. Recomputes each entry's digest from its `files` and refuses an entry whose stated digest differs.
3. Opens each file below the lock's directory without following a link at any step of its path, refuses a path
   that leaves the directory,
   and refuses a file whose size or sha256 differs from the entry, naming the model and the path.
4. When a clone names `local/<name>@<digest>`, refuses a name the lock does not hold or a digest that is not that
   entry's.
5. Checks a `signature` only when the person asks for it: offline, with the key or certificate the person gives,
   never a transparency log. A bundle that does not verify is refused; a lock without one is reported as unsigned.
   The check is `fluxsim models check --verify-signatures`, with `--signature-key` (a PEM public key) for a `method`
   of `key`, or `--signature-certificate` (the PEM signing certificate, and `--certificate-chain` for the roots to
   trust) for `certificate`; the flag must be the method the lock names. It uses the `model-signing` library, an
   optional extra of `flux-engine-agentic` (`pip install './packages/flux-engine-agentic[model-signing]'`), and never
   its Sigstore keyless method, a transparency log or the network; without the library a request to check a
   signature is refused with that step, never passed. The library is pointed at the model's single file or at the
   deepest directory that holds all its files. A directory that holds a file the lock does not name, or the bundle
   itself, is refused, so that a signature can never cover files the lock does not pin; and a signature whose signed
   statement lists other files than the entry names is refused.
   Only bundles that are file-serialized with sha256 are accepted, and each signed file's sha256 must
   equal the sha256 the lock pins for it, the signed set being equal to the entry's files, so a signature is
   bound to the pinned bytes. The checks of step 3 run first.

A failed check is refused, never reported as a pass, and never fetches anything to repair itself. Hashing the
files is the trust root; a digest a server or a hub reports is a second signal only. The check proves which files
are on disk, not which weights a running server loaded: that rests on the person starting the server from the
locked files, as ADR 0044's threat model states.

## 4. Choosing a model

The engine never picks a model the person has not locked. Among locked models it orders them: terms `open` before
`custom`, then disclosure `full`, `partial`, `none`, then the smaller file size, then the name. A model with
`custom` terms is never the default, and every surface that names it labels its terms.

The documented default is OLMo 2 1B Instruct (`allenai/OLMo-2-0425-1B-Instruct`, Apache-2.0, every training dataset
published), from its publisher's GGUF repository. Its weights' disclosure is what makes a statement that the model
was not trained on the owner's records checkable against a published list; the statement itself stays the owner's
declaration. Alternates with Apache-2.0 weights: Qwen3 1.7B with its thinking mode off, Granite 4.0 Micro, and, where
a model from the EU is asked for, Ministral 3 3B and EuroLLM 9B.

The steps the engine prints for the default are these, which the person runs and the engine never does:

- with llama.cpp: download the GGUF file from the publisher's repository at a revision, then
  `llama-server --offline --host 127.0.0.1 --port <port> -m <file>`;
- with Ollama, which lists no 1B tag of this model: write a Modelfile whose `FROM` names the GGUF file, then
  `ollama create <name> -f Modelfile`;
- then lock the file: `fluxsim models lock <file>`, which hashes it and asks for the source, the revision and the
  licence it cannot know, and check the lock: `fluxsim models check`, which runs the checks of section 3.3 up to the
  named model and prints the models in this order, with their terms labelled.

## 5. The ML-BOM entry

A model-assisted clone records the models and servers it may use as a CycloneDX 1.7 BOM (ECMA-424, Apache-2.0),
`ml-bom.cdx.json`, written once when the clone starts, beside its evidence. Each locked model that
`agentPolicy.allowedModels` names is one component, and each server named in the lock's `runtimes` one more. It is
built from the lock and the bundle alone, so it does not depend on which calls were made, which flags a command was
given, or whether a server answered; a replay calls no model and reads the BOM the clone recorded, never writing
another.

A person writes the same BOM by hand with `fluxsim models bom --lock PATH --model local/<name>@<digest> --out PATH`
(`--model` repeatable, `--replace` to overwrite a file). It checks the lock as `models check` does (section 3.3,
steps 1 to 4), builds the BOM from the lock and the models named, and writes it atomically; the same lock and models
give the same bytes in any order of `--model`. The clone's own write, when a model-assisted clone starts, is planned
and in no release.

| CycloneDX | From the lock |
|---|---|
| `type` | `machine-learning-model` for a model, `application` for a server |
| `bom-ref` | `model:<name>@<digest>` or `runtime:<name>@<version>` |
| `name`, `version` | `name`; the source's `revision`, or the server's `version` (omitted when the revision is `null`) |
| `supplier.name` | `provider` (models only) |
| `hashes` | one `SHA-256` entry per file, in file order, holding its sha256 |
| `licenses` | `{"license": {"id": spdx}}` when `spdx` is given, with `url` added for custom terms; otherwise `{"license": {"name": name, "url": uri}}` |
| `externalReferences` | `distribution` with `source.uri`; for a model, `model-card` with `trainingData.uri` when it is given |
| `modelCard.properties` | `flux:digest` (the lock's digest), `flux:trainingDataDisclosure`, `flux:trainedOnRecords` (`false`, the owner's declaration), `flux:format`, and `flux:signed` (`true` when the lock names a signature bundle; whether one was verified is the
report of the command that checked it, never the BOM's) |

The BOM holds no prompt, no answer, no token count, no record and no model id a server reported (that is the
server's claim, which `EVIDENCE.md` states, ADR 0044 section 7). Components are in code point order of `bom-ref`,
and the BOM is written as RFC 8785 canonical JSON with no timestamp. Its `serialNumber` is `urn:uuid:` and a
version 8 UUID (RFC 9562) whose 122 free bits are the first bits of the sha256 of the canonical BOM without its
`serialNumber`, so the same lock and bundle write the same bytes.

## 6. The offline kit

### 6.1 Layout

An offline kit is one directory, copied to a medium as it is:

```text
KIT.json                      the manifest (offline-kit-1-0.schema.json)
verify_kit.py                 a checker that needs only Python's standard library
flux-model-lock.json          the model lock (section 3), when the kit carries a model
wheelhouse/requirements.txt   every wheel pinned with == and its --hash=sha256:
wheelhouse/*.whl              the engine, flux-engine-agentic and their dependencies, for one Python and platform
models/...                    the files the lock's models name
runtime/...                   the files the lock's runtimes name
signatures/...                model-signing bundles the lock names
```

`KIT.json` lists every other file of the kit with its role, size and sha256, in code point order of path, the
releases of the engine and of `flux-engine-agentic`, and the Python platform the wheelhouse is for. A kit holds no
file it does not list, no symbolic link or junction, and no path outside these places.

### 6.2 Building it

`fluxsim offline-kit build` runs on a machine with a network and packs only what the person names: the model files
and server files by path, each checked against the lock, and a wheelhouse made by `pip download --require-hashes`
for the Python version and platform named, from a requirements file the person supplies with `==` and a
`--hash=sha256:` on every line (for example one exported from a lock file with its hashes, or written by a tool that
records them). A requirements file with a line that has no hash is refused: the builder never takes its hashes from
what it has just downloaded, which would prove nothing. The engine and `flux-engine-agentic` must both be in it.
It downloads no model and no server, and it writes no file the manifest does not list.

The command is `fluxsim offline-kit build OUT --requirements FILE --python-version X.Y --platform TAG [--lock PATH]
[--find-links DIR]`. `OUT` must not exist, and a build that fails leaves no directory behind. With `--lock`, the files
the lock names are copied from the lock's directory through the no-link walk of section 3.3 and each is checked against
the lock as it is copied, and the lock's paths must already lie under `models/`, `runtime/` and `signatures/`. The one
`pip download` runs as a list of arguments with no shell, under a timeout, and sees the environment unchanged, so a
mirror the person configured still works; a `PIP_` variable that could name another index is listed in the output by
name. What protects the kit is not where a wheel came from but that each downloaded wheel is compared with the hash the
person pinned. It then prints the sha256 of `KIT.json` and the commands of section 6.3 with an absolute path.

### 6.3 Checking and installing it

On the target machine, before anything is installed:

1. Compare the sha256 of `KIT.json` with the one the builder printed, received through a channel the person trusts.
   The manifest is the root of everything after it.
2. Compare the sha256 of `verify_kit.py` with its entry in `KIT.json` (for example with `shasum -a 256` or
   `sha256sum`), and only then run it from outside the kit with an isolated interpreter,
   `python3 -I <kit>/verify_kit.py <kit>`, so no file in the kit can stand in for a module of the standard library. It first
   checks `KIT.json` itself as a schema cannot: every path against the manifest's path rule and its role's place,
   the order of paths, which refuses a repeated one, two paths that differ only in letter case, and any path that
   would resolve outside the kit; only then does it open a file. It then checks, with the standard library alone,
   that every listed file is a regular file reached through no symbolic link or junction and present with its size and sha256, that the
   kit holds no unlisted file and no symbolic link or junction, that every wheel is named in `requirements.txt` with its hash, and that
   every file the lock names is listed with the same sha256. It prints each failure by path and exits non-zero on
   any.
3. `python3 -I -m pip install --no-index --find-links <kit>/wheelhouse --require-hashes -r <kit>/wheelhouse/requirements.txt`,
   with `<kit>` an absolute path and run from outside the kit, installs from the
   kit alone; the isolated interpreter keeps the current directory off `sys.path`, as in step 2.
4. `fluxsim offline-kit verify <kit>` repeats the checks with the installed engine, validates `KIT.json` against its
   schema, and checks the lock as section 3.3 does. It exits 0 on a pass and 1 on any failure.

Publishing a ready-made kit that carries a third-party server or model file is outside this specification; the
builder makes one for the person who needs it, under the licences of what they pack.

## 7. The owner's training claim

An entry's `trainingData.trainedOnRecords` is `false` in every lock the engine reads. The owner's training claim is
the same declaration made separately, and signed, so that it can be carried and shown beside a profile and its
privacy statement without the lock. It is the owner's declaration, and the engine cannot check it: a signature shows
who made the claim, not that it is true. The claim can be checked only against the published training data list of
each model, which is what the entry's `trainingData` disclosure (section 4) says is available, and a model whose
disclosure is `none` leaves it uncheckable.

### 7.1 The statement

An in-toto Statement v1 ([`model-training-claim-1-0.schema.json`](model-training-claim-1-0.schema.json), whose `$id` is
`https://agenticstiger.github.io/flux/engine/spec/model-training-claim/1-0-0/FluxModelTrainingClaim.json`, and
[an example](model-training-claim-1-0-example.json)):

| Member | Holds |
|---|---|
| `_type` | `https://in-toto.io/Statement/v1`. |
| `subject` | One entry for each model the claim covers: `name` is `local/` and the model's name in the lock, and `digest` is `{"sha256": <the hex of the model's digest in the lock>}`. Entries are in code point order of `name`, and a name is used once. |
| `predicateType` | `https://agenticstiger.github.io/flux/engine/spec/model-training-claim/1-0-0`. |
| `predicate.trainedOnRecords` | The declaration, which may only be `false`. A claim that says `true` is refused. |
| `predicate.owner` | Who makes the declaration, as free text of at most 500 characters. |
| `predicate.records` | What records it is about, as free text of at most 500 characters. |
| `predicate.statedAt` | When it was made: RFC 3339, in UTC, to the second, as `2026-12-03T09:00:00Z`. |

The statement holds no record, no value of the data and no count that depends on the records.

### 7.2 The envelope

The statement is carried in a DSSE envelope: `payloadType` is `application/vnd.in-toto+json`, `payload` is the base64
of the statement's bytes (RFC 8785 canonical JSON), and `signatures` holds at least one `{ keyid, sig }`, `sig` the
base64 of an ed25519 signature over the DSSE pre-authentication encoding of the payload type and the payload bytes:

```text
PAE(type, body) = "DSSEv1" SP LEN(type) SP type SP LEN(body) SP body
```

where `SP` is a space and `LEN` is the length in bytes written in ASCII decimal, with no sign and no leading zeros. For
the type `http://example.com/HelloWorld` and the body `hello world` it is `DSSEv1 29 http://example.com/HelloWorld 11
hello world`. The `keyid` is the label the signer gives its key; it is not covered by the signature and is never a
reason to trust one.

### 7.3 Checking a claim

A reader checks a claim offline, against raw ed25519 public keys the person gives, and refuses it, naming what
failed, when any of these holds:

1. The envelope is over its size cap, cannot be read without following a link, repeats a key, holds `NaN`, `Infinity`
   or a number written with a fraction or an exponent, or does not have exactly the members above.
2. Its `payloadType` is not the one of section 7.2.
3. No signature verifies, over the pre-authentication encoding, under any trusted key. A key the claim carries about
   itself is never one.
4. Its statement's `_type` or `predicateType` is not the one of section 7.1, it does not validate against the schema,
   or its `trainedOnRecords` is not `false`.
5. Its subjects are not in code point order of name or repeat a name.
6. A subject is not a model of the lock the reader holds, with that digest.

A claim that passes is reported with the owner, the records, the time and the key id the verifying signature gives,
beside the models it covers, and with the statement that it is the owner's declaration. `fluxsim models claim` writes
one for models of a lock that passed section 3.3 steps 1 to 4, and `fluxsim models check --claim PATH --claim-key
PATH` checks one.
