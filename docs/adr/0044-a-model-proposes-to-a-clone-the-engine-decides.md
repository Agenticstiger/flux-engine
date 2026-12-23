---
title: "ADR 0044: a model proposes to a clone; the engine decides"
---

# ADR 0044: in a model-assisted clone a local model proposes bounded entries for groups of entities, every answer is recorded before any row rests on it, and replay reads the record and never calls a model

## Status

Accepted 2026-11-29. Partly built: the client for a model server on a loopback address and the check a server passes before a clone starts (see the amendment of 2026-12-17), the skill runner and the outcome store (see the amendment of 2026-12-22), the scenario and archetype skills (see the second amendment of 2026-12-22), and the folder that moves a clone's outcomes (see the amendment of 2026-12-23); the text skill and the command line are not. It amends [ADR 0004](./0004-concordia-tinytroupe-adapt-the-pattern.md) for clones:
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

## Amendment of 2026-12-17: the client, and the check a server passes before a clone starts

- **What is built.** The client of section 7, in `flux-engine-agentic` (`flux_engine_agentic.client` and
  `flux_engine_agentic.chat`), and the conformance check below. The skill runner, the outcome store and the skills are
  not built, so `fidelity: agentic` stays refused and nothing calls the client yet.
- **A schema on every call.** A request cannot be built without one. It is RFC 8785 canonical JSON: the two messages,
  `response_format` of type `json_schema` with the schema and `strict` set, `max_tokens`, `temperature` 0, a seed and
  `stream` false. `strict` is never relied on. A small instruction-tuned model asked for JSON without a schema wraps it
  in a code fence, so none of its answers parse, while with one its answers parse and pass the engine's checks:
  constrained decoding is what makes the mode work at all, not only a way to lower the refusal rate.
- **The vocabulary of section 2, as a check.** Every node has a `type` of `object`, `string` or `integer`. An object
  lists its `properties`, sets `additionalProperties` to `false` and may name `required` properties it lists. A string
  or an integer may have an `enum` of distinct values of its type, and an integer may have whole-number `minimum` and
  `maximum` in order, which its enum values keep within: a server that drops a range only raises the refusal rate,
  since the engine checks ranges itself. Integers are whole numbers within 2^53. `title` and `description`, text of at
  most 1000 characters, may annotate any node. Anything else, an array, `$ref`, `oneOf`, `pattern` or `format` among
  them, and any schema no answer could satisfy, is refused (`FLX-4118`).
- **The prompt digest.** Section 4's prompt digest is taken over the request's bytes, which carry the state's
  canonical JSON as the user's message together with the template, the schema, the model name, the token budget and
  the seed, so a change to any of them is a different key. It is a `raw-bytes` digest, and the client refuses to send
  bytes that do not hash to the digest the call names.
- **The check at start.** Servers differ, and one that takes `response_format` and ignores it fails without a word.
  Before a clone asks a server anything, `check_conformance` sends it two fixed requests, each with a schema and a
  prompt that asks for prose and names none of the values the schema allows: one string enum, and two required fields,
  an enum of strings and an enum of integers. A server that holds the model to the schema can only answer with a
  document that matches it. A server is refused (`FLX-4117`) when a request gets no answer, when a reply is not one
  readable chat completion, when an answer is prose, sits in a code fence or is not one whole JSON document, when it is
  JSON that breaks the schema, or when the two answers name different models. The message names the case and quotes
  nothing the server said. The two requests are fixed bytes, pinned by digest in the tests.
- **What a pass shows.** That the server constrains the model to a schema's types, enums and required fields; not that
  it honours every keyword, which is one more reason the engine checks ranges, sums, scope and unknown members itself.
  The check is of an honest server, not a defence: a process that holds the port can tell the fixed requests apart and
  pass, which is section 7's loopback trust assumption, and every later answer still passes the engine's checks or
  changes nothing. The identity it reports is the model name the server put in its answers, the server's own claim; it
  is not compared with the name the request asked for, since servers report names in their own ways.
