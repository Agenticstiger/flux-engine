---
title: "ADR 0049: a column commitment hides its values"
---

# ADR 0049: a column commitment hides the column's values and binds them

## Status

Accepted 2026-12-20. It changes the leaf of the per-column commitment `C1` of [SEAM-FIDELITY-SPEC.md](../spec/SEAM-FIDELITY-SPEC.md) section 4. It changes no statistic, no `C2`, no digest of a plan or a run and no gate.

## Context

`C1` is one Merkle root per committed column, over the column's fixed-point-encoded values padded to `records.max`. It travels in the signed fidelity record that `fluxsim ship` writes into every evidence archive. A commitment is meant to do two things: bind the values it was formed over, so two different value lists cannot give one root, and hide them, so a root says nothing about a value to someone who does not hold the state's secret. Hiding takes an input to every leaf that comes from the state and not from the data or the declaration. This decision gives the leaf that input.

## Decision

- **A secret of the state and the column.** The leaf secret of a column is HMAC-SHA256 keyed by the state's blinding value, over the label `flux-fidelity-leaf-secret/2`, a zero byte, the number of UTF-8 bytes of the column's name in Unicode normal form C as four big-endian bytes, and those bytes. It is 32 bytes, and it is derived from a blinding value of at least 32 bytes that is not one repeated byte. It is derived, not stored: the vault gains no field, and the blinding value, which is drawn once for a record set, kept beside the ordinal and the time and never leaves the boundary, already gives a state a secret that is stable for its records. The leaf secrets are exactly as secret as the blinding value.
- **A mask of the position in every record leaf.** The mask of position `i` is HMAC-SHA256 keyed by the column's secret over the label `flux-fidelity-leaf-mask/2`, a zero byte and `i` as eight big-endian bytes. The leaf of position `i` is the sha256 of the tag `flux-fidelity-leaf/2`, a zero byte, the mask, the status byte, the validity byte and the body. Two positions that hold one value have two leaves, and a record leaf that is opened discloses its own mask and no other, so an opening says nothing about the other record leaves of the column.
- **Padding is derived from the secret and the position.** A position at or past the record count carries the padding encoding, and its mask is HMAC-SHA256 keyed by the column's secret over the label `flux-fidelity-leaf-pad/2`, a zero byte and the position as eight big-endian bytes. A run of `2^k` aligned padding positions below `records.max`, the range of one node, is one node of its own, the padding node of its level `k` and its index: above level 0 it is the leaf function over a prefix and HMAC-SHA256 keyed by the column's secret over a label, `k` as four big-endian bytes and the index as eight. It is not hashed up from the level below. No padding node can be computed from another, and no two of them are equal, for anyone who lacks the secret. The fold takes only the largest such nodes beside the records, `O(log records.max)` of them, so the cost of a commitment is in the records it holds and in the depth of the tree, not in `records.max`. A null position holds a record's place and keeps its own mask. The root shows nothing about the record count, whether a count or a range is declared. The path of a single opened record leaf shows no padding node that relates to another, including when `records.max` is not a power of two, so it does not show where padding starts. It does show that the count is above the opened position and whether that record is null, because records fill positions from 0. Two or more openings hold the same padding node only where it stands beside both paths. A padding position can be opened only through the largest padding node that holds it, which shows that whole run of positions is padding. No part of the engine opens a leaf in this release; a later plain inclusion proof has to revisit this, and a proof that keeps its path private does not expose it.
- **The function names itself.** The leaf function is `sha256-keyed/2` (was `sha256`), and `leafFunction` in each `C1` entry says so. Internal nodes keep their tag `flux-fidelity-node/1`: they hash digests, not values. `recordVersion` stays 1, because the member that names the function was already in the record.
- **No way to form a leaf without the secret.** `leaf_preimage` and `commit_column` take the column's secret as a required argument, `leaf_secret` refuses a blinding value that is too short or one repeated byte, and `commit_state` derives the secrets from the blinding value it is given, so the commitment has no unkeyed form.
- **Published vector.** `tests/vectors/column-commitment-vectors.json` carries four columns, one of them named in decomposed form and three with a leaf count that is not a power of two, each with its blinding value, secret, masks, padding nodes, leaves and root, so another implementation can check itself, and the tests hold a reference implementation written out with `hmac` and `hashlib` alone.

## What moves

- `C1` of every committed state, and so the signed fidelity record that names it, and the evidence archive that holds the record. A state the state directory already holds takes the new commitment the next time it is checked, since its blinding value is kept: for one record set `C1` is stable from then on, as `C2` is.
- `tests/golden/telco/fidelity-record.json`: the roots of a record are now a function of a blinding value drawn fresh for each state, so they are masked in the comparison beside `C2`, and `leafFunction` stays pinned. A row in `GOLDEN-CHANGELOG.md` says so. No other file of any golden set moves.
- Not moved: `C2`, `S`, `G`, `H`, the ordinal, the commitment time, the check budget, the vault and its format, `plan.json`, `run-digest.json`, `seam-attestation.json`, `component-digests.json`, every run id and every recorded plan. `C1` is written only into the fidelity record of `ship`, which no plan and no run digest covers, so no plan-era key is needed and `KERNEL_VERSION` does not move.

