---
title: "ADR 0044: a model proposes to a clone; the engine decides"
---

# ADR 0044: in a model-assisted clone a local model proposes bounded entries for groups of entities, every answer is recorded before any row rests on it, and replay reads the record and never calls a model

## Status

Accepted 2026-11-29. Not built yet. It amends [ADR 0004](./0004-concordia-tinytroupe-adapt-the-pattern.md) for clones:
the kernel still plays Concordia's game master, and TinyTroupe's replay cache becomes an outcome store written ahead
of use. This is the model-assisted mode, `fidelity: agentic`, on top of the deterministic clone of
[ADR 0043](./0043-a-living-clone-runs-a-world-forward-on-a-clock.md); every rule of that record holds here. The
budget window is the FLUX specification's amendment of RFC-04 in RFC-11.

## Context

**What exists.** The core has the propose-only ports (`flux_engine/api/agentic.py`), `AIGate`, which runs RFC-04's
decision per call (`FLX-4002`) and counts a skill's spend across calls (`FLX-4004`), `decisions.ndjson` bound by
`decisionsDigest`, and the refusal of `fidelity: agentic` without the `flux-engine-agentic` distribution. The FLUX
specification has `agentPolicy` and `skills`. The engine's public page says that in this mode a model proposes and
only the engine changes the world's state. Missing: the `SkillRunner`, a store of outcomes, a model client beyond a
development stub, and the clone's skills. Today `AIGate`'s count across calls would refuse a clone's second call.

**Borrow before build.** Read: Concordia (Apache-2.0) and its game master; TinyTroupe (MIT) and its cache keyed by run
state; the LLM-archetypes pattern of one call per group rather than per entity; the KL-constrained tilt that TRPO and
DPO share, whose optimum moves a distribution along an exponential family; Temporal's rule that a replay that leaves
its recorded history fails with a non-determinism error; vcrpy's record mode `none`, which "guarantees that no new
HTTP requests will be made"; caches such as LangChain's and LiteLLM's, which call the provider on a miss instead
(diverged from); structured output in llama.cpp's server and Ollama (both MIT), whose JSON Schema support differs by
provider; the method of common random numbers (Glasserman and Yao prove its variance gain only for monotone systems);
Dwork and Roth's post-processing theorem; Carlini et al. on what language models repeat from their training data.

## Decision

### 1. What a model may write

A model writes only what a person could write by hand in ADR 0043's mode: entries in the entries log, for groups of
entities, within the `open` block's bounds; and, later, pools of text for string columns. It never writes a row, a
draw, or an entity's own path. Three skills propose:

- **Scenario:** one call per cadence. It reads the aggregate state and the bundle's scenario notes and proposes
  entries.
- **Archetype:** one call per archetype per cadence. It proposes a tilt of its archetype's transition row; each entity
  still draws its own step, which keeps variety inside a group.
- **Text,** later and only once ADR 0030's text cells exist: one call per pool, per (column, group, event kind,
  window), of up to `poolSize` texts, picked per row by a draw; only for string columns ADR 0030 section 5 admits,
  with none of the labels ADR 0020 floors at `P3`, and with a declared `text` formatter, so an empty pool falls back
  to the pinned Faker.

No agent per entity in this version: calls would grow with the world, and nothing about them replays. A cadence is a
whole number of ticks, so rows do not depend on the tick size. At most `1 + K` calls run per cadence for `K`
archetypes, plus one per text pool due.

### 2. The kernel decides

- **Shape.** Schemas use only the part of JSON Schema every supported server honours: objects, enums, integers and
  required fields. Multipliers are integers in thousandths and row weights in millionths, as ADR 0043 section 6
  fixes. The engine checks ranges, sums and legality itself with `jsonschema` and its own rules; constrained decoding
  only lowers the refusal rate.
