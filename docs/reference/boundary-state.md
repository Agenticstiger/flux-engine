---
title: "The boundary state document"
description: "What fluxsim boundary commit writes for the owner of the records: the document that names its format, what it carries and does not hold back, how a reader refuses it, how verify and ship check it in place of the records, and the --json output and exit codes of the command."
---

# The boundary state document

`fluxsim boundary commit` runs on the owner's side of the fidelity check, where the real records are, and writes what may leave for one table as one JSON document. [Write what leaves, without the slice](../how-to/ship-with-evidence.md#write-what-leaves-without-the-slice) shows it run. This page is the reference: the document, what it carries, how it is read and refused, how `verify` and `ship` take it in place of the records, and what the command prints under `--json`. The rules behind it are [SEAM-FIDELITY-SPEC.md](../spec/SEAM-FIDELITY-SPEC.md) section 4, [ADR 0048](../adr/0048-a-boundary-state-is-written-as-one-document-that-names-its-format.md) and [ADR 0051](../adr/0051-a-consumer-checks-the-owners-state-document-before-it-compares.md). The command writes format 1-1-0: the schema is [boundary-state-1-1.schema.json](../spec/boundary-state-1-1.schema.json), with [an example](../spec/boundary-state-1-1-example.json), signed with an example key (a seed of 32 bytes of `0x01`) that belongs to no owner and must never be trusted. Format 1-0-0, [boundary-state-1-0.schema.json](../spec/boundary-state-1-0.schema.json), is still read and no longer written.

## The document

One JSON object with sorted keys, two spaces of indent, ASCII only and a final newline. It is written to a new name, with mode 0600.

