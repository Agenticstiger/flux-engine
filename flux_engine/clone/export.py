# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim clone export``: a clone as of a tick, written as a run directory (ADR 0043).

The export is a static snapshot of the clone as of tick ``N``, the way Delta Lake time travel reads a
table as of a version: nothing in it moves when the clone goes on. It is a committed run directory,
``DIR/runs/<run id>/``, that ``fluxsim verify`` takes as it takes any run.

**What is written.** The clone is verified first (:func:`~flux_engine.clone.verify.regenerate`), and
one that does not hold is refused, naming the line that fails. The recorded run's files are then
copied as they are, except these:

* each events emit is the recorded run's emit followed by the stored ticks ``1..N``, which are
  already framed (their rows continue at the recorded count plus those placed). Where several events
  emits read one history, each with a lag of its own, the export holds the state every one of them
  knows: an event about a change another has not recorded yet is left out, and the report counts it;
* each continued history's emit is its versions table as of tick ``N``, built from the rows the
  generator makes for the recorded history: each step the clone took is replayed on them (the closes
  and opens ``version_deltas`` gives), the entities stay contiguous, and an entity's new versions
  follow its recorded ones. A version the clone added takes the surrogate key of its place among the
  rows the history gains, and so every other unique key of the history (:func:`inserted_keys`). Before anything is written two checks are made: the
  unchanged rows render to the recorded history emit byte for byte, and the table rendered decodes to
  the versions table the verification checked the clone's windows against, which numbers no added
  version;
* the seam attestation of each changed emit (``synthetic.rows`` and ``synthetic.outputDigest``);
* ``plan.json``, which gains a top-level ``clone`` member (``cloneId``, ``through``, ``head``, the
  leaf format and ``genesis``, the run digest of the recorded run the clone continues), so its
  ``planDigest`` and the run id derived from it are the export's own;
* ``run-digest.json`` (the plan digest and the changed emits' components), ``lineage.ndjson`` (the
  new plan and run digests and the run id they give) and ``receipt.json``, which is written last and
  has no declared golden baseline: the golden baseline a bundle declares is not this run's.

What ``ship`` wrote into the recorded run (the scorecard, the evidence note, the sink and forecast
records, the calibration provenance) and any ``fidelity-record-*.json`` are not copied: a record of a
committed slice of the recorded run is not one of the export. The report names what was left out;
``ship`` the export again for its own evidence.

**Safety.** The run is staged in a hidden directory inside the target, ``DIR/.export-<hex>``, and
renamed into ``DIR/runs/<run id>`` in one step, so a failure leaves nothing. Only the target run
directory must not exist. The folders the export makes are made for the owner alone, whatever the
umask, and one that is there by the time it is made is held to the rule below. The target and its
``runs`` folder must be ones no other user can change the entries of (the rule ``clone gc`` holds a
folder to); a target that is, or lies under, the clone directory or the recorded run is refused; and
no link is followed, in the clone, the recorded run or the target. The recorded run's plan, run
digest and receipt are read once and must be the ones the verification was made against. The staged
run is owner-only. The whole of each changed emit is held in memory while it is built.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Collection, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple, Union

from flux_engine.clone import leaf as leaf_mod
from flux_engine.clone.continuation import END_CLOSE, Step, advance
from flux_engine.clone.deltas import CLOSE, INSERT, version_deltas
from flux_engine.clone.directory import (
    CloneDirectory,
    _missing_ancestors,
    is_same_or_inside,
    make_private_folder,
)
from flux_engine.clone.events import record_order
from flux_engine.clone.gc import safe_folder
from flux_engine.clone.keys import continued_key
from flux_engine.clone.leaf import LEAF_FORMAT, LeafError, StreamTick
from flux_engine.clone.plan_lines import check_version_keys
from flux_engine.clone.run import CloneError, _Stream
from flux_engine.clone.verify import (
    _DEFAULT_STATE,
    Regenerated,
    StatisticalAlarm,
    VerifyReport,
    _columns_of,
    _Pair,
    _recorded_emit,
    regenerate,
)
from flux_engine.concordance.rule_shares import stored_rows
from flux_engine.core.clonecodes import FLX_3407
from flux_engine.core.digest import DigestRef, build_plan_digest, digest_of_document
from flux_engine.core.errors import FluxError
from flux_engine.generator.history import open_end_unit
from flux_engine.generator.rows import generate_row_slice, written_rows
from flux_engine.generator.versionview import unit_value
from flux_engine.lineage.emitter import build_run_id
from flux_engine.safeio import (
    json_lines,
    read_bytes_nofollow,
    refuse_links_within,
    require_real_directory,
    write_bytes_atomic,
    write_text_atomic,
)
from flux_engine.seam.coverage import printable
from flux_engine.seam.emit import block_lines, frame_block, output_digest
from flux_engine.stages.errors import FLX_2102, FLX_2109, FLX_2110
from flux_engine.stages.layout import (
    COMPONENT_LEDGER,
    RUN_FILE_REMEDY,
    RunLayout,
    read_json_object,
    run_id_for,
)
from flux_engine.stages.run_binding import _FIXED_FILES

