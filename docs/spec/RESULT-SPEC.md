# The `--json` result document: normative specification

Every command run with `--json` prints one JSON document on stdout, and the
library facade returns the same document for every result it hands back
(`flux_engine.engine.envelope`). This page fixes its shape, how that shape is
versioned, and the schemas a caller can validate it against.

## 1. The document

| Key | Holds |
|---|---|
| `formatVersion` | The version of this shape, a `major.minor` string (section 2). `"1.3"` in this release: 1.1 added the `sample` stage's schema, 1.2 added the sample's protected view: the `view`, `principal` and `protection` keys, a `change` on a changed column, a port's `protection`, and a `rowCount` that may be 0, and 1.3 added the `validate` stage's `grade`, `labelledColumns`, `ledgerCeilingChecked`, `raisedFloorsChecked`, `referenceExposesChecked` and `generatorGradesChecked` artifacts, which a validate of a contract and a profile reports, and the `verify` stage's `confidentiality` artifact, also under a `run`'s `verify`, which a verify against a profile that holds a confidentiality block reports. |
| `stage` | The command that produced the document: `validate`, `plan`, `apply`, `run`, `verify`, `ship`, `replay`, `sample`, or the name of another command. A failed command carries the same value, a usage error included. |
| `exitCode` | The process's exit status: `0` on success, a positive status otherwise. A usage error is `2`. |
| `ok` | `true` exactly when `exitCode` is `0`. |
| `artifacts` | The stage's own output, an object (section 4). |
| `error` | `null` on success. Otherwise an object with `code`, the `FLX-nnnn` code of the failure or `null` for one with no catalogued code, and `message`, the failure's message or `null` when there is none. |

Every key is present in every document. `fluxsim story --json` is the one
command that prints something else for a story it tells: JSON lines, one row
each, and no document.

The library returns the same object the command prints: the command writes
`json.dumps(envelope(result), indent=2, sort_keys=True)`. Every value in it is
a JSON value and every key a string: a path or a decimal the stage reports is
its string. One line is the command's own: after a delivery to a sink fails
once the run is written, the command adds to `error.message` the command that
publishes the run again, which a library caller builds for itself.

## 2. The format version

`formatVersion` is `MAJOR.MINOR`, two decimal integers with no leading zero.
The model is the `format_version` of `terraform show -json`.

- A **minor** increment only adds: a key in the document or in a stage's
  artifacts, a stage with a schema of its own, a value where a schema leaves
  the set of values open.
- A **major** increment is the only one that removes or renames a key,
  changes the type of a value, makes an optional key required, or narrows the
  values a key may hold.

A consumer:

1. rejects a document whose major version it does not know;
2. ignores every key it does not recognise, at every level, so it keeps
   working with every minor version of its major;
3. reads the version from the document, never from the engine's version: the
   two move independently.

The version is `flux_engine.result_format.FORMAT_VERSION`, and
`self_describe()["result_format"]["version"]` reports it.

## 3. The schemas

The result of each facade stage has a JSON Schema, Draft 2020-12. Each
schema is the whole document, so it validates what the command prints without
any other file. One schema covers every minor version of its major: its
`formatVersion` accepts any `1.x`, and every object in it is open to keys it
does not name.

| Stage | Schema | `$id` |
|---|---|---|
| `validate` | [result-validate-1.schema.json](./result-validate-1.schema.json) | `https://agenticstiger.github.io/flux/engine/spec/result/1/FluxValidateResult.json` |
| `plan` | [result-plan-1.schema.json](./result-plan-1.schema.json) | `https://agenticstiger.github.io/flux/engine/spec/result/1/FluxPlanResult.json` |
| `apply` | [result-apply-1.schema.json](./result-apply-1.schema.json) | `https://agenticstiger.github.io/flux/engine/spec/result/1/FluxApplyResult.json` |
| `run` | [result-run-1.schema.json](./result-run-1.schema.json) | `https://agenticstiger.github.io/flux/engine/spec/result/1/FluxRunResult.json` |
| `verify` | [result-verify-1.schema.json](./result-verify-1.schema.json) | `https://agenticstiger.github.io/flux/engine/spec/result/1/FluxVerifyResult.json` |
| `ship` | [result-ship-1.schema.json](./result-ship-1.schema.json) | `https://agenticstiger.github.io/flux/engine/spec/result/1/FluxShipResult.json` |
| `replay` | [result-replay-1.schema.json](./result-replay-1.schema.json) | `https://agenticstiger.github.io/flux/engine/spec/result/1/FluxReplayResult.json` |
| `sample` | [result-sample-1.schema.json](./result-sample-1.schema.json) | `https://agenticstiger.github.io/flux/engine/spec/result/1/FluxSampleResult.json` |

The schemas ship inside the package. `flux_engine.result_format.result_schema(stage)`
reads one offline, at the version the host runs, and
`self_describe()["result_format"]["schemas"]` names every `$id` by stage. The
files on this page are copies that `scripts/gen_docs.py` writes from the
package, and `make docs-check` fails when they differ.

The other commands print the same document. Their artifacts have no schema
in this format: a caller may read the envelope's keys from them, and should
not rely on what their artifacts hold.

## 4. What a schema guarantees

Each schema is a `oneOf` of two shapes, told apart by `ok`.

**A stage that succeeded** (`ok` true, `exitCode` 0, `error` null) carries
the artifacts its schema lists as required, with the types it gives. A key
the schema lists and does not require is present only in the cases its
description names, and has the type given when it is. For example a `plan`
always reports `run_id`, `run_dir`, `staged`, `plan_digest` and
`input_digest`, and reports `stage_path` only when it left a stage.

**A stage that failed** (`ok` false, `exitCode` 1 or more) carries the
envelope and its `error`. Its artifacts hold what the stage reached before it
stopped, and the schema guarantees none of their keys: a caller reads the
reason from `error`, never from the artifacts.

Digests are `sha256:` and 64 lowercase hex digits, and run ids are 16
lowercase hex digits, wherever a schema names one.

## 5. Changing the document

A change to what a stage reports updates its schema in
`flux_engine/result_format/schemas/` in the same change, and `make docs-gen`
copies it here. A change of section 2's minor kind raises the minor version;
one of its major kind raises the major version and adds the schemas of the
new major beside the old, under file names and `$id`s that carry the new
major. The tests validate the results of a real run of every facade stage
against these schemas, so a stage that stops reporting what its schema
requires fails them.
