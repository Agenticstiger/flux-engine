---
title: "The MCP tools"
description: "The tools fluxsim mcp serves for living clones: what each reads or does, the two-step writes, the bounds and the rules that keep a connected client inside one project."
---

# The MCP tools

`fluxsim mcp --root DIR` serves tools over standard input and output, for the living clones under one project root. It is built on the official MCP Python SDK, which the `[mcp]` extra installs: `pip install 'flux-sim-engine[mcp]'`. The command and its options are on the [command page](./cli/mcp.md); the reasons are in [ADR 0045](../adr/0045-a-living-clone-is-reached-through-one-api.md) section 6.

The server is a client of the engine like any other: it reaches a clone through the facade callables `clone_try`, `clone_up`, `clone_status`, `clone_pause`, `clone_resume`, `clone_speed` and `clone_stop`, and through the clone stages that list clones and peek at rows. It reads no clone directory itself and makes no digest or badge: what a tool returns is what the command line prints with `--json`.

## The read tools

These are always served. Each is annotated read-only.

| Tool | Arguments | Returns |
|---|---|---|
| `clone_list` | none | the clones under the root: path, clone id, committed tick, state and privacy badge |
| `clone_status` | `clone_dir` | one clone's view: tick, head, tick length, rows per stream, checkpoints, state, pace, ticks per second, lag and badge, and the last request it acknowledged |
| `clone_peek` | `clone_dir`, `ticks`, `rows`, `stream` | the first rows of each stream for the last committed ticks, each row as the list of values the clone stores |
| `clone_try` | `ticks`, `rows`, `tick` | the first ticks of the built-in demo world, run in a scratch directory that is removed |

A peek is bounded: at most 5 ticks, 50 rows for a stream and tick, and 64 KiB of rows in all. A stream file of a tick above 1 MiB is reported as too large and not read. A peek reads the committed files without a lock and moves nothing. A try is at most 30 ticks and 10 rows per stream.

## The write tools

These are served only when the person starts the server with `--allow-writes`. Without the flag the tool list holds none of them. Windows has no control file, so there the server serves the read tools only.

Each write is two tools. The prepare tool changes nothing: it returns the plan, a single-use token and the time the token lasts. The complete tool takes the token and the same arguments, and does it.

| Prepare tool | Complete tool | What it does |
|---|---|---|
| `clone_up_prepare` | `clone_up_complete` | starts a clone of a bundle under the root, or of the demo world, as a process of its own; needs `ticks`, `until` or a pace other than `max` |
| `clone_pause_prepare` | `clone_pause_complete` | pauses a running clone after the tick in hand |
| `clone_resume_prepare` | `clone_resume_complete` | runs a paused clone on |
| `clone_speed_prepare` | `clone_speed_complete` | gives a running or paused clone a new pace |
| `clone_stop_prepare` | `clone_stop_complete` | stops a clone after the tick in hand; it checkpoints and exits |

The complete tools carry the annotation that they are not read-only. `clone_stop_complete` is annotated destructive, and `clone_up_complete` is annotated as not idempotent.

A token:

- is bound to the tool and its arguments, so a complete call with another argument is refused;
- is used once: a token that was presented is spent, whether or not the call was accepted, so a changed argument needs a new prepare;
- lasts 120 seconds;
- lives in the server's memory only, and is gone when the server ends.

Prepare and complete let the host show the plan to the person before it runs. The gate on writing at all is `--allow-writes`, which the person sets.

## One project

Every path a client gives is relative to the root, or an absolute path that names a place inside it. A `..` that leaves the root, an absolute path outside it and a link anywhere on the way are refused. A refusal and an engine message name no path outside the root: the root shows as `.` and any other absolute path is hidden. The server opens no network connection.

## Errors

A tool that fails returns an MCP error result whose text is the engine's message, with its `FLX` code when it has one. `fluxsim explain FLX-nnnn` says what the code means.
