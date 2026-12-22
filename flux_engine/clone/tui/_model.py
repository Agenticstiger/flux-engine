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

import os
import re
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from flux_engine import safeio
from flux_engine.clone import browse, stages
from flux_engine.core.errors import FluxError
from flux_engine.seam.coverage import printable

__all__ = [
    "Action",
    "CHANGES_THE_LIST",
    "ClonesModel",
    "CommandError",
    "Entry",
    "READ_ERRORS",
    "PALETTE_HINT",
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
_CONTROLS = ("pause", "resume", "speed", "stop")
_VERBS = _CONTROLS + ("fork", "export", "collect")
#: What the command line takes, as its placeholder and the keys line show it.
PALETTE_HINT = (
    "pause, resume, speed PACE, stop, fork NAME [AT] [TTL], export DIR [THROUGH], collect [dry-run]"
)
_USAGE = "commands: " + PALETTE_HINT
#: The verbs whose outcome adds or removes a clone, so the root is looked at again after them.
CHANGES_THE_LIST = ("fork", "collect")
#: Where a fork named by a bare name goes, under the root: where ``clone up`` puts a clone.
FORK_FOLDER = Path(".flux") / "clones"
#: A tick as the command line takes it: digits only.
_TICK = re.compile(r"[0-9]{1,9}\Z")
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
    """What the palette asks for: a verb, and what it takes.

    *pace* is the pace of ``speed``. *place* is where a ``fork`` or an ``export`` writes, as typed;
    *tick* is the tick a fork is made at or an export runs through, and *ttl* a fork's time to live;
    *dry_run* makes a ``collect`` list what it would remove and remove nothing.
    """

    verb: str
    pace: Optional[str] = None
    place: Optional[str] = None
    tick: Optional[int] = None
    ttl: Optional[str] = None
    dry_run: bool = False


def _fork_command(rest: List[str]) -> Action:
    """``fork NAME [AT] [TTL]``: the tick and the ttl in either order, each at most once."""
    usage = "fork takes the new clone's name or path, then a tick and a ttl if you want them"
    if not rest:
        raise CommandError(f"{usage}: fork NAME [AT] [TTL]")
    tick: Optional[int] = None
    ttl: Optional[str] = None
    for word in rest[1:]:
        if _TICK.match(word) and tick is None:
            tick = int(word)
        elif word[:1] in ("P", "p") and ttl is None:
            ttl = word.upper()
        else:
            raise CommandError(f"fork: {shown(word)} is neither a tick nor a ttl such as P7D")
    return Action("fork", place=rest[0], tick=tick, ttl=ttl)


def _export_command(rest: List[str]) -> Action:
    """``export DIR [THROUGH]``."""
    if not 1 <= len(rest) <= 2 or (len(rest) == 2 and not _TICK.match(rest[1])):
        raise CommandError(
            "export takes the folder to write the run under, then a tick if you want one: "
            "export DIR [THROUGH]"
        )
    return Action("export", place=rest[0], tick=int(rest[1]) if len(rest) == 2 else None)


def _collect_command(rest: List[str]) -> Action:
    """``collect`` or ``collect dry-run``."""
    if rest == []:
        return Action("collect")
    if [word.lower() for word in rest] == ["dry-run"]:
        return Action("collect", dry_run=True)
    raise CommandError("collect takes nothing, or dry-run")


def parse_command(text: str) -> Action:
    """The :class:`Action` a palette line asks for; a line that is no command is a :class:`CommandError`."""
    words = text.split()
    if not words:
        raise CommandError(_USAGE)
    verb, rest = words[0].lower(), words[1:]
    if verb not in _VERBS:
        raise CommandError(f"unknown command {shown(words[0])}; {_USAGE}")
    if verb == "fork":
        return _fork_command(rest)
    if verb == "export":
        return _export_command(rest)
    if verb == "collect":
        return _collect_command(rest)
    if verb == "speed":
        if len(rest) != 1:
            raise CommandError("speed takes one pace: max, realtime, live or xN")
        return Action(verb, rest[0])
    if rest:
        raise CommandError(f"{verb} takes no argument")
    return Action(verb)


def _place(root: Path, text: str, *, fork: bool) -> Path:
    """Where a fork or an export writes: *text* under *root*, a bare fork name where ``clone up`` puts a clone.

    Refused: a path with a drive or a root (absolute, or rooted on Windows), a path with ``..`` in
    it, a place whose part that exists is a link or not a folder, ``.flux/clones`` included for a
    bare fork name (a link could lead out of the root, so it is refused as the MCP tools refuse it),
    and a clone or a place inside one, which would leave in a clone's directory an entry its own
    audit refuses.
    """
    relative = Path(text)
    if relative.anchor or ".." in relative.parts:
        raise CommandError(f"{shown(text)}: give a path under the root, with no .. in it")
    if fork and len(relative.parts) == 1:
        relative = FORK_FOLDER / relative
    place = root / relative
    current = root
    for part in relative.parts:
        current = current / part
        if not os.path.lexists(current):
            break
        try:
            safeio.require_real_directory(current)
        except FluxError:
            raise CommandError(
                f"{shown(relative.as_posix())} crosses a link or a file: "
                "give a place under the root through folders"
            ) from None
    for where in (place, *place.parents):
        if (where / "clone.json").exists():
            raise CommandError(
                f"{shown(text)} is a clone or lies inside one: give a place beside it"
            )
        if where == root:
            break
    return place


def _from_root(root: Path, text: object) -> str:
    """*text*, a path, shown from *root* when it lies under it."""
    try:
        return shown(Path(str(text)).relative_to(root).as_posix())
    except ValueError:
        return shown(text)


def _forked(document: Mapping[str, Any], root: Path) -> str:
    expiry = (
        "no expiry"
        if document["expiresAt"] is None
        else f"expires {shown(document['expiresAt'])}, then collect removes it"
    )
    return (
        f"fork: made {_from_root(root, document['cloneDir'])} at tick {document['tick']}, "
        f"{expiry}"
    )


def _exported(document: Mapping[str, Any], root: Path, to: Path) -> str:
    return (
        f"export: run {shown(document['runId'])} written to {_from_root(root, document['runDir'])}; "
        f"next: fluxsim verify BUNDLE --run-id {shown(document['runId'])} "
        f"--state-dir {_from_root(root, to)}"
    )


def _collected(document: Mapping[str, Any]) -> str:
    removed = "would remove" if document["dryRun"] else "removed"
    text = (
        f"collect: {removed} {len(document['removed'])}, kept {len(document['kept'])}, "
        f"not expired {len(document['notExpired'])}"
    )
    reasons = [shown(entry["reason"]) for entry in document["kept"] if entry.get("reason")]
    if reasons:
        text += "; kept: " + "; ".join(reasons)
    if document["dryRun"]:
        text += "; dry run: nothing was removed"
    return text


def _make(action: Action, clone_dir: Path, root: Path) -> str:
    """Run a fork, an export or a collect on the clone in *clone_dir*; the line to show about it."""
    if action.verb == "collect":
        result = stages.gc_stage([clone_dir], dry_run=action.dry_run)
        if result.success:
            return _collected(result.artifacts)
    else:
        place = _place(root, str(action.place), fork=action.verb == "fork")
        if action.verb == "fork":
            result = stages.fork_stage(
                clone_dir, clone_dir_new=place, at=action.tick, ttl=action.ttl
            )
            if result.success:
                return _forked(result.artifacts, root)
        else:
            result = stages.export_stage(clone_dir, to=place, through=action.tick)
            if result.success:
                return _exported(result.artifacts, root, place)
    return f"{action.verb}: {shown(result.stderr or 'refused')}"


def run_action(
    action: Action, clone_dir: Path, *, read_only: bool, root: Optional[Path] = None
) -> str:
    """Run *action* on the clone in *clone_dir* as the ``tui`` surface; the line to show about it.

    A control request goes through the control file. A fork, an export and a collect run their
    stage: a fork or an export writes under *root* (the clone's own folder when it is not given),
    and a collect removes the clone only when it is a fork whose expiry has passed. Read-only, and
    Windows, refuse every action before anything is written.
    """
    if effective_read_only(read_only)[0]:
        return READ_ONLY_REFUSAL
    if action.verb not in _CONTROLS:
        try:
            return _make(action, clone_dir, clone_dir.parent if root is None else root)
        except CommandError as error:
            return f"{action.verb}: {error}"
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
