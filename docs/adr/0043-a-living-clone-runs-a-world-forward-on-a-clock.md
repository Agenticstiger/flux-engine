---
title: "ADR 0043: a living clone runs a world forward on a clock"
---

# ADR 0043: a living clone is a run continued past its history's end on a clock, every value addressed by entity and version and never by tick, each tick a leaf of a Merkle tree, and changes made only through a bounded entries log

## Status

Accepted 2026-11-29; the clock is built for the clone directory (amendment 2026-12-01). This is the deterministic mode, `fidelity: deterministic`. It relaxes section 11
of [ADR 0017](./0017-an-entity-is-a-chain-of-versions.md) for cloned emits and adds a clone-only progress topic
beside section 9 of [ADR 0038](./0038-a-kafka-sink-keys-records-by-entity-delivers-each-stream-exactly-once-and-sends-only-what-its-audience-may-see.md).
The formats another tool needs to verify a clone (the clock, the `clone`, `open` and `agentic` blocks, the tick leaf,
the tree head, the checkpoint header, the entries record and the content stores) are stated normatively in the FLUX
specification's RFC-11, with the schema in flux-spec 0.6.0; this record is the engine's side of them. The model-assisted mode
builds on this record in [ADR 0044](./0044-a-model-proposes-to-a-clone-the-engine-decides.md).

## Context

**What exists.** ADR 0017 section 10 lets a window grow without rewriting a version, and its "What would change"
sketches a chain going on past `until`. [ADR 0027](./0027-a-history-projects-snapshots-events-and-periods.md) projects
a history into Debezium `c`, `u` and `d` events; [ADR 0025](./0025-dates-follow-seasonal-rates-dwell-times-and-exposure.md)
gives dwell families and seasonal rates. Kernel 0.2.0 addresses every draw by a Philox counter, so no generator state
is ever saved. ADR 0038 sends Kafka transactions with their progress inside and paces outside the digest. Missing: an
open horizon, continuation rules, a tick log, checkpoints, a commit per segment, and verify across windows.
`flux_engine/core/clock.py` refuses any time outside `timeBounds`; ADR 0038 keeps a paced stream's progress in a
consumer group offset, which brokers drop after seven days.

**Borrow before build.** In the repository: the `heapq` scheduler (`core/clock.py`), addressable draws
(`core/kernel2.py`), dwell draws (`generator/dwell.py`), atomic writes with `fsync` (`safeio.py`), replay
(`stages/replay.py`) and the sinks. The lock file pins confluent-kafka 2.16.2, deltalake 1.6.6, pyiceberg 0.12.0,
adbc-driver-manager 1.13.0 and pyarrow 26.0.1. Read: SimPy 4.1.2 (MIT; its real-time pacing and strict mode, adapted
onto the engine's scheduler); Mesa, Salabim and AnyLogic (diverged from: shared random streams); RFC 9162 section 2.1.1
(the Merkle Tree Hash: `HASH(0x00 || d)` for a leaf, `HASH(0x01 || left || right)` for a node, split at the largest
power of two below `n`) and transparency-dev/merkle at `ff0af9a8d545` (Apache-2.0), whose `testonly/constants.go` holds
the roots of trees of 0 to 8 leaves; Kafka's transactions (KIP-98) and exactly-once source connectors (KIP-618, which
writes "source records and their source offsets" in one transaction); KIP-890's server-side defence against hanging
transactions; Debezium's envelope; dbt snapshots' close-then-insert; Delta application transactions and pyiceberg's
snapshot properties; Synthea's and SCXML's state vocabulary; Kaplan-Meier, the G-test and CUSUM for scoring windows;
Hypothesis's rule-based state machines for start, pause, crash and resume. No new dependency.

## Decision

### 1. The clock

- `G` is the history's `until` as an instant. Genesis is today's run: every record at or before `G`, byte for byte.
  Tick `k`, from 1, covers `(G + (k - 1) * tick, G + k * tick]`, with `tick` from the Simulation's `spec.clock.tick`,
  `P1D` by default.
- No draw reads the tick, so the rows are the same at any tick size. The wall clock never enters a byte.
- **Pace** is outside every digest: `max` backfills and catches up; `realtime` and `xN` map world time to wall time;
  `live` catches up, then follows the wall clock. The anchor resets at each start and resume. Behind schedule, the
  clone never skips or reorders a tick; `--behind fail` stops it once a tick is a whole tick late.
- `--ticks N` and `--to T` are stop conditions outside every digest. A pause is a stop at a tick boundary: `SIGINT` or
  `SIGTERM` ends the tick, commits it and writes a checkpoint.

### 2. What moves after `G`

| What | Rule |
|---|---|
| The version open at `G` | its remaining life under the dwell rule, given its age |
| Later versions | a length from `length` or a dwell family given the state; a value from `transitions`; a reason by one draw per change over the classes used before `G`, `untracked` included |
| Ends | an optional hazard per year by state; an end at the instant of a change wins |
| New entities | thinning on candidate numbers at the rate times the seasonal factors, against the envelope of section 7; candidate `m`, when accepted, is entity `E + m` |
| Events | `c`, `u` and `d` with `before` and `after`; record time is the change plus an uncut lag, never before the entity's previous record |

Every draw after `G` is on a new path shape, `("sim", sim_id, "gen", exposeId, "continue", entity, version)`, at
positions the kernel specification fixes (0, the remaining life of the version open at `G`; 1 and 2, the next length
and reason; 3, the end hazard; `256 + c`, the tracked values), so no existing address moves. Arrivals have a path of
their own. The new paths stay out of the seed-path ledger, as the cell path does. The continuation rules are module
facts (ADR 0018), under `extensions["com.agentics.flux/1"].continuation`; they enter the plan digest and the clone's
identity, never `H`, so genesis is the run of the same bundle without them.

**The rule that keeps it sound: a value at time `t` reads only its own addresses and values at or before `t`.** Version
1 refuses by name what would read the whole window: exact allocation, counts by exposure, sibling windows,
`parent.lifetime: true`, a parent that is itself a history, `snapshots` and `periods` of a cloned history, a key
spread over a declared range, and any rule that reads `timeBounds.end`. Records go by record time, entity, version,
then `c`, `u`, `d`, and a `d` is followed by its tombstone, so the order is the content's and a checkpoint holds no
scheduler counter. An untracked change draws nothing at `256 + c` and keeps every column but its validity window.

**Keys and dates.** Version keys are the natural entity and the start; other keys are STRING, `uuid` or an undeclared
INT on the row's stream position. ADR 0017 section 11 is relaxed for cloned emits: their date ranges may pass
`timeBounds.end`. The clone's reach is the earliest range end or key room; `plan` prints it, and a step past it is
refused. A dwell is never cut at a range end.

### 3. Leaves, the head, and replay

- Leaf 0 holds the genesis `runDigest`. Leaf `k` is the canonical JSON (RFC 8785) of tick `k`'s streams, each with its
  row count and digest, and of the entries that took effect at tick `k` (section 6), by digest.
- The leaves form an RFC 9162 Merkle tree. Its head after tick `N` is the clone's digest at `N`.
- `fluxsim clone replay --through N --assert-head H` recomputes the head from the bundle, the seed and the entries log,
  and refuses any other head, as `replay --assert-digest` does. The head after 1,000 ticks is the same for one run,
  1,000 one-tick steps, any split, a resume from every checkpoint, any pace, and every CI cell.
- The tests pin transparency-dev/merkle's roots for trees of 0 to 8 leaves as hex constants, attributed in the test
  file, with no Go toolchain in CI, and check consistency proofs against the RFC's verification steps.

### 4. Checkpoints, and what they are trusted for

A checkpoint is a cache, kept as two blobs of an artefact store at `checkpoints/` in the clone directory and read only
through [ADR 0040](./0040-an-artefact-store-read-by-size-then-digest.md)'s reader: a header, which the clone's receipt
cites by descriptor, and a body, which the header cites, of ADR 0040's JSON record type and gzip NDJSON type. The clone adds no row to ADR 0040 section 5's media-type
table. The receipt is not a bound document, so a checkpoint's descriptors rest on the checkpoint trust assumption
below: checkpoints are the one record whose descriptors come from an unbound record. [ADR 0044](./0044-a-model-proposes-to-a-clone-the-engine-decides.md)'s outcome index is no
exception: it rests on the head, the third binding of ADR 0040 section 3, and an outcome no leaf binds yet is reused
only under this same assumption. Its header holds the tick, the kernel version, the plan digest, the clone id, the arrival
cursor, the row counters, the tree's right edge (at most `log2(N) + 1` hashes), the counts of entries and outcomes in
force, and its body as a full ADR 0040 descriptor (the media type and the stored gzip bytes' digest and
size), with the plain bytes' digest and size beside it. The body is canonical NDJSON, one line per active entity sorted by
entity: its current version and start, next change, scheduled end, last record time, the current version's final row
and the records waiting on a lag. It is gzip on disk. The reader checks the stored size and then the stored digest, as ADR 0040's reader does for every
blob. Since the header is not bound, a header whose stated plain size exceeds a fixed ceiling the engine sets, 1 GiB,
is refused before a byte is inflated; below it, the body is inflated to at most the stated plain size and the plain
bytes' digest is checked before a line is parsed. One is written every 100 ticks or every 5 wall minutes, whichever comes
first, through a temporary name and `os.replace`; three and genesis are kept, and pruning older checkpoints, which deletes only blobs
no kept checkpoint cites, is the one deletion the clone makes in a store, an exception to ADR 0040 section 6 that ADR 0040's amendment of 2026-11-29 names. A checkpoint of an unknown format is
rebuilt from an older one.

