# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim run --sink`` and ``fluxsim apply --sink``: hand every stream of an applied run to one sink.

Delivery comes after ``apply`` (and after ``verify``, when that was asked
for) and before ``ship``, so a run that failed its checks lands nowhere and
the evidence pack ``ship`` builds contains what the sinks did.

**The rows a sink receives are the digest's own pre-image.** Each stream's
framed lines -- ``JCS([v1, v2, ...]) + b"\\n"``, the exact bytes its
``outputDigest`` covers (KERNEL-SPEC §8) -- are decoded back into the
rendered values and written to the sink one row at a time. Nothing is
rendered a second time, so there is no second rendering that could
disagree with the first, and the sink still cannot influence the digest:
it was computed, over these bytes, before the sink was opened. A float in a
line would mean the line was not the engine's, and is refused.

**What the sinks did is evidence.** Every receipt is recorded in
``<run>/sink-receipts.json``, a ``flux-sink-receipts/1`` document that
``ship`` packs with the rest of the run directory. Receipts are keyed by
sink, target and expose: delivering the same run to a second place adds to
the document, and delivering it again to the same place replaces that
entry. The run id is a function of the plan, so every receipt in the file
is about the same streams. A sink that commits what it sends also keeps
there, under ``progress``, a receipt of the stream so far after each commit,
until the stream's own receipt replaces it.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Union,
)

from flux_engine.api.emit import EmitHeader
from flux_engine.api.stages import StageResult
from flux_engine.core.errors import FluxError
from flux_engine.core.target_label import target_label
from flux_engine.safeio import is_regular_file, read_text_nofollow
from flux_engine.sinks._objects import is_object_target
from flux_engine.sinks._secrets import scrub
from flux_engine.sinks.errors import FLX_3505
from flux_engine.sinks.receipts import RecordedGrade, SinkReceipt, StreamContext
from flux_engine.stages.errors import FLX_2109
from flux_engine.stages.layout import (
    RUN_FILE_REMEDY,
    RunLayout,
    atomic_write_text,
    read_json_object,
)

if TYPE_CHECKING:  # pragma: no cover - annotations only
    from flux_engine.sinks.registry import SinkTarget
    from flux_engine.stages.pipeline import EmitOutcome, PipelineResult

__all__ = [
    "RECEIPTS_VERSION",
    "deliver",
    "deliver_run",
    "open_sink",
    "privacy_grade_of",
    "receipt_line",
    "stream_rows",
    "write_progress",
    "write_receipts",
]

#: The receipts document's version. A reader refuses one it does not know.
RECEIPTS_VERSION = "flux-sink-receipts/1"


def _refuse_float(text: str) -> Any:
    raise FluxError(FLX_3505, "an emitted line holds a float, so it is not a line the engine wrote")


#: Lines with more brackets than this are decoded by ``json.loads`` alone (see _line_scanner).
_SCANNED_DEPTH = 256

#: What :func:`_line_scanner` returns for a line it leaves to ``json.loads``.
_UNSCANNED: Any = object()


def _line_scanner() -> Callable[[bytes], Any]:
    """What reads one emitted line, for the lines of one stream, or leaves it to ``json.loads``.

    ``json.loads`` given a keyword builds a new decoder for every call, and for a line of a few
    dozen bytes that costs several times the parse. This builds one decoder with the same
    callbacks and gives each line to its ``raw_decode``, which ``JSONDecoder.decode`` calls and which is public API.

    A line is read that way only when ``raw_decode`` reads exactly the one value it holds, from its
    first byte to its last, and the line holds at most :data:`_SCANNED_DEPTH` brackets. Anything
    else (a float or a constant, which are refused with the same error as before, a line that is
    cut, doubled, spaced, in another encoding or empty, a line that nests deep) returns
    :data:`_UNSCANNED`, and the caller gives it to ``json.loads`` from where it always did, so what
    a line returns or raises is what it always did. Where Python's recursion limit stops a parse
    depends on how deep the call is, which is why a deep line, and the call, stay as they were.
    """
    decoder = json.JSONDecoder(parse_float=_refuse_float, parse_constant=_refuse_float)
    decode_value = decoder.raw_decode

    def read(line: bytes) -> Any:
        if line.count(b"[") + line.count(b"{") > _SCANNED_DEPTH:
            return _UNSCANNED
        try:
            text = line.decode("utf-8")
            row, end = decode_value(text)
        except (StopIteration, ValueError, RecursionError):
            return _UNSCANNED
        return row if end == len(text) else _UNSCANNED

    return read


