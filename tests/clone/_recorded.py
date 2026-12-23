# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A recorded run of a small continuable bundle, for the tests of the clone driver.

The fleet fixture without its snapshot and periods (which a continued history cannot have), with the
key columns' ranges taken off (an INT key with a declared range has no room for another row), a
``continuation`` block on ``vehicle_version`` and, optionally, a range end on ``changed_at``.
``build`` plans and applies it, so ``genesis`` is a recorded run.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

import yaml

from flux_engine.clone import CONTINUATION_KEY
from tests.stages._fleet import (
    CONTRACT,
    HISTORY,
    NAMESPACE,
    VISIT,
    bundle,
    repin,
    run_bundle,
    with_range,
)

EVENTS = "vehicle_change"
BLOCK = {"histories": [{"emit": HISTORY, "dwell": {"mean": "20", "open": "0.1"}}]}


@dataclass(frozen=True)
class Recorded:
    """A bundle directory, the state directory holding its run, and the run's id."""

    bundle: Path
    state: Path
    run_id: str


def edit(target: Path, change: Any) -> None:
    path = target / "simulation.flux.yml"
    document = yaml.safe_load(path.read_text("utf-8"))
    change(document)
    path.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")


def _shape(document: Dict[str, Any], block: Optional[Dict[str, Any]]) -> None:
    flux = document["extensions"][NAMESPACE]
    flux.pop("snapshots")
    flux.pop("periods")
    gone = ("vehicle_current", "vehicle_month")
    for name in gone:
        flux["emits"].pop(name)
    document["spec"]["emits"] = [e for e in document["spec"]["emits"] if e["exposeId"] not in gone]
    for name, key in ((HISTORY, "vehicle_sk"), (EVENTS, "event_id")):
        fidelity = flux["emits"][name]["fidelity"]
        fidelity["columns"].pop(key)
        fidelity["properties"][0]["column"] = "vehicle_id"
    if block is not None:
        flux[CONTINUATION_KEY] = copy.deepcopy(block)


def edit_contract(target: Path, change: Callable[[Dict[str, Any]], None]) -> None:
    """Change the bundle's contract with *change* and pin its digest again."""
    contract = yaml.safe_load((target / CONTRACT).read_text("utf-8"))
    change(contract)
    repin(target, contract)


def prepare(
    base: Path,
    *,
    name: str = "bundle",
    block: Optional[Dict[str, Any]] = BLOCK,
    last_day: Optional[str] = None,
    end: Optional[Dict[str, Any]] = None,
    columns: Optional[Dict[str, Any]] = None,
    history: Optional[Dict[str, Any]] = None,
    simulation: Optional[Callable[[Dict[str, Any]], None]] = None,
    contract: Optional[Callable[[Dict[str, Any]], None]] = None,
    ranges: Sequence[Tuple[str, str, str]] = (),
) -> Path:
    """The bundle :func:`build` runs, shaped but not planned: for a test that expects a refusal.

    *simulation* changes the Simulation document and *contract* the contract, after the shape.
    *ranges* are ``(emit, column, rule)`` contract ranges declared after both.
    """
    target = bundle(base, name=name, end=end, columns=columns, history=history)
    edit(target, lambda document: _shape(document, block))
    if simulation is not None:
        edit(target, simulation)
    if contract is not None:
        edit_contract(target, contract)
    if last_day is not None:
        with_range(target, EVENTS, "changed_at", f"between '2023-01-01' and '{last_day}'")
    for expose_id, column, rule in ranges:
        with_range(target, expose_id, column, rule)
    return target


def build(
    base: Path,
    *,
    name: str = "bundle",
    block: Optional[Dict[str, Any]] = BLOCK,
    last_day: Optional[str] = None,
    end: Optional[Dict[str, Any]] = None,
    columns: Optional[Dict[str, Any]] = None,
    history: Optional[Dict[str, Any]] = None,
    simulation: Optional[Callable[[Dict[str, Any]], None]] = None,
    contract: Optional[Callable[[Dict[str, Any]], None]] = None,
    ranges: Sequence[Tuple[str, str, str]] = (),
) -> Recorded:
    """Plan and apply the bundle under *base*; *last_day* sets ``changed_at``'s range end.

    *end* is the history's ``end`` entry, for a history that ends its entities in a final version,
    and *columns* the statistics of the history's columns it needs (a level the end sets, which no
    row draws, has weight 0). *history* is merged into the history entry, and *simulation* and
    *contract* change the two documents (see :func:`prepare`).
    """
    target = prepare(
        base,
        name=name,
        block=block,
        last_day=last_day,
        end=end,
        columns=columns,
        history=history,
        simulation=simulation,
        contract=contract,
        ranges=ranges,
    )
    state = base / f"state-{name}"
    layout = run_bundle(target, state)
    return Recorded(target, state, layout.run_id)


# -- edits a test names: each is a pair of changes, to the contract and to the Simulation --------


def chained(
    *changes: Optional[Callable[[Dict[str, Any]], None]]
) -> Callable[[Dict[str, Any]], None]:
    """One change of a document that makes each of *changes* in turn."""

    def run(document: Dict[str, Any]) -> None:
        for change in changes:
            if change is not None:
                change(document)

    return run


def key_type(emit: str, name: str, kind: str) -> Dict[str, Any]:
    """The primary key *name* of *emit* declared as *kind* (``INT``, ``STRING`` or ``UUID``)."""

    def contract(document: Dict[str, Any]) -> None:
        for item in document["exposes"]:
            if item["exposeId"] == emit:
                for column in item["contract"]["schema"]:
                    if column["name"] == name:
                        column["type"] = kind

    return {"contract": contract}


