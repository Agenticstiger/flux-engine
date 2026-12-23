---
title: "The boundary counts document"
description: "What fluxsim boundary count writes for the owner of an event log: the declaration file it reads, the document that names its format, the minimum count, how a reader refuses it, and the --json output and exit codes of the command."
---

# The boundary counts document

`fluxsim boundary count` runs on the owner's side, where an event log is, and writes what may leave it as one JSON document: how often one activity directly follows another on the same object, for the pairs the owner declared. [Count an event log](../how-to/count-an-event-log.md) walks through it.

## The declaration

A declaration is a JSON file that names the question. It holds text only: a number anywhere in it is refused.

| Member | Holds |
|---|---|
| `_schemaURL` | The format and its version: `https://agenticstiger.github.io/flux/engine/spec/event-log-declaration/1-0-0/FluxEventLogDeclaration.json`. A reader compares it exactly and refuses any other. |
| `objectTypes` | One to 64 entries. Each has a `name` and one to 256 `edges`. |

An edge is an object with `from` and `to`, two activity names. A name is text of 1 to 256 characters. Names are put in Unicode normal form C. An object type twice, an edge twice, an object type with no edge, and two spellings of one name that differ only in Unicode form are refused. An edge from an activity to itself is allowed.

A reader opens a regular file only, and the file itself is never a link. It holds the file to 1 MiB, 100,000 brackets and nesting of 6 levels. It refuses a byte order mark, text that is not UTF-8, a key twice and a member that is missing, unknown or of the wrong type. Every refusal is [FLX-5045](./errors/FLX-5045.md). The message names the file and the place (`objectTypes[1].edges[0].to`) and never a value of the file. [The declaration schema](../spec/event-log-declaration-1-0.schema.json) and [an example](../spec/event-log-declaration-1-0-example.json) are published.

## The size of the log

The command reads a log of at most 16 MiB (16,777,216 bytes) and refuses a larger file ([FLX-5043](./errors/FLX-5043.md)). `--max-log-bytes N` reads up to `N` bytes instead. The file is held whole and parsed, which takes up to about fifty times its size in memory, so raise the limit on a machine that has the room.

The other bounds on a log stay as they are, and the command has no option for them: 2,000,000 opening brackets (`[` and `{`) in the whole file, 1,000,000 events, 1,000,000 objects, nesting of at most 16 levels, and text of 65,536 characters. Every event, object, relationship and attribute of the log takes at least one bracket, so a large log can meet that bound before it meets a raised size limit. The refusal says what was too large. A Python caller of `flux_engine.concordance.boundary.ocel.read_ocel_log` gives any of them in an `OcelLimits`.

## The document

One JSON object with sorted keys, two spaces of indent, ASCII only and a final newline. It is written to a new name, with mode 0600.

| Member | Holds |
|---|---|
| `_producer` | The tool that wrote it, a URI (the OpenLineage base facet). |
| `_schemaURL` | The format and its version: `https://agenticstiger.github.io/flux/engine/spec/boundary-counts/1-0-0/FluxBoundaryCounts.json`. A reader compares it exactly and refuses any other. |
| `counts` | What leaves. |

`counts` holds these members and no other.

| Member | Holds |
|---|---|
| `declaration` | `digest`: the digest of the declaration the rows answer. It is `sha256:` and the hex of the SHA-256 of the RFC 8785 bytes of `{"_schemaURL": <the declaration format>, "objectTypes": [{"name", "edges": [{"from", "to"}]}]}`, built from the rows: object types sorted by name, edges sorted by `from` then `to`, all by code point and in normal form C. The same question has the same digest, and a reader recomputes it from the rows and refuses a document that names another. |
| `directlyFollows` | One row for every declared edge, in order, zeros kept. A row is `objectType`, `from`, `to` and `count`. Rows are sorted by code point, not by UTF-16 unit, and so are the types and edges the digest is taken over. |
| `minCount` | The floor the document was written under. |

[The counts schema](../spec/boundary-counts-1-0.schema.json) and [an example](../spec/boundary-counts-1-0-example.json) are published.

## What it carries

It carries counts, the names the owner declared, the digest of the declaration and the floor. It carries no id, no time, no attribute, no size of the log, no number of events or objects, and no path. A property test pins this over random logs.

