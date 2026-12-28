# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``--scale`` on a foreign key, and on a key, that declares bins and no range.

``init`` writes such a foreign key over the span of its parent's key when the profile says nothing of
its values. The scale moved the parent's keys and left the bins: at 2 the children named the first
half of the parents, at 0.5 one parent took every value past the last, and ``verify`` passed. The
bundle is ``tests/fixtures/related-star``: ``store_sales.ss_sold_date_sk``, 4,000 rows, into
``date_dim``, whose key holds the 365 values 2461042 to 2461406.

* **The rows** are those of the same bundle with the range declared from the first edge to the last,
  on the same seed, at every scale, in one process, in several and in shares.
* **The parents** are all reached above 1, and none is favoured below it.
* **A recorded plan** without ``scaleBins`` is made again as it was, and ``verify`` says what it holds.
"""

from __future__ import annotations

import json
import re
import shutil
from collections import Counter
from dataclasses import replace
from decimal import Decimal
from importlib import import_module
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import pytest
import yaml

from flux_engine.cli._init import run_init
from flux_engine.core.digest import digest_of_document
from flux_engine.core.errors import FluxError
from flux_engine.core.kernels import KERNEL_V2
from flux_engine.seam.resolve import load_bundle, resolve_all_emits
from flux_engine.stages import _parallel as parallel
from flux_engine.stages import pipeline
from flux_engine.stages._scaled_bins import ScaledBins, _Grid, _moved, moved_bins
from flux_engine.stages.apply import load_recorded_plan, plan_scale_bins
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.scaling import scale_emits

from ._fleet import expose

apply_module = import_module("flux_engine.stages.apply")
plan_module = import_module("flux_engine.stages.plan")
replay_module = import_module("flux_engine.stages.replay")
scaled_bins_module = import_module("flux_engine.stages._scaled_bins")
verify_module = import_module("flux_engine.stages.verify")

pytestmark = pytest.mark.integration

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "related-star"
NAMESPACE = "com.agentics.flux/1"
KEY = "scaleBins"
LOW, HIGH = "2461042", "2461406"
#: The foreign key's bins, and what shares its rows over them.
SHAPES: Mapping[str, Dict[str, Any]] = {
    "one bin": {"bins": [LOW, HIGH], "binWeights": ["1"]},
    "two bins": {"bins": [LOW, "2461223", HIGH], "binWeights": ["0.3", "0.7"]},
    "four bins": {
        "bins": [LOW, "2461100", "2461200", "2461301", HIGH],
        "binWeights": ["0.1", "0.4", "0.2", "0.3"],
    },
}


def _bundle(
    where: Path,
    foreign: Mapping[str, Any],
    key: Optional[Mapping[str, Any]] = None,
    rows: Optional[int] = None,
) -> Path:
    """The star with ``ss_sold_date_sk`` declared as *foreign*; ``d_date_sk`` as *key* and ``date_dim``
    of *rows* rows when they are given."""
    shutil.copytree(FIXTURE, where)
    path = where / "simulation.flux.yml"
    document = yaml.safe_load(path.read_text("utf-8"))
    emits = document["extensions"][NAMESPACE]["emits"]
    emits["store_sales"]["fidelity"]["columns"]["ss_sold_date_sk"] = dict(foreign)
    if key is not None:
        block = emits["date_dim"]["fidelity"]
        block["columns"]["d_date_sk"] = dict(key)
        block["properties"] = []  # the one the fixture has reads the key's range
    if rows is not None:
        emits["date_dim"]["rows"] = rows
    path.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    return where


def _invoice_book(tmp_path: Path) -> Tuple[Path, Path]:
    """A bundle ``init`` wrote and its profile, which publishes neither the values of the foreign key
    ``invoice.account_id`` nor the invoices per account."""
    source = FIXTURE.parent / "invoice-book-init"
    document = json.loads((source / "profile.json").read_text("utf-8"))
    document["relationships"] = [
        link for link in document["relationships"] if link["child"]["table"] != "invoice"
    ]
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps(document), "utf-8")
    bundle = tmp_path / "bundle"
    written = run_init(
        str(bundle), contract=str(source / "invoice-book.fluid.yml"), profile=str(profile)
    )
    assert written.exit_code == 0, written.stderr
    return bundle, profile


def _with_range(shape: Mapping[str, Any]) -> Dict[str, Any]:
    return {**shape, "range": {"min": shape["bins"][0], "max": shape["bins"][-1]}}


def _stream(result: Any, expose_id: str = "store_sales") -> bytes:
    return bytes(result.emit(expose_id).writer.stream_bytes())


def _run(bundle: Path, state: Path, scale: str) -> RunLayout:
    planned = plan_module.plan(bundle, state_dir=state, kernel="0.2.0", stage=False, scale=scale)
    assert planned.success, planned.stderr
    applied = apply_module.apply(bundle, run_id=planned.artifacts["run_id"], state_dir=state)
    assert applied.success, applied.stderr
    return RunLayout.for_state_dir(state, planned.artifacts["run_id"])


def _values(layout: RunLayout, expose_id: str, column: str) -> List[Any]:
    names = json.loads(layout.seam_attestation_path(expose_id).read_text("utf-8"))["columns"]
    at = names.index(column)
    return [json.loads(line)[at] for line in layout.emit_path(expose_id).read_text().splitlines()]


# -- the rows --------------------------------------------------------------------------------------


@pytest.mark.parametrize("scale", ["0.5", "2", "5"])
@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_bins_alone_give_the_rows_the_same_bins_beside_a_range_give(
    tmp_path: Path, shape: str, scale: str
) -> None:
    alone = _bundle(tmp_path / "alone", SHAPES[shape])
    ranged = _bundle(tmp_path / "ranged", _with_range(SHAPES[shape]))
    factor = Decimal(scale)
    wanted = pipeline.execute(ranged, kernel=KERNEL_V2, scale=factor)
    # On the other bundle's seed, since the declaration is part of a run's own.
    found = pipeline.execute(alone, kernel=KERNEL_V2, scale=factor, common_draws_of=ranged)
    assert _stream(found) == _stream(wanted)
    assert set(found.moved_bins) == {"store_sales"} and not wanted.moved_bins


@pytest.mark.parametrize("scale", ["0.5", "2"])
def test_the_shares_of_a_scaled_run_joined_are_its_bytes(tmp_path: Path, scale: str) -> None:
    bundle = _bundle(tmp_path / "bundle", SHAPES["two bins"])
    factor = Decimal(scale)
    whole = pipeline.execute(bundle, kernel=KERNEL_V2, scale=factor)
    parts = [
        pipeline.execute(bundle, kernel=KERNEL_V2, scale=factor, shard=(i, 3)) for i in (1, 2, 3)
    ]
    assert b"".join(_stream(part) for part in parts) == _stream(whole)


@pytest.mark.slow
@pytest.mark.skipif(parallel.cpu_jobs() < 2, reason="one CPU: every emit stays in one process")
def test_worker_processes_make_the_same_bytes(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path / "bundle", SHAPES["two bins"])
    one, four = (
        pipeline.execute(bundle, kernel=KERNEL_V2, scale=Decimal(10), jobs=jobs) for jobs in (1, 4)
    )
    assert four.emit("store_sales").processes > 1
    assert _stream(four) == _stream(one)


# -- the parents -----------------------------------------------------------------------------------


def test_every_part_of_a_larger_parent_is_reached_and_none_is_favoured_in_a_smaller_one(
    tmp_path: Path,
) -> None:
    bundle = _bundle(tmp_path / "bundle", {**SHAPES["one bin"], "nullFraction": "0.04"})
    for scale, parents in (("2", 730), ("5", 1825), ("0.5", 183)):
        layout = _run(bundle, tmp_path / f"state-{scale}", scale)
        keys = sorted(_values(layout, "date_dim", "d_date_sk"))
        assert len(keys) == parents
        used = Counter(
            value
            for value in _values(layout, "store_sales", "ss_sold_date_sk")
            if value is not None
        )
        assert set(used) <= set(keys)
        # About eleven rows a parent: each tenth of the parents has near a tenth of them.
        total = sum(used.values())
        for part in range(10):
            held = keys[part * parents // 10 : (part + 1) * parents // 10]
            share = sum(used[key] for key in held) / total
            assert 0.07 < share < 0.13, (scale, part, share)
        assert max(used.values()) < 40
        assert load_recorded_plan(layout)[KEY] == "moved"


def test_a_bundle_init_wrote_spreads_the_children_at_each_scale_as_it_does_at_one(
    tmp_path: Path,
) -> None:
    """From a contract and a profile that says nothing of a foreign key: neither its values nor the
    children per parent. ``init`` then writes bins alone, over the span of the parent's key."""
    bundle, profile = _invoice_book(tmp_path)
    declared = yaml.safe_load((bundle / "simulation.flux.yml").read_text("utf-8"))["extensions"]
    held = declared[NAMESPACE]["emits"]["invoice"]["fidelity"]["columns"]["account_id"]
    assert "bins" in held and "range" not in held, "the declaration this test is about"

    def reached(scale: Optional[str]) -> float:
        result = pipeline.execute(
            bundle,
            kernel=KERNEL_V2,
            profile=profile,
            scale=None if scale is None else Decimal(scale),
        )
        parents = {json.loads(line)[_at(result, "account")] for line in _lines(result, "account")}
        used = Counter(
            json.loads(line)[_at(result, "invoice")] for line in _lines(result, "invoice")
        )
        assert set(used) <= parents
        # Four invoices an account: no account has more than a few times that at any scale.
        assert max(used.values()) < 20
        return len(used) / len(parents)

    whole = reached(None)
    assert whole > 0.95
    for scale in ("0.5", "2", "5"):
        assert abs(reached(scale) - whole) < 0.05, scale


