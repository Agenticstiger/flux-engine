---
title: "ADR 0042: generator plugins run in a sandboxed worker"
---

# ADR 0042: a generator plugin runs in a worker process that the operating system confines before any of the plugin's code runs, and the engine talks to it over two pipes in bounded frames

## Status

Accepted 2026-11-29. Built; section 4 step 3 (the engine handing a plugin model bytes from the store) was built
2026-12-17, by the amendment of that date. It replaces section 8 of
[ADR 0032](./0032-a-generator-plugin-is-declared-graded-and-stored.md) ("there is no sandbox") and takes up that
record's first "What would change this decision": a plugin's request and its returned values cross a process boundary, and
the checks of its section 5 stay. The privacy account a plugin states is [ADR 0041](./0041-one-privacy-ledger-per-set-of-records.md)'s;
the model bytes a plugin is handed are read as [ADR 0040](./0040-an-artefact-store-read-by-size-then-digest.md) reads a blob.

**Amended 2026-11-30:** the macOS exec rule, the Linux filter's refusals and its allowance for the worker itself,
the wall clock per request, the error file's removal as soon as the worker runs, the cap in W5, and the first and
last frames and the hello now say what was built.

**Amended 2026-11-29:** section 3 now says what section 5 decides: the limits change no row byte and are
recorded and digested with the mechanism in the plan's `generators` member, beside `environmentDigest`.

**Amended 2026-12-17:** the status says what is built and what is not.

**Built:** the worker, its confinement on macOS and on Linux, the protocol's hello, statement, model, generate and stop frames, the limits, and section 4 step 3, the engine handing a plugin the bytes of its model from the store. **Not built:** nothing of this record's own is outstanding.

## Context

