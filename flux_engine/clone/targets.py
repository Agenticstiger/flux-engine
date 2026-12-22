# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Where a clone's rows go besides its directory (ADR 0045 section 2).

The clone directory stays the record of reference. A target receives a tick only after the tick's
manifest is committed (the driver calls :meth:`RowTarget.tick` after the commit), one NDJSON line
per row, streams in the clone's stream order. A line names its stream, its tick and its columns, in
the stream's column order, written as ``clone try`` writes a row (ASCII-escaped, keys not sorted)::

    {"stream": "membership_change", "tick": 7, "row": {"event_id": 7001, "member_id": 140}}

``-`` is standard output. A file is opened owner-only and appended to, and after each tick it ends
with a progress line naming the tick and the head through it::

    {"progress":{"head":"sha256:...","tick":7}}

A file that holds rows must end in a progress line the clone's own leaves agree with before a
resume writes to it (:func:`open_target` with a clone directory): a line for a tick the clone has
not committed, or a head the leaves do not give, is refused. A clone that is ahead of its file (a
tick committed, the process gone before the file got it) is caught up from the committed ticks.
``kafka:HOST:PORT`` is the Kafka target (:mod:`flux_engine.clone._kafka_target`), one transaction a
tick with the clone's progress in it, and ``--to-opt KEY=VALUE`` gives its options. Anything else
with a scheme is refused: that target is not built yet.
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import IO, Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from flux_engine import safeio
from flux_engine.clone import leaf as leaf_mod
from flux_engine.clone import tree
from flux_engine.clone.run import CloneUsageError

__all__ = [
    "ATTESTATION_LIMIT",
    "STDOUT",
    "RowTarget",
    "TargetRefused",
    "open_target",
    "row_text",
    "stream_columns",
]

#: The most bytes of a run's seam attestation read to name a stream's columns. The state directory
#: a clone's source names is the clone owner's to choose, so the read is capped.
ATTESTATION_LIMIT = 16 * 1024 * 1024

#: The target that is standard output.
STDOUT = "-"

#: A target that is not a file: ``kafka:`` (the Kafka target) or ``scheme://``. Any other name,
#: a colon in it or not, is a file.
_SCHEME = re.compile(r"(?:(kafka):|([A-Za-z][A-Za-z0-9+.-]*)://)", re.ASCII)

#: The most bytes at the end of a file looked at for its progress line.
_TAIL_BYTES = 4096
#: The most bytes of a stream file a catch-up reads for one tick.
_MOST_TICK_BYTES = 1 << 30


class TargetRefused(CloneUsageError):
    """A target that cannot be used, or a file that does not match the clone it is given."""


def row_text(row: Any) -> str:
    """One row as JSON with every character past ASCII escaped, so no cell reaches a terminal
    as a control, bidi or other invisible character. ``clone try`` prints its rows the same way."""
    return json.dumps(row, ensure_ascii=True, separators=(", ", ": "), default=str)


def stream_columns(state_dir: Union[str, Path], run_id: str, stream: str) -> List[str]:
    """The columns of *stream* in the recorded run *run_id*, in order (its seam attestation)."""
    from flux_engine.clone._capped import read_capped
    from flux_engine.stages.layout import RunLayout

    path = RunLayout.for_state_dir(Path(state_dir), run_id).seam_attestation_path(stream)
    return list(json.loads(read_capped(path, ATTESTATION_LIMIT).decode("utf-8"))["columns"])


