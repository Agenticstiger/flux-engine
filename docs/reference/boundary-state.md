---
title: "The boundary state document"
description: "What fluxsim boundary commit writes for the owner of the records: the document that names its format, what it carries and does not hold back, how a reader refuses it, and the --json output and exit codes of the command."
---

# The boundary state document

`fluxsim boundary commit` runs on the owner's side of the fidelity check, where the real records are, and writes what may leave for one table as one JSON document. [Write what leaves, without the slice](../how-to/ship-with-evidence.md#write-what-leaves-without-the-slice) shows it run. This page is the reference: the document, what it carries, how it is read and refused, and what the command prints under `--json`. The rules behind it are [SEAM-FIDELITY-SPEC.md](../spec/SEAM-FIDELITY-SPEC.md) section 4 and [ADR 0048](../adr/0048-a-boundary-state-is-written-as-one-document-that-names-its-format.md). The schema is [boundary-state-1-0.schema.json](../spec/boundary-state-1-0.schema.json) and [an example](../spec/boundary-state-1-0-example.json).

## The document

One JSON object with sorted keys, two spaces of indent, ASCII only and a final newline. It is written to a new name, with mode 0600.

| Member | Holds |
|---|---|
| `_producer` | The tool that wrote it, a URI (the OpenLineage base facet). |
| `_schemaURL` | The format and its version: `https://agenticstiger.github.io/flux/engine/spec/boundary-state/1-0-0/FluxBoundaryState.json`. A reader compares it exactly and refuses any other. |
| `state` | What a verifier of the statistic reads, each member exactly as the engine forms it. |

`state` holds these members and no other. The per-column commitments of section 4 are not in this format: they join it with the first reader that checks columns, in a format version of its own.

| Member | Holds |
|---|---|
| `exposeId` | The FLUID `exposeId` of the table. |
| `stateOrdinal` | 1 for the first record set committed for this table in a state directory, and the next number for each changed record set. |
| `G` | The digest of the declarations the statistic was formed under. |
| `C2` | The commitment to `S`: `sha256:` over the canonical `S` and a blinding value that never leaves the owner. |
| `S` | The derived statistic: per property the aggregate quantities only, with `exposeId`, `properties` and `recordCount`. |
| `recordCount` | How many records the state holds. |
| `committedAt` | When the owner fixed the record set, as the owner declared it, or the instant the state was first formed, or the fixed time `verify` gave a state it formed first. |
| `slice` | `uri`, `firstLine` and `lastLine`: the `file://` URL the records were read from, as it was given, and the lines of it. |

## What it carries

It carries no record and no blinding value. Read the rest before it leaves.

- Parts of `S` are values of the data: the levels of a categorical column, the keys of a grouped statistic, the exact sums, and the witness of a quantile that has no bins.
- `fluxsim boundary commit` refuses a level the bundle does not declare: for a column that declares a support, a record that holds another level is refused before the state directory is touched, and the refusal names the column and the row, never the level. A column that declares no support is read as it is.
- `slice.uri` is the path of the file on the owner's machine.
- A state that `verify` formed first carries the fixed time `verify` gives it, and a later `--committed-at` of another time is refused. Two documents of one record set carry one time.
- `C2` binds `S` only. The ordinal, the commitment time, the slice reference and the record count are bound by nothing, and the document is not signed. A reader that trusts the time or the ordinal must bind them first.

## How it is read and refused

`flux_engine.concordance.boundary.state_document` reads it: `read_state_document` for a file, `load_state_document` for bytes. A reader opens a regular file only, never a link, and holds it to bounds on bytes (32 MiB), containers (2,000,000), nesting (32) and string length (65,536 characters), which a caller may change. It refuses, with `FLX-5044` naming the file and the place and never a value:

- a format or version it does not know, a repeated key, a number that is not an integer, an integer of more than 4300 digits or past 2^53 - 1, and text that is not Unicode;
- a member that is missing, unknown or of the wrong type, in the envelope, in `state`, in `slice` and in `S`, and an entry of `S.properties` that is not an object (what is inside an entry is not checked), and a slice reference that is not a `file://` URL;
- a digest that is not `sha256:` and 64 lower-case hex digits, and a time that is not an RFC 3339 instant;
- a statistic of another table, or over another count, than the document names; a count of records larger than the lines it was read from; and a slice that ends before it starts.

It checks the shape and these relations. Whether `C2` commits to `S` is for the verifier, who has the blinding value.

## The output of the command

`fluxsim boundary commit --json` prints the document of [the result format](../spec/RESULT-SPEC.md): `formatVersion`, `stage` (`boundary-commit`), `exitCode`, `ok`, `artifacts` and `error`. A consumer reads the version from the document, ignores every key it does not know, and rejects a major version it does not know.

The slice is read whole, up to `--max-slice-bytes` (64 MiB unless raised), and parsed, which takes about ten times its size in memory for typical records and up to about fifty for lines of many small containers; a line nests at most 64 levels. A link, a pipe, a device and a directory are refused.

### `artifacts`

On success. Empty when the command is refused.

| Key | Holds |
|---|---|
| `path` | The file written. |
| `format` | The `_schemaURL` of the document. |
| `exposeId` | The table. |
| `stateOrdinal` | The ordinal of the state. |
| `recordCount` | The number of records. |
| `committedAt` | The commitment time of the state. |
| `g` | The digest of the declarations (`G`). |
| `c2` | The commitment (`C2`). |

### Exit codes

| Code | Means |
|---|---|
| `0` | The document was written. |
| `1` | The command refused, and `error.code` says why. Nothing was written to the output name. |
| `2` | A usage error: a missing or malformed option, or `--committed-slice` given twice. |

### Error codes

| Code | When |
|---|---|
| [FLX-5044](./errors/FLX-5044.md) | The output name is taken, is a link, has no directory beside it, or the file system has no hard links; or the document would not be one this reader reads. |
| [FLX-5005](./errors/FLX-5005.md) | A record holds a level its column's declared support does not name, or the statistic refuses the record set (a group below `records.min`, a value outside its range). The state directory is left as it was. |
| [FLX-5035](./errors/FLX-5035.md) | The slice cannot be read: it is a link, a pipe, a device or a directory, is larger than `--max-slice-bytes`, is not UTF-8 JSON lines, holds a float, or holds more records than the declared `records.max`, holds a null in a column that declares `null: fail`, or holds a value of a class its column cannot read. |
| [FLX-5039](./errors/FLX-5039.md) | The table's fidelity block declares statistics over a relationship, which one slice cannot answer. |
| [FLX-5013](./errors/FLX-5013.md) | The state directory cannot keep the blinding value. |
| [FLX-5022](./errors/FLX-5022.md) | `--committed-at` is not an RFC 3339 instant. It is refused before the state directory is touched. |
| [FLX-3105](./errors/FLX-3105.md) | The bundle declares no emit for the table. |

A bundle that does not load, or a fidelity block that does not compile, is refused with the code `validate` gives it. The message names the file, the table or the place, and never a record.