## Prior art

- Certificate Transparency (Laurie, Langley and Kasper, RFC 6962; Laurie, Messeri and Stradling, RFC 9162) hashes a leaf
  and an internal node under different one-byte prefixes, and the tags `flux-fidelity-leaf` and `flux-fidelity-node`
  follow that separation. The leaf here also carries a secret and a position, which those texts do not have.
- HMAC (Krawczyk, Bellare and Canetti, RFC 2104) is the pseudorandom function the leaf secret is taken with, and NIST
  SP 800-108 (Chen, "Recommendation for key derivation using pseudorandom functions") is the standard for using it keyed
  by a key-derivation key over a label and a context, which here are the label, the column name and its length. The
  key, the blinding value, is 32 random bytes drawn once for a record set. HKDF-Expand (RFC 5869) would serve as well; the
  encoding of label and name is length-prefixed, so two columns cannot give one input.
- The hiding Merkle tree of Garimidi, Neu and Resnick ("Multiple Concurrent Proposers: Why and How", arXiv:2509.23984,
  Algorithm 1) hashes each leaf with its index and a masking value and each internal node with an identifier of its
  position, and argues binding and hiding in the random oracle model. The leaf here follows that construction, except that
  the index is inside the mask and internal nodes carry no identifier, since the position is fixed by the depth, which the
  published leaf count gives; the masking value of each leaf taken from a pseudorandom function of the
  column's secret and the leaf's index instead of drawn independently for each leaf, so it needs nothing stored per leaf. The notion of a vector
  commitment, with its binding and hiding, is that of Catalano and Fiore (PKC 2013).
- CONIKS (Melara, Blankstein, Bonneau, Freedman and Felten, USENIX Security 2015) hashes an empty node over a tree-wide
  nonce, the node's index and its depth, so no two empty nodes are equal, and its implementation (coniks-go) does the same. The nonce travels with every authentication path, so any empty node can be
  recomputed by a verifier. Here the padding node takes the same two inputs, level and index, and a secret in place of
  the public nonce, so an opened padding node cannot be recomputed without the secret. CONIKS states the aim of hiding how many entries a
  tree holds, with private indices and optional dummy entries; here records fill positions from 0 and the
  secret padding nodes are the cover.
- Ji and Chalkias (Generalized Proof of Liabilities, ACM CCS 2021, with an MIT-licensed implementation) derive each padding node from a master secret and the node's coordinates. That
  is the closest published design, and the padding node here is the same idea with the labels and widths of this
  commitment. It also scatters entries over random leaves, so that an opened leaf does not give a lower bound on the count; the dense
  fill here gives that up, since records fill positions from 0, and relies on no leaf being opened in this release.
- Micali, Rabin and Kilian (FOCS 2003) define sets whose commitment hides the size of the set altogether and binds a
  prover to one answer for every query, with commitments that need a discrete-logarithm assumption and a shared random string. The
  construction here uses only a hash and HMAC and hides the count from a verifier who holds the root and at most one
  opened record leaf; it does not bind the committer to a count, which the owner declares and which is checked elsewhere.
- Sparse Merkle trees that publish their empty nodes (Trillian and Key Transparency derive an empty hash from a public tree
  identifier and the node's path) hide nothing about how many entries they hold. Deriving the padding above the leaves
  from a secret and the level alone would give every opening the same padding node at one level, which is the pattern
  that the index in the derivation here removes.
- The open-source Merkle libraries looked at (OpenZeppelin `merkle-tree`, `merkletreejs`, `rs_merkle`, `pymerkle`, the
  iden3 sparse tree) hold no keyed or position-bound leaf; one STARK library has a random salt per leaf. `pymerkle` is
  GPL-3.0, and the tree and its leaf encoding already exist here, so nothing is taken from a library.

## Consequences

- The record count is published beside `C1` in the same document, so hiding it in the root changes nothing that leaves the boundary today; the property is for a later document that carries a range, or none.
- The blinding value has two uses that stay apart: it keys the derivation of the column secrets through HMAC, and it closes the input of `C2`. The two inputs are built differently and share no prefix, and `C2` is unchanged.
- A root can be checked only by whoever holds the state's blinding value, and a state formed again from the vault gives the same root. A verifier that does not hold the secret does not recompute `C1`; it was never an input of the check.
- A fidelity record written before this change names `sha256` and one written after names `sha256-keyed/2`. A reader of a record reads the member and does not refuse either.
- The boundary state document of ADR 0048 leaves `C1` out; when a consumer adds it, it carries the commitment as this decision defines it.