class RowTarget:
    """One place rows are relayed to: write each committed tick, then say so at the end."""

    def __init__(
        self,
        write: Callable[[bytes], None],
        close: Callable[[], None],
        columns_of: Optional[Callable[[str], Sequence[str]]] = None,
    ) -> None:
        self._write = write
        self._close = close
        #: The columns of a stream, in order; set before the first tick is relayed.
        self.columns_of = columns_of
        self._columns: Dict[str, Sequence[str]] = {}
        #: Whether the target ends each tick with a progress line (a file does).
        self.progress = False
        self._edge: Tuple[bytes, ...] = ()
        self._size = 0

    def begin(self, leaves: Sequence[bytes]) -> None:
        """Take the clone's leaves, genesis first, so a file's progress lines carry the right head."""
        if self.progress:
            self._edge, self._size = tree.edge_of(leaves), len(leaves)

    def tick(self, tick: int, streams: Mapping[str, bytes], leaf: bytes) -> None:
        """Write tick *tick*'s rows (every stream, in order) and, for a file, its progress line."""
        for name, content in streams.items():
            if content:
                self._write_rows(name, tick, content)
        if self.progress:
            self._edge, self._size = tree.edge_append(self._edge, self._size, leaf)
            head = "sha256:" + tree.edge_root(self._edge, self._size).hex()
            self._write(_progress_line(tick, head))

    def _write_rows(self, stream: str, tick: int, content: bytes) -> None:
        if self.columns_of is None:
            raise TargetRefused("the target was given no columns to name a row's values with")
        if stream not in self._columns:
            self._columns[stream] = self.columns_of(stream)
        names = self._columns[stream]
        for line in safeio.json_lines(content.decode("utf-8")):
            row = dict(zip(names, json.loads(line), strict=True))
            held = {"stream": stream, "tick": tick, "row": row}
            self._write(row_text(held).encode("ascii") + b"\n")

    def close(self) -> None:
        self._close()

    def __enter__(self) -> "RowTarget":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()


def _progress_line(tick: int, head: str) -> bytes:
    document = {"progress": {"head": head, "tick": tick}}
    return json.dumps(document, sort_keys=True, separators=(",", ":")).encode("ascii") + b"\n"


def _stdout_target(columns_of: Optional[Callable[[str], Sequence[str]]]) -> RowTarget:
    stream: IO[bytes] = sys.stdout.buffer

    def write(data: bytes) -> None:
        stream.write(data)
        stream.flush()

    return RowTarget(write, lambda: None, columns_of)


def _last_line(descriptor: int, size: int) -> bytes:
    """The last line of the file at *descriptor*, from at most the last :data:`_TAIL_BYTES` bytes."""
    start = max(0, size - _TAIL_BYTES)
    os.lseek(descriptor, start, os.SEEK_SET)
    tail = os.read(descriptor, size - start)
    lines = tail.rstrip(b"\n").split(b"\n")
    return lines[-1]


def _progress_of(line: bytes) -> Optional[Tuple[int, str]]:
    """The tick and head a progress line names, or ``None`` when *line* is not one."""
    try:
        document = json.loads(line.decode("ascii"))
        held = document["progress"]
        tick, head = held["tick"], held["head"]
    except (UnicodeDecodeError, ValueError, KeyError, TypeError):
        return None
    if (
        not isinstance(document, dict)
        or set(document) != {"progress"}
        or not isinstance(held, dict)
        or set(held) != {"head", "tick"}
        or isinstance(tick, bool)
        or not isinstance(tick, int)
        or tick < 0
        or not isinstance(head, str)
    ):
        return None
    return tick, head


def _open_file(path: Path) -> Tuple[int, int]:
    """The file's descriptor (appending, owner-only, no link followed) and its size.

    A new file is made with ``O_EXCL`` and ``O_NOFOLLOW`` at ``0600``, whatever the umask. A file
    that already exists must be a regular file with one name, owned by the user running the
    process, with no group or other permission: a target is where a clone's rows go, so it is
    never a file someone else can read or has a second name for.
    """
    base = os.O_RDWR | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, base | os.O_CREAT | os.O_EXCL, 0o600)
        created = True
    except FileExistsError:
        created = False
    except OSError as error:
        raise TargetRefused(
            f"the file target cannot be opened: {error.strerror or 'an error'}"
        ) from None
    if not created:
        try:
            descriptor = os.open(path, base)
        except OSError as error:
            raise TargetRefused(
                f"the file target cannot be opened: {error.strerror or 'an error'}"
            ) from None
    try:
        info = os.fstat(descriptor)
        if created and hasattr(os, "fchmod"):
            os.fchmod(descriptor, 0o600)
        elif not stat.S_ISREG(info.st_mode):
            raise TargetRefused("the file target is not a regular file")
        elif info.st_nlink != 1:
            raise TargetRefused("the file target has more than one name (a hard link)")
        elif hasattr(os, "geteuid") and info.st_uid != os.geteuid():
            raise TargetRefused("the file target is not owned by you")
        elif info.st_mode & 0o077:
            raise TargetRefused(
                "the file target grants a group or other permission; chmod it to 600 or give a "
                "new file"
            )
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor, info.st_size