__all__ = [
    "CloneExportError",
    "EventsLeftOut",
    "ExportReport",
    "export_clone",
    "genesis_rows",
    "inserted_keys",
    "render_history",
]

#: Files ``ship``, ``verify`` (``scorecard.json``), ``run --sink`` and ``calibrate --write`` put in a
#: run directory: never copied.
_SHIP_OUTPUTS = frozenset(
    {
        "sink-receipts.json",
        "scorecard.json",
        "forecast-accuracy.json",
        "EVIDENCE.md",
        "calibration-provenance.json",
    }
)

#: Files an export writes itself, rather than copies.
_WRITTEN = frozenset({"plan.json", "run-digest.json", "receipt.json", "lineage.ndjson"})

#: Per-emit files copied, by the name's shape; a changed emit's attestation is written, not copied.
_COPIED_PER_EMIT = re.compile(r"(?:seam-attestation|fidelity-input)-(?P<id>.+)\.json")
_ATTESTATION = re.compile(r"seam-attestation-(?P<id>.+)\.json")
_STREAM = re.compile(r"(?P<id>.+)\.ndjson")
#: The keys of the versions a clone added: by column, then by entity and version.
_Keys = Mapping[str, Mapping[Tuple[int, int], Any]]
#: A share of an emit's stream (``apply --shard I/N``): not part of an export.
_SHARD = re.compile(r"\.shard-[0-9]{1,9}-of-[0-9]{1,9}$")


class CloneExportError(CloneError):
    """A clone that cannot be exported: it does not hold, or the target is taken."""


def _changed() -> CloneExportError:
    return CloneExportError("the clone changed while it was exported")


@dataclass(frozen=True)
class EventsLeftOut:
    """The events of one stream that are about changes another stream of the same history has not recorded yet."""

    stream: str
    #: How many of the events the clone wrote are left out, and how many it wrote.
    events: int
    written: int
    #: The streams that have not recorded all of those changes.
    waits_on: Tuple[str, ...]

    def reason(self) -> str:
        names = ", ".join(printable(name) for name in self.waits_on)
        if len(self.waits_on) == 1:
            why = f"{names} reads the same history and has not recorded those changes yet"
        else:
            why = f"{names} read the same history and each change is still to be recorded by one or more of them"
        return f"{why}; the clone keeps the events, and an export of a later tick has them once those are recorded"

    def text(self) -> str:
        """The line of a report: the stream, how many of its events are left out, and why."""
        return (
            f"events left out of {printable(self.stream)}: {self.events} of the {self.written} the "
            f"clone wrote, because {self.reason()}"
        )

    def as_document(self) -> Dict[str, Any]:
        return {
            "stream": self.stream,
            "events": self.events,
            "written": self.written,
            "waitsOn": list(self.waits_on),
            "reason": self.reason(),
        }


@dataclass(frozen=True)
class ExportReport:
    """What :func:`export_clone` wrote: the run, its digests, the rows of each changed emit and what was left out."""

    clone_id: str
    through: int
    head: str
    run_id: str
    plan_digest: str
    run_digest: str
    #: The directory written, ``DIR/runs/<run id>``.
    run_dir: str
    #: The rows of each emit the export changed, by expose id.
    rows: Mapping[str, int]
    #: The names, relative to the recorded run, of what was not copied.
    left_out: Tuple[str, ...]
    #: The events the clone wrote and the export does not hold, by stream (:class:`EventsLeftOut`).
    events_left_out: Tuple[EventsLeftOut, ...] = ()
    #: The statistical lines of the clone's verify that fail. They warn and refuse nothing: the rows are the bundle's.
    statistical_alarms: Tuple[StatisticalAlarm, ...] = ()

    def as_document(self) -> Dict[str, Any]:
        return {
            "cloneId": self.clone_id,
            "through": self.through,
            "head": self.head,
            "runId": self.run_id,
            "planDigest": self.plan_digest,
            "runDigest": self.run_digest,
            "runDir": self.run_dir,
            "rows": dict(self.rows),
            "leftOut": list(self.left_out),
            "eventsLeftOut": [held.as_document() for held in self.events_left_out],
            "statisticalAlarms": [alarm.as_document() for alarm in self.statistical_alarms],
        }


# -- why a clone does not export -------------------------------------------------------------------