**What a plugin can do today.** ADR 0032 decides which code loads (one pinned entry point in an installed
distribution, after the governance gate and the person's `--allow-generator`), what it may state, and that the engine
checks and renders every value. It then runs the plugin in the engine's own process, with the engine's rights: it can
read the person's home directory and keys, open sockets, start processes and write anywhere the person can. Installing
a plugin is trusting it as completely as any dependency. `docs/explanation/offline.md` tells a person who runs an
unknown bundle to use a container for that reason.

**What the engine already has.** The query process of [ADR 0028](./0028-consumer-queries-run-locked-compile-requirements-and-calibrate.md)
(`flux_engine/consumers/runner.py`, `_child.py`, `_frames.py`) runs untrusted work in a child process: a process of its
own, a wall clock, and frames that are a 4-byte length and then that many bytes, a JSON header in which a float or a
`NaN` is refused, and a bound per frame that ends the read before a byte of an oversized frame is taken. Nothing is
pickled. The generator registry (`flux_engine/generators/registry.py`) resolves an entry point to its distribution, its
`RECORD` and its module origin without importing anything.

**Borrow before build.** Checked: the standard library (`subprocess`, `resource`, `signal`; `RLIMIT_AS` is not
enforced on macOS), the lock file (no sandbox library), and the code above. Read:

- OpenAI's Codex CLI (Apache-2.0): its deny-default Seatbelt base policy,
  `codex-rs/sandboxing/src/seatbelt_base_policy.sbpl` at commit `696b4502dfaa` (blob `2fca6a88`), and its Linux
  sandbox, bubblewrap plus seccomp, with Landlock kept as a legacy path (`codex-rs/linux-sandbox/README.md` at
  `717dbefdb9`). Anthropic's sandbox-runtime (Apache-2.0, v0.0.83) makes the same two choices; its advisory
  GHSA-9gqj-5w7c-vx47, a network escape fixed in 0.0.16, is the kind of fault the probes below look for.
- A deny-default Seatbelt profile adapted from that base was measured on macOS 27.2: numpy and torch 2.15 ran under
  it, 17 probes were refused (network, the home directory and `~/.ssh`, other files, writes, `exec`, `fork`,
  LaunchServices, the pasteboard, the keychain), and 32,561 rows took 0.66 s against 0.56 s in the engine's process,
  with an identical digest. `man sandbox-exec` marks the command deprecated; it still works.
- bubblewrap 0.13.1 (LGPL-2.1, run as a separate program and never linked); the Landlock documentation (TCP rules from
  ABI 4, abstract Unix sockets scoped from ABI 6); Ubuntu 24.04's release notes, which restrict unprivileged user
  namespaces by default, so bubblewrap cannot run everywhere.
- HashiCorp go-plugin 1.8.0 (MPL-2.0): a handshake line that names the protocol before any other traffic. LSP 3.17:
  length-prefixed frames. The Arrow security page and GHSA-5wvp-7f3h-6wmm (code execution from a crafted extension
  type, fixed in pyarrow 14.0.1): a frame format that a reader parses with Arrow is a parser of untrusted input.
- Rejected: nsjail, gVisor and Firejail (root or a runtime of their own, or GPL-2.0), WebAssembly (no tensor library
  ships for WASI, and Pyodide has no torch), pluggy and stevedore (they call plugin code in the host's process), and
  execnet ("Do not use in new projects").

## Decision

### 1. Every generator plugin runs in a worker

A plugin's code never runs in the engine's process. The engine resolves and checks the plugin as ADR 0032 section 3
says, importing nothing, and then starts a worker: a new interpreter, `python -I -S -B`, running the engine's worker
module. `-I` keeps the environment and the current directory out of `sys.path`, `-S` skips `site`, so no `.pth` file in
an installation directory runs, and `-B` writes no bytecode. Before any plugin code runs, the worker reads the
engine's first frame, confines itself where the system lets it (section 2), and only then puts on `sys.path` exactly
the standard library, the engine's own package and the installation directories the registry resolved for the
plugin's distribution, as plain directories, and imports the plugin. Only the interpreter's start-up, the standard
library and the engine's worker module run before the confinement holds, and it is never loosened while the worker
lives.

**Where a plugin is installed.** A plugin and its own dependencies are installed, as wheels only, into a plugin
directory the person names (`--generator-path DIR`, filled with `pip install --only-binary :all: --target DIR`). That
directory is never on the engine's `sys.path` and is never a site directory, so no `.pth` file in it runs in any
process. The registry reads its metadata with `importlib.metadata.distributions(path=[DIR])`, importing nothing, and
refuses a distribution whose `RECORD` lists a `.pth` file, a `sitecustomize` or `usercustomize` module, or a file
outside its own top-level packages and its metadata. Only the confined worker puts the directory on its `sys.path`. A
plugin found in the engine's own environment instead is refused: a distribution installed there runs its `.pth` files
in every interpreter of that environment, the engine's included, before any sandbox exists, so the engine cannot vouch
for it.

### 2. How it is confined, on each system

| System | Mechanism | When it holds |
|---|---|---|
| macOS | a deny-default Seatbelt profile, applied by `sandbox-exec` at the worker's `exec`; `process-exec` is allowed only for the interpreter as started and as resolved, and for a framework build's launcher target `<base prefix>/Resources/Python.app/Contents/MacOS/Python`, each by literal path, and `process-fork` is denied | from the first instruction of the interpreter |
| Linux | the worker confines itself: hard resource limits, `PR_SET_NO_NEW_PRIVS`, a Landlock ruleset and the seccomp filter below. Landlock gives read-only access to the interpreter's prefix, the engine and the plugin's installation, write access to `/dev/null` alone, and, from ABI 4 and 6, no TCP and no abstract Unix sockets. Where a probe run of bubblewrap works, the worker also runs inside its namespaces (user, mount, PID, network, IPC, UTS) with read-only binds of the same directories, a private `/proc`, no `/tmp`, `--die-with-parent` and `--new-session` | before the worker imports any plugin code |
| Windows | none | refused unless the command line says `--generator-sandbox none` |

The seccomp filter refuses `socket` and `socketpair` for every family, `execve` and `execveat` outright (no program is
started once the worker runs), `fork` and `vfork` where the architecture has them, `clone` unless its flags hold
`CLONE_THREAD` and no namespace flag (a filter can read `clone`'s flags, which arrive in a register), `io_uring_setup`,
`io_uring_enter` and `io_uring_register`, `ptrace`, `process_vm_readv` and `process_vm_writev`, `bpf`,
`perf_event_open`, `keyctl`, `add_key` and `request_key`, `userfaultfd`, `mount`, `unshare` and `setns`. It refuses
changes to a file's mode, owner, times and extended attributes and truncation by path, which Landlock does not
mediate, and reaching other processes (`setpriority`, `ioprio_set`, `migrate_pages`, `move_pages`, `kcmp`, System V
shared memory, semaphores and message queues, `mq_open`); `prlimit64` and the scheduling calls pass only for the
worker itself. It answers `clone3` with `ENOSYS`, since its flags sit behind a pointer a filter cannot read, and the C library then falls back to
`clone`. Before any of that, the filter loads the call's architecture and ends the process for any architecture but
the native one, and on x86_64 it also ends the process for any call number with the x32 bit (`__X32_SYSCALL_BIT`) set,
so no call reaches the kernel through `int 0x80`, the i386 `socketcall` or the x32 table. The `landlock` row, which has
no namespaces around it, is used only where a probe shows those calls ended. Threads are allowed; new processes and
new programs are not.

`--generator-sandbox auto|seatbelt|bubblewrap|landlock|none` picks the mechanism: `seatbelt` on macOS, `bubblewrap`
(its namespaces with the worker's own confinement inside them) or `landlock` (the worker's own confinement alone) on
Linux. `auto`, the default, takes `seatbelt` on macOS and, on Linux, `bubblewrap` when a probe run works and `landlock`
otherwise. A mechanism that is named and does not work is refused, and so is
`auto` when none works. The engine never falls back to running a plugin in its own process. `none` runs the worker
unconfined, still as a separate process with the same frames, checks and limits. Like `--allow-generator`, the choice
is the person's: it is read only from the command line, never from a bundle, a profile or an environment variable.

### 3. What a confined worker may do

- **Read** the interpreter and its standard library, the engine's package, and the plugin's installation directories,
  and nothing else: not the home directory, not `~/.ssh`, the keychain or the pasteboard, not the bundle, the state
  directory or the artefact store, not `/proc` beyond its own process.
- **Write** nothing but `/dev/null` and its error file. It creates no file. Its two protocol pipes sit on private
  descriptors; descriptors 0 and 1 are `/dev/null`, and descriptor 2 is an error file that the engine opens for it in
  a private temporary directory it makes. The engine removes the file and the directory as soon as the worker runs
  and reads the tail through a descriptor it keeps; the file is outside every digest and capped by `RLIMIT_FSIZE`.
- **Reach** no network and no other process: no socket of any family, no Mach lookup beyond what the interpreter needs
  to start, no new process, and no program started once the interpreter runs.
- **See** an environment of `PATH`, `LC_ALL` and `TZ` only, and no inherited descriptor but its two pipes, its error
  file and `/dev/null`.
- **Use**, at most, the limits the engine sets: wall-clock time from each request to its answer, CPU time, memory,
  and a file size equal to the error file's cap, with core dumps off. Linux enforces memory through `RLIMIT_AS`; on macOS, where it is not enforced, the engine reads the worker's
  footprint and ends the worker past the limit. A worker that passes a limit is ended and the run is refused. The
  limits change no row byte; they are recorded with the mechanism and digested in the plan's `generators` member,
  as section 5 states.

The macOS profile is adapted from the Codex base policy named above. The adapted file carries SPDX headers with
OpenAI's copyright and the engine's, a comment that names the source path and commit and lists every change
(Apache-2.0 section 4(b)), and the engine's `NOTICE` gains Codex's notice line (section 4(d)). Because `sandbox-exec`
is deprecated, a CI probe on macOS runs it on every change, so its removal becomes a refusal and a red run, never a
plugin that runs unconfined.

### 4. The protocol: two pipes, bounded frames, nothing pickled

The frames are ADR 0028's: a 4-byte big-endian length and then that many bytes, a JSON header frame in UTF-8 in which
a float, `NaN` or an infinity is refused, and a bound per frame that the reader checks before it takes a byte of the
frame. The engine writes requests to one pipe and reads replies from the other, each on a private descriptor of the
worker, so a `print` in plugin code reaches `/dev/null` and never the protocol.

1. **Hello.** The engine's first frame, `init`, names the protocol (`flux-generator-worker/1`), a token of 32 random
   bytes from `os.urandom`, the entry point, the distribution the registry resolved (whose version it checked
   there), and the options. The worker
   confines itself, checks the module's origin, imports the entry point and calls `factory(options)`, then answers
   once: `ready` with the protocol and the token, or `failed` naming the phase that failed (`confine`, `origin`,
   `import` or `factory`). A first reply that is neither, or any byte before it, ends the worker. The token tells the
   engine that the bytes it reads are its own worker's answer to its own request; it is not a defence against the
   plugin, which shares the worker's memory.
2. **Statement.** ADR 0032 section 5's request (the columns with their types and constraints, `n`, the range, the
   32-byte seed and the options) goes over; the plugin's `statement(request)` comes back, and the engine compares it with
   the declaration as it does today (`FLX-3120`).
3. **Model.** When the declaration names a model by its digest, size and media type, the engine reads the bytes itself,
   from the store the person names (ADR 0040: size, then digest, before anything else), and sends them as one payload
   frame after a `model` header that names their media type, digest and size. The worker answers `loaded`,
   `noLoadModel` or `raised` (amendment of 2026-12-17). The worker never opens the store and never sees a path of the run. `EVIDENCE.md` names
   the bytes the engine handed the plugin by that digest.
4. **Generate.** The engine asks for rows `start` to `stop` and the worker answers in chunks of at most 65,536 rows, in
   order: a header frame naming the chunk's range, then one frame per requested column, each a JSON array holding one
   value per row, as typed JSON. `str`, `int`, `bool` and `None` travel as themselves; `Decimal`, `float`, `date`,
   `datetime`, `bytes`, a list, a tuple and a mapping travel tagged with their type; any other object travels as its
   class's name only. The engine rebuilds each value and runs every check of ADR 0032 section 5 on it unchanged, so the
   first failure is refused (`FLX-3121`) with the same code and the same words as in the engine's own process, naming
   the plugin, the column and the row, never the value. A frame is bounded at 64 MiB before it is read, and a chunk that
   names another range, a column of the wrong length or an unrequested frame ends the worker.
5. **Errors and the end.** A plugin that raises is reported by the exception's class, as today. The engine sends `stop`
   and waits for the worker to exit; it ends a worker that does not. When the worker itself fails (it dies, passes a
   limit or breaks the protocol), the refusal quotes the last 2 KiB of the error file, with every control character
   escaped; the engine removed the file and its private directory when the worker started and reads the tail
   through a descriptor it keeps; only the scrubbed last 2 KiB are quoted, and nothing of it enters a digest or
   `EVIDENCE.md`.

The worker is untrusted as a whole. The engine trusts nothing it says beyond what the engine checks.

### 5. Same bytes in and out of the worker

The worker changes where a plugin runs, not what it is asked or what is written. The plugin's request, its seed and the model
bytes are the same; the values are checked and rendered by the engine, as they are today. A plugin stated `bytes`
gives the same digests in the worker as in the engine's process, and under every mechanism of section 2.
`--jobs` still does not split a plugin's expose, and `--shard I/N` still hands the worker the shard's range. The
mechanism, its policy's digest and the limits are recorded in the plan's `generators` member beside
`environmentDigest` and are digested with it, since that member already names the system and the machine. The rows'
bytes and their digests stay identical in and out of the worker; no recorded plan moves, and a change that would move
one takes a plan-era key. `EVIDENCE.md`'s "Reproducibility" says how each plugin ran, and under
`--generator-sandbox none` its first paragraph says the run had no sandbox.

### 6. Tests this record asks for

- **The hostile-plugin suite**, one plugin per probe, each refused or ended, with the run refused and nothing written:
  at least the 17 macOS probes above; on Linux the same set plus reading `/proc/<parent pid>/environ`, an abstract Unix
  socket, `io_uring_setup`, `ptrace` and `process_vm_readv` against the engine, a `.pth` file planted in the plugin's
  installation directory (it must not run), a write to `/dev/shm`, a descriptor inherited from the engine, and new
  processes and programs every way Python offers them: `os.fork`, `subprocess` running `/bin/sh` and a program under the
  interpreter's prefix, `os.posix_spawn`, `multiprocessing`, and a raw `clone3`.
- **Exhaustion:** a CPU spin, a memory balloon, a fork bomb, a reply that never ends, a frame that announces more than
  its bound, a slow reply past the wall clock. Each is ended within its limit.
- **Protocol:** stray output before `ready`, a wrong token or protocol, `failed` for each phase, a reply for another
  range, a float in a header, each tagged type and an untagged object; frames fuzzed with Hypothesis on every run.
- **Parity:** each refusal keeps its code and words in and out of the worker, for every misbehaviour the in-process
  tests pin.
- **Identity:** the same digests in and out of the worker for a plugin stated `bytes`, under `--jobs 1` and `--jobs 4`
  and each `--shard I/N`, on macOS and Linux.
- **Cost:** the worker adds at most 0.5 s to a run of the 32,561-row table above.
- **CI probes** on the macOS and Linux runners: a mechanism that stops working fails the run.
- **Refusals:** Windows without `--generator-sandbox none`; `auto` with no working mechanism; a named mechanism that
  does not work here; `--generator-sandbox` read from anywhere but the command line. Under `none` the worker still runs
  as a separate process, with the same frames, checks and limits.

## Threat model

The four steps of OWASP's Threat Modeling Cheat Sheet (CC BY-SA 4.0): decompose the application, identify and rank
threats with Microsoft's STRIDE categories as prompts, mitigate, then review and validate.

**1. Decompose.** Two principals: the person who runs `fluxsim`, whose rights the engine has, and the plugin's code,
which this record treats as hostile. Assets: the person's files, keys, environment and network; the engine's process
and its memory; the run's bytes and its record. Flows: the engine to the worker (hello, request, seed, model bytes)
and the worker to the engine (values, statement, error text). Trust boundaries: the process boundary, the operating
system's confinement, and the engine's value checks.

**2 and 3. Threats and mitigations.**

| # | STRIDE | Threat | Mitigation | Test that checks it |
|---|---|---|---|---|
| W1 | Elevation of privilege | Plugin code runs with the person's rights before any confinement: a `.pth` file, `sitecustomize` or `usercustomize`, an import-time hook, in the worker or in the engine's own process | plugins installed as wheels into a plugin directory that is never on the engine's `sys.path` nor a site directory; a `RECORD` with a `.pth` file or a customize module refused; a plugin in the engine's own environment refused; `python -I -S -B`; the worker confined before it imports the plugin | the `.pth` probe run against both the worker and the engine's process; a `sitecustomize` probe; a plugin in the engine's environment refused |
| W2 | Elevation of privilege | Escape through a kernel interface or another program: `io_uring`, `ptrace`, `bpf`, a namespace, a new process, a shell from the read-only directories | on Linux the worker's own seccomp filter (`execve` and `execveat` refused outright, `clone3` answered `ENOSYS`, non-thread `clone`, `fork` and `vfork` refused) and `PR_SET_NO_NEW_PRIVS`; on macOS Seatbelt denies `process-fork` and any `process-exec` but the interpreter's | the `io_uring`, `ptrace`, `fork`, `posix_spawn`, `multiprocessing`, `clone3` and shell probes, on each system |
| W3 | Information disclosure | Reading keys, the home directory, the keychain, the pasteboard, another process's environment or memory | deny-default reads; a private `/proc`; `PATH`, `LC_ALL` and `TZ` only; no `process_vm_*` | the home, `~/.ssh`, keychain, pasteboard, `/proc/<pid>/environ` and `process_vm_readv` probes |
| W4 | Information disclosure | Sending what it can read over the network, a Unix socket, an abstract socket or DNS, or through another call table | no socket of any family; foreign architectures and the x32 bit ended; Seatbelt denies `network*`; Landlock's TCP and abstract-socket rules where the ABI has them | the network, Unix-socket, abstract-socket and name-lookup probes; a socket through `int 0x80` and an x32 `socket`, each ended |
| W5 | Tampering | Changing the bundle, the run directory, the engine's code or a shell profile, so a later command runs it | no write anywhere; the file size limit is the error file's cap | the write probes, one per kind of target |
| W6 | Tampering | Values out of range or type, floats, `NaN`, an object of another class, a column of the wrong length | typed JSON rebuilt by the engine; every check of ADR 0032 section 5, with the in-process words; floats refused in headers | the protocol tests; a parity test that pins each refusal's code and words in and out of the worker |
| W7 | Spoofing | Plugin output read as an answer, or an answer for another request | protocol pipes on private descriptors, `/dev/null` on 0 and 1; the hello token; ranges checked on every chunk | stray-output, wrong-token and wrong-range tests |
| W8 | Denial of service | CPU, memory, a fork bomb, an endless or oversized reply, a hang | CPU, memory and wall-clock limits; frame bounds checked before reading; no new process | the exhaustion tests |
| W9 | Repudiation | No record of how a plugin ran, or a run under `none` that reads as confined | mechanism, policy digest and limits in the plan's `generators` member; `EVIDENCE.md` says how each plugin ran, `none` first | a record test per mechanism and for `none` |
| W10 | Information disclosure | Error text that carries terminal escapes or more than a refusal needs | the error file and its directory removed as soon as the worker runs, the engine reading the tail through a descriptor it keeps, outside every digest and `EVIDENCE.md`; a worker-failure refusal quotes only its last 2 KiB, control characters escaped; the file capped by `RLIMIT_FSIZE` | a plugin that prints escape sequences and a megabyte before failing: the refusal shows them escaped and short, the file stops at its cap |
| W11 | Elevation of privilege | A frame that runs code when parsed (pickle, an Arrow extension type) | JSON headers and JSON arrays only; nothing unpickled; no Arrow on this boundary | frame fuzzing; an import-linter contract that the worker module imports neither `pickle` nor `pyarrow` |
| W12 | Elevation of privilege | The sandbox silently missing: `sandbox-exec` removed, bubblewrap blocked, Landlock absent | probes; a named or `auto` mechanism that does not work is refused; CI probes on both systems | the CI probes; a test with each mechanism made unavailable |

What stays outside: a fault in the kernel or in Seatbelt itself, which the probes can find but not prevent; and the
values a plugin returns within its declared domain, which carry whatever its model holds. The second is the account's
to bound (ADR 0041), not the sandbox's. For a bundle nobody has reviewed, a virtual machine is still the stronger
boundary, and `docs/explanation/offline.md` keeps saying so.

**4. Review and validate.** The change that builds this record maps each row to its test in its description and is
reviewed against this table before it merges; a row whose test is missing is not done.

## Consequences

- Installing a plugin into its plugin directory no longer means trusting it with the person's rights. It means
  trusting what it returns within the domains the bundle declares, and the account it states, which the engine
  recomputes where it can (ADR 0041). Installing any distribution into the engine's own environment still means
  trusting it, which is why a plugin found there is refused, and why a plugin is installed as a wheel: an sdist's build
  runs code at install time, outside any sandbox.
- A run with a plugin is a little slower to start: one interpreter more, about 0.1 s on the measured table, and the
  values cross a pipe as typed JSON.
- A plugin that needs the network, a GPU, a write or a temporary file is refused in this version. That includes a
  model sampled on a GPU, which would need device access the profile does not give.
- Windows runs a plugin only under an explicit `--generator-sandbox none`, and its evidence says so.
- A bundle without `generators` is unchanged.

## What would change this decision

- A plugin that needs a GPU or a scratch directory: the profile would gain that one right, named and tested.
- `sandbox-exec` removed from macOS without a replacement the engine can drive: plugins would be refused on macOS
  rather than run unconfined.
- A Windows mechanism (AppContainer or a job object with a restricted token) that a probe can confirm.
- A faster wire form for values once the engine holds a slice as typed columns, the condition of ADR 0010's
  amendment of 2026-11-21 (step 5, judged): typed buffers instead of typed JSON, with the same checks on arrival.

## Amendment of 2026-12-17: the model crosses

Section 4 step 3 is built, on [ADR 0040](./0040-an-artefact-store-read-by-size-then-digest.md)'s model type.

- **When.** Only for a declaration that names its model by `digest`, `size` and `mediaType`, and only after the
  plugin's statement holds (`FLX-3120` first), so a plugin that states another model is never handed one. The engine
  read the bytes from the store before the worker started (ADR 0040, amended).
- **The frames.** A `model` request names the media type, the digest and the size, and is followed by one payload
  frame: the four-byte length, then the bytes, written without copying them behind the length. The worker reads the
  frame within the size its `model` request names, which is at most 1 GiB (`MODEL_LIMIT`), so a longer frame is refused before
  a byte of it is taken, and the frame must hold exactly that size. A worker takes one model at most; a second
  `model`, a size that is not a whole number in that range, or a frame of another length ends the worker
  (`FLX-3127`). The worker never opens the store and never sees a path of it.
- **The plugin's hook.** The plugin's generator object takes the bytes with `load_model(data)`, as safetensors'
  `load(data)` and ONNX Runtime's `InferenceSession(bytes)` take a model from memory. The worker answers `loaded`,
  `noLoadModel` when the object has no such method, or `raised` with the class of what it raised. Either of the last
  two is `FLX-3129`, naming the plugin and the expose and, for a raise, the class, never the text.
- **Same bytes.** The model is the same bytes in and out of the worker and under every mechanism, so section 5 holds.
  The bytes enter the plan as the model's descriptor only (ADR 0040, amended).
- **No load in the engine's process.** The registry's function that imported a plugin in the engine's own process,
  which only tests called, is removed: a plugin is imported in its worker alone. The tests that compare the worker with
  a plugin's own answers import it through a helper of their own.

Threat rows added to the table:

| # | STRIDE | Threat | Mitigation | Test that checks it |
|---|---|---|---|---|
| W13 | Tampering | A model swapped, truncated or changed by one byte in the store | read by size, then digest, before any plugin code runs (`FLX-3801`) | the flip, truncate, append and remove tests, with no worker started |
| W14 | Denial of service | A model frame that announces more than its request, or a second model | the frame is read within the size its `model` request names, at most 1 GiB; one model per worker | the protocol tests that end the worker |
| W15 | Information disclosure | The store's path or a byte of the model in a message or a record | the worker is handed bytes, never a path; refusals name the expose, the digest, the check and the store the person named; `EVIDENCE.md` names the digest, the size and the media type only | the refusal and evidence tests |
