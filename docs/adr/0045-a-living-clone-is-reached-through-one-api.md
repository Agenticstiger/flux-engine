---
title: "ADR 0045: a living clone is reached through one API"
---

# ADR 0045: a living clone is reached through one API: verbs, a built-in demo world, a control file, a terminal view and MCP tools, all thin clients of the engine facade, each showing the clone's privacy badge

## Status

Accepted 2026-12-02; partly built. It builds on [ADR 0043](./0043-a-living-clone-runs-a-world-forward-on-a-clock.md),
whose clock, leaves, checkpoints, sinks and threat model it leaves as they are, and on the engine facade of
[the Python API page](../reference/python-api.md). It changes the stop flag of ADR 0043 section 9's commands (an
amendment there records it). [ADR 0044](./0044-a-model-proposes-to-a-clone-the-engine-decides.md)'s model-assisted mode
would reach a clone through the same surfaces and add none of its own.

**Built:** the verbs `clone try`, `clone up` (targets `-`, a file and `kafka:HOST:PORT`, with `--ticks` or `--until`, `--profile`, and the demo world when there is no bundle), `clone status`
(with `--watch`), `clone pause`, `clone resume`, `clone speed` and `clone stop`; the control file with its
liveness probe; the clone records of `flux_engine.api` and the facade callables `clone_try`, `clone_up` (with
`detach`), `clone_status`, `clone_pause`, `clone_resume`, `clone_speed` and `clone_stop`; the built-in demo world; `clone export`,
`clone fork` and `clone gc`, with the facade callables `clone_export`, `clone_fork` and `clone_gc` (the amendment of
2026-12-03 in ADR 0043 says what each does); the
badge's "declared numbers only", "unverified" and "receipt verified" readings, and "verified" in the report of
`clone verify` (the amendment of 2026-12-22 below); `fluxsim mcp` (section 6), with its read tools (list,
status, peek, try), its prepare and complete tools for start (detached), pause, resume, speed and stop, the clone
skill, and the `[mcp]` extra; and the terminal view, `clone tui`, in the `[tui]` extra (a list of the clones under a
root, a clone's detail, the `:` palette for pause, resume, speed and stop as the `tui` surface, `?` and a footer for
the keys, and `--read-only`, also spelled `--readonly`); the server tools and the palette entries for fork, export and
collect (the amendment of 2026-12-17 below). The server has no tool for `verify` yet.

**Not built:** `--local` for a resume or through MCP (`--local` on `up` and the Kafka target are built: the amendments of 2026-12-21 below); and a "verified" on any surface but the report of `clone verify`, which waits for a signed verify record (the amendment of 2026-12-22 below).

## Context

**What exists.** `fluxsim clone start`, `step`, `resume`, `status` and `replay` run a recorded world forward into a
clone directory. To see a clone today a person runs `fluxsim run`, copies the run id it prints, writes the
`continuation` block by hand, starts the clone and reads NDJSON segments from the directory. Pause is a signal, a
running clone's pace cannot change, `status` is one reading, and nothing else can drive a clone: `flux_engine.clone.run`
is internal, there is no MCP server and no skill names a clone. The README still calls the living clone proposed.

**Borrow before build.** In the repository: the facade `flux_engine.engine` (one `async def` per stage over
`asyncio.to_thread`, keyword names that hold, `envelope`), the governed records of `flux_engine.api`, the clone driver's
signal handling and tick boundary (`clone/run.py`), the clone directory's single-writer `flock`, lock-free readers and
no-follow opens (`clone/directory.py`, `safeio.py`), the Kafka sink and its audience gate (ADR 0038), the `--json`
envelope (RESULT-SPEC), the cold-path guards (`tests/test_startup_budget.py`) and the skill check of
[ADR 0033](./0033-agent-skills-drive-fluxsim-and-a-check-keeps-them-in-step.md). Read for the surfaces, pattern only unless
named: ShadowTraffic's sample mode (`--stdout --sample 10`, `--watch`; commercial), Materialize's load generators (one
statement starts a named multi-table world with a tick interval and a stop tick; BSL), Neon's branches (a fork with a
time to live; the service is commercial), Temporal's event history and its pause, signal and reset controls, k9s
(Apache-2.0: a `:` command mode, `?` key hints, a read-only mode), Textual (MIT: a command palette, a footer of key
bindings, headless tests through `run_test`), the official MCP Python SDK (MIT: stdio servers, tool annotations such
as `readOnlyHint` and `destructiveHint`), the Neon and Supabase MCP servers (a read-only switch, one project per server,
prepare then complete for risky steps), Testcontainers (a module that hands back a broker's address) and the
`apache/kafka` image (a single-node broker with no configuration), and cosign's verify output (a list of the checks it
performed). The receipts, with versions and licences, are in the change that adds this record.

## Decision

### 1. One API, every surface a thin client

- **The records** of a clone's surface are governed and live in `flux_engine/api/clone.py`, under the package's rules:
  immutable dataclasses and Protocols, tuples for plurals, no float, no logic. They are what a reading returns: a clone's
  view (its id, tick, head, `G`, tick length, reach, rows per stream, checkpoints, state, pace, ticks per second, lag
  and badge), one tick of a sample, the badge, and the result of a control request. Adding them moves
  `__api_version__` from `"0.1"` to `"0.2"`.
- **The entry points** are clone callables on the facade `flux_engine.engine`, one `async def` per verb, by its
  rules: the bundle or clone directory positional, everything else by a keyword whose name holds from its first
  release, a soft `timeout`, and a `StageResult` that `envelope` turns into what `fluxsim clone <verb> --json` prints.
  The facade stays orchestration: the work is done by the clone package (`clone/run.py`, `clone/control.py`,
  `clone/demo/`), which no surface imports.
- **A clone that runs on outlives a call.** A facade call runs in a worker thread, its `timeout` only stops the
  waiting, and a signal handler is set only on the main thread, so a clone without a stop condition is never run
  inside a call. `clone_up` with `ticks` or `until` runs to its stop as any stage does; with `detach=True` it starts
  `fluxsim clone up` as a child process (a list of arguments, never a shell), returns once that process has
  written its first acknowledgement to `live.json`, and from then on the clone is steered only through the control
  file. The MCP server starts clones this way.
