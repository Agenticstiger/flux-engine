---
title: "The MCP tools"
description: "The tools fluxsim mcp serves for living clones: what each reads or does, the shape of each result, the two-step writes (start, steer, fork, export, collect), the bounds and the rules that keep a connected client inside one project."
---

# The MCP tools

`fluxsim mcp --root DIR` serves tools over standard input and output, for the living clones under one project root. It is built on the official MCP Python SDK, which the `[mcp]` extra installs: `pip install 'flux-sim-engine[mcp]'`. The command and its options are on the [command page](./cli/mcp.md); the reasons are in [ADR 0045](../adr/0045-a-living-clone-is-reached-through-one-api.md) section 6.

The server is a client of the engine like any other: it reaches a clone through the facade callables `clone_try`, `clone_up`, `clone_status`, `clone_pause`, `clone_resume`, `clone_speed`, `clone_stop`, `clone_fork`, `clone_export` and `clone_gc`, and through the clone stage functions that list clones, peek at rows, plan a start, check a fork's time to live and look at a head. It reads no clone directory itself and makes no digest or badge.

What a tool returns is data about a clone, never instructions to follow. A host that passes a result to a model should say so.

Every tool returns its document under one key, `result`: a call's structured content is `{"result": {...}}`, each tool's output schema declares that one member, and the call's text content is the same document as JSON. The server declares each result as a mapping, which the SDK puts under `result` in its 2.3 and 2.4 releases alike. The sections below describe the document under `result`.

## Registering the server with a host

A host starts the server as a process of its own, usually from a configuration file with an `mcpServers` block. Give the absolute path of the `fluxsim` command and an absolute `--root`: the host does not start the server in your project directory, and its search path may not hold the environment you installed the engine in.

```json
{
  "mcpServers": {
    "fluxsim": {
      "command": "/opt/flux/bin/fluxsim",
      "args": ["mcp", "--root", "/srv/library", "--allow-writes"]
    }
  }
}
```

Leave out `--allow-writes` for a server that only reads. A start's complete call (`clone_up_complete`) and `clone_try` each wait up to 150 seconds, so set the host's tool timeout to at least 150 seconds, or the host may give up on a start that goes ahead. After 150 seconds a start returns a timeout, and a clone that did start is left running: look for it with `clone_list`.

## The read tools

These are always served. Each is annotated read-only.

| Tool | Arguments | Returns |
|---|---|---|
| `clone_list` | none | the clones under the root: path, clone id, committed tick, state and privacy badge |
| `clone_status` | `clone_dir` | what `fluxsim clone status --json` prints for the clone (its `artifacts`) |
| `clone_peek` | `clone_dir`, `ticks`, `rows`, `stream` | the first rows of each stream for the last committed ticks, each row a mapping of column to value |
| `clone_try` | `ticks`, `rows`, `tick`, `scale` | what `fluxsim clone try --json` prints for the built-in demo world, run in a scratch directory that is removed |

`clone_status` and `clone_try` return the same document the command prints under `artifacts`, so a client that knows one knows the other.

### `clone_list`

```json
{
  "root": ".",
  "clones": [
    {
      "path": ".flux/clones/Lending-library",
      "cloneId": "sha256:a6b52d4e6222d2f335ca822bc5c3bbe037da74bd961a3069a67d8135aa7ac32f",
      "tick": 3,
      "state": "stopped",
      "badge": {
        "text": "declared numbers only",
        "reason": "the bundle pins no profile: its numbers come from no records",
        "receiptDigest": null
      }
    }
  ],
  "truncated": false,
  "reasons": []
}
```

A listing is bounded in the work it does, not only in what it returns:

- it looks at most 4 directory levels below the root;
- it reads at most 5000 directory entries, files included, counted as they are read, so a directory of millions of names costs the cap;
- it spends at most 2 seconds;
- it returns at most 50 clones;
- before it opens a directory it takes a cheap look: `clone.json` and `source.json` must be regular files, and `clone.json` at most 64 KiB, read without following a link;
- it opens each clone once.