def _why(report: VerifyReport) -> str:
    """The first line of *report* that does not hold, as a sentence that names no value of the data."""
    if report.record.failing is not None:
        tick, stream = report.record.failing
        what = f"the stream {printable(stream)}" if stream is not None else "its leaf"
        found = f"the record fails at tick {tick}: {what} is not the one the bundle gives"
    elif report.order.failing is not None:
        tick, stream, _ = report.order.failing
        found = f"the order fails at tick {tick}: the stored rows of {printable(stream)} are not in record order"
    elif report.entries.get("status") == "fail":
        found = "the entries log does not hold"
    elif report.privacy_receipt.get("status") == "fail":
        found = "the privacy receipt does not hold"
    else:
        found = "a window does not hold"
        for window in report.windows:
            failed = [(name, line) for name, line in window.lines.items() if line.status != "pass"]
            if failed:
                name, line = failed[0]
                where = "" if line.failing is None else f" in {printable(line.failing.stream)}"
                found = f"window {window.window} fails the line {printable(name)}{where}"
                break
    return f"the clone does not verify, so it is not exported: {found}; `fluxsim clone verify` has the report"


# -- the state every stream knows ------------------------------------------------------------------


@dataclass(frozen=True)
class _SharedHistory:
    """A continued history as every stream that reads it knows it by the clone's last tick.

    A stream takes a change in when its own event of it is recorded, and each events emit draws its
    own lag, so of two streams one can be ahead on an entity. Both take the same steps in the same
    order, so what they share is the shorter list. ``steps`` holds it by entity ordinal and ``chains``
    the versions it gives by natural key. ``pairs`` are the history's streams; with one, it is that stream's.
    """

    pairs: Tuple[_Pair, ...]
    steps: Mapping[int, Sequence[Step]]
    chains: Mapping[Any, Sequence[Mapping[str, Any]]]

    @property
    def pair(self) -> _Pair:
        return self.pairs[0]


def _shared_history(pairs: Sequence[_Pair]) -> _SharedHistory:
    """What the streams *pairs* of one history share, or a refusal when they are not of one chain."""
    first = pairs[0]
    if len(pairs) == 1:
        return _SharedHistory((first,), first.applied or {}, first.chains)
    steps: Dict[int, Sequence[Step]] = {}
    chains: Dict[Any, Sequence[Mapping[str, Any]]] = {}
    for entity, natural in enumerate(first.keys):
        taken = [(pair.applied or {}).get(entity, []) for pair in pairs]
        behind = min(range(len(pairs)), key=lambda place: len(taken[place]))
        known, chain = taken[behind], pairs[behind].chains[natural]
        for pair, own in zip(pairs, taken, strict=True):
            if own[: len(known)] != known or (own == known and pair.chains[natural] != chain):
                raise CloneExportError(
                    f"the streams of the history {printable(first.history_id)} do not agree on "
                    "its versions, so the history is not exported"
                )
        steps[entity], chains[natural] = known, chain
    return _SharedHistory(tuple(pairs), steps, chains)


def _shared_histories(held: Regenerated) -> Dict[str, _SharedHistory]:
    """Each continued history as its streams share it, by expose id."""
    streams: Dict[str, List[_Pair]] = {}
    for pair in held.pairs:
        stream = pair.stream
        check_version_keys(stream.cont.entry, stream.history_outcome, stream.entry, stream.names)
        streams.setdefault(pair.history_id, []).append(pair)
    return {history_id: _shared_history(pairs) for history_id, pairs in streams.items()}


def _past_shared(shared: _SharedHistory, pair: _Pair) -> Tuple[FrozenSet[int], EventsLeftOut]:
    """The places, among the rows the clone wrote to *pair*'s stream, of the events past what is shared.

    A stream's rows go by :func:`~flux_engine.clone.events.record_order` across its ticks, and a pair
    holds the event of each step, so an event's place in that order is its row's.
    """
    written = sorted(
        (record_order(event), entity, place)
        for entity, events in pair.written.items()
        for place, event in enumerate(events)
        if event is not None
    )
    past = {
        row: (entity, place)
        for row, (_, entity, place) in enumerate(written)
        if place >= len(shared.steps.get(entity, ()))
    }
    waits_on = tuple(
        other.events_id
        for other in shared.pairs
        if any(
            len((other.applied or {}).get(entity, ())) <= place for entity, place in past.values()
        )
    )
    return frozenset(past), EventsLeftOut(pair.events_id, len(past), len(written), waits_on)


# -- the history's rows ----------------------------------------------------------------------------


def genesis_rows(stream: _Stream) -> List[List[Any]]:
    """The recorded history's rows as the generator makes them, one list a row."""
    plan = stream.history_plan
    return [list(row) for row in generate_row_slice(plan, 0, plan.rows, root=stream.root)]


def render_history(stream: _Stream, rows: Sequence[Sequence[Any]]) -> bytes:
    """*rows* of the history as its emit holds them: the hidden columns left off, each row framed."""
    plan = stream.history_plan
    written = written_rows(plan, tuple(tuple(row) for row in rows))
    block, _ = frame_block(written, stream.history_outcome.expose)
    return block


def _not_laid_out(history_id: str) -> CloneExportError:
    return CloneExportError(
        f"the history {printable(history_id)} is not laid out as its generator lays it, so its "
        "versions cannot be built"
    )


