# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What the terminal view shows and does, with no Textual in it (ADR 0045 section 5).

The view is a thin client. It finds clones with the finder every surface uses
(:func:`~flux_engine.clone.browse.find_clones`), reads one through the stage functions of
:mod:`flux_engine.clone.stages` (:func:`~flux_engine.clone.browse.read_clone`, which is
:func:`~flux_engine.clone.stages.reading_of` after a cheap check, and the cheap
:func:`~flux_engine.clone.stages.glance_at` after it) and steers it only through
:func:`~flux_engine.clone.stages.control_stage` with the surface ``tui``. It opens no clone
directory and makes no digest or badge: the head and the badge shown are the ones a reading holds.

Every name, path and value reaches the screen through :func:`~flux_engine.seam.coverage.printable`,
so a clone or a stream named with a control or a bidirectional character is shown escaped.
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from flux_engine.clone import browse, stages
from flux_engine.core.errors import FluxError
from flux_engine.seam.coverage import printable

__all__ = [
    "Action",
    "ClonesModel",
    "CommandError",
    "Entry",
    "READ_ERRORS",
    "READ_ONLY_REFUSAL",
    "detail_lines",
    "effective_read_only",
    "list_cells",
    "parse_command",
    "run_action",
    "shown",
]

#: A clone's full reading is taken again after this many seconds even when its glance shows nothing new.
FULL_READING_SECONDS = 5.0
#: How many refreshes pass between two looks at the root for clones that came or went.
RESCAN_EVERY = 30
#: How long an action waits for the clone's writer to acknowledge it.
ACTION_WAIT_SECONDS = 3.0

READ_ONLY_REFUSAL = "read-only: actions are refused"
HEADINGS = ("clone", "state", "tick", "ticks/s", "lag", "rows", "badge")
_VERBS = ("pause", "resume", "speed", "stop")
_USAGE = "commands: pause, resume, speed PACE, stop"
#: What a reading or a glance may refuse with: the clone is not (or no longer) one that opens.
_UNREADABLE = (FluxError, stages.CloneError, OSError, ValueError)
#: What a control request may raise besides a refusal it reports: shown, never a trace.
READ_ERRORS = _UNREADABLE


def shown(text: object) -> str:
    """*text* as it may be written to the terminal: escaped when it holds a control or bidi character."""
    return printable(str(text))


def _is_windows() -> bool:
    return sys.platform == "win32"


def effective_read_only(read_only: bool) -> Tuple[bool, str]:
    """Whether the view runs read-only, and the note that says why when it was not asked for.

    The control file's checks are POSIX ones, so on Windows actions are refused (ADR 0045 section 4).
    """
    if read_only:
        return True, ""
    if _is_windows():
        return True, "actions are not available on Windows: read-only"
    return False, ""


@dataclass(frozen=True)
class Entry:
    """One clone under the root: its last full reading and what the last glance said.

    The tick, state and the writer's report are the glance's; the view, the last request and the
    head the badge rests on are from :attr:`read_at`, the time of the full reading.
    """

    path: Path
    label: str
    reading: Any
    tick: int
    state: str
    pace: Optional[str]
    ticks_per_second: Optional[str]
    lag_ms: Optional[int]
    head: str
    read_at: float
    error: str = ""

    @property
    def view(self) -> Any:
        return self.reading.view


def _entry(path: Path, label: str, reading: Any, now: float) -> Entry:
    view = reading.view
    return Entry(
        path=path,
        label=label,
        reading=reading,
        tick=view.tick,
        state=view.state,
        pace=view.pace,
        ticks_per_second=view.ticks_per_second,
        lag_ms=view.lag_ms,
        head=view.head,
        read_at=now,
    )