- **Every surface reaches the same stage functions.** The terminal view, the MCP server, a later local daemon and a
  host application call the facade callables and the stage functions they wrap
  (`flux_engine.clone.stages`). The command line calls the stage functions, so all of them render the same records. No surface reads a clone
  directory, computes a digest or a badge, or starts a clone by any other route, so one genesis call and one badge
  function serve all of them.

### 2. Verbs

| Verb | What it does |
|---|---|
| `clone try [BUNDLE]` | genesis and ten ticks in a temporary directory at pace `max`, printed tick by tick, then the directory is removed; with no bundle, the built-in demo world (section 3); `--ticks N`, `--rows N` (rows shown per stream and tick), `--watch` (run again whenever a file of the bundle changes), `--save DIR` (write the demo bundle out, to edit and watch) |
| `clone up [BUNDLE]` | runs the genesis itself (the built-in demo world with no bundle; `--profile` for a bundle that pins one), records the run id in the clone, starts the clone and keeps it running until a stop; `--to` names where rows go besides the clone directory (`-` for standard output, a file or `kafka:HOST:PORT` (with `--to-opt` for the last)), `--clone-dir` (default under the state directory, named from the Simulation), `--tick`, `--pace`, `--behind`, `--ticks N` or `--until T` |
| `clone status CLONE` | one reading, lock-free apart from the liveness probe of section 4; `--watch` re-reads every second until interrupted and shows ticks per second and lag |
| `clone pause CLONE` | asks the running clone to stop after the tick in hand, commit it, write a checkpoint and wait |
| `clone resume CLONE` | two cases, told apart by the directory's writer lock: a clone whose process holds the lock is asked to run on, which un-pauses a paused clone and leaves a running one as it is, saying it is running; a clone no process runs is resumed from its latest checkpoint, or from genesis with `--from genesis`, as today |
| `clone speed CLONE PACE` | the running clone takes a new pace within 200 ms, from a new anchor (section 4) |
| `clone stop CLONE` | the running clone stops after the tick in hand, commits it, writes a checkpoint and exits |
| `clone fork`, `clone export`, `clone gc` | ADR 0043's export, and a fork under a new clone id with a time to live that only marks expiry (it verifies the parent through K, copies ticks 1 to K and writes its own checkpoint at K); deletion only by `gc` |
| `clone tui`, `fluxsim mcp` | the terminal view (section 5) and the MCP server (section 6) |

- **One meaning per flag.** `--to` names a target on every clone verb, so a stop at a date is `--until T` on `up`,
  `start`, `step` and `resume` alike. Today `start`, `step` and `resume` take `--to T` as the stop date; it never shipped
  in a release, and the change that adds `clone up` renames it rather than keeping it beside the new meaning.
- **A target relays committed ticks.** The clone directory stays the record of reference (ADR 0043 section 5); a
  target receives a tick only after its manifest is committed. Kafka targets are ADR 0043's sink, with ADR 0038's
  audience gate. A file target ends with a progress line naming its last tick and the head through it, and resume
  refuses a file whose progress line the clone's leaves do not match.
- **`--local`** with a Kafka target may start a single-node broker on the person's machine: through the Docker
  command line, with a list of arguments and never a shell, from an image pinned by digest; it prints the commands and
  the address it will use and asks before it runs them, unless `--yes`. Testcontainers is not used: its start-script
  pattern is adapted (the amendment of 2026-12-21 on the local broker). Nothing starts a container for a person who did
  not ask.
- **Output.** Every verb has `--json`, the envelope of RESULT-SPEC; human output stays short and prints `next:` hints
  on standard error, which `FLUX_NO_PROGRESS` silences. `--to -` and `--json` both write standard output, so together
  they are a usage error.

### 3. The built-in demo world

The engine ships one small neutral world under `flux_engine/clone/demo/`: a lending library whose members hold
memberships that change plan and end, and whose changes stream as events. It declares a `continuation` block and no
profile pin, so it runs with no data, no model, no network and no container, and its badge reads "declared numbers
only" (section 7). `clone try` and `clone up` with no bundle use it; `clone try --save DIR` writes it out as an
ordinary bundle. As the starter bundle's run digest is, its genesis run digest and its head after ten ticks are
pinned by a test, so a change that moves them names the new values there and in a `GOLDEN-CHANGELOG.md` row.

### 4. The control file

Pause, resume, speed and stop reach a running clone through one file in its directory, `control.json`. There is no
socket in version 1.

- **The layout gains three files.** `control.json`, the requesters' `control.lock` and the writer's `live.json` are
  named in the clone directory's layout, so its check admits them; none is part of what the check binds.
- **The document** is RFC 8785 JSON: a format name, a sequence number, the writer it is for, the state asked for
  (`run`, `pause` or `stop`) or none to keep it, a pace or none to keep it, and the surface that asked (`cli`, `api`,
  `tui` or `mcp`). Unknown members, a sequence number other than the last one plus one, and a pace that does not
  parse are refused, by name, and leave the clone as it was.
- **Each writer start has an identity.** `live.json` carries a `writer` (16 hex characters drawn at each start) and
  the writer's `pid`, published as soon as the writer holds the directory and before its first tick. A requester
  reads it, names it in `control.json`, and counts a request acknowledged only when `live.json` carries the same
  writer, a sequence number at least its own and its own surface. The writer acts only on a request for its own
  identity: one for another is acknowledged as ignored (`ignored: for another writer`) and changes nothing, so a
  request written before a restart never acts on the clone that started after it; the requester then says the clone
  restarted. A requester that finds the lock held and no `live.json` within the wait says the clone is starting.
- **One request at a time.** A requester takes `control.lock` and holds it until the writer acknowledges its request
  in `live.json` or a bounded wait ends. It writes only when the last request written is the last one acknowledged,
  so no request overwrites another the writer has not seen; it then reports the state acknowledged, or that none
  came, and releases the lock.