- **Outcomes of a call.** A call returns the server's bytes exactly as received, or a typed non-answer of two kinds.
  `timeout` has the reason `deadline`. `transportError` has one of `connectFailed`, `connectionLost`,
  `incompleteResponse`, `malformedResponse`, `redirect`, `responseTooLarge`, or `http` and the status when it is not 200.
  The record is RFC 8785 canonical JSON of the kind and the reason alone, and holds no message the server sent, no
  address and no time. A reply must say where its body ends, with one `Content-Length` or plain `chunked` coding, so a
  body cut short is never taken for a whole one; an unframed reply, two framings, two lengths and a content coding are a
  `malformedResponse`. A server that answers an error before it has read the request may be recorded as
  `connectionLost` rather than by its status; either way it is a non-answer. A model's own refusal, a failed check and
  a budget refusal are the runner's records, made from the stored bytes or before the call.
- **Reading an answer.** Live or on replay, by the same function, under bounds of its own: at most 16 MiB; at most
  65,536 values, counted in one pass before anything is parsed (every string, comma and opening bracket or brace
  counts, and the walk stops at a string that does not close), since a parsed value costs far more memory than its
  bytes, and a count that rescanned the text could be made to run for hours; one JSON
  object with exactly one choice and a printable model name; no repeated key, `NaN`, `Infinity`, number too large for a
  double or lone surrogate; nesting no deeper than 32. An answer's message is one JSON document and nothing else.
- **Budget and deadline.** A call's token budget is its `max_tokens`, from 1 to 65536, which caps what the model writes.
  An answer cut at the budget (`finish_reason` `length`) is not one whole document, fails the checks and changes
  nothing. The runner refuses a call whose window budget is spent before it builds a request; `FLX-4118` is for a
  request that could never be sent. The deadline covers the whole exchange, connecting and sending and reading, and
  defaults to 30 seconds, with 120 seconds for each request of the check, which may wait for a server to load its
  model. A runner gives a call the time its cadence has left.
- **The address and the key.** An `Endpoint` checks the loopback rule itself, and the client checks it again, so a
  record built without `parse_endpoint` cannot carry a name or another address. `ModelClient.from_environment` reads
  the key section 7 sends from `FLUX_MODEL_API_KEY`; it goes in the `Authorization` header and nowhere else, not in a
  record, a message or a representation. A key with a space or a character that is not printable ASCII is refused
  unquoted.
- **Threat model rows this builds.** In part, M5: the key never reaches a record, a representation or an error, and
  the reported identity is kept; the outcome store and `EVIDENCE.md` parts come with them. M6 in full: literal
  addresses, no redirect, no environment proxy, no name resolved. In part, M7: the response cap, the value bound, the
  one deadline and the timeout record; `--behind fail` and the window budget come with the runner. M8: the package's
  own import test, which reads every module and allows the standard library, the engine, flux-stats and the package
  alone, stands in for the forbidden import contract the row names, and is stricter. The tests are in
  `packages/flux-engine-agentic/tests`: `test_client.py`, `test_chat.py`, `test_conformance.py`, `test_endpoint.py`
  and `test_no_network_but_loopback.py`.

## Amendment of 2026-12-22: the skill runner and the outcome store

- **What is built.** The outcome store of section 5 (`flux_engine_agentic.outcomes`), the skill runner
  (`flux_engine_agentic.runner`) and the driver that asks it for each tick's calls
  (`flux_engine_agentic.driver`), with the clone's side of section 4: a model-assisted clone's leaves
  bind its calls, its checkpoints count its outcomes, and a replay, a resume and a regeneration read
  the stored outcomes and never ask a model. The core holds one hook, `flux_engine.clone.calls.CadenceDriver`,
  which the library functions `start_clone`, `step_clone`, `resume_clone` and `replay_clone` take as
  `agentic`; the core never imports the package. The skills of section 1 and the acceptance of their
  proposals into the entries log are not built, no command line passes a driver, and `fidelity: agentic`
  stays refused there.