- **Influence.** Every proposed entry passes ADR 0043 section 6 exactly as a person's does: its bounds, the
  `klPerDecision` and `klPerWindow` caps with the pull-back, checked when the entry is accepted, and `from`, `author`
  and `seq` set by the kernel, `from` to the cadence's start.
- **Scope.** An archetype proposal may name only its own archetype's group, and only transition rows whose `by` is
  the columns that define that archetype; a scenario proposal may name only parameters in `open`; a proposal holds at
  most one entry per parameter and group. Any other entry is a recorded failed check. A cadence's proposals are
  accepted in canonical ordinal order, the scenario's first and then the archetypes' by ordinal, never in the order
  their calls finish, so no call can take another's share of `klPerWindow` or outrank it by `seq`.
- **Every outcome is a record:** an accepted answer, a refusal, a timeout, a transport error, a failed check, a budget
  refusal. Anything but an accepted answer leaves the law unchanged for that cadence. Nothing is asked again in this
  version: a second ask is another call, which retry libraries hide.

### 3. Budgets per window

For a clone, a skill's `tokenBudget` caps one call, as RFC-04's `min(skill, policy)` does today, and
`agentPolicy.tokenBudget` caps the sum of all skills' calls in one `budgetWindow`, renewing with the next. The window,
`budgetWindow`, is required under `fidelity: agentic` and is a whole number of ticks. `plan` sums, per window, the per-call caps of every call
scheduled in it and refuses a bundle whose window exceeds the policy's budget, so no archetype is starved by its
place in the order; it prints each window's sum, since a window in which text pools fall due can be the largest. Calls
are charged their requested tokens in canonical ordinal order, never in the order they finish, and spend is restored
from the outcome index on resume. `AIGate` never decides on its own: it passes the window's spent tokens to
`flux_spec.enforce.decide`, which from flux-spec 0.6.0 holds the window check of RFC-11's amendment to RFC-04 with its
vectors; the engine's pin on the specification, one line for every run, moves to 0.6 with the clone's first Kafka change. Every other run keeps today's count and its
`FLX-4004` behaviour.

### 4. Write ahead, then bind

- **The key** of a call is ADR 0004's: its seed path `("sim", sim_id, "agentic", skill, "subject", s, call)` (with `s`
  0 for the scenario, the archetype's ordinal for an archetype, the ordinal of (column, group, event kind) for text, and
  `call` the cadence number), the model pin (a field `SkillInvocation` gains), the prompt digest and the policy digest.
  A prompt is the canonical JSON of the state at the cadence's first instant.
- **Write ahead.** The outcome and its index entry are synced to disk before the cadence's first row is drawn. Resume
  reuses any stored outcome for a key, committed or not, and refuses when any cadence that starts at or before the
  least sink cursor has no stored outcome: regeneration never calls a model, so no row that reached a sink rests on
  an answer the clone forgot or asked for again.
- **Bind.** Each tick's leaf binds, for every call due at it, the key, the model pin, the outcome's digest, the kernel's
  verdict (accepted, pulled back, refused or fallback) and `produced`, the digest of what the call produced, and the tick's
  `decisions`, the digest of its decision records: RFC-11's leaf fields.
- **Replay never calls a model.** `clone replay` re-runs `AIGate.call` against the stored outcomes, so
  `decisions.ndjson` comes out byte for byte; replayed flags, tokens and times go to a versioned sidecar outside every
  digest. A missing or mismatched outcome refuses the replay, naming the tick and the skill.
- **A live rerun is a new clone,** with ADR 0043's nonce in its id: no hosted or local server promises equal answers,
  so two live runs are two worlds and never share a transaction id.
- Templates and schemas are stored by digest with the clone, so upgrading the package does not end a recorded clone.

### 5. The outcome store