**The checkpoint trust assumption.** A checkpoint is trusted as a stage is under
[ADR 0015](./0015-one-generation-per-run.md): it is checked against the clone's receipt and against the head the
receipt records at its tick, and refused under another kernel, but whoever can write the clone directory can write a
checkpoint and a receipt that agree, and so forge a continuation. Across a trust boundary, `fluxsim clone resume
--from genesis` regenerates from the bundle instead, and `clone replay --assert-head` against a head taken from a
channel the reader trusts detects any forgery, since the head binds every leaf. `EVIDENCE.md` states the assumption.

### 5. Sinks

Version 1 streams the events a history emits, which are append-only. The clone directory is the record of reference:
NDJSON per stream and segment, the segment's manifest written last as its commit.

| Sink | One commit | Resume reads |
|---|---|---|
| Kafka | one transaction across the clone's topics per segment, holding a progress record `{tick, record, head}` with the sink's settings fingerprint (ADR 0038 section 9's), keyed by the clone id on the clone's own compacted progress topic; one `transactional.id` per clone and target | the progress record |
| ADBC | rows and a cursor row holding the tick, the head and the sink's settings fingerprint | the cursor |
| Delta, Iceberg | `txnAppId` the clone id, `txnVersion` the tick; the tick, the head and the sink's settings fingerprint in Delta's commit info and Iceberg's snapshot summary | the table's log |

Parquet and Arrow files of a clone come from `fluxsim clone export`, a static run directory the batch sinks write as
they write any run: the clone has no live Parquet or Arrow sink. A clone needs three things the emit seam's sink protocol does not hold today: a transaction that
spans every stream of one target, a commit that carries the progress record, and a read of the last committed
progress on resume. They belong to the sink target, not to one stream's sink, so they are optional target members of the
existing sink protocol, added to `flux_engine/api/emit.py` and `flux_engine/sinks/registry.py` by the change that lands the engine's
columnar spine; each clone sink implements them, and a target without them cannot serve a clone and is refused. A
segment is a whole number of ticks at pace `max`; a paced clone commits every second, as ADR 0038 section 10 does, and
a commit inside a tick says in the progress record's `record` how many of that tick's records it holds, with `head`
the head through the last whole tick. Only Kafka commits inside a tick: ADBC, Delta and Iceberg commit at whole ticks
only, so their cursors hold no `record`, and `txnVersion`, the tick, rises with every commit.

Resume takes the clone directory's single-writer lock (`flock`, as ADR 0038 section 9 does) and opens each Kafka
producer under its `transactional.id`, which fences any earlier one, before it reads progress. The committed tick is
the least cursor over the sinks, and every cursor carries the head through its last whole tick and the sink's settings fingerprint, the
digest of the settings that shape its records. The clone regenerates
silently from the checkpoint before it, checks each leaf against the recorded one, and refuses unless its own head at
each cursor's tick equals the head that cursor holds and the settings fingerprint is unchanged; then it sends on. A
forged, replayed or stale cursor, a directory restored from an older backup and a lost entries log are therefore
refused, never resent or skipped. `fluxsim run --sink kafka:` keeps ADR 0038 section 9 as it is: the
progress topics are for clones only, beside the group offset and `sink-receipts.json`, so no shipped sink changes and a
run needs no new topic rights. Each clone has its own progress topic, named from its clone id or by an option; resume
refuses one whose `cleanup.policy` is not `compact` alone, and the operator grants Write on it to the clone's principal
only, as `EVIDENCE.md` says. A clone needs the right to create that one topic. A stream goes only to an audience whose minimum grade the run meets, as ADR 0038 decides. A clone's sinks
are the engine's sinks, behind the emit seam's sink protocol (`flux_engine/api/emit.py`); its three needs are
optional target members of that existing protocol, and the clone adds no protocol of its own.

**The clone id** is the digest of the plan digest, the clone block and a nonce from `os.urandom`, recorded in the
clone's manifest. `clone start` always makes a new one and `resume` keeps it, so two clones of one bundle never share a
`transactional.id`, a progress record or a Delta transaction id, even when their bytes are equal. The head does not read
the id: two clones of the same world have the same head.

### 6. The entries log

The only way to change a running clone's law is an entry. People write entries in this mode, and models propose them
in ADR 0044's; the kernel checks both the same way.

- **What is open.** The Simulation's `spec.clone.open` names each parameter that may change, with its bounds: a
  multiplier's range (`times`) for a rate, a hazard or a dwell, with an optional `klPerWindow`, or a divergence cap (`klPerDecision`, `klPerWindow`, in
  nats) for a transition row, and the columns (`by`) whose levels form its groups. A group is an archetype: one
  combination of declared levels, read when a version starts, at most 256 per parameter.
- **An entry** is `{parameter, group, value}`, from its author, in RFC-11's form: a multiplier's value is an integer
  in thousandths, and a transition row's is an object from each state the bundle allows to an integer weight in
  millionths, summing to 1,000,000. The kernel sets the rest itself: `author` (`person` for an entry given on the
  command line, or `scenario` or `archetype`, the role of the skill whose proposal it accepted), `seq`, and `from`, the first tick not yet generated, or a
  model's cadence start in ADR 0044's mode, so no author can backdate an entry or choose how it ranks. An entry is
  written to the clone's `entries.ndjson` and synced before the first row it shapes is drawn, and the digest of the
  entries that take effect at a tick is bound into that tick's leaf.
- **No composing.** The latest entry per group and parameter wins. Every value is measured from the bundle's own
  value, never from another entry's, and ties at one `from` go by a fixed rank: a person's entry wins over a scenario
  skill's, a scenario skill's over an archetype skill's, then the later `seq` wins. The law in force therefore stays within its bounds however many entries arrive. An
  entry equal to the bundle's value returns its group to the bundle's law and frees its share of `klPerWindow`.
- **Bounds.** A multiplier outside its range is refused. A transition row is a grid of integers: multipliers in
  thousandths and row weights in millionths, every state the bundle allows at least one grid step, none for a state it
  forbids. A row whose divergence from the bundle's row exceeds `klPerDecision` is pulled back along the exponential
  tilt path `q_t` proportional to `p^(1-t) q^t`, whose divergence from `p` grows with `t`: a fixed 20-step bisection
  finds the largest `t` within the cap, the row is floored at one grid step per allowed state, rounded by largest
  remainder with ties broken by the state's name in NFC, and checked again; if it is over, the bisection's next lower
  value is tried, and if none fits the outcome is the bundle's row exactly. The `decimal` context is pinned (28 digits,
  `ROUND_HALF_EVEN`), sums run in canonical order, and vectors pin the results. The cap and the pull-back apply to every
  entry, whoever wrote it.
- **The cap per window.** `klPerWindow` caps the sum, over the groups of one parameter, of each group's divergence
  from the bundle's law in force: `KL(q || p)` for a tilted row, and `m ln m - m + 1` for a multiplier `m`, the
  divergence of a Poisson process per unit of its rate and exposure. The kernel checks it when it accepts an entry,
  before any row the entry shapes is drawn: a tilted row that would pass it is pulled back along the same path to fit
  what remains, and a multiplier that would pass it is refused. The law changes only when an entry is accepted, so the
  cap holds at every instant and in every window, and it does not grow with the population.
- **Versions already open** are re-timed by a change of time on their one recorded random number, with no new draw: a
  version with recorded quantile `u` ends when its cumulative hazard, under the multiplier in force on each piece,
  reaches `-ln(1 - u)`, computed in the kernel's own binary64 arithmetic piece by piece, so a multiplier of 1 gives the
  kernel's draw bit for bit. A version no entry touches keeps the kernel's draw. A family the kernel does not draw by
  inverse CDF takes entries from its next version instead. A transition's value is drawn at the change, under the law
  then in force.

### 7. The arrival envelope

Arrivals thin against an envelope at the largest multiplier the `open` block allows for their rate, numbered by
candidate, with each candidate's attributes drawn before it is thinned, so an accepted arrival is the same entity
whatever entries say. The bounds therefore shape this mode's arrivals too, and `plan` prints the reach at the envelope.

### 8. Fidelity over time

- **Enforced:** `fluxsim clone verify` runs ADR 0017 section 14's and ADR 0027 section 10's lines and the record order on
  every window, against the law in force, entries applied; one violating row fails it.