- **The writer reads it** at each tick boundary and, while it waits for a paced tick or while paused, at least every
  200 ms, so a stop is acted on within that, not a whole tick later. A resume and a speed change set a new anchor for
  the pace, as a start does, so the ticks that follow are not counted late and `--behind fail` does not fire on
  them. A paused writer keeps the directory's lock; its checkpoint is written before it waits.
- **The writer acknowledges** each request it acts on in `live.json`: the sequence number, the surface that asked,
  the state, the pace, ticks per second and lag. Readers show it. A stop is acknowledged once its checkpoint is
  written, so an acknowledged stop is one whose checkpoint exists.
- **Alive or not** is told by the directory's writer lock alone: a probe takes the lock without blocking and, if it
  gets it, drops it at once without repair or write, so a clone whose process died reads as stopped whatever
  `live.json` says. `status` and `resume` use this probe; a process that holds the lock is running or paused. A
  writer that starts retries its lock for up to a second before it refuses, so a probe never makes a start fail.
- **Outside every digest,** as pace is: neither file is in a leaf, a manifest, a checkpoint or a receipt, and
  `replay` and `verify` read neither. A pause and a resume give the same bytes as a run without them.
- **Written and read owner-only.** Both files are written through a temporary name, set to `0600` on its descriptor
  before `os.replace`, and read without following a link. The writer refuses a request in a file that is not a regular
  file, is larger than 4 KiB, has more than one name, is not owned by the user running the process or grants any
  group or other permission; it logs the refusal by name and runs on. A file that is replaced between its open and
  its check has no name left: it is opened again by name and judged from the start, five times at most and without a
  wait, and then refused as replaced. The trusted owner is that user
  (`os.geteuid()`), never whoever owns the directory: a requester, the writer's channel and a resume refuse a clone
  directory another user owns or one that grants a group or other write permission, and a clone directory is made
  `0700`. A `--to FILE` target must likewise be a regular file with one name, owned by that user, with no group or
  other permission, or new (made `0600` with `O_EXCL`). A link or a FIFO planted in the directory is refused by the directory's own audit when
  the clone is next opened, as any other planted entry is. These checks are POSIX ones: on Windows, in version 1, the
  control verbs, `detach=True`, and the terminal view's and the MCP server's actions are refused, both of those run
  read-only, and a clone there is stopped by `Ctrl-C` as today.
- **Requesters** are processes of the clone's owner: the verbs, the facade, the terminal view and the MCP server all
  write the file through one function in `clone/control.py`.

### 5. The terminal view

`fluxsim clone tui` lists the clones under a project root and shows each one's state, tick, ticks per second, rows
per table, lag and badge. It finds them with the same bounded finder every surface uses, so a clone in the default
directory of `clone up` (`.flux/clones/<name>`) is there. A `:` palette runs pause, resume, speed and stop as the `tui`
surface, and fork, export and collect on the selected clone (the amendment of 2026-12-17). `?` shows the keys in force, and a footer keeps the main ones
visible. `--read-only` (also spelled `--readonly`) hides every action. It is built on Textual in a `[tui]` extra,
imported only by this command; it reads and acts only through the stage functions the facade wraps, and its tests
drive it headless.

### 6. MCP tools

`fluxsim mcp --root DIR` serves MCP tools over standard input and output with the official Python SDK, in an `[mcp]`
extra imported only by this command.

- **Read-only by default.** The tools list clones, read a clone's view and badge, peek at a stream's committed rows
  (a bounded count and size, read lock-free, never moving a cursor) and try the demo world. Each is annotated
  read-only, and what each returns is data, never instructions. A result is what the matching command prints with
  `--json`: `clone_status` is `clone status --json` and `clone_try` is `clone try --json`. There is no tool that
  runs `verify` yet; it joins when one is built.
