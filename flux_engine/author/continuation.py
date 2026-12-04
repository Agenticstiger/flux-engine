# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The ``continuation`` block ``fluxsim init --clone`` writes (KERNEL-SPEC-2 section 8.8, ADR 0043).

A clone runs a history on past its last version, so the Simulation needs a ``continuation`` block that
says how a version lasts and how an entity ends. :func:`derive_continuation` reads the Simulation
``init`` wrote and gives each history an entry made of what the profile measured:

* ``dwell`` is the history's version-length histogram, the profile's own, so a version lasts as the
  profile says versions last;
* ``end.hazardPerYear`` is the history's end share turned into a constant hazard over the span an
  entity is watched for: the rows the profile counts per entity times the mean version length.
  ``hazard = -ln(1 - share) / span``, in years of :data:`~flux_engine.clone.block.YEAR_DAYS` days.
  A history with no ``end`` entry, an end share of 0 or 1, or no row count carries no ``end``, and
  the note says so. A profile gives no hazard for each level of a tracked column, so none is written.

A history is left out, with a named reason, when no events emit reads it (version 1 streams the events a
history emits), when the block cannot be read for it, or when the engine's own plan refuses the block
with that history in it (a key with no room for another row, a parent that is itself a history, ...).
The plan is the authority: :func:`check_by_plan` plans the bundle with the block, so what ``init``
writes is what ``clone start`` accepts.
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import yaml

from flux_engine.author.stored import write_scratch_files
from flux_engine.core.errors import FluxError
from flux_engine.starter import StarterFile

__all__ = [
    "CLONE_CODE",
    "Candidate",
    "Derived",
    "Left",
    "check_by_plan",
    "derive_continuation",
    "with_block",
]

#: The code of every refusal ``init`` makes itself, and the one the engine gives a block it cannot run.
CLONE_CODE = "FLX-3403"

_SIMULATION = "simulation.flux.yml"
_NAMESPACE = "com.agentics.flux/1"
#: The line the block is written above: the history key, at the namespace's own indent.
_ANCHOR = b"\n    history:\n"
_HAZARD_PLACES = Decimal("0.000001")


@dataclass(frozen=True)
class Left:
    """A history left out of the block: its emit, the code of the refusal and the reason."""

    emit: str
    code: str
    reason: str

    def as_document(self) -> Dict[str, str]:
        return {"emit": self.emit, "code": self.code, "reason": self.reason}


@dataclass(frozen=True)
class Candidate:
    """One history's entry as derived, the streams that read it and where its numbers came from."""

    emit: str
    member: Dict[str, Any]
    streams: Tuple[str, ...]
    notes: Tuple[str, ...]


@dataclass(frozen=True)
class Derived:
    """What :func:`derive_continuation` made: the candidates, and the histories left out."""

    candidates: Tuple[Candidate, ...]
    left: Tuple[Left, ...]


def _mean_days(length: Any) -> Optional[Decimal]:
    """The mean of a version-length histogram over whole days, each bin by the mean of its days."""
    try:
        edges = [Decimal(text) for text in length.edges]
        weights = [Decimal(text) for text in length.weights]
    except ArithmeticError:
        return None
    total = sum(weights, Decimal(0))
    if total <= 0 or len(edges) != len(weights) + 1:
        return None
    upper = length.closed == "upper"
    spread = Decimal(0)
    for low, high, weight in zip(edges[:-1], edges[1:], weights, strict=True):
        days = (low + 1 + high) / 2 if upper else (low + high - 1) / 2
        spread += days * weight
    return spread / total


def _hazard(entry: Any, rows: Any) -> Tuple[Optional[str], str]:
    """The hazard per year of *entry*'s end and the sentence saying where it came from, or why none."""
    from flux_engine.clone.block import YEAR_DAYS

    if entry.end is None:
        return None, "no end: the profile gives the history no end share, so entities do not end"
    share = Decimal(entry.end.share)
    if share <= 0 or share >= 1:
        return None, (
            f"no end: the end share is {entry.end.share}, which gives no finite hazard, "
            "so entities do not end"
        )
    mean = _mean_days(entry.length)
    if not isinstance(rows, int) or isinstance(rows, bool) or rows <= 0 or mean is None:
        return None, (
            "no end: the span an entity is watched for needs the rows the profile counts and its "
            "version lengths, and one is missing, so entities do not end"
        )
    if mean <= 0 or entry.entities <= 0:
        return None, (
            "no end: the profile's version lengths have a mean of 0 days or it counts no "
            "entities, which gives no span an entity is watched for, so entities do not end"
        )
    year = Decimal(YEAR_DAYS.numerator) / Decimal(YEAR_DAYS.denominator)
    years = Decimal(rows) / Decimal(entry.entities) * mean / year
    hazard = (-(Decimal(1) - share).ln() / years).quantize(_HAZARD_PLACES)
    if hazard <= 0:
        return None, "no end: the end share over the span gives a hazard below 0.000001 a year"
    return format(hazard, "f"), (
        f"end: {format(hazard, 'f')} a year, from the profile's end share {entry.end.share} over "
        f"a mean span of {format(years.quantize(Decimal('0.01')), 'f')} years"
    )


