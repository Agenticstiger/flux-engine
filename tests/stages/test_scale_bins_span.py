# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``--scale`` moves a foreign key's bins as the span of the key it references moves, and only then.

``test_scale_bins_alone.py`` holds the plain case, a foreign key over the whole range of its parent's
key. Here the parent's key moves in another way, or not at all:

* **It stays.** The bins of a snapshot's key are its own declaration, and so its children stay with them,
  as they did. Bins no row is drawn from stay too, and nothing is said of them.
* **It moves.** A version's own key, a parent sized by ``conditions``, a parent a tracked level keeps
  above the scale, a table an events emit names by a column of its own, and a child that names one part
  of its parents only. The children lie among the parents where they lie at scale 1.
"""

from __future__ import annotations

import copy
from bisect import bisect_right
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, NamedTuple, Optional

import pytest
import yaml

from flux_engine.core.errors import FluxError
from flux_engine.core.kernels import KERNEL_V2
from flux_engine.seam.resolve import load_bundle, resolve_all_emits
from flux_engine.stages import pipeline
from flux_engine.stages._scaled_bins import moved_bins
from flux_engine.stages.apply import load_recorded_plan
from flux_engine.stages.scaling import scale_emits

from ._fleet import CONTRACT, DEPOT, EVENTS, HISTORY, NAMESPACE, SNAPSHOT, VISIT, expose, repin
from ._fleet import bundle as fleet
from .test_scale_bins_alone import KEY, SHAPES, _bundle, _run, _stream, _values, verify_module
from .test_scale_tracked_keys import CATALOGUE, COLUMN, _catalogue_bundle

pytestmark = pytest.mark.integration

ROOMY = {"bins": ["1", "1000"], "binWeights": ["1"]}
WEIGHTED = {"bins": ["1", "101", "200"], "binWeights": ["0.7", "0.3"]}
#: Ten values for half of the 60 entities.
NARROW = {
    "range": {"min": "1", "max": "200"},
    "bins": ["1", "11", "200"],
    "binWeights": ["0.5", "0.5"],
}


class Link(NamedTuple):
    """A bundle, and the relationship of it a test looks at."""

    bundle: Path
    child: str
    column: str
    parent: str
    key: str


def _one_bin(low: int, high: int) -> Dict[str, Any]:
    return {"bins": [str(low), str(high)], "binWeights": ["1"]}


def _declare(
    bundle: Path,
    columns: Mapping[str, Mapping[str, Any]],
    contract: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Path:
    """*bundle* with *columns* declared, by exposeId, and its contract changed by *contract*."""
    if contract is not None:
        held = yaml.safe_load((bundle / CONTRACT).read_text("utf-8"))
        contract(held)
        repin(bundle, held)
    path = bundle / "simulation.flux.yml"
    document = yaml.safe_load(path.read_text("utf-8"))
    for expose_id, declared in columns.items():
        block = document["extensions"][NAMESPACE]["emits"][expose_id]["fidelity"]
        block["columns"].update({name: dict(entry) for name, entry in declared.items()})
        block["properties"] = []
    path.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    return bundle


def _visits_name(parent: str, key: str) -> Callable[[Dict[str, Any]], None]:
    """A contract whose visits reference *key* of *parent*."""

    def change(contract: Dict[str, Any]) -> None:
        (link,) = expose(contract, VISIT)["semantics"]["relationships"]
        link.update(to=parent, toColumns=[key])

    return change


def _with_link(
    child: str,
    column: str,
    parent: str,
    key: str,
    *,
    add: bool = True,
    required: bool = True,
    cardinality: str = "many_to_one",
) -> Callable[[Dict[str, Any]], None]:
    """A contract in which *column* of *child* is a foreign key into *parent*, *add*-ed as a new column."""

    def change(contract: Dict[str, Any]) -> None:
        held = expose(contract, child)
        if add:
            held["contract"]["schema"].append({"name": column, "type": "INT", "required": required})
        held.setdefault("semantics", {}).setdefault("relationships", []).append(
            {
                "name": f"{column}_link",
                "to": parent,
                "fromColumns": [column],
                "toColumns": [key],
                "cardinality": cardinality,
                "joinType": "inner" if required else "left",
            }
        )

    return change


# -- a key that stays ------------------------------------------------------------------------------


@pytest.mark.parametrize("scale", ["0.5", "2"])
@pytest.mark.parametrize(
    ("key", "current"),
    [
        (ROOMY, {**ROOMY, "binWeights": ["1.0"]}),  # the same bins, written otherwise
        (WEIGHTED, WEIGHTED),
    ],
)
def test_a_snapshot_and_its_children_stay_as_they_are_declared(
    tmp_path: Path, key: Mapping[str, Any], current: Mapping[str, Any], scale: str
) -> None:
    bundle = _declare(
        fleet(tmp_path),
        {
            HISTORY: {"vehicle_id": key},
            SNAPSHOT: {"vehicle_id": current},
            VISIT: {"vehicle_id": key},
        },
        _visits_name(SNAPSHOT, "vehicle_id"),
    )
    made = pipeline.execute(bundle, kernel=KERNEL_V2, scale=Decimal(scale))
    kept = pipeline.execute(
        bundle, kernel=KERNEL_V2, scale=Decimal(scale), era=pipeline.PlanEra(scale_bins=False)
    )
    assert made.moved_bins == {} and made.left_bins == ()
    for expose_id in (HISTORY, SNAPSHOT, VISIT):
        assert _stream(made, expose_id) == _stream(kept, expose_id)
    layout = _run(bundle, tmp_path / "state", scale)
    assert KEY not in load_recorded_plan(layout)
    parents = set(_values(layout, SNAPSHOT, "vehicle_id"))
    assert set(_values(layout, VISIT, "vehicle_id")) == parents
    verified = verify_module.verify(bundle, run_id=layout.run_id, state_dir=tmp_path / "state")
    assert verified.success and "bins and no range" not in verified.stdout, verified.stderr


@pytest.mark.parametrize("child", [VISIT, EVENTS])
def test_bins_no_row_is_drawn_from_stay(tmp_path: Path, child: str) -> None:
    """A visit's link into the natural entity picks a version, and an event copies the entity's key."""
    bundle = _declare(fleet(tmp_path), {child: {"vehicle_id": _one_bin(1, 200)}})
    made = pipeline.execute(bundle, kernel=KERNEL_V2, scale=Decimal(2))
    keys = made.emit(HISTORY).resolved.fidelity["columns"]["vehicle_id"]["range"]
    assert keys == {"min": "1", "max": "400"}, "the key these bins are over moves"
    assert child not in made.moved_bins and made.left_bins == ()


@pytest.mark.parametrize("scale", ["0.5", "2"])
def test_a_snapshot_whose_historys_key_moves_is_laid_out_as_it_was(
    tmp_path: Path, scale: str
) -> None:
    """The history fills its narrow bin and moves on, which a snapshot of its own declaration need not."""
    bundle = _declare(
        fleet(tmp_path),
        {
            HISTORY: {"vehicle_id": NARROW},
            SNAPSHOT: {"vehicle_id": _one_bin(1, 200)},
        },
    )
    made = pipeline.execute(bundle, kernel=KERNEL_V2, scale=Decimal(scale))
    kept = pipeline.execute(
        bundle, kernel=KERNEL_V2, scale=Decimal(scale), era=pipeline.PlanEra(scale_bins=False)
    )
    assert made.moved_bins == {} and made.left_bins == ()
    for expose_id in (HISTORY, SNAPSHOT):
        assert _stream(made, expose_id) == _stream(kept, expose_id)


def test_the_children_of_a_snapshot_stay_while_the_key_of_the_history_does(tmp_path: Path) -> None:
    """The snapshot's range grows, but its rows are the history's, whose bins have room for them."""
    bundle = _declare(
        fleet(tmp_path, entities=500, versions=1500),
        {
            HISTORY: {"vehicle_id": ROOMY},
            SNAPSHOT: {"vehicle_id": {"range": {"min": "1", "max": "1000"}}},
            VISIT: {"vehicle_id": ROOMY},
        },
        _visits_name(SNAPSHOT, "vehicle_id"),
    )
    state = tmp_path / "state"
    layout = _run(bundle, state, "2")
    assert KEY not in load_recorded_plan(layout)
    named = set(_values(layout, VISIT, "vehicle_id"))
    assert named <= set(_values(layout, SNAPSHOT, "vehicle_id"))
    verified = verify_module.verify(bundle, run_id=layout.run_id, state_dir=state)
    assert verified.success and "bins and no range" not in verified.stdout, verified.stderr


def test_the_key_of_a_history_grows_only_without_a_snapshot(tmp_path: Path) -> None:
    """A snapshot holds the same keys by a declaration of its own, so such a bundle is refused as it was."""
    bundle = _declare(
        fleet(tmp_path),
        {HISTORY: {"vehicle_id": _one_bin(1, 80)}, SNAPSHOT: {"vehicle_id": _one_bin(1, 200)}},
    )
    with pytest.raises(FluxError, match="FLX-3403.*'vehicle_version' key 'vehicle_id'"):
        pipeline.execute(bundle, kernel=KERNEL_V2, scale=Decimal(2))
    emits = resolve_all_emits(load_bundle(bundle), simulation_id="sim-fleet")
    alone = [emit for emit in emits if emit.expose_id != SNAPSHOT]
    for held, moved in ((emits, {}), (alone, {HISTORY: {"vehicle_id": _one_bin(1, 160)}})):
        found = moved_bins(held, scale_emits(held, Decimal(2), {}), Decimal(2))
        assert found.moved == moved


def _onto_an_extension(tmp_path: Path) -> Path:
    """Visits name a table whose own key is a foreign key to the depots, one to one."""
    bundle, name = fleet(tmp_path), "depot_extension"
    contract = yaml.safe_load((bundle / CONTRACT).read_text("utf-8"))
    table = copy.deepcopy(expose(contract, DEPOT))
    table["exposeId"] = table["binding"]["location"]["table"] = name
    table["contract"] = {
        "schema": [
            {"name": "depot_id", "type": "INT", "required": True},
            {"name": "floors", "type": "INT", "required": True},
        ]
    }
    table["semantics"] = {"entities": [{"name": name, "type": "primary", "expr": "depot_id"}]}
    contract["exposes"].insert(1, table)
    _with_link(name, "depot_id", DEPOT, "depot_id", add=False, cardinality="one_to_one")(contract)
    _with_link(VISIT, "extension_id", name, "depot_id")(contract)
    path = bundle / "simulation.flux.yml"
    document = yaml.safe_load(path.read_text("utf-8"))
    document["spec"]["emits"].insert(1, {**document["spec"]["emits"][0], "exposeId": name})
    emits = document["extensions"][NAMESPACE]["emits"]
    emits[name] = copy.deepcopy(emits[DEPOT])
    emits[name]["fidelity"].update(
        columns={"floors": {"range": {"min": "1", "max": "9"}}}, properties=[]
    )
    path.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    repin(bundle, contract)
    return _declare(bundle, {VISIT: {"extension_id": _one_bin(1, 50)}})


def _of_the_version_before(tmp_path: Path) -> Path:
    """A change event holds the depot of the version before the change, under a name of its own."""
    bundle = _declare(
        fleet(tmp_path),
        {EVENTS: {"earlier_depot": _one_bin(1, 50)}},
        _with_link(EVENTS, "earlier_depot", DEPOT, "depot_id", required=False),
    )
    path = bundle / "simulation.flux.yml"
    document = yaml.safe_load(path.read_text("utf-8"))
    document["extensions"][NAMESPACE]["events"][0]["before"]["earlier_depot"] = "depot_id"
    path.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    return bundle


def _sides_of_a_bridge(tmp_path: Path) -> Path:
    """A visit joins a depot and a version, and no pair of the two repeats."""

    def change(contract: Dict[str, Any]) -> None:
        _with_link(VISIT, "depot_ref", DEPOT, "depot_id")(contract)
        _with_link(VISIT, "version_ref", HISTORY, "vehicle_sk")(contract)

    columns = {"depot_ref": _one_bin(1, 50), "version_ref": _one_bin(1, 200)}
    bundle = _declare(fleet(tmp_path), {VISIT: columns}, change)
    path = bundle / "simulation.flux.yml"
    document = yaml.safe_load(path.read_text("utf-8"))
    document["extensions"][NAMESPACE]["bridges"] = [
        {"emit": VISIT, "relationships": ["depot_ref_link", "version_ref_link"]}
    ]
    path.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    return bundle


@pytest.mark.parametrize("make", [_onto_an_extension, _of_the_version_before, _sides_of_a_bridge])
def test_verify_says_nothing_of_bins_no_row_is_drawn_from(
    tmp_path: Path, make: Callable[[Path], Path]
) -> None:
    """Their declaration stays, so a run made before is right and is not told to plan again."""
    bundle, state = make(tmp_path), tmp_path / "state"
    layout = _run(bundle, state, "2")
    assert KEY not in load_recorded_plan(layout)
    verified = verify_module.verify(bundle, run_id=layout.run_id, state_dir=state)
    assert verified.success and "bins and no range" not in verified.stdout, verified.stderr


# -- a key that moves ------------------------------------------------------------------------------


def _version_key(tmp_path: Path) -> Link:
    """A visit names the version of a vehicle by the version's own key."""
    bundle = _declare(
        fleet(tmp_path),
        {VISIT: {"vehicle_id": _one_bin(1, 200)}},
        _visits_name(HISTORY, "vehicle_sk"),
    )
    return Link(bundle, VISIT, "vehicle_id", HISTORY, "vehicle_sk")