def events_key_type(kind: str) -> Dict[str, Any]:
    """The events emit's primary key ``event_id`` declared as *kind* (``STRING`` or ``UUID``)."""
    return key_type(EVENTS, "event_id", kind)


def second_events_emit(name: str) -> Dict[str, Any]:
    """A copy of the events emit under *name*: in the contract, the emits and the events list."""

    def contract(document: Dict[str, Any]) -> None:
        for item in list(document["exposes"]):
            if item["exposeId"] == EVENTS:
                document["exposes"].append({**copy.deepcopy(item), "exposeId": name})

    def simulation(document: Dict[str, Any]) -> None:
        flux = document["extensions"][NAMESPACE]
        flux["emits"][name] = copy.deepcopy(flux["emits"][EVENTS])
        for entry in list(flux["events"]):
            if entry["emit"] == EVENTS:
                flux["events"].append({**copy.deepcopy(entry), "emit": name})
        document["spec"]["emits"].append(
            {
                **copy.deepcopy(
                    next(e for e in document["spec"]["emits"] if e["exposeId"] == EVENTS)
                ),
                "exposeId": name,
            }
        )

    return {"contract": contract, "simulation": simulation}


def events_column(
    name: str, kind: str, statistics: Dict[str, Any], *, hidden: bool = False
) -> Dict[str, Any]:
    """An extra column of the events emit: in the contract, or a ``hiddenColumns`` entry if *hidden*."""

    def contract(document: Dict[str, Any]) -> None:
        if hidden:
            return
        for item in document["exposes"]:
            if item["exposeId"] == EVENTS:
                item["contract"]["schema"].append({"name": name, "type": kind, "required": False})

    def simulation(document: Dict[str, Any]) -> None:
        emit = document["extensions"][NAMESPACE]["emits"][EVENTS]
        emit["fidelity"]["columns"][name] = statistics
        if hidden:
            emit.setdefault("hiddenColumns", []).append({"name": name, "type": kind})

    return {"contract": contract, "simulation": simulation}


def timestamp_chain() -> Dict[str, Any]:
    """The history's validity columns as TIMESTAMP, its horizon ``2025-12-31T00:00:00Z``."""

    def contract(document: Dict[str, Any]) -> None:
        for item in document["exposes"]:
            if item["exposeId"] == HISTORY:
                for column in item["contract"]["schema"]:
                    if column["name"] in ("valid_from", "valid_to"):
                        column["type"] = "TIMESTAMP"

    def simulation(document: Dict[str, Any]) -> None:
        flux = document["extensions"][NAMESPACE]
        held = flux["history"][0]
        held["until"] = "2025-12-31T00:00:00Z"
        held["start"] = {
            "bins": ["2023-01-01T00:00:00Z", "2024-01-01T00:00:00Z", "2025-07-01T00:00:00Z"],
            "binWeights": ["0.55", "0.45"],
        }
        columns = flux["emits"][HISTORY]["fidelity"]["columns"]
        for name in ("valid_from", "valid_to"):
            columns[name] = {
                "range": {"min": "2023-01-01T00:00:00Z", "max": "2025-12-31T00:00:00Z"}
            }

    return {"contract": contract, "simulation": simulation}


def tracked_model() -> Dict[str, Any]:
    """The history with ``model`` a tracked column, whose changes the events emit maps.

    The fixture's events entry maps ``before_model`` and ``after_model`` to ``model``, so each
    event of a changed version carries the level the version left and the one it took. Pass it as
    ``build(..., **tracked_model())``.
    """
    levels = ("sedan", "van", "truck")
    transitions = {level: {other: "0.5" for other in levels if other != level} for level in levels}
    return {"history": {"tracked": [{"column": "model", "transitions": transitions}]}}


def gains(per_day: str = "0.8", **more: Any) -> Dict[str, Any]:
    """The tracked history with new entities at *per_day* (and the factors in *more*), and a key with room for them.

    The fixture's ``vehicle_id`` is spread over a declared range, which has no room for another
    entity, so its statistics are dropped from the three emits that hold it. The events emit also
    carries the vehicle's depot and the day it was commissioned: a new vehicle's row has both.
    Pass it as ``build(..., **gains())``.
    """

    def simulation(document: Dict[str, Any]) -> None:
        flux = document["extensions"][NAMESPACE]
        for name, other in ((HISTORY, "commissioned_on"), (EVENTS, "changed_at"), (VISIT, "cost")):
            fidelity = flux["emits"][name]["fidelity"]
            fidelity["columns"].pop("vehicle_id", None)
            fidelity["properties"][0]["column"] = other
        flux["emits"][EVENTS]["fidelity"]["columns"].update(
            depot_id={"range": {"min": "1", "max": "50"}},
            commissioned_on={"range": {"min": "2023-01-01", "max": "2025-12-31"}},
        )
        entry = flux[CONTINUATION_KEY]["histories"][0]
        entry["arrivals"] = {"perDay": per_day, **more}

    def contract(document: Dict[str, Any]) -> None:
        for item in document["exposes"]:
            if item["exposeId"] == EVENTS:
                item["contract"]["schema"] += [
                    {"name": "depot_id", "type": "INT", "required": True},
                    {"name": "commissioned_on", "type": "DATE", "required": True},
                ]

    return {**tracked_model(), "simulation": simulation, "contract": contract}
