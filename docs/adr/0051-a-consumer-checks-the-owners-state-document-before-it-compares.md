---
title: "ADR 0051: a consumer checks the owner's state document"
---

# ADR 0051: a consumer checks the owner's state document before it compares with it

## Status

Accepted 2026-12-21. It builds on [ADR 0048](./0048-a-boundary-state-is-written-as-one-document-that-names-its-format.md),
which writes what leaves the owner's side as one document, and on [ADR 0049](./0049-a-column-commitment-hides-its-values-and-binds-them.md)
for `C1`. It adds a format version, a way for `verify` and `ship` to take the document in place of the owner's records,
and a record version for what they write from it. It changes no statistic, no `C1`, no `C2`, no plan or run digest, and
nothing a slice check writes.

## Context

`verify` and `ship` compare a run with the owner's committed slice, so whoever runs them holds the owner's records. A
consumer who holds only the document of ADR 0048 has `S`, `C2`, `G`, the ordinal, the count, the time and a slice
reference. It has no record, no blinding value and, in format 1-0-0, no `C1`. It cannot recompute `C2` or `C1`, because
both are keyed by the owner's blinding value. The document is unsigned, and `C2` binds `S` only, so whoever passes a
document along can swap a member, hand over an older document as the current one, or move its time.

## Decision

- **Format 1-1-0.** `fluxsim boundary commit` writes format 1-1-0, and the reader reads 1-0-0 and 1-1-0.
  - `state.C1` is the list `CommittedState.to_document` gives, copied verbatim into a consumer's record.
  - `state.slice` holds a digest of the records in place of the path: `digest` is HMAC-SHA256 keyed by the state's
    blinding value over the canonical records under the domain tag `flux-fidelity-slice-seal/1`, and `digestFunction`
    names it. An unkeyed digest of the whole record set would let anyone who guesses a small record set confirm the
    guess. The owner can recompute the keyed one, and a consumer binds it without being able to check it.
  - An optional `signature` member: ed25519 over `flux-boundary-state/1`, a zero byte and the RFC 8785 bytes of every
    other member. `keyId` is the sha256 of the owner's public key, a name only. `fluxsim boundary commit --signing-key`
    signs. The member is not part of what it signs, so it is held to one form: `sig` in canonical base64, and `keyId`
    the name of the key the consumer checks against. Otherwise anyone holding a signed document could write a copy that
    still verifies under another digest, and a consumer that saw the copy first would refuse the owner's own document.
- **The consumer flow.** `verify`, `ship` and `run` take `--boundary-state EXPOSE_ID=FILE`, once per table, never with
  `--committed-slice` for the same table (`FLX-5046`, exit 2). Before anything is compared the document is read under
  the bounds of ADR 0048 (`FLX-5044`) and checked against the consumer's own contract and fidelity block:
  - a 1-0-0 document is refused, with a message to write it again (`FLX-5046`);
  - a document of another table, a count outside `records`, an `S` that does not hold exactly the block's properties
    (rank correlations aside, which a state does not hold), each of its kind, each group in its one spelling and holding
    at least the records a group must, or a `C1` that does not name exactly the block's columns over `records.max`
    leaves, is refused (`FLX-5046`);
  - a `G` other than the one the consumer recomputes is refused (`FLX-5011`).
- **No store.** The ordinal is the owner's. There is no blinding value and no owner budget: the document discloses `S`
  in full, so a check asks the owner nothing, and `budget.maxChecksPerState` does not apply. `checkOrdinal` is the
  consumer's own count, 1 for the one check of a run.
- **Age against the consumer's clock.** `budget.maxStateAge` is measured from the document's time to this host's clock,
  so it is a real check. A time ahead of the clock by at most five minutes counts as age zero; further ahead, the state
  is refused as dated in the future.
- **The owner's signature, against a key the consumer holds.** With `--trust-owner-key`, the owner's public key, raw or
  hex, the document must be signed and verify against it (`FLX-5046`). The key named in the document is never used to
  check it. Without the option, the record says `ownerAttestation: "none"`.
- **Replay memory.** For a document that verified against a trusted key, the consumer's state directory keeps, per owner
  key and table, the highest ordinal, the `G` it was formed under and the digest of its document
  (`boundary/consumer.json`, `0600`, written under a lock and moved into place). A lower ordinal is refused, and so is
  a second document for one ordinal under one `G`. The owner's vault gives one record set one ordinal whatever it is
  declared under, so the same ordinal under another `G` is the owner's records written again for changed
  declarations, and takes the entry's place. The step that accepted a document remembers it, as TUF updates trusted
  metadata only after the whole check: `verify` once its verdict passed, `ship` once it accepted every emit and every
  grade check passed, before it writes anything. A `verify` that fails, or a `ship` that withholds or fails a grade
  check, leaves the memory as it was. A failure after that leaves the document remembered, and the memory does not
  refuse that same document again: a `ship` whose pack is refused or cannot be written, or the sink or the ship of a
  `run --verify`. A document checked against no owner key, signed or not, is neither refused nor remembered here: an
  ordinal whose signature nobody checked attests to nothing.
- **Record version 2.** A record written from a document is `recordVersion` 2. Its `committedState` holds `C1` as the
  document wrote it, `C2`, the owner's ordinal and time, the consumer's `checkOrdinal`, and three members version 1 lacks:
  `documentDigest` (sha256 over the canonical bytes of the whole document as read, its text in Unicode normal form C and
  then RFC 8785, signature included), `sliceDigest`
  and `ownerAttestation`. Version 1 is unchanged, and `load_record` reads both.

## What a signature does not do

It attributes the document to a key. It does not stop an owner who signs a false statistic, it does not prove the time,
which is the owner's claim, and it does not stop an owner, or anyone between the owner and the consumer, from
withholding a newer document. Only a third party can attest a time (an RFC 3161 token over the document's digest), and that
is a later step. Nothing shows that `S` is the statistic of real records, because the blinding value stays with the
owner. A consumer with no state directory, or a new one, has no memory to refuse a replay with.

## Prior art

- DSSE 1.0.2 (Apache-2.0) signs a payload type and the exact bytes through a fixed pre-authentication encoding. The
  domain tag here takes the same role; the envelope's base64 payload would hide the JSON from a reader, so it was not
  adopted.
- in-toto Statement v1.2 (Apache-2.0) names its subject by digest; the record names the document by digest the same way.
- TUF 1.0.37: a metadata version never goes down and expired metadata is not trusted. The replay memory and the age
  check adopt both.
- RFC 8785 for the signed bytes and the document digest, already the engine's canonical form.
- HMAC (RFC 2104) with SHA-256 for the keyed slice digest, as ADR 0049 uses it for the column leaves.
- Ed25519 (RFC 8032) for the owner's signature, the algorithm the fidelity record already signs with.
- RFC 3161 time-stamp tokens, and Sigstore Rekor v2, which leaves the time to such a token: not used yet; the later step.
- JWS with a detached payload (RFC 7515, RFC 7797) keeps the JSON readable but needs a JOSE stack. The signature as one
  member of the document is the least new machinery.

## Consequences

- An owner can hand a consumer a document, and the consumer can verify and ship against it with no record of the
  owner's. The record says what was checked, by digest, and who the consumer found signed it.
- Format 1-0-0 documents stay readable and are refused by the consumer flow. Nothing writes 1-0-0 any more.
- `S` is disclosed in full to whoever holds the document, as before. The path of the slice no longer is.
- A consumer's state directory gains `boundary/consumer.json`. It holds owner key names, table names, ordinals and
  document digests, no statistic and no record.