def stream_rows(outcome: "EmitOutcome") -> Iterator[List[Any]]:
    """The stream's rendered rows, decoded from the very lines its digest covers."""
    read = _line_scanner()
    for line in outcome.writer.iter_lines():
        row = read(line)
        if row is _UNSCANNED:
            row = json.loads(line, parse_float=_refuse_float, parse_constant=_refuse_float)
        yield row


def _header(outcome: "EmitOutcome") -> EmitHeader:
    return EmitHeader(
        expose_id=outcome.expose.expose_id,
        columns=outcome.expose.column_names,
        types=outcome.expose.type_names,
        contract_digest=outcome.resolved.contract_digest,
    )


class _NotBound(Exception):
    """A run file that does not belong to the run's plan; the text names the check."""


def _first_line(error: FluxError) -> str:
    return (error.detail.strip().splitlines() or [""])[0][:300]


def _require_receipt_of_plan(
    receipt: Mapping[str, Any], plan_document: Mapping[str, Any], run_digest: Mapping[str, Any]
) -> None:
    """Refuse a ``receipt.json`` that is not the one of the plan and ``run-digest.json`` beside it.

    Three checks, each one ``apply`` makes when it writes the run: the receipt names the plan's
    ``planDigest``; its ``runDigest`` is the digest of ``run-digest.json``; and each stream's
    ``outputDigest`` is the component ``run-digest.json`` records for that expose. A component the
    run digest does not record fails the check.
    """
    from flux_engine.core.digest import digest_of_document

    if receipt.get("planDigest") != plan_document.get("planDigest"):
        raise _NotBound("receipt.json names another plan (planDigest)")
    found = digest_of_document(dict(run_digest), subject="runDigest").value
    if receipt.get("runDigest") != found:
        raise _NotBound("receipt.json's runDigest is not the digest of run-digest.json")
    components = run_digest.get("components")
    recorded = components.get("emits") if isinstance(components, Mapping) else None
    emits = receipt.get("emits")
    if not isinstance(recorded, Mapping) or not isinstance(emits, Mapping):
        raise _NotBound("run-digest.json or receipt.json records no emit streams (emits)")
    for expose_id in sorted(emits):
        entry = emits[expose_id]
        claimed = entry.get("outputDigest") if isinstance(entry, Mapping) else None
        if claimed is None or recorded.get(expose_id) != claimed:
            raise _NotBound(
                f"the outputDigest receipt.json gives expose {expose_id!r} is not the component "
                f"emits.{expose_id} of run-digest.json"
            )


