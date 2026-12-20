# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A worker does not repeat work that grows with a parent emit, and the bytes stay what one job gives.

A row of a parent emit that a child reads is worked out by a slice of one row, and every such slice
pays the column pass's fixed cost. A history's child reads most of the parent's rows, so each
process used to pay it for most of them. The reader now makes a small parent whole, in one slice,
once it has paid for a share of it a row at a time, and the rows it keeps are the rows the
one-row slices would have made. The tests count the one-row slices (a count of work done, never a
time) and compare the digests of one job and several.

The work counters of the benchmark harness's probe (``tools/perfbench/probe``) are held here too:
the Philox blocks drawn, the parent rows looked up and the per-run tables built, by every process
of a run, against one job's. Counts, never times, so they hold on any machine and under any load.
Each row of :data:`BOUNDS` is the repeated work a run may do today; a change that removes some
appends a row with the lower bound it reaches, and the lowest row for a world and a counter holds.
"""

from __future__ import annotations

import importlib.util
import shutil
import sys
import tempfile
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, Iterator, List, Tuple

import pytest

from flux_engine.generator import datearrays, relations, rows
from flux_engine.stages import _parallel as parallel
from flux_engine.stages import pipeline

from ._same_run import assert_same_emits

REPO_ROOT = Path(__file__).resolve().parents[2]
HISTORY = REPO_ROOT / "tests" / "fixtures" / "history-window"
TEMPORAL = REPO_ROOT / "tests" / "fixtures" / "temporal"
PARENT = "subscription_version"

pytestmark = [pytest.mark.integration, pytest.mark.slow]


def _copy(source: Path, tmp_path: Path) -> Path:
    target = tmp_path / source.name
    target.mkdir()
    for path in source.glob("*.yml"):
        shutil.copy2(path, target / path.name)
    return target


def _digests(result: Any) -> List[Any]:
    return [emit.result for emit in result.emits]


@pytest.fixture()
def single_row_slices(monkeypatch: pytest.MonkeyPatch) -> List[Tuple[str, int]]:
    """Every slice of one row the generator is asked for, as ``(expose id, row)``."""
    seen: List[Tuple[str, int]] = []
    real = rows.generate_row_slice

    def counting(plan: Any, start: int, stop: int, **kwargs: Any) -> Any:
        if stop - start == 1:
            seen.append((plan.expose.expose_id, start))
        return real(plan, start, stop, **kwargs)

    monkeypatch.setattr(rows, "generate_row_slice", counting)
    return seen


@pytest.fixture()
def rules_by_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave a date within a lifetime to the row by row path: it is the one that makes parents ahead."""
    monkeypatch.setattr(datearrays, "takes", lambda step, plan: False)


def test_a_child_has_the_parent_rows_it_reads_made_ahead_not_one_by_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    single_row_slices: List[Tuple[str, int]],
    harness: ModuleType,
    rules_by_rows: None,
) -> None:
    # Parents larger than what a run keeps of them, at a test's scale: none is made whole.
    monkeypatch.setattr(relations, "_FINALS_KEPT", 64)
    bundle = harness._chain_bundle(tmp_path / "chain")

    with monkeypatch.context() as patched:
        patched.setattr(relations, "followed_relationships", lambda plan: ())
        relations._finals_store().clear()
        expected = _digests(pipeline.execute(bundle, scale=Decimal(2), jobs=1))
    by_itself = len(single_row_slices)
    single_row_slices.clear()
    relations._finals_store().clear()
    got = _digests(pipeline.execute(bundle, scale=Decimal(2), jobs=1))

    assert got == expected
    # Before: every parent row a date within a lifetime read was made by a slice of its own.
    assert by_itself > 1000
    assert single_row_slices == []


