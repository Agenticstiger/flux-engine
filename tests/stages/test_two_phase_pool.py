# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A pool's slices of a child read the table its parent's slices made, instead of making parent rows.

The chain of four related tables with dates (``tests/fixtures/temporal``) is run with workers. The
slices of a parent that has children handing back the columns the children read, this process puts
them together in slice order and writes them into a private directory, and the children's slices map
them. The tests hold the bytes to what one job gives under every way the second phase can go wrong:
no table, a table that fails its check, a refused parent, a worker that stops between the phases,
and ``--shard``. The count of parent rows a child makes is a count of work, never a time. A worker
is a process of its own, so the slices are also run here, in a process that holds what a worker holds.
"""

from __future__ import annotations

import os
import signal
import stat
import tempfile
from concurrent.futures import Future
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import numpy as np
import pytest

from flux_engine.core.errors import FluxError
from flux_engine.core.kernels import KERNEL_V2
from flux_engine.generator import datearrays, lifetime_files, lifetimes, memo_check
from flux_engine.stages import _parallel as parallel
from flux_engine.stages import _scratch as scratch
from flux_engine.stages import pipeline
from tests.fixtures.temporal.bundle import CHAIN, copy_bundle

pytestmark = pytest.mark.integration

#: Large enough that the account, invoice and payment emits are each worth workers at four jobs.
SCALE = Decimal(100)
#: Small enough to run in this process, large enough for slices of an emit.
SMALL = Decimal(20)

INVOICE_NEED: lifetimes.Need = ("i_issued", None, "TIMESTAMP")
ACCOUNT_NEED: lifetimes.Need = ("a_open", "a_close", "DATE")


def _bundle(tmp_path: Path, name: str = "chain") -> Path:
    return copy_bundle(tmp_path, name, CHAIN)


def _seen(run: pipeline.PipelineResult) -> List[Tuple[str, Any, Any]]:
    return [
        (
            outcome.resolved.expose_id,
            outcome.result,
            None if outcome.dates is None else outcome.dates.as_document(),
        )
        for outcome in run.emits
    ]


def _run(bundle: Path, **options: Any) -> pipeline.PipelineResult:
    return pipeline.execute(bundle, kernel=KERNEL_V2, **options)


@pytest.fixture(autouse=True)
def _own_temporary_directory(temp_root: Path) -> Path:
    """A temporary directory of the test's own, so that no other test's pool is listed as this one's."""
    return temp_root


def _pool_directories() -> List[str]:
    return sorted(
        name for name in os.listdir(tempfile.gettempdir()) if name.startswith("flux-pool-")
    )


@pytest.fixture()
def exports(monkeypatch: pytest.MonkeyPatch) -> List[Tuple[Path, lifetimes.Lifetimes]]:
    """Every table the run writes, as ``(directory, table)``, as the real export writes it."""
    written: List[Tuple[Path, lifetimes.Lifetimes]] = []
    real = lifetime_files.export

    def noting(table: lifetimes.Lifetimes, directory: Path) -> bool:
        written.append((directory, table))
        return real(table, directory)

    monkeypatch.setattr(lifetime_files, "export", noting)
    return written