def _check_laid_out(pair: _Pair, rows: int) -> None:
    """Refuse a history whose chains are not laid out one after the other over its *rows* genesis rows."""
    offsets, counts = pair.stream.chain.versions.offsets, pair.stream.chain.versions.counts
    expected = 0
    for index in range(len(offsets)):
        if int(offsets[index]) != expected:
            raise _not_laid_out(pair.history_id)
        expected += int(counts[index])
    if expected != rows:
        raise _not_laid_out(pair.history_id)


def _steps_through(pair: _Pair, last: int) -> List[Step]:
    """Every step the clone's entities take that starts at or before *last*, in the chain's unit.

    The steps put in the table, those that wait on a lag to be recorded, and those an entity takes
    after one that waits, which the clone has not come to yet. They read the seed and the law alone,
    so they are the steps the clone will take.
    """
    found: List[Step] = [step for steps in (pair.applied or {}).values() for step in steps]
    found.extend(step for waiting in pair.queue.values() for _, step, _event in waiting)
    for cursor in pair.stream.cursors.values():
        step, steps = advance(pair.stream.cont, cursor.steps)
        while step is not None and step.start <= last:
            found.append(step)
            step, steps = advance(pair.stream.cont, steps)
    return [step for step in found if step.start <= last]


def inserted_keys(pair: _Pair) -> _Keys:
    """The keys each version the clone added holds alone, by column and then by entity and version.

    They are the history's surrogate key and every other column its contract keeps unique
    (:func:`~flux_engine.clone.plan_lines.check_version_keys`, which refuses one that cannot go on).
    KERNEL-SPEC-2 section 8.8 numbers the rows a history gains by start, entity, then version, with no
    lag: the one at place ``p`` is row ``N + p``, ``N`` the recorded rows, and takes that row's keys. The
    place counts every version that starts before it, exported or still waiting on its lag, so a
    version has the same keys in every export that holds it. A history keyed by its entity and start
    has no surrogate key, and with no other unique key it gives nothing.
    """
    stream = pair.stream
    entry = stream.cont.entry
    rules = check_version_keys(entry, stream.history_outcome, stream.entry, stream.names)
    if not rules:
        return {}
    starts = [
        delta.at
        for steps in (pair.applied or {}).values()
        for step in steps
        for delta in version_deltas(entry, step)
        if delta.action == INSERT
    ]
    inserts = sorted(
        (delta.at, delta.entity, delta.version)
        for step in (_steps_through(pair, max(starts)) if starts else ())
        for delta in version_deltas(entry, step)
        if delta.action == INSERT
    )
    return {
        rule.columns[0]: {
            (entity, version): continued_key(rule, place)[0]
            for place, (_, entity, version) in enumerate(inserts)
        }
        for rule in rules
    }


def _replay_entity(
    pair: _Pair,
    chain: List[List[Any]],
    steps: Sequence[Any],
    keys: _Keys,
) -> None:
    """Replay one entity's *steps* on its *chain* of rows: a close sets the end, an open adds a version.

    A version that is added takes its own value in each column of *keys* (:func:`inserted_keys`).
    """
    stream = pair.stream
    entry, kind = stream.cont.entry, pair.kind
    position = stream.position
    start_at, end_at = position[pair.versions.start], position[str(pair.versions.end)]
    unit = open_end_unit(entry, kind)
    open_value = None if unit is None else unit_value(kind, unit)
    for step in steps:
        for delta in version_deltas(entry, step):
            if delta.action == CLOSE:
                chain[-1][end_at] = unit_value(kind, delta.at)
                _set_end_value(chain[-1], stream, step)
                continue
            made = list(chain[-1])
            made[start_at] = unit_value(kind, delta.at)
            made[end_at] = open_value
            _set_version_values(made, pair, delta)
            for column, held in keys.items():
                made[position[column]] = held[(delta.entity, delta.version)]
            chain.append(made)


def _set_end_value(row: List[Any], stream: Any, step: Any) -> None:
    """Set the value the end entry gives its column on *row*, when *step* is the close the end makes."""
    end = stream.cont.entry.end
    if step.kind != END_CLOSE or end is None or not end.column or not end.value:
        return
    if end.column in stream.position:
        row[stream.position[end.column]] = end.value


def _set_version_values(row: List[Any], pair: _Pair, delta: Any) -> None:
    """Set the tracked levels and the values *delta* opens a version with on *row*."""
    position = pair.stream.position
    for column, level in zip(pair.tracked, delta.levels or (), strict=True):
        row[position[column]] = level
    for column, value in delta.set_values:
        row[position[column]] = value


def _versions_table(shared: _SharedHistory, keys: _Keys) -> List[List[Any]]:
    """The history's versions table as its streams share it, in the generator's cell values.

    Each entity's recorded versions are the rows the generator makes for them. Each step the clone
    took is replayed as :meth:`_Pair._apply_step` replays it on the decoded table: a close sets the
    last version's end, an open copies the last version and sets its start, its open end, its tracked
    levels and the values the end entry sets. An added version also takes its own value in each
    column of *keys*, which the decoded table does not have.
    """
    pair, steps = shared.pair, shared.steps
    base = genesis_rows(pair.stream)
    offsets, counts = pair.stream.chain.versions.offsets, pair.stream.chain.versions.counts
    _check_laid_out(pair, len(base))
    table: List[List[Any]] = []
    for entity in range(len(offsets)):
        first = int(offsets[entity])
        chain = base[first : first + int(counts[entity])]
        _replay_entity(pair, chain, steps.get(entity, ()), keys)
        table.extend(chain)
    return table


