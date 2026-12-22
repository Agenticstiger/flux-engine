---
title: "ADR 0048: a boundary state is one named document"
---

# ADR 0048: a boundary state is written as one document that names its format

## Status

Accepted 2026-12-20. It builds on the boundary side of [SEAM-FIDELITY-SPEC.md](../spec/SEAM-FIDELITY-SPEC.md) section 4,
which lists what leaves the owner's side, and on [ADR 0047](./0047-an-event-log-is-read-inside-the-boundary-and-only-directly-follows-counts-leave.md)
for the way a file is read at the boundary. It adds one document format, its writer and its reader. It changes no
statistic, no digest and no gate.

## Context

Section 4 lists what leaves the boundary: `S`, `C1`, `C2`, `stateOrdinal`, the record count and the commitment time,
and never a record. The engine formed that list in memory, as `CommittedState.to_document`, and nothing wrote it. The
two stages that need a state, `verify` and `ship`, read the owner's slice themselves and form the state in process, so
a verifier today holds the records it is meant never to see. The text of section 4 also named a command, `apply
--boundary`, that does not exist.

An owner who wants to hand over a state, and not a slice, needs a file to hand over, and a reader that can tell what it
was given.

## Decision

- **The document.** One JSON object with three members. `_producer` and `_schemaURL` are the envelope the profile, the
  scorecard and the parameter register already use, the OpenLineage base facet. `state` holds what a verifier of the
  statistic reads from the list of section 4: `S`, `C2`, `stateOrdinal`, `G`, the record count, the commitment time and
  the slice reference, each exactly as `CommittedState.to_document` gives it. That list does not change, so no evidence
  digest, fidelity record or recorded golden moves. The per-column commitments `C1` are not in this format: no reader of
  it checks columns yet, and they join the document with the first consumer that does, in a format version of its own. The format is named by `_schemaURL`, for now `.../boundary-state/1-0-0/FluxBoundaryState.json`,
  and a JSON Schema and an example are published beside the specification.
- **Writing.** The text has sorted keys, two spaces of indent, ASCII only and one final newline, and it is read back by the reader before it is written, so a document this reader would refuse (a category of the data longer than its string bound, say) is not written. It is written to a name
  nobody holds: a file, a directory or a link at the name, even a dangling link, is refused and left as it was, a missing
  directory is not created, and the text lands whole or not at all. The staged file is given its name with a hard link,
  which fails when the name is taken; `os.replace` would have replaced a name silently.
- **Forming the state.** A fidelity block is compiled from a contract and an emit entry as `verify` and `ship` compile it.
  A block that declares statistics over a relationship is refused before the slice is read (`FLX-5039`), because a slice
  holds one table. The state is formed by the same `BoundaryStore.commit`, in the same state directory, so the first call
  over a record set draws its blinding value, ordinal and commitment time, and every later call, from here or from
  `verify`, reads them back, so two documents of one record set carry one commitment time: a time declared with
  `--committed-at` dates the state the first time, and a different time declared for a state the directory already
  holds is refused (`FLX-5044`) rather than dropped. A document written
  first and a `verify` or a `ship` after it give one `C2`. A state that `verify` formed first carries the fixed time
  `verify` gives it, and a later declaration of another time is refused.
- **The ordinal.** A record set the state directory has not seen is `stateOrdinal` 1 for its exposeId, a changed record
  set takes the next, and writing the document again over unchanged records changes nothing in the vault.