def _lines(result: Any, expose_id: str) -> List[bytes]:
    return _stream(result, expose_id).splitlines()


def _at(result: Any, expose_id: str) -> int:
    """Where ``account_id`` stands in a row of *expose_id*."""
    names = [column.name for column in result.emit(expose_id).resolved.compile().columns]
    return names.index("account_id")


def test_the_draws_of_another_bundle_are_those_of_its_moved_bins(tmp_path: Path) -> None:
    base = _bundle(tmp_path / "base", SHAPES["one bin"])
    other = _bundle(tmp_path / "other", _with_range(SHAPES["one bin"]))
    own = pipeline.execute(base, kernel=KERNEL_V2, scale=Decimal(2))
    shared = pipeline.execute(other, kernel=KERNEL_V2, scale=Decimal(2), common_draws_of=base)
    assert shared.root.hex == own.root.hex


def test_a_contract_range_on_a_moved_column_is_not_checked_and_verify_says_so(
    tmp_path: Path,
) -> None:
    bundle = _bundle(tmp_path / "bundle", SHAPES["one bin"])
    contract = bundle / "store-star.fluid.yml"
    document = yaml.safe_load(contract.read_text("utf-8"))
    schema = expose(document, "store_sales")["contract"]["schema"]
    held = next(item for item in schema if item["name"] == "ss_sold_date_sk")
    held["validationRules"] = [{"type": "range", "constraint": f">= {LOW} and <= {HIGH}"}]
    contract.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    digest = digest_of_document(document, subject="contractDigest:retail.store_star").value
    path = bundle / "simulation.flux.yml"
    path.write_text(re.sub(r"sha256:[0-9a-f]{64}", digest, path.read_text("utf-8")), "utf-8")
    state = tmp_path / "state"
    layout = _run(bundle, state, "2")
    verified = verify_module.verify(bundle, run_id=layout.run_id, state_dir=state)
    assert verified.success, verified.stdout
    assert "store_sales.ss_sold_date_sk: not checked at --scale 2" in verified.stdout