- **Not the reserved port.** `flux_engine.api` is unchanged, and its `SkillRunner` port stays reserved: its
  `run` returns a text `SkillProposal`, which cannot carry the bytes a server returned or the typed record
  of a call that got no answer. A port of the right shape is a later change of that API.
- **The key and the index.** A call's key is section 4's: its seed path, the model pin, the prompt
  digest (of the chat request's bytes, as the amendment of 2026-12-17 fixes it) and the policy digest, which is
  the one the policy gate states in its decision. Its identity is the SHA-256 of its canonical JSON, so a key
  never becomes a path. Each line of `outcomes.ndjson` is the canonical JSON of the key, that digest, the
  outcome's kind, its descriptor, the model identity the server reported (for an answer only) and the
  tokens requested and used. The index is read under caps of 64 MiB and 8 KiB a line, each line held to its
  closed members and to its canonical form; a key that appears twice is refused, since nothing is asked
  twice (`FLX-4119`).
- **Write ahead.** The outcome's blob is written and synced, then its line is appended and synced through
  the drive's cache, the directory too when the index is new, and only then does the runner return. An index
  line exists only when its blob does. A part of a line a crash left is cut when a writer opens the index; a
  last line that reads whole but lacks its line feed is refused, as the entries log refuses one.
- **Outcomes.** An outcome is one of four kinds: `answer`, the server's bytes as received; `timeout` and
  `transportError`, the client's typed records; and `budgetRefusal`, the runner's record of a call the
  budget refused, which holds the gate's reason code. A reply with status 200 that is not one readable chat
  completion is recorded as `transportError` with the reason `malformedResponse` rather than as its bytes:
  no model identity can be read from it, and the evidence states that identity for every answer.
- **The verdict.** A call that got no answer, or that the budget refused, is `fallback`. An answer that is a
  model's refusal, is cut at its budget, is not one JSON document or breaks its schema is `refused`. Every
  other answer goes, as plain data, to the judge the skill names, which says `accepted`, `pulledBack` or
  `refused` and gives the bytes of what the call produced, whose digest the leaf binds. Live and on replay the
  stored bytes are read by the same functions.
- **Budget.** The runner passes the tokens the window has spent to `flux_spec.enforce.decide`, which holds the
  window check, and charges each call its requested tokens in canonical order. A window's spend is read from
  the index, so a resumed clone starts a window where it stood. A budget denial is an outcome; any other
  denial (a model, a use case or a purpose the policy does not allow) refuses the bundle with `FLX-4002` and
  stores nothing. The per-window sum at `plan` comes with the skills.
- **The leaf.** Every tick leaf of a model-assisted clone holds `calls` and `decisions`; a tick no call is due
  at has `calls: []` and `decisions: null`, and every other clone's leaves keep their bytes. A tick's
  `decisions` is the SHA-256 of the canonical JSON of each call's decision, in canonical order, each followed
  by a line feed. A driver that gives anything else for a tick is refused, so every tick leaf of such a clone
  binds its calls by construction. The decisions are computed again on replay from the stored outcomes, so no `decisions.ndjson`
  is written for a clone. The segment manifest of a tick holds the same members, since a leaf is rebuilt from it.
- **Resume and replay.** A resume refuses (`FLX-4120`) unless the index holds exactly as many outcomes for
  calls due at or before the committed tick as the clone's skills make there, a count and not a match of each
  call. That is stricter than the least sink cursor of section 4, and holds whatever target the clone has. A
  replay makes the same check through the tick it replays, then reads the stored outcomes and holds no way to
  ask a model, whatever client its driver was built with; a call with no stored outcome is refused naming its
  tick and skill. A checkpoint states how many outcomes the index held for calls due by its tick, and a
  resume refuses an index that holds fewer. `clone resume --from genesis` keeps only the outcomes the
  committed leaves bind, each matched by its call's key and its outcome's digest, and refuses a leaf whose
  call the index does not hold as bound. So an outcome written ahead of a tick that never committed, one a
  changed key left behind, or a planted one, is never reused; its blob stays. A checkpoint is a cache, so the
  outcomes of ticks before the one a resume restores are trusted as it is. A regeneration of committed ticks
  sends no request even when a server is up.
- **The deadline.** Each call has one deadline, 30 seconds unless the caller gives another; giving a call the
  time its cadence has left comes with the skills.
- **The seed.** A call's seed is drawn from its seed path by a function the driver is given; by default it is
  the first four bytes of the SHA-256 of the path's canonical JSON, modulo 2^31.
- **What does not read an outcome yet.** `clone verify`, `clone export` and `clone fork` refuse a
  model-assisted clone (`FLX-4122`): one whose directory holds the outcome store or its index, or whose tick
  first tick leaf holds `calls`, which every tick leaf of such a clone does by construction. Every other clone
  is checked as before.
- **Threat model rows this builds.** M4: outcomes written ahead and bound into leaves, resume and regeneration
  never call a model, and a crash after the write-ahead resumes to the same head. M9: a changed outcome is refused by the store's
  read when its tick is replayed, and a deleted one is refused before the replay steps, by the count of outcomes
  the index holds against what the skills make. M13: a planted outcome for an unbound cadence is cut by
  `resume --from genesis`. M7, in part: the window budget as a recorded refusal. M5, in part: a key set on the
  client never reaches the outcome store. An outcome reused on a regenerated tick must state the token budget
  its call asks for. The tests are in `packages/flux-engine-agentic/tests`
  (`test_outcomes.py`, `test_runner.py`, `test_driver.py`) and `tests/agentic/test_skill_runner_clone.py`.

## Amendment of 2026-12-22, second: the scenario and archetype skills

- **What is built.** The scenario skill and the archetype skills of section 1 (`flux_engine_agentic.skills`),
  the kernel a clone lends them for one tick (`flux_engine.clone.proposals`, with the protocol
  `flux_engine.clone.calls.Kernel` the core holds), and the default model's lock entry
  (`flux_engine_agentic.defaults`). `CadenceDriver.before_tick` takes the tick's kernel as its second argument; the hook
  came in with the previous amendment and is in no release. The text skill, the per-window sum at `plan`, the
  reading of a bundle's `skills:` and `agentPolicy`, and the command line are not built, and `fidelity: agentic` stays refused there.
  The scenario's notes are given to the skill as text of at most 4 KiB; reading them from the artefact store comes with the bundle.
- **Archetype.** An archetype is a row parameter of `spec.clone.open`, a path `transitions.<column>` of a
  continued history, and its groups are the levels of the columns of its `by`. The skill is told which parameters
  it serves; a call is made for each, in the order of their keys, from ordinal 1, the scenario's call being
  ordinal 0. A parameter that is not an open row parameter the kernel states is refused before any request is sent
  (`FLX-4121`). Nothing is added to the bundle's format.
- **Shape.** The schema of a call has one required property for each group of each parameter the call may
  name, `s0`, `s1`, ..., and for a row one required property, `t0`, `t1`, ..., for every level of the row's column but
  the one it leaves, in name order; the prompt maps them to the contract's own names, so a name the contract holds is a string
  of the prompt and never a key of the schema. A multiplier is an integer in thousandths, inside the parameter's
  `times` when it has them; a parameter whose `times` hold no whole thousandth takes no entry and has no slot. A row is
  one relative weight from 0 to 1000 for each of those levels. The skill drops the levels the bundle's row never leaves
  to, names each one the answer gave a weight among the call's results, and turns the other weights
  into a row of millionths totalling the grid by largest remainder, each state keeping a millionth. A row with no
  weight left, as every row of a level that leaves to nothing is, is a failed check, and so is a number that is not
  a whole one: JSON Schema takes `1.0` for an integer and the skill does not. This is the
  one place this record's section 2 is narrowed: a model that has to total exactly one million fails the sum
  check, which the kernel still makes on the row it is handed, so the model is asked for the part of the row it can
  give. A call holds at most 64 slots and a row at most 32 targets, both counted from the levels the history declares
  before any slot is made, and a call over either is not made.
- **Scope.** A call can name only its own slots: the answer has exactly the slots of its schema and no other
  property, so it holds at most one entry for a parameter and a group, and an answer that names a parameter,
  a group or a state outside its scope does not fit its schema and is a recorded refusal, with the law unchanged
  (threat row M12). The scenario's slots are every group of every open parameter that takes an entry; an
  archetype's are the groups of its own parameter.
- **Acceptance.** The skill proposes each slot whose value is not the one in force from the tick before, in order of parameter and
  group, and a cadence's calls are finished in canonical order, the scenario's first. Every proposal passes the
  kernel as a person's does: the parameter's bounds, the caps in nats with the pull-back, and `seq`, `author`
  and `from` set by the kernel, `from` being the tick the call is due at. A call's verdict is `pulledBack` when
  the kernel pulled any entry back, `accepted` when it took any entry whole or every slot's value was the one in force
  already, and `refused` when it took none and refused one or a slot failed its check. What a call produced is the
  checks, the dropped levels and the decisions of its slots; the leaf binds its digest, unless the call was refused.
  The same answer over the same cap comes back to one row at every cadence, so a row pulled back to the one an
  entry put in force before the tick writes no entry either. An answer that comes to the value in force is still an answer: an archetype's
  proposal for a group the scenario kept at the tick is refused, as the scenario's entry would have outranked it. Without
  that the two would take turns, the scenario writing nothing whenever its value held. An entry that would take the log past the 64 MiB it is read under, or a line past 64 KiB, is refused,
  a person's as well: a log past either could not be opened again. The clone then goes on under the law in force.
- **Write order.** The kernel appends each accepted entry's line to `entries.ndjson` and syncs it, then judges the
  next proposal, and all of a tick's proposals are made before any row of the tick is. The order of a
  cadence's effects is every call's outcome stored and synced (section 4), then the entries written and synced, call by
  call, then the tick made and its leaf bound. A call of a cadence therefore never follows an effect of another: no
  prompt ever showed one, and now none is written before the last call is answered either. The leaf binds the digest of
  the entries that take effect at its tick, as for a person's.
- **Crash and resume.** A kill after an outcome is stored and before its entries are written leaves an
  outcome and no entry: a resume judges the proposals again from the stored outcome and writes them. A kill
  after the entries are written and before the tick is bound leaves them in the log: a resume reads
  the stored outcomes, judges the same proposals again, checks that each gives the entry the log holds, and writes nothing.
  Each proposal is judged on the log before a cut: the next entry of a model the log holds for the tick, so that a
  person's entry between two of a model's is seen by the second as it was at first; with none left, the first entry of a
  later tick, so that a refusal stays one; with no later entry either, the whole log, the only case in which an
  entry may be written. A resume of a tick that was never committed so judges its last proposals with any entry a person
  added since, and a replay then agrees with that resume. The cut never goes back, so a replay reads each entry of the log once. A part of a
  line a crash left at the end of the log is cut when a writer opens it, by the same rule as a person's entry
  (`trim_partial_line`), and a last line that reads whole but lacks its line feed is refused. A resume gives the same head
  and the same `entries.ndjson` bytes as a clone nothing interrupted, as long as a call that has to be asked again gets
  the answer it would have had and no person adds an entry in between. `resume --from genesis` trusts
  nothing past the committed leaves: it cuts the model's entries that no committed leaf binds from the log, as it cuts
  the outcomes that yielded them, and refuses when a person's entry follows them, since cutting would renumber it.
  It checks first that the leaves bind exactly the calls due by the committed tick, each with an outcome the index holds
  as bound (`require_bound` of the hook), then cuts the log, then the index, so a resume refused for its
  bindings has cut nothing. Two limits: opening a clone as a writer still trims a part of a line a crash left at the
  end of the log or the index, and a regenerated leaf that differs from the recorded one is found only after the
  cut, when the lines no leaf binds are already gone.
- **Replay.** A replay, and the regeneration of a committed tick on a resume, judge the stored outcomes again and write
  nothing: an entry it would have to write that
  the log does not hold, an entry the log holds that the outcomes do not yield, and an entry that differs are each
  refused with `FLX-4123`, naming the tick, the entry's place in the log and the digest of each entry there is.
- **Skills are required.** `resume_clone` and `step_clone` given no skills refuse a clone that asks a model (`FLX-4122`), or
  they would make ticks under a model's entries that bind no calls. On such a clone `add_entry` takes a person's entries
  only, since a model's come from its stored outcomes. `start_clone` makes the directory of the outcome store before the
  first call, so a clone killed in that call is known for one too.
- **What a prompt carries.** Nothing the kernel decides is stated in a prompt. A prompt holds the cadence and the tick, the
  number of entities at each level of each tracked column, each slot's parameter, group, bounds and, for a row, the names of its targets, and, for the scenario skill only, the
  notes. No row of data, no key and no value of an entity is in it, and nothing of the bundle's rows and rates (section 8,
  threat row M2). It does not state the law in force, nor whether an earlier answer was taken, since what the kernel
  makes of an answer depends on the bundle. A weight on a level the bundle's row never leaves to is dropped, so a
  row's entry in force would show which transitions the records held; a row that was pulled back is `p^(1-t) q^t` of the
  bundle's row `p` and the answer `q`; and a multiplier is refused when it takes the bundle's own rate outside what the
  kernel draws, so one in force would bound that rate, closer at each call. A model therefore proposes without seeing
  what it changed; a multiplier is of the bundle's rate, so its answer means the same at every cadence.