- **The check counter.** Forming a state asks the store no question, so `budget.maxChecksPerState` is not touched. That
  budget counts the questions a verifier asks of one state; a document answers none. The counter lives in memory for one
  invocation and is never written to disk, so writing a document cannot use up a check (`FLX-5010` stays the
  verifier's).
- **Reading.** A reader compares `_schemaURL` and refuses a format or a version it does not know. It reads a regular
  file, never a link, under bounds on bytes, containers, nesting and string length. The byte count and the count of
  containers are checked before the text is parsed, and the nesting and the strings straight after. It refuses a
  repeated key, a number that is not finite, a binary floating-point number, an integer of more than 4300 digits or
  past 2^53 - 1, text that is not Unicode, a member that is missing, unknown or of the wrong type (in the envelope, in
  `state`, in `slice` and in `S`, and each entry of `S.properties` must be an object), a slice reference that is not a
  `file://` URL, a digest that is not `sha256:` and 64 hex digits, a time that is
  not an RFC 3339 instant, a statistic that is of another table or over another count than the document names, a
  count of records larger than the lines it was read from, and a slice that ends before it starts. Only the shape and
  these relations are checked: what is inside each entry of `S.properties` is not. Whether `C2` commits to `S` is the verifier's to find out, since it needs the blinding
  value, which never leaves the owner. Every refusal is `FLX-5044`, names the file and the place inside it and repeats
  no value, and a refusal about a file is raised from a frame that holds the path and the bounds, not the bytes.
- **What the document carries.** `S` is aggregates, as section 4 says, and some of them are values of the data: the
  committed support of a categorical column, the group keys of a grouped statistic (values of the grouping column),
  the exact sums, and the witness of a quantile that has no bins. `fluxsim boundary commit` refuses a level the bundle does not
  declare (see the command, below). The slice reference names the file the records were
  read from, a path that is the owner's own, so an owner who does not want it to leave keeps the slice at one that
  names nothing private.
- **What it does not prove.** `C2` commits to `S` alone. The ordinal, the commitment time, the slice reference and the
  record count are bound by nothing, and the document is not signed, so whoever holds it can re-date it or
  point it at another file without the reader being able to tell. The reader checks shape and the relations a
  document must hold within itself (the statistic is of the table and the count the document names, the count does
  not exceed the lines it was read from, the time is an instant). A consumer that trusts the time or the ordinal
  must bind them first.
- **The command.** `fluxsim boundary commit` reads the bundle, never a run, for the table's declarations; takes one table's
  slice with `--committed-slice EXPOSE_ID=file://PATH`; and writes the document to `-o FILE`, mode 0600, to a name that
  is not taken. The slice is opened as a regular file only (a link, a pipe, a device and a directory are refused),
  without a space, control character, `?` or `#` in the URL, and no more than `--max-slice-bytes` of it is read
  (64 MiB unless raised; the file is held whole and parsed, which takes about ten times its size in memory for
  typical records and up to about fifty for lines of many small containers; a line nests at most 64 levels).
  `verify` and `ship` keep reading a slice as they always did. A time given with
  `--committed-at` is checked before the state directory is touched, because the boundary keeps the time it is
  given. A record that holds, in a column with a declared support, a level that support does not name is refused.

## Prior art

- The OpenLineage base facet (Apache-2.0, 1.56.0), adopted as the envelope, as the profile and the scorecard do. Its data quality facet was not adopted: it
  has no field for a commitment.
- The in-toto Statement v1 (attestation 1.2.0) was not adopted. It needs a subject digest of a described artifact, and it
  tells consumers to ignore members they do not know, which is the opposite of a reader that refuses them. Its type URI names the
  version, and a reader that does not know it must not read the document; here the schema URL carries the whole version
  and is matched exactly.
- CloudEvents, Frictionless Data and SARIF each name a version in a member; none states a rule for refusing an unknown
  one, so the rule here is an exact match on the schema URL.
- `atomicwrites` is archived and its own README points to the standard library. A staged file, a sync and a hard link
  need no dependency.
- `orjson`, `msgspec` and `pysimdjson` do not refuse a repeated key. The standard library does, with
  `object_pairs_hook`, and refuses a non-finite number with `parse_constant`.

## Consequences

- A state can be written by the owner and read by anyone, and the reader tells what it was given. Nothing consumes the
  document yet: `verify` and `ship` still read a slice. Taking a document in their place changes the gate and its
  evidence and is a decision of its own.
- A file system without hard links refuses the write (`FLX-5044`, from the `FLX-2117` of `safeio`) rather than replacing a name. The directory is resolved by path, as for every write here, so someone who can swap a directory above the output for another between the staging and the link can make the write fail or land there; a staged file swapped for a link is refused and removed.
- The reader checks no relation between `S` and `C2`. A document is as good as the verifier's own check of it.
- Nothing in a run, a plan or a digest changes.
- A later version of the format, for example one that adds members, is a new schema URL, and a reader of this version
  refuses it. The writer keeps writing this version until a consumer asks for the next.
- The document is for what leaves the owner's side, so the command refuses a level the bundle does not declare: for a
  column that declares a support, a record that holds another level is refused (`FLX-5005`, naming the column and the
  row and never the level) before the state directory is touched. A column that declares no support is read as it is. A
  record set that the statistic refuses for another reason also leaves the state directory as it was: the state is
  tried before the boundary keeps an ordinal or a blinding value for it.

## Amendment of 2026-12-21: every command opens a slice the same way

`verify`, `ship` and `run` now open a `--committed-slice` as `fluxsim boundary commit` does: a regular file only (a
link, a pipe, a device and a directory are refused), no space, control character, `?` or `#` in the URL, at most
`--max-slice-bytes` read (64 MiB unless raised), and a line that names a key twice refused. There is one reader of a
slice and no second, laxer one. The sentence of the decision that kept the old reading for `verify` and `ship` no
longer holds. A slice that was a link before now needs the path of the file itself. No statistic, digest or gate
changes: a slice the old reading accepted and the new one accepts gives the same rows.