@pytest.mark.slow
def test_the_bytes_are_those_of_one_job_at_every_job_count_and_under_a_shard(
    tmp_path: Path, exports: List[Tuple[Path, lifetimes.Lifetimes]], monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _bundle(tmp_path)
    one_job = _seen(_run(bundle, scale=SCALE, jobs=1))
    assert exports == []  # no pool: nothing is written
    for jobs in (2, 4):
        assert _seen(_run(bundle, scale=SCALE, jobs=jobs)) == one_job
    assert exports  # tables were written, and read, for the children in the pool

    written = len(exports)
    shards = [_seen(_run(bundle, scale=SCALE, jobs=4, shard=(part, 2))) for part in (1, 2)]
    assert len(exports) == written  # a shard makes a range of each emit: no table stands for it
    with monkeypatch.context() as patched:
        patched.setattr(lifetimes, "edges", lambda plans: {})
        assert shards == [
            _seen(_run(bundle, scale=SCALE, jobs=4, shard=(part, 2))) for part in (1, 2)
        ]


# The memo check builds a table again and compares: it would reject the table this test plants.
@pytest.mark.usefixtures("memo_check_off")
def test_the_children_read_the_tables_the_pool_wrote_and_make_no_parent_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A table that is not what the parent rows give changes a child's bytes: the workers read it."""
    bundle = _bundle(tmp_path)
    expected = _seen(_run(bundle, scale=SCALE, jobs=4))
    real = lifetime_files.export

    def shifted(table: lifetimes.Lifetimes, directory: Path) -> bool:
        return real(replace(table, starts=table.starts + 7), directory)

    with monkeypatch.context() as patched:
        patched.setattr(lifetime_files, "export", shifted)
        assert _seen(_run(bundle, scale=SCALE, jobs=4)) != expected


@pytest.mark.parametrize("failure", ["no directory", "no export", "table over the bound"])
def test_a_run_whose_tables_cannot_be_made_gives_the_bytes_it_gave(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    bundle = _bundle(tmp_path)
    expected = _seen(_run(bundle, scale=SCALE, jobs=4))
    with monkeypatch.context() as patched:
        if failure == "no directory":

            def refuse(**_: Any) -> Any:
                raise OSError("no scratch directory could be held")

            patched.setattr(scratch, "scratch_directory", refuse)
        elif failure == "no export":
            patched.setattr(lifetime_files, "export", lambda table, directory: False)
        else:
            patched.setattr(lifetimes, "MOST_BYTES", 1024)
        assert _seen(_run(bundle, scale=SCALE, jobs=4)) == expected
    assert _pool_directories() == []


def test_the_tables_are_in_a_private_directory_that_is_gone_when_the_run_ends(
    tmp_path: Path, exports: List[Tuple[Path, lifetimes.Lifetimes]], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: List[Tuple[str, int, List[int]]] = []
    real = lifetime_files.export

    def looking(table: lifetimes.Lifetimes, directory: Path) -> bool:
        done = real(table, directory)
        modes = [stat.S_IMODE(file.stat().st_mode) for file in sorted(directory.iterdir())]
        seen.append((directory.parent.name, stat.S_IMODE(directory.parent.stat().st_mode), modes))
        return done

    monkeypatch.setattr(lifetime_files, "export", looking)
    _run(_bundle(tmp_path), scale=SCALE, jobs=4)
    assert seen
    for name, parent_mode, modes in seen:
        assert name.startswith(scratch.POOL_PREFIX) and parent_mode == 0o700
        assert modes and set(modes) == {0o600}
    assert _pool_directories() == []


def test_a_run_that_needs_no_table_makes_no_directory(tmp_path: Path) -> None:
    made: List[Path] = []
    real = scratch.scratch_directory

    def noting(**options: Any) -> Any:
        made.append(Path("made"))
        return real(**options)

    bundle = _bundle(tmp_path)
    plain = copy_bundle(tmp_path, "plain")
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(scratch, "scratch_directory", noting)
        _run(plain, scale=SCALE, jobs=4)
        assert made == []
        _run(bundle, scale=SCALE, jobs=1)
        assert made == []


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="a worker is killed with SIGKILL")
def test_a_worker_killed_between_the_phases_stops_the_run_and_leaves_no_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    killed: List[int] = []
    real = parallel.FramedPool._tables

    def killing(self: Any, after: Any) -> Any:
        found = real(self, after)
        if found and not killed:
            victim = next(iter(self._pool._processes.values()))
            killed.append(victim.pid)
            os.kill(victim.pid, signal.SIGKILL)
        return found

    monkeypatch.setattr(parallel.FramedPool, "_tables", killing)
    with pytest.raises(RuntimeError, match="stopped before it finished"):
        _run(_bundle(tmp_path), scale=SCALE, jobs=4)
    assert killed
    assert _pool_directories() == []


@pytest.fixture
def workers_that_ignore_sigterm() -> Iterator[None]:
    """Workers started while SIGTERM is ignored inherit that, so they outlive ``terminate()``.

    The forkserver is started afresh inside the block, since a disposition set to ignore is
    inherited across the exec that starts it, and again after it, so that no later test is
    served by a server whose workers ignore SIGTERM.
    """
    import multiprocessing
    from multiprocessing import forkserver

    forkserver._forkserver._stop()
    previous = signal.signal(signal.SIGTERM, signal.SIG_IGN)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)
        for child in multiprocessing.active_children():
            child.kill()
        forkserver._forkserver._stop()


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="a worker is killed with SIGKILL")
@pytest.mark.timeout(60, method="signal")
def test_a_worker_that_ignores_sigterm_cannot_hold_a_failed_run_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, workers_that_ignore_sigterm: None
) -> None:
    killed: List[int] = []
    real = parallel.FramedPool._tables

    def killing(self: Any, after: Any) -> Any:
        found = real(self, after)
        if found and not killed:
            victim = next(iter(self._pool._processes.values()))
            killed.append(victim.pid)
            os.kill(victim.pid, signal.SIGKILL)
        return found

    workers: List[Any] = []

    def recording(self: Any, after: Any) -> Any:
        workers[:] = list(self._pool._processes.values())
        return killing(self, after)

    monkeypatch.setattr(parallel.FramedPool, "_tables", recording)
    monkeypatch.setattr(parallel, "_GRACE_S", 1.0)
    with pytest.raises(RuntimeError, match="stopped before it finished"):
        _run(_bundle(tmp_path), scale=SCALE, jobs=4)
    assert killed
    assert workers and not [worker for worker in workers if worker.is_alive()]
    assert _pool_directories() == []