- **Statistical:** per window, transitions by the G-test, lengths by Kaplan-Meier (many are still open), ends,
  arrivals, and the population against its expected path (level `lambda E[T]` by Little's law), with a line of its own
  for the window at the seam. Window scores are correlated, so the accuracy program sets the CUSUM limits by
  simulation.
- **Divergence:** verify recomputes `klPerWindow`'s sum from the entries log and fails a window in which it passes the
  cap, which only a damaged log can show. It also reports the window's divergence along entity paths, in nats: for
  tilted rows, the sum over the window's changes of the divergence of the row in force at each change, and for a rate
  multiplier `m` on rate `lambda` over exposure `T`, `lambda T (m ln m - m + 1)`. That figure grows with the population
  and is reported, not capped. Windows are `spec.clone.window` long, `P7D` by default. The scorecard names each entry
  in force by digest.

### 9. Commands

`fluxsim clone start BUNDLE [--sink ...] [--pace ...] [--ticks N | --to T]`, `step`, `resume [--from genesis]`,
`status`, `replay --through N --assert-head H`, `verify`, `export` (a static run directory that `verify` and `ship`
read), and `entry add CLONE FILE`. `fluxsim init` writes the continuation block from a profile.

## Threat model

The four steps of OWASP's Threat Modeling Cheat Sheet (CC BY-SA 4.0): decompose the application, identify and rank
threats with Microsoft's STRIDE categories as prompts, mitigate, then review and validate.

**1. Decompose.** Principals: the bundle's author; the person who runs and steers the clone; whoever can write the
clone directory; the brokers and tables that receive it; their consumers. Assets: the bytes of every tick, the head,
the entries in force, and sink credentials. Flows: the bundle and the entries log into the kernel; ticks into the
clone directory and the sinks; checkpoints out and back in on resume. Trust boundaries: the bundle (bound by
`inputDigest`) against the clone directory, and the clone against each sink.

**2 and 3. Threats and mitigations.**

| # | STRIDE | Threat | Mitigation | Test that checks it |
|---|---|---|---|---|
| C1 | Spoofing | A forged checkpoint forges a continuation | the stated assumption; checked against the receipt, the recorded head and the kernel; `resume --from genesis`; `replay --assert-head` | forged-checkpoint tests: a changed body, header, tree edge and kernel each refused; a consistent forgery caught by `--assert-head` |
| C2 | Tampering | A leaf, a segment or a manifest changed after its commit | the head binds every leaf; leaves bind stream digests; `verify` and `replay` recompute | a changed segment and a changed leaf each fail `replay --assert-head` |
| C3 | Tampering | An entry outside its bounds, past its caps, backdated, or ranked by its own author | the `open` block's bounds; `klPerDecision` and `klPerWindow` checked at acceptance, with the pull-back, for every author; `from`, `author` and `seq` set by the kernel | a fuzzed entries file: no entry passes a check it should fail, none takes effect before the next tick, no window's sum passes its cap, no enforced line fails |
| C4 | Tampering | The wall clock, the tick size or the pace leaking into a byte | no draw reads the tick or the wall clock; pace and stop conditions outside every digest | the negative kernel for wall-clock reads; rows at a 1-hour tick equal rows at 1 day; heads equal at every pace on a fake clock |
| C5 | Repudiation | Rows shaped by an entry nobody can name | entries written ahead and bound into the leaf by digest; the scorecard and `EVIDENCE.md` name each | deleting an entry refuses `replay` at its tick |
| C6 | Tampering | Two worlds mixed in one topic or table | the clone id with a nonce; one `transactional.id` per clone and target; each clone's own progress topic, writable by its principal only | a second clone of one bundle gets another id and another transactional id; resume refuses a progress topic whose `cleanup.policy` is not `compact` alone |
| C7 | Denial of service | A hanging transaction stalls a `read_committed` topic; a checkpoint bomb; a clone past its reach | a transaction timeout and fencing by `transactional.id` on resume; a header stating more than 1 GiB refused before inflation, and inflation capped at the stated size; the reach refused | 100 `kill -9` trials in the Kafka nightly; a bomb test; a header stating 2^60 bytes refused before a byte is inflated; a step past the reach refused |
| C8 | Information disclosure | Sink credentials in a file, a log or a digest; a stream sent to an audience its grade does not meet | ADR 0038's secret handling and audience gate, unchanged for clones | the Kafka nightly; the audience tests run on a clone |
| C9 | Elevation of privilege | A link or a FIFO planted in the clone directory, read or written through | the directory written with `safeio`'s no-follow opens; checkpoints and outcomes read only through ADR 0040's reader; segments and logs opened without following links | link and FIFO tests on every file the clone reads |
| C10 | Denial of service | Crash between a tick's rows and its commit; a crash while genesis regenerates the recorded run leaves its scratch directory in the temporary directory | the segment manifest last; resume from the least cursor; leaves checked on regeneration; the scratch directory held by a `flock` on itself while its owner lives and marked; before it makes its own, the next command removes each scratch directory whose lock it takes: a name `mkdtemp` makes, a real directory of mode `0700` the user owns, never a link, marked by this host, or else a day old, from a temporary directory no other user can rename entries in, at most 256 names a command | 100 `kill -9` trials: a `read_committed` consumer sees each record once and the head holds; a `kill -9` during genesis: the next command removes the directory, and a living owner's is kept |
| C11 | Tampering | A forged, replayed or stale cursor makes resume skip or resend ticks, or mixes two worlds after a restore | the producer fenced before progress is read; every cursor carries the head; resume refuses a head or settings fingerprint that differs from its own; the directory lock | a forged higher tick and a wrong head on the progress record and on an ADBC cursor row are each refused (a genuine older record written again is true of the clone at its tick, so it is not refused: the defence is the cluster's Write rights, as ADR 0045's amendment of 2026-12-21 says); a directory restored from an older backup is refused; two concurrent resumes: the second is refused; a cursor whose settings fingerprint differs is refused, on each sink; in the Kafka integration workflow, a stale producer's commit after a new resume has read progress fails as fenced |

What stays outside: a person who can write both the bundle and the clone directory can make any clone they like; the
head, taken from a trusted channel, is what binds a clone to its bytes.

**4. Review and validate.** Each change that builds a part of this record maps the rows it touches to their tests in
its description and is reviewed against this table before it merges.

## Consequences

- A bundle can run forward as long as its reach allows, and every byte past `G` is fixed by the bundle, the seed and
  the entries log.
- Genesis is unchanged, so no golden moves and `init` keeps its output. The seam at `G` is visible: before it the
  layout sets the change rate and after it the dwell does, so records thin out for about one mean lag after `G`. `plan`
  prints both rates, and verify has a line for the seam.
- Until arrivals land, a clone's population can only shrink.
- The arrival envelope makes a clone's arrivals depend on the bounds its `open` block declares.
- Each clone needs one compacted topic of its own on its Kafka cluster.

## What would change this decision

- A rule that must read the whole window: it would need a design of its own before a clone could carry it.
- A key layout with room for arrivals: a natural key laid out in bins could then be cloned beside them.
- A broker that keeps a consumer group's offsets indefinitely: the progress topic could go.

## Amendment of 2026-12-01: what is built, a stream's end, and where the tick comes from

- **Status.** The clock is built for the clone directory: `fluxsim clone start`, `step`, `status` and `replay` run a
  recorded world forward, one tick at a time, into a directory of segments and leaves. Checkpoints, `verify` of a
  clone and the exports come later; nothing here reads them yet.
- **No tombstone.** A continued stream's NDJSON carries no tombstone after a `d`: the row of a `d` is the event. A sink
  that needs a tombstone adds it.
- **The tick and the clone id until flux-spec 0.6.0.** The specification does not yet read a clone block. Until it does,
  the tick comes from `--tick` (it is not read from a clone block), and the `clone` member of the clone id is the
  digest of the continuation block. No row depends on the tick size, the pace or a pause, but the head does depend on
  the tick size, through where the leaves cut, so `replay` is given the tick the clone was made with.

## Amendment of 2026-12-01, later: checkpoints and resume

- **Status.** Checkpoints are built: a genesis checkpoint at `start`, one after a committed tick every 100 ticks or 5
  wall minutes, one at every stop, genesis and the last three kept, the rest pruned; `fluxsim clone resume [--from
  genesis]`; and `step` reads them too. `verify` of a clone and the exports come later. This replaces the status line
  of the amendment above, and the next point replaces section 4's list of what a body holds.
- **The receipt** is `checkpoints.json` in the clone directory, written after both blobs through a temporary name and
  `os.replace`: each kept checkpoint's tick, the head at that tick and the header's descriptor. A crash before it is
  replaced leaves blobs no receipt cites, which the next prune removes.
- **The body holds no row.** It holds each entity's events cursor, and for an event that waits past the tick on its
  lag, the cursor it was taken from: a resume takes it again, as section 2's draws read only the entity and the
  ordinal. The current version's final row, which section 4 lists, is not held: it is the genesis row of the
  entity's last version, which the bundle gives, so holding it would only widen what a forged body could change.
- **What binds a checkpoint.** Every cursor of the body names the continuation block's digest and is refused under
  another; the header names the clone id and the plan digest; its tree edge must give the head the receipt records,
  which must be the head of the recorded leaves through its tick, leaf 0 the genesis run digest included. A checkpoint
  copied from another clone of the same world has the same head and is refused by its clone id.
- **The prune fails closed.** It removes every entry of `blobs/sha256/` the kept checkpoints do not cite, a staged
  temporary name or a link included, never followed, and never a directory, which refuses the whole prune before
  anything is removed. It reads back the receipt it has just written and every header that receipt keeps; when one
  does not read, it deletes nothing and the run and `status` say so. It stays under the store's root.
- **A refused checkpoint stops the resume.** Only a header of another format is passed over for an older one; any
  other checkpoint that does not hold is `FLX-3409`, so a damaged or forged checkpoint is said rather than silently
  skipped, and `resume --from genesis` is the way past it. That resume trusts nothing the directory holds: once every
  committed tick is regenerated and checked, it removes the receipt, then the store's blobs, and writes a new genesis
  checkpoint from the bundle, so a regeneration that is cut off or refused leaves the old checkpoints as they were. A
  clone with no receipt starts its checkpoints again the same way. A store the prune would refuse is refused before
  either is removed. A link or a pipe under `checkpoints/` is threat row
  C9's, not a checkpoint's: the clone directory cannot be used (`FLX-3408`) until it is removed.
- **What a checkpoint does not stop.** A body that would pass the 1 GiB ceiling turns checkpoints off for the run,
  which says so when it stops, and a store the prune refuses keeps its blobs while the run goes on. A blob or a
  receipt that cannot be written ends the run, as a tick that cannot be written does; the checkpoint before it stands.
  A signal while the stop's checkpoint is written asks again to stop and does not cut the write.
- **The header** is RFC-11's record. Its body's media type is ADR 0040's gzip NDJSON type, not `application/gzip`,
  since a store holds only the types of its closed table. `arrivalCursor`, `entries` and `outcomes` are 0 until the
  sinks, the entries log and the outcome store are built, and a header with another value is refused.

## Amendment of 2026-12-02: the surfaces, and the stop flag

[ADR 0045](./0045-a-living-clone-is-reached-through-one-api.md) adds the ways a person or a connected program reaches a
clone: `clone try`, `up`, `pause`, `speed`, `stop` and `status --watch`, a built-in demo world, a control file read at
each tick boundary, a terminal view and MCP tools, all over the engine facade. Two things here change with it:

- **The stop flag.** A stop at a date becomes `--until T` on every clone command, and `--to` names where rows go.
  Section 9's `--to T`, which `start`, `step` and `resume` take today, never shipped in a release; the change that adds
  `clone up` renames it.
- **Resume.** `clone resume` also lets a paused clone run on, and leaves a running one as it is, saying so; a clone no
  process runs is resumed from its latest checkpoint, as section 4 says.

Pace, a pause and a stop stay outside every digest, as section 1 says: the control file and the writer's acknowledgement
are in no leaf, manifest, checkpoint or receipt.

## Amendment of 2026-12-02: verify

- **Status.** `fluxsim clone verify CLONE [--through N] [--bundle B] [--state-dir S] [--json]` is built
  (`verify_clone` in `flux_engine.clone`). It reads the clone directory as a reader, so it takes no lock and writes no
  file. `--through` runs from 1 to the committed tick and defaults to it; `--bundle` defaults to the bundle the clone
  started from and `--state-dir` to the run-state directory it started from, both read from the clone's `source.json`,
  where `clone start` writes them resolved; a relative path there is refused (`FLX-3408`, "give `--bundle`" or "give
  `--state-dir`"), and a flag may be relative. The clone chooses what it is checked against when no flag is given, so
  the report names the bundle and the state directory it used, each with where it came from (`flag`, `clone`), and
  the run id, the input digest and the run digest it checked. Exit codes: 0 when the record, the order
  and every window's lines hold; 1 when one does not, and for a directory that does not hold (`FLX-3408`), a recorded
  run that does not generate again (`FLX-3407`) and a recorded run whose emit files do not give the digest its run
  digest records (`FLX-2110`); 2 when nothing ran: a `--through` outside the committed ticks, a bundle that is not a
  directory, and a clone with no committed tick ("nothing to verify"). The report gives the clone's tick length
  (`tickMs`), which the head depends on. `export` comes later.
- **The record.** The directory's own check (every stream file digested again, every manifest against its leaf, the
  head rebuilt), which covers every committed tick whatever `--through` says, then a regeneration from the bundle and the recorded run, as `replay` makes it: for every tick `1..N`
  the regenerated bytes of each stream must equal the stored file byte for byte. A directory can be made consistent
  with itself, so the head alone cannot say that a tick is the one the bundle gives; this can. The regenerated leaf of each
  tick must also equal the stored one, which covers a field the streams do not carry (the segment's `entries`), and
  the genesis leaf must be the one the recorded run digest gives. A tick that differs fails the record line and names
  the tick and the stream (the stream is null when every stream is the bundle's and only the leaf is not), never a row.
  The leaves are read once, so when the record line holds the head the report prints is the one the bundle gives, and
  `replay --assert-head` gives it again. When the record line fails, the regeneration stops at the failing tick and
  the bundle's head is not known: the report prints the stored head, labelled as not the bundle's, and `--json` gives
  `head` as null with the stored one in `storedHead`. A recorded run whose run digest file changes between genesis and the line
  checks is `FLX-2110`, as is a recorded emit or seam attestation that cannot be read. It also builds the history versions table,
  which a clone never stores: the continuation's closes and opens exist only in the regenerated world.
- **The order.** Within a stream the stored rows of a tick go by record time, then entity, then op, every record falls
  in its tick `(G + (k - 1) t, G + k t]`, and record times do not go back across ticks. A stored row has no version
  ordinal, so the tie the kernel breaks by version is not read.
- **The windows** are `P7D` from `G`, fixed until the specification reads `spec.clone.window`: window `w` holds the
  ticks whose end falls in `(G + 7d (w - 1), G + 7d w]`, and the last window is reported as partial when a further tick
  would still fall in it. At each window's end the versions table is taken as of that end: the recorded versions with
  the continuation's closes and opens, each in from the record time of the event it makes (a step whose op the events
  entry does not list makes no event and is in from its instant). Section 14's history lines run on the chains of the
  entities the window touched, and section 10's `event:matches_transition` and `event:transition_matches` on the
  window's stored event rows against the chain each touched entity has by then: its version in force at the window's
  start and the versions the window made. A `c` is not expected, since a continued stream makes none and the recorded
  events hold each entity's. Both are the engine's own checks, `history_shares` and `events_shares`, not a restatement.
  One violating entity fails the window's line, and the report names the line, the stream and the ordinal of the
  first entity that fails it (its place in the recorded history, never its key, as no report carries a value of the data); for an events line it also gives that entity's first row in the window (its number in
  the stream), and for a history line no row, since no one row of the recorded history is the entity's. When the
  record fails at a tick, ticks from it on are not checked: the report gives `checkedThrough`, the order line reads
  "pass through" that tick, the window the checked ticks fall in is cut short, and `notChecked` names the ticks and
  windows left unchecked (the window holding the failing tick among them). A stored tick is parsed only when its bytes
  equal the regenerated ones, and a file larger than the regenerated tick is a record failure that is not read. Entities a window did not touch are not read again, and
  stored rows are read one tick at a time with only the current window's kept.
- **Not yet checked.** (The amendment of 2026-12-22 replaces what this says of the privacy receipt.) The privacy receipt: a `flux-clone-leaf/1` genesis leaf carries no receipt digest, so the line
  says "none recorded" and is never a pass; it lands with the genesis gate that adds the digest and compares it with
  the bundle's signed statement. The entries and the divergence line: no entries log exists, so the line says "no
  entries". The statistical lines of this section. None of the three decides the exit code yet.

## Amendment of 2026-12-03: export, fork and gc

- **Status.** `fluxsim clone export`, `clone fork` and `clone gc` are built (`export_clone`, `fork_clone` and
  `collect` in `flux_engine.clone`, the facade callables `clone_export`, `clone_fork` and `clone_gc`).
  [ADR 0045](./0045-a-living-clone-is-reached-through-one-api.md) lists them as built.
- **Export.** `fluxsim clone export CLONE --to DIR [--through N] [--bundle B] [--state-dir S] [--json]` writes the
  clone as of tick `N` (default the committed tick) as a run, `DIR/runs/<run id>/`, that `fluxsim verify` takes as it
  takes any run. The clone is verified through `N` first, as `clone verify` checks it, and one that does not hold is
  refused, naming the line that fails (exit 1). The recorded run's files are copied as they are, except the ones the
  clone changed: each events emit is the recorded emit followed by the clone's stored ticks 1 to `N` (less the events that
  the amendment of 2026-12-23 on several streams leaves out); each continued
  history's emit is its versions table as of tick `N`, built by replaying the clone's closes and opens on the
  recorded rows. Two checks run before anything is written: the unchanged rows render to the recorded history emit
  byte for byte, and the rendered table decodes to the versions table the verification used. The seam attestations
  of the changed emits, `plan.json`, `run-digest.json`, `lineage.ndjson` and `receipt.json` are written again.
  `plan.json` gains a top-level `clone` member (`cloneId`, `through`, `head`, the leaf format and `genesis`, the run
  digest of the recorded run the clone continues), a closed shape that `verify` refuses (`FLX-2102`) when it is
  anything else, so the plan digest, and the run id derived from it, are the export's own. The recorded run's plan,
  run digest and receipt are read once and must be the ones the verification was made against, or the export stops.
  The receipt declares no golden baseline: the baseline a bundle declares is the recorded run's, not an export's.
  The golden leg of `fluxsim verify` reads an export as follows. With no golden record for the simulation in the
  state directory it compares nothing and says so, which is not a failure. With one, the record's run digest must be
  the member's `genesis`, every component that is not an emit (population, events, journeys, delivery, assignment,
  decisions and the rest) must equal the record's, and only the emits the bundle's `continuation` block continues
  (its histories and the events emits that read them) may differ; anything else that moved is not reproducible
  (exit 1) and the report names it. When the continued emits moved, the leg is not checked (`verify` does not
  regenerate them) and says so; it is reproducible only when nothing moved. `--update-golden` on an export is refused. `fluxsim replay --assert-digest` on an
  export, like `fluxsim replay` and `fluxsim apply --run-id` on one, reports `FLX-2102`: an export is not a recorded run, and the way to replay a clone is `fluxsim clone replay`. What `ship` wrote for the recorded run (the scorecard, the evidence report,
  the accuracy and calibration records, the sink receipts and any `fidelity-record-*.json`) is left out, because a
  record of a committed slice of the recorded run is not one of the export; the report names what was left out, and
  `ship` run on the export gives it its own evidence. The run is staged inside the target, as `DIR/.export-<hex>`, and
  renamed into `DIR/runs/<run id>` in one step, so a failure leaves nothing. Only `DIR/runs/<run id>` must not exist;
  `DIR` may exist or be missing. No link is followed. The folders the export makes (`DIR`, `DIR/runs` and any above
  them that were missing) are made with `mkdir` for the owner alone (`0700`, whatever the umask), and one that is
  there by the time the export creates it is held to the rule below, not taken. `DIR` and `DIR/runs`, when they
  already exist, must be owned by the user and closed to group and other write, or be sticky and owned by the user
  or root, as `/tmp` is (the rule `clone gc` holds a folder to): another user could change what is in them. A `DIR` that is, or lies under, the clone directory or the
  recorded run's directory, however its letters are cased, is refused, as is a target that cannot be written, each naming the path and no data.
  Exit codes: 0 when the run is written; 1 for a clone that does not hold (`FLX-3407`, as for `fork`), a target
  run directory that exists, an untrusted `DIR` or `DIR/runs`, a `DIR` inside the clone or the recorded run, a
  link in the way (`FLX-2118`) and a target that cannot be written; 2 for a `--through` outside the committed
  ticks and a clone with no committed tick.