def derive_continuation(simulation: Mapping[str, Any]) -> Derived:
    """The entry of each history of *simulation* that can be written, and the histories left out.

    Reads the history and events entries and the rows each emit declares. Each entry is read back
    through the block's own reader (:func:`flux_engine.clone.block.read_continuation_block`): a
    dwell it refuses is dropped and the version lasts as the history's own length says, and an
    entry it still refuses leaves the history out. Nothing here plans; :func:`check_by_plan` does.
    """
    from flux_engine.clone.block import read_continuation_block
    from flux_engine.seam.resolve import declared_events, declared_history

    entries = declared_history(simulation)
    events = declared_events(simulation)
    emits = ((simulation.get("extensions") or {}).get(_NAMESPACE) or {}).get("emits") or {}
    found: List[Candidate] = []
    left: List[Left] = []
    for entry in entries:
        streams = tuple(sorted(item.emit for item in events if item.of == entry.emit))
        if not streams:
            left.append(
                Left(
                    entry.emit,
                    CLONE_CODE,
                    f"continuation ({entry.emit}): no events emit reads this history; version 1 "
                    "streams the events a history emits",
                )
            )
            continue
        hazard, said = _hazard(entry, (emits.get(entry.emit) or {}).get("rows"))
        member: Dict[str, Any] = {"emit": entry.emit, "dwell": entry.length.as_member()}
        notes = ["dwell: the profile's version lengths"]
        if hazard is not None:
            member["end"] = {"hazardPerYear": hazard}
        notes.append(said)
        try:
            read_continuation_block({"histories": [member]}, histories=entries)
        except FluxError:
            without = {key: value for key, value in member.items() if key != "dwell"}
            try:
                read_continuation_block({"histories": [without]}, histories=entries)
            except FluxError as refused:
                left.append(Left(entry.emit, CLONE_CODE, _detail(str(refused))))
                continue
            member = without
            notes[0] = (
                "dwell: the history's own length, since the profile's lengths read as no dwell"
            )
        found.append(Candidate(entry.emit, member, streams, tuple(notes)))
    return Derived(tuple(found), tuple(left))


def _detail(text: str) -> str:
    """The detail of a refusal's text: what follows ``FLX-nnnn: title -- ``, or the text."""
    _, sep, rest = text.partition(" -- ")
    return rest if sep else text


def with_block(
    files: Sequence[StarterFile], members: Sequence[Mapping[str, Any]]
) -> Tuple[StarterFile, ...]:
    """*files* with the ``continuation`` block of *members* written into the Simulation.

    The block goes in as text above the ``history`` key, in the style of the rest of the file, so
    every other byte of the Simulation stays what ``init`` wrote.
    """
    text = yaml.safe_dump({"continuation": {"histories": list(members)}}, sort_keys=False)
    block = "".join(f"    {line}\n" for line in text.splitlines()).encode("utf-8")
    out: List[StarterFile] = []
    for entry in files:
        if entry.name == _SIMULATION:
            if _ANCHOR not in entry.data:
                raise ValueError("the Simulation holds no history entry to continue")
            data = entry.data.replace(_ANCHOR, b"\n" + block + _ANCHOR[1:], 1)
            entry = StarterFile(entry.name, entry.purpose, data)
        out.append(entry)
    return tuple(out)


def _plan_refusal(
    files: Sequence[StarterFile], members: Sequence[Mapping[str, Any]], profile: Path
) -> Optional[Tuple[str, str]]:
    """The code and detail of the engine's refusal of the bundle with a block of *members*, or ``None``."""
    from flux_engine.core.errors import get
    from flux_engine.stages.plan import plan

    written = with_block(files, members)
    with tempfile.TemporaryDirectory(prefix="fluxsim-init-") as scratch:
        directory = Path(scratch) / "bundle"
        directory.mkdir()
        write_scratch_files(directory, written)
        result = plan(directory, state_dir=Path(scratch) / "state", profile=profile, stage=False)
    if result.exit_code == 0:
        return None
    code = result.error_code or CLONE_CODE
    text = result.stderr.strip()
    try:
        said = f"{get(code).code}: {get(code).title} -- "
    except KeyError:
        said = ""
    while said and text.startswith(said):
        text = text[len(said) :]
    return code, text


def check_by_plan(
    files: Sequence[StarterFile], candidates: Sequence[Candidate], profile: Path
) -> Tuple[Tuple[Candidate, ...], Tuple[Left, ...]]:
    """The candidates the engine's plan accepts together, and the ones it refuses, each with its reason.

    One plan of the bundle with every candidate in the block settles the usual case. When it
    refuses, each candidate is planned alone to find the one at fault, and the ones that pass are
    planned together once more: a refusal that only the combination meets (the histories must share
    one horizon) is given to each of them.
    """
    if not candidates:
        return (), ()
    members = [held.member for held in candidates]
    refused = _plan_refusal(files, members, profile)
    if refused is None:
        return tuple(candidates), ()
    if len(candidates) == 1:
        return (), (Left(candidates[0].emit, refused[0], refused[1]),)
    passing: List[Candidate] = []
    left: List[Left] = []
    for held in candidates:
        alone = _plan_refusal(files, [held.member], profile)
        if alone is None:
            passing.append(held)
        else:
            left.append(Left(held.emit, alone[0], alone[1]))
    if passing:
        together = _plan_refusal(files, [held.member for held in passing], profile)
        if together is not None:
            left += [Left(held.emit, together[0], together[1]) for held in passing]
            passing = []
    return tuple(passing), tuple(left)