# A process that holds what a worker holds, run here.


@pytest.fixture()
def worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Dict[str, Any]]:
    """The plans of the chain at one job, set as a worker holds them, and the run's root."""
    run = _run(_bundle(tmp_path), scale=SMALL, jobs=1)
    emits = {
        outcome.resolved.expose_id: (outcome.plan, outcome.expose)
        for outcome in run.emits
        if outcome.plan is not None
    }
    lifetimes.clear()
    monkeypatch.setattr(parallel, "_WORKER", {"emits": emits, "root": run.root})
    yield {"emits": emits, "root": run.root, "dir": tmp_path / "tables"}
    lifetimes.clear()


def _slices_of(rows: int, parts: int) -> List[Tuple[int, int]]:
    return parallel._slices(rows, parts)


def _parts(
    worker: Dict[str, Any], expose_id: str, need: lifetimes.Need, order: Optional[List[int]] = None
) -> List[Optional[lifetimes.Columns]]:
    plan = worker["emits"][expose_id][0]
    bounds = _slices_of(plan.rows, 5)
    outcomes = {
        index: parallel._run_slice((expose_id, start, stop, False, (need,), ()))
        for index, (start, stop) in enumerate(bounds)
    }
    return [outcomes[index].columns[0] for index in (order or sorted(outcomes))]


def test_the_columns_of_the_slices_put_together_are_the_table_the_whole_emit_gives(
    worker: Dict[str, Any],
) -> None:
    plan, root = worker["emits"]["account"][0], worker["root"]
    table = lifetimes.assemble(plan, root, ACCOUNT_NEED, _parts(worker, "account", ACCOUNT_NEED))
    assert table is not None
    assert memo_check.first_difference(table, lifetimes._built(plan, root, *ACCOUNT_NEED)) is None
    assert lifetimes.found(plan, root, *ACCOUNT_NEED) is table  # this process keeps it too
    # A need with no end column has no end arrays.
    plain = lifetimes.assemble(
        worker["emits"]["invoice"][0],
        root,
        INVOICE_NEED,
        _parts(worker, "invoice", INVOICE_NEED),
    )
    assert plain is not None and plain.ends is None and plain.has_end is None


def test_slices_that_do_not_add_up_to_the_emit_give_no_table(worker: Dict[str, Any]) -> None:
    plan, root = worker["emits"]["account"][0], worker["root"]
    parts = _parts(worker, "account", ACCOUNT_NEED)
    assert lifetimes.assemble(plan, root, ACCOUNT_NEED, parts[:-1]) is None
    assert lifetimes.assemble(plan, root, ACCOUNT_NEED, [*parts[:-1], None]) is None
    assert lifetimes.assemble(plan, root, ACCOUNT_NEED, []) is None
    assert lifetimes.assemble(plan, root, ("nope", None, "DATE"), parts) is None
    assert not lifetimes._store()