@pytest.mark.parametrize("scale", ["0.5", "2"])
def test_a_foreign_key_a_counts_entry_is_given_stays_and_plan_and_verify_say_so(
    tmp_path: Path, scale: str
) -> None:
    """The entry lists its weights by the texts of the bins' edges: moved bins would refuse the plan."""
    bundle, profile = _invoice_book(tmp_path)
    path = bundle / "simulation.flux.yml"
    document = yaml.safe_load(path.read_text("utf-8"))
    namespace = document["extensions"][NAMESPACE]
    namespace["emits"]["invoice"]["fidelity"]["columns"]["account_id"] = {
        "bins": ["1", "150", "300"],
        "binWeights": ["0.5", "0.5"],
    }
    for register in ("parameters", "unused"):
        namespace.pop(register, None)
    (entry,) = namespace["counts"]
    entry.update(given="account_id", childrenGiven={"150": ["0.2", "0.2", "0.6"]})
    path.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    state = tmp_path / "state"
    planned = plan_module.plan(
        bundle, state_dir=state, kernel="0.2.0", stage=False, scale=scale, profile=profile
    )
    assert planned.success, planned.stderr
    assert KEY not in planned.artifacts["plan_document"]
    run_id = planned.artifacts["run_id"]
    applied = apply_module.apply(bundle, run_id=run_id, state_dir=state)
    assert applied.success, applied.stderr
    verified = verify_module.verify(bundle, run_id=run_id, state_dir=state)
    for said in (planned.stdout, verified.stdout):
        (note,) = [line for line in said.splitlines() if "bins and no range" in line]
        assert "invoice.account_id" in note and "counts entry is given it" in note


