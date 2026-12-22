# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim clone try``: a clone's first ticks, in a temporary directory, then gone (ADR 0045).

:func:`try_clone` writes the demo world (or takes a bundle), runs its genesis, starts a clone of
that run for a few ticks at pace ``max``, reads each committed tick back and removes the
directory. Nothing is sent anywhere and nothing is left behind. :func:`watch_clone` does it again
whenever a file of the bundle changes, by polling the files' sizes and modification times with
the standard library alone.

The sample mode and its ``--watch`` follow the pattern of streaming mock-data tools that print a
few events and exit before anything is sent (ShadowTraffic's ``--stdout --sample``), and a named
built-in world follows load generators that start a multi-table world from one name
(Materialize's ``LOAD GENERATOR``); neither is a dependency.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, Union

from flux_engine import safeio
from flux_engine.clone.run import CloneError, CloneUsageError

__all__ = ["MOST_TICKS", "TriedTick", "TryReport", "try_clone", "watch_clone"]

#: The most ticks a try runs: it is a look, not a run. ``fluxsim clone start`` has no such bound.
MOST_TICKS = 1000
#: The most rows a try shows per stream and tick.
MOST_ROWS = 100
#: How often ``--watch`` looks at the bundle's files, in seconds.
WATCH_INTERVAL = 0.5
_DAY_MS = 86_400_000
#: The bytes a try reads of one stream's tick at most; its rows are only a sample.
_MOST_TICK_BYTES = 64 * 1024 * 1024
#: The most rows a try's genesis may plan: a try is a look, so a world bigger than this is run
#: with ``fluxsim run`` and ``fluxsim clone start`` instead.
MOST_GENESIS_ROWS = 1_000_000
_BUNDLE_SUFFIXES = (".flux.yml", ".flux.yaml", ".fluid.yml", ".fluid.yaml")


@dataclass(frozen=True)
class TriedTick:
    """One committed tick: its window, how many rows each stream holds and the first rows of each."""

    tick: int
    start: str
    end: str
    counts: Mapping[str, int]
    sample: Mapping[str, Tuple[Mapping[str, Any], ...]]

    def as_document(self) -> Dict[str, Any]:
        return {
            "tick": self.tick,
            "from": self.start,
            "to": self.end,
            "counts": dict(self.counts),
            "sample": {name: [dict(row) for row in rows] for name, rows in self.sample.items()},
        }


@dataclass(frozen=True)
class TryReport:
    """What a try ran: the world, its genesis run digest, the head and every tick.

    *world* is ``"demo"`` for the built-in demo world and ``"bundle"`` for a bundle, whose path is
    *bundle* (``None`` for the demo world). *columns* names each stream's columns in its order, which
    a JSON reader that sorts keys would otherwise lose from the sample rows. *scale* is the size the
    genesis was run at (``--scale``) as its plain text, and ``None`` when the try was given none.
    """

    world: str
    bundle: Optional[str]
    genesis: str
    head: str
    g: str
    streams: Tuple[str, ...]
    columns: Mapping[str, Tuple[str, ...]]
    ticks: Tuple[TriedTick, ...]
    scale: Optional[str] = None

    def as_document(self) -> Dict[str, Any]:
        document: Dict[str, Any] = {
            "world": self.world,
            "bundle": self.bundle,
            "genesis": self.genesis,
            "head": self.head,
            "g": self.g,
            "kind": "try",
            "streams": list(self.streams),
            "columns": {name: list(names) for name, names in self.columns.items()},
            "ticks": [tick.as_document() for tick in self.ticks],
        }
        if self.scale is not None:
            # Present only for a sized try, so the document of an unsized one is what it was.
            document["scale"] = self.scale
        return document


def _check_counts(ticks: int, rows: int) -> None:
    if isinstance(ticks, bool) or not isinstance(ticks, int) or not 1 <= ticks <= MOST_TICKS:
        raise CloneUsageError(f"--ticks is a whole number from 1 to {MOST_TICKS}, not {ticks!r}")
    if isinstance(rows, bool) or not isinstance(rows, int) or not 0 <= rows <= MOST_ROWS:
        raise CloneUsageError(f"--rows is a whole number from 0 to {MOST_ROWS}, not {rows!r}")


def _scale_of(scale: Any) -> Optional[str]:
    """*scale* as the plain text the plan records, ``FLX-3405`` for one that is no size, ``None`` for none."""
    if scale is None:
        return None
    from flux_engine.core.sizing import parse_scale, scale_text

    return scale_text(parse_scale(scale))


def _instant(ms: int) -> str:
    from datetime import datetime, timezone

    try:
        moment = datetime.fromtimestamp(ms // 1000, tz=timezone.utc)
    except (ValueError, OverflowError, OSError):
        raise CloneUsageError(
            "the ticks reach past the last instant a try can print, the end of year 9999; "
            "give fewer or shorter ticks"
        ) from None
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _genesis(
    bundle: Path,
    state: Path,
    profile: Union[str, Path, None] = None,
    scale: Optional[str] = None,
) -> str:
    """Plan and apply *bundle* into *state*; its run id, or its refusal raised.

    *profile* is the profile document the Simulation pins, when it pins one. *scale* sizes the
    genesis as ``fluxsim run --scale`` does: every emit's rows and every key's span move together.
    """
    from flux_engine.core.errors import FluxError, get
    from flux_engine.stages.pipeline import PlannedRowsAboveCeiling
    from flux_engine.stages.run import run

    try:
        result = run(
            bundle, state_dir=state, most_rows=MOST_GENESIS_ROWS, profile=profile, scale=scale
        )
    except PlannedRowsAboveCeiling as error:
        # A size of 1 is the world as it is: said as no size, with the advice for an unsized one.
        scaled = scale not in (None, "1")
        sized = f" at --scale {scale}" if scaled else ""
        advice = (
            "run it with fluxsim clone up, or give a smaller --scale"
            if scaled
            else "run it with fluxsim run and fluxsim clone start"
        )
        raise CloneError(
            f"the genesis plans {'at least ' if error.at_least else ''}{error.rows:,} rows{sized}, "
            f"above the {MOST_GENESIS_ROWS:,} a try "
            f"runs; {advice}"
        ) from None
    if not result.success:
        if result.error_code:
            code = get(result.error_code)
            text = result.stderr.strip()
            # The stage's message already reads "FLX-nnnn: title -- detail", perhaps more than once
            # when a refusal wraps another; keep only the detail, so the code is said once.
            said = f"{code.code}: {code.title} -- "
            while text.startswith(said):
                text = text[len(said) :]
            raise FluxError(code, text)
        raise CloneError(result.stderr.strip() or "the genesis run did not complete")
    return str(result.artifacts["apply"]["run_id"])


def _columns(state: Path, run_id: str, stream: str) -> List[str]:
    from flux_engine.clone.targets import stream_columns

    return stream_columns(state, run_id, stream)


def _read_tick(
    clone_dir: Path, directory: Any, tick: int, stream: str, keep: int
) -> Tuple[int, List[Any]]:
    """How many rows *stream* holds at committed *tick*, and the first *keep* of them parsed.

    The tick's bytes are checked against its segment manifest first.
    """
    from flux_engine.core.canonical import sha256_hex

    expected = directory.segment_manifest(tick)["streams"][stream]
    path = clone_dir / "segments" / "streams" / stream / f"{tick:012d}.ndjson"
    data = safeio.read_bytes_nofollow(path, _MOST_TICK_BYTES + 1)
    if len(data) > _MOST_TICK_BYTES:
        raise CloneError(
            f"tick {tick} of {stream} is larger than the {_MOST_TICK_BYTES // (1024 * 1024)} MiB "
            "a try reads; look at it with fluxsim clone start"
        )
    if "sha256:" + sha256_hex(data) != expected.digest:
        raise CloneError(f"tick {tick} of {stream} is not the bytes its manifest names")
    # One row per line feed and nowhere else: a value may hold U+2028 or U+2029 raw.
    lines = safeio.json_lines(data.decode("utf-8"))
    if len(lines) != expected.rows:
        raise CloneError(
            f"tick {tick} of {stream} holds {len(lines)} lines, not its manifest's rows"
        )
    return len(lines), [json.loads(line) for line in lines[:keep]]


def _ticks(
    clone_dir: Path, state: Path, run_id: str, rows: int, g_ms: int, tick_ms: int
) -> Tuple[Dict[str, Tuple[str, ...]], str, Tuple[TriedTick, ...]]:
    from flux_engine.clone.directory import CloneDirectory

    tried: List[TriedTick] = []
    with CloneDirectory.open(clone_dir) as directory:
        streams = tuple(directory.manifest["streams"])
        names = {stream: tuple(_columns(state, run_id, stream)) for stream in streams}
        for tick in range(1, directory.committed_tick() + 1):
            counts: Dict[str, int] = {}
            sample: Dict[str, Tuple[Mapping[str, Any], ...]] = {}
            for stream in streams:
                counts[stream], held = _read_tick(clone_dir, directory, tick, stream, rows)
                sample[stream] = tuple(dict(zip(names[stream], row, strict=True)) for row in held)
            tried.append(
                TriedTick(
                    tick=tick,
                    start=_instant(g_ms + (tick - 1) * tick_ms),
                    end=_instant(g_ms + tick * tick_ms),
                    counts=counts,
                    sample=sample,
                )
            )
        return names, directory.head(), tuple(tried)


def try_clone(
    bundle: Union[str, Path, None] = None,
    *,
    ticks: int = 10,
    rows: int = 3,
    tick_ms: int = _DAY_MS,
    profile: Union[str, Path, None] = None,
    scale: Any = None,
) -> TryReport:
    """Run *bundle*'s genesis and *ticks* ticks of a clone of it, in a directory removed after.

    With no *bundle*, the built-in demo world (:mod:`flux_engine.clone.demo`). *profile* is the
    profile document a bundle's Simulation pins, as ``fluxsim run --profile`` takes it. *rows* is how many
    rows of each stream and tick the report holds. *scale* sizes the genesis as ``fluxsim run
    --scale`` does, rows and key spans together, and is checked before anything is made; the try
    still refuses a genesis above :data:`MOST_GENESIS_ROWS`. The genesis run, the clone and every file of
    both live in one temporary directory, made owner-only by :mod:`tempfile`; it is removed when
    the try returns or raises, though not when the process is killed. ``SIGINT`` or ``SIGTERM``
    while the clone steps raises :class:`KeyboardInterrupt` once the tick in hand is committed,
    so a try is never reported with fewer ticks than asked for.
    """
    from flux_engine.clone.demo import save_demo
    from flux_engine.clone.run import start_clone

    _check_counts(ticks, rows)
    sized = _scale_of(scale)
    with tempfile.TemporaryDirectory(prefix="fluxsim-try-") as held:
        base = Path(held)
        if bundle is None:
            source, world, named = base / "bundle", "demo", None
            save_demo(source)
        else:
            source, world, named = Path(bundle), "bundle", str(bundle)
        state = base / "state"
        run_id = _genesis(source, state, profile, sized)
        clone_dir = base / "clone"
        report = start_clone(
            source,
            run_id=run_id,
            state_dir=state,
            clone_dir=clone_dir,
            tick_ms=tick_ms,
            ticks=ticks,
        )
        if report.stopped == "signal":
            raise KeyboardInterrupt
        columns, head, tried = _ticks(clone_dir, state, run_id, rows, report.g_ms, tick_ms)
        manifest = json.loads(safeio.read_text_nofollow(clone_dir / "clone.json"))
        return TryReport(
            world=world,
            bundle=named,
            genesis=str(manifest["genesis"]),
            head=head,
            g=_instant(report.g_ms),
            streams=tuple(columns),
            columns=columns,
            ticks=tried,
            scale=sized,
        )


def _bundle_files(bundle: Path) -> Tuple[Tuple[str, int, int], ...]:
    """The name, size and modification time of each specification file of *bundle*.

    The documents at the top of the bundle directory and its ``flux.lock``: the files that make
    a bundle. A link is compared as a link, not by what it points at.
    """
    seen: List[Tuple[str, int, int]] = []
    for entry in sorted(os.scandir(bundle), key=lambda e: e.name):
        if entry.name.endswith(_BUNDLE_SUFFIXES) or entry.name == "flux.lock":
            held = entry.stat(follow_symlinks=False)
            seen.append((entry.name, held.st_size, held.st_mtime_ns))
    return tuple(seen)


def watch_clone(
    bundle: Union[str, Path],
    *,
    ticks: int = 10,
    rows: int = 3,
    tick_ms: int = _DAY_MS,
    profile: Union[str, Path, None] = None,
    scale: Any = None,
    show: Callable[[TryReport], None],
    refused: Optional[Callable[[Exception], None]] = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Try *bundle*, then again each time one of its specification files changes, until interrupted.

    *show* gets each report; *refused* gets a refusal of a try (the bundle being edited may not
    plan), and watching goes on. Returns how many tries ran when ``KeyboardInterrupt`` ends it.
    """
    from flux_engine.core.errors import FluxError, get

    _check_counts(ticks, rows)
    _scale_of(scale)
    target = Path(bundle)
    if not target.is_dir():
        from flux_engine.seam.coverage import printable

        raise FluxError(get("FLX-3107"), printable(str(target)))
    runs = 0
    seen: Optional[Tuple[Tuple[str, int, int], ...]] = None
    try:
        while True:
            try:
                now = _bundle_files(target)
            except OSError:
                # The directory went away while it was watched: the try below names it.
                now = ()
            if now != seen:
                seen = now
                runs += 1
                try:
                    show(
                        try_clone(
                            target,
                            ticks=ticks,
                            rows=rows,
                            tick_ms=tick_ms,
                            profile=profile,
                            scale=scale,
                        )
                    )
                except (FluxError, CloneError, OSError, ValueError) as error:
                    if refused is None:
                        raise
                    refused(error)
            sleep(WATCH_INTERVAL)
    except KeyboardInterrupt:
        return runs