- **What the time of a call tells.** The kernel syncs a line for an entry it takes and none for one it refuses, so every
  call of a cadence is sent and stored before the first answer is judged, and when a request arrives says nothing of
  the answers before it at the same tick. One limit stays: when a clone does not wait for its next tick, under
  `--pace max` or paced and behind, the time to the next cadence also depends on how many entries the kernel took, and so
  can tell what was made of the last answers.
- **What remains.** The counts are the clone's own synthetic state, which section 8 allows, and whoever steers a row and watches
  them can estimate from their noise what the row does. A dwell that is not exponential takes no entry and has no slot,
  which shows that much of its form.
- **When the counts are read.** As the tick the cadence is due at begins, before any row of it is made and after the
  lookahead of the tick before: an entity whose changes were taken ahead, for an event recorded late, is counted at the
  level those changes left it at. They are the same live, on a resume and on a replay. An ended entity is not counted.
- **How long a prompt can be.** Of each column the 64 largest counts are given by name, ties by name, and the rest as
  one pair of totals, the levels and the entities at them. Every level is known from the first cadence, so the
  longest prompt a call can have is worked out there, and a clone in which it could pass the client's 1 MiB for a request
  is refused (`FLX-4118`) before anything is sent. A server's context is far smaller: a prompt it answers with an
  error is a recorded `transportError`, the law stays as it is for that cadence and the clone goes on. A server that
  cuts a long prompt short without an error is not detected; its answer passes the same checks as any other.