def privacy_grade_of(
    layout: RunLayout,
    bundle_directory: Path,
    *,
    profile: Union[str, Path, None] = None,
    receipt: Optional[Mapping[str, Any]] = None,
) -> RecordedGrade:
    """The privacy grade a run is held to, worked out from its bound record and its bundle.

    The run's record is checked first. The plan must still digest to its ``planDigest`` and be this
    run directory's plan (:func:`~flux_engine.stages.apply.load_recorded_plan`);
    ``run-digest.json`` must name that plan
    (:func:`~flux_engine.stages.apply.require_run_digest_binds_plan`); and ``receipt.json`` must
    belong to both (:func:`_require_receipt_of_plan`), so the streams a sink is given are the
    plan's. The bundle must be the plan's: its input digest, worked out as ``apply`` works it out,
    is the plan's ``inputDigest``.

    The grade is read the way ``apply`` reads it: what the plan records, which
    :func:`~flux_engine.stages._grades.recorded_grade` clamps for a run that pins a profile (a
    ``P0`` or ``P4`` there is read as ``P1``), then the weaker of that and every generator plugin
    the bundle declares (ADR 0020, ADR 0032). Whether a profile is pinned, and the plugins, are
    read from the bundle, never from the plan. A run that pins no profile and declares no plugin
    has no grade.

    *profile* is the file the command was given. When it is the profile the Simulation pins
    (:func:`~flux_engine.seam.profile.require_profile`), the grade is worked out again from its
    document as ``ship`` does, and is returned as ``profile_grade``; when it is not, or none was
    given, there is none and ``profile_problem`` says why a given one does not pair. An external
    audience is held to that grade alone (:mod:`flux_engine.sinks._kafka_gate`).

    *receipt* is the run's ``receipt.json`` as the caller already read it, so that what the caller
    goes on to read from it (the streams it delivers) is the document these checks covered; without
    it the file is read here.

    When a check fails there is no grade and ``problem`` says which; a sink that needs the grade
    refuses the stream, and any other sink is unaffected. Nothing here raises.
    """
    from flux_engine.stages.apply import (
        load_recorded_plan,
        plan_kernel,
        require_run_digest_binds_plan,
    )

    try:
        plan_document = load_recorded_plan(layout)
        run_digest = read_json_object(layout.run_digest_path, code=FLX_2109, remedy=RUN_FILE_REMEDY)
        require_run_digest_binds_plan(layout, plan_document, run_digest)
    except FluxError as error:
        first = _first_line(error)
        return RecordedGrade(
            problem=f"the run's plan does not check ({error.code.code}{': ' + first if first else ''})"
        )
    except (OSError, ValueError) as error:
        return RecordedGrade(problem=_unreadable(error))
    try:
        if receipt is None:
            receipt = read_json_object(layout.receipt_path, code=FLX_2109, remedy=RUN_FILE_REMEDY)
        _require_receipt_of_plan(receipt, plan_document, run_digest)
    except _NotBound as error:
        return RecordedGrade(problem=f"the run's receipt does not belong to its plan: {error}")
    except FluxError as error:
        first = _first_line(error)
        return RecordedGrade(
            problem=f"the run's receipt does not check ({error.code.code}"
            f"{': ' + first if first else ''})"
        )
    except (OSError, ValueError) as error:
        return RecordedGrade(problem=_unreadable(error))
    try:
        loaded, cast, emits = _load_run_bundle(bundle_directory, plan_document)
        current = _input_digest_of(loaded, plan_kernel(plan_document))
    except FluxError as error:
        first = _first_line(error)
        return RecordedGrade(
            problem="the bundle could not be read as the run's "
            f"({error.code.code}{': ' + first if first else ''})"
        )
    except (OSError, ValueError, KeyError) as error:
        return RecordedGrade(problem=_unreadable(error))
    except Exception as error:  # noqa: BLE001 - a bundle that cannot be read grades nothing
        return RecordedGrade(problem=_not_worked_out("the bundle", error))
    if current != plan_document.get("inputDigest"):
        return RecordedGrade(
            problem="the bundle is not the plan's: its input digest is not the plan's inputDigest"
        )
    return _graded(plan_document, cast, emits, profile)


def _unreadable(error: Exception) -> str:
    filename = getattr(error, "filename", None)
    named = Path(str(filename)).name if filename else "a run file"
    return (
        f"the run's {named} could not be read ({type(error).__name__}); "
        "a damaged run directory records no grade"
    )


def _not_worked_out(what: str, error: Exception) -> str:
    """Why *what* gave no grade, naming the error's type and never its text."""
    return f"{what} could not be worked out ({type(error).__name__}); it gives no grade"


def _load_run_bundle(
    bundle_directory: Path, plan_document: Mapping[str, Any]
) -> Tuple[Any, Any, Any]:
    from flux_engine.runtime import resolve_cast
    from flux_engine.seam.resolve import load_bundle, resolve_all_emits

    loaded = load_bundle(bundle_directory)
    simulation_id = str(plan_document["simulationId"])
    cast = resolve_cast(loaded.flux_documents, simulation_id=simulation_id)
    emits = resolve_all_emits(loaded, simulation_id=simulation_id)
    return loaded, cast, emits


def _input_digest_of(loaded: Any, kernel: Any) -> str:
    from flux_engine.stages import pipeline

    return str(pipeline.input_digest_of(loaded, kernel=kernel).ref.value)


def _graded(
    plan_document: Mapping[str, Any], cast: Any, emits: Any, profile: Union[str, Path, None]
) -> RecordedGrade:
    """The grade of a run whose record and bundle check; see :func:`privacy_grade_of`."""
    from flux_engine.seam.profile import require_profile
    from flux_engine.seam.resolve import declared_generators, profile_reference
    from flux_engine.stages._grades import recorded_grade, run_grade, with_generators

    where = cast.simulation_id
    try:
        pinned = profile_reference(cast.simulation, where=where)
        if pinned is None and not declared_generators(cast.simulation, where=where):
            return RecordedGrade(
                problem="the run pins no profile and declares no generator plugin, so it has "
                "no privacy grade; a Simulation pins a profile or declares a generator plugin"
            )
        grade = with_generators(
            recorded_grade(plan_document, pinned=pinned is not None),
            cast.simulation,
            where=where,
        )
    except FluxError as error:
        return RecordedGrade(
            problem=f"the run's declarations could not be read ({error.code.code})"
        )
    except Exception as error:  # noqa: BLE001 - declarations that cannot be read grade nothing
        return RecordedGrade(problem=_not_worked_out("the run's declarations", error))
    if pinned is None:
        return RecordedGrade(grade=grade.value, profile_problem="the run pins no profile")
    if profile is None:
        return RecordedGrade(grade=grade.value)
    try:
        paired = require_profile(pinned, Path(profile), where=where)
        assert paired is not None
        derived = run_grade(
            emits,
            cast.simulation,
            paired.document,
            pinned=True,
            recorded=recorded_grade(plan_document, pinned=True),
            where=where,
        ).pattern
    except FluxError as error:
        return RecordedGrade(
            grade=grade.value,
            profile_problem=f"the profile given does not pair with the one the run pins "
            f"({error.code.code})",
        )
    except Exception as error:  # noqa: BLE001 - a profile that cannot be graded grades nothing
        return RecordedGrade(
            grade=grade.value, profile_problem=_not_worked_out("the profile's grade", error)
        )
    return RecordedGrade(grade=grade.value, profile_grade=derived.value)