- **Fork.** `fluxsim clone fork CLONE --clone-dir NEW [--at K] [--ttl DURATION] [--bundle B] [--state-dir S] [--json]`
  verifies the clone through `K` first (default the committed tick), and a clone that does not hold is not forked. The
  new clone has a new clone id and the parent's history, genesis, input digest, kernel, tick size and recorded run, so
  it has the same privacy receipt and the same budget; nothing is refreshed. Its leaves and stream files for ticks 1
  to `K` are copies of the parent's, so its head through `K` is the parent's: a stream file is a file clone where the
  filesystem has them, made only of the file the fork's check saw, and otherwise a copy checked against the digest the
  parent's segment manifest names. It carries the entries in force by `K` in its own log. It holds a checkpoint at
  `K`, written from the regenerated world, and its genesis checkpoint: a parent's checkpoint binds the parent's clone
  id, so none is copied. `clone.json` gains an optional `fork` member: `parent` (the parent's clone id), `tick`,
  `head` and `expires`. `clone resume NEW` carries it on from `K`. `--ttl` is a fixed ISO 8601 duration above zero of
  days, hours, minutes or seconds, as a tick is; it stamps the expiry and only marks the fork as collectable. The
  new clone's directory is missing or an empty directory the user owns; it may not be the parent's directory or lie
  under it, and the folders above it that the fork makes are for the owner alone (`0700`, whatever the umask), so a
  sweep of them is not refused for their mode. A refusal exits 1 and a bad `--at` or `--ttl` exits 2.
- **Gc.** `fluxsim clone gc PATH [PATH ...] [--dry-run] [--json]` is the only thing that removes a fork. Each path is a
  clone directory or a folder whose immediate children are clone directories; nothing is searched below that. A clone
  is removed only when its `fork.expires` has passed, no writer holds its lock (the lock is taken without waiting), the
  user running the sweep owns it, neither it nor the folder that holds it grants group or other write permission (a
  sticky folder is taken when root or the user owns it), and nothing in it is a link or an entry other than a plain
  file or directory. A `clone.json` that cannot be read as a manifest, whatever is wrong with it, keeps the clone. A
  clone with no expiry is never removed. The clone is renamed to a hidden name in its folder, then only the names a
  clone directory writes are removed, each through the descriptor of the directory that holds it, so no link is
  followed; a clone that holds anything else stays, and the report says why. If the hidden name then holds another
  directory than the one checked, that directory is renamed back and nothing is removed. A removal a sweep left half
  done is finished by the next sweep of its folder while it still holds `clone.json`, `leaves.ndjson` or `segments`;
  a directory with the hidden name that holds none of them is kept. `--dry-run` lists what would be removed and removes nothing. The report
  lists what was removed, what was kept with the reason, and what has not expired. A clone that is kept is not a
  failure: the sweep exits 0 whenever it ran, and 2 for a path that does not exist, before anything is removed.
- **What this replaces.** The status lines of the amendments above that said the exports come later (the amendments of
  2026-12-01 on what is built and on checkpoints and resume, and the line in the section on `verify` that says
  `export` comes later) are replaced by this one: export is built.

## Amendment of 2026-12-04: folders above a clone

- `clone start` and `clone fork` make the folders above the clone's directory that are missing
  for the owner alone (`0700`, whatever the umask), as the export does, and on a failure remove only the folders they
  made themselves.

## Amendment of 2026-12-17: the entries log

- **Status.** Section 6's entries log is built: `entries.ndjson` in the clone directory,
  `fluxsim clone entry add CLONE FILE` (`add_entry` in `flux_engine.clone.run`, the facade callable
  `clone_entry_add`), `fluxsim clone replay --entries FILE`, the entries line and the
  `divergence:klPerWindow` window line of `clone verify`, and a fork that carries the entries in force
  by its tick. The Simulation's `spec.clone.open` is read as flux-spec 0.6.0's schema states it; the tick
  still comes from `--tick` and the window is still `P7D`, as the amendments above say.
- **What an entry can change.** An `open` key is `<exposeId>.<path>`, and this engine names three paths
  under a continued history's emit: `end.hazardPerYear` (a multiplier on the hazard of ending),
  `dwell.rate` (a multiplier on the rate at which an exponential dwell ends a version, so 2 halves the
  dwell) and `transitions.<column>` (a row of a tracked column's `transitions`). A group is a level of
  each column `by` names, and version 1 groups by tracked columns only; a row's `by` holds its own
  column, whose level is the state the row leaves. A histogram dwell and the history's own `length` are
  not re-timed in version 1, so `dwell.rate` is open only when every dwell a version can draw is
  exponential. An `open` key this engine does not change is not refused when the clone starts: it takes
  no entry, and `entry add` says why. A multiplier is refused outside `times`, past `klPerWindow` over its
  parameter's groups, and, when its parameter declares `klPerDecision`, when its own divergence
  `m ln m - m + 1` passes that cap; a multiplier is refused, never pulled back.
- **When an entry takes effect.** `from` is the first tick not yet generated. A stream takes steps past
  the end of a tick to find the events recorded in it (a `dayBefore` end, or a TIMESTAMP chain whose
  records are dates), so the law an entry sets holds from one past the latest step start the tick before
  could take, at the first instant of the chain's unit after it. Every step a clone has taken, written or
  waiting on its lag, starts before that instant and stays as it was. A version open across it is
  re-timed on its one recorded quantile, by the change of time of section 6, and so is a version a
  multiplier of 0 kept from changing, which a later entry with a multiplier above 0 ends. The arithmetic
  is the kernel's binary64, piece by piece, and a multiplier of 1 on every piece gives the kernel's draw
  bit for bit.
- **The leaf.** A tick's `entries` is the SHA-256 of the lines of the entries that take effect at it, in
  the order the log holds them, each followed by a line feed, as a stream's tick digest is taken; it is
  `null` for a tick no entry takes effect at, so a clone with no entry keeps every byte.
- **A clone no process runs.** `entry add` takes the directory's lock, so a clone that is running or
  paused refuses it; version 1 has no entry over the control file of ADR 0045. The bundle and the
  recorded run are read as a resume reads them, to know the parameters and their law. A writer that
  opens the clone cuts a part of a line a crash left at the end of the log; a last line that reads as a
  whole entry but lacks its line feed, and a log above its size cap, are refused rather than cut.
  `clone replay --entries FILE` refuses a FILE that does not exist.
- **A row nothing fits.** When no value of the tilt path is within the cap, the proposal is refused and
  nothing is written, rather than an entry of the bundle's row: a row of the grid is rarely the bundle's
  row exactly. An entry whose row is the bundle's row returns its group to the bundle's law.
- **Verify.** The log is read into the regenerated world, so a deleted, changed or reordered entry fails
  the record line at its tick, and a resume refuses it. The log is also replayed under the rules that
  accepted it (shape, `seq` and `from`, each multiplier's range, the groups of a parameter and the caps),
  and an entry whose `from` is past the tick after the last committed one does not hold either; a log
  that does not hold fails the entries line, which now decides the exit code, and every entry in force is
  named by the digest of its line. An entry the law can apply is applied even when it breaks a bound, so
  the regenerated world and the window lines are the log's as written; one it cannot apply (a parameter
  that is not open, or a group or a value of another shape) is left out of the law, and its line stays in
  its tick's digest. A window in which a parameter that declares `klPerWindow` has an entry
  in force gets a `divergence:klPerWindow` line: each such parameter's groups are summed at the window's
  end and held to that parameter's own cap, and the line fails when one passes it. The window's
  divergence along entity paths, which section 8 reports beside it, is not reported yet. This replaces
  what the amendment on verify says of the entries and the divergence line.
- **Checkpoints.** A header's `entries` is the count of entries in force by its tick, and a resume
  refuses a checkpoint whose count is not the log's: a log that lost an entry is refused, never resumed
  past. `arrivalCursor` and `outcomes` stay 0. This replaces that part of the amendment on checkpoints
  and resume.
- **Threat rows.** C3: a proposal outside its bounds, past its caps or ranked by its author is refused or
  pulled back, and `from`, `author` and `seq` are the kernel's (`tests/clone/test_law.py`,
  `tests/clone/test_entries.py`). C5: deleting an entry fails `verify` at its tick, a resume refuses the
  clone, and a replay through that tick gives another head and is refused (`tests/clone/test_entries.py`). C11: a checkpoint whose entries count is not the log's is refused.

## Amendment of 2026-12-17: verify from a checkpoint

- **Status.** `fluxsim clone verify CLONE --from-checkpoint` (`verify_clone(..., from_checkpoint=True)`) is built.
  Without the flag verify is what the amendment on verify says: the whole clone is digested and regenerated from
  genesis, so its time grows with the clone's age. With it the time follows the tail. The mode is opt-in and is never
  a full verify (below).
- **What it does.** It restores the latest kept checkpoint before `--through` that holds (genesis is never restored,
  and a checkpoint at `--through` would leave no tick to check), digests the stored files and manifests of the ticks
  after it, regenerates those ticks from the restored world and compares each stream's bytes and each leaf with the
  stored ones, checks the order of their rows, and reads and replays the entries log. A clone with no checkpoint
  after genesis, and a `--through` at or before the first one, is checked in full, and the report's
  `fromCheckpoint` is null. A receipt entry past the last tick the reader loaded (a live writer has committed since) is passed over.
- **What the ticks up to the checkpoint rest on.** The restore is the one a resume makes, except that the checkpoint's
  row counts are not compared with the segments of every earlier tick. The receipt's head must be the head of the
  recorded leaves through its tick, the header's tree edge must give that head, its entries count must be the log's,
  and its clone id, plan digest and kernel must be the clone's (`FLX-3409` otherwise). Each entry of the log in
  force by the checkpoint must also be the one its own leaf binds: the leaf of the tick it takes effect at must carry
  the digest of the log's entries there, so an entry whose line was changed after it was bound is refused. The stream
  files, manifests and leaf lines of the ticks up to the checkpoint are not read again, so they bind nobody who
  can write the directory: a prefix tick changed together with its manifest and leaf, with the checkpoint's header
  and the receipt rewritten to match, passes. Only an edge and a head the writer left alone catch a change, and the
  full check is the answer. For that reason the document of a check from a checkpoint gives `head` as null, with the
  stored one in `storedHead`.
- **What the ticks after it rest on.** The checkpoint's state: its body (each entity's cursor and the events that
  wait) and its row counts. No leaf binds them; the receipt names the header by descriptor and the header names the
  body, and the store's reader checks the stored size and then the digest of each blob before a byte is parsed, so one
  changed byte of a kept checkpoint is refused (`FLX-3409`; `tests/clone/test_verify_from_checkpoint.py`). Whoever
  can write the directory can write a header, a body and the descriptors that name them, which leave the head and
  the edge as they were, and a tail regenerated from that state; that is the forgery section 4 states as the trust
  assumption, and the full check is the answer to it. A row count that is not the stream's moves the keys of every
  later row of a stream that keys by its row number, which the tail regenerates and compares, so it shows as a tail
  that does not hold (the report then says the checkpoint may not hold, and a resume would refuse it as `FLX-3409`);
  a stream with no row in the tail does not read it. The entries log commits to entries, not to checkpoints.
