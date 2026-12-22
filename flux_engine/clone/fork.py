# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``clone fork``: a new clone that holds the first K ticks of a parent and carries on from them.

A fork is a full copy, not a link: the new directory holds its own leaves, its own stream files, its
own checkpoint and the entries in force by the tick it takes (``entries.ndjson``), so nothing about it
depends on the parent, which can be stepped, forked again or removed. Where the filesystem has file clones (APFS, and btrfs or XFS with reflinks) a stream file is a
clone that shares the parent's blocks until either is written, so the copy takes the same time for a
clone of any size (:mod:`flux_engine.clone.cow`); elsewhere the bytes are copied. The files are the
same either way, byte for byte. It has the parent's ``g``, tick length, genesis, input digest, kernel, streams and source, a
fresh nonce (so a new ``cloneId``) and a ``fork`` member in ``clone.json`` that names the parent, the
tick, the head through it and the instant after which ``clone gc`` may collect it. The head of a fork
through K is the parent's head through K, since the head never reads the identity.

A fork is made only from a parent that verifies through K: the stored ticks are regenerated from the
bundle and checked (:func:`flux_engine.clone.verify.regenerate`), so a parent whose stored record
changed is refused and nothing is made. The regenerated world stands at tick K once that holds, and
the fork's checkpoint at K is written from it. A parent's own checkpoint binds the parent's clone id,
so none is copied. ``clone resume`` on the fork then continues from that checkpoint, with no tick to
regenerate, and reaches the leaves the parent has for the same ticks, because the recorded run and
the genesis are the same.

``ttl`` is an ISO 8601 duration (the shape of a tick, ``PT6H``, ``P7D``): the expiry stamped on the
fork is the clock's now plus ``ttl``, read once the parent has verified. The stamp only marks the fork as collectable. Nothing deletes
it but :mod:`flux_engine.clone.gc`, run on purpose.

A fork that fails part way removes what it made, as :meth:`CloneDirectory.create` does, and leaves an
empty directory it was given empty.

Borrowed from Neon's branch expiry: an expiry stamped when the branch is made, and collection a
separate, explicit step.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union

from flux_engine.clone import cow
from flux_engine.clone import entries as entries_mod
from flux_engine.clone import leaf as leaf_mod
from flux_engine.clone.directory import (
    CloneDirectory,
    CloneDirectoryError,
    _remove_made,
    check_start_directory,
    is_same_or_inside,
    new_manifest,
)
from flux_engine.clone.gc import remove_layout, remove_layout_at
from flux_engine.clone.run import CloneUsageError, WallClock, _Checkpoints, _genesis
from flux_engine.clone.ticks import NotAboveZero, TickError, parse_tick
from flux_engine.clone.verify import (
    Regenerated,
    StatisticalAlarm,
    VerifyReport,
    regenerate,
)
from flux_engine.core.clonecodes import FLX_3407
from flux_engine.core.errors import FluxError
from flux_engine.seam.coverage import printable

__all__ = ["ForkReport", "check_ttl", "fork_clone"]

#: The most bytes of one stream file a fork reads into memory to copy.
_STREAM_LIMIT = 1 << 30


@dataclass(frozen=True)
class ForkReport:
    """What a fork made: the parent and the new clone, the tick, its head, the expiry and where it is."""

    parent: str
    clone_id: str
    tick: int
    head: str
    #: The instant after which the fork may be collected, in milliseconds; ``None`` when it has none.
    expires_ms: Optional[int]
    clone_dir: str
    #: The statistical lines of the clone's verify that fail. They warn and refuse nothing: the rows are the bundle's.
    statistical_alarms: Tuple[StatisticalAlarm, ...] = ()

    def as_document(self) -> Dict[str, Any]:
        return {
            "parent": self.parent,
            "cloneId": self.clone_id,
            "tick": self.tick,
            "head": self.head,
            "expires": None if self.expires_ms is None else str(self.expires_ms),
            "expiresAt": None if self.expires_ms is None else _rfc3339(self.expires_ms),
            "cloneDir": self.clone_dir,
            "statisticalAlarms": [alarm.as_document() for alarm in self.statistical_alarms],
        }