def test_a_key_past_the_most_rows_is_refused_by_the_name_of_its_table(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path / "bundle", SHAPES["one bin"], SHAPES["one bin"], rows=20_000)
    with pytest.raises(FluxError, match="FLX-3405.*expose 'date_dim': 20000 rows"):
        pipeline.execute(bundle, kernel=KERNEL_V2, scale=Decimal(1_000_000))


# -- the key ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("scale", ["1.5", "2", "10"])
def test_a_key_with_bins_alone_grows_where_they_no_longer_hold_its_rows(
    tmp_path: Path, scale: str
) -> None:
    """Such a plan was refused (``FLX-3403``); the foreign key follows the key that grew."""
    bundle = _bundle(tmp_path / "bundle", SHAPES["one bin"], SHAPES["one bin"])
    layout = _run(bundle, tmp_path / "state", scale)
    keys = _values(layout, "date_dim", "d_date_sk")
    rows = int(365 * Decimal(scale) + Decimal("0.5"))
    assert len(set(keys)) == len(keys) == rows and min(keys) == int(LOW)
    named = set(_values(layout, "store_sales", "ss_sold_date_sk"))
    assert named <= set(keys) and max(named) > int(LOW) + 0.9 * rows


def test_a_key_whose_bins_still_hold_its_rows_stays_and_so_does_what_references_it(
    tmp_path: Path,
) -> None:
    wide = {"bins": [LOW, "2471041"], "binWeights": ["1"]}
    bundle = _bundle(tmp_path / "bundle", wide, wide)
    for scale in ("0.5", "2"):
        made = pipeline.execute(bundle, kernel=KERNEL_V2, scale=Decimal(scale))
        kept = pipeline.execute(
            bundle, kernel=KERNEL_V2, scale=Decimal(scale), era=pipeline.PlanEra(scale_bins=False)
        )
        assert made.moved_bins == {} and _stream(made) == _stream(kept)