def _own_column_of_events(tmp_path: Path) -> Link:
    """A change event names a depot by a column its history does not have."""
    bundle = _declare(
        fleet(tmp_path),
        {EVENTS: {"workshop_id": _one_bin(1, 50)}},
        _with_link(EVENTS, "workshop_id", DEPOT, "depot_id"),
    )
    return Link(bundle, EVENTS, "workshop_id", DEPOT, "depot_id")


def _event_counted_from_one(tmp_path: Path) -> Link:
    """A visit names a change event by a key that declares nothing, so it counts the events from 1."""
    bundle = _declare(
        fleet(tmp_path),
        {VISIT: {"change_id": _one_bin(1, 200)}},
        _with_link(VISIT, "change_id", EVENTS, "event_id"),
    )
    path = bundle / "simulation.flux.yml"
    document = yaml.safe_load(path.read_text("utf-8"))
    emits = document["extensions"][NAMESPACE]["emits"]
    del emits[EVENTS]["fidelity"]["columns"]["event_id"]
    emits[EVENTS]["fidelity"]["properties"] = []
    path.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    return Link(bundle, VISIT, "change_id", EVENTS, "event_id")


def _floored_parent(tmp_path: Path) -> Link:
    """Tracked levels keep 20 of the 26 rows of the catalogue at a quarter."""
    levels = [str(level) for level in range(101, 121)]
    bundle = _declare(
        _catalogue_bundle(tmp_path, levels=levels, weights=dict.fromkeys(levels, "0.05")),
        {VISIT: {COLUMN: _one_bin(101, 126)}},
        _with_link(VISIT, COLUMN, CATALOGUE, COLUMN),
    )
    return Link(bundle, VISIT, COLUMN, CATALOGUE, COLUMN)