- **It is never a full verify.** The report's `scope` is `from-checkpoint` (`full` otherwise), `fromCheckpoint` names
  the checkpoint's tick and head, `record.verifiedFrom` and the order line give the ticks that were checked, and
  `skipped` lists in words what was not done: the ticks up to the checkpoint, the window lines, the checkpoint's
  state and its row counts. The command ends with "this is not a full verify" in place of "the clone holds", and its
  exit code reads the ticks after the checkpoint, so a pass is a pass of those. A pass does not mean the next resume
  accepts the checkpoint, which still compares its row counts.
- **What it does not run.** The window lines. The versions table they read is made by every step the continuation
  took from genesis, and a checkpoint holds no row, so the lines of a window cannot be run from one without
  regenerating the ticks before it. The windows are laid out from the first tick checked, the first of them is
  partial when it starts inside a week, and the `divergence:klPerWindow` line, which reads the entries and not the
  table, still runs. `clone export` and `clone fork` regenerate the whole clone and never use the mode.
- **What is left that grows with age.** Opening the directory lists its segments and reads the leaf lines, the
  directory's check lists its layout and recomputes the head over the leaves, and a restore recomputes the head of
  the leaves through the checkpoint. Each is small beside a digest and a regeneration of every tick: a clone of 6,400
  ticks spends about 0.4 seconds on them, where the full check spends a digest and a regeneration on every tick, on
  the order of a millisecond each.