def _verified_table(
    shared: _SharedHistory,
    names: Sequence[str],
    keys: Collection[str],
    decoded: Sequence[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    """The versions table the clone was verified against, in the columns *names*.

    It copies the columns *keys* of an entity onto each version the clone added, since no line of a
    verify reads a key a version holds alone. Those cells are taken from the table as built
    (*decoded*), so every other cell is compared, and so are the keys of each recorded version.
    """
    counts = shared.pair.stream.chain.versions.counts
    table: List[Dict[str, Any]] = []
    for entity, natural in enumerate(shared.pair.keys):
        for version, row in enumerate(shared.chains[natural]):
            held = {name: row.get(name) for name in names}
            if version >= int(counts[entity]) and len(table) < len(decoded):
                held.update({key: decoded[len(table)].get(key) for key in keys})
            table.append(held)
    return table


def _history_emits(
    histories: Mapping[str, _SharedHistory], recorded: RunLayout
) -> Dict[str, bytes]:
    """Each continued history's emit as its streams share it by the clone's last tick, after the two checks."""
    emits: Dict[str, bytes] = {}
    for history_id, shared in histories.items():
        pair = shared.pair
        stored = pair._history_emit
        if render_history(pair.stream, genesis_rows(pair.stream)) != stored:
            raise CloneExportError(
                f"the history {printable(history_id)} generated again is not the recorded run's "
                "emit, so its versions are not exported"
            )
        keys = inserted_keys(pair)
        data = render_history(pair.stream, _versions_table(shared, keys))
        names = _columns_of(recorded, history_id)
        decoded = stored_rows(
            pair.model_history,
            history_id,
            names,
            [json.loads(line) for line in json_lines(data.decode("utf-8")) if line],
        )
        if decoded != _verified_table(shared, names, keys, decoded):
            raise CloneExportError(
                f"the history {printable(history_id)} as built is not the versions table the clone "
                "was verified against, so it is not exported"
            )
        emits[history_id] = data
    return emits


# -- the events' rows ------------------------------------------------------------------------------


def _check_clone_unchanged(directory: CloneDirectory, held: Regenerated) -> None:
    """Refuse a clone that is not the one verified: another id, fewer committed ticks, or another head."""
    last = held.report.through
    if directory.clone_id != held.report.clone_id or directory.committed_tick() < last:
        raise _changed()
    if leaf_mod.head(directory.leaves()[: last + 1]) != held.report.head:
        raise _changed()


def _stored_ticks(directory: CloneDirectory, pair: _Pair, last: int) -> List[bytes]:
    """The stored ticks ``1..last`` of *pair*'s events, each equal to the regenerated one."""
    parts: List[bytes] = []
    for tick in range(1, last + 1):
        expected, size = pair.regenerated[tick - 1]
        stored = directory.read_stream_tick(pair.events_id, tick, limit=size)
        try:
            same = stored is not None and StreamTick.of(stored) == expected
        except LeafError:
            same = False
        if stored is None or not same:
            raise _changed()
        parts.append(stored)
    return parts


def _without(rows: bytes, past: FrozenSet[int], written: int) -> bytes:
    """The framed *rows* of a stream's ticks, *written* of them, without those at the places *past*."""
    if not past:
        return rows
    lines = block_lines(rows)
    if len(lines) != written:
        raise _changed()
    return b"".join(line for place, line in enumerate(lines) if place not in past)


def _events_emits(
    held: Regenerated,
    recorded: RunLayout,
    clone_dir: Path,
    components: Mapping[str, Any],
    histories: Mapping[str, _SharedHistory],
) -> Tuple[Dict[str, bytes], Tuple[EventsLeftOut, ...]]:
    """Each events emit: the recorded run's, then the stored ticks ``1..N``, each read against what was verified.

    An event about a change another stream of the history has not recorded is left out of its emit
    (:func:`_past_shared`), and what was left out is returned beside the emits.

    The clone is opened again to read the ticks, so each is held to what the verification saw: a
    read is no longer than the regenerated tick, and its digest and rows are the regenerated
    one's, so a file replaced since (with its manifest and leaf made to agree) is refused. The
    leaves read again must also give the verified head.
    """
    last = held.report.through
    emits: Dict[str, bytes] = {}
    left: List[EventsLeftOut] = []
    with CloneDirectory.open(clone_dir) as directory:
        _check_clone_unchanged(directory, held)
        for pair in held.pairs:
            name = pair.events_id
            if len(pair.regenerated) != last:
                raise _changed()
            first = _recorded_emit(recorded, components, name)
            past, out = _past_shared(histories[pair.history_id], pair)
            rows = b"".join(_stored_ticks(directory, pair, last))
            emits[name] = first + _without(rows, past, out.written)
            if past:
                left.append(out)
    return emits, tuple(left)


@dataclass(frozen=True)
class _RecordedFiles:
    """The recorded run's plan, run digest and receipt, each read once and held to the run that was verified."""

    plan: Dict[str, Any]
    run_digest: Dict[str, Any]
    receipt: Dict[str, Any]

    @property
    def components(self) -> Mapping[str, Any]:
        components = self.run_digest.get("components")
        return components if isinstance(components, Mapping) else {}


def _read_recorded(recorded: RunLayout, held: Regenerated) -> _RecordedFiles:
    """Read the recorded run's three documents once; they must be the ones the verification was made against."""
    files = _RecordedFiles(
        plan=read_json_object(recorded.plan_path, code=FLX_2102, remedy=RUN_FILE_REMEDY),
        run_digest=read_json_object(
            recorded.run_digest_path, code=FLX_2110, remedy=RUN_FILE_REMEDY
        ),
        receipt=read_json_object(recorded.receipt_path, code=FLX_2109, remedy=RUN_FILE_REMEDY),
    )
    world = held.world
    if (
        digest_of_document(files.run_digest, subject="runDigest").value != world.run_digest
        or files.plan.get("planDigest") != world.plan_digest
        or build_plan_digest(files.plan).ref.value != world.plan_digest
        or files.receipt.get("runDigest") != world.run_digest
    ):
        raise _changed()
    return files


# -- the run directory -----------------------------------------------------------------------------


def _dump(document: Any) -> str:
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def _lineage(
    data: bytes, plan_digest: DigestRef, run_digest: str, seed_root: int
) -> Optional[bytes]:
    """The recorded lineage with the export's digests and the run id they give; ``None`` when it is not the run's own shape."""
    run_id = build_run_id(plan_digest, seed_root, 0)
    lines: List[str] = []
    try:
        for line in data.decode("utf-8").splitlines():
            if not line:
                continue
            event = json.loads(line)
            run = event["run"]
            facet = run["facets"]["flux.determinism"]
            facet["planDigest"] = plan_digest.value
            facet["runDigest"] = run_digest
            run["runId"] = run_id
            lines.append(json.dumps(event, sort_keys=True) + "\n")
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    return "".join(lines).encode("utf-8")


def _entries(directory: Path) -> List[os.DirEntry[str]]:
    try:
        return sorted(os.scandir(directory), key=lambda entry: entry.name)
    except FileNotFoundError:
        return []


def _is_copied(name: str) -> bool:
    """Whether the recorded run's file *name*, directly in the run directory, is one an export copies."""
    if name in _SHIP_OUTPUTS or name in _WRITTEN:
        return False
    if name in _FIXED_FILES or name in COMPONENT_LEDGER.values():
        return True
    return _COPIED_PER_EMIT.fullmatch(name) is not None


def _is_rewritten(name: str, changed: Sequence[str]) -> bool:
    """Whether *name* is the seam attestation of a changed emit, which the export writes anew."""
    found = _ATTESTATION.fullmatch(name)
    return found is not None and found.group("id") in changed


def _copy_run_files(
    recorded: RunLayout, staged: RunLayout, changed: Sequence[str], left_out: List[str]
) -> None:
    """Copy the recorded run's plain files the export keeps into *staged*; the others go in *left_out*."""
    for entry in _entries(recorded.run_dir):
        name = entry.name
        regular = entry.is_file(follow_symlinks=False)
        if name == "emits" and entry.is_dir(follow_symlinks=False):
            continue
        if name in _WRITTEN or _is_rewritten(name, changed):
            continue
        if regular and _is_copied(name):
            write_bytes_atomic(staged.run_dir / name, read_bytes_nofollow(Path(entry.path)))
        else:
            left_out.append(name)


def _copy_emit_files(
    recorded: RunLayout, staged: RunLayout, emits: Mapping[str, bytes], left_out: List[str]
) -> None:
    """Copy the recorded run's emit files the export does not rewrite into *staged*; the others go in *left_out*."""
    for entry in _entries(recorded.emits_dir):
        found = _STREAM.fullmatch(entry.name)
        if found is not None and found.group("id") in emits:
            continue
        if (
            found is not None
            and entry.is_file(follow_symlinks=False)
            and not _SHARD.search(found.group("id"))
        ):
            write_bytes_atomic(staged.emits_dir / entry.name, read_bytes_nofollow(Path(entry.path)))
        else:
            left_out.append(f"emits/{entry.name}")


def _write_emit(recorded: RunLayout, staged: RunLayout, name: str, data: bytes) -> Tuple[int, str]:
    """Write one rewritten emit and its attestation into *staged*; its row count and output digest."""
    count = len(block_lines(data))
    attestation = read_json_object(
        recorded.seam_attestation_path(name), code=FLX_2110, remedy=RUN_FILE_REMEDY
    )
    header = {
        "exposeId": name,
        "columns": list(attestation["columns"]),
        "types": list(attestation["types"]),
        "contractDigest": attestation["reference"]["contractDigest"],
    }
    digest = output_digest(header, [data], subject=f"outputDigest:{name}").value
    attestation["synthetic"]["rows"] = count
    attestation["synthetic"]["outputDigest"] = digest
    write_bytes_atomic(staged.emit_path(name), data)
    write_text_atomic(staged.seam_attestation_path(name), _dump(attestation))
    return count, digest


def _stage_run(
    held: Regenerated,
    recorded: RunLayout,
    files: _RecordedFiles,
    staged: RunLayout,
    emits: Mapping[str, bytes],
) -> Tuple[Dict[str, Any], Dict[str, int], List[str]]:
    """Write the export's files into *staged*, the receipt last; the run's digests, rows and what was left out."""
    changed = sorted(emits)
    left_out: List[str] = []
    plan = dict(files.plan)
    plan["clone"] = _clone_member(held)
    digested = build_plan_digest(plan)
    plan["planDigest"] = digested.ref.value
    write_text_atomic(staged.plan_path, _dump(plan))

    _copy_run_files(recorded, staged, changed, left_out)
    _copy_emit_files(recorded, staged, emits, left_out)

    old_receipt, old_digest = files.receipt, files.run_digest
    rows: Dict[str, int] = {}
    receipt_emits = {name: dict(value) for name, value in old_receipt["emits"].items()}
    components = dict(old_digest["components"])
    component_emits = dict(components["emits"])
    for name in changed:
        count, digest = _write_emit(recorded, staged, name, emits[name])
        receipt_emits[name]["rows"] = count
        receipt_emits[name]["outputDigest"] = digest
        component_emits[name] = digest
        rows[name] = count
    components["emits"] = component_emits

    run_digest_document = dict(old_digest)
    run_digest_document["planDigest"] = digested.ref.value
    run_digest_document["components"] = components
    run_digest = digest_of_document(run_digest_document, subject="runDigest").value
    write_text_atomic(staged.run_digest_path, _dump(run_digest_document))

    lineage = _lineage(
        (
            read_bytes_nofollow(recorded.lineage_path)
            if os.path.lexists(recorded.lineage_path)
            else b""
        ),
        digested.ref,
        run_digest,
        held.world.streams[0].root.value,
    )
    if lineage is None:
        left_out.append("lineage.ndjson")
    else:
        write_bytes_atomic(staged.lineage_path, lineage)

    receipt = dict(old_receipt)
    receipt.update(
        {
            "runId": staged.run_id,
            "planDigest": digested.ref.value,
            "runDigest": run_digest,
            "declaredGoldenBaseline": None,
            "emits": receipt_emits,
        }
    )
    write_text_atomic(staged.receipt_path, _dump(receipt))
    return {"planDigest": digested.ref.value, "runDigest": run_digest}, rows, sorted(left_out)


def _clone_member(held: Regenerated) -> Dict[str, Any]:
    """The plan's ``clone`` member: the clone, the tick, its head, the leaf format and the recorded run it continues."""
    report = held.report
    return {
        "cloneId": report.clone_id,
        "through": report.through,
        "head": report.head,
        "leaf": LEAF_FORMAT,
        "genesis": held.world.run_digest,
    }


def _planned_run_id(files: _RecordedFiles, held: Regenerated) -> str:
    """The run id the export will have: derived from the plan the recorded one gives with the clone member."""
    plan = dict(files.plan)
    plan["clone"] = _clone_member(held)
    return run_id_for(build_plan_digest(plan).ref.value)


def _require_trusted(directory: Path) -> None:
    """Refuse an existing *directory* another user owns or could change the entries of (gc's rule for a folder)."""
    if not hasattr(os, "geteuid"):  # pragma: no cover - the CI matrix runs Linux and macOS
        return
    try:
        info = os.lstat(directory)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(info.st_mode) and not safe_folder(info):
        raise CloneExportError(
            f"{printable(str(directory))} is not yours alone: another user could change what is "
            "in it, so a run is not written there"
        )


def _remove_made(paths: Sequence[Path]) -> None:
    for path in paths:
        try:
            os.rmdir(path)
        except OSError:
            return


def _refuse_inside(target: Path, base: Path, what: str) -> None:
    """Refuse a *target* that is *base*, or lies under it, once both are resolved: an export has a folder of its own."""
    if is_same_or_inside(target, base):
        raise CloneExportError(
            f"{printable(str(target))} is the same as or inside {what}; write the export to a "
            "folder of its own"
        )


def _exists_error(layout: RunLayout) -> CloneExportError:
    return CloneExportError(
        f"{printable(str(layout.run_dir))} exists; an export does not replace a run"
    )


def _check_target(target: Path, layout: RunLayout) -> None:
    """Refuse, before anything is made, a target path with a link in it, an untrusted folder or a run already there."""
    for directory in (target, layout.runs_dir, layout.run_dir):
        require_real_directory(directory)
    for directory in (target, layout.runs_dir):
        _require_trusted(directory)
    if os.path.lexists(layout.run_dir):
        raise _exists_error(layout)


def _write_export(
    held: Regenerated,
    recorded: RunLayout,
    files: _RecordedFiles,
    emits: Mapping[str, bytes],
    target: Path,
    layout: RunLayout,
    staging: Path,
    made: List[Path],
) -> Tuple[Dict[str, Any], Dict[str, int], List[str]]:
    """Make the folders above the run, stage it in *staging* and rename it into place; the folders made go in *made*."""
    # Each folder is made here, for the owner alone, and one that is there by now (another
    # user got to it first) is held to the same rule as one that was there before.
    for folder in reversed(_missing_ancestors(layout.runs_dir)):
        if make_private_folder(folder):
            made.append(folder)
        require_real_directory(folder)
    for directory in (target, layout.runs_dir):
        _require_trusted(directory)
    os.mkdir(staging, 0o700)
    staged = RunLayout.for_state_dir(staging, layout.run_id).ensure()
    os.chmod(staged.run_dir, stat.S_IRWXU)
    os.chmod(staged.emits_dir, stat.S_IRWXU)
    staged_run = _stage_run(held, recorded, files, staged, emits)
    if os.path.lexists(layout.run_dir):
        raise _exists_error(layout)
    os.rename(staged.run_dir, layout.run_dir)
    return staged_run


def _refuse_arrivals(held: Regenerated) -> None:
    """Refuse a clone whose history gains entities: the table is built on recorded rows, and they have none."""
    for pair in held.pairs:
        if pair.stream.arrivals is not None:
            raise CloneExportError(
                f"the history {printable(pair.history_id)} declares arrivals, and an export does "
                "not write new entities yet; the clone itself is whole, so read its streams "
                "from the clone directory"
            )


def export_clone(
    clone_dir: Union[str, Path],
    *,
    to: Union[str, Path],
    through: Optional[int] = None,
    bundle_dir: Union[str, Path, None] = None,
    state_dir: Union[str, Path, None] = None,
) -> ExportReport:
    """Write the clone in *clone_dir*, as of tick *through* (its committed tick by default), as a run under *to*.

    The run is ``<to>/runs/<run id>``. A clone that does not hold is refused (``FLX-3407``); one whose rows
    hold and whose statistical lines do not is exported, and the report names the lines. Also refused
    is a target run directory that exists, a target that is or lies under the clone or the recorded
    run, and one a failed write leaves unusable (:class:`CloneExportError`); a link anywhere is
    ``FLX-2118``. A clone whose history declares ``arrivals`` is refused too, by name. Nothing is
    written until the clone, the history and the target have all held, and a failure after that
    removes what was made.
    """
    target = Path(to)
    _refuse_inside(target, Path(clone_dir), "the clone directory")
    held = regenerate(
        clone_dir,
        through=through,
        bundle_dir=bundle_dir,
        state_dir=state_dir,
        keep_steps=True,
    )
    report = held.report
    if not report.holds:
        raise FluxError(FLX_3407, _why(report))
    _refuse_arrivals(held)
    recorded = RunLayout.for_state_dir(
        Path(held.state_dir) if held.state_dir is not None else _DEFAULT_STATE,
        str(held.source["runId"]),
    ).require_real_dirs()
    _refuse_inside(target, recorded.run_dir, "the recorded run")
    refuse_links_within(recorded.run_dir)

    files = _read_recorded(recorded, held)
    histories = _shared_histories(held)
    emits, events_left_out = _events_emits(
        held, recorded, Path(clone_dir), files.components, histories
    )
    emits.update(_history_emits(histories, recorded))

    layout = RunLayout.for_state_dir(target, _planned_run_id(files, held))
    _check_target(target, layout)

    made: List[Path] = []
    staging = target / f".export-{secrets.token_hex(8)}"
    try:
        digests, rows, left_out = _write_export(
            held, recorded, files, emits, target, layout, staging, made
        )
    except BaseException as error:
        shutil.rmtree(staging, ignore_errors=True)
        _remove_made(list(reversed(made)))
        if isinstance(error, OSError) and not isinstance(error, FluxError):
            where = "" if error.filename is None else f": {printable(str(error.filename))}"
            raise CloneExportError(
                f"the export cannot be written: {error.strerror or type(error).__name__}{where}"
            ) from error
        raise
    shutil.rmtree(staging, ignore_errors=True)
    return ExportReport(
        clone_id=report.clone_id,
        through=report.through,
        head=report.head,
        run_id=layout.run_id,
        plan_digest=digests["planDigest"],
        run_digest=digests["runDigest"],
        run_dir=str(layout.run_dir),
        rows=rows,
        left_out=tuple(left_out),
        events_left_out=events_left_out,
        statistical_alarms=report.statistical_alarms,
    )