- The counts are exact. An event of an activity no declared edge names is not counted, but it still separates its neighbours: with `A`, `C`, `B` on one object and only `A` to `B` declared, the count is zero.
- Zeros are exact, and a zero says that no object of that type took that step. A declared name the log does not hold also gives a zero, so the document says nothing about which names the log holds.
- The document does not say how many objects or events the log has. A count above the floor bounds them from below, as any count does.

## The minimum count

A step that few objects took can say something about them. The floor counts objects of the declared type, not the people or units behind them: one borrower with five `loan` objects is five objects, so declare the object type that is the unit to protect. It does not bound what one object adds to a count above the floor either: five objects with a count of 1,004 show that at least one repeated the step often. `--min-count N` is the owner's floor, from 1 to 1,000, and it is 5 when not given. It is held to the number of distinct objects that took the step, and not to the count: one object that repeats a step makes a count of many, and no other object stands behind it. An edge that from 1 to `N - 1` objects took refuses the document, and nothing is written. An edge no object took passes, and so does an edge that `N` objects or more took. The refusal names the object type and the two activities, and never a count or a number of objects.

The document records `N` in `minCount`. It does not say how many objects stand behind each count, so a reader can check only that no count is from 1 to its own `minCount - 1`. A count is never fewer than the objects behind it, so a document written under the floor passes that check.

The refusal says which edges were small, so keep it on the owner's side. Leaving a refused edge out of the declaration and writing again gives a document whose missing edge tells anyone who knows the original question that the edge was small.

The floor is per document. It does not stop a reader who holds two documents over logs that overlap from subtracting one from the other. It is a threshold rule, and it is not differential privacy.

## How it is read and refused

`flux_engine.concordance.boundary.counts_document` reads it: `read_counts_document` for a file, `load_counts_document` for bytes. A reader opens a regular file only, and the file itself is never a link. It holds the file to bounds on bytes (8 MiB), containers (200,000), nesting (8) and the length of a string (1,024 characters). It refuses:

- a format or version it does not know, a repeated key, a number that is not an integer, an integer of more than 4300 digits or past 2^53 - 1, and text that is not Unicode;
- a member that is missing, unknown or of the wrong type, in the envelope, in `counts`, in `declaration` and in a row;
- a digest that is not `sha256:` and 64 lower-case hex digits, or is not that of the declaration the rows are, a `minCount` outside 1 to 1,000, and a name that is not in normal form C;
- rows that are out of order or repeated, more than 16,384 rows, and a count from 1 to `minCount - 1`.

It checks the shape and these relations. Whether the counts are those of the log is for the owner, who has the log.

## The output of the command

`fluxsim boundary count --json` prints the document of [the result format](../spec/RESULT-SPEC.md): `formatVersion`, `stage` (`boundary-count`), `exitCode`, `ok`, `artifacts` and `error`. A consumer reads the version from the document and ignores every key it does not know. The command makes no state directory and keeps nothing.

### `artifacts`

On success. Empty when the command is refused.

| Key | Holds |
|---|---|
| `path` | The file written. |
| `format` | The `_schemaURL` of the document. |
| `rows` | The number of rows in the document. |
| `declarationDigest` | The digest of the declaration. |
| `minCount` | The floor the document was written under. |

### Exit codes

| Code | Means |
|---|---|
| `0` | The document was written. |
| `1` | The command refused, and `error.code` says why. Nothing was written to the output name. |
| `2` | A usage error: a missing or malformed option, a `--min-count` outside 1 to 1,000, or a `--max-log-bytes` below 1. |

### Error codes

| Code | When |
|---|---|
| [FLX-5044](./errors/FLX-5044.md) | An edge was taken by fewer objects than the floor; or the declaration would give a document past the reader's bounds; or the output name is taken, is a link, has no directory beside it, or the file system has no hard links; or the document would not be one this reader reads. |
| [FLX-5045](./errors/FLX-5045.md) | The declaration cannot be read: it is a link, a directory or a pipe, is past a bound, holds a number, a key twice, or an unknown format, or has a member that is missing, unknown or of the wrong type, or names a type, an edge or a spelling twice. |
| [FLX-5043](./errors/FLX-5043.md) | The event log cannot be read: it is not a `file://` URL of a regular file, is past a bound, is not OCEL 2.0 JSON, or a time is not an RFC 3339 instant. |

The message of each names the file and the place, and never a value from it. The one exception is the floor refusal, which names the declared edges that were small, and which stays on the owner's side.