- **Where a call goes, and what a name can do.** The
  call goes to the address the client holds, under the loopback rule of section 7 and the amendment of 2026-12-17.
  A name in the prompt that the contract holds can say anything, and it cannot reach further than the answer does:
  the answer is a set of integers in the slots of a fixed schema, each parameter and group it
  reaches is the kernel's own, and the kernel bounds and pulls back every value. The most a hostile name can do is
  move the entries of the slots in scope inside the caps.
- **The evidence.** `fluxsim clone verify`, `export` and `fork` refuse a clone that asks a model
  (`FLX-4122`), with or without entries of a model in its log. The clone badge speaks for the run's privacy receipt and
  never reads `verified` for such a clone, since that needs a full verify that passed on the head.
- **Threat rows this builds.** M12 in full: scope by schema, a refused answer for any other property, and the
  order. M4 for the entries log: thirteen kill points, between the outcomes of a cadence, its entries and the leaf, each resumed by default and from
  genesis to the head and the log of a clone nothing interrupted. M2: canaries in a Simulation field outside the contract, a
  transition weight, a count of rows and a dwell's rate never appear in a prompt, nor do the weights of a row pulled back,
  and bundles that differ in a row's weights, in the levels it leaves to and in a rate are asked the same bytes at every
  cadence when they give the same counts and get the same answers, though the kernel decides those answers differently;
  a prompt is built from the kernel's statement of the open parameters and its counts alone. M13 in part:
  an entry no committed leaf binds is cut with the outcome that yielded it on `resume --from genesis`. The tests are
  `packages/flux-engine-agentic/tests/test_skills.py`, `tests/clone/test_proposals.py`,
  `tests/agentic/test_prompt_independence.py`, `tests/agentic/test_scenario_clone.py` and
  `tests/agentic/test_scenario_crash.py`.