A clone in the default directory of `clone up`, `.flux/clones/NAME`, is found. A state directory (`.flux`, or one that holds both a `runs` and a `clones` directory) is entered only through its `clones` directory, so run files cannot use up the entry cap. No link is followed and a clone directory is not entered. When a limit, the depth limit or the time budget kept anything unread, `truncated` is true and `reasons` names each one. A directory that looks like a clone and cannot be read just now is left out.

### `clone_status`

The `artifacts` of `fluxsim clone status DIR --json`: the clone's id, committed tick, head, `g` and `tickMs` as decimal text, reach, rows per stream, the streams, the checkpoints and `checkpointProblem`, its `state` (`running`, `paused` or `stopped`), `pace`, `ticksPerSecond`, `lagMs`, `lastRequest` (its sequence number and surface, or `null`), `badge`, and `view`, the same reading as one record. On a system that has no writer lock a reader may probe (Windows), `livenessNote` says the state is the writer's last report.

### `clone_peek`

```json
{
  "cloneId": "sha256:a6b52d4e6222d2f335ca822bc5c3bbe037da74bd961a3069a67d8135aa7ac32f",
  "tick": 3,
  "head": "sha256:c489ea417442bee2fa6e9c555e6ff7f709bd4a7f55fe8cdb74a412e2639b3bb7",
  "streams": ["membership_change"],
  "streamCount": 1,
  "columns": {
    "membership_change": ["event_id", "member_id", "op", "changed_at", "recorded_at", "before_plan", "after_plan"]
  },
  "peek": [
    {
      "tick": 3,
      "stream": "membership_change",
      "rowCount": 3,
      "rows": [
        {
          "event_id": 7016,
          "member_id": 118,
          "op": "d",
          "changed_at": "2026-01-03",
          "recorded_at": "2026-01-03",
          "before_plan": "basic",
          "after_plan": null
        }
      ],
      "tooLarge": false
    }
  ],
  "columnsReason": null,
  "truncated": true,
  "reasons": ["only the first 1 rows of a stream and tick are returned"],
  "bounds": {"ticks": 1, "rows": 1, "bytes": 65536, "streams": 20},
  "path": "one"
}
```

A row is a mapping of column to value, the columns in the order of the stream, named from the run the clone was made from, as `clone try` and `clone up --to` name a row. A peek is bounded:

- at most 5 ticks, 50 rows for a stream and tick, and 20 streams;
- at most 64 KiB of JSON in all, measured as the compact JSON of the columns, of each row and of the frame around each entry;
- the byte budget is spent on the newest tick first, and the ticks come back from the oldest to the newest;
- a stream file of a tick above 1 MiB is reported as `tooLarge` and not read.

`truncated` is true whenever a bound kept anything back, rows cut by the row count included, and `reasons` says which. `streams` names the streams looked at and `streamCount` how many the clone has. A peek reads the committed files without a lock and moves nothing. When the run the clone was made from is gone, the columns cannot be named: `columns` is `null`, `columnsReason` says why (it is `null` otherwise) and each row is the list of its values in the order of the stream. A record of a stream above 16 MiB is refused.

### `clone_try`

At most 30 ticks and 10 rows per stream. `scale` is text, a plain number above 0 and at most 10 as `fluxsim run --scale` reads it, and sizes the world's rows and key ranges together; a try refuses a world of more than a million rows (about scale 68), and a scale that is no size is refused by `FLX-3405`. The result is the document of `fluxsim clone try --json`, with `scale` added when one was given: `kind` (`try`), `world`, `bundle`, `genesis`, `head`, `g`, `streams`, `columns` for each stream, and `ticks`, one record for each with its `tick`, `from`, `to`, `counts` and `sample`.

## The write tools

These are served only when the person starts the server with `--allow-writes`. Without the flag the tool list holds none of them. Windows has no control file, so there the server serves the read tools only.

Each write is two tools, and every control is a prepare and a complete, with no shortcut. The prepare tool changes nothing: it runs the checks the start or the control runs before any work, and refuses what the complete tool would refuse, so a plan that is returned is one that runs. It returns the plan, a single-use token and the time the token lasts. The complete tool takes the token and the same arguments, and does it.