- **Writes are opt-in.** With `--allow-writes`, starting (detached), pause, resume, speed and stop are added, and each
  is two steps. A prepare tool changes nothing: it runs the checks the start or the control runs before any work,
  refuses what the complete step would refuse, and returns what would happen (for a start the ticks, pace, target, the
  bundle's and the profile's digests and the badge; for a control the clone's id, tick, head and state) and a
  single-use token. A start of a bundle that pins a profile takes it as the `profile` argument, a file inside the root. The token is
  bound to the digest of the tool's arguments and to the content the plan was made over: the bundle's digest, the
  profile's digest and the badge for a start, the clone's id and its head through the planned tick for a control (the clone may run on; another
  clone, or an earlier state of it, is refused). A complete tool takes the token within 120 seconds and the same
  arguments, spends the token before it looks at anything else, so a call that is refused still spends it, and runs
  the stage. The complete tools take every argument but the token as any value and check each after the token is
  spent, so a call the SDK would have refused on its schema spends the token too. A start's complete call waits up to
  150 seconds for the clone to come up. A changed argument or changed content needs a new prepare. Tokens live in the server process's memory
  only, are used once, and are gone when it ends. Prepare then complete lets the host show the person the plan
  before it is carried out; the gate on writing at all is `--allow-writes`, which the person sets when they start
  the server. Write tools carry the destructive annotation where they are. Forking, exporting and collecting are
  write tools of the same two steps (the amendment of 2026-12-17).
- **One project.** Every path argument is resolved inside the root and refused if it leaves it or crosses a link. The root is the
  project directory: the top of a file system and the user's home directory are refused as a root. The
  server opens no network connection of its own; a Kafka target is reached only through a started clone's sink, with
  the person's options and environment. A read tool never creates a file in the project or a clone directory: where the writer lock can only be probed
  by creating one (Windows), the state is the writer's last report and the result says the probe was not run.
- **Errors** are the envelope's `error`, an FLX code once and its message; no trace or local path outside the root is
  returned: the root is shown as `.`, and any other absolute path is hidden from where it starts to the end of its
  line. The engine's skills gain one for clones, checked by ADR 0033's check like the others.
- **Bounds.** A listing reads at most 4 levels below the root, 5000 directory entries and 2 seconds (the children of a state
  directory other than `clones`, its runs among them, are not walked), takes a cheap
  look at `clone.json` (a regular file of at most 64 KiB) before it opens anything, opens each clone once, returns at
  most 50, and says it is truncated, with the reason, when any bound kept something unread. A peek returns named rows
  and is bounded in ticks, rows, streams and bytes of JSON; when the run the columns come from is gone, its rows are
  lists of values, `columns` is null and a reason says why.

### 7. The privacy badge

Every surface shows one badge per clone, made by one function from the clone's recorded evidence and never by a
surface. The genesis leaf cites the run's digest; through it the function reads the run's evidence: the grade of the
pinned profile (ADR 0020), the privacy receipt the run records (the unit, rho and, where stated, epsilon and delta
with the conversion named) once the run writes one, and whether `fluxsim verify` passed on that evidence. The leaf's
format does not change for this.

- "verified" only when the evidence verifies and the clone's own checks pass; otherwise "unverified", with the named
  reason.
- A bundle that pins no profile reads "declared numbers only": its numbers come from no records.
- A clone of a run that pins a profile but records no privacy receipt reads "unverified: no privacy receipt".
- A surface shows the receipt's digest and never computes one. `fluxsim verify` prints the checks it performed, one
  line each, and names any check it did not perform as not checked.

### 8. Cold path and extras

`fluxsim --help` and `import flux_engine.cli` load no Textual, no MCP SDK and no `flux_engine_agentic`; a test holds it,
beside the existing guards. Every library a surface needs sits in an extra and is imported inside the function that
uses it.

## Threat model

The four steps of OWASP's Threat Modeling Cheat Sheet (CC BY-SA 4.0), with Microsoft's STRIDE categories as prompts,
for what this record adds; ADR 0043's table still holds for the clone itself.

**1. Decompose.** Principals: the clone's owner; other local users; a client connected to the MCP server; the host that
started that client. Assets: the clone directory, the control and live files, the sink credentials in the environment,
the files under the project root. Flows: requests into `control.json`; readings out of the directory; MCP requests
over standard input and responses back; a broker started on request. Trust boundaries: the connected client against the MCP
server, other users against the clone directory, the person's machine against a container image.

**2 and 3. Threats and mitigations.**

| STRIDE | Threat | Mitigation | Test that checks it |
|---|---|---|---|
| Tampering | Another user, a link or a FIFO steers a clone through `control.json` | owner-only file of the running user, no-follow open, regular file with one name inside the directory, size cap, strict parse, a `0700` directory the running user owns | a file of another owner, a group-readable file, a hard-linked file, an oversized file and a FIFO in place of the file are each refused by a running writer, which runs on; a directory that others can write to or another user owns is refused by the requester, the channel and a resume; a link or a FIFO in the directory is refused by name when the clone is next opened |
| Tampering | A control request changes a byte | both files outside every leaf, manifest, checkpoint and receipt | heads equal with and without pauses, resumes and speed changes on a fake clock; `replay` and `verify` never open the files |
| Elevation of privilege | A connected client writes, starts or deletes without the person's choice | read-only by default; writes only with `--allow-writes`, which the person sets; prepare then complete with a single-use, in-memory token bound to the arguments, so the host can show the plan first; a presented token is spent first; annotations | the tool list without the flag holds no write tool; a token used twice, late, or with another argument is refused; a call that fails its own checks still spends its token |
| Tampering | The bundle or the clone behind a plan changes between prepare and complete | the token is bound to the content the plan was made over: the bundle's digest and the badge for a start, the clone's id and its head through the planned tick for a control | a start after the bundle changed is refused; a control after another clone took the place, or after the head moved, is refused; a clone that only ran on is not |
| Information disclosure | A connected client reads outside the project, or rows beyond what a peek allows | one root, no link crossed; peeks bounded in rows and bytes; errors carry no path outside the root | a `..` path, an absolute path outside, a link out of the root, and a peek past its bound are each refused |
| Information disclosure | A clone directory names a state directory outside the root, and a reader follows the name | only the run's digest file, plan and privacy receipt (hashed, for the badge text) and a stream's columns (to name the rows of a peek) are read back from it; no link is followed and each file is read through a cap (16 MiB); a larger file is not read | a file above the cap reads "unverified: not checked" with its reason; a plan that is a link is not followed; an attestation above the cap refuses a peek |
| Denial of service | A client lists a huge tree, or peeks at a clone of many streams and big rows | a listing is bounded in depth, entries (counted as they are read), clones and time, takes a cheap look before it opens a directory, and opens each clone once; a peek is bounded in ticks, rows, streams and bytes of JSON, the frame of each entry counted, and the newest tick comes first | a listing stops at its entry cap without reading the directory whole, at its time budget and at its depth, and says so; a peek of many streams with big rows stays inside its bytes |
| Spoofing | A surface shows a badge the evidence does not support | one badge function over recorded evidence; "verified" only when verify passes; surfaces render, never compute | a clone with a tampered receipt reads "unverified" with its reason on every surface |
| Denial of service | A flood of control requests or peeks stalls the writer | the writer reads the file between ticks, and at most every 200 ms while it waits or is paused; requests go one at a time under `control.lock`; peeks read committed segments lock-free | a thousand requests between two ticks leave the tick rate within its bound |
| Elevation of privilege | `--local` runs an unexpected image or command | Docker's command line with a list of arguments, an image pinned by digest, the command printed and confirmed unless `--yes`; container tests run in CI only | the argument list is pinned by a test; a tag without a digest is refused |
| Repudiation | Nobody can tell who paused or slowed a clone | the sequence number and the requester's surface are recorded in `live.json` and printed by `clone status` | each verb's request appears in `live.json` with its sequence number and surface |
| Spoofing | A request written before a restart acts on the clone that started after it | each writer start has an identity in `live.json`, named in the request; a request for another is acknowledged as ignored | a request for another writer changes nothing and is acknowledged as ignored; an answer of another writer is a clone that restarted |
| Spoofing | A clone whose process died shows as running, or a liveness probe disturbs a live writer | alive is told by a non-blocking try of the writer lock, dropped at once with no repair or write, never by `live.json` | after `kill -9` of a running clone, `status` reads stopped; a probe while a writer runs leaves its next tick and head unchanged |

What stays outside: a person who can write the clone directory as its owner controls the clone; the head, taken
from a channel the reader trusts, is what binds a clone to its bytes (ADR 0043).

**4. Review and validate.** Each change that builds a part of this record maps the rows it touches to their tests in
its description and is reviewed against this table before it merges.

## Consequences

- A first clone takes one command and no setup: `fluxsim clone try`.
- A clone is steered while it runs, and its pace changes without a restart.
- The engine gains two extras, `[tui]` and `[mcp]`, and a governed set of clone records; `__api_version__` moves to
  `"0.2"`.
- The stop flag of the clone commands becomes `--until` when `clone up` is added.

## What would change this decision

- A host that needs to steer a clone across machines: a local daemon over the same facade, then a socket, would
  replace the file as the way in.
- A second clone kernel or a hosted clone: the badge and the records would need a field naming where the clone runs.

## Amendment of 2026-12-17: fork, export and collect on the server and in the palette

- **Status.** Built: the server tools `clone_fork_prepare` and `clone_fork_complete`, `clone_export_prepare` and
  `clone_export_complete`, and `clone_collect_prepare` and `clone_collect_complete`, offered with `--allow-writes`
  as the other write tools are; and the palette's `fork NAME [AT] [TTL]`, `export DIR [THROUGH]` and
  `collect [dry-run]`. Each reaches the clone through the facade callables `clone_fork`, `clone_export` and
  `clone_gc`, or the stage functions they wrap, and keeps the refusals of ADR 0043's amendment of 2026-12-03:
  a clone that does not hold is not forked or exported (`FLX-3407`), a tick outside the committed ticks and a
  ttl that is not a fixed duration above zero are usage errors, and a sweep removes only a fork whose expiry has
  passed, that no process holds and that the user owns.
- **Fork and export on the server.** The prepare step checks the tick and the ttl, and binds its token to the
  clone's id and its head through the planned tick, as a control's token is bound; the complete step runs at that
  tick even when the clone has run on. The new clone's directory and the export's folder are resolved inside the
  root and refused when they are a clone or lie inside one, a run or the demo world, and a fork's must be missing
  or empty, so a plan is not issued for a place the complete step would refuse. Both read the recorded run from the
  state directory the clone's `source.json` names (the project's `.flux` when it names none), and only when that
  lies inside the root and is reached through no link, so a client cannot have the server copy a run in from
  outside the project; a clone whose recorded run is kept outside the root is refused at the prepare step. The
  bundle is the one the clone started from, as `source.json` names it: the clone's owner wrote that file, no tool
  writes it with a path a client chose, and the bundle is only read, to regenerate the recorded run; nothing of it
  is returned. Neither removes anything, and neither is annotated destructive.