def _rfc3339(ms: int) -> str:
    return datetime.fromtimestamp(ms // 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _expires_at(ttl: Optional[str], now_ms: int) -> Optional[int]:
    """The expiry for *ttl* from *now_ms*, or ``None`` for no ttl; a duration that does not parse is a usage error."""
    if ttl is None:
        return None
    try:
        length = parse_tick(ttl) if isinstance(ttl, str) else None
    except NotAboveZero:
        raise CloneUsageError(f"--ttl is a duration above zero: {ttl!r}") from None
    except TickError:
        length = None
    if length is None:
        raise CloneUsageError(
            "--ttl is a fixed ISO 8601 duration of days, hours, minutes or seconds "
            f"(P7D, PT6H); no month, year, week or fraction: {ttl!r}"
        )
    expires = now_ms + length
    try:
        _rfc3339(expires)
    except (ValueError, OverflowError, OSError):
        raise CloneUsageError(
            f"--ttl puts the expiry past the last date there is: {ttl!r}"
        ) from None
    return expires


def check_ttl(ttl: Optional[str]) -> None:
    """Refuse, as a usage error, a *ttl* that :func:`fork_clone` would refuse; return for one it takes."""
    _expires_at(ttl, WallClock().now_ms())


def _tick_to_fork_at(at: Optional[int], committed: int) -> int:
    if committed < 1:
        raise CloneUsageError("nothing to fork: the clone has committed no tick")
    if at is None:
        return committed
    if isinstance(at, bool) or not isinstance(at, int) or not 1 <= at <= committed:
        raise CloneUsageError(
            f"--at is a whole number from 1 to the committed tick, {committed}: {at!r}"
        )
    return at


def _failing_line(report: VerifyReport) -> str:
    """The first line of *report* that does not hold, by name and place; never a value of the data."""
    if report.record.failing is not None:
        tick, stream = report.record.failing
        return f"the record line fails at tick {tick}" + (
            "" if stream is None else f" in {printable(stream)}"
        )
    if report.order.failing is not None:
        tick, stream, row = report.order.failing
        where = "" if row is None else f", row {row}"
        return f"the order line fails at tick {tick} in {printable(stream)}{where}"
    if report.entries.get("status") == "fail":
        return "the entries line fails: the entries log does not hold"
    if report.privacy_receipt.get("status") == "fail":
        return "the privacy receipt line fails: the receipt is not the one the run names"
    for window in report.windows:
        for name, line in window.lines.items():
            if line.failing is not None:
                return f"{name} fails in window {window.window} in {printable(line.failing.stream)}"
            if line.status != "pass":
                return f"{name} fails in window {window.window}"
    return "a line of the report does not hold"


def _refuse_inside(target: Path, parent: Path) -> None:
    """Refuse a *target* that is the parent clone's directory, or lies under it, once both are resolved."""
    if is_same_or_inside(target, parent):
        raise CloneDirectoryError(
            f"{printable(str(target))} is the same as or inside the clone being forked; "
            "give a directory of its own"
        )


def fork_clone(
    clone_dir: Union[str, Path],
    *,
    clone_dir_new: Union[str, Path],
    at: Optional[int] = None,
    ttl: Optional[str] = None,
    bundle_dir: Union[str, Path, None] = None,
    state_dir: Union[str, Path, None] = None,
    clock: Optional[WallClock] = None,
) -> ForkReport:
    """Fork the clone at *clone_dir* at tick *at* (its committed tick by default) into *clone_dir_new*.

    *at* is from 1 to the parent's committed tick (a usage error otherwise). The parent is
    verified through *at* first, and a parent that does not hold is refused (``FLX-3407``, naming
    the line that fails) before anything is made. A parent whose rows hold and whose statistical lines
    do not is forked, and the report names the lines. *ttl* sets the fork's expiry that long from the
    clock's now. *bundle_dir* and *state_dir* name where the recorded run is when the parent's
    ``source.json`` does not say, or says it somewhere else; the fork records them.
    """
    wall = clock or WallClock()
    _expires_at(ttl, wall.now_ms())
    _refuse_inside(Path(clone_dir_new), Path(clone_dir))
    with CloneDirectory.open(clone_dir) as parent:
        tick = _tick_to_fork_at(at, parent.committed_tick())
        check_start_directory(clone_dir_new)
        # What each stream file is before the parent is verified: a clone is made only of a file
        # that is still this one when it is copied.
        checked = _identities(parent, tick) if cow.supported() else None
        regenerated = regenerate(
            clone_dir, through=tick, bundle_dir=bundle_dir, state_dir=state_dir
        )
        report = regenerated.report
        if not report.holds:
            raise FluxError(
                FLX_3407,
                f"the clone does not verify through tick {tick}, so it is not forked: "
                f"{_failing_line(report)}",
            )
        # The expiry counts from after the parent was verified, which can take a while.
        expires = _expires_at(ttl, wall.now_ms())
        head = leaf_mod.head(parent.leaves()[: tick + 1])
        if head != report.head:
            raise CloneDirectoryError("the clone changed while it was being forked")
        source = dict(regenerated.source)
        if bundle_dir is not None:
            source["bundle"] = str(Path(bundle_dir).resolve())
        if state_dir is not None:
            source["stateDir"] = str(Path(state_dir).resolve())
        old = parent.manifest
        manifest = new_manifest(
            clone=old["preimage"]["clone"],
            plan_digest=old["preimage"]["planDigest"],
            g_ms=int(old["g"]),
            tick_ms=int(old["tickMs"]),
            input_digest=old["inputDigest"],
            genesis=old["genesis"],
            kernel=old["kernel"],
            streams=old["streams"],
            fork={
                "parent": parent.clone_id,
                "tick": str(tick),
                "head": head,
                "expires": None if expires is None else str(expires),
            },
        )
        target = Path(clone_dir_new)
        child = CloneDirectory.create(target, manifest, source)
        try:
            with child:
                try:
                    _copy_entries(regenerated, target, tick)
                    _copy_ticks(parent, child, tick, checked)
                    if child.head() != head:
                        raise CloneDirectoryError(
                            "the fork's head is not the parent's through the tick"
                        )
                    _write_checkpoints(regenerated, source, manifest, child, wall, tick)
                except BaseException:
                    # Removed while the lock is still held, as a failed create does, through
                    # the descriptor the lock is on: the path may name another directory by now.
                    held = child.lock_descriptor()
                    if held is not None:
                        remove_layout_at(held)
                    else:  # pragma: no cover - Windows has no descriptor to walk
                        remove_layout(target)
                    raise
        except BaseException:
            _remove_made(list(reversed(child.made_folders)))
            raise
        return ForkReport(
            parent=parent.clone_id,
            clone_id=manifest["cloneId"],
            tick=tick,
            head=head,
            expires_ms=expires,
            clone_dir=str(clone_dir_new),
            statistical_alarms=report.statistical_alarms,
        )


def _write_checkpoints(
    regenerated: Regenerated,
    source: Dict[str, Any],
    manifest: Dict[str, Any],
    child: CloneDirectory,
    wall: WallClock,
    tick: int,
) -> None:
    """The fork's genesis checkpoint (a receipt starts from one) and its checkpoint at *tick*.

    The regenerated world stands at *tick*, so the genesis body comes from a world made again from
    the bundle, as a start makes it. Both bind the fork's own clone id.
    """
    genesis = _genesis(
        regenerated.bundle,
        run_id=str(source["runId"]),
        state_dir=regenerated.state_dir,
        simulation_id=source.get("simulationId"),
        zone=source.get("zone"),
        tick_ms=int(manifest["tickMs"]),
    )
    checkpoints = _Checkpoints(genesis, child, wall, [])
    checkpoints.write(0)
    checkpoints.world = regenerated.world
    checkpoints.write(tick)


def _copy_entries(regenerated: Regenerated, target: Path, tick: int) -> None:
    """The entries in force by *tick* into the fork's own log: the ones its first *tick* leaves bind.

    An entry of the parent that takes effect after *tick* is not the fork's, so the fork diverges
    from its parent by the entries it is given next, which go on from the last ``seq`` it holds.
    """
    book = regenerated.world.book
    assert book is not None
    kept = [entry.line() for entry in book.through(tick)]
    if kept:
        entries_mod.write_lines(entries_mod.log_path(target), kept)


def _identities(parent: CloneDirectory, tick: int) -> Dict[Tuple[str, int], cow.Identity]:
    """The identity of each stream file of ticks 1 to *tick* of *parent*, to check a clone against."""
    names = list(parent.manifest["streams"])
    return {
        (name, k): parent.stream_identity(name, k) for k in range(1, tick + 1) for name in names
    }


def _copy_ticks(
    parent: CloneDirectory,
    child: CloneDirectory,
    tick: int,
    checked: Optional[Dict[Tuple[str, int], cow.Identity]] = None,
) -> None:
    """Ticks 1 to *tick* of *parent* into *child*: the stream bytes and the leaf, each leaf the same.

    Where the system has file clones (:mod:`flux_engine.clone.cow`) the stream files are cloned, not
    read and written, so the time does not grow with the bytes of the clone; elsewhere each tick is
    read, checked against its leaf and written. Either way nothing is flushed through the drive's cache
    tick by tick, and the fork ends with one flush of the whole.
    """
    names = list(parent.manifest["streams"])
    leaves = parent.leaves()
    for k in range(1, tick + 1):
        if cow.supported():
            child.adopt_tick(parent, k, leaves[k], checked=checked)
        else:
            streams: Dict[str, bytes] = {}
            for name in names:
                data = parent.read_stream_tick(name, k, limit=_STREAM_LIMIT)
                if data is None:
                    raise CloneDirectoryError(
                        f"a stream file of tick {k} is above {_STREAM_LIMIT} bytes and is not copied"
                    )
                streams[name] = data
            child.write_tick(k, streams, leaves[k], durable=False)
        if child.leaves()[k] != leaves[k]:
            raise CloneDirectoryError(f"the fork's leaf {k} is not the parent's")
    child.flush_to_drive()