def _stated(plan_document: Mapping[str, Any], expose_id: str) -> Optional[Dict[str, Any]]:
    """What the recorded plan says of one expose's file; its module is read when a stream needs it."""
    from flux_engine.stages._confidentiality import stream_confidentiality

    return stream_confidentiality(plan_document, expose_id)


def _recorded_plan(layout: Optional[RunLayout]) -> Mapping[str, Any]:
    """The run's recorded plan, which says what a file states of its table's confidentiality.

    Empty when there is no run directory. With one, the plan must check: a plan that does not load
    is refused here, so no file is written with the statements it holds left out.
    """
    if layout is None:
        return {}
    from flux_engine.stages.apply import load_recorded_plan

    return load_recorded_plan(layout)


def _grade_for(
    layout: Optional[RunLayout], bundle_directory: Optional[Path], profile: Union[str, Path, None]
) -> Optional[RecordedGrade]:
    if layout is None:
        return None
    if bundle_directory is None:
        return RecordedGrade(problem="the delivery was handed no bundle to grade the run from")
    return privacy_grade_of(layout, bundle_directory, profile=profile)


def deliver(
    result: "PipelineResult",
    *,
    run_id: str,
    target: "SinkTarget",
    record: Optional[Callable[[SinkReceipt], object]] = None,
    layout: Optional[RunLayout] = None,
    bundle_directory: Optional[Path] = None,
    profile: Union[str, Path, None] = None,
    record_committed: Optional[Callable[[SinkReceipt], object]] = None,
) -> Tuple[SinkReceipt, ...]:
    """Write every stream of *result* to a sink from *target*; return the receipts.

    A stream is complete or absent: each sink publishes only when it
    received every row, and any failure stops the delivery with the
    stream that failed named. Every sink is built before the first row is
    written, so a setting that only a stream can disprove (a table name too
    long for one expose, two exposes landing in one table) stops the
    delivery before anything lands. *record* is called with each receipt
    as soon as its stream is published, so a later stream's failure leaves
    the earlier ones on record. With the run's *layout*, each stream's context carries the grade
    is held to (:func:`privacy_grade_of`, which needs *bundle_directory* too, and reads *profile*,
    the file the command was given); with *bundle_directory*, the bundle and the Simulation, so a
    sink can find a stream's declarations. Neither changes a row. *record_committed* goes to every
    stream's sink as ``StreamContext.record_committed``; a sink that commits what it sends calls
    it after each commit (:func:`write_progress` keeps what it is given).
    """
    grade = _grade_for(layout, bundle_directory, profile)
    document = _recorded_document(layout) if layout is not None else {}
    recorded, progress = _entries(document, "receipts"), _entries(document, "progress")
    plan_document = _recorded_plan(layout)
    contexts = [
        StreamContext(
            run_id=run_id,
            expose_id=outcome.resolved.expose_id,
            rows=outcome.result.rows,
            output_digest=outcome.result.output_digest,
            declared_types=tuple(column.declared_type for column in outcome.expose.columns),
            privacy_grade=grade,
            bundle_directory=bundle_directory,
            simulation_id=getattr(outcome.resolved, "simulation_id", None),
            delivered=_delivered_of(recorded, outcome.resolved.expose_id),
            committed=_delivered_of(progress, outcome.resolved.expose_id),
            confidentiality=_stated(plan_document, outcome.resolved.expose_id),
            record_committed=record_committed,
            read_again=partial(_rows_ahead, outcome.writer.blocks),
        )
        for outcome in result.emits
    ]
    sinks = _sinks_for(target, contexts)
    receipts: List[SinkReceipt] = []
    for outcome, context, sink in zip(result.emits, contexts, sinks, strict=True):
        try:
            _write_stream(target, sink, _header(outcome), context, stream_rows(outcome))
            receipt = _published(target, sink, context)
        except FluxError as error:
            raise _partial(error, context, len(receipts), len(contexts)) from None
        receipts.append(receipt)
        if record is not None:
            record(receipt)
    return tuple(receipts)