def test_a_table_over_the_bound_is_not_kept_nor_written(
    worker: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, root = worker["emits"]["account"][0], worker["root"]
    parts = _parts(worker, "account", ACCOUNT_NEED)
    monkeypatch.setattr(lifetimes, "MOST_BYTES", 18 * plan.rows - 1)
    assert lifetimes.assemble(plan, root, ACCOUNT_NEED, parts) is None
    assert not lifetimes._store()


def test_a_written_table_is_mapped_read_only_and_costs_the_worker_no_bytes(
    worker: Dict[str, Any],
) -> None:
    plan, root = worker["emits"]["account"][0], worker["root"]
    table = lifetimes.assemble(plan, root, ACCOUNT_NEED, _parts(worker, "account", ACCOUNT_NEED))
    assert table is not None and table.nbytes == 18 * plan.rows
    assert lifetime_files.export(table, worker["dir"])
    lifetimes.clear()
    assert lifetime_files.adopt(plan, root, ACCOUNT_NEED, str(worker["dir"]))
    mapped = lifetimes.found(plan, root, *ACCOUNT_NEED)
    assert mapped is not None and mapped.mapped and mapped.nbytes == 0
    assert all(
        isinstance(array, np.ndarray) and not array.flags.writeable
        for array in (mapped.starts, mapped.has_start, mapped.ends, mapped.has_end)
    )
    # What it holds is what the child would make, and the memo check sees no difference.
    assert memo_check.first_difference(mapped, lifetimes._built(plan, root, *ACCOUNT_NEED)) is None
    assert np.array_equal(mapped.starts, table.starts) and np.array_equal(
        mapped.has_end, table.has_end
    )
    # Mapped tables never push a kept one out.
    assert sum(held.table.nbytes for held in lifetimes._store().values()) == 0


def _written(worker: Dict[str, Any], expose_id: str, need: lifetimes.Need) -> Path:
    plan, root = worker["emits"][expose_id][0], worker["root"]
    table = lifetimes.assemble(plan, root, need, _parts(worker, expose_id, need))
    assert table is not None and lifetime_files.export(table, worker["dir"])
    lifetimes.clear()
    return Path(worker["dir"])


def test_a_child_slice_that_reads_a_table_makes_no_parent_row_and_the_same_rows(
    worker: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    made: List[Tuple[str, int]] = []
    real = datearrays.parent_epochs

    def counting(plan: Any, parent_rows: Any, *args: Any) -> Any:
        made.append((plan.expose.expose_id, len(parent_rows)))
        return real(plan, parent_rows, *args)

    monkeypatch.setattr(datearrays, "parent_epochs", counting)
    monkeypatch.setattr(memo_check, "CHECKING", False)
    rows = worker["emits"]["payment"][0].rows
    task = ("payment", 0, rows // 2, False, (), ())
    alone = parallel._run_slice(task)
    assert sum(count for name, count in made if name == "invoice") > 0  # before: parent rows made

    made.clear()
    directory = _written(worker, "invoice", INVOICE_NEED)
    read = parallel._run_slice(
        ("payment", 0, rows // 2, False, (), (("invoice", INVOICE_NEED, str(directory)),))
    )
    assert [name for name, _ in made if name == "invoice"] == []
    assert (read.block, read.count, read.dates) == (alone.block, alone.count, alone.dates)


def test_a_table_a_worker_cannot_map_is_left_out_and_the_slice_makes_the_parent_rows(
    worker: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = worker["emits"]["payment"][0].rows
    alone = parallel._run_slice(("payment", 0, rows // 2, False, (), ()))
    plan, root = worker["emits"]["invoice"][0], worker["root"]

    def replaced(directory: Path, name: str, array: np.ndarray) -> None:
        (directory / name).unlink()
        np.save(directory / name, array, allow_pickle=array.dtype == object)

    def link(directory: Path) -> None:
        (directory / "has_start.npy").unlink()
        (directory / "has_start.npy").symlink_to(directory / "starts.npy")

    cases = {
        "short": lambda d: replaced(d, "starts.npy", np.load(d / "starts.npy")[:-1]),
        "dtype": lambda d: replaced(d, "starts.npy", np.load(d / "starts.npy").astype(np.float64)),
        "objects": lambda d: replaced(d, "starts.npy", np.array([None] * plan.rows, dtype=object)),
        "shape": lambda d: replaced(d, "starts.npy", np.load(d / "starts.npy").reshape(1, -1)),
        "missing": lambda d: (d / "has_start.npy").unlink(),
        "empty": lambda d: (d / "starts.npy").write_bytes(b""),
        "cut short": lambda d: (d / "starts.npy").write_bytes((d / "starts.npy").read_bytes()[:-8]),
        "an archive": lambda d: (d / "starts.npy").write_bytes(
            b"PK\x05\x06" + bytes(18)  # an empty archive file, which numpy loads as an .npz archive
        ),
        "link": link,
    }
    for name, spoil in cases.items():
        directory = _written(worker, "invoice", INVOICE_NEED)
        spoil(directory)
        monkeypatch.setitem(parallel._WORKER, "adopted", set())
        assert not lifetime_files.adopt(plan, root, INVOICE_NEED, str(directory)), name
        assert not lifetimes._store(), name
        read = parallel._run_slice(
            ("payment", 0, rows // 2, False, (), (("invoice", INVOICE_NEED, str(directory)),))
        )
        assert (read.block, read.count) == (alone.block, alone.count), name
        for file in directory.iterdir():
            file.unlink()
        directory.rmdir()
    assert not lifetime_files.adopt(plan, root, INVOICE_NEED, str(directory))  # a directory gone


def test_an_export_that_fails_leaves_nothing_behind(
    worker: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, root = worker["emits"]["account"][0], worker["root"]
    table = lifetimes.assemble(plan, root, ACCOUNT_NEED, _parts(worker, "account", ACCOUNT_NEED))
    assert table is not None
    real = np.save
    calls: List[int] = []

    def failing(*args: Any, **kwargs: Any) -> None:
        calls.append(1)
        if len(calls) == 2:
            raise OSError("no space left on device")
        real(*args, **kwargs)

    monkeypatch.setattr(np, "save", failing)
    assert not lifetime_files.export(table, worker["dir"])
    assert not Path(worker["dir"]).exists()
    monkeypatch.undo()
    assert lifetime_files.export(table, worker["dir"])
    assert not lifetime_files.export(table, worker["dir"])  # a directory is made new, never reused


def test_the_edges_are_the_children_and_what_each_reads_of_the_parents_a_pool_can_serve(
    worker: Dict[str, Any],
) -> None:
    plans = [plan for plan, _ in worker["emits"].values()]
    assert lifetimes.edges(plans) == {
        "account": {"customer": (("cu_start", "cu_end", "DATE"),)},
        "invoice": {"account": (ACCOUNT_NEED,)},
        "payment": {"invoice": (INVOICE_NEED,)},
    }
    # Every need an edge names is one the parent's children ask for.
    wanted = lifetimes.wanted(plans)
    for parents in lifetimes.edges(plans).values():
        for parent, needs in parents.items():
            assert set(needs) <= set(wanted[parent])


# The second phase's order and its failures, with the slices' outcomes given here.


class _Stub:
    """A pool's own methods, as :class:`parallel._Later` calls them, with slices done as asked."""

    def __init__(self, outcomes: Dict[str, List[parallel._SliceOutcome]]) -> None:
        self.outcomes = outcomes
        self.cut: List[Tuple[str, Tuple[Any, ...]]] = []

    def _tables(self, after: Any) -> Tuple[Any, ...]:
        found = []
        for parent, needs in after:
            slices = parent._pending.reach(block=False)
            if slices is not None and slices.settled() is not None:
                found.extend((parent.expose_id, need, "dir") for need in needs)
        return tuple(found)

    def _cut(self, expose_id: str, rows: Any, keep: bool, columns: Any, tables: Any) -> Any:
        self.cut.append((expose_id, tuple(tables)))
        futures: List[Future[Any]] = []
        for outcome in self.outcomes[expose_id]:
            done: Future[Any] = Future()
            done.set_result(outcome)
            futures.append(done)
        return parallel._Slices(futures)


def _outcome(text: bytes = b"x", **options: Any) -> parallel._SliceOutcome:
    return parallel._SliceOutcome(block=text, count=1, **options)


def test_the_slices_come_back_in_slice_order_whichever_finishes_first() -> None:
    futures: List[Future[Any]] = [Future() for _ in range(4)]
    emit = parallel.FramedEmit("e", parallel._Slices(futures))
    for index in (3, 1, 0, 2):  # completion order is not slice order
        futures[index].set_result(_outcome(str(index).encode()))
    _, blocks, count = emit.join()
    assert blocks == [b"0", b"1", b"2", b"3"] and count == 4


def test_a_child_is_cut_once_its_parents_slices_are_in_and_never_before() -> None:
    first: Future[Any] = Future()
    parent = parallel.FramedEmit("parent", parallel._Slices([first]), columns=(INVOICE_NEED,))
    stub = _Stub({"child": [_outcome()]})
    later = parallel._Later(stub, "child", (0, 1), False, (), ((parent, (INVOICE_NEED,)),))  # type: ignore[arg-type]
    assert later.reach(block=False) is None and stub.cut == []
    first.set_result(_outcome(columns=(None,)))
    assert later.reach(block=False) is not None
    assert [(name, tables) for name, tables in stub.cut] == [
        ("child", (("parent", INVOICE_NEED, "dir"),))
    ]
    assert later.reach(block=False) is not None and len(stub.cut) == 1  # cut once


def test_a_child_waits_for_a_parent_declared_after_it_and_for_a_parent_that_is_a_child() -> None:
    top: Future[Any] = Future()
    grandparent = parallel.FramedEmit("top", parallel._Slices([top]), columns=(INVOICE_NEED,))
    stub = _Stub({"middle": [_outcome()], "bottom": [_outcome()]})
    middle = parallel._Later(
        stub, "middle", (0, 1), False, (INVOICE_NEED,), ((grandparent, (INVOICE_NEED,)),)  # type: ignore[arg-type]
    )
    parent = parallel.FramedEmit("middle", middle, columns=(INVOICE_NEED,))
    bottom = parallel._Later(stub, "bottom", (0, 1), False, (), ((parent, (INVOICE_NEED,)),))  # type: ignore[arg-type]
    assert bottom.reach(block=False) is None and stub.cut == []
    top.set_result(_outcome())
    # The join of the last level starts every level above it, parents first.
    assert [outcome.block for outcome in bottom] == [b"x"]
    assert [name for name, _ in stub.cut] == ["middle", "bottom"]


def test_a_refused_parent_gives_its_child_no_table_and_each_refusal_is_raised_in_its_turn() -> None:
    from flux_engine.generator.relations import FLX_3403

    refused = _outcome(generation_refusal=(FLX_3403, "the parent's refusal"))
    top: Future[Any] = Future()
    top.set_result(refused)
    parent = parallel.FramedEmit("parent", parallel._Slices([top]), columns=(INVOICE_NEED,))
    stub = _Stub({"child": [_outcome(generation_refusal=(FLX_3403, "the child's refusal"))]})
    child = parallel._Later(stub, "child", (0, 1), False, (), ((parent, (INVOICE_NEED,)),))  # type: ignore[arg-type]
    framed_child = parallel.FramedEmit("child", child)
    # The child is declared first: its refusal comes first, though its parent's came earlier in time.
    with pytest.raises(FluxError, match="the child's refusal"):
        framed_child.join()
    assert stub.cut == [("child", ())]
    with pytest.raises(FluxError, match="the parent's refusal"):
        parent.join()


def test_a_parent_whose_worker_stopped_gives_its_child_no_table_and_the_join_says_so() -> None:
    from concurrent.futures.process import BrokenProcessPool

    broken: Future[Any] = Future()
    broken.set_exception(BrokenProcessPool("a worker died"))
    parent = parallel.FramedEmit("parent", parallel._Slices([broken]), columns=(INVOICE_NEED,))
    stub = _Stub({"child": [_outcome()]})
    child = parallel._Later(stub, "child", (0, 1), False, (), ((parent, (INVOICE_NEED,)),))  # type: ignore[arg-type]
    assert [outcome.block for outcome in child] == [b"x"] and stub.cut == [("child", ())]
    with pytest.raises(RuntimeError, match="stopped before it finished"):
        parallel.FramedEmit("parent", parallel._Slices([broken])).join()


def test_an_export_into_a_directory_that_exists_leaves_it_alone(
    worker: Dict[str, Any], tmp_path: Path
) -> None:
    plan, root = worker["emits"]["account"][0], worker["root"]
    table = lifetimes.assemble(plan, root, ACCOUNT_NEED, _parts(worker, "account", ACCOUNT_NEED))
    assert table is not None
    taken = tmp_path / "taken"
    taken.mkdir()
    (taken / "mine.txt").write_text("not the export's to remove", "utf-8")
    assert not lifetime_files.export(table, taken)
    assert (taken / "mine.txt").read_text("utf-8") == "not the export's to remove"


def test_slices_whose_end_columns_are_missing_or_short_give_no_table(
    worker: Dict[str, Any],
) -> None:
    plan, root = worker["emits"]["account"][0], worker["root"]
    parts = _parts(worker, "account", ACCOUNT_NEED)
    first = parts[0]
    assert first is not None and first[2] is not None
    assert (
        lifetimes.assemble(plan, root, ACCOUNT_NEED, [(*first[:2], None, None), *parts[1:]]) is None
    )
    shorter = (first[0], first[1], first[2][:-1], first[3])
    assert lifetimes.assemble(plan, root, ACCOUNT_NEED, [shorter, *parts[1:]]) is None
    assert not lifetimes._store()


def test_a_parent_over_the_bound_is_asked_for_no_columns(
    worker: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    asked: List[Tuple[str, Tuple[Any, ...], int]] = []

    class Pool:
        def submit(self, expose_id: str, **options: Any) -> str:
            asked.append((expose_id, tuple(options["columns"]), len(options["after"])))
            return expose_id

    plans = {name: plan for name, (plan, _) in worker["emits"].items()}
    planned = [SimpleNamespace(expose=SimpleNamespace(expose_id=name)) for name in plans]
    parallel_plans = dict(enumerate(plans.values()))

    def submitted() -> Dict[str, Tuple[Tuple[Any, ...], int]]:
        asked.clear()
        pipeline._submit_emits(
            Pool(),  # type: ignore[arg-type]
            planned,  # type: ignore[arg-type]
            parallel_plans,
            lambda plan: (0, plan.rows),
            linked=True,
        )
        return {name: (columns, links) for name, columns, links in asked}

    whole = submitted()
    assert whole["invoice"][0] == (INVOICE_NEED,) and whole["payment"][1] == 1
    monkeypatch.setattr(lifetimes, "MOST_BYTES", 1000)
    assert all(columns == () and links == 0 for columns, links in submitted().values())


def test_a_table_that_cannot_be_made_is_no_table_and_never_an_error(
    worker: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    plan = worker["emits"]["account"][0]
    pool = SimpleNamespace(
        _tables_made={},
        _closing=False,
        _root=worker["root"],
        _emits=worker["emits"],
        _table_bytes=0,
        _scratch_directory=lambda: Path(worker["dir"]).parent,
    )
    outcomes = [parallel._SliceOutcome(columns=(None,))]

    def exhausted(*args: Any, **kwargs: Any) -> None:
        raise MemoryError

    monkeypatch.setattr(lifetimes, "assemble", exhausted)
    assert parallel.FramedPool._table(pool, "account", ACCOUNT_NEED, outcomes, 0) is None  # type: ignore[arg-type]
    assert pool._tables_made == {("account", ACCOUNT_NEED): None}

    pool._tables_made.clear()
    pool._closing = True  # a pool shutting down writes no table
    monkeypatch.undo()
    assert parallel.FramedPool._table(pool, "account", ACCOUNT_NEED, outcomes, 0) is None  # type: ignore[arg-type]
    assert plan.rows > 0


def test_arrays_that_are_not_arrays_of_the_right_kind_are_no_table(worker: Dict[str, Any]) -> None:
    plan, root = worker["emits"]["invoice"][0], worker["root"]
    ok = {
        "starts": np.zeros(plan.rows, dtype=np.int64),
        "has_start": np.zeros(plan.rows, dtype=bool),
    }
    assert lifetimes.adopt(plan, root, INVOICE_NEED, ok)
    lifetimes.clear()
    for broken in (
        {**ok, "starts": [0] * plan.rows},
        {**ok, "starts": np.zeros(plan.rows, dtype=">i8")},
        {**ok, "has_start": np.zeros(plan.rows, dtype=np.int64)},
        {**ok, "starts": np.zeros(plan.rows - 1, dtype=np.int64)},
        {**ok, "ends": np.zeros(plan.rows, dtype=np.int64)},
        {"starts": ok["starts"]},
    ):
        assert not lifetimes.adopt(plan, root, INVOICE_NEED, broken)  # type: ignore[arg-type]
        assert not lifetimes._store()
