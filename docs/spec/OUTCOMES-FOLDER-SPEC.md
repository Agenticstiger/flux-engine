# Moving a clone's outcomes: normative specification (format 1-0-0)

A model-assisted clone ([ADR 0044](../adr/0044-a-model-proposes-to-a-clone-the-engine-decides.md)) records what a
language model answered, and a replay reads the record and never asks a model again. This page fixes a folder that
carries the record to another machine, so the clone is replayed there to the same head with no model and no network.

The mode is planned and in no release. The two functions this page describes are in the `flux-engine-agentic`
distribution, which is not published, and no `fluxsim` command calls them.

Normative files beside this page: [`outcomes-folder-1-0.schema.json`](outcomes-folder-1-0.schema.json), the JSON
Schema of the folder's manifest, whose `$id` is
`https://agenticstiger.github.io/flux/engine/spec/outcomes-folder/1-0-0/FluxOutcomesFolder.json`, and
[an example](outcomes-folder-1-0-example.json).

## 1. Use

On the machine that recorded the clone:

```python
from flux_engine_agentic.outcomes_folder import export_outcomes

written = export_outcomes("clone", "clone-outcomes")
print(written.head)            # give this to the reader by another channel
print(written.may_be_private)  # read this before the folder leaves the machine (section 5)
```

On the other machine:

```python
from flux_engine.clone import replay_clone
from flux_engine_agentic.outcomes import OutcomeStore
from flux_engine_agentic.outcomes_folder import import_outcomes

moved = import_outcomes("clone-outcomes", "moved", assert_head=head)
replay_clone(
    "bundle",
    run_id=moved.run_id,
    through=moved.through,
    tick_ms=moved.tick_ms,
    assert_head=moved.head,
    entries=moved.path / "entries.ndjson",
    agentic=driver(store=OutcomeStore.open(moved.path, writer=False)),
)
```

`driver` stands for the code that builds the clone's `SkillDriver`, with a runner that has no client.

**What the folder does not carry.** A replay also needs the bundle, the recorded run, and the clone's skills with
the settings they had: how often each is due, its token budget, the policy, the model pin and the scenario notes.
The result names the run (`run_id`, `run_digest`), the simulation, the policy digests and the model pins, so
a part that is missing can be told by name. With another prompt, policy or pin the replay refuses with `FLX-4120`.

**An import is for a replay only.** The copy is not a clone directory, so nothing resumes it. Both functions write a
new folder and refuse a path that exists, so an import is never merged into anything. To go on with a clone on another
machine, copy its whole directory.

## 2. Layout

```text
OUTCOMES.json                  the manifest, written last
leaves.ndjson                  the clone's leaves, from tick 0 to the last committed tick
entries.ndjson                 the entries those leaves bind, a person's and a model's
outcomes.ndjson                one line for each call those leaves bind, in the order they bind them
outcomes/oci-layout            the store of ADR 0040, an OCI image layout
outcomes/index.json
outcomes/blobs/sha256/<hex>    the bytes of each outcome, once for each digest
```

The folder holds these and nothing else, and no link. The line files have the formats of the clone directory. An outcome or
an entry the clone wrote ahead of a tick that is not committed is not exported.

`OUTCOMES.json` is RFC 8785 canonical JSON with a line feed after it. It holds the format version, the head, the last
tick (`through`), the tick length in milliseconds, the digest and id of the recorded run, the simulation id, the
size and sha256 of each line file, and a digest of its own other members. It holds no path, host, user or time.
It lists no blob: each is pinned by its line in `outcomes.ndjson`, and the two layout files are worked out from those lines.

Both functions fill a hidden folder beside the target and rename it in one step, so a failure or a kill leaves no folder
at the target. A failure removes the hidden folder. A kill or a power cut leaves it: it is named `.outcomes-<hex>.tmp`, can
hold everything section 5 lists, and can be deleted. The folder and its files are for their owner alone (modes `0700` and `0600`).

## 3. What an import checks