def open_sink(
    sink: Optional[str], options: Optional[Mapping[str, str]], *, stage: str
) -> Tuple[Any, Optional[StageResult]]:
    """Resolve ``--sink`` before anything runs: the target, or the *stage*'s result that refuses it.

    A sink named wrong or set up wrong is a usage error (exit 2); a missing extra is the
    environment's (exit 1).
    """
    if sink is None:
        return None, None
    from flux_engine.sinks.registry import open_target

    try:
        return open_target(sink, options), None
    except FluxError as error:
        return None, StageResult(
            stage=stage,
            exit_code=1 if error.code.code == "FLX-3501" else 2,
            _artifacts={"code": error.code.code},
            stderr=str(error),
            error_code=error.code.code,
        )


def deliver_run(
    layout: RunLayout,
    bundle_directory: Path,
    *,
    target: "SinkTarget",
    record: Optional[Callable[[SinkReceipt], object]] = None,
    profile: Union[str, Path, None] = None,
    record_committed: Optional[Callable[[SinkReceipt], object]] = None,
) -> Tuple[SinkReceipt, ...]:
    """Write every stream of an applied run to a sink from the files of its run directory.

    ``apply --sink`` uses this, because ``apply --run-id`` commits staged files and holds no
    execution in memory (:mod:`flux_engine.stages.staging`). The streams are read without
    following a link, and each is digested as ``outputDigest`` is and compared with the
    receipt's before a row goes to the sink, so what a sink is given is what the run
    recorded. The header comes from the bundle's contract, as the run's own does; the
    column types a file sink writes (an integer's width, a decimal's precision) are the
    contract's own. *profile* is the file the command was given, from which an external audience's
    grade is worked out (:func:`privacy_grade_of`). ``receipt.json`` is read once, and the grade is
    worked out from that same document, so the streams delivered are the ones its checks covered.
    *record_committed* is as for :func:`deliver`.
    """
    from flux_engine.core.digest import DigestRef
    from flux_engine.safeio import read_bytes_nofollow
    from flux_engine.seam.emit import output_digest
    from flux_engine.seam.resolve import load_bundle, resolve_all_emits

    run_receipt = read_json_object(layout.receipt_path, code=FLX_2109, remedy=RUN_FILE_REMEDY)
    simulation_id = str(run_receipt["simulationId"])
    resolved = {
        entry.expose_id: entry
        for entry in resolve_all_emits(load_bundle(bundle_directory), simulation_id=simulation_id)
    }
    reported = run_receipt["emits"]
    grade = privacy_grade_of(layout, bundle_directory, profile=profile, receipt=run_receipt)
    document = _recorded_document(layout)
    recorded, progress = _entries(document, "receipts"), _entries(document, "progress")
    plan_document = _recorded_plan(layout)
    streams = []
    for expose_id in sorted(reported):
        entry = resolved.get(expose_id)
        if entry is None:
            raise FluxError(FLX_3505, f"the run holds expose {expose_id!r}, the bundle does not")
        expose = entry.compile()
        header = EmitHeader(
            expose_id=expose_id,
            columns=expose.column_names,
            types=expose.type_names,
            contract_digest=entry.contract_digest,
        )
        data = read_bytes_nofollow(layout.emit_path(expose_id))
        found = output_digest(
            {
                "exposeId": expose_id,
                "columns": list(header.columns),
                "types": list(header.types),
                "contractDigest": header.contract_digest.value,
            },
            [data],
            subject=f"outputDigest:{expose_id}",
        )
        claimed = reported[expose_id]["outputDigest"]
        if found.value != claimed:
            raise FluxError(
                FLX_3505,
                f"emits/{expose_id}.ndjson digests to {found.value}, but the receipt reports "
                f"{claimed}; nothing is delivered",
            )
        context = StreamContext(
            run_id=layout.run_id,
            expose_id=expose_id,
            rows=int(reported[expose_id]["rows"]),
            output_digest=DigestRef(
                value=claimed, domain=found.domain, subject=f"outputDigest:{expose_id}"
            ),
            declared_types=tuple(column.declared_type for column in expose.columns),
            privacy_grade=grade,
            bundle_directory=bundle_directory,
            simulation_id=simulation_id,
            delivered=_delivered_of(recorded, expose_id),
            committed=_delivered_of(progress, expose_id),
            confidentiality=_stated(plan_document, expose_id),
            record_committed=record_committed,
            read_again=partial(_rows_ahead, partial(_blocks_of, data)),
        )
        streams.append((header, data, context))
    sinks = _sinks_for(target, [context for _, _, context in streams])
    receipts: List[SinkReceipt] = []
    for (header, data, context), sink in zip(streams, sinks, strict=True):
        try:
            _write_stream(target, sink, header, context, _rows_of(data))
            receipt = _published(target, sink, context)
        except FluxError as error:
            raise _partial(error, context, len(receipts), len(streams)) from None
        receipts.append(receipt)
        if record is not None:
            record(receipt)
    return tuple(receipts)