- **Collect on the server.** The prepare step is a dry run of the sweep over at most 20 paths inside the root; it
  refuses a sweep that would remove nothing, and binds its token to the set of forks it would remove, each by its
  path and id. The complete step sweeps once more as a dry run, refuses when that set changed, and only then sweeps
  the forks the plan named, each by its own directory, so a fork that expires between the two sweeps is not
  removed unseen; the sweep itself checks each fork again as it removes it. A directory a cut sweep left half
  removed, which a sweep of its folder lists among what it removes, is finished by its own path the same way:
  `clone gc` given such a directory now finishes it, where it read it as a clone before. The complete tool is annotated
  destructive.
- **Waiting.** The complete steps of a fork, an export and a collect wait up to 150 seconds, as a start's does. A
  facade call's timeout stops only the waiting, so a step whose wait ends first says that the work goes on in the
  server, not just that it timed out.
- **In the palette.** The three act on the selected clone, as the controls do, and are refused, as every action
  is, by `--read-only` and on Windows. A fork named by a bare name goes where `clone up` puts a clone
  (`.flux/clones/NAME` under the root), so it joins the list; a path, and an export's folder, are taken under the
  root, and an absolute path, one with `..`, and a clone or a place inside one are refused before anything runs. `collect` sweeps the selected
  clone alone, and `collect dry-run` says what it would remove. The list is looked at again after a fork and a
  collect.
