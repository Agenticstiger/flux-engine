# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A clone whose population grows: its rows, its checkpoints, what verify calls an arrival, and what is refused.

The small continuable fleet of ``tests/clone/_recorded.py`` with new vehicles at a declared rate
(:func:`~tests.clone._recorded.gains`). The candidates and the first steps are worked out again by
``tests/clone/_reference.py``.
"""

from __future__ import annotations

import json
import shutil
from collections import Counter
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

import pytest

from flux_engine.cli.commands.clone import _verify_text
from flux_engine.clone import (
    Arrival,
    CloneExportError,
    clone_status,
    export_clone,
    fork_clone,
    replay_clone,
    resume_clone,
    start_clone,
    step_clone,
    verify_clone,
)
from flux_engine.clone import arrivals as arrivals_mod
from flux_engine.clone import verify as verify_mod
from flux_engine.clone.directory import CloneDirectory
from flux_engine.clone.run import add_entry
from flux_engine.core.errors import FluxError
from flux_engine.stages.layout import RunLayout
from tests.clone import _reference as ref
from tests.clone._recorded import (
    EVENTS,
    HISTORY,
    Recorded,
    build,
    chained,
    gains,
    prepare,
    second_events_emit,
    timestamp_chain,
)
from tests.clone.test_checkpoint import _body_lines, _header, _receipt, _rewrite
from tests.clone.test_export_keys import _recorded
from tests.clone.test_run import _world_of
from tests.kernel2 import reference as k2
from tests.stages._fleet import NAMESPACE, VISIT, plan_module

pytestmark = pytest.mark.integration

DAY_MS = 86_400_000
TICKS = 30
E = 60
MODELS = {"sedan": Decimal("0.5"), "van": Decimal("0.3"), "truck": Decimal("0.2")}
FINAL = {"mode": "finalVersion", "share": "0.25", "column": "model", "value": "scrapped"}
LAG = {"bins": ["0", "3", "9"], "binWeights": ["0.5", "0.5"]}


def _edits(*changes: Optional[Callable[[Dict[str, Any]], None]], **options: Any) -> Dict[str, Any]:
    """:func:`gains` with *changes* made to the Simulation after it, and other options of ``build``."""
    found = gains(**{k: options.pop(k) for k in ("per_day",) if k in options})
    found["simulation"] = chained(found["simulation"], *changes)
    return {**found, **options}


def _lagged(document: Dict[str, Any]) -> None:
    document["extensions"][NAMESPACE]["events"][0]["lag"] = LAG


def _ends(document: Dict[str, Any]) -> None:
    entry = document["extensions"][NAMESPACE]["continuation"]["histories"][0]
    entry["end"] = {"hazardPerYear": "2"}


def _opened(**keys: Any) -> Callable[[Dict[str, Any]], None]:
    def change(document: Dict[str, Any]) -> None:
        document["fluxVersion"] = "0.6.1"
        document["spec"]["clone"] = {
            "streams": [EVENTS],
            "open": {f"{HISTORY}.{path}": bound for path, bound in keys.items()},
        }

    return change


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"), **gains())


@pytest.fixture(scope="module")
def lagged(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("lagged"), **_edits(_lagged))


def _start(held: Recorded, where: Path, **options: Any) -> Any:
    return start_clone(
        held.bundle, run_id=held.run_id, state_dir=held.state, clone_dir=where, **options
    )


@pytest.fixture(scope="module")
def clone(recorded: Recorded, tmp_path_factory: pytest.TempPathFactory) -> Path:
    where = tmp_path_factory.mktemp("clone") / "clone"
    _start(recorded, where, ticks=TICKS)
    return where


def _rows(where: Path) -> List[Dict[str, Any]]:
    """The rows of the clone's stream, in order, by column name."""
    source = json.loads((where / "source.json").read_text("utf-8"))
    layout = RunLayout.for_state_dir(Path(source["stateDir"]), source["runId"])
    names = json.loads(layout.seam_attestation_path(EVENTS).read_text("utf-8"))["columns"]
    with CloneDirectory.open(where) as directory:
        data = b"".join(
            directory.read_stream_tick(EVENTS, k, limit=1 << 26) or b""
            for k in range(1, directory.committed_tick() + 1)
        )
    return [dict(zip(names, json.loads(line), strict=True)) for line in data.splitlines()]