def _published(target: "SinkTarget", sink: Any, context: StreamContext) -> SinkReceipt:
    """The receipt of a stream the sink closed; ``FLX-3505`` when it published nothing."""
    receipt = sink.receipt
    if receipt is None:
        raise FluxError(
            FLX_3505,
            f"the {target.name} sink did not publish expose {context.expose_id!r} "
            f"({context.rows} rows)",
        )
    return receipt


def _partial(error: FluxError, context: StreamContext, delivered: int, total: int) -> FluxError:
    """*error* with the stream that failed and how many streams were delivered before it.

    The delivered streams keep their receipts in ``sink-receipts.json``; the later ones are
    never attempted.
    """
    kept = (
        f"{delivered} of {total} streams were delivered (their receipts are kept in "
        "sink-receipts.json)"
        if delivered
        else f"none of the {total} stream{'' if total == 1 else 's'} was delivered"
    )
    return FluxError(error.code, f"{error.detail}; the stream {context.expose_id!r} failed, {kept}")


def _rows_of(data: bytes) -> Iterator[List[Any]]:
    read = _line_scanner()
    for line in data.splitlines():
        row = read(line)
        if row is _UNSCANNED:
            row = json.loads(line, parse_float=_refuse_float, parse_constant=_refuse_float)
        yield row


#: About how many bytes of a stream's lines :func:`_rows_ahead` decodes in one call.
_AHEAD_BYTES = 1 << 16


def _rows_ahead(blocks: Callable[[], Iterable[bytes]]) -> Iterator[List[Any]]:
    """The rows of a stream's *blocks* of lines, read before a sink is given the first one.

    They are the rows :func:`_rows_of` gives, in about half its time: the lines of a stretch of
    the stream are decoded as one array, not one at a time. A stretch that does not decode to one
    row for each of its lines is read line by line, so it gives or raises what the lines do.
    """
    decode = json.JSONDecoder(parse_float=_refuse_float, parse_constant=_refuse_float).decode
    for block in blocks():
        start, size = 0, len(block)
        while start < size:
            end = block.find(b"\n", start + _AHEAD_BYTES) + 1 or size
            lines, start = block[start:end], end
            text = lines[:-1] if lines.endswith(b"\n") else lines
            count = text.count(b"\n") + 1
            try:
                rows = decode("[" + text.replace(b"\n", b",").decode("utf-8") + "]")
            except (ValueError, RecursionError, FluxError):
                rows = []
            yield from rows if len(rows) == count else _rows_of(lines)


def _blocks_of(data: bytes) -> Iterator[bytes]:
    yield data


def _write_stream(
    target: "SinkTarget",
    sink: Any,
    header: EmitHeader,
    context: StreamContext,
    rows: Iterator[List[Any]],
) -> None:
    """One stream into one sink, closed on every path; a failure names the stream."""
    try:
        sink.open(header)
        try:
            for row in rows:
                sink.write(row)
        finally:
            # Close on every path: a sink publishes only a whole stream,
            # so closing after a failure discards what it staged.
            sink.close()
    except Exception as exc:  # noqa: BLE001 - a third-party sink may raise anything
        raise _surfaced(exc, target, context) from None