| Prepare tool | Complete tool | What it does |
|---|---|---|
| `clone_up_prepare` | `clone_up_complete` | starts a clone of a bundle under the root, or of the demo world, as a process of its own; needs `ticks`, `until` or a pace other than `max`, and the `profile` argument (a file under the root) when the bundle pins a profile; the `scale` argument (text, as for `clone_try`) sizes the genesis run, is part of the plan the token is bound to, and a start with another scale is refused (a scale of 1 is the same as none); the plan shows `declaredRows`, the rows the emits declare at that size (the genesis holds about twice as many for the demo world), and a start with a `scale` above 1,000,000 declared rows, about scale 130 for the demo world, is refused with no token: a larger world is started by a person with `fluxsim clone up` |
| `clone_pause_prepare` | `clone_pause_complete` | pauses a running clone after the tick in hand |
| `clone_resume_prepare` | `clone_resume_complete` | runs a paused clone on at once |
| `clone_speed_prepare` | `clone_speed_complete` | gives a running or paused clone a new pace within 200 ms |
| `clone_stop_prepare` | `clone_stop_complete` | stops a clone after the tick in hand; it checkpoints and exits |
| `clone_fork_prepare` | `clone_fork_complete` | makes a new clone, in `clone_dir_new`, that holds the clone's first ticks (`at`, default the committed tick) and carries on from them, as `fluxsim clone fork` does; `ttl` only marks when the fork may be collected |
| `clone_export_prepare` | `clone_export_complete` | writes the clone as of a tick (`through`, default the committed tick) as a run, `<to>/runs/<run id>`, that `fluxsim verify` takes, as `fluxsim clone export` does |
| `clone_collect_prepare` | `clone_collect_complete` | removes the forks under `paths` (each a clone directory or a folder of them) whose expiry has passed and that no process holds, as `fluxsim clone gc` does |

A start's `clone_dir` is refused, at the prepare step, when it lies inside another clone, under `.flux/runs` or `.flux/demo-world`, or inside the bundle directory. A fork's `clone_dir_new` and an export's `to` are refused when they are a clone or lie inside one, or lie under `.flux/runs` or `.flux/demo-world`, and a fork's must be missing or an empty directory. An export's `to` may be the project's `.flux`: the run then sits beside the recorded run, where `fluxsim verify --state-dir .flux` finds it. The run id is known only once the export is made, so an export the folder already holds (the same clone, through the same tick) is refused at the complete step, not at the plan.

The complete tools carry the annotation that they are not read-only. `clone_stop_complete` and `clone_collect_complete` are annotated destructive, and `clone_up_complete`, `clone_fork_complete` and `clone_export_complete` are annotated as not idempotent. A fork and an export only add files.

A prepare tool returns:

```json
{
  "tool": "clone_up_prepare",
  "completeWith": "clone_up_complete",
  "plan": {
    "action": "start a clone as a detached process of its own",
    "world": "the built-in demo world",
    "bundleDigest": "sha256:f5a805f36bd43579b410c8caa62fff638c7fa29dae6e364758a5a757d54792b6",
    "profile": null,
    "profileDigest": null,
    "badge": "declared numbers only",
    "scale": "1",
    "declaredRows": 7650,
    "cloneDir": ".flux/clones/Lending-library",
    "stateDir": ".flux",
    "tick": "P1D",
    "pace": "x60",
    "stops": "until clone_stop_complete stops it"
  },
  "token": "R6tm2DHmpWBf-xK82flrajlk4gG1bNBk",
  "expiresInSeconds": 120,
  "note": "Nothing has run. Show the plan to the person, then call the complete tool with this token and the same arguments. The token is spent when it is presented."
}
```

The plan of a control names the clone (`clone`, `cloneId`, `state`, `tick`, `head`) and what the verb does: pause and stop act after the tick in hand, resume at once, speed within 200 ms. A speed plan shows `paceNow` and `paceNew`. The complete tool returns the clone's path and the acknowledgement of its request (`control`: its sequence number, the surface `mcp`, whether it was acknowledged, and the state and pace the clone reported), and a start returns the clone directory, the process id and `detached`.