# -- the rows ---------------------------------------------------------------------------------------


def test_each_new_entity_has_one_c_with_nothing_before_it_and_comes_first(
    recorded: Recorded, clone: Path
) -> None:
    found = _rows(clone)
    genesis = {row["vehicle_id"] for row in _recorded(recorded)}
    first: Dict[int, Dict[str, Any]] = {}
    for row in found:
        first.setdefault(row["vehicle_id"], row)
    came = {entity: row for entity, row in first.items() if entity not in genesis}
    assert len(came) > 10
    assert all(row["op"] == "c" and row["before_model"] is None for row in came.values())
    counts = Counter(row["vehicle_id"] for row in found if row["op"] == "c")
    assert counts == {entity: 1 for entity in came}
    assert any(row["op"] == "u" and row["vehicle_id"] in came for row in found)


def test_the_new_entities_are_the_second_evaluators(recorded: Recorded, clone: Path) -> None:
    stream = _world_of(recorded).streams[0]
    cont = stream.cont
    spec = {
        "kind": "DATE",
        "until": cont.horizon,
        "length": {
            "bins": list(cont.entry.length.edges),
            "binWeights": list(cont.entry.length.weights),
        },
        "tracked": [
            {"column": t.column, "transitions": {level: dict(row) for level, row in t.transitions}}
            for t in cont.entry.tracked
        ],
        "end": None,
        "chain": "nextStart",
    }
    rule = {"dwell": {"mean": "20", "open": "0.1"}, "arrivals": {"perDay": "0.8"}}
    held = ref.Reference(cont.root.digest, cont.sim_id, HISTORY, spec, rule)
    through = cont.horizon + TICKS
    wanted = []
    for item in held.candidates(through):
        levels = held.first_levels(item["candidate"], [MODELS])
        state = {
            "entity": E + item["candidate"],
            "version": 0,
            "start": item["start"],
            "levels": levels,
            "arrives": True,
        }
        before = None
        for step in held.steps(state, 50):
            if step["start"] <= through:
                op = "c" if step["kind"] == "arrive" else "u"
                wanted.append((step["start"], E + item["candidate"], op, before, *step["levels"]))
            before = step["levels"][0]
    found = [
        (
            _day(row["changed_at"]),
            row["vehicle_id"] - 1,
            row["op"],
            row["before_model"],
            row["after_model"],
        )
        for row in _rows(clone)
        if row["vehicle_id"] > E
    ]
    assert found == sorted(wanted, key=lambda one: one[:2])


def _day(text: str) -> int:
    from datetime import date

    return date.fromisoformat(text).toordinal() - date(1970, 1, 1).toordinal()


def test_a_new_entity_hangs_under_a_parent_that_exists_and_keeps_it(
    recorded: Recorded, clone: Path
) -> None:
    taken = {row["depot_id"] for row in _recorded(recorded)}
    held: Dict[int, set] = {}
    for row in _rows(clone):
        if row["vehicle_id"] > E:
            held.setdefault(row["vehicle_id"], set()).add((row["depot_id"], row["commissioned_on"]))
    assert all(len(found) == 1 for found in held.values())
    parents = {depot for found in held.values() for depot, _ in found}
    assert parents <= taken and len(parents) > 3


def test_a_new_entitys_row_is_drawn_at_row_n_plus_m_and_its_parent_is_the_picked_entitys(
    recorded: Recorded,
) -> None:
    """The cell of ``status``, the key and the depot of 60 candidates, worked out from the seed by the second evaluator."""
    stream = _world_of(recorded).streams[0]
    cont, rows_of = stream.cont, stream.arrival_rows
    assert rows_of is not None
    history = _recorded(recorded)
    depots = {row["vehicle_id"]: row["depot_id"] for row in history}
    root, names = cont.root.digest, [item.column.name for item in stream.history_plan.columns]
    key = ref.stream_key(root, ("sim", cont.sim_id, "gen", HISTORY, "row", 0, "status"), (5,))
    weights = {"active": Decimal("0.8"), "retired": Decimal("0.2")}
    seen = set()
    for candidate in range(60):
        row = dict(zip(names, rows_of.row(Arrival(candidate, cont.horizon + 1)), strict=True))
        cell = k2.philox_block((len(history) + candidate, 0, 0, 0), key)[0] >> 11
        picked = ref.arrive_draw(root, cont.sim_id, HISTORY, candidate, 2) * E // ref.TWO_53
        assert row["status"] == k2.categorical(cell, weights)
        assert row["vehicle_id"] == E + candidate + 1
        assert row["depot_id"] == depots[picked + 1]
        seen.add(row["status"])
    assert seen == set(weights)


