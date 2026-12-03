# Privacy statement: normative specification (format 1-0-0)

A privacy statement says, in a form a third party can check without trusting the producer, what privacy guarantee
stands behind a released profile or a bundle made from one: the unit of privacy, the loss, the mechanisms, the
accounting, the policy it was made under, and the results of any empirical checks. It is an
[in-toto Statement](https://github.com/in-toto/attestation/blob/main/spec/v1/statement.md) whose predicate this page
defines, so it is signed and carried the way other attestations are (a DSSE envelope, a Sigstore bundle) and read by
the tools that read them.

Two producers write one:

- the profiler that makes a release writes a **release statement**, about the profile and, under a formal guarantee,
  the owner's record of the release;
- `fluxsim` writes a **bundle statement**, about a bundle and its plan, which rest on a release.

A reader checks a statement by the rules of section 5. It is data about digests and arithmetic: it carries no record,
no value of the data and no secret.

The schema is [`privacy-statement-1-0.schema.json`](./privacy-statement-1-0.schema.json), and
[`privacy-statement-1-0-example.json`](./privacy-statement-1-0-example.json) is a release statement for a garden, and
[`privacy-statement-1-0-output-checked-example.json`](./privacy-statement-1-0-output-checked-example.json) is the
statement of an output-checked release of the same garden.

## 1. The Statement

| Key | Holds |
|---|---|
| `_type` | `https://in-toto.io/Statement/v1`. |
| `subject` | The artefacts the statement is about: two, or the profile alone for an output-checked release (section 2). |
| `predicateType` | `https://agenticstiger.github.io/flux/engine/spec/privacy-statement/1-0-0`. Any other string is not this format. |
| `predicate` | The privacy predicate (section 3). Required. |

A statement is a JSON document in UTF-8, at most 1 MiB. Field names follow in-toto's conventions: lowerCamelCase,
except inside a ledger event (section 3.4), which keeps dp-accounting's names. Every number of the predicate is a
decimal string with no exponent, as a profile writes one (PROFILE-SPEC.md section 1), except the whole numbers that
count, which are JSON integers. The one exception is the ledger's numbers: the numbers inside a ledger event, an
entry's `stated` and a count of a self-composed event are written as the ledger writes them (ADR 0041), so an
exponent is allowed there (`1e-5`) and a count is a string.

**Order and bounds.** A name order is Unicode code point order. The schema sets these bounds: at most 256 audits, 64
`nonDp.checks`, 64 `leavesOut` texts, 1,024 ledger entries and 1,024 `relationships`; a `groupSize` and a
`maxChildren` are whole numbers from 1 to 2^53-1 (9007199254740991). Every text is 1 to 256 characters with no control
character. The name of a ledger unit (`expose` and each of `relationships`, in `ledger.unit` and in an entry's `unit`) is
1 to 512 characters with no control character. Every pattern of the schema matches the whole string: a reader that
uses a regular-expression search must anchor at both ends and accept no trailing newline. A reader refuses a statement
that breaks a bound, an order or a uniqueness rule of this page (section 5).

## 2. Subjects

Each subject is an in-toto resource descriptor with a `name` and a `digest`. The `name` is a role, from a closed set,
and each role appears at most once. The `digest` holds one key, `sha256`, with 64 lowercase hexadecimal digits.

| Role | In a | The `sha256` is |
|---|---|---|
| `profile` | release statement (required) | of the bytes of the profile document as written |
| `releaseRecord` | release statement with `formalDp: true` (required) | of the bytes of the owner's record of the release as written |
| `bundle` | bundle statement (required) | the hexadecimal part of the bundle's `inputDigest` (ADR 0006) |
| `plan` | bundle statement (required) | the hexadecimal part of the plan's digest |

A subject object is closed: it holds `name` and `digest` and nothing else, so no `uri` and no `annotations`. That is
stricter than in-toto allows, on purpose: a field this format does not define is a field a reader would ignore.

A release statement with `formalDp: true` holds exactly `profile` and `releaseRecord`. A release statement with
`formalDp: false` holds `profile` alone: an output-checked release writes no record of the release, so there is no
record to name. A bundle statement holds exactly `bundle` and `plan`.
The owner's record of a release is the owner's: the statement names its digest so that the owner can show, later and
to whom it chooses, that the record it holds is the one the release was made from. The digest of a record says
nothing about the records it was made from.

## 3. The predicate

| Key | Required | Holds |
|---|---|---|
| `statementOf` | yes | `release` or `bundle`: whether the statement holds a release's subjects or a bundle's (section 2). |
| `producer` | yes | `{ name, version }`: the program that wrote the statement, each a string of at most 256 characters. |
| `issuedAt` | yes | When it was written: RFC 3339 in UTC, ending in `Z`, to the second. A reader refuses a date that does not exist (the 30th of February, a 24th hour). |
| `release` | yes | The release the subjects rest on (section 3.1). |
| `formalDp` | yes | `true` when the release is differentially private and its noise bounds what the statement covers; `false` for an output-checked release (section 3.3). |
| `conversion` | with `formalDp` | The loss as an epsilon at a delta, and how it was converted (section 3.2). |
| `mechanisms` | with `formalDp` | The noise mechanisms the release used, each once, in name order (section 1): `discreteGaussian`, `gaussian`, `laplace`. |
| `nonDp` | without `formalDp` | What stands in for a guarantee in an output-checked release (section 3.3). |
| `ledger` | in a bundle statement with `formalDp` | The ledger of the records the bundle rests on (section 3.4). |
| `policy` | no | The privacy policy the release or the bundle was checked against (section 3.5). |
| `audits` | no | Empirical checks run where the records live, each with its threshold (section 3.6). |

An unknown key is refused, here and in every object below. In a release statement `ledger` is optional: a profiler
that keeps a ledger of the records across its releases may state it.

### 3.1 `release`

| Key | Required | Holds |
|---|---|---|
| `digest` | yes | The profile's digest, `jcs-document` (PROFILE-SPEC.md section 1): `sha256:` and 64 lowercase hexadecimal digits. It is the `release` of the profile's ledger entry (ADR 0041). |
| `profileFormat` | yes | The format the profile names, such as `1-6-0`. |
| `privacy` | with `formalDp` | The profile's `privacy` block as it is written in the profile (PROFILE-SPEC.md section 3a): `measure`, `privacyLoss`, `privacyUnit` and, when the profile states them, `publicStructure`, `records`, `covers` and `leavesOut`. |

A statement copies the block and never restates it in other words, so a reader compares the two byte for byte after
canonicalisation (JCS, RFC 8785). In a bundle statement `release` is the profile the bundle pins.

### 3.2 `conversion`

| Key | Holds |
|---|---|
| `epsilon` | The loss as an epsilon, at `delta`. |
| `delta` | The delta, below one: above zero, or exactly `0` when the method is `stated` (pure DP, stated as approximate DP with delta 0). |
| `method` | `zcdpClosedForm`, `flux-ledger/1` or `stated`. |

The method follows the release's measure and whether the statement holds a `ledger`:

- A statement under `zeroConcentratedDP` that holds a `ledger` uses `flux-ledger/1`, and its `epsilon` and `delta`
  equal `ledger.total`'s. A statement under `zeroConcentratedDP` without a ledger uses `zcdpClosedForm`.
- A statement under `approximateDP` uses `stated`, with or without a ledger. When it holds a ledger, the ledger's total
  is reported apart, after the stated loss.
- `flux-ledger/1` needs a `ledger`.

The methods are:

- `zcdpClosedForm` is `rho + 2 sqrt(rho ln(1/delta))` for one release stated under zero-concentrated DP (Bun and
  Steinke 2016, Proposition 1.3), rounded up.
- `flux-ledger/1` is the ledger's one conversion (ADR 0041 section 3), of the ledger's full-cover total.
- `stated` is for a release made under approximate DP: its own epsilon and delta, unconverted, equal to
  `release.privacy.privacyLoss`. A release under pure DP is stated this way, with delta `0`, written exactly `0`.

`conversion.epsilon` and `ledger.total.epsilon` are decimals above zero, which the schema checks. The reader checks
that `rho` and the `epsilon` of `privacyLoss` are above zero.

The conversion is information. The guarantee is the loss in the release's own measure (`release.privacy.privacyLoss`,
or the ledger's total). A reader computes the figure the method gives, rounds it up to the number of decimal places
the statement writes, and refuses a statement whose `conversion.epsilon` is below that; it does the same for
`ledger.total.epsilon`. With `zcdpClosedForm` or `flux-ledger/1` a `conversion.delta` above 0.000001 is refused. With
`stated` the reader reports the delta first, and flags one above 0.000001.

### 3.3 `formalDp` and `nonDp`

A statement with `formalDp: true` holds `release.privacy`, `conversion` and `mechanisms`, and no `nonDp`. Its
`release.privacy.covers` is required: the cover must be stated, so a profile of format 1-6-0 or later. It is `full` or
`partial` as the profile says; a partial cover is stated as it is, with what it leaves out, and is never described as
a guarantee of the whole release. A reader that finds `release.privacy.publicStructure` absent or false reports
"structure not shown to be public" beside the guarantee.

A statement with `formalDp: false` holds `nonDp`, with its `optIn`, and none of `release.privacy`, `conversion`,
`mechanisms` or `ledger`; as a release statement it names the profile alone (section 2). It says that no formal
guarantee stands behind the release, and why one was published anyway:

| Key | Holds |
|---|---|
| `optIn` | The name of the owner's explicit choice that allowed the release without differential privacy, as its producer spells it (a command-line flag, say). Required. |
| `checks` | The output checks the release passed instead, each a name of at most 256 characters, at least one, in name order. |

A reader reports such a statement as "no formal guarantee", with the opt-in, and never as private.

### 3.4 `ledger`

The account of every release of the same records that the subjects rest on, as ADR 0041 composes it.

| Key | Holds |
|---|---|
| `version` | `flux-ledger/1`. |
| `accountant` | `{ name, version }`: the program that composed the entries. |
| `unit` | The ledger's unit of privacy: `{ expose, relationships }` (ADR 0041 section 5), `relationships` a list of names in the order they are followed, possibly empty. A relationship of a ledger unit is named by its child table, so the list is the child tables of `privacyUnit.follows`, in the order `follows` lists them. |
| `entries` | Each release's account, at least one and at most 1 024: `release` (a digest, as in section 3.1), `event`, `covers` (`full` or `partial`), `leavesOut` with a partial cover, `unit`, and optionally `groupSize` (the public bound `k` of an entry at a finer unit, a JSON integer) and `stated` (`{ epsilon, delta }`, what the release states). `event` is one of the events of ADR 0041 section 2, written with dp-accounting's class name in `class_name` and its field names. |
| `total` | The full-cover total: `{ epsilon, delta, deltaConverted }` (below). |
| `complete` | `false` exactly when an entry covers only part of its release: no total then bounds every release of these records. `true` exactly when every entry covers in full. |

`total.epsilon` is the epsilon at the ledger's delta. `total.deltaConverted` is ADR 0041's `delta_c`, the part of that
delta the one conversion used: exactly `total.delta` less the deltas of the approximate-DP parts, as the ledger computes
it (ADR 0041 section 4). `total.delta` is the ledger's delta, above 0 and at most 0.000001.

A `ledger.entries[].event` is one of the eight dp-accounting classes of ADR 0041 section 2. The schema checks its
shape: each class has its required and optional fields and no others, nested events sit under `event` or `events`,
numbers are decimal strings and a count is a whole number of at least 1 as a string. The ledger's own reader
(`flux_engine.governance.ledger.parse_event`) checks the values: a parameter above zero where it must be, `xi` zero,
a sampling probability in (0, 1], nesting and size.

The release of section 3.1 is one of the entries. Its event is `ZCDpEvent` with `rho` equal to
`release.privacy.privacyLoss.rho` when the measure is `zeroConcentratedDP`, and `EpsilonDeltaDpEvent` with the profile's
`epsilon` and `delta` when it is `approximateDP` (ADR 0041 section 2 allows that event for a release whose parts its own
format checks against a mechanism, as `flux_stats.noise` checks a profile's parts). A reader recomputes `total` from the
entries that cover in full, with the ledger's own composition at `total.delta` and `ledger.unit` (ADR 0041 sections 3
and 4; `flux_engine.governance.ledger.compose`), and refuses a statement whose `total.epsilon` is below the recomputed
one, rounded up to the places the statement writes, or whose `deltaConverted` differs from the recomputed one.

### 3.5 `policy`

| Key | Holds |
|---|---|
| `contract` | The contract's `jcs-document` digest, `sha256:` and 64 lowercase hexadecimal digits. |
| `block` | The `jcs-document` digest of the contract's privacy policy block, as the contract format defines it. |
| `result` | `met`: the producer checked the release, or the bundle, against the policy and it held. A producer that finds a policy broken refuses and writes no statement, so no other value is defined. |

### 3.6 `audits`

Each entry is one empirical check, run where the records live, so a holdout never leaves them:

| Key | Holds |
|---|---|
| `name` | A name of at most 256 characters, used once in the list; the list is in name order. |
| `tool` | `{ name, version }`: the program that ran it. |
| `metric` | What it measured, a name of at most 256 characters. |
| `value` | The measured value. |
| `threshold` | The value it is compared with. |
| `passesWhen` | `atMost` or `atLeast`: the comparison of `value` with `threshold` that passes. When the policy sets a threshold for the check, the audit's threshold is no weaker than the policy's (section 5). |
| `result` | `passed` or `failed`. A reader recomputes it from `value`, `threshold` and `passesWhen`, and refuses a statement where the two disagree. |

A failed check is stated, never dropped: a statement lists every check its producer ran. An audit is evidence beside
the guarantee and never in place of it; a statement with `formalDp: false` and passed audits is still reported as
having no formal guarantee.

## 4. What a statement never holds

No record, no value of the data, no count that depends on the records (a row count, a number of units, a number of
rows dropped), no seed and no key. Every figure in it is either a public choice (the loss, the delta, the threshold),
a value computed from the release's published numbers, or an audit's result, which its producer publishes knowing it
depends on the records.

## 5. Checking a statement

A reader refuses the statement, naming what failed, when any of these holds:

1. Its signature does not verify against the key or identity the reader trusts. Verification needs no network: a
   Sigstore bundle carries what it needs.
2. Its `_type` or `predicateType` is not the one of section 1, or it does not validate against the schema.
3. A subject's digest is not the digest of the artefact the reader holds in that role.
4. `release.digest` is not the digest of the profile the reader holds, `release.privacy` is not that profile's
   `privacy` block, `mechanisms` differ from the set of mechanisms the profile's `noise` blocks name, or
   `release.profileFormat` is not the format the profile's `_schemaURL` names.
5. `conversion.epsilon` is below the figure its `method` gives, rounded up to the places the statement writes;
   `ledger.total.epsilon` is below the epsilon of the ledger's own composition of the full-cover entries at
   `total.delta` and `ledger.unit`, rounded up in the same way; `ledger.total.deltaConverted` differs from that
   result's `delta_c`; or an audit's `result` disagrees with its comparison.
6. The policy it names is not the contract's, the release breaks it, or an audit's threshold is weaker than the
   threshold the policy sets for that check.
7. A statement that holds a ledger, a release statement or a bundle statement, has a ledger that does not hold exactly
   one entry whose `release` equals `release.digest`; that entry's `covers` or `leavesOut` differ from
   `release.privacy`'s; its event is not the one section 3.4 defines; its `unit` is not equal to `ledger.unit`; or it
   holds a `groupSize`. In a bundle statement, a refusal also holds when the bundle does not pin the profile
   `release.digest` names.
8. `ledger.unit.expose` is not `release.privacy.privacyUnit.expose`, or `ledger.unit.relationships` are not the child
   tables of `privacyUnit.follows`, in the order `follows` lists them (section 3.4).
9. `ledger.complete` is not what the entries say: it is `false` exactly when an entry is partial.
10. The method is `flux-ledger/1` and `conversion.epsilon` or `conversion.delta` differ from `ledger.total`'s.
11. A `conversion.delta` is above 0.000001 under `zcdpClosedForm` or `flux-ledger/1`; a `ledger.total.delta` is above
    0.000001 whenever a ledger is present; or the measure, the ledger and the method do not agree (section 3.2).
12. An `audits` list, a `mechanisms` list or a `nonDp.checks` list is not in name order, or an audit name or a mechanism
    is repeated; or a bound of section 1 is broken.
13. The loss in `release.privacy.privacyLoss` is not in the measure `release.privacy.measure` names, or, under `stated`,
    `conversion` is not equal to it.
14. A ledger event is one the ledger's reader refuses (`flux_engine.governance.ledger.parse_event`): an unknown class
    or field, nesting deeper than 8, more nodes than it allows, or a number it refuses.

A statement that passes is reported with its guarantee in the release's own measure first, then the conversion, the
cover, the ledger's total and what it leaves out (ADR 0041 section 10), the policy, and the audits, each with its
threshold. Unverifiable is refused, never reported as passed.

## 6. Compatibility

The format is named by `predicateType`. A later minor version only adds optional keys and roles, and names its own
URI; a reader of 1-0-0 refuses a statement that names another version, since it would otherwise ignore what it does
not know. A major version may change what a key means.

## 7. Prior art

- The in-toto attestation framework (Apache-2.0): the Statement, its subjects as resource descriptors and digest sets,
  a predicate named by a URI, lowerCamelCase fields and RFC 3339 timestamps. No vetted predicate states a privacy
  guarantee, so this one is defined here, under this project's own URI.
- SLSA Provenance v1: a major version in the predicate type, and resource descriptors for what an artefact rests on.
- Sigstore cosign (Apache-2.0): DSSE signing and a bundle that verifies offline.
- dp-accounting (Apache-2.0): the names of the ledger's events.
- OpenDP: the names of the measures and of the unit, as a profile already uses them.