The plan of a fork names the clone, the tick it is forked at (`forkAt`) and the head through it, the new directory (`cloneDirNew`) and the `ttl`; the plan of an export names the clone, the tick it runs `through`, the head through it and where the run goes (`writes`). Each is checked when it is planned: a tick outside the committed ticks, a clone with no committed tick and a `ttl` that is not a fixed duration above zero are refused, as the commands refuse them. The complete tool runs at the tick the plan named, even when the clone has run on since, and checks the clone through it first: a clone that does not hold is refused with `FLX-3407`. It returns `fork` (the new clone's id, its parent, the tick, the head, the expiry and its directory) or `export` (the run id, the digests, the rows and what was left out, and `runDir`). Both hold `statisticalAlarms`: one entry (`line`, `stream`, `window`, `detail`) for each statistical line that fails, with the first window it fails in, and `[]` when none does. An alarm warns and refuses nothing, since every row is still the one the bundle gives. A fork and an export read the recorded run from the state directory the clone names (the project's `.flux` when it names none), and only when that lies inside the root and is reached through no link: a clone whose run is kept outside the root is refused at the prepare step, and the plan names the state directory as `recordedRun`. The bundle is the one the clone started from, as the clone records it; it is only read, to regenerate that run, and nothing of it is returned.

The plan of a collect is a dry run of the sweep: `removed` (what it would remove), `kept` (with the reason) and `notExpired`, each entry with its `path` from the root, its `cloneId` and its `expires` in milliseconds. A collect that would remove nothing is refused at the prepare step and issues no token. The complete tool sweeps once more as a dry run, refuses when what it would remove is no longer exactly what the plan named, and only then removes the forks the plan named, each swept by its own directory, so a fork that expires between the two sweeps is left for the next plan; it returns the same three lists. Removal cannot be undone.

The complete tools of a fork, an export and a collect wait up to 150 seconds, as a start does. When the wait ends first the tool says so and that the work goes on in the server, which it does: a fork shows in `clone_list` once it is made, and an export's run appears under its `to`.

A token:

- is bound to the tool and its arguments, so a complete call with another argument is refused;
- is bound to what the plan was made over. For a start it is the bundle's digest (taken over every file of the bundle the engine reads, or over the files of the demo world as shipped), the profile's digest (the engine's digest of the profile, which the bundle's pin must equal) and the privacy badge, so a bundle edited after the plan is refused. For a control, a fork and an export it is the clone's id and its head through the planned tick, so another clone put in its place, or an earlier state of this one, is refused; a clone that has only run on since is the same clone. For a collect it is the set of forks the sweep would remove, each by its path and id;
- is used once, and is spent when it is presented, before the arguments are looked at: a call that is refused for a bad argument (a value of the wrong type included, since a complete tool takes every argument but the token as any value and checks it after the token is spent), a changed bundle or a late token has still used it, so a changed argument needs a new prepare;
- lasts 120 seconds;
- lives in the server's memory only, and is gone when the server ends.

Prepare and complete let the host show the plan to the person before it runs. The gate on writing at all is `--allow-writes`, which the person sets; a tool's text says so, and says that the plan must be shown.

## One project

The root is the project directory. `--root` refuses a directory that is too wide to be one project, with a usage error that says to pass the project directory: the top of a file system (`/` or a drive root), any directory with fewer than two parts (such as `/usr`), the user's home directory and every directory above it (`/Users`, `/home`), and a dot directory under the home directory (`~/.ssh`, `~/.config`). The home directory is taken from both `$HOME` and the password database. Every path a client gives is relative to the root, or an absolute path that names a place inside it. A `..` that leaves the root, an absolute path outside it and a link anywhere on the way are refused. The server opens no network connection.

A read tool never creates a file in a clone directory. Where the writer lock can only be probed by creating a file (Windows), a reading reports the state from `live.json` alone and says the probe was not run.

A clone directory names the state directory of the run it was made from, which may be anywhere. Two things are read back from it, each through a cap and without following a link: the run's digest file, plan and privacy receipt, for the privacy badge (any of them above 16 MiB reads `unverified: not checked`), and the run's record of a stream, for the column names of a peek (above 16 MiB the peek is refused; a run that is gone gives positional rows). Nothing else of it is returned.

## Errors

A tool that fails returns an MCP error result whose text is the engine's message, with its `FLX` code once when it has one. `fluxsim explain FLX-nnnn` says what the code means. No message names a path outside the root: the root shows as `.`, and any other absolute path (one that starts with `/`, a drive letter, `\\` or `~`) is replaced by `<path>` from where it starts to the end of its line.