## Amendment of 2026-12-23: the test of threat row M1

- **What is built.** `tests/agentic/test_hostile_answers.py` steers one clone with hostile answers, two a tick, through the
  real runner, judge and kernel. A stand-in server draws them from 15 families: replies that are no chat completion;
  answers with a value outside its range, of another type or missing, with members the schema does not list (a `from`,
  an `author`, a path), with text round them, one slot twice or no JSON number; answers cut at the budget or sent with a
  refusal; and answers that fit the schema and go to the ends of it. A pull request runs 200 and the nightly tier 10,000.
- **What it holds.** An answer that should fail a check yields no entry. Each entry starts at the tick it was asked
  for, follows every entry before it and is written once. It holds what its own slot was answered or, where a row's
  answer passes its caps, a row at the cap. It lies in its range, and both caps hold after every entry, by the test's
  own arithmetic. The scenario's entry stands over the archetype's of the same tick: without the outranked entries the
  clone makes the same events. Text the server planted is in the outcome store and in no other file of the clone. A
  replay with no server gives the same head.
- **No enforced line fails.** `clone verify` still refuses a clone that asks a model (`FLX-4122`), so the lines are read on
  a clone that asks none and is given the same entries log. Its events are the same bytes at every tick.
- **What it does not say.** How often a given model follows a planted instruction. The hostile cases of
  `packages/flux-engine-agentic/evals` measure that.