def test_a_key_whose_bins_do_not_hold_a_smaller_run_is_refused_as_declared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Below 1 a key never moves: its bins would only get narrower."""
    narrow = {"bins": [LOW, "2461051"], "binWeights": ["1"]}
    bundle = _bundle(tmp_path / "bundle", SHAPES["one bin"], narrow)
    seen: List[ScaledBins] = []
    monkeypatch.setattr(
        scaled_bins_module,
        "moved_bins",
        lambda *run: seen.append(moved_bins(*run)) or seen[-1],
    )
    with pytest.raises(FluxError, match="FLX-3403"):
        pipeline.execute(bundle, kernel=KERNEL_V2, scale=Decimal("0.5"))
    assert seen == [ScaledBins()]


# -- bins a smaller scale has no room for ------------------------------------------------------------


WHOLE = _Grid(Decimal(1), True)
SPAN = (Decimal(1), Decimal(101))


@pytest.mark.unit
@pytest.mark.parametrize(
    "bins",
    [
        ["1", "2", "5", "11", "101"],  # the first three edges fall on 1
        ["1", "11", "12", "13", "101"],  # the second, third and fourth fall on 2
    ],
)
def test_bins_that_meet_are_merged_with_their_weights(bins: List[str]) -> None:
    declared = {
        "bins": bins,
        "binWeights": ["0.1", "0.2", "0.3", "0.4"],
        "nullFraction": "0.1",
    }
    assert _moved(declared, SPAN, (Decimal(1), Decimal(10)), Decimal("0.1"), WHOLE) == {
        "bins": ["1", "2", "10"],
        "binWeights": ["0.6", "0.4"],
        "nullFraction": "0.1",
    }


@pytest.mark.unit
@pytest.mark.parametrize(
    ("bins", "kept", "weights"),
    [
        # A heavy bin of few values stays where it is: its weight is not spread over a wide one.
        (["1", "50", "52", "101"], ["1", "6", "7", "10"], ["0.1", "0.8", "0.1"]),
        (["1", "3", "52", "101"], ["1", "2", "6", "10"], ["0.1", "0.8", "0.1"]),
        (["1", "52", "99", "101"], ["1", "6", "9", "10"], ["0.1", "0.8", "0.1"]),
        (["1", "52", "102", "104"], ["1", "6", "10", "11"], ["0.1", "0.8", "0.1"]),
        (["41", "43", "44", "45"], ["5", "6"], ["1.0"]),
    ],
)
def test_a_bin_whose_edges_meet_keeps_its_place(
    bins: List[str], kept: List[str], weights: List[str]
) -> None:
    declared = {"bins": bins, "binWeights": ["0.1", "0.8", "0.1"]}
    moved = _moved(declared, SPAN, (Decimal(1), Decimal(10)), Decimal("0.1"), WHOLE)
    assert moved == {"bins": kept, "binWeights": weights}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("bins", "end", "kept"),
    [
        (["1", "101"], "1", None),  # the parent holds one key
        (["41", "44"], "10", ["5", "6"]),
        (["99", "101"], "10", ["9", "10"]),
    ],
)
def test_bins_that_fall_on_one_value_keep_their_place(
    bins: List[str], end: str, kept: Optional[List[str]]
) -> None:
    declared = {"bins": bins, "binWeights": ["1"], "nullFraction": "0.1"}
    scale = Decimal("0.001") if kept is None else Decimal("0.1")
    wanted = {"bins": kept, "binWeights": ["1"]} if kept else {}
    moved = _moved(declared, SPAN, (Decimal(1), Decimal(end)), scale, WHOLE)
    assert moved == {**wanted, "nullFraction": "0.1"}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("bins", "low", "last", "scale", "kept"),
    [
        (["7", "8"], 7, 9, "3", ["7", "9"]),
        (["1", "2"], 1, 10, "10", ["1", "10"]),
        (["6", "9"], 7, 13, "7", ["7", "13"]),
    ],
)
def test_the_bins_over_a_parent_of_one_key_lie_over_all_its_keys(
    bins: List[str], low: int, last: int, scale: str, kept: List[str]
) -> None:
    """Every row named the one key, whatever the bins, so no key of the larger parent is favoured."""
    declared = {"bins": bins, "binWeights": ["1"]}
    before, after = (Decimal(low), Decimal(low)), (Decimal(low), Decimal(last))
    moved = _moved(declared, before, after, Decimal(scale), WHOLE)
    assert moved == {"bins": kept, "binWeights": ["1"]}


@pytest.mark.unit
def test_edges_move_by_the_scale_and_not_by_the_rounded_ends() -> None:
    """An eighth of 100 values is 13: the edge at 44 goes to 1 + 43 / 8, as it does beside a range, and
    not to 1 + 43 * 13 / 100."""
    declared = {"bins": ["1", "44", "100"], "binWeights": ["0.5", "0.5"]}
    before, after = (Decimal(1), Decimal(100)), (Decimal(1), Decimal(13))
    assert _moved(declared, before, after, Decimal("0.125"), WHOLE)["bins"] == ["1", "6", "13"]


@pytest.mark.unit
def test_edges_keep_their_place_in_a_span_that_moved_otherwise_than_by_the_scale() -> None:
    declared = {"bins": ["1", "26", "51", "101", "120"], "binWeights": ["0.1", "0.2", "0.3", "0.4"]}
    # 100 of 101 values are 200 of 202: a span that begins and grows elsewhere, as a floor leaves one.
    moved = _moved(declared, SPAN, (Decimal(501), Decimal(702)), Decimal("0.1"), WHOLE)
    assert moved["bins"] == ["501", "551", "601", "702", "739"]
    cents = _Grid(Decimal("0.01"), False)
    moved = _moved(declared, SPAN, (Decimal(1), Decimal("34.33")), Decimal("0.1"), cents)
    assert moved["bins"] == ["1.00", "9.33", "17.67", "34.33", "40.66"]


def test_a_scale_that_leaves_the_parent_one_row_still_runs(tmp_path: Path) -> None:
    three = [LOW, str(int(LOW) + 2)]
    foreign = {"bins": three, "binWeights": ["1"]}
    key = {"range": {"min": three[0], "max": three[1]}}
    bundle = _bundle(tmp_path / "bundle", foreign, key, rows=3)
    layout = _run(bundle, tmp_path / "state", "0.3")
    (key,) = _values(layout, "date_dim", "d_date_sk")
    assert set(_values(layout, "store_sales", "ss_sold_date_sk")) == {key}


def _keyed(*keys: Tuple[str, ...]) -> Callable[[Any], Any]:
    return lambda held: replace(held, keys=keys, instant_keys=())


def _linked(**change: Any) -> Callable[[Any], Any]:
    """The relationship of the sales to the dates with *change*."""

    def of(held: Any) -> Any:
        links = tuple(
            replace(link, **change) if link.target == "date_dim" else link
            for link in held.relationships
        )
        return replace(_keyed(("ss_ticket_number",))(held), relationships=links)

    return of


def _also_wider(held: Any) -> Any:
    """The relationship to the dates, and a wider one that sets the same column."""
    (link,) = [link for link in held.relationships if link.target == "date_dim"]
    columns = {
        "from_columns": ("ss_sold_date_sk", "ss_quantity"),
        "to_columns": ("d_date_sk", "d_year"),
    }
    wider = replace(link, name="wider", **columns)
    return replace(_keyed(("ss_ticket_number",))(held), relationships=(*held.relationships, wider))


@pytest.mark.parametrize(
    ("change", "moves"),
    [
        (_keyed(("ss_ticket_number",)), True),
        (_keyed(("ss_sold_date_sk", "ss_ticket_number")), False),
        (_keyed(("ss_sold_date_sk", "ss_ticket_number"), ("ss_ticket_number",)), True),
        (_linked(cardinality="one_to_one"), False),
        (_also_wider, False),
    ],
)
def test_a_foreign_key_moves_only_where_its_rows_are_drawn_from_its_bins(
    tmp_path: Path, change: Callable[[Any], Any], moves: bool
) -> None:
    """A key of several columns, unless it holds a smaller one, a link to each parent once and a wider
    relationship give the column its values."""
    bundle = _bundle(tmp_path / "bundle", SHAPES["one bin"])
    emits = [
        replace(emit, keys=change(emit.keys)) if emit.expose_id == "store_sales" else emit
        for emit in resolve_all_emits(load_bundle(bundle), simulation_id="sim-store-star")
    ]
    moved = moved_bins(emits, scale_emits(emits, Decimal(2), {}), Decimal(2)).moved
    assert ("ss_sold_date_sk" in moved.get("store_sales", {})) is moves


# -- what stays as it was ----------------------------------------------------------------------------


def test_a_plan_with_nothing_to_move_says_nothing(tmp_path: Path) -> None:
    ranged = _bundle(tmp_path / "ranged", _with_range(SHAPES["two bins"]))
    alone = _bundle(tmp_path / "alone", SHAPES["two bins"])
    for bundle, scale in ((ranged, "2"), (alone, "1"), (alone, None)):
        state = tmp_path / f"state-{bundle.name}-{scale}"
        planned = plan_module.plan(
            bundle, state_dir=state, kernel="0.2.0", stage=False, scale=scale
        )
        assert planned.success, planned.stderr
        assert KEY not in planned.artifacts["plan_document"]


def test_a_recorded_plan_without_the_key_is_made_again_as_it_was_and_verify_says_what_it_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _bundle(tmp_path / "bundle", SHAPES["one bin"])
    state = tmp_path / "state"
    with monkeypatch.context() as older:
        older.setattr(scaled_bins_module, "moved_bins", lambda *_: ScaledBins())
        layout = _run(bundle, state, "2")
    assert KEY not in load_recorded_plan(layout)
    before = layout.emit_path("store_sales").read_bytes()
    assert max(_values(layout, "store_sales", "ss_sold_date_sk")) <= int(HIGH), "the first half"
    applied = apply_module.apply(bundle, run_id=layout.run_id, state_dir=state)
    assert applied.success, applied.stderr
    digest = applied.artifacts["run_digest"]
    for jobs in (1, 4):
        again = replay_module.replay(
            bundle, run_id=layout.run_id, assert_digest=digest, state_dir=state, jobs=jobs
        )
        assert again.success, again.stderr
    assert layout.emit_path("store_sales").read_bytes() == before
    verified = verify_module.verify(bundle, run_id=layout.run_id, state_dir=state)
    assert verified.success, verified.stderr
    (note,) = [line for line in verified.stdout.splitlines() if "bins and no range" in line]
    assert "store_sales.ss_sold_date_sk" in note and "--scale 2" in note and "date_dim" in note
    fresh = verify_module.verify(
        bundle, run_id=_run(bundle, tmp_path / "new", "2").run_id, state_dir=tmp_path / "new"
    )
    assert fresh.success and "bins and no range" not in fresh.stdout


@pytest.mark.unit
def test_only_the_value_a_plan_writes_is_read() -> None:
    assert plan_scale_bins({}) is False and plan_scale_bins({KEY: "moved"}) is True
    for value in ("other", True, None, 1):
        with pytest.raises(FluxError, match=KEY):
            plan_scale_bins({KEY: value})


@pytest.mark.unit
def test_no_scale_moves_nothing() -> None:
    assert moved_bins((), (), None) == moved_bins((), (), Decimal(1)) == ScaledBins()