def open_target(
    spec: str,
    *,
    clone_dir: Union[str, Path, None] = None,
    columns_of: Optional[Callable[[str], Sequence[str]]] = None,
    options: Optional[Mapping[str, str]] = None,
    bundle: Union[str, Path, None] = None,
    state_dir: Union[str, Path, None] = None,
) -> Any:
    """The target named by *spec*, ready to relay.

    *columns_of* gives a stream's columns in order; a caller whose run is not recorded yet (``up``)
    sets :attr:`RowTarget.columns_of` once it is, before the first tick.

    *clone_dir* is given for a clone that already has ticks (a resume): a file that holds rows is
    then checked against the clone's leaves, and caught up to the clone's committed tick. Without
    it a file target must be new or empty.

    *options* are the ``--to-opt`` pairs of a Kafka target, and no other target takes any. *bundle*
    and *state_dir* are a resume's own (``--bundle``, ``--state-dir``), which a Kafka target reads
    where the clone's source names them.
    """
    if spec == "":
        raise TargetRefused("--to is empty: give - for standard output or a file path")
    named = _SCHEME.match(spec)
    if named is not None and named.group(1) == "kafka":
        return _open_kafka(spec[len("kafka:") :], options or {}, clone_dir, bundle, state_dir)
    if options:
        raise TargetRefused("--to-opt is for a Kafka target: --to kafka:HOST:PORT")
    if spec == STDOUT:
        return _stdout_target(columns_of)
    if named is not None:
        scheme = named.group(1) or named.group(2)
        raise TargetRefused(
            f"--to {scheme}: is not built yet: give - for standard output, a file path or "
            "kafka:HOST:PORT"
        )
    descriptor, size = _open_file(Path(spec))
    try:
        last = _progress_of(_last_line(descriptor, size)) if size else None
        if size and last is None:
            raise TargetRefused(
                "the file holds rows and does not end in a progress line, so it is not the file "
                "of a clone: give a new or empty file"
            )
        if size and clone_dir is None:
            raise TargetRefused(
                "the file already holds rows: resume the clone with this file, or give a new file"
            )
    except BaseException:
        os.close(descriptor)
        raise
    stream = os.fdopen(descriptor, "ab", closefd=True)

    def write(data: bytes) -> None:
        stream.write(data)
        stream.flush()

    target = RowTarget(write, stream.close, columns_of)
    target.progress = True
    if clone_dir is not None:
        try:
            _attach(target, Path(clone_dir), last)
        except BaseException:
            stream.close()
            raise
    return target


def _open_kafka(
    target: str,
    options: Mapping[str, str],
    clone_dir: Union[str, Path, None],
    bundle: Union[str, Path, None] = None,
    state_dir: Union[str, Path, None] = None,
) -> Any:
    """The Kafka target, attached to the clone when it already has ticks (a resume)."""
    from flux_engine.clone._kafka_target import open_kafka_target

    opened = open_kafka_target(target, options)
    if clone_dir is not None:
        try:
            opened.attach(
                Path(clone_dir),
                bundle=None if bundle is None else Path(bundle),
                state_dir=None if state_dir is None else Path(state_dir),
            )
        except BaseException:
            opened.close()
            raise
    return opened


def _attach(target: RowTarget, clone_dir: Path, last: Optional[Tuple[int, str]]) -> None:
    """Check *last* against the clone's leaves, and relay the ticks the file does not have yet."""
    from flux_engine.clone.directory import CloneDirectory

    with CloneDirectory.open(clone_dir) as directory:
        leaves = directory.leaves()
        committed = directory.committed_tick()
        names = list(directory.manifest["streams"])
        have = 0 if last is None else last[0]
        if last is not None:
            tick, head = last
            if tick > committed or leaf_mod.head(leaves[: tick + 1]) != head:
                raise TargetRefused(
                    f"the file's progress line (tick {tick}) does not match the clone's leaves: "
                    "it is not the file this clone was relayed to"
                )
        target._edge = tree.edge_of(leaves[: have + 1])
        target._size = have + 1
        for tick in range(have + 1, committed + 1):
            streams = {}
            for name in names:
                held = directory.read_stream_tick(name, tick, limit=_MOST_TICK_BYTES)
                if held is None:
                    raise TargetRefused(f"tick {tick} is too large to relay again")
                streams[name] = held
            target.tick(tick, streams, leaves[tick])