def _sized_by_conditions(tmp_path: Path) -> Link:
    """The parent declares no rows: the counts of its condition groups add up to them."""
    bundle = _bundle(tmp_path / "bundle", SHAPES["one bin"])
    path = bundle / "simulation.flux.yml"
    document = yaml.safe_load(path.read_text("utf-8"))
    namespace = document["extensions"][NAMESPACE]
    del namespace["emits"]["date_dim"]["rows"]
    namespace["conditions"] = {"date_dim": [{"values": {"d_year": "2026"}, "count": 365}]}
    path.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    return Link(bundle, "store_sales", "ss_sold_date_sk", "date_dim", "d_date_sk")


def _counted_by_conditions(tmp_path: Path) -> Link:
    """The same parent, whose key declares nothing and so counts those rows from 1."""
    link = _sized_by_conditions(tmp_path)
    path = link.bundle / "simulation.flux.yml"
    document = yaml.safe_load(path.read_text("utf-8"))
    emits = document["extensions"][NAMESPACE]["emits"]
    del emits["date_dim"]["fidelity"]["columns"]["d_date_sk"]
    emits["date_dim"]["fidelity"]["properties"] = []
    emits["store_sales"]["fidelity"]["columns"]["ss_sold_date_sk"] = _one_bin(1, 365)
    del emits["store_returns"]["fidelity"]["columns"]["sr_returned_date_sk"]
    path.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    return link