| Member | Holds |
|---|---|
| `_producer` | The tool that wrote it, a URI (the OpenLineage base facet). |
| `_schemaURL` | The format and its version: `https://agenticstiger.github.io/flux/engine/spec/boundary-state/1-1-0/FluxBoundaryState.json`. A reader compares it exactly and refuses one it does not know. |
| `state` | What a verifier of the statistic reads, each member exactly as the engine forms it. |
| `signature` | Only when the owner signed it (`--signing-key`): `alg` (`ed25519`), `keyId` (`sha256:` over the owner's 32-byte public key, a name and never a trust anchor) and `sig`, the canonical base64 of the signature over the bytes `flux-boundary-state/1`, a zero byte, then the RFC 8785 bytes of every other member of the document. |

`state` holds these members and no other.

| Member | Holds |
|---|---|
| `exposeId` | The FLUID `exposeId` of the table. |
| `stateOrdinal` | 1 for the first record set committed for this table in a state directory, and the next number for each changed record set. |
| `G` | The digest of the declarations the statistic was formed under. |
| `C1` | One commitment per declared column, in column order: `column`, `root`, `leafCount` (the declared `records.max`) and `leafFunction` ([ADR 0049](../adr/0049-a-column-commitment-hides-its-values-and-binds-them.md)). Keyed by the owner's blinding value, so nobody else can recompute it. |
| `C2` | The commitment to `S`: `sha256:` over the canonical `S` and a blinding value that never leaves the owner. |
| `S` | The derived statistic: per property the aggregate quantities only, with `exposeId`, `properties` and `recordCount`. |
| `recordCount` | How many records the state holds. |
| `committedAt` | When the owner fixed the record set, as the owner declared it, or the instant the state was first formed, or the fixed time `verify` gave a state it formed first. |
| `slice` | `digest`, `digestFunction`, `firstLine` and `lastLine`: a digest of the records and the lines of the file they were read from. The digest is HMAC-SHA256 keyed by the state's blinding value over the canonical records (`digestFunction` is `hmac-sha256/flux-fidelity-slice-seal/1`), so only the owner can recompute it. A reader of the document binds it and cannot check it. The path of the file is not in the document. |

## What it carries

It carries no record and no blinding value. Read the rest before it leaves.

- Parts of `S` are values of the data: the levels of a categorical column, the keys of a grouped statistic, the exact sums, and the witness of a quantile that has no bins.
- `fluxsim boundary commit` refuses a level the bundle does not declare: for a column that declares a support, a record that holds another level is refused before the state directory is touched, and the refusal names the column and the row, never the level. A column that declares no support is read as it is.
- `C1` names every declared column and the declared `records.max`, both already in the contract.
- A state that `verify` formed first carries the fixed time `verify` gives it, and a later `--committed-at` of another time is refused. Two documents of one record set carry one time.
- `C2` binds `S` only. Unsigned, the ordinal, the commitment time, the slice digest and the record count are bound by nothing. Signed, every other member is bound to the owner's key, and the signature member is held to one form (it names the key it was checked against, in canonical base64), so a signed document has one digest. The time is still the owner's claim, and a signature does not stop the owner, or anyone in between, from withholding a newer document.

## How it is read and refused

`flux_engine.concordance.boundary.state_document` reads it: `read_state_document` for a file, `load_state_document` for bytes. A reader opens a regular file only, never a link, and holds it to bounds on bytes (32 MiB), containers (2,000,000), nesting (32) and string length (65,536 characters), which a caller may change. A key or a text also holds at most 30 combining marks in a row, the limit of Unicode's Stream-Safe Text Format, which no caller changes; a mark is a character with a combining class other than 0, counted once the text is canonically decomposed. Each key and text is held to these bounds before it is normalised, and before the signature is checked. It refuses, with `FLX-5044` naming the file and the place and never a value:

- a format or version it does not know, a repeated key, two keys of one object that are one in Unicode normal form C, a number that is not an integer, an integer of more than 4300 digits or past 2^53 - 1, and text that is not Unicode;
- a member that is missing, unknown or of the wrong type, in the envelope, in `state`, in `slice`, in `C1`, in `signature` and in `S`, and an entry of `S.properties` that is not an object (what is inside an entry is checked by the consumer, below); a `C1` out of column order or naming a column twice; a slice digest that is not `hmac-sha256:` and 64 lower-case hex digits, or a digest function it does not know; a signature that is not ed25519 or not 64 bytes of base64 in its canonical spelling; and, in format 1-0-0, a slice reference that is not a `file://` URL or a `signature` member;
- a digest that is not `sha256:` and 64 lower-case hex digits, and a time that is not an RFC 3339 instant;
- a statistic of another table, or over another count, than the document names; a count of records larger than the lines it was read from; and a slice that ends before it starts.

It checks the shape and these relations. Whether `C2` commits to `S` is for the owner, who has the blinding value.

## How `verify` and `ship` take it

A consumer that holds the document and not the records passes `--boundary-state EXPOSE_ID=FILE` to `verify`, `ship` or `run`, once per table, in place of `--committed-slice`. Both for one table is refused (`FLX-5046`, exit 2), and so is a table the run does not emit (`FLX-2111`, exit 2). Before anything is compared, the document is read as above and checked against the run's own contract and fidelity block:

- a document of format 1-0-0 is refused: it has no `C1`, so write it again with this version's `fluxsim boundary commit`;
- a document of another table, a record count outside `records`, an `S` that does not hold exactly the block's properties, rank correlations aside, which a state does not hold (each of its kind, over the document's count, each group in its one spelling and holding at least `records.min` records when the property is grouped), a group or a support level that a column with a declared support does not declare, or a `C1` that does not name exactly the block's columns over `records.max` leaves, is refused (`FLX-5046`);
- a `G` other than the one the run recomputes is refused (`FLX-5011`).

There is no state directory entry for a blinding value and no check budget: the ordinal is the owner's, and the record's `checkOrdinal` is the consumer's own count, 1 for the one check of a run. The state's age is measured from `committedAt` to this host's clock, so `budget.maxStateAge` is a real check. A time up to five minutes (300000 ms) ahead of the clock counts as age zero; further ahead, the state is refused as dated in the future, and the refusal names the allowance.