The outcome store is an artefact store of [ADR 0040](./0040-an-artefact-store-read-by-size-then-digest.md) at
`outcomes/` in the clone directory, read by size and then digest like any other. It holds the bytes each server
returned, as received, or a typed record of a non-answer holding its kind and reason and never an elapsed or a wall
time, since a leaf binds it. `outcomes.ndjson` maps each key to its outcome's descriptor, the model's identity, and the
tokens requested and used. A checkpoint's header states how many outcomes the index held at its tick ([ADR 0043](./0043-a-living-clone-runs-a-world-forward-on-a-clock.md)
section 4), and resume refuses an index that holds fewer; the index itself stays in `outcomes.ndjson`. `fluxsim clone outcomes export | import` copies both, so a
clone replays elsewhere offline. The index is not a bound document, so its trust rests on the head, the third kind of
binding ADR 0040 section 3 names: each outcome's digest is bound into its tick's leaf, a replay that reads an outcome
whose digest differs from its leaf's is refused, and across a trust boundary the head comes from a channel the reader
trusts. That holds for every outcome a recorded leaf binds. An outcome reused on resume for a cadence no leaf binds
yet is trusted as a checkpoint is ([ADR 0043](./0043-a-living-clone-runs-a-world-forward-on-a-clock.md) section 4),
and `clone resume --from genesis` reuses no such outcome. Both kinds of outcome, the bytes a server returned and the typed non-answer record, use ADR 0040's JSON record type:
the store checks their size and digest and hands the bytes to `flux-engine-agentic`, which parses them with the
standard library under its own bounds, so the core holds no reader of an answer and nothing registers one. Scenario
notes use ADR 0040's `text/markdown` row.

### 6. The twin

The seed root hashes `H`, which covers the contract, the emit, its extension entry and its columns, not `fidelity`,
`agentPolicy` or `skills`. Both modes therefore draw from the same roots. This mode adds no draw to an entity's paths:
tilted transitions and re-timed versions use ADR 0043's addresses, arrivals use its envelope, and a text pick gets its
own path, `("sim", sim_id, "gen", exposeId, "textPick", column, kind, entity, version)`, kept out of the seed-path
ledger. With every proposal refused, each tick's stream digests equal the deterministic mode's. With proposals accepted,
`fluxsim clone diff A B` aligns events by entity, version and kind and names the decision behind each difference. The
twin attributes differences; it promises no variance reduction.

### 7. Where the model runs, and the loopback trust assumption

- **No third-party code in the call path in this version.** The package's own client sends one `POST` to the
  OpenAI-compatible chat route of one endpoint. The body is the engine-built bytes, checked against the prompt digest
  before they are sent; redirects are not followed; proxy settings from the environment are ignored; the response is
  capped at 16 MiB, ADR 0040 section 5's record cap, and an over-cap response is recorded as a transport error with
  reason `responseTooLarge`; the whole exchange has one deadline rather than a timeout per read, and the response is stored as
  received.