def test_parents_keep_the_shares_genesis_gave_them(recorded: Recorded) -> None:
    """2,000 candidates over the depots: each depot's count within 4 standard deviations of its share."""
    stream = _world_of(recorded).streams[0]
    rows_of = stream.arrival_rows
    assert rows_of is not None
    driver = stream.history_plan.relations.driver("depot_id")
    layout = rows_of._reader._history_of(verify_owner(stream), driver)
    share = Counter(layout.parent_of_entity(entity) for entity in range(E))
    found = Counter(rows_of.parent_of(candidate, driver) for candidate in range(2000))
    assert set(found) <= set(share)
    for parent, entities in share.items():
        p = entities / E
        assert abs(found[parent] - 2000 * p) <= 4 * (2000 * p * (1 - p)) ** 0.5


def verify_owner(stream: Any) -> Any:
    from flux_engine.generator.relations import owner_of

    return owner_of(stream.history_plan)


def test_a_clones_count_follows_the_declared_rate(tmp_path: Path) -> None:
    """A year of daily ticks at 8 a day: 2,920 expected, 4 standard deviations of a Poisson count allowed."""
    held = build(tmp_path, **gains("8"))
    world = _world_of(held)
    stream = world.streams[0]
    came = 0
    for tick in range(1, 366):
        came += sum(
            1 for event in stream.events_through(world.g_ms + tick * DAY_MS) if event.op == "c"
        )
    assert abs(came - 2920) <= 4 * 2920**0.5, came


# -- the head holds ---------------------------------------------------------------------------------


