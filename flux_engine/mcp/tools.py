# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The tools of ``fluxsim mcp``: a table, and the handlers behind it (ADR 0045 section 6).

This module imports no MCP SDK; :mod:`flux_engine.mcp.server` registers the table's tools with
it. Every handler reaches a clone through the engine facade (:mod:`flux_engine.engine`) or a
clone stage and renders the result with :func:`~flux_engine.clone.documents.clone_document`. None
reads a clone directory, and none computes a digest or a badge.

The read tools list clones, read one's status, peek at its last committed rows and try the demo
world. With writes enabled there is a prepare tool and a complete tool for each of up (detached),
pause, resume, speed and stop. A prepare tool changes nothing: it returns what would run and a
single-use token bound to the tool's arguments; the complete tool takes the token and the same
arguments and runs it.
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from flux_engine.mcp._errors import ToolFailure
from flux_engine.mcp._paths import ProjectRoot
from flux_engine.mcp._tokens import TokenStore

__all__ = ["TOOL_TABLE", "ToolFailure", "ToolSet", "ToolSpec", "tool_specs", "writes_possible"]

#: Where a started clone and its genesis run are kept, inside the root.
STATE_DIRECTORY = ".flux"
#: The most ticks and rows the demo world's try returns.
TRY_MAX_TICKS = 30
TRY_MAX_ROWS = 10
#: How long a detached start may take before the call stops waiting, in seconds.
_UP_TIMEOUT = 150.0
#: How long a control request waits for the clone's acknowledgement, in seconds.
_CONTROL_WAIT = 5.0
#: The most characters of an engine message a failure returns.
_MESSAGE_LIMIT = 600


@dataclass(frozen=True)
class ToolSpec:
    """One tool: its name (also its handler's name on :class:`ToolSet`), text and annotations."""

    name: str
    description: str
    write: bool = False
    read_only: bool = True
    destructive: bool = False
    idempotent: bool = True


def writes_possible() -> bool:
    """Whether this system can steer a clone at all: the control file is POSIX only."""
    return sys.platform != "win32"


_ROOT = "A path is relative to the project root and may not leave it or cross a link."

_READ: Tuple[ToolSpec, ...] = (
    ToolSpec(
        "clone_list",
        "List the living clones under the project root: each one's path, id, committed tick, "
        "state and privacy badge. " + _ROOT,
    ),
    ToolSpec(
        "clone_status",
        "Read one clone: its committed tick, head, tick length, rows per stream, state (running, "
        "paused or stopped), pace, ticks per second, lag and privacy badge. " + _ROOT,
    ),
    ToolSpec(
        "clone_peek",
        "Look at the rows of a clone's last committed ticks, as stored (each row a list of values), "
        "bounded in ticks (at most 5), rows per stream and tick (at most 50) and bytes. Read "
        "without a lock; nothing moves. " + _ROOT,
    ),
    ToolSpec(
        "clone_try",
        "Run the first ticks of the built-in demo world in a scratch directory and return them. "
        "Needs no data and sends nothing anywhere; at most 30 ticks and 10 rows per stream.",
    ),
)

_WRITE: Tuple[ToolSpec, ...] = (
    ToolSpec(
        "clone_up_prepare",
        "Plan starting a clone as a detached process: a bundle under the root, or the built-in "
        "demo world. Needs ticks, until or a pace other than max. Changes nothing; returns the "
        "plan and a single-use token for clone_up_complete. " + _ROOT,
    ),
    ToolSpec(
        "clone_up_complete",
        "Start the clone that clone_up_prepare planned. Takes its token and the same arguments.",
        write=True,
        read_only=False,
        idempotent=False,
    ),
    ToolSpec(
        "clone_pause_prepare",
        "Plan pausing a running clone after the tick in hand. Changes nothing; returns the plan "
        "and a single-use token for clone_pause_complete. " + _ROOT,
    ),
    ToolSpec(
        "clone_pause_complete",
        "Pause the clone that clone_pause_prepare planned. Takes its token and the same arguments.",
        write=True,
        read_only=False,
    ),
    ToolSpec(
        "clone_resume_prepare",
        "Plan running a paused clone on. Changes nothing; returns the plan and a single-use token "
        "for clone_resume_complete. " + _ROOT,
    ),
    ToolSpec(
        "clone_resume_complete",
        "Run on the clone that clone_resume_prepare planned. Takes its token and the same "
        "arguments.",
        write=True,
        read_only=False,
    ),
    ToolSpec(
        "clone_speed_prepare",
        "Plan giving a running clone a new pace (max, realtime, xN or live). Changes nothing; "
        "returns the plan and a single-use token for clone_speed_complete. " + _ROOT,
    ),
    ToolSpec(
        "clone_speed_complete",
        "Give the clone the pace that clone_speed_prepare planned. Takes its token and the same "
        "arguments.",
        write=True,
        read_only=False,
    ),
    ToolSpec(
        "clone_stop_prepare",
        "Plan stopping a running clone after the tick in hand; it checkpoints and exits. Changes "
        "nothing; returns the plan and a single-use token for clone_stop_complete. " + _ROOT,
    ),
    ToolSpec(
        "clone_stop_complete",
        "Stop the clone that clone_stop_prepare planned. Takes its token and the same arguments.",
        write=True,
        read_only=False,
        destructive=True,
    ),
)