- **Loopback only:** the endpoint is a literal loopback address, `127.0.0.1` or `[::1]`, with a port. A host name,
  `localhost` included, is refused, so name resolution cannot move the endpoint. The URL is parsed once and the
  client connects to the address it checked; userinfo, a zone id and an IPv4-mapped form such as
  `::ffff:127.0.0.1` are refused. FLUX ships no model. Where the server
  takes an API key (llama.cpp's server does), the client sends one read from the environment. It authenticates the
  engine to the server, never the server to the engine: a process holding the port receives it, so it must be a key
  used for nothing else. The client records the model identity the server reports, which the server attests itself. Hosted endpoints come later, through an allowlist with a pinned certificate, and third-party
  adapters later still, inside ADR 0042's sandbox and talking to the engine over its pipes only.
- **The loopback trust assumption, stated:** any process on the machine that holds the port can answer in the
  server's place. Such a process can steer only proposals, and only within the bounds, the caps and the budget the
  bundle declares; every answer it gives is recorded and bound into a leaf, so it cannot change a replay; and it sees
  the prompts, which hold the contract, synthetic aggregates and, for the scenario skill, the scenario notes, and any
  key sent. `EVIDENCE.md` states the assumption and the
  model identity the server reported.
- **Loading** follows ADR 0032 section 3: the person's word (`--allow-skill NAME`), one entry point, an origin listed in
  `RECORD`.

### 8. Privacy

- **Prompts** hold the contract and aggregates of the clone's own synthetic state: counts by archetype, state and
  event, and the transition shares the clone produced. Only the scenario skill reads the scenario notes. No row,
  identifier, key or profile statistic reaches a prompt.
- **The grade stays the profile's.** A model that sees only that computes from the profile's output alone: for a
  profile graded `P3`, this is the post-processing theorem; for `P1`, the same reasoning without a formal guarantee.
- **Its one assumption, stated:** the model has no other route to the records: not trained or tuned on them, no
  retrieval, no tools. The engine cannot check that, so it never raises a grade for it. Every allowed model needs a
  digest in `agentPolicy.allowedModels`, `EVIDENCE.md`'s privacy section states the assumption, and a model declared as
  trained on the records is refused in this version.
- **Author input.** Scenario notes and a person's entries are the author's input, as an overlay is (ADR 0030 section
  7): named by digest in `EVIDENCE.md` and outside the grade. Scenario notes are inline text in the Simulation or a
  `text/markdown` blob of the bundle's store, cited by a descriptor, so `inputDigest` binds them; they stay out of every
  text prompt.
- **Text,** when pools come: a pool text longer than its column allows, not NFC, holding control characters, shaped
  like an email address, a phone number, a URL the column does not allow or a digit run that passes a Luhn check, or
  copying a run of 8 words from a prompt input, is refused and leaves the pool.

### 9. Verify

Each window is scored against the law in force, as ADR 0043 section 8 says, with the window's divergence against
`klPerWindow` and the twin's summary: the share of entities whose path differs from the deterministic mode's. The
enforced lines hold whatever a model proposes. A model sets bounded group-level inputs only, since raw model answers
show order and label bias and move with a prompt's wording.

### 10. Packaging

The mode lives in `flux-engine-agentic`, a distribution of its own kept in this repository under
`packages/flux-engine-agentic/`. `pip uninstall flux-engine-agentic` leaves the core suite green and makes
`fidelity: agentic` a refusal again, and a test holds both.

## Threat model

The four steps of OWASP's Threat Modeling Cheat Sheet (CC BY-SA 4.0): decompose the application, identify and rank
threats with Microsoft's STRIDE categories as prompts, mitigate, then review and validate.

**1. Decompose.** Principals: the bundle's author and the scenario notes' author; the person who runs the clone; the
model server on loopback, and any process that could hold its port; the records' owner, whose records the model must
never see. Assets: the records behind the profile; the law in force; replayability; the grade. Flows: synthetic
aggregates into prompts; answers into the outcome store and then into checked entries; outcomes into leaves; leaves
into replay. Trust boundaries: the engine against the model server, the answer against the kernel's checks, and the
outcome store against the leaves that bind it.

**2 and 3. Threats and mitigations.**

| # | STRIDE | Threat | Mitigation | Test that checks it |
|---|---|---|---|---|
| M1 | Tampering | Prompt injection through bundle text or scenario notes steers the world | a model's only output is a checked proposal: schema, bounds, the cap and pull-back, `from` set by the kernel; the client reaches one route | a fuzzing stub with 10,000 hostile answers: none passes a check it should fail, none backdates an entry, no enforced line fails |
| M2 | Information disclosure | Records reach a prompt | prompts are built from the contract and synthetic aggregates only, never from a profile statistic, a row or a key | canaries placed in the bundle's profile statistics (a marker transition weight, count or rate) and in Simulation fields outside the contract never appear in a prompt; a prompt builder that serialises the bundle fails the test |
| M3 | Information disclosure | Memorised or author text reaches a pool | notes kept out of text prompts; the text checks of section 8 | canaries in scenario notes never appear in a pool text |
| M4 | Repudiation | A row rests on an answer nobody recorded | outcomes written ahead and bound into leaves; resume refuses when any cadence that starts at or before the least sink cursor has no stored outcome, and regeneration never calls a model | 100 `kill -9` trials of a paced clone against a stub that answers differently on every call: no record reaches a sink built on an unrecorded answer, and resume reaches the same head; a clone directory restored from a backup older than the sink cursor is refused |
| M5 | Spoofing, Information disclosure | Another process holds the loopback port, answers, and reads the prompts and any key sent | the stated assumption, which names what such a process sees; any key sent is one used for nothing else; the reported model identity recorded; every answer bounded and recorded | a squatter stub answering hostile proposals: nothing passes the bounds, and the evidence names the identity it reported; a canary key set in the environment never appears in the outcome store, `EVIDENCE.md`, a log line or an error message |
| M6 | Spoofing | The endpoint moved off the machine: a host name, a redirect, a proxy, DNS rebinding | literal loopback addresses only; no redirects; environment proxies ignored | endpoint tests for each; the socket-blocked suite |
| M7 | Denial of service | A slow, endless or huge answer; a spent budget | the response cap; a timeout recorded as an outcome; `--behind fail`; the window budget, checked at `plan` | cap, timeout and window-budget tests; an over-cap response recorded as a transport error; `--behind fail` stops a clone whose model call makes a tick a whole tick late |
| M8 | Elevation of privilege | Third-party code in the call path forges an answer or a token count | the package's own client on the standard library; later adapters only inside ADR 0042's sandbox | an import-linter forbidden contract over every third-party distribution in the lock file, for the client's modules |
| M9 | Tampering | The outcome store changed after the fact | ADR 0040's reads; leaves bind each outcome's digest; replay refuses a mismatch | a changed outcome and a deleted one each refuse replay at their tick |
| M10 | Information disclosure | A model trained on the records leaks them | the stated assumption; a model digest required, which the engine cannot check against the weights the server runs, and a reported identity the server attests itself, both stated in the evidence; a declaration of training on the records refused | the refusal test; the evidence test for the assumption |
| M11 | Tampering | Two live runs mixed in one topic | ADR 0043's nonce in the clone id | two live clones of one bundle get two ids |
| M12 | Elevation of privilege | One skill's call acts beyond its skill: an archetype proposing for other groups or parameters, or filling the window before the others | the scope rule of section 2; proposals accepted in canonical ordinal order | an archetype stub proposing for every group and parameter: each entry outside its scope is a recorded failed check; the law in force is the same for every finishing order |
| M13 | Spoofing, Repudiation | An answer planted in the outcome store for a cadence no leaf binds yet is used on resume with no call, then bound | the checkpoint trust assumption, as section 5 states; `resume --from genesis` reuses no unbound outcome | a planted outcome for an unbound cadence: `resume --from genesis` does not reuse it |

What stays outside: a model that was trained on the records while declared otherwise. The engine cannot see training,
so the evidence states the assumption and never infers it.

**4. Review and validate.** Each change that builds a part of this record maps the rows it touches to their tests in
its description and is reviewed against this table before it merges.

## Consequences

- A model-assisted clone replays byte for byte and offline from its outcome store, and a rerun with live calls is a new
  clone.
- Losing the outcome store loses replay, though not the rows already sent; a checkpoint states how many outcomes it held, and
  the store can be exported.
- The grade rests on the owner's word about the model, and the evidence says so.
- A slow model delays a tick and never reorders one.
- Model licences are the user's to honour; FLUX ships no model.

## What would change this decision

- A server that promises equal answers for equal requests: a live rerun could then keep its clone's identity.
- Hosted endpoints: an allowlist with pinned certificates, in an amendment.
- An agent per entity for small worlds: a cost bound and a replay design of their own.