def _later_half(tmp_path: Path) -> Link:
    """The children name the second half of the parents only."""
    bundle = _bundle(tmp_path / "bundle", _one_bin(2461223, 2461406))
    return Link(bundle, "store_sales", "ss_sold_date_sk", "date_dim", "d_date_sk")


def _places(link: Link, state: Path, scale: str) -> List[float]:
    """Where each child lies among the parents, from 0 to 1, in a run that holds."""
    layout = _run(link.bundle, state, scale)
    parents = sorted(_values(layout, link.parent, link.key))
    children = [x for x in _values(layout, link.child, link.column) if x is not None]
    assert set(children) <= set(parents)
    verified = verify_module.verify(link.bundle, run_id=layout.run_id, state_dir=state)
    assert verified.success, verified.stderr
    return sorted(bisect_right(parents, value) / len(parents) for value in children)


def _distance(one: List[float], other: List[float]) -> float:
    """The largest gap between the two samples' distribution functions, over twentieths."""
    return max(
        abs(bisect_right(one, at / 20) / len(one) - bisect_right(other, at / 20) / len(other))
        for at in range(1, 20)
    )


@pytest.mark.parametrize(
    ("make", "smaller"),
    [
        (_version_key, "0.5"),
        (_own_column_of_events, "0.5"),
        (_event_counted_from_one, "0.5"),
        (_floored_parent, "0.25"),
        (_sized_by_conditions, "0.5"),
        (_counted_by_conditions, "0.5"),
        (_later_half, "0.5"),
    ],
)
def test_the_children_lie_among_the_parents_where_they_lie_at_scale_one(
    tmp_path: Path, make: Callable[[Path], Link], smaller: str
) -> None:
    link = make(tmp_path)
    whole = _places(link, tmp_path / "state-1", "1")
    for scale in (smaller, "2"):
        # At least 100 children a run: chance alone leaves about a tenth, a bin left behind a half.
        assert _distance(whole, _places(link, tmp_path / f"state-{scale}", scale)) < 0.2, scale