#: Every tool the server can offer, reads first.
TOOL_TABLE: Tuple[ToolSpec, ...] = _READ + _WRITE


def tool_specs(allow_writes: bool) -> Tuple[ToolSpec, ...]:
    """The tools offered: the read tools, and with *allow_writes* (and a system that can) the write ones."""
    if allow_writes and writes_possible():
        return TOOL_TABLE
    return _READ


def _clamp_text(text: str) -> str:
    return text if len(text) <= _MESSAGE_LIMIT else text[:_MESSAGE_LIMIT] + "..."


class ToolSet:
    """The handlers of the tools, for one project *root*.

    *allow_writes* is what the person set on the command line; a handler of a write tool refuses
    when it is false, whatever a client sends.
    """

    def __init__(
        self,
        root: ProjectRoot,
        tokens: TokenStore,
        *,
        allow_writes: bool = False,
    ) -> None:
        self.root = root
        self.tokens = tokens
        self.allow_writes = allow_writes and writes_possible()

    # -- shared ----------------------------------------------------------------------------

    def _failure(self, stage: Any) -> ToolFailure:
        code = getattr(stage, "error_code", None)
        text = self.root.scrub((stage.stderr or "").strip()) or f"{stage.stage} failed"
        return ToolFailure(_clamp_text(f"{code}: {text}" if code else text))

    def _require(self, result: Any) -> Any:
        if not result.success:
            raise self._failure(result)
        return result

    def _writes(self) -> None:
        if not self.allow_writes:
            raise ToolFailure(
                "writes are not enabled: the person starts the server with --allow-writes"
            )

    def _clone_path(self, clone_dir: object) -> Any:
        return self.root.resolve(clone_dir)

    async def _view(self, clone_dir: Any) -> Any:
        from flux_engine import engine

        result = self._require(await engine.clone_status(clone_dir))
        return result.artifacts["view"]

    # -- reads -----------------------------------------------------------------------------

    async def clone_list(self) -> Dict[str, Any]:
        from flux_engine.clone import stages
        from flux_engine.clone.documents import clone_document

        result = self._require(await asyncio.to_thread(stages.list_stage, self.root.path))
        clones: List[Dict[str, Any]] = []
        for item in result.artifacts["clones"]:
            view = clone_document(item["view"])
            clones.append(
                {
                    "path": self.root.relative(self.root.path / item["path"]),
                    "cloneId": view["cloneId"],
                    "tick": view["tick"],
                    "state": view["state"],
                    "badge": view["badge"],
                }
            )
        return {
            "root": ".",
            "clones": clones,
            "truncated": bool(result.artifacts["truncated"]),
            "reasons": list(result.artifacts["reasons"]),
        }

    async def clone_status(self, clone_dir: str) -> Dict[str, Any]:
        from flux_engine import engine
        from flux_engine.clone.documents import clone_document

        path = self._clone_path(clone_dir)
        result = self._require(await engine.clone_status(path))
        return {
            "path": self.root.relative(path),
            "view": clone_document(result.artifacts["view"]),
            "lastRequest": result.artifacts.get("lastRequest"),
        }

    async def clone_peek(
        self,
        clone_dir: str,
        ticks: int = 1,
        rows: int = 5,
        stream: Optional[str] = None,
    ) -> Dict[str, Any]:
        from flux_engine.clone import stages

        path = self._clone_path(clone_dir)
        result = self._require(
            await asyncio.to_thread(stages.peek_stage, path, ticks=ticks, rows=rows, stream=stream)
        )
        document = dict(result.artifacts)
        document["path"] = self.root.relative(path)
        return document

    async def clone_try(
        self, ticks: int = 5, rows: int = 3, tick: Optional[str] = None
    ) -> Dict[str, Any]:
        from flux_engine import engine
        from flux_engine.clone.documents import clone_document

        for name, value, most in (("ticks", ticks, TRY_MAX_TICKS), ("rows", rows, TRY_MAX_ROWS)):
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= most:
                raise ToolFailure(f"{name} is a whole number from 1 to {most}")
        result = self._require(
            await engine.clone_try(None, ticks=ticks, rows=rows, tick=tick, timeout=_UP_TIMEOUT)
        )
        artifacts = result.artifacts
        return {
            "world": artifacts.get("world"),
            "streams": list(artifacts.get("streams", ())),
            "genesis": artifacts.get("genesis"),
            "head": artifacts.get("head"),
            "ticks": [clone_document(item) for item in artifacts["ticks"]],
        }

    # -- the two steps -----------------------------------------------------------------------

    def _plan(self, tool: str, arguments: Dict[str, Any], plan: Dict[str, Any]) -> Dict[str, Any]:
        token = self.tokens.issue(tool, arguments)
        return {
            "tool": tool,
            "completeWith": tool.replace("_prepare", "_complete"),
            "plan": plan,
            "token": token,
            "expiresInSeconds": int(self.tokens.seconds),
            "note": "Nothing has run. Show the plan to the person, then call the complete tool "
            "with this token and the same arguments.",
        }

    def _redeem(self, tool: str, token: str, arguments: Dict[str, Any]) -> None:
        self._writes()
        self.tokens.redeem(token, tool, arguments)

    async def _running_view(
        self, clone_dir: str, allowed: Tuple[str, ...], action: str
    ) -> Tuple[Any, Any]:
        path = self._clone_path(clone_dir)
        view = await self._view(path)
        if view.state not in allowed:
            raise ToolFailure(
                f"the clone is {view.state}; {action} needs it {' or '.join(allowed)}"
            )
        return path, view

    # up

    def _up_arguments(
        self,
        bundle: Optional[str],
        clone_dir: Optional[str],
        tick: Optional[str],
        pace: Optional[str],
        ticks: Optional[int],
        until: Optional[str],
    ) -> Tuple[Dict[str, Any], Any, Any]:
        bundle_path = None if bundle is None else self.root.resolve(bundle)
        if bundle_path is not None and not bundle_path.is_dir():
            raise ToolFailure("the bundle is not a directory under the project root")
        target = None if clone_dir is None else self.root.resolve(clone_dir)
        self.root.resolve(STATE_DIRECTORY)
        if ticks is None and until is None and (pace is None or pace.strip() == "max"):
            raise ToolFailure(
                "give ticks or until, or a pace other than max: a clone would never stop"
            )
        arguments = {
            "bundle": None if bundle_path is None else self.root.relative(bundle_path),
            "clone_dir": None if target is None else self.root.relative(target),
            "tick": tick,
            "pace": pace,
            "ticks": ticks,
            "until": until,
        }
        return arguments, bundle_path, target

    async def clone_up_prepare(
        self,
        bundle: Optional[str] = None,
        clone_dir: Optional[str] = None,
        tick: Optional[str] = None,
        pace: Optional[str] = None,
        ticks: Optional[int] = None,
        until: Optional[str] = None,
    ) -> Dict[str, Any]:
        self._writes()
        arguments, _, _ = self._up_arguments(bundle, clone_dir, tick, pace, ticks, until)
        stop = (
            f"after {ticks} ticks"
            if ticks is not None
            else f"at {until}" if until is not None else "until clone_stop_complete stops it"
        )
        plan = {
            "action": "start a clone as a detached process of its own",
            "world": arguments["bundle"] or "the built-in demo world",
            "cloneDir": arguments["clone_dir"] or f"{STATE_DIRECTORY}/clones/<name of the world>",
            "stateDir": STATE_DIRECTORY,
            "tick": tick or "P1D",
            "pace": pace or "max",
            "stops": stop,
        }
        return self._plan("clone_up_prepare", arguments, plan)

    async def clone_up_complete(
        self,
        token: str,
        bundle: Optional[str] = None,
        clone_dir: Optional[str] = None,
        tick: Optional[str] = None,
        pace: Optional[str] = None,
        ticks: Optional[int] = None,
        until: Optional[str] = None,
    ) -> Dict[str, Any]:
        from flux_engine import engine

        self._writes()
        arguments, bundle_path, target = self._up_arguments(
            bundle, clone_dir, tick, pace, ticks, until
        )
        self._redeem("clone_up_prepare", token, arguments)
        result = self._require(
            await engine.clone_up(
                bundle_path,
                ticks=ticks,
                until=until,
                clone_dir=target,
                tick=tick,
                pace=pace,
                detach=True,
                state_dir=self.root.path / STATE_DIRECTORY,
                timeout=_UP_TIMEOUT,
            )
        )
        return {
            "cloneDir": self.root.relative(str(result.artifacts["cloneDir"])),
            "pid": result.artifacts.get("pid"),
            "detached": True,
        }

    # pause, resume, stop

    async def _prepare_control(
        self,
        verb: str,
        clone_dir: str,
        allowed: Tuple[str, ...],
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        self._writes()
        path, view = await self._running_view(clone_dir, allowed, verb)
        arguments: Dict[str, Any] = {"clone_dir": self.root.relative(path), **(extra or {})}
        plan: Dict[str, Any] = {
            "action": f"{verb} the clone after the tick in hand",
            "clone": arguments["clone_dir"],
            "state": view.state,
            "tick": view.tick,
            "pace": view.pace,
            **(extra or {}),
        }
        return self._plan(f"clone_{verb}_prepare", arguments, plan)

    async def _complete_control(
        self,
        verb: str,
        token: str,
        clone_dir: str,
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        from flux_engine import engine
        from flux_engine.clone.documents import clone_document

        self._writes()
        path = self._clone_path(clone_dir)
        arguments = {"clone_dir": self.root.relative(path), **(extra or {})}
        self._redeem(f"clone_{verb}_prepare", token, arguments)
        call = getattr(engine, f"clone_{verb}")
        result = self._require(await call(path, surface="mcp", wait=_CONTROL_WAIT, **(extra or {})))
        return {
            "clone": arguments["clone_dir"],
            "control": clone_document(result.artifacts["control"]),
        }

    async def clone_pause_prepare(self, clone_dir: str) -> Dict[str, Any]:
        return await self._prepare_control("pause", clone_dir, ("running",))

    async def clone_pause_complete(self, token: str, clone_dir: str) -> Dict[str, Any]:
        return await self._complete_control("pause", token, clone_dir)

    async def clone_resume_prepare(self, clone_dir: str) -> Dict[str, Any]:
        return await self._prepare_control("resume", clone_dir, ("paused",))

    async def clone_resume_complete(self, token: str, clone_dir: str) -> Dict[str, Any]:
        return await self._complete_control("resume", token, clone_dir)

    async def clone_stop_prepare(self, clone_dir: str) -> Dict[str, Any]:
        return await self._prepare_control("stop", clone_dir, ("running", "paused"))

    async def clone_stop_complete(self, token: str, clone_dir: str) -> Dict[str, Any]:
        return await self._complete_control("stop", token, clone_dir)

    # speed

    @staticmethod
    def _check_pace(pace: str) -> None:
        from flux_engine.clone.run import CloneUsageError, parse_pace

        try:
            parse_pace(pace)
        except CloneUsageError as error:
            raise ToolFailure(str(error)) from None

    async def clone_speed_prepare(self, clone_dir: str, pace: str) -> Dict[str, Any]:
        self._check_pace(pace)
        return await self._prepare_control(
            "speed", clone_dir, ("running", "paused"), {"pace": pace}
        )

    async def clone_speed_complete(self, token: str, clone_dir: str, pace: str) -> Dict[str, Any]:
        self._check_pace(pace)
        return await self._complete_control("speed", token, clone_dir, {"pace": pace})

    def handler(self, name: str) -> Callable[..., Any]:
        """The handler of tool *name*."""
        handler: Callable[..., Any] = getattr(self, name)
        return handler