def test_the_head_is_the_same_for_one_run_and_steps_and_every_resume(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    whole = clone_status(clone)
    _start(recorded, tmp_path / "steps", ticks=1)
    for ticks in (1, 1, 1, 1, 2, 9, TICKS - 16):
        report = step_clone(tmp_path / "steps", ticks=ticks)
        assert report.regenerated == 0
    assert report.head == whole.head
    assert resume_clone(tmp_path / "steps", ticks=0, from_genesis=True).head == whole.head
    assert (
        replay_clone(
            recorded.bundle,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            through=TICKS,
            assert_head=whole.head,
        )
        == whole.head
    )


def test_the_rows_are_the_same_at_any_tick_size(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    _start(recorded, tmp_path / "hours", ticks=TICKS * 4, tick_ms=DAY_MS // 4)
    assert _rows(tmp_path / "hours") == _rows(clone)


def test_two_streams_of_one_history_gain_the_same_entities_and_count_them_once(
    tmp_path: Path,
) -> None:
    options, second = gains(), second_events_emit("vehicle_change_too")
    held = build(
        tmp_path,
        simulation=chained(options["simulation"], second["simulation"]),
        contract=chained(options["contract"], second["contract"]),
        **{k: v for k, v in options.items() if k not in ("simulation", "contract")},
    )
    where = tmp_path / "clone"
    _start(held, where, ticks=TICKS)
    world = _world_of(held)
    for tick in range(1, TICKS + 1):
        world.step(tick)
    first, other = world.streams
    assert first.arrivals is other.arrivals and len(first.arrived) > 10
    assert first.arrived == other.arrived
    once = first.arrivals.count_through(world.g_ms + TICKS * DAY_MS)
    assert _header(where, _receipt(where)[-1])["arrivalCursor"] == once > 10
    assert verify_clone(where).ok and verify_clone(where, from_checkpoint=True).ok


def _text_key(document: Dict[str, Any]) -> None:
    for item in document["exposes"]:
        for column in item["contract"]["schema"]:
            if column["name"] == "vehicle_id":
                column["type"] = "STRING"


def test_an_entity_past_the_room_of_its_key_stops_the_clone_at_the_tick_it_comes(
    tmp_path: Path,
) -> None:
    """The events emit writes no ``c``, so the first event of that entity would be days later."""

    def two_hex_digits(document: Dict[str, Any]) -> None:
        flux = document["extensions"][NAMESPACE]
        for name in (HISTORY, EVENTS, VISIT):
            flux["emits"][name]["fidelity"]["columns"]["vehicle_id"] = {"identifierLength": 2}
        flux["events"][0]["on"] = ["u", "d"]

    options = _edits(two_hex_digits, per_day="60")
    options["contract"] = chained(options["contract"], _text_key)
    held = build(tmp_path, **options)
    stream = _world_of(held).streams[0]
    assert stream.arrivals is not None
    stream.arrivals.draw_through(stream.cont.horizon + TICKS)
    first = next(a for a in stream.arrivals.accepted if a.candidate >= 16**2 - E)
    with pytest.raises(FluxError, match="holds 256 values") as refused:
        _start(held, tmp_path / "clone", ticks=TICKS)
    assert refused.value.code.code == "FLX-3403"
    assert clone_status(tmp_path / "clone").tick == first.start - stream.cont.horizon - 1 > 0
    assert verify_clone(tmp_path / "clone").ok


def test_a_text_key_and_a_day_before_chain_gain_entities_and_verify(tmp_path: Path) -> None:
    options = gains()
    options["contract"] = chained(options["contract"], _text_key)
    options["history"] = {**options.get("history", {}), "chain": "dayBefore"}
    held = build(tmp_path, **options)
    _start(held, tmp_path / "days", ticks=TICKS)
    _start(held, tmp_path / "hours", ticks=TICKS * 4, tick_ms=DAY_MS // 4)
    found = _rows(tmp_path / "days")
    assert _rows(tmp_path / "hours") == found
    new = [row["vehicle_id"] for row in found if row["op"] == "c"]
    assert len(set(new)) == len(new) > 10
    assert not set(new) & {row["vehicle_id"] for row in _recorded(held)}
    assert verify_clone(tmp_path / "days").ok
    assert resume_clone(tmp_path / "days", ticks=0, from_genesis=True).tick == TICKS


def test_a_tick_that_expects_too_many_new_entities_is_refused_before_it_starts(
    tmp_path: Path,
) -> None:
    held = build(tmp_path, **gains("900000"))
    with pytest.raises(FluxError, match="more than 1000000 in a tick") as refused:
        _start(held, tmp_path / "clone", ticks=1, tick_ms=2 * DAY_MS)
    assert refused.value.code.code == "FLX-3406"


def test_a_clone_holds_no_candidate_behind_its_tick(
    recorded: Recorded, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(arrivals_mod, "_FIRST_CHUNK", 1)
    monkeypatch.setattr(arrivals_mod, "_LARGEST_CHUNK", 1)
    world = _world_of(recorded)
    for tick in range(1, TICKS + 1):
        world.step(tick)
    (stream,) = world.streams
    assert len(stream.arrived) > 10 and len(stream.arrivals._held) <= 2


def test_an_arrival_that_waits_on_its_lag_resumes_as_one_run(
    lagged: Recorded, tmp_path: Path
) -> None:
    """Restored from the checkpoint body of every tick in turn, a world makes the leaves of one run."""
    whole, split, last = _world_of(lagged), _world_of(lagged), 20
    leaves, saved = {}, {}
    for tick in range(1, last + 1):
        leaves[tick] = whole.step(tick)[1]
        saved[tick] = (whole.rows(), list(whole.snapshot()))
    waiting = [
        tick
        for tick, (_, lines) in saved.items()
        if any(line.cursor["steps"].get("arriving") for line in lines)
    ]
    assert waiting, "no checkpoint holds an arrival waiting on its lag"
    for tick in range(1, last):
        split.restore(*saved[tick], tick)
        assert list(split.snapshot()) == saved[tick][1]
        assert [split.step(k)[1] for k in range(tick + 1, last + 1)] == [
            leaves[k] for k in range(tick + 1, last + 1)
        ], tick
    # And once through the files, at a tick where an arrival waits.
    where = tmp_path / "clone"
    _start(lagged, where, ticks=waiting[0])
    assert any(
        line["cursor"]["steps"].get("arriving") for line in _body_lines(where, _receipt(where)[-1])
    )
    step_clone(where, ticks=last - waiting[0])
    with CloneDirectory.open(where) as directory:
        assert directory.leaves()[1:] == [leaves[k] for k in range(1, last + 1)]
    assert verify_clone(where).ok


@pytest.mark.parametrize("tick_ms", [DAY_MS, DAY_MS // 3])
def test_a_timestamp_chain_with_seasons_gains_entities_and_verifies(
    tmp_path: Path, tick_ms: int
) -> None:
    edits, chain = gains("30", dayOfWeek=["1"] * 5 + ["0"] * 2), timestamp_chain()
    held = build(
        tmp_path,
        **{
            **edits,
            "simulation": chained(edits["simulation"], chain["simulation"]),
            "contract": chained(edits["contract"], chain["contract"]),
        },
    )
    ticks = 10 * DAY_MS // tick_ms
    _start(held, tmp_path / "clone", ticks=ticks - 3, tick_ms=tick_ms)
    step_clone(tmp_path / "clone", ticks=3)
    came = [row["changed_at"] for row in _rows(tmp_path / "clone") if row["op"] == "c"]
    assert len(came) > 100
    from datetime import date

    assert {date.fromisoformat(day[:10]).weekday() for day in came} <= set(range(5))
    assert verify_clone(tmp_path / "clone").ok


def test_entries_apply_to_new_entities_and_a_resume_keeps_the_head(tmp_path: Path) -> None:
    """An entry on the dwell and one on the hazard, with a lag that holds arrivals past the tick they are in."""
    open_to = {"times": ["0.5", "20"], "by": ["model"]}
    levels = {**{level: str(weight) for level, weight in MODELS.items()}, "scrapped": "0"}
    held = build(
        tmp_path,
        **_edits(
            _ends,
            _lagged,
            _opened(**{"end.hazardPerYear": open_to, "dwell.rate": open_to}),
            per_day="3",
            end=FINAL,
            columns={"model": {"levels": levels}},
        ),
    )
    where, waited = tmp_path / "clone", 0
    _start(held, where, ticks=8)
    for path, value in (("dwell.rate", 6_000), ("end.hazardPerYear", 20_000)):
        verdict = add_entry(where, f"{HISTORY}.{path}", {"model": "van"}, value).verdict
        assert verdict.status == "accepted", verdict.reason
        waited += sum(
            "arriving" in line["cursor"]["steps"]
            for line in _body_lines(where, _receipt(where)[-1])
        )
        step_clone(where, ticks=4)
    step_clone(where, ticks=12)
    assert waited, "no arrival waited while an entry was added"
    assert any(row["op"] == "d" and row["vehicle_id"] > E for row in _rows(where))
    head = clone_status(where).head
    assert resume_clone(where, ticks=0, from_genesis=True).head == head
    assert verify_clone(where).ok


# -- checkpoints ------------------------------------------------------------------------------------


def test_the_header_counts_the_candidates_by_the_tick(recorded: Recorded, clone: Path) -> None:
    world = _world_of(recorded)
    assert _header(clone, _receipt(clone)[-1])["arrivalCursor"] == world.arrival_cursor(TICKS) > 10
    genesis = _receipt(clone)[0]
    assert genesis.tick == 0 and _header(clone, genesis)["arrivalCursor"] == 0
    assert len(_body_lines(clone, _receipt(clone)[-1])) == world.entities_by(TICKS) > E


def _newest(found: List[Dict[str, Any]]) -> Dict[str, Any]:
    return max(found, key=lambda line: int(line["entity"]))


def _a_day_early(line: Dict[str, Any]) -> None:
    steps = line["cursor"]["steps"]
    assert int(steps["version"]) == 0, "its origin is its arrival's start"
    steps["origin"] = str(int(steps["origin"]) - 1)


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"header": lambda d: d.update(arrivalCursor=0)}, "arrivalCursor"),
        ({"header": lambda d: d.update(arrivalCursor=d["arrivalCursor"] + 1)}, "arrivalCursor"),
        ({"lines": lambda found: found.remove(_newest(found))}, "does not name its entities"),
        (
            {"lines": lambda found: _newest(found)["cursor"]["steps"].update(origin="20453")},
            "its arrival is not the one",
        ),
        ({"lines": lambda found: _a_day_early(_newest(found))}, "its arrival is not the one"),
        (
            {
                "lines": lambda found: _newest(found)["cursor"]["steps"].update(
                    arriving=True, version=0, changeAt=None
                )
            },
            "its arrival is not the one",
        ),
        (
            {
                "lines": lambda found: found[0]["cursor"]["steps"].update(
                    arriving=True, version=0, changeAt=None
                )
            },
            "its arrival is not the one",
        ),
    ],
    ids=[
        "no cursor",
        "one more",
        "one entity less",
        "too early",
        "a day too early",
        "arrives again",
        "a genesis one",
    ],
)
def test_a_checkpoint_whose_arrivals_are_not_the_seeds_is_refused(
    clone: Path, tmp_path: Path, change: Dict[str, Any], said: str
) -> None:
    where = tmp_path / "clone"
    shutil.copytree(clone, where)
    _rewrite(where, tick=TICKS, **change)
    with pytest.raises(FluxError) as refused:
        step_clone(where, ticks=1)
    assert refused.value.code.code == "FLX-3409" and said in str(refused.value)
    honest = shutil.copytree(clone, tmp_path / "honest")
    wanted = step_clone(honest, ticks=1).head
    assert resume_clone(where, ticks=1, from_genesis=True).head == wanted


def test_a_fork_carries_the_new_entities_on(clone: Path, tmp_path: Path) -> None:
    fork_clone(clone, clone_dir_new=tmp_path / "fork", at=TICKS - 5)
    report = resume_clone(tmp_path / "fork", ticks=5)
    assert report.regenerated == 0 and report.head == clone_status(clone).head


# -- what verify calls an arrival -------------------------------------------------------------------


def test_a_clone_that_gains_entities_verifies_in_full_and_from_a_checkpoint(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    report = verify_clone(clone)
    assert report.ok and len(report.windows) == 5
    unchecked = [*verify_mod.NOT_YET_CHECKED, verify_mod.ENDS_OF_NEW_ENTITIES]
    assert report.as_document()["notYetChecked"] == unchecked
    assert "not yet checked: " + "; ".join(unchecked) in _verify_text(report).splitlines()
    # Two arrivals of one day, taken up before the checkpoint, must keep an ordinal each.
    where = tmp_path / "clone"
    _start(recorded, where, ticks=20)
    step_clone(where, ticks=15)
    tail = verify_clone(where, from_checkpoint=True)
    assert tail.from_checkpoint is not None and tail.ok, tail.order
    assert _newcomers_in(where, after=20), "the tail holds no row of an entity that came before it"


def test_a_lawful_clone_that_gains_entities_raises_no_alarm_over_many_windows(
    tmp_path: Path,
) -> None:
    """The changes of new entities are scored by the statistical lines and their ends are not (``notYetChecked``)."""
    busy = {"emit": HISTORY, "dwell": {"mean": "6", "open": "0"}, "end": {"hazardPerYear": "6"}}
    held = build(
        tmp_path / "rec",
        block={"histories": [busy]},
        end={"mode": "closeLast", "share": "0.3"},
        **gains("2"),
    )
    where = tmp_path / "clone"
    weeks = 26
    _start(held, where, ticks=7 * weeks)
    report = verify_clone(where, state_dir=held.state)
    lines = [line for window in report.windows for line in window.statistics]
    assert report.ok and len(report.windows) == weeks
    assert {line.name for line in lines} == {"transitions", "ends"}
    assert all(line.status != "fail" for line in lines)
    assert max(line.tests for line in lines if line.name == "transitions") >= weeks // 2

    def counted(name: str, count: str) -> float:
        """What a line's tests took, and what still waits at the end: a line not tested shows what it holds."""
        own = [line for line in lines if line.name == name]
        rest = own[-1].counts[count] if own[-1].score is None else 0.0
        return sum(line.counts[count] for line in own if line.score is not None) + rest

    ops = Counter((row["vehicle_id"] > E, row["op"]) for row in _rows(where))
    changes = counted("transitions", "changes")
    waiting = [line for line in lines if line.name == "transitions"][-1].counts["waiting"]
    assert changes + waiting == ops[False, "u"] + ops[True, "u"]
    assert ops[True, "d"] > ops[False, "d"] == counted("ends", "ends")


def _newcomers_in(where: Path, after: int) -> List[int]:
    came = {row["vehicle_id"] for row in _rows(where)[: _placed(where, after)] if row["op"] == "c"}
    later = _rows(where)[_placed(where, after) :]
    return [row["vehicle_id"] for row in later if row["vehicle_id"] in came]


def _placed(where: Path, tick: int) -> int:
    with CloneDirectory.open(where) as directory:
        return sum(
            directory.segment_manifest(k)["streams"][EVENTS].rows for k in range(1, tick + 1)
        )


def test_a_stored_c_that_was_removed_fails_the_record(clone: Path, tmp_path: Path) -> None:
    where = tmp_path / "clone"
    shutil.copytree(clone, where)
    with CloneDirectory.open(where) as directory:
        tick = next(
            k
            for k in range(1, TICKS + 1)
            if b'"c"' in (directory.read_stream_tick(EVENTS, k, limit=1 << 26) or b"")
        )
    path = where / "segments" / "streams" / EVENTS / f"{tick:012d}.ndjson"
    lines = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join(line for line in lines if b'"c"' not in line))
    with pytest.raises(FluxError) as refused:
        verify_clone(where)
    assert refused.value.code.code == "FLX-3408"


def _window(
    monkeypatch: pytest.MonkeyPatch,
    clone: Path,
    change: Callable[[List[Dict[str, Any]]], List[Dict[str, Any]]],
) -> Mapping[str, Any]:
    """The lines of the first window when *change* is made to the rows the events' lines read."""
    whole = verify_mod._Pair.window_lines

    def changed(self: Any, rows: Any, numbers: Any, touched: Any) -> Any:
        rows = change([dict(row) for row in rows])
        return whole(self, rows, list(range(len(rows))), touched)

    monkeypatch.setattr(verify_mod._Pair, "window_lines", changed)
    return verify_clone(clone, through=7).windows[0].lines


def _is_c(row: Mapping[str, Any]) -> bool:
    return bool(row["op"] == "c")


@pytest.mark.parametrize(
    ("change", "ordinal"),
    [
        (lambda rows: [r for r in rows if r is not next(filter(_is_c, rows))], "new"),
        (lambda rows: [*rows, dict(next(filter(_is_c, rows)))], "new"),
        (
            lambda rows: [
                *rows,
                {**next(filter(_is_c, rows)), "vehicle_id": rows[0]["vehicle_id"]},
            ],
            "old",
        ),
        (
            lambda rows: [{**r, "before_model": "van"} if _is_c(r) else r for r in rows],
            "new",
        ),
    ],
    ids=["missing", "twice", "on an entity of the recorded run", "with something before it"],
)
def test_the_event_lines_tell_an_arrival_from_a_violation(
    clone: Path, monkeypatch: pytest.MonkeyPatch, change: Any, ordinal: str
) -> None:
    first = _rows(clone)[0]
    assert first["vehicle_id"] <= E, "the first row is a recorded entity's"
    lines = _window(monkeypatch, clone, change)
    failed = [line for line in lines.values() if line.status == verify_mod.FAIL]
    assert failed
    names = {line.failing.entity for line in failed if line.failing is not None}
    assert all((name >= E) is (ordinal == "new") for name in names), names


def test_the_event_lines_hold_when_nothing_is_changed(
    clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = _window(monkeypatch, clone, lambda rows: rows)
    assert all(line.status == verify_mod.PASS for line in lines.values())


def test_the_arrivals_expected_in_a_window_can_be_asked_for(recorded: Recorded) -> None:
    source = _world_of(recorded).streams[0].arrivals
    assert source is not None
    horizon = source.cont.horizon
    assert source.expected_between(horizon, horizon + 7) == 7 * Fraction("0.8")


# -- what is refused --------------------------------------------------------------------------------


def test_an_export_of_a_clone_that_gains_entities_is_refused_by_name(
    clone: Path, tmp_path: Path
) -> None:
    with pytest.raises(CloneExportError, match=f"{HISTORY} declares arrivals"):
        export_clone(clone, to=tmp_path / "out")
    assert not (tmp_path / "out").exists()


def _plan_refusal(tmp_path: Path, **options: Any) -> str:
    planned = plan_module.plan(
        prepare(tmp_path, **options), state_dir=tmp_path / "state", kernel="0.2.0", stage=False
    )
    assert not planned.success and planned.error_code == "FLX-3403", planned.stderr
    return str(planned.stderr)


def test_plan_prints_the_mean_rate_of_a_seasonal_declaration(tmp_path: Path) -> None:
    target = prepare(tmp_path, **gains("7", dayOfWeek=["1"] * 5 + ["0.5", "0"]))
    planned = plan_module.plan(target, state_dir=tmp_path / "state", kernel="0.2.0", stage=False)
    assert planned.success, planned.stderr
    line = next(text for text in planned.stdout.splitlines() if "new entities" in text)
    # 365 days are 52 weeks of 5.5 weekday shares and the day after them, a full one.
    assert f"{_mean(7):.4g} a day over the first 365 days" in line, line
    assert "7 a day times the seasonal factors" in line and "envelope of 7 a day" in line


def _mean(per_day: int) -> float:
    return float(per_day * (52 * Fraction("5.5") + 1) / 365)


def test_a_natural_key_spread_over_a_range_is_refused_at_plan(tmp_path: Path) -> None:
    def ranged(document: Dict[str, Any]) -> None:
        columns = document["extensions"][NAMESPACE]["emits"][HISTORY]["fidelity"]["columns"]
        columns["vehicle_id"] = {"range": {"min": "1", "max": "200"}}

    said = _plan_refusal(tmp_path, **_edits(ranged))
    assert "vehicle_id" in said and "has no room for another" in said


def test_an_open_key_that_states_no_largest_multiplier_is_refused_at_plan(tmp_path: Path) -> None:
    said = _plan_refusal(tmp_path, **_edits(_opened(**{"arrivals.perDay": {"klPerWindow": "1"}})))
    assert f"{HISTORY}.arrivals.perDay" in said and "has no times" in said


def test_a_bundle_with_no_arrivals_still_plans_with_that_key(tmp_path: Path) -> None:
    held = build(tmp_path)
    assert _world_of(held).arrival_cursor(50) == 0


# -- the open block ---------------------------------------------------------------------------------


def test_the_largest_multiplier_opened_shapes_the_arrivals(tmp_path: Path) -> None:
    key = "arrivals.perDay"
    opened = {
        name: _rows_of(tmp_path, name, _opened(**{key: bound}))
        for name, bound in (
            ("one", {"times": ["0.5", "1"]}),
            ("two", {"times": ["0.5", "2"]}),
            ("capped", {"times": ["0.5", "1"], "klPerWindow": "1"}),
        )
    }
    plain = _rows_of(tmp_path, "plain", None)
    assert opened["one"] == opened["capped"] == plain
    assert opened["two"] != plain


def _rows_of(base: Path, name: str, change: Any) -> List[Dict[str, Any]]:
    held = build(base, name=name, **_edits(change))
    _start(held, base / f"clone-{name}", ticks=12)
    return [row for row in _rows(base / f"clone-{name}") if row["op"] == "c"]


def test_the_key_opened_with_no_arrivals_moves_nothing_and_takes_no_entry(tmp_path: Path) -> None:
    def rows_with(name: str, change: Any) -> List[Dict[str, Any]]:
        held = build(tmp_path, name=name, simulation=change)
        _start(held, tmp_path / f"clone-{name}", ticks=12)
        return _rows(tmp_path / f"clone-{name}")

    bound = {"times": ["0.5", "4"]}
    opened = rows_with("opened", _opened(**{"arrivals.perDay": bound}))
    assert opened == rows_with("other", _opened(**{"dwell.rate": bound})) and opened
    assert (
        _header(tmp_path / "clone-opened", _receipt(tmp_path / "clone-opened")[-1])["arrivalCursor"]
        == 0
    )
    verdict = add_entry(tmp_path / "clone-opened", f"{HISTORY}.arrivals.perDay", {}, 2000).verdict
    assert verdict.status == "refused"