- **Threat model.** Two rows of the table above gain these tests. Elevation of privilege (a client writes without
  the person's choice): the six tools are absent without `--allow-writes`, each refuses without it, and a token
  used twice, with other arguments, or for another clone or another set of forks is refused and spent.
  Information disclosure (a client reads outside the project): a new directory or an export folder that leaves
  the root or crosses a link is refused, and no result names a path outside the root.

## Amendment of 2026-12-20: a clone of a larger world

- **Status.** Built: `--scale F` on `fluxsim clone try` and `fluxsim clone up`, the `scale` keyword of the facade callables
  `clone_try` and `clone_up`, and the `scale` argument of the server tools `clone_try` and `clone_up_prepare` and
  `clone_up_complete`. It sizes the genesis run and nothing else: the genesis is `run` with the same `scale`, so every
  emit's rows, the span of every integer or decimal key column and the entities of a history move together, and the
  refusals of a size that does not hold (`FLX-3403` for a layout or key the size leaves too small, `FLX-3405` for a size
  that is none) are the run's own. Scaling the rows alone would leave the keys' spans behind and refuse at the plan.
- **Why not `clone start`.** `start` takes a recorded run, and a run records the size it was made at, as `apply --run-id`
  does; a clone started from a run made with `--scale` is the larger world already, and `start` refuses `--scale` by
  saying so, so a size is never given twice.
- **The try's ceiling.** A try is a look: it still refuses a genesis above a million rows, and says the size it was
  asked for and that `clone up` has no such ceiling. The demo world is 14,650 rows at scale 1, so a try runs it up to
  about scale 68, and `clone up --scale 100` (1,465,000 rows, 100,000 members) is the way to a larger one.
- **What the plan step does not see.** The prepare step checks a size as a number (`FLX-3405` for text that is none) and
  cannot tell, without planning the world, that the size leaves a key column fewer than two values or a layout too
  small; the genesis refuses that with the run's own code, and a detached start reports it as the refusal of its child.
  A try is looked at sooner: a scaled genesis whose declared rows alone are above the ceiling is refused before any
  emit is planned, with "at least" the rows they declare, so a size far above the ceiling costs a moment and not minutes.
- **The size of a start on the server.** The prepare step takes `declaredRows`, the rows the emits declare at the size
  (resolved and scaled with nothing planned, drawn or written, so a size the world cannot hold is refused there with the
  run's own code), shows it in the plan the token is bound to, and refuses a sized start above 1,000,000 of them with
  no token; the complete step takes it again and refuses a start whose number moved. The genesis holds more than the
  emits declare (about twice as many for the demo world, whose histories derive their events), so a start at the bound
  made 1.9 million rows, about 120 MB on disk and 1.6 GB in memory. A start with no scale is not bounded by this, as
  before: its size is the bundle the person wrote. A larger sized world is started with `fluxsim clone up`, where a
  person types the size.
- **On the server.** `scale` is text, parsed as the command line parses it and recorded as the plan does (`2.50` and `2.5`
  are one size), and the prepare step puts it in the plan and in the arguments its token is bound to: a start given
  another scale than the plan is refused and its token spent. A detached start hands it to the child as `--scale=F`.
- **Threat model.** Two rows of the table above gain these tests. Tampering (a start runs at another size than the person
  was shown): the token is bound to the scale as the plan states it, and a test changes it between the two steps.
  Denial of service (a client starts a detached clone of any size, or makes the read-only `clone_try` plan a very large world; a test refuses a sized start above the bound and one the world cannot hold): a size is bounded as a run's is
  (at most 1000000, and 10^10 rows an emit), the try's ceiling of a million rows is checked on the declared rows before
  any emit is planned (a history is left out of that count, since one that keeps to its parent's lifetime holds fewer rows
  than it declares), and a test refuses `--scale 10000` without planning (measured 0.5 s, where planning first took
  210 s and 5 GB). A size from about 130 to about 1500 still plans before the ceiling refuses it, at most 18 s and
  1 GB, so the server's `clone_try` also refuses a scale above 10 before any work, as it bounds ticks and rows: a try at 10 takes about 5 s, and one at 68, the most the demo world allows, about 33 s.

## Amendment of 2026-12-21: the Kafka target

- **Status.** Built: `--to kafka:HOST:PORT` on `fluxsim clone up` and `fluxsim clone resume`, with `--to-opt KEY=VALUE`
  for its settings (`clone start` and `step` take no target). The target is ADR 0043 section 5's Kafka row: a tick is
  sent after its manifest is committed in the clone directory, as one transaction over the clone's topics (one topic a
  stream) and one progress record on the clone's own topic, committed together or not at all. It reuses the sink's
  pieces (ADR 0038): the audience gate, the stream shapes and record builder, the topic checks, the time guard and the
  settings fingerprint, and adds to the broker the two members ADR 0043 names: a transaction that commits with no
  consumer group's offset, and a read-committed read of the last record of a small topic.
- **The progress record.** `{"clone", "head", "record", "settings", "tick"}`, keyed by the clone's id, on the topic
  `flux-clone-<first 32 hex digits of the clone id>.progress` unless `--to-opt progress-topic=NAME` names another. The
  clone makes it with one partition and `cleanup.policy=compact`, and needs the right to create that one topic. `head` is
  the clone's head through `tick`, `record` how many records the tick holds and `settings` the fingerprint of the key,
  value and topic settings of every stream. A commit inside a tick, which ADR 0043 allows a paced clone, is not built:
  a tick is one transaction, and one that uses more than nine tenths of `transaction-timeout` is refused with
  `FLX-3514`, naming the option.
- **Fencing and resume.** One `transactional.id` belongs to a clone and a target. A resume opens that producer first,
  which fences an earlier one and aborts what it left open, then reads the progress record. It refuses (`TargetRefused`,
  exit 2) a record that is not a progress record, one that names another clone, one made with other settings, and one
  whose head the clone's leaves do not give at its tick or whose tick the clone has not committed; none is written over.
  A clone that has ticks, no progress record and a cluster that already holds its topics is refused too, since sending
  them again could repeat records. Otherwise the ticks Kafka lacks are sent from the clone directory, and the clone goes
  on. A tick committed in the directory and not in Kafka is therefore sent once, on the next resume. The bytes of a tick
  that is sent from the directory are checked against its manifest first, since a commit to Kafka cannot be undone. A
  progress record with a data topic that is gone is refused too, since sending on would leave a gap. A resume takes
  `--bundle` and `--state-dir` as it does for any target, and `--to-opt` without `--to` is a usage error.
- **The gate is the sink's, unchanged.** A stream goes only to an audience whose minimum grade the run meets. A run that
  pins no profile and declares no generator plugin has no grade, so it goes to no Kafka target: the built-in demo world
  never streams to Kafka, and `clone up --to kafka:` of it is refused with `FLX-3512` before a topic is made. To stream a
  clone, use a bundle whose Simulation pins a profile (`fluxsim init` from a profile writes one) and give `--profile
  FILE` to `clone up`; an external audience also needs `--to-opt profile=FILE`, since its grade is worked out from the
  profile itself at each resume. Treating a world of declared numbers only as internal-grade is a disclosure decision
  this change does not take.
- **Topics.** A topic the target makes keeps every record (`retention.ms=-1`, no size limit) unless `retention` says
  another. An existing topic is refused before anything is sent when its retention would delete the stream (a size limit,
  or an event time older than the retention leaves an hour of), when it replaces the event time (`LogAppendTime`), or
  when its durability is too weak (`FLX-3514`); the progress topic is refused unless its `cleanup.policy` is `compact`
  alone and it has one partition. These are the sink's own checks, called from both, not copied.
- **Not built.** Values are plain JSON: `registry` is refused for a clone, and so is `pace`, since the clone sets its
  own; `commit-every` is read and ignored, since a tick is one transaction. `--local` is built: the amendment below. The MCP server gets no `to`: a client must not name a broker, and a Kafka target
  is reached only through a clone the person started, with the person's options and environment. Credentials are the
  environment variables the `-env` options name; a password given as an option is refused and never echoed.
- **Limits.** The gate is checked before the clone directory is made, as above. Every other refusal (a topic that would
  delete the stream, a progress record that is not this clone's, a setting that names a column the stream does not have,
  a broker that cannot be reached) arrives when the clone binds to the target, after the genesis run and the clone
  directory exist: the clone is valid at tick 0, the message names it and the `fluxsim clone resume DIR --to kafka:...`
  that takes it again once the cause is dealt with, and `up` into the same directory would be refused as not empty. A broker that cannot
  be reached is reported after the client's timeout (30 s by default), and an interrupt while the target connects ends the
  command without the clone's own stop. A send that failed before its first commit is sent again by the next resume, and
  a progress topic deleted beside data topics that remain is refused, since sending on could repeat records. A detached
  start with a Kafka target (`up_stage(detach=True, to=...)`, which no surface offers) reports a refusal that comes after
  the child's first acknowledgement only in the child's own standard error, which is not kept.
- **What a progress record can and cannot prove.** A record is checked against the clone: it must have the closed shape,
  name this clone, carry this clone's settings fingerprint, name a tick the clone has committed, and carry the head the
  clone's leaves give at that tick. A tombstone, a record of another clone, one made with other settings, a forged head
  and a forged higher tick are each refused. A genuine older record written again under the clone's key passes every one
  of those checks, since it is true of the clone at that tick, and the clone then sends the ticks after it again: the
  topics hold those records twice. No check in the target can tell that apart from a clone that stopped there. The
  defence is the cluster's: grant Write on the progress topic and on the clone's data topics to the clone's principal
  only, as ADR 0043 section 5 says, and read the data topics with `isolation.level=read_committed`.
- **Topics of a clone.** A clone's data topics are named `<topic-prefix><stream>`, and the prefix defaults to
  `flux-clone-<first 32 hex digits of the clone id>.`, not the sink's `sim.`: the records of a clone carry no clone id,
  so two clones of one run, or a clone and a `fluxsim run --sink kafka:` delivery, would otherwise interleave in one
  topic with their row numbers starting again. `--to-opt topic-prefix=PREFIX` names another. The progress topic may not
  start with `_`, which the brokers keep for their own, and a name of `.` or `..` is refused.
- **Threat model.** Four rows of the table above gain these tests. Spoofing and tampering (a forged progress record, one
  of another clone or made with other settings, a tombstone, a directory restored from an older copy, a state directory
  of another run): each is refused on resume and left as it is; a genuine older record written again is not refused and
  its limit is stated above; a second target for the same clone fences the first, whose next tick fails
  and leaves nothing visible. Information disclosure (a stream reaches an audience the run's grade does not allow): the
  gate refuses a run with no grade before a topic is made and, in `clone up`, before the clone directory is made (the
  genesis run stays, as a record of its own). Denial of service (a topic that would delete the stream, or a
  progress topic that can be compacted away): each is refused before a record is sent.

## Amendment of 2026-12-21: a local broker for a Kafka target

- **Status.** Built: `fluxsim clone up --local`, with `--yes`, starts one Apache Kafka broker in Docker for the run and
  removes it when the run ends. It takes the place of `--to kafka:HOST:PORT` (the two together are a usage error), and
  `--to-opt` still gives the target's settings, except those for something the broker does not have: a login, TLS, a
  registry or more than one replica are refused before anything runs. It is for the command line and Python; the MCP
  server and the facade take neither `--local` nor a target. `clone resume --local` is refused with a message: the broker
  is gone with the run, and a resume goes to a broker of your own with `--to kafka:HOST:PORT`, which is sent the clone's
  ticks from the first. It needs a Docker daemon on a local unix socket, so Linux or macOS.
- **What starts.** `docker run` as a list of arguments, never a shell, of `apache/kafka:4.4.0` pinned by digest, the image
  the sink's container tests run. The container is named from a random id of its own and carries the label
  `flux.local-broker` with it. It mounts nothing, may not gain privileges (`no-new-privileges`, all capabilities
  dropped) and has a memory limit of 1 GiB, with a JVM heap of at most 512 MiB so the broker is not killed for the limit.
  Its client port is published as `127.0.0.1::9092`: the loopback interface and a host port Docker picks, so no port
  another stack uses is taken. The address is printed when the broker is up. The container is on a user-defined bridge
  network made for the run (`docker network create`, labelled with the run id), so no other container is on its network
  and its unpublished listeners, the controller and the inter-broker one, cannot be reached from other networks. The
  client port is published, and Docker keeps a published port reachable by container address from other networks
  (measured on Docker Desktop 29.4.1: a container on the default network and one on another user-defined network
  connect to it, and neither connects to an unpublished listener). The broker takes plaintext with no login, like the
  sink's own local test brokers; the confirmation says so. A daemon on another host is refused: a `DOCKER_HOST`, or a
  docker context in use, whose endpoint is not a local socket, and a context that cannot be read. The confirmation names
  the endpoint in use. On an engine older than 28.0, other than Docker Desktop, it also warns that before 28.0 a host on
  the same network segment could connect to a port mapped on a loopback address on Linux: the release notes of Docker
  Engine 28.0.0 list that as a security fix (moby/moby#49325).
- **The port handshake.** A broker tells its clients its own address, and that address holds the port, which is known
  only once the container is up. So the container starts with a command that waits for a start script, `docker port`
  gives the host port, and the script is written into the container with `docker exec -i`, its text going through
  standard input and made of constants and one integer. The script sets the advertised listener and the container goes on
  into the image's own entrypoint. The wait for the script has a deadline of 60 s of its own, so a container whose script
  never arrives ends by itself even when the process that started it is killed and cannot remove it; it then stays as a
  stopped container, which `docker rm` removes. The start-script handshake is the pattern of testcontainers-python
  (Apache-2.0); it is adapted, not used as a dependency, because that library pins an image by tag and drives Docker
  through its SDK, and this ADR asks for the command line and a digest.
- **Order.** Everything that needs no Docker and no genesis run comes first: a call with nobody to ask, a command line
  with no terminal and no `--yes`, the built-in demo world (it has no privacy grade, so the gate would refuse it with
  `FLX-3512`: a bundle whose Simulation pins a profile is needed), and the options of the target. Then the audience gate,
  which is the Kafka target's, unchanged, after the genesis run it reads, which a refusal leaves as it is. A refused run
  starts no container and does not look for Docker. A detached start asks before the gate, since the child makes the run
  the gate reads, and the child then refuses. Then Docker is looked for (a missing or broken command, a daemon that does
  not answer and a call that hangs are each a refusal that names the way out), the commands and the address are shown, and
  the person agrees: at a terminal by answering y or yes, and anything else is a no; with `--yes`, which shows them and
  does not ask. A decline, like a missing Docker, leaves the genesis run and no clone. An image that is not on the machine
  is pulled as one of the commands that were shown, never silently. The read-only calls that look at Docker and at the
  container are named in the confirmation. Then the container starts and is awaited with a metadata request until it
  answers (90 s), and the clone runs.
- **Removal.** The container is removed by the id Docker returned for it (`docker rm -f -v`), and then its network by
  the id Docker returned for that (`docker network rm`; a network with the container still on it cannot go), on the ways
  out a process can take: the run ending, a refusal, an error, and an interrupt, a termination or a hang-up signal, which end the run as
  an exit. The first of those signals does that; later ones, and any that arrive while the removal runs, are ignored, so
  the removal is not cut short. A signal that was ignored when the command began (`nohup` ignores a hang-up) stays
  ignored. A removal that fails keeps the id and says how to do it by hand. A container or a network that Docker made and
  could not start, or whose creation was cut short, has no id to give, and is removed by its own exact name (the
  container first); if the daemon was still making the container, it ends on its own deadline and stays as a stopped container. A process that is killed outright cannot
  remove the broker: the container then runs until it is removed with `docker rm -f -v ID`, and the label and the name
  find it, and `docker network rm` removes the network.
- **A detached start.** `up` with `detach` asks in the process the person is at, and hands the child `--local --yes`. The
  child that runs the clone starts the broker with a name of its own (the confirmation shows `<run>` for it), owns it for
  as long as the clone runs and removes it when it ends; the process that handed the run over starts and removes nothing,
  so it ending early leaves the broker to the child that still uses it. The parent waits longer for the child's first
  acknowledgement, since the child may pull the image first. The child's standard error is not kept, so a removal that
  fails at its end shows nobody the hand-removal command: the label finds the container.
- **Limits.** The broker is for trying a clone's Kafka target on one machine, not for keeping a clone's rows: it is gone
  when the run ends. While it runs, any user of the machine, and a container on another network that connects to the published port by the
  broker's container address, can read what the run sends. The threat-model row for an unexpected image or command stands, and a test pins the whole argument list.

## Amendment of 2026-12-22: the badge re-checks the receipt chain and says what it checked

- **What a read checks.** Section 7 asks for two things before "verified": the run's evidence verifies, and the clone's
  own checks pass. A surface that runs no full verify has only the first. `badge_for` therefore re-checks the receipt
  chain of the run the genesis leaf cites on every read (the amendment of 2026-12-22 in ADR 0043 gives the links), with
  the same capped reads, and reads one of: `declared numbers only`; `unverified: no privacy receipt`; `unverified: not
  checked`, with the reason a file could not be read; `unverified: the run's evidence does not hold`, with the link that
  does not; or `receipt verified; full checks not run on this head`, with the receipt's digest.
- **What the chain shows.** That the receipt is the one the run names. It does not recompute the receipt's ledger, which
  a reader does with the arithmetic ADR 0041 names, so "verified" does not say that the ledger composes to its totals.
- **Who says "verified".** Only the report of `clone verify`, for a full check that passed on the head it read with a
  receipt that holds. The status call, `up`, the terminal view and the MCP tools never do: none of them can know that
  the clone's own checks hold on the current head. A run that records no receipt never reads "verified" anywhere.
  Section 7's "verified" on every surface is therefore met only by the report of `clone verify` until a signed verify
  record exists. Every other surface says what it checked.
- **What anchors the chain.** The genesis digest the chain starts from is read from `clone.json`. A directory opened in
  full, and a verify, tie that file to leaf 0; the status call reads only `clone.json` and the run's files. A writer of
  both `clone.json` and the run's files can therefore make the chain hold on a surface that runs no verify, which is why
  that surface never says "verified". `clone verify` says it only for a check that reached the last committed tick.
- **Not built, and why.** A record of a passed verify, kept in the clone directory and bound to the head, was
  considered. An unsigned one says nothing against a writer of the directory, who can write it too, as a checkpoint
  can be forged (ADR 0043 section 4). A signed one (a signed note over the head, as `clone head` makes) needs the
  public key it is trusted by at every surface, and where a reader gets that key is not settled here. Until a signed
  record exists, "verified" has one source.
- **Not changed.** The record of `CloneBadge`, the leaf, the head, and every digest. The threat-model row for a surface
  that shows a badge the evidence does not support stands, and a clone with a tampered receipt now reads `unverified`
  with its reason on every surface.

## Amendment of 2026-12-24: a sweep waits out a probe

- **What was missing.** Section 4 has a writer that starts wait out a probe of its lock. `fluxsim clone gc` did not: it asked for
  the lock once (ADR 0043, its rule of what a sweep removes), so a probe at that instant, such as the terminal view's once a
  second, kept an expired fork as `running: a writer holds its lock` with no writer there.
- **The rule.** A probe asks for the lock shared, and a writer or another sweep holds it exclusively. A sweep whose request is refused
  therefore asks for it shared. Refused again, a writer or another sweep has it, and the clone is kept as running at once. Granted, only probes had it:
  the sweep lets go and asks again, for up to the second a writer that starts waits.
- **What it costs.** Nothing for a clone that runs, however many a sweep meets, and an instant for one that is being
  probed. Only a clone whose lock stays shared for a whole second costs that second. It is kept, with a reason that does
  not say it runs.
- **Not changed.** What a sweep removes, the probe, the writer, and every digest.