class ClonesModel:
    """The clones under *root* and how they are kept current.

    The clones are the ones every surface lists (:func:`~flux_engine.clone.browse.find_clones`,
    the root itself included): ``.flux/clones/<name>`` and any other place a clone directory is,
    within the walk's bounds. A link is not crossed. The first sight of a clone is a full reading
    (:func:`~flux_engine.clone.browse.read_clone`, one bounded open); after it a glance each
    refresh, and a full reading again when the state changed, the head does not follow from the
    glance, the clone was unreadable, or :data:`FULL_READING_SECONDS` have passed. A tick that only
    moved is taken from the glance, so a running clone costs one full reading per period, not one
    per refresh.
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        self.entries: Dict[Path, Entry] = {}
        #: Why the last scan left something unread, if it did.
        self.reasons: Tuple[str, ...] = ()
        self._refreshes = 0

    # -- finding clones ------------------------------------------------------------------------

    def scan(self) -> None:
        """Look for clones again: new ones are read, ones that no longer open are dropped.

        A scan that a bound cut short did not see every directory, so a clone it knew and did not
        see is kept: it is dropped by a scan that looked everywhere.
        """
        found = browse.find_clones(self.root, include_root=True)
        self.reasons = found.reasons
        now = time.monotonic()
        kept: Dict[Path, Entry] = {}
        for relative in found.clones:
            here = relative == Path(".")
            path = self.root if here else self.root / relative
            label = "." if here else shown(relative.as_posix())
            held = self.entries.get(path)
            if held is not None and not held.error:
                kept[path] = held
                continue
            try:
                kept[path] = _entry(path, label, browse.read_clone(path), now)
            except _UNREADABLE:
                continue
        if found.truncated:
            for path, held in self.entries.items():
                kept.setdefault(path, held)
        self.entries = kept

    def ordered(self) -> List[Entry]:
        return sorted(self.entries.values(), key=lambda entry: entry.label)

    # -- keeping them current ------------------------------------------------------------------

    def refresh(self) -> bool:
        """One refresh: a glance at each clone, a full reading where it is due, a rescan now and then.

        True when this refresh looked for clones again.
        """
        self._refreshes += 1
        rescanned = self._refreshes % RESCAN_EVERY == 0
        if rescanned:
            self.scan()
        now = time.monotonic()
        for path, entry in list(self.entries.items()):
            self.entries[path] = self._refreshed(entry, now)
        return rescanned

    @staticmethod
    def _refreshed(entry: Entry, now: float) -> Entry:
        try:
            glance = stages.glance_at(entry.path, entry.tick, entry.head)
            stale = (
                bool(entry.error)
                or glance.state != entry.state
                or (glance.tick == entry.tick and glance.head != entry.head)
                or now - entry.read_at >= FULL_READING_SECONDS
            )
            if stale:
                return _entry(entry.path, entry.label, browse.read_clone(entry.path), now)
        except _UNREADABLE as error:
            return replace(entry, error=shown(error))
        return replace(
            entry,
            tick=glance.tick,
            state=glance.state,
            pace=glance.pace,
            ticks_per_second=glance.ticks_per_second,
            lag_ms=glance.lag_ms,
            head=glance.head,
            error="",
        )


# -- what is shown ------------------------------------------------------------------------------


def _rows_text(view: Any) -> str:
    return ", ".join(f"{shown(held.stream)} {held.rows}" for held in view.rows) or "none"


def _tps(entry: Entry) -> str:
    return "-" if entry.ticks_per_second is None else shown(entry.ticks_per_second)


def _lag(entry: Entry) -> str:
    return "-" if entry.lag_ms is None else f"{entry.lag_ms} ms"


def list_cells(entry: Entry) -> Tuple[str, ...]:
    """The cells of a clone's line in the list, in the order of :data:`HEADINGS`."""
    state = entry.state if not entry.error else f"{entry.state} (unreadable)"
    return (
        entry.label,
        shown(state),
        str(entry.tick),
        _tps(entry),
        _lag(entry),
        _rows_text(entry.view),
        shown(entry.view.badge.text),
    )


def _instant(ms: int) -> str:
    return stages.utc_text(ms)


def detail_lines(entry: Entry) -> List[str]:
    """A clone's detail, one line each: its view, its last request, its badge and receipt digest."""
    view, request = entry.view, entry.reading.request
    reach = view.reach
    reach_text = (
        "none (key room)"
        if reach is None
        else f"{shown(reach.until)} ms ({shown(reach.emit)}.{shown(reach.column)})"
    )
    live = (
        f"{shown(entry.pace)}, {_tps(entry)} ticks per second, lag {_lag(entry)}"
        if entry.pace is not None
        else "no process runs it"
    )
    asked = (
        "none"
        if request is None
        else f"number {request.sequence} from {shown(request.surface or 'no surface')}"
    )
    badge = view.badge
    lines = [
        f"clone {shown(view.clone_id)}",
        f"path {shown(entry.path)}",
        f"state {shown(entry.state)}: {live}",
        f"last request: {asked}",
        f"tick {entry.tick}, head {shown(entry.head)}",
        f"G {_instant(view.g_ms)}, tick {view.tick_ms} ms, reach {reach_text}",
        f"rows: {_rows_text(view)}",
        "checkpoints: " + (", ".join(str(tick) for tick in view.checkpoints) or "none"),
        f"badge: {shown(badge.text)}",
        f"  {shown(badge.reason)}",
    ]
    if badge.receipt_digest is not None:
        lines.append(f"receipt digest: {shown(badge.receipt_digest)}")
    if entry.reading.note is not None:
        lines.append(f"note: {shown(entry.reading.note)}")
    if entry.error:
        lines.append(f"unreadable now: {entry.error}")
    return lines


# -- what is done -------------------------------------------------------------------------------


class CommandError(ValueError):
    """A palette line that is not a command, with what to say about it."""


@dataclass(frozen=True)
class Action:
    """A control request the palette asks for: a verb, and the pace for ``speed``."""

    verb: str
    pace: Optional[str] = None


def parse_command(text: str) -> Action:
    """The :class:`Action` a palette line asks for; a line that is no command is a :class:`CommandError`."""
    words = text.split()
    if not words:
        raise CommandError(_USAGE)
    verb, rest = words[0].lower(), words[1:]
    if verb not in _VERBS:
        raise CommandError(f"unknown command {shown(words[0])}; {_USAGE}")
    if verb == "speed":
        if len(rest) != 1:
            raise CommandError("speed takes one pace: max, realtime, live or xN")
        return Action(verb, rest[0])
    if rest:
        raise CommandError(f"{verb} takes no argument")
    return Action(verb)


def run_action(action: Action, clone_dir: Path, *, read_only: bool) -> str:
    """Send *action* to the clone in *clone_dir* as the ``tui`` surface; the line to show about it.

    Read-only, and Windows, refuse it before anything is written.
    """
    if effective_read_only(read_only)[0]:
        return READ_ONLY_REFUSAL
    result = stages.control_stage(
        action.verb, clone_dir, pace=action.pace, surface="tui", wait=ACTION_WAIT_SECONDS
    )
    if result.success:
        control = result.artifacts["control"]
        text = f"{action.verb}: the clone is {shown(control.state_now)}"
        if control.pace_now is not None:
            text += f", pace {shown(control.pace_now)}"
        return f"{text} (request {control.sequence})"
    return f"{action.verb}: {shown(result.stderr or 'refused')}"