def test_a_slice_set_together_makes_no_parent_row_by_itself_and_gives_the_same_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    single_row_slices: List[Tuple[str, int]],
    harness: ModuleType,
) -> None:
    monkeypatch.setattr(relations, "_FINALS_KEPT", 64)
    bundle = harness._chain_bundle(tmp_path / "chain")

    with monkeypatch.context() as patched:
        patched.setattr(datearrays, "takes", lambda step, plan: False)
        relations._finals_store().clear()
        expected = _digests(pipeline.execute(bundle, scale=Decimal(2), jobs=1))
    single_row_slices.clear()
    relations._finals_store().clear()
    got = _digests(pipeline.execute(bundle, scale=Decimal(2), jobs=1))

    assert got == expected
    assert single_row_slices == []


def test_a_pass_holds_the_picks_of_the_rows_it_reads_ahead_and_not_those_of_the_rows_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: ModuleType, rules_by_rows: None
) -> None:
    monkeypatch.setattr(relations, "_FINALS_KEPT", 64)
    held: List[int] = []
    real = relations.RelationReader.parents_ahead

    def watching(self: Any, plan: Any, relationship: str, rows: Any) -> Any:
        found = real(self, plan, relationship, rows)
        held.extend(len(picks) for picks in self._ready.values())
        return found

    monkeypatch.setattr(relations.RelationReader, "parents_ahead", watching)
    bundle = harness._chain_bundle(tmp_path / "chain")
    relations._finals_store().clear()
    pipeline.execute(bundle, scale=Decimal(2), jobs=1)

    assert held and max(held) <= 64