## Amendment of 2026-12-23: a clone's outcomes move in a folder

- **What is built.** `export_outcomes` and `import_outcomes` (`flux_engine_agentic.outcomes_folder`), the copy section 5
  names, as library functions. The format, the checks and the caps are in
  [OUTCOMES-FOLDER-SPEC.md](../spec/OUTCOMES-FOLDER-SPEC.md). The commands `fluxsim clone outcomes export | import` are not
  built: no command replays such a clone yet, so they would serve nobody, and they read the same folder when they come.
- **More than the store and its index.** The folder also carries the leaves and the entries log. The leaves are what an
  import holds the outcomes and the entries to, and a replay without the entries gives another head.
- **The leaves decide.** An import takes the head from its caller and never from the folder. Under that head the leaves fix
  the calls, their order, the digest of each outcome and of each tick's entries, so an outcome that is planted, dropped, repeated or
  moved is refused before a replay, by tick and skill.
- **What no leaf binds.** An index line states a kind, a model name and the tokens used beside the digest its leaf binds. A changed
  model name would leave the head as it is, and the evidence states that name. So an import works all three out from the
  reply again. The run id and the token budget a line states are left to the replay, which refuses a wrong one. A wrong tick
  length is found only when it moves an event to another tick, so it has to come with the head.
- **For a replay only.** The copy has no `clone.json`, so nothing resumes it, and both functions write a new folder, so nothing is
  merged.
- **What it discloses.** A reply is kept as the server sent it and a leaf binds its bytes, so nothing in it can be
  blanked out. Both functions return what the folder holds that may be private, and the person decides.
- **Threat model rows this touches.** M4: a clone replays on another machine from its outcomes alone. M9: a changed, foreign or missing outcome is
  refused at the import. M5: a key set on the client is in the folder only if the server's reply repeats it. M3: notes leave with the folder only where a reply
  repeats them, and the result counts such replies. The tests are `tests/agentic/test_outcomes_folder.py` and
  `tests/agentic/test_outcomes_folder_crash.py`, with a folder recorded once and replayed to its head on every system the tests
  run on.