def _surfaced(exc: Exception, target: "SinkTarget", context: StreamContext) -> FluxError:
    """The engine's own error for a sink's exception, scrubbed of every credential.

    The writer's message may hold a signed URL or a key from the environment, so it passes
    through :func:`~flux_engine.sinks._secrets.scrub` with the strings the target was opened
    from, so the target and the values of its options print as labels; the caller raises the
    result ``from None``, so the writer's traceback is not chained to it. A target that does
    not carry those strings (a third-party object that takes no attribute) prints the
    exception's class alone, never its text.
    """
    from flux_engine.sinks.registry import known_of

    known = known_of(target)
    if isinstance(exc, FluxError):
        return FluxError(exc.code, scrub(exc.detail, known or (), sink=target.name))
    first = ""
    if known is not None:
        first = (scrub(str(exc), known, sink=target.name).strip().splitlines() or [""])[0][:200]
    return FluxError(
        FLX_3505,
        f"the {target.name} sink failed on expose {context.expose_id!r}: "
        f"{type(exc).__name__}{': ' + first if first else ''}",
    )


def _sinks_for(target: "SinkTarget", contexts: Sequence[StreamContext]) -> List[Any]:
    """One sink per stream, built before the first row; a failure names the stream."""
    sinks: List[Any] = []
    for context in contexts:
        try:
            sinks.append(target.sink_for(context))
        except Exception as exc:  # noqa: BLE001
            raise _partial(_surfaced(exc, target, context), context, 0, len(contexts)) from None
    return sinks


def _key(entry: Dict[str, Any]) -> Tuple[str, str, str, str, str]:
    """Where a receipt's rows went: one entry per sink, target, table and expose.

    ``targetId`` is part of it, so two targets that print alike (two databases read from
    one environment variable name) keep two entries. An entry written before it existed has none.
    """
    return (
        str(entry.get("sink")),
        str(entry.get("target")),
        str(entry.get("table") or ""),
        str(entry.get("exposeId")),
        str(entry.get("targetId") or ""),
    )


def _recorded_document(layout: RunLayout) -> Dict[str, Any]:
    """``<run>/sink-receipts.json`` as a document, or an empty one.

    Read without following a link, and ignored when it is not a regular file, is unreadable, is
    not this document's version or names another run.
    """
    path = layout.sink_receipts_path
    try:
        existing = json.loads(read_text_nofollow(path)) if is_regular_file(path) else None
    except (OSError, ValueError):
        return {}
    if not (
        isinstance(existing, dict)
        and existing.get("version") == RECEIPTS_VERSION
        and existing.get("runId") == layout.run_id
    ):
        return {}
    return existing


def _entries(document: Mapping[str, Any], name: str) -> List[Dict[str, Any]]:
    """The entries of the list *name* (``receipts`` or ``progress``) of a receipts document."""
    found = document.get(name)
    return [entry for entry in found if isinstance(entry, dict)] if isinstance(found, list) else []


def _recorded_receipts(layout: RunLayout) -> List[Dict[str, Any]]:
    """The receipts ``<run>/sink-receipts.json`` holds, or none (:func:`_recorded_document`)."""
    return _entries(_recorded_document(layout), "receipts")


def _delivered_of(recorded: Sequence[Dict[str, Any]], expose_id: str) -> Tuple[Dict[str, Any], ...]:
    """The recorded receipts of one expose."""
    return tuple(entry for entry in recorded if entry.get("exposeId") == expose_id)


_Entries = Dict[Tuple[str, str, str, str, str], Dict[str, Any]]


def _by_key(document: Mapping[str, Any], name: str) -> _Entries:
    return {_key(entry): entry for entry in _entries(document, name)}


def _write_document(layout: RunLayout, receipts: _Entries, progress: _Entries) -> Path:
    path = layout.sink_receipts_path
    document: Dict[str, Any] = {
        "version": RECEIPTS_VERSION,
        "runId": layout.run_id,
        "receipts": [receipts[key] for key in sorted(receipts)],
    }
    if progress:
        document["progress"] = [progress[key] for key in sorted(progress)]
    atomic_write_text(path, json.dumps(document, indent=2, sort_keys=True) + "\n")
    return path


def _destination_id(entry: Mapping[str, Any]) -> Optional[str]:
    """The id a destination gives itself, as a receipt's writer records it (``clusterId``), or ``None``."""
    writer = entry.get("writer")
    found = writer.get("clusterId") if isinstance(writer, Mapping) else None
    return found if isinstance(found, str) else None


def _same_place(entry: Mapping[str, Any], receipt: Mapping[str, Any]) -> bool:
    """Whether *entry* is about the stream and the place *receipt* names.

    The same sink, expose and table, on the same destination: the same destination id when both
    name one (a Kafka cluster's, however its target was written), else the same target
    (:func:`_key`).
    """
    if any(entry.get(name) != receipt.get(name) for name in ("sink", "exposeId", "table")):
        return False
    ours, theirs = _destination_id(entry), _destination_id(receipt)
    if ours is not None and theirs is not None:
        return ours == theirs
    return _key(dict(entry)) == _key(dict(receipt))