## Amendment of 2026-12-18: proofs and a signed head

Section 3's tree could prove inclusion and consistency, and nothing asked it to. `fluxsim clone prove` and `fluxsim
clone head` ask it (`flux_engine/clone/prove.py`).

- **Inclusion.** `clone prove CLONE --leaf TICK` writes a document: the leaf of that tick, as text, the audit path
  (RFC 9162 section 2.1.3) and the head of the tree through the clone's last committed tick. Leaf `k` is the leaf of
  tick `k`, and leaf 0 is genesis. The document is canonical JSON, `format: flux-clone-inclusion-proof/1`, and its
  members are closed.
- **Consistency.** `clone prove CLONE --consistent-from TICK` writes the proof (section 2.1.4) that the head at that
  tick is a prefix of the head now, as `flux-clone-consistency-proof/1`.
- **Checking.** `clone prove --check FILE` needs no clone. The leaf must be a clone leaf of the tick the document says,
  and the path must reach the head. That says the document agrees with itself, and the report says what no trusted
  source settled: the head it reaches, the head a consistency proof starts from, and the tick it ends at. A path does
  not fix the size of the tree it reaches into: a leaf in a left subtree checks the same under a root whatever the
  right side holds, so the tick a proof ends at is the document's claim until the clone or a signed head gives it.
  The sources are the clone (whose id the document must carry), `--head` and `--old-head`, and a signed head given
  with `--checkpoint` and the public key that signed it as `--trust-key`, under the origin of the document's clone or
  `--origin`. Each source given is checked, and none replaces another.
- **The signed head.** `clone head CLONE --signing-key FILE` prints the head as a C2SP `tlog-checkpoint` inside a C2SP
  `signed-note`, signed with Ed25519: the origin line, the number of leaves (the committed tick plus one) and the
  root in base64, then a blank line and one signature line. The origin is `flux-clone/` and the clone's id, and is
  the name of the key; `--origin` names another. The key id is the first four bytes of the SHA-256 of the name, a
  newline, the type byte `0x01` and the public key, as the specification has it, and `--json` prints the verifier
  key text a signed-note reader takes. A reader checks the note against the public key it trusts, never against a
  key the note names. `clone head --check FILE --trust-key KEY` does it, and with the clone also checks that the clone
  has the signed head at that size. Signing keys are read as `--signing-key` is read elsewhere, as a 32-byte seed in
  a file, raw or hex.
- **What checks it.** The proofs are checked in the tests by a verifier written from the RFC's definitions that shares
  no code with `tree.py`, for every leaf and every old size of trees up to 17 leaves, and a changed leaf, node, head
  or tick fails both, as does a size that changes the shape of the path; a size that does not is the claim above, and
  a test pins that an anchor catches it. The signature of the signed-note specification's own example note is checked
  with `cryptography` alone, and the note this writes is read back by a second parser written in the test.
- **Not changed.** No tick, leaf, head or digest. No new error code: a document or note that does not hold is a result
  of the command (exit 1), not a refusal.

## Amendment of 2026-12-22: the privacy receipt line of verify

This replaces what the amendment on verify says of the privacy receipt.

- **The chain.** A `flux-clone-leaf/1` genesis leaf carries no receipt digest, and its format does not change.
  `clone verify` binds the receipt through the run the leaf cites, one link at a time, from the files the clone's
  `source.json` names: the run's `run-digest.json` hashes to the clone's genesis digest; `plan.json` hashes to its own
  `planDigest`, which that file names; and, for a plan that pins a profile and names a receipt (`privacyReceipt`, ADR
  0041), the run digest names the same digest and `privacy-receipt.json` hashes to it. Every file is read through a cap
  of 16 MiB with no link followed, since a clone directory only names the state directory it is read from. The chain
  recomputes no ledger: `plan` made it, and a receipt swapped or edited afterwards breaks a link.
- **The line.** `pass`, with the receipt's digest, only for a run that records a receipt whose links all hold. `fail`
  for a link that does not, which fails the report (exit 1). `none recorded` for a plan that pins a profile and names
  no receipt, `not applicable` for one that pins no profile, and `not checked` for a file that cannot be read (missing,
  a link, above the cap, not JSON). The last three fail nothing and are never a pass. In the JSON report
  `privacyReceipt` keeps its `status` and `detail`, takes the statuses `not-applicable` and `not-checked`, and gives
  the `digest` on a pass.
- **The badge of the report.** The report gains a `badge` (`text`, `reason`, `receiptDigest`), made by the function
  every surface uses (ADR 0045 section 7). It reads `verified` only for a full check, not one from a checkpoint, that
  passed with a receipt line of `pass`. Otherwise it names what the receipt chain gave.
- **Not yet checked.** The report ends with a line that names what it does not check, and `notYetChecked` lists the
  same in the JSON report: the statistical lines, arrivals and the population against its expected path, divergence
  along entity paths, and entries on dwell and on length rates. The line stays while it names anything.
- **Export and fork.** Both check the clone as `verify` does and refuse one that does not hold, so a receipt line that
  fails now refuses them too (`FLX-3407`), with the message naming the receipt.
- **Not changed.** No tick, leaf, head, plan or run digest, and no error code. `verify` still takes no lock and writes
  no file.

## Amendment of 2026-12-22: the key of an exported version

- An export copied the surrogate key of an entity's version before onto each version the clone added, so several rows of an
  exported history had one primary key. Each now takes the key KERNEL-SPEC-2 section 8.8 gives it: the rows a history gains
  go by start, entity, then version, and the one at place `p` takes the key of row `N + p`.
- The place counts every version that starts before it, one still waiting on its lag included, so a version has the same key
  in every export that holds it. An export of a fork has the keys of the clone it was made from until the fork takes an
  entry of its own: from then on the two gain different rows, and each numbers its own.
- A version whose row is past the room of its key is refused (`FLX-3403`), as section 8.8 refuses any continued row there.
- `verify` numbers no added version, and none of its lines reads that key. So the export's check that its table is the one the
  clone was verified against compares every cell but the key of an added version.
- The run id of an export comes from its plan, which names no key: an export made again has the run id it had, with other
  bytes and another run digest.

## Amendment of 2026-12-22: the statistical lines of verify, transitions and ends

Section 8 asks for statistical lines on every window. This adds the first two, and replaces what the amendment on verify
says of them.

- **What each window gets.** `clone verify` gives each window a `statistics` list, with up to two lines for each
  continued history. `transitions`, for a history with a tracked column: the changes that left each level, against the
  row in force at each change, entries applied, scored by the G statistic with cells that expect fewer than five pooled
  and each level's G scaled to the mean the chi-square law expects of it. `ends`, for a history with a hazard: the ends,
  against the exact hazard of every instant a version stood at risk. Each line gives its status, its score as a normal
  `z`, its CUSUM, its limit, the tests it has made and its counts. The lines read the steps the verify regenerates. They
  check that the engine draws from the law the bundle and its entries declare; that the stored rows are those steps is
  what the record line checks.
- **What waits.** A window with too little to test is `not-checked`, never a pass, and its counts wait for the next
  window. Whether there is enough must not depend on where the changes went, and a count of changes would: an entity
  leaves a level again only if it came back. So a test counts an entity once for each level it leaves, and its next
  change from that level waits for the level's next test. A level that fewer than about ten entities ever leave is
  never tested. The ends wait for enough exposure. The last window is not scored while it is partial, so a verify at any
  `--through` scores the same full windows and gives them the same scores.
- **A record lag.** An entity whose event waits for its record time is not advanced, so its later steps are seen late.
  Its exposure is counted only as far as it has been looked at, and a late step counts in the window still open.
- **When a line fails.** A CUSUM with reference value 0.5 runs over the tests of each line. The line fails, and with it
  the report (exit 1), when the CUSUM passes `start + ln(lines) + 2 ln(max(tests, 12) / 12)`, for `lines` the
  statistical lines of the clone. Under a fixed limit every lawful clone would fail once it is old enough. This limit
  rises as the time-varying threshold of Huang and Veeravalli does (arXiv 2408.05817, equation 7, `r = 2`), whose
  chances of an alarm add up to a bounded sum. Their proof needs independent observations and the CUSUM of the log
  likelihood ratio, and these scores meet neither in full, so it gives the shape and the simulation gives the rate.
  Repeated verifies of one clone look at the same tests again and add no chance of their own.
- **How the limit is set.** By simulation, as section 8 says: the upper end of the 95% interval of the share of lawful
  clones that fail is at or under 1 in 1,000 whole clones, in every world simulated, over 1,040 tests (twenty years of
  weekly windows) and up to 24 lines. Past either the rate is not measured.
  `tests/accuracy/clone/limits_run.json` records the worlds, the seeds, the rates and the departures caught. The engine
  holds the digest of the code the limits were measured with, and a test fails when that code changes and the limits
  were not measured again.
- **A row an entry gives.** The changes of one test are all draws of one row. Changes from a level on the bundle's row
  are one group, and each row an entry gives has a group of its own, by the levels the entry is for and the instant it
  is in force from; a row that replaces another starts a new one. The level, the other levels and the law in force are
  known before a change is drawn, so the grouping selects on nothing the draw decides. When a row gave
  too few changes for a test before another replaced it, they are never tested. They stay in the count of the changes
  that wait, which the line gives beside the number it tested.
- **What it sees.** The lines find a departure in proportion to the events a window holds. With about five ends a test
  a hazard 20% above the law's is seldom found; with 50 it is found within months. A pass on a small clone is weak
  evidence, and the counts in the report say how weak.
- **What "holds" means for export and fork.** Both refuse a clone that does not hold (`FLX-3407`). There, a clone holds
  when its record, its order, its entries log, its privacy receipt and the enforced lines of every window do. The
  statistical lines are left out: a lawful clone fails one by chance, its rows are still the ones the bundle, the
  seed and the entries give, and nothing could ever clear the alarm, so a refusal would lock it for good. Export and
  fork go on and name each such line with its first failing window, in the text output and as `statisticalAlarms` in
  the report. That report is the only record: the exported run does not carry the alarm, since its plan would then
  depend on the limits of an engine version, and a fork's own verify fails on it too. An alarm is either chance or
  draws that do not follow the declared law. `clone verify` still exits 1 on one, its JSON report says which it is
  (`holds` and `statisticalAlarms` beside `ok`), and the badge does not read `verified`.
- **Not run.** A verify from a checkpoint runs no statistical line, as it runs no window line.
- **Not yet checked.** The lengths of versions and the window at the seam, arrivals and the population against its
  expected path, divergence along entity paths, and entries on dwell and on length rates.
- **Not changed.** No tick, leaf, head, plan or run digest, and no error code. No digest, receipt or badge covers the
  statistics; the badge follows the report's result, as it does for every line.

## Amendment of 2026-12-22, later: arrivals

- **Status.** Section 2's new entities and section 7's envelope are built. A history's continuation entry may declare
  `arrivals: {perDay, month, dayOfWeek, hourOfWeek}`, `perDay` a decimal string and the factors those of a `rates` entry
  (ADR 0025 section 2). The rate at an instant is `perDay` times the factors there. A clone's population can then grow; the
  consequence above that it can only shrink holds for a history that declares none. KERNEL-SPEC-2 section 8.8 states the
  draws, and `flux_engine/clone/arrivals.py` holds them.
- **How a candidate is drawn.** Candidates are numbered from 0 on a path of their own, `arrive`. Each has a gap to the
  one before (an exponential at the envelope, in whole milliseconds), a thinning test, a pick for its parent and its first
  levels, all addressed by its number and none by a tick. A candidate that is kept is entity `E + m`.
- **The envelope** is `perDay` times the product of each factor's own largest weight, times the high end of `times` that
  `spec.clone.open` gives `<exposeId>.arrivals.perDay`. The product of the largest weights is taken even where they never
  fall on one instant: it is one number read from the declaration, at the price of more candidates that are not kept.
- **The key in `open`.** With `arrivals` declared, its `times` sets the envelope, and so which entities come. The envelope
  cannot widen later without moving every candidate, so the key must state its largest multiplier: a bound with no `times`
  is refused (`klPerWindow` alone lets a multiplier pass 1 and names no end), as is one that cannot be read, and one with a `by`,
  since what a group means for an entity that is not there yet is not decided. Any other key at or under `<exposeId>.arrivals`
  is refused as well: opening a factor later would widen the envelope of clones already started. `klPerWindow` beside `times` is fine. An entry on
  it is still refused, as before: an entry that changes the rate is later work, and the envelope is fixed now so that it will move
  no clone started today. With no `arrivals` declared the key does what it did: nothing, and `entry add` says the engine
  does not change it. Such a clone keeps its bytes.
- **A new entity's row.** The natural key goes on from its layout, so it must be a STRING or uuid identifier or an INT with
  no range and no bins; the built-in demo world's key is spread over a range, and it takes no arrivals. A key that follows an identifier format (ADR 0030) is refused with
  `arrivals`, by name: its values are dealt over the entities genesis has. An entity past the
  room of that key is refused (`FLX-3403`) at the tick it comes in, whether or not the tick writes an event of it. The parent is the parent of a recorded
  entity picked uniformly, so parents keep their shares in expectation; the `children` a parent declares lay out genesis and do
  not bound what comes after, and a `one_to_one` parent is refused. The other columns are drawn at row `N + m` of the
  history's emit. That number addresses drawn cells and nothing else. A row the history's versions table gains, a new entity's
  first version or any later version, takes its surrogate key from row `N + p`, `p` its place among the inserts: two
  numbers, which differ as soon as a candidate is not kept or an older entity changes. What cannot be drawn from that row alone is refused at `plan`, by name.
- **`plan`** prints the rate, with seasonal factors its mean over the first 365 days too, the envelope, and how long the natural key has room for at the envelope.
- **Checkpoints.** The header's `arrivalCursor` is the number of candidates, kept or not, by the tick's end, over every
  continued history an events emit reads. A resume draws the gaps again from the seed and refuses (`FLX-3409`) a header that says another
  number, a body that does not name exactly the entities that came, and a cursor that has one arrive at another time or in
  another state. This replaces what the amendments of 2026-12-01 and 2026-12-17 say of `arrivalCursor`.
- **Verify.** Every tick is regenerated, so an arrival that is missing, added, moved or altered fails the record line. In
  the window lines, an entity whose first version opens in the window must have one `c`, with nothing before it; a `c`
  of any other entity is a row no change made, and fails, as before. A failing new entity is named by its ordinal, `E` or
  more. Of the statistical lines, `transitions` scores the changes of new entities with everyone else's, since they are draws of the
  same rows. `ends` follows the entities at `G` alone: the end of a new entity is neither counted nor expected, so the line stays true
  but says nothing of them, and `notYetChecked` names those ends for a clone with `arrivals`. The check of a window's number of arrivals against its rate, and of the population against its expected path, is
  not built; `Arrivals.expected_between` gives the expected number exactly.
- **Export.** `clone export` refuses a clone whose history declares `arrivals`, by name. An export builds each
  entity's versions on its recorded rows, and a new entity has none; writing them, with the keys of rows `N + p`, is later work. `clone fork` carries them.
- **What is bounded.** The envelope is at most a million candidates a day, and a tick expects at most a million (`FLX-3406`).
- **What it costs.** A resume draws the gaps again from `G`, in chunks that are not kept: about 0.6 seconds for a year at
  1,000 candidates a day, and about half a minute for a year at the largest envelope, a million a day, scaled from 20 days.
  That is the gaps alone. The entities cost more, since each one is held in memory and takes its own steps: 30 daily ticks at 1,000
  new entities a day, 30,024 entities and 49,329 rows, took 14 seconds at best and up to 50 on a machine in use. At a million
  a day, three daily ticks had not finished after two minutes. The bounds above are not a promise that a rate is practical.
- **Threat rows.** C1: a header, a body or a cursor whose arrivals are not the seed's is refused, and `resume --from
  genesis` goes past it (`tests/clone/test_arrivals_clone.py`). C4: the entities are the same at any tick size. C7: the bounds above.
- **Borrowed.** Thinning is Lewis and Shedler's (Naval Research Logistics Quarterly 26(3), 1979), as ADR 0025 uses it.
  Addressing each draw by the event it is for follows Klein et al. (arXiv 2409.02086). Ciw 3.2.6 and Starsim 4.0.6 draw a number of arrivals for each
  interval or step, which would make an arrival depend on how time is cut, so this departs from them.
- **Not changed.** A clone with no `arrivals`: no draw, row, leaf, head, checkpoint or plan digest moves. No new error code.

## Amendment of 2026-12-23: every unique key of an exported version

- **What was missing.** An export gave each version the clone added a surrogate key of its own and copied every other
  column from the version before. A history whose contract declares a `unique` entity beside its primary one repeated
  that key: in one export, 200 of 249 were unique.
- **The rule.** Every column the contract keeps unique on all rows of the history goes on as the surrogate key does: the
  version at place `p` among the rows the history gains takes the value the column's layout gives row `N + p`. So it is
  a STRING or UUID identifier, or an INT with no range and no bins.
- **What is refused.** Any other unique key (`FLX-3403`, naming the emit and the column): one spread over a declared
  range, which a DATE or a DECIMAL key always is, and one that follows an identifier format. So is an events emit that
  reads such a key, since a version's place is not known when its event is written. `plan` and `clone start` make the
  check, so nobody meets it first at the export. The room of a short identifier is not checked there, since it depends
  on how long the clone runs: an export whose versions run past it is refused, as for the surrogate key. A clone started
  before the check is not held to it when it is resumed or checked; its export is refused by name, where it used to be
  written with the key repeated.
- **What is left alone.** A unique column the history sets itself: its validity start and end, its natural key and the
  columns of a relationship, which every version of an entity shares. Generation lays no key of the versions out there,
  and a recorded run repeats it as well.
- **Not changed.** No tick, leaf, head or plan digest. An export of a history with no other unique key has the bytes it
  had.

## Amendment of 2026-12-23: an export of several streams of one history

- **What was missing.** An export compared the versions tables of the events emits that read one history and refused
  when they differed. Each events emit draws its own lag, and a stream takes a change in when its own event of it is
  recorded. So with a lag on either, two sound streams stand at different places on one chain at almost any tick, and
  such a clone could not be exported at all.
- **The rule.** An export holds the last state every stream of a history knows. For each entity that is the changes all
  of them have recorded, which are the first ones of its chain, since every stream takes the same steps in the same
  order. The history's emit holds the versions these give. An event about a later change is left out of its emit. With
  one stream nothing changes: a version was already exported only once its event was recorded.
- **What the stored ticks say.** They stay the full record of what the clone delivered. An export is a state, so where
  events are left out its events emit is no longer every stored tick in full, as the amendment of 2026-12-03 has it. The
  other lines are the stored ones, in their order, each with the key it was delivered with.
- **Never silently.** The report, as text and as `eventsLeftOut` in the JSON document, gives for each stream how many of
  the events the clone wrote are left out, and the streams that have not recorded those changes. An export of a later
  tick holds the events once these have. The run that is written holds no such count, so the report is the only record
  of it. A stream whose lag is longer than the clone has run records none of its events. If its entry lists every op,
  the history is then exported as it was recorded; a change whose op the entry does not list makes no event there, and
  is taken in at its own instant.
- **Why not otherwise.** With the versions some stream has recorded, or with all events kept, `event:matches_transition`
  fails, since a version has no event in one of the emits or an event has no version. `verify` is not told that an event
  may be missing: it could not tell one that waits from one that is lost.
- **What is still refused.** Streams whose steps are not of one chain, or that made other versions of the same steps.
- **Not changed.** No tick, leaf, head or plan digest, and no key: the place of a version counts every version that
  starts before it, those that wait included. A clone with one events emit for each history exports the same bytes.

## Amendment of 2026-12-23: an entry's step rate

- **What was missing.** The check of the step cap before any draw read the bundle's own dwell. An entry on `dwell.rate`
  was held to `times` and its caps in nats, never to the 4,096 steps an entity may take in a tick. With a mean near that
  cap an accepted entry took an entity past it, the tick was refused (`FLX-3406`), and every resume met the same tick.
- **The rule.** Such a multiplier is judged when it is proposed, before its line is written, for a person's entry and a
  model's alike, after `times` and the caps in nats. It is refused when it could give an entity more than 3,615 expected
  steps in a tick, which leaves eight standard deviations of a Poisson count below the cap. The refusal names the largest value
  the group can take. The dwell is the shortest one a version of the group can have. An entity can move through every level
  in one tick, so its steps are bounded by the fastest rate it can meet, that of any other level at the bundle's rate among
  them. A multiplier of 1 or less is never refused by this rule. KERNEL-SPEC-2 section 8.8 states it.
- **What the bound costs.** Where the shortest dwell of any level alone gives more than 3,615 expected steps over what one tick can
  read, no group takes a multiplier above 1, whether or not an entity would stay in that level so long. With a daily tick
  and a lag of 8 days that is a dwell under 3.6 minutes. Such a bundle can run, when its entities leave the level quickly, and
  a faster dwell in another level brings them back to it more often: in one case four times the rate of a dwell of 14 minutes
  beside one of 43 seconds stopped the clone, which ran without it.
- **What one tick can read.** More than the tick, in three cases. A chain or records in days make it whole days, so with
  records that are dates and a tick of an hour, one tick in 24 reads a day. An event whose lag puts its record past the tick
  waits, and its entity takes no step until then, so the longest lag counts. No record falls before `G+`, so the first tick that
  reaches it reads every step since `G`: in that example, the 24th.
- **A clone that is already stopped.** 0.18.0 and later versions accepted such entries, so a stored log is not held to the
  rule: the clone opens, its committed ticks verify, and a tick a model's entry was made in is made again as it was. A
  person's entry with a lower multiplier (1000 is the bundle's own rate) for each group the fast entry names takes effect from
  the tick that was refused, and the clone goes on. It cannot reach steps drawn before that tick that a lag held back. If
  they alone pass the cap, the tick is refused again, and the way on is a fork at the tick before the fast entry's, which
  does not carry it; the ticks between are given up. A clone whose entry is of tick 1 has no such tick and is started again.
  The `FLX-3406` of such a tick says all of this.
- **What stays.** The check at the start of a clone compares the bundle's own expected steps with the cap itself: it leaves no
  room for chance, and it counts neither a lag nor the days before the first record when a tick is under a day. So a bundle
  whose own rate is within the cap for one tick can still meet `FLX-3406` at some tick. Making it
  as strict would refuse to resume clones that run today. Two other entries change no dwell
  and can add steps too: the next amendment holds them to the cap.
- **Not changed.** No draw, row, leaf, head or digest, no format and no error code.
- **Tests.** `tests/clone/test_entry_step_rate.py`, `tests/clone/test_entry_spans.py`, `tests/clone/test_law.py` and `tests/clone/test_proposals.py`.

## Amendment of 2026-12-23: rows and hazards under the step cap

- **What was missing.** Two entries change no dwell and can still take an entity past the 4,096 steps of a tick (`FLX-3406`). A
  row of `transitions` can send an entity to a short dwell more often, or keep it among short ones. A multiplier below 1 on
  `end.hazardPerYear` keeps an entity going that would have ended. Where a dwell is short enough, the clone ran only because
  its entities left that dwell or ended, and such an entry stopped it at a tick no resume got past.
- **The rule.** Both are judged on the bound of the amendment before this one, when they are proposed, for a person and a model
  alike. They are refused where an entity that stays in the shortest dwell is expected to take more than 3,615 steps over what
  one tick can read. Elsewhere an entity has room in whichever level it stays, so both are taken. Every dwell counts at the
  bundle's rate, also where an entry slows it, since a rate of 1000 is always taken again. A faster rate that an earlier version
  took and this rule refuses counts too, until another replaces it. A row is judged as it is held, after its caps in nats have pulled it back.
- **What is always taken.** The bundle's own row and a hazard of 1000 thousandths or more, since they are how a clone is brought
  back. A row of a column that no dwell, no hazard and no `by` of another open parameter reads, since it moves no rate. And a
  value that is in force already, which changes nothing: a model that gives one answer at every cadence is answered as before.
- **What the bound costs.** In a bundle with such a dwell no other row is taken, even one that sends fewer entities to it. Which rows are
  safe there depends on every other row and dwell, and a row that sends an entity elsewhere can bring it back sooner. The start of
  the clone is not refused instead: a clone that runs with no such entry keeps running.
- **A clone that is already stopped.** As for the dwell: the log still opens and its ticks are made again as they were. The
  bundle's own value for each group takes effect from the tick that was refused, a fork from before the entry
  leaves out steps a lag held back, and the `FLX-3406` says both. The bundle's own dwell may be what passed the cap, so it
  names the longer dwell and the shorter tick as well.
- **What stays.** A dwell given in bins, and the history's own `length`, are judged by their mean, as at the start of a clone.
  The bundle's own row is known by its whole millionths, and a state whose share is under one takes a whole one. In a row
  of more than about 2,000 states, most of them that rare, no row may count as the bundle's own, or one that does may give a
  state so much less than its share that the clone still stops.
- **Not changed.** No draw, row, leaf, head or digest, no format and no error code.
- **Tests.** `tests/clone/test_entry_spans.py`, `tests/clone/test_entry_step_rate.py` and `tests/clone/test_proposals.py`.