`import_outcomes` makes every check before it writes anything. Each refusal is `FLX-4124` and names the tick and the skill
where there is one.

| Case | What refuses it |
|---|---|
| A damaged, missing or extra file, a link, a path outside the folder | the closed list of names, and the sizes and digests of the manifest and the index |
| A changed answer | the size and digest in its line, and the digest its leaf binds |
| An outcome that is foreign, planted, dropped, repeated or moved | the leaves: the index is exactly the calls they bind, one line each, in their order |
| A line with another kind, model name or count of tokens used than its reply | the reply itself: no leaf binds these three, so each is worked out from the bytes again |
| Changed entries | the digest of a tick's entries, which its leaf binds |
| Changed leaves | the asserted head |
| Everything rewritten to agree | the asserted head, when it came from a channel the reader trusts |

Three values are in no leaf and no reply, and an import takes them as they are. The replay refuses a wrong run id and
a wrong token budget of a line. **A wrong tick length can pass both.** The replay finds it only when an event falls in
another tick, so take the tick length from the person who gives you the head.

**Sizes come first.** The manifest is read up to its cap. Every other size is held to its cap before the file is opened,
and at most one byte past the size stated is read, which shows a longer file.

| What | Cap |
|---|---|
| `OUTCOMES.json` | 64 KiB |
| `entries.ndjson`, `outcomes.ndjson` | 64 MiB each; a line 64 KiB and 8 KiB |
| `leaves.ndjson` | 256 MiB; a line 1 MiB |
| One outcome | 16 MiB |
| All outcomes together | 4 GiB |

An export refuses to write what an import would not take. A line file whose lines average under 64 bytes is refused
before it is split, since no real line is that short.

## 4. What an import cannot prove

- **Who made the folder.** Whoever writes the whole folder can make it agree with itself under a head of its own.
  `assert_head` is therefore required, and the head inside the folder proves nothing. Take it from
  the person who recorded the clone, by another channel, or from a signed head
  (`fluxsim clone head`, [ADR 0043](../adr/0043-a-living-clone-runs-a-world-forward-on-a-clock.md)).
- **That a model answered.** The head binds the bytes that were recorded. It does not say that a model wrote them, or which one: the
  model name is the server's own claim.
- **How long a tick was.** See section 3: no leaf holds the tick length, and a slightly wrong one gives the same head.
- **That the replay will hold.** An import does not run the clone. Only the replay shows that the bundle, the run, the skills and
  these outcomes give the head.

## 5. What may be private in a folder

The engine puts no row of a source in a folder, no key of one, no statistic of a profile, no prompt and no API key. A
server's reply is kept as it came, so **what a server repeats is in the folder**, a prompt or a key included. None of
what is below can be blanked out, because a leaf binds the exact bytes. The result of both functions says how much of
it there is, in `may_be_private`:

| Field | What it counts or names | Why it may be private |
|---|---|---|
| `outcomes` | the calls recorded | a line holds the digest of its prompt, which lets someone who guesses the scenario notes confirm the guess, and the model pin and policy digest |
| `raw_replies` | the server's replies, kept as received | a reply holds its id and whatever else the server sent |
| `reported_models` | the model names the servers reported | a server may report a file's path, with a user's name in it |
| `replies_with_time` | the replies that state when they were made | they tell when the clone ran |
| `replies_with_text` | the replies that hold more than numbers under slot names and the members of a chat completion: words, a refusal, an answer that was cut, or a member the engine does not know, whatever it holds | such a reply can repeat the prompt: names of the contract, counts of the clone's entities and the scenario notes |
| `person_entries`, `model_entries` | the entries in the log | each names a parameter and a group of the contract, and the value that was set |

The leaves also name the clone's streams and say how many rows each had at each tick, and the manifest and the index hold the simulation id and the names of the
skills.

`replies_with_text` counts too many replies rather than too few: a server that adds a member of its own is counted in every reply.
It does not look inside a reply's id, model name or fingerprint, and numbers can carry a message too. Read the replies
themselves when the notes are confidential.