@contextmanager
def _receipts_held(layout: RunLayout) -> Iterator[None]:
    """Hold the run's lock on ``sink-receipts.json`` while it is read, changed and written again.

    Two deliveries of one run, to two targets say, each rewrite the whole file, after every commit
    for a sink that commits in parts; without the lock one can drop the other's entries, and with
    them the record that keeps a stream from being sent twice. The lock is advisory, taken by every
    writer of the file and no reader (the file is replaced whole): ``fcntl.flock`` on the run
    directory, so the directory holds no file of its own for it, or, where there is no ``fcntl``,
    ``msvcrt.locking`` on the first byte of a lock file beside it. These are the calls py-filelock
    (MIT) makes on each platform.
    """
    if sys.platform == "win32":  # pragma: no cover - the CI matrix runs Linux and macOS
        import msvcrt

        lock = layout.run_dir.parent / f".{layout.run_id}.sink-receipts.lock"
        descriptor = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            msvcrt.locking(descriptor, msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(descriptor)
    else:
        import fcntl

        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(layout.run_dir, flags)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


def write_receipts(layout: RunLayout, receipts: Sequence[SinkReceipt]) -> Path:
    """Merge *receipts* into ``<run>/sink-receipts.json``; returns its path.

    A stream's receipt replaces every entry ``progress`` held for that stream in that place
    (:func:`write_progress`, :func:`_same_place`). The file is read and written under the run's
    lock (:func:`_receipts_held`).
    """
    with _receipts_held(layout):
        existing = _recorded_document(layout)
        entries, progress = _by_key(existing, "receipts"), _by_key(existing, "progress")
        for receipt in receipts:
            document = receipt.as_document()
            entries[_key(document)] = document
            progress = {
                key: entry for key, entry in progress.items() if not _same_place(entry, document)
            }
        return _write_document(layout, entries, progress)


def write_progress(layout: RunLayout, receipt: SinkReceipt) -> Path:
    """Keep *receipt*, of a stream so far, under ``progress`` in ``<run>/sink-receipts.json``.

    A sink that commits what it sends calls this after each commit, through
    ``StreamContext.record_committed``. The entry replaces the stream's earlier one, and the
    stream's own receipt replaces it in turn (:func:`write_receipts`). ``FLX-3505`` when the file
    cannot be written: the delivery stops there, and the part just committed is not in the record,
    so the message says to deliver again while the destination still holds the stream's progress.
    The file is read and written under the run's lock (:func:`_receipts_held`).
    """
    document = receipt.as_document()
    try:
        with _receipts_held(layout):
            existing = _recorded_document(layout)
            entries, progress = _by_key(existing, "receipts"), _by_key(existing, "progress")
            progress[_key(document)] = document
            return _write_document(layout, entries, progress)
    except OSError as error:
        raise FluxError(
            FLX_3505,
            f"sink-receipts.json could not keep how far expose {receipt.expose_id!r} was "
            f"committed ({type(error).__name__}), so the delivery stops here and that part is not "
            "in the run's record; deliver again while the destination still holds the stream's "
            "progress, and the delivery resumes after the part",
        ) from None


def receipt_line(receipt: SinkReceipt) -> str:
    """One line a person reads: which stream went where, and how much of it."""
    rows = f"{receipt.rows} row{'' if receipt.rows == 1 else 's'}"
    receipt = dataclasses.replace(receipt, target=target_label(receipt.sink, receipt.target))
    if receipt.table is not None:
        table = "/".join(receipt.table) if isinstance(receipt.table, tuple) else receipt.table
        return f"delivered {receipt.expose_id}: {rows} into {table} at {receipt.target}"
    files = len(receipt.files)
    first = receipt.files[0].path.rsplit("/", 1)[0] if receipt.files else receipt.expose_id
    if is_object_target(receipt.target):
        # An object target's file paths are whole keys, prefix included.
        scheme, _, rest = receipt.target.partition("://")
        where = f"{scheme}://{rest.partition('/')[0]}/{first}/"
    else:
        where = f"{receipt.target.rstrip('/')}/{first}/"
    return (
        f"delivered {receipt.expose_id}: {rows} in {files} {receipt.sink} "
        f"file{'' if files == 1 else 's'} under {where}"
    )