`--trust-owner-key PATH` names a file with the owner's 32-byte ed25519 public key, raw or hex. With it, every document must carry the owner's signature, name that key and verify against it (`FLX-5046`), and the consumer's state directory remembers, per key and table, the latest state it accepted, the declarations it was formed under (`G`) and the digest of its document, in `boundary/consumer.json` (mode 0600). A lower ordinal is then refused, and so is another document for the same ordinal under the same declarations; the same ordinal under other declarations is the owner's records written again for them, and takes the entry's place. The step that accepted a document remembers it: `verify` once its verdict passed or it wrote the golden baseline (`--update-golden`), `ship` once it accepted every emit and every grade check passed, before it writes anything. A `verify` that fails, or a `ship` that withholds or fails a grade check, remembers nothing. A failure after that leaves the document remembered, and the memory does not refuse that same document again: a `ship` whose pack is refused or cannot be written, or the sink or the ship of a `run --verify`. The key without any `--boundary-state` is refused (`FLX-5046`, exit 2), since it would check nothing. For the same reason so is a `--boundary-state`, with or without the key, for a table that declares no fidelity block, and one given to a `run` with neither `--verify` nor `--ship`. Without the key, the document is attributed to nobody, nothing is remembered, and the record says `ownerAttestation: "none"`.

`ship` writes a fidelity record of `recordVersion` 2. Its `committedState` holds the document's `C1` as written, `C2`, the owner's ordinal and time, `checkOrdinal`, and `documentDigest` (`sha256:` over the canonical bytes of the whole document as read, its text in Unicode normal form C and then RFC 8785, signature included), `sliceDigest` and `ownerAttestation` (`"none"`, or the `keyId` and `publicKey` of the trusted key the signature verified against). `verify --json` reports the ordinal, `documentDigest`, `ownerAttestation` and the state's age under `stateDocument` in the emit's entry of `artifacts.fidelity`; `"none"` there covers a document with no signature and one whose signature nobody checked.

For a person, `verify` and `ship` print a note under the emit's fidelity line that says whose document it was checked against, in one of three ways: it carries no signature; its signature was not checked, because no owner key was given; or it is signed by the trusted owner key, which the note names. The pack's `EVIDENCE.md` says the same on the line of an emit whose block declares a property, and speaks of the owner only in the third case. In the other two the document is attributed to nobody, and a check that passed says only that the run agrees with whoever wrote it.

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
| `signed` | Whether the document carries the owner's signature. |
| `ownerKey` | When signed, `keyId` and `publicKey`, the hex of the public half the consumer gives `--trust-owner-key`; `null` when unsigned. The command also prints both on a last line. |

### Exit codes

| Code | Means |
|---|---|
| `0` | The document was written. |
| `1` | The command refused, and `error.code` says why. Nothing was written to the output name. |
| `2` | A usage error: a missing or malformed option, or `--committed-slice` given twice. |

### Error codes

| Code | When |
|---|---|
| [FLX-5044](./errors/FLX-5044.md) | The output name is taken, is a link, has no directory beside it, or the file system has no hard links; or the document would not be one this reader reads, which is found before the state directory is touched. |
| [FLX-5005](./errors/FLX-5005.md) | A record holds a level its column's declared support does not name, or the statistic refuses the record set (a group below `records.min`, a value outside its range). The state directory is left as it was. |
| [FLX-5035](./errors/FLX-5035.md) | The slice cannot be read: it is a link, a pipe, a device or a directory, is larger than `--max-slice-bytes`, is not UTF-8 JSON lines, holds a float, or holds more records than the declared `records.max`, holds a null in a column that declares `null: fail`, or holds a value of a class its column cannot read. |
| [FLX-5039](./errors/FLX-5039.md) | The table's fidelity block declares statistics over a relationship, which one slice cannot answer. |
| [FLX-5013](./errors/FLX-5013.md) | The state directory cannot keep the blinding value. |
| [FLX-5022](./errors/FLX-5022.md) | `--committed-at` is not an RFC 3339 instant. It is refused before the state directory is touched. |
| [FLX-3105](./errors/FLX-3105.md) | The bundle declares no emit for the table. |
| [FLX-5046](./errors/FLX-5046.md) | Raised by `verify` and `ship`, not by this command: a consumer refused the document. |

A bundle that does not load, or a fidelity block that does not compile, is refused with the code `validate` gives it. The message names the file, the table or the place, and never a record.