def test_a_parent_read_row_by_row_is_made_whole_after_a_share_of_it(
    tmp_path: Path, single_row_slices: List[Tuple[str, int]]
) -> None:
    relations._finals_store().clear()
    result = pipeline.execute(_copy(HISTORY, tmp_path), scale=Decimal(15), jobs=1)
    parent_rows = next(
        e.plan.rows
        for e in result.emits
        if e.plan is not None and e.plan.expose.expose_id == PARENT
    )
    singles = sum(1 for expose_id, _ in single_row_slices if expose_id == PARENT)

    assert parent_rows > 1000
    # Before: nearly every row of the parent was worked out by a slice of its own.
    bound = max(relations._FILL_FLOOR, parent_rows // relations._FILL_SHARE)
    assert singles <= bound, (singles, parent_rows)


def test_a_whole_pass_that_fails_otherwise_leaves_the_one_row_path_to_serve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _copy(HISTORY, tmp_path)
    relations._finals_store().clear()
    expected = _digests(pipeline.execute(bundle, scale=Decimal(15), jobs=1))

    real = rows.generate_row_slice
    whole_tries: List[str] = []

    def failing(plan: Any, start: int, stop: int, **kwargs: Any) -> Any:
        filling = relations._finals_of(kwargs["root"], plan).filling
        if filling and plan.expose.expose_id == PARENT and stop - start > 1:
            whole_tries.append(plan.expose.expose_id)
            raise RecursionError("the whole pass ran out of stack")
        return real(plan, start, stop, **kwargs)

    monkeypatch.setattr(rows, "generate_row_slice", failing)
    relations._finals_store().clear()
    got = _digests(pipeline.execute(bundle, scale=Decimal(15), jobs=1))

    assert got == expected
    assert len(whole_tries) == 1, "the reader tried the whole pass again after it failed"


@pytest.mark.skipif(parallel.cpu_jobs() < 2, reason="one CPU: every emit stays in one process")
@pytest.mark.parametrize(
    ("source", "scale"), [(HISTORY, 15), (TEMPORAL, 12)], ids=["history", "temporal"]
)
def test_four_jobs_give_the_digests_one_job_gives(tmp_path: Path, source: Path, scale: int) -> None:
    bundle = _copy(source, tmp_path)
    one = pipeline.execute(bundle, scale=Decimal(scale), jobs=1)
    four = pipeline.execute(bundle, scale=Decimal(scale), jobs=4)

    assert _digests(four) == _digests(one)
    assert any(emit.processes > 1 for emit in four.emits)
    assert_same_emits(four, one, plan=False)


# -- the work counters of the benchmark harness's probe ------------------------------------------

HARNESS = REPO_ROOT / "tools" / "perfbench" / "perfbench.py"


@dataclass(frozen=True)
class Bound:
    """At most *ratio* times one job's *counter* in a run of *world* at *scale* and *jobs* jobs.

    *counter* is a work counter of the probe, or ``build:<table>`` for the builds of one table.
    """

    world: str
    scale: int
    jobs: int
    counter: str
    ratio: float
    why: str


#: Today's repeated work at four jobs (the ratios were exact and the same on every repeat).
BOUNDS: Tuple[Bound, ...] = (
    Bound("counts", 10, 4, "philox_blocks", 2.3, "each worker redraws both counted layouts"),
    Bound("counts", 10, 4, "lookups", 1.65, "each worker reads the parents of its slices"),
    Bound("counts", 10, 4, "build:counted layouts", 4.0, "built in every process"),
    Bound("history", 5, 4, "philox_blocks", 1.35, "per-process tables are drawn again"),
    Bound("history", 5, 4, "lookups", 3.95, "parent views are read again per process"),
    Bound("history", 5, 4, "build:counted layouts", 2.5, "built in every process"),
    Bound("history", 5, 4, "build:period layouts", 4.0, "built in every process"),
    Bound("history", 5, 4, "build:projection sources", 1.7, "kept per process"),
    Bound("history", 5, 4, "build:history chains", 1.0, "handed to the workers"),
    Bound("links", 20, 4, "philox_blocks", 1.12, "nearly no repeated draw"),
    Bound("links", 20, 4, "lookups", 1.75, "each worker reads the parents of its slices"),
    Bound("temporal", 12, 4, "philox_blocks", 1.27, "a worker's first slice draws its tables"),
    Bound("temporal", 12, 4, "lookups", 2.27, "each worker reads the parents of its slices"),
    # The process that starts the pool works the per-run tables out and hands them over.
    Bound("counts", 10, 4, "philox_blocks", 1.35, "the counted layouts are drawn once"),
    Bound("counts", 10, 4, "build:counted layouts", 1.0, "handed to the workers"),
    Bound("history", 5, 4, "philox_blocks", 1.22, "the per-run tables are drawn once"),
    Bound("history", 5, 4, "build:counted layouts", 1.0, "handed to the workers"),
    Bound("history", 5, 4, "build:period layouts", 1.0, "handed to the workers"),
    Bound("history", 5, 4, "build:projection sources", 1.0, "handed to the workers"),
    # A periodic emit's history rows are one table the pool's process hands over.
    Bound("history", 5, 4, "build:history rows", 1.0, "handed to the workers"),
    Bound(
        "history", 5, 4, "history_rows", 1.0, "the history rows of a periodic emit are made once"
    ),
    Bound("history", 5, 4, "philox_blocks", 1.06, "the history rows are drawn once"),
    Bound("history", 5, 4, "lookups", 3.0, "the history rows are read once"),
    # A summary reads the child rows of the parents a call sets and no others, and the parent
    # columns that a random pick names all over are one table the pool's process hands over.
    Bound("counts", 10, 4, "philox_blocks", 1.02, "each child row is drawn once"),
    Bound("counts", 10, 4, "lookups", 1.02, "each child row's parent is read once"),
    Bound("history", 5, 4, "lookups", 0.45, "a parent column is worked out once for every worker"),
    Bound("links", 20, 4, "lookups", 1.25, "a parent column is worked out once for every worker"),
    Bound(
        "temporal", 12, 4, "lookups", 1.35, "a parent column is worked out once for every worker"
    ),
)


def _harness() -> ModuleType:
    folder = str(HARNESS.parent)
    if folder not in sys.path:
        sys.path.insert(0, folder)
    spec = importlib.util.spec_from_file_location("perfbench_cli", HARNESS)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["perfbench_cli"] = module  # a dataclass looks its module up while the class is made
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def harness() -> ModuleType:
    return _harness()


@pytest.fixture(scope="module")
def scratch() -> Iterator[Path]:
    folder = Path(tempfile.mkdtemp(prefix="perfbench-test-"))
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


_PROBED: Dict[Tuple[str, int, int], Dict[str, Any]] = {}


def _probed(
    harness: ModuleType, scratch: Path, world: str, scale: int, jobs: int
) -> Dict[str, Any]:
    """One probe run of *world* at *scale* and *jobs*, kept for the module's other tests."""
    key = (world, scale, jobs)
    if key not in _PROBED:
        case = harness.Case(**{**harness.CASES[world].__dict__, "scale": scale})
        tree = harness.Tree(None, sys.executable, "A")
        _PROBED[key] = harness.probe_once(
            tree, case, harness.stage_bundle(case, scratch), jobs, scratch
        )
    return _PROBED[key]


def _count(probed: Dict[str, Any], counter: str) -> int:
    if counter.startswith("build:"):
        return int(probed["builds"].get(counter[len("build:") :], 0))
    return int(probed["work"].get(counter, 0))


def test_the_probe_counts_work_and_leaves_the_bytes_alone(
    harness: ModuleType, scratch: Path
) -> None:
    case = harness.Case(**{**harness.CASES["counts"].__dict__, "scale": 10})
    tree = harness.Tree(None, sys.executable, "A")
    plain = harness.run_case_once(tree, case, harness.stage_bundle(case, scratch), 1, scratch)
    probed = _probed(harness, scratch, "counts", 10, 1)

    assert probed["fingerprint"] == plain["fingerprint"], "the counters reached a digest"
    assert probed["work"]["philox_blocks"] > 0 and probed["work"]["lookups"] > 0
    assert probed["builds"]["counted layouts"] > 0
    assert not probed["hooks_missing"], probed["hooks_missing"]
    assert probed["threads"]["OMP_NUM_THREADS"] == "1"


def test_one_job_counts_the_same_work_every_time(harness: ModuleType, scratch: Path) -> None:
    first = _probed(harness, scratch, "history", 5, 1)
    case = harness.Case(**{**harness.CASES["history"].__dict__, "scale": 5})
    tree = harness.Tree(None, sys.executable, "A")
    again = harness.probe_once(tree, case, harness.stage_bundle(case, scratch), 1, scratch)

    assert again["work"] == first["work"] and again["builds"] == first["builds"]


def _tightest() -> List[Bound]:
    found: Dict[Tuple[str, int, int, str], Bound] = {}
    for bound in BOUNDS:
        key = (bound.world, bound.scale, bound.jobs, bound.counter)
        if key not in found or bound.ratio < found[key].ratio:
            found[key] = bound
    return list(found.values())


@pytest.mark.skipif(parallel.cpu_jobs() < 2, reason="one CPU: every emit stays in one process")
@pytest.mark.parametrize(
    "bound", _tightest(), ids=lambda b: f"{b.world}-{b.jobs}-{b.counter.replace(' ', '-')}"
)
def test_repeated_work_stays_within_its_bound(
    harness: ModuleType, scratch: Path, bound: Bound
) -> None:
    one = _probed(harness, scratch, bound.world, bound.scale, 1)
    many = _probed(harness, scratch, bound.world, bound.scale, bound.jobs)
    base = _count(one, bound.counter)

    assert many["workers"] > 0, "no worker ran: the bound read nothing"
    assert many["fingerprint"] == one["fingerprint"]
    assert base > 0, f"one job counted no {bound.counter}"
    ratio = _count(many, bound.counter) / base
    assert ratio <= bound.ratio, (
        f"{bound.world} at {bound.jobs} jobs: {bound.counter} {ratio:.3f}x one job's, "
        f"above its bound {bound.ratio} ({bound.why})"
    )