def test_a_run_whose_parent_kept_all_its_rows_left_nothing_behind(tmp_path: Path) -> None:
    """A history tracks every key of the catalogue, so a quarter keeps all 26 rows and their span."""
    bundle = _declare(
        _catalogue_bundle(tmp_path),
        {VISIT: {COLUMN: _one_bin(101, 126)}},
        _with_link(VISIT, COLUMN, CATALOGUE, COLUMN),
    )
    state = tmp_path / "state"
    layout = _run(bundle, state, "0.25")
    assert KEY not in load_recorded_plan(layout)
    assert len(_values(layout, CATALOGUE, COLUMN)) == 26
    # verify reads the kept rows from the plan, or it would tell a right run to plan again.
    verified = verify_module.verify(bundle, run_id=layout.run_id, state_dir=state)
    assert verified.success and "bins and no range" not in verified.stdout, verified.stderr


def test_a_foreign_key_a_counts_entry_is_given_is_named_only_where_the_key_moved(
    tmp_path: Path,
) -> None:
    bundle = _bundle(tmp_path / "bundle", SHAPES["one bin"])
    emits = resolve_all_emits(load_bundle(bundle), simulation_id="sim-store-star")
    (link,) = [held for held in emits[4].keys.relationships if held.name == "item"]
    assert (emits[4].expose_id, link.target) == ("store_returns", "item")
    # The returns are counted given the date of their sale, which references the dates.
    counted = replace(
        emits[4],
        keys=replace(
            emits[4].keys, relationships=(replace(link, name="sale", target="store_sales"),)
        ),
        extension={
            **emits[4].extension,
            "counts": [{"relationship": "sale", "given": "ss_sold_date_sk"}],
        },
    )
    held = (*emits[:4], counted)
    scaled = scale_emits(held, Decimal(2), {})
    named = ("store_sales", "ss_sold_date_sk", "date_dim")
    assert moved_bins(held, scaled, Decimal(2)).left == (named,)
    assert moved_bins(held, held, Decimal(2)).left == (), "every key stayed"
