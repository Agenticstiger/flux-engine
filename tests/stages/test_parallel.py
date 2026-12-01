# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""More than one job makes the run one job makes: the same rows, lines and digests.

The unit tests pin the pieces :mod:`flux_engine.stages._parallel` is made of:
the job count, when an emit is worth a worker, how the rows are cut, and which
refusal wins. The slow tests run the small telco bundle with its row count
raised past the point where workers start, once with one job and once with
three, and compare everything the run hands on.
"""

from __future__ import annotations

import os
import pickle
import subprocess
import sys
import threading
import time
from decimal import ROUND_UP, Context, localcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List

import pytest

from flux_engine.core.errors import ErrorCode, FluxError, is_registered
from flux_engine.core.errors import get as get_code
from flux_engine.core.seedtree import derive_root, digest_bytes
from flux_engine.generator.rows import build_plan, generate_rows
from flux_engine.seam.conform import render_row
from flux_engine.seam.contract import compile_expose
from flux_engine.seam.emit import row_line
from flux_engine.stages import _parallel as parallel
from flux_engine.stages import pipeline
from flux_engine.stages.apply import _emit_summary_line
from flux_engine.stages.plan import build_plan_document
from tests.bundles import bundle_with_rows

from .conftest import FIXTURE_BUNDLE, REPO_ROOT


def _bundle(tmp_path: Path, rows: int) -> Path:
    return bundle_with_rows(FIXTURE_BUNDLE, tmp_path / "bundle", rows)


# ---------------------------------------------------------------------------
# The pieces
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("jobs", [0, -1, True, False, 1.5, "2", None])
def test_a_job_count_is_a_positive_integer(jobs: Any) -> None:
    with pytest.raises(ValueError, match="positive integer"):
        parallel.require_jobs(jobs)


@pytest.mark.unit
def test_an_emit_gets_a_worker_only_when_it_has_rows_enough_for_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(parallel, "cpu_jobs", lambda: 16)
    least = parallel.MIN_ROWS_PER_JOB
    assert parallel.workers_for(0, 8) == 1
    assert parallel.workers_for(2 * least - 1, 8) == 1
    assert parallel.workers_for(2 * least, 8) == 2
    assert parallel.workers_for(100 * least, 8) == 8
    assert parallel.workers_for(100 * least, 1) == 1


@pytest.mark.unit
def test_never_more_workers_than_cpus(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(parallel, "cpu_jobs", lambda: 4)
    assert parallel.workers_for(10**9, 5000) == 4


@pytest.mark.unit
@pytest.mark.parametrize("rows,count", [(0, 4), (1, 4), (5, 10), (10, 3), (4096 * 9 + 7, 16)])
def test_the_slices_cover_every_row_once_in_order(rows: int, count: int) -> None:
    slices = parallel._slices(rows, count)
    assert [row for start, stop in slices for row in range(start, stop)] == list(range(rows))
    assert all(start < stop for start, stop in slices)
    assert len(slices) <= count


@pytest.mark.unit
def test_a_generation_refusal_anywhere_comes_before_a_framing_refusal() -> None:
    """One process generates every row before it renders any."""
    outcome = parallel._SliceOutcome
    refusals = [
        outcome(framing_refusal=(get_code("FLX-3202"), "row 3")),
        outcome(),
        outcome(generation_refusal=(get_code("FLX-5021"), "row 9000")),
        outcome(generation_refusal=(get_code("FLX-3402"), "row 12000")),
    ]
    assert parallel._first_refusal(refusals) == (get_code("FLX-5021"), "row 9000")
    framing_only = [
        outcome(),
        outcome(framing_refusal=(get_code("FLX-3202"), "row 9")),
        outcome(framing_refusal=(get_code("FLX-3203"), "row 20")),
    ]
    assert parallel._first_refusal(framing_only) == (get_code("FLX-3202"), "row 9")
    assert parallel._first_refusal([outcome(), outcome()]) is None


@pytest.mark.unit
@pytest.mark.parametrize("stage", ["generation", "framing"])
def test_a_worker_refusal_carries_its_catalog_entry_to_a_process_that_never_registered_it(
    monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    """The catalog fills by import, and a worker may import a module this process never does.

    A slice's refusal therefore travels with its entry, not its code alone, and this process
    raises it again from that entry, whatever its own catalog holds.
    """
    entry = ErrorCode("FLX-3999", "a refusal only a worker registers", "Raised by a slice.")
    assert not is_registered(entry.code)

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise FluxError(entry, "row 7")

    monkeypatch.setattr(parallel, "_take_run", lambda: None)
    monkeypatch.setitem(
        parallel._WORKER, "emits", {"e": (SimpleNamespace(counter_based=False), None)}
    )
    monkeypatch.setitem(parallel._WORKER, "root", None)
    if stage == "generation":
        monkeypatch.setattr(parallel, "new_tally", refuse)
    else:
        monkeypatch.setattr(parallel, "new_tally", lambda _plan: None)
        monkeypatch.setattr(parallel, "generate_row_slice", lambda *_a, **_k: ())
        monkeypatch.setattr(parallel, "written_rows", lambda _plan, rows: rows)
        monkeypatch.setattr(parallel, "frame_block", refuse)
    outcome = pickle.loads(pickle.dumps(parallel._run_slice(("e", 0, 10, False))))
    with pytest.raises(FluxError) as raised:
        parallel.FramedEmit("e", iter([outcome])).join()
    assert raised.value.code == entry
    assert raised.value.detail == "row 7"


@pytest.mark.unit
def test_a_worker_refusal_this_process_registers_is_raised_with_its_own_entry() -> None:
    """A carried entry is a copy; where this process holds the code, its own entry is raised."""
    own = get_code("FLX-3202")
    carried = pickle.loads(pickle.dumps(own))
    assert carried == own and carried is not own
    outcome = parallel._SliceOutcome(framing_refusal=(carried, "row 3"))
    with pytest.raises(FluxError) as raised:
        parallel.FramedEmit("e", iter([outcome])).join()
    assert raised.value.code is own


@pytest.mark.unit
def test_execute_refuses_a_job_count_before_doing_any_work(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="positive integer"):
        pipeline.execute(tmp_path / "no-such-bundle", jobs=0)


# ---------------------------------------------------------------------------
# A whole run
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.integration
@pytest.mark.skipif(parallel.cpu_jobs() < 2, reason="one CPU: every emit stays in one process")
def test_three_jobs_make_the_run_one_job_makes(tmp_path: Path) -> None:
    rows = 3 * parallel.MIN_ROWS_PER_JOB + 11
    assert parallel.workers_for(rows, 3) == min(3, parallel.cpu_jobs())
    bundle = _bundle(tmp_path, rows)

    one = pipeline.execute(bundle, jobs=1)
    # The caller's own decimal context reaches neither this process's
    # arithmetic nor the workers'.
    with localcontext(Context(prec=5, rounding=ROUND_UP)):
        three = pipeline.execute(bundle, jobs=3)

    assert build_plan_document(three) == build_plan_document(one)
    assert len(three.emits) == len(one.emits)
    for mine, theirs in zip(three.emits, one.emits, strict=True):
        assert mine.result == theirs.result
        # Workers keep the rows and hand back the lines every digest is over.
        assert mine.rows == theirs.rows or mine.processes > 1
        assert mine.writer.lines() == theirs.writer.lines()
    # The generated emit really went through the workers: a writer built from
    # framed lines has no sink, while one process writes through a NullSink.
    generated = [e for e in three.emits if e.plan is not None and e.plan.rows == rows]
    assert generated and all(e.writer.sink is None for e in generated)
    assert all(e.processes == min(3, parallel.cpu_jobs()) for e in generated)
    assert all(e.writer.sink is not None and e.processes == 1 for e in one.emits)


# ---------------------------------------------------------------------------
# The workers' surroundings
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("before", [None, "", "1"])
def test_children_start_with_a_safe_path_and_the_setting_is_put_back(
    before: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    if before is None:
        monkeypatch.delenv("PYTHONSAFEPATH", raising=False)
    else:
        monkeypatch.setenv("PYTHONSAFEPATH", before)
    with parallel._children_without_the_working_directory():
        assert os.environ["PYTHONSAFEPATH"] == "1"
    assert os.environ.get("PYTHONSAFEPATH") == before


@pytest.mark.unit
def test_a_pool_never_asks_for_more_workers_than_the_platform_allows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(parallel, "cpu_jobs", lambda: 128)
    monkeypatch.setattr(parallel, "_platform_max_workers", lambda: 61)
    assert parallel.workers_for(10**9, 100) == 61


@pytest.mark.unit
def test_before_python_3_13_the_cpu_count_is_the_affinity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delattr(os, "process_cpu_count", raising=False)
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: {0, 2, 5}, raising=False)
    assert parallel.cpu_jobs() == 3


_WORKERS_UNDER_FLAGS = (
    "from flux_engine.stages import _parallel; print(_parallel.workers_for(10**6, 4))"
)


@pytest.mark.integration
@pytest.mark.skipif(parallel.cpu_jobs() < 2, reason="one CPU: every emit stays in one process")
@pytest.mark.parametrize("flags,in_process", [(["-E"], True), (["-P"], False), ([], False)])
def test_a_parent_whose_children_would_ignore_pythonsafepath_makes_rows_itself(
    flags: List[str], in_process: bool
) -> None:
    """``-E`` children ignore ``PYTHONSAFEPATH``; ``-P`` keeps the path safe by itself."""
    # From the repository root, so that ``-c`` imports this tree even under ``-E``.
    done = subprocess.run(
        [sys.executable, *flags, "-c", _WORKERS_UNDER_FLAGS],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    workers = int(done.stdout.strip())
    assert (workers == 1) is in_process


_PLANTED = """\
import os
with open(os.environ["FLUX_TEST_MARKER"], "a") as marker:
    marker.write("imported from the working directory\\n")
raise ImportError("a planted module")
"""

_RUN_TWO_JOBS = """\
import sys
from flux_engine.stages import pipeline

if __name__ == "__main__":
    result = pipeline.execute(sys.argv[1], jobs=2)
    print(result.emits[0].result.output_digest.value)
"""


@pytest.mark.slow
@pytest.mark.integration
@pytest.mark.skipif(parallel.cpu_jobs() < 2, reason="one CPU: every emit stays in one process")
def test_a_package_in_the_working_directory_is_not_imported_by_a_worker(
    tmp_path: Path,
) -> None:
    """A checked-out bundle cannot put code in front of the standard library."""
    bundle = _bundle(tmp_path, 2 * parallel.MIN_ROWS_PER_JOB + 1)
    work = tmp_path / "work"
    (work / "multiprocessing").mkdir(parents=True)
    (work / "multiprocessing" / "__init__.py").write_text(_PLANTED)
    script = tmp_path / "scripts" / "run_two_jobs.py"
    script.parent.mkdir()
    script.write_text(_RUN_TWO_JOBS)
    marker = tmp_path / "marker.txt"

    done = subprocess.run(
        [sys.executable, str(script), str(bundle)],
        cwd=work,
        env={**os.environ, "FLUX_TEST_MARKER": str(marker)},
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip().startswith("sha256:")
    assert not marker.exists(), marker.read_text()


_KILLED_PARENT = """\
import multiprocessing
import os
import time
from concurrent.futures import ProcessPoolExecutor

from flux_engine.stages import _parallel


def pid(_):
    time.sleep(0.2)
    return os.getpid()


if __name__ == "__main__":
    pool = ProcessPoolExecutor(
        2,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=_parallel._exit_with_parent,
    )
    print(*sorted(set(pool.map(pid, range(8)))), flush=True)
    time.sleep(600)
"""


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.slow
@pytest.mark.integration
@pytest.mark.skipif(sys.platform == "win32", reason="signals and pids are POSIX here")
def test_workers_end_when_the_process_that_started_them_is_killed(tmp_path: Path) -> None:
    script = tmp_path / "killed_parent.py"
    script.write_text(_KILLED_PARENT)
    parent = subprocess.Popen(
        [sys.executable, str(script)], stdout=subprocess.PIPE, text=True, cwd=tmp_path
    )
    try:
        assert parent.stdout is not None
        workers = [int(pid) for pid in parent.stdout.readline().split()]
        assert workers and all(_alive(pid) for pid in workers)
    finally:
        parent.kill()
        parent.wait(timeout=30)
    deadline = time.monotonic() + 30
    while any(_alive(pid) for pid in workers) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not [pid for pid in workers if _alive(pid)]


# ---------------------------------------------------------------------------
# One budget for every run in the process
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_runs_in_one_process_share_one_worker_per_cpu(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(parallel, "cpu_jobs", lambda: 8)
    budget = parallel._WorkerBudget()
    with budget.reserve(6) as first:
        assert first == 6
        with budget.reserve(6) as second:
            assert second == 2
            with budget.reserve(4) as third:
                assert third == 1  # nothing left: this run makes its rows itself
    with budget.reserve(8) as again:
        assert again == 8


@pytest.mark.unit
def test_reserve_workers_draws_on_the_one_budget_of_the_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(parallel, "cpu_jobs", lambda: 8)
    with parallel.reserve_workers(6) as first:
        with parallel.reserve_workers(6) as second:
            assert (first, second) == (6, 2)
    with parallel.reserve_workers(8) as again:
        assert again == 8


@pytest.mark.integration
def test_a_run_makes_its_rows_itself_when_other_runs_hold_every_worker(
    tmp_path: Path,
) -> None:
    """The pipeline asks the process's budget, not a budget of its own."""
    rows = 3 * parallel.MIN_ROWS_PER_JOB + 11
    bundle = _bundle(tmp_path, rows)
    with parallel.reserve_workers(parallel.cpu_jobs()):
        held = pipeline.execute(bundle, jobs=3)
    generated = [e for e in held.emits if e.plan is not None and e.plan.rows == rows]
    assert generated and all(e.processes == 1 for e in generated)
    assert all(e.writer.sink is not None for e in generated)


@pytest.mark.unit
def test_a_run_that_fails_gives_its_workers_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(parallel, "cpu_jobs", lambda: 4)
    budget = parallel._WorkerBudget()
    with pytest.raises(RuntimeError):
        with budget.reserve(4):
            raise RuntimeError("the emit failed")
    with budget.reserve(4) as granted:
        assert granted == 4


@pytest.mark.unit
def test_the_summary_says_how_many_processes_made_an_emit() -> None:
    def emitted(source_plan: Any, processes: int) -> Any:
        return SimpleNamespace(
            resolved=SimpleNamespace(expose_id="moments"),
            result=SimpleNamespace(rows=9000),
            source="generator" if source_plan else "scenario",
            processes=processes,
        )

    def line(*outcomes: Any) -> str:
        return _emit_summary_line(SimpleNamespace(emits=outcomes))  # type: ignore[arg-type]

    assert line(emitted(True, 1)) == "emitted moments: 9000 rows (generator)"
    assert line(emitted(True, 4)) == "emitted moments: 9000 rows (generator, 4 processes)"
    assert line(emitted(False, 1)) == "emitted moments: 9000 rows (scenario)"


# ---------------------------------------------------------------------------
# A refusal raised inside a worker
# ---------------------------------------------------------------------------

_SEAM = "sha256:" + "1" * 64


def _stream_plan(expose_id: str, ranges: Any, rows: int, sim_id: str) -> Any:
    """A plan of *rows* rows of a stream whose columns, ``{name: (type, min, max)}``, draw in ranges."""
    expose = compile_expose(
        {
            "exposeId": expose_id,
            "kind": "stream",
            "contract": {
                "schema": [{"name": name, "type": kind} for name, (kind, _, _) in ranges.items()]
            },
            "binding": {"platform": "kafka", "format": "kafka_topic", "location": {"topic": "t"}},
        }
    )
    fidelity = {
        "columns": {
            name: {"range": {"min": low, "max": high}} for name, (_, low, high) in ranges.items()
        }
    }
    plan = build_plan(expose, sim_id=sim_id, seam_digest=_SEAM, rows=rows, fidelity=fidelity)
    return plan, expose, derive_root(digest_bytes(_SEAM), 42)


def _refused_on_every_row(rows: int) -> Any:
    """A plan whose every row is refused when rendered: four integer digits in DECIMAL(5,2)."""
    return _stream_plan(
        "amounts", {"amount": ("DECIMAL(5,2)", "1000", "9000")}, rows, "sim-refusal"
    )


def _rendered(rows: int, sim_id: str = "sim-early") -> Any:
    """A plan every row of which renders: an INT and a DECIMAL column."""
    ranges = {"n": ("INT", "1", "9"), "d": ("DECIMAL(7,2)", "1", "99")}
    return _stream_plan("fine", ranges, rows, sim_id)


@pytest.mark.slow
@pytest.mark.integration
@pytest.mark.skipif(parallel.cpu_jobs() < 2, reason="one CPU: every emit stays in one process")
def test_a_refusal_in_a_worker_is_the_refusal_one_process_raises() -> None:
    """Every slice is refused; the run must report the one at row 0, as one process does."""
    plan, expose, root = _refused_on_every_row(3 * parallel.MIN_ROWS_PER_JOB + 7)
    with pytest.raises(FluxError) as alone:
        for index, row in enumerate(generate_rows(plan, root=root)):
            render_row(row, expose, row_index=index)
    with pytest.raises(FluxError) as pooled:
        parallel.generate_framed(plan, root=root, expose=expose, workers=3)
    assert pooled.value.code is alone.value.code
    assert str(pooled.value) == str(alone.value)
    assert "row 0," in str(pooled.value)


@pytest.mark.slow
@pytest.mark.integration
@pytest.mark.skipif(parallel.cpu_jobs() < 2, reason="one CPU: every emit stays in one process")
def test_a_failed_run_waits_for_its_workers_before_giving_them_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No worker is alive when the error reaches the caller, who then frees its share."""
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor

    real_map = ProcessPoolExecutor.map

    def map_then_fail(self: Any, fn: Any, *iterables: Any, **options: Any) -> Any:
        results = real_map(self, fn, *iterables, **options)

        def read() -> Any:
            yield next(results)
            raise RuntimeError("the run stopped reading its slices")

        return read()

    monkeypatch.setattr(ProcessPoolExecutor, "map", map_then_fail)
    plan, expose, root = _refused_on_every_row(3 * parallel.MIN_ROWS_PER_JOB + 7)
    with pytest.raises(RuntimeError, match="stopped reading"):
        parallel.generate_framed(plan, root=root, expose=expose, workers=3)
    assert multiprocessing.active_children() == []


@pytest.mark.slow
@pytest.mark.integration
@pytest.mark.skipif(parallel.cpu_jobs() < 2, reason="one CPU: every emit stays in one process")
def test_a_run_whose_slices_cannot_all_be_handed_out_waits_for_its_workers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other way out: map itself fails once the workers have started."""
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor

    real_map = ProcessPoolExecutor.map

    def start_then_fail(self: Any, fn: Any, *iterables: Any, **options: Any) -> Any:
        real_map(self, fn, *iterables, **options)
        raise RuntimeError("the slices could not all be handed out")

    monkeypatch.setattr(ProcessPoolExecutor, "map", start_then_fail)
    plan, expose, root = _refused_on_every_row(3 * parallel.MIN_ROWS_PER_JOB + 7)
    with pytest.raises(RuntimeError, match="handed out"):
        parallel.generate_framed(plan, root=root, expose=expose, workers=3)
    assert multiprocessing.active_children() == []


class _SafePathUnwritten(dict):  # type: ignore[type-arg]
    """An environment that refuses any change to PYTHONSAFEPATH (pytest writes its own keys)."""

    def __setitem__(self, key: Any, value: Any) -> None:
        if key == "PYTHONSAFEPATH":
            raise AssertionError("PYTHONSAFEPATH was written")
        super().__setitem__(key, value)

    def __delitem__(self, key: Any) -> None:
        if key == "PYTHONSAFEPATH":
            raise AssertionError("PYTHONSAFEPATH was removed")
        super().__delitem__(key)

    def pop(self, key: Any, *default: Any) -> Any:
        if key == "PYTHONSAFEPATH":
            raise AssertionError("PYTHONSAFEPATH was removed")
        return super().pop(key, *default)


@pytest.mark.unit
def test_children_that_start_safe_already_leave_the_environment_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watched = _SafePathUnwritten({**os.environ, "PYTHONSAFEPATH": "1"})
    monkeypatch.setattr(os, "environ", watched)
    with parallel._children_without_the_working_directory():
        assert os.environ["PYTHONSAFEPATH"] == "1"


# ---------------------------------------------------------------------------
# One pool for the whole run
# ---------------------------------------------------------------------------

_STAR = REPO_ROOT / "tests" / "fixtures" / "related-star"


def _star_with_two_large_emits(tmp_path: Path) -> Path:
    import shutil

    target = tmp_path / "star"
    shutil.copytree(_STAR, target)
    path = target / "simulation.flux.yml"
    text = path.read_text(encoding="utf-8")
    assert "rows: 500\n" in text and "rows: 4000\n" in text
    path.write_text(
        text.replace("rows: 500\n", "rows: 9000\n").replace("rows: 4000\n", "rows: 13000\n"),
        encoding="utf-8",
    )
    return target


@pytest.mark.slow
@pytest.mark.integration
@pytest.mark.skipif(parallel.cpu_jobs() < 2, reason="one CPU: every emit stays in one process")
def test_a_run_starts_one_pool_for_every_emit_and_makes_the_bytes_one_job_makes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _star_with_two_large_emits(tmp_path)
    built: List[List[str]] = []
    real = parallel.FramedPool.bind

    def counting(self: Any, emits: Any, **kwargs: Any) -> None:
        built.append(sorted(emits))
        real(self, emits, **kwargs)

    monkeypatch.setattr(parallel.FramedPool, "bind", counting)
    many = pipeline.execute(bundle, jobs=3)
    # Every emit worth workers is in the one pool, and each worker is handed all of
    # their plans once.
    assert built == [["customer", "store_sales"]]
    in_pool = {e.resolved.expose_id for e in many.emits if e.processes > 1}
    assert in_pool == {"customer", "store_sales"}

    one = pipeline.execute(bundle, jobs=1)
    for mine, theirs in zip(many.emits, one.emits, strict=True):
        assert mine.result == theirs.result
        assert mine.writer.lines() == theirs.writer.lines()


@pytest.mark.unit
@pytest.mark.skipif(sys.platform == "win32", reason="the forkserver is a POSIX start method")
def test_workers_start_from_a_forkserver_with_the_engine_loaded() -> None:
    context = parallel._context()
    assert context.get_start_method() == "forkserver"


@pytest.mark.unit
def test_workers_spawn_where_there_is_no_forkserver(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(parallel.sys, "platform", "win32")
    assert parallel._context().get_start_method() == "spawn"


@pytest.mark.slow
@pytest.mark.integration
@pytest.mark.skipif(parallel.cpu_jobs() < 2, reason="one CPU: every emit stays in one process")
def test_an_emits_refusal_is_the_one_process_gives_while_other_emits_are_in_flight() -> None:
    """Slices of two emits are in the pool together; joining the refused one raises its refusal."""
    import multiprocessing

    bad_plan, bad_expose, root = _refused_on_every_row(3 * parallel.MIN_ROWS_PER_JOB + 7)
    good_expose = compile_expose(
        {
            "exposeId": "fine",
            "kind": "stream",
            "contract": {"schema": [{"name": "n", "type": "INT"}]},
            "binding": {"platform": "kafka", "format": "kafka_topic", "location": {"topic": "t"}},
        }
    )
    good_plan = build_plan(
        good_expose,
        sim_id="sim-refusal",
        seam_digest=_SEAM,
        rows=3 * parallel.MIN_ROWS_PER_JOB + 7,
        fidelity={"columns": {"n": {"range": {"min": "1", "max": "9"}}}},
    )
    emits = {"amounts": (bad_plan, bad_expose), "fine": (good_plan, good_expose)}
    with pytest.raises(FluxError) as alone:
        for index, row in enumerate(generate_rows(bad_plan, root=root)):
            render_row(row, bad_expose, row_index=index)
    with pytest.raises(FluxError) as pooled:
        with parallel.framed_pool(emits, root=root, workers=3) as pool:
            refused = pool.submit("amounts")
            fine = pool.submit("fine")
            refused.join()
    assert (pooled.value.code, str(pooled.value)) == (alone.value.code, str(alone.value))
    assert fine is not None and multiprocessing.active_children() == []


@pytest.mark.slow
@pytest.mark.integration
@pytest.mark.skipif(parallel.cpu_jobs() < 2, reason="one CPU: every emit stays in one process")
def test_a_worker_slice_is_framed_a_column_at_a_time_in_the_bytes_the_row_renderer_gives() -> None:
    good, _, root = _rendered(3 * parallel.MIN_ROWS_PER_JOB + 7, sim_id="sim-frame")
    rows = generate_rows(good, root=root)
    by_row = [row_line(render_row(row, good.expose, row_index=i)) for i, row in enumerate(rows)]
    for jobs in (2, 3):
        _, lines = parallel.generate_framed(good, root=root, expose=good.expose, workers=jobs)
        assert lines == by_row


def _square(value: int) -> int:
    return value * value


@pytest.mark.unit
def test_map_in_pool_keeps_the_order_of_its_tasks_and_runs_small_jobs_here() -> None:
    assert parallel.map_in_pool(_square, [3, 1, 2], 1) == [9, 1, 4]
    assert parallel.map_in_pool(_square, [5], 8) == [25]


@pytest.mark.slow
@pytest.mark.integration
@pytest.mark.skipif(parallel.cpu_jobs() < 2, reason="one CPU: every task stays in one process")
def test_map_in_pool_uses_workers_and_gives_their_share_back() -> None:
    import multiprocessing

    assert parallel.map_in_pool(_square, list(range(20)), 3) == [n * n for n in range(20)]
    assert multiprocessing.active_children() == []
    with parallel.reserve_workers(parallel.cpu_jobs()):
        assert parallel.map_in_pool(_square, [1, 2, 3], 3) == [1, 4, 9]


# ---------------------------------------------------------------------------
# A slice comes back as one block, from a pool started before the plans exist
# ---------------------------------------------------------------------------


def _one_process(plan: Any, expose: Any, root: Any) -> bytes:
    rows = generate_rows(plan, root=root)
    return b"".join(row_line(render_row(row, expose, row_index=i)) for i, row in enumerate(rows))


def _pools_started() -> None:
    """Wait for every thread that starts a pool's workers, and with it any shutdown it was left."""
    for thread in threading.enumerate():
        if thread.name == "flux-pool-start":
            thread.join(timeout=120)


@pytest.fixture()
def starts_safe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Children keep the working directory off their path with nothing changed, as under fluxsim."""
    monkeypatch.setenv("PYTHONSAFEPATH", "1")


@pytest.mark.slow
@pytest.mark.integration
@pytest.mark.skipif(parallel.cpu_jobs() < 2, reason="one CPU: every emit stays in one process")
def test_a_slice_comes_back_from_its_worker_as_one_block_of_its_lines() -> None:
    plan, expose, root = _rendered(3 * parallel.MIN_ROWS_PER_JOB + 7)
    with parallel.framed_pool({"fine": (plan, expose)}, root=root, workers=3) as pool:
        rows, blocks, count = pool.submit("fine").join()
    assert rows == () and count == plan.rows
    assert len(blocks) == len(parallel._slices(plan.rows, 3 * parallel._SLICES_PER_WORKER))
    assert b"".join(blocks) == _one_process(plan, expose, root)


@pytest.mark.slow
@pytest.mark.integration
@pytest.mark.skipif(parallel.cpu_jobs() < 3, reason="fewer than three CPUs for three workers")
def test_an_early_pool_starts_every_worker_before_any_plan_and_makes_the_bytes_of_one_process(
    starts_safe: None,
) -> None:
    import multiprocessing

    plan, expose, root = _rendered(3 * parallel.MIN_ROWS_PER_JOB + 7)
    before = parallel._BUDGET._in_use
    early = parallel.EarlyPool()
    assert early.start([plan.rows, 10], 3) == 3
    started = early._pool
    assert started is not None
    _pools_started()
    # Every worker is up and waits, in its first task, for plans no one has handed over.
    assert len(started._pool._processes) == 3 and not started._bound
    emits = {"fine": (plan, expose)}
    with parallel.run_pool(emits, root=root, workers=3, early=early) as (pool, processes):
        assert pool is started and processes == 3
        _, blocks, count = pool.submit("fine").join()
    assert count == plan.rows and b"".join(blocks) == _one_process(plan, expose, root)
    assert multiprocessing.active_children() == []
    assert parallel._BUDGET._in_use == before


@pytest.mark.slow
@pytest.mark.integration
@pytest.mark.skipif(parallel.cpu_jobs() < 2, reason="one CPU: every emit stays in one process")
def test_an_early_pool_closed_before_any_plan_ends_its_workers_and_gives_them_back(
    starts_safe: None,
) -> None:
    import multiprocessing

    before = parallel._BUDGET._in_use
    early = parallel.EarlyPool()
    assert early.start([3 * parallel.MIN_ROWS_PER_JOB], 2) == 2
    assert early._pool is not None
    early.close(failed=True)  # the run was refused before it reached its rows
    _pools_started()
    assert multiprocessing.active_children() == []
    assert parallel._BUDGET._in_use == before


@pytest.mark.slow
@pytest.mark.integration
@pytest.mark.skipif(parallel.cpu_jobs() < 3, reason="fewer than three CPUs for three workers")
def test_an_early_pool_of_another_size_gives_way_to_the_pool_the_plans_call_for(
    starts_safe: None,
) -> None:
    import multiprocessing

    plan, expose, root = _rendered(3 * parallel.MIN_ROWS_PER_JOB + 7)
    early = parallel.EarlyPool()
    assert early.start([2 * parallel.MIN_ROWS_PER_JOB], 3) == 2  # the declared rows fell short
    guessed = early._pool
    assert guessed is not None
    emits = {"fine": (plan, expose)}
    with parallel.run_pool(emits, root=root, workers=3, early=early) as (pool, processes):
        assert pool is not guessed and processes == 3
        _, blocks, _ = pool.submit("fine").join()
    assert b"".join(blocks) == _one_process(plan, expose, root)
    assert multiprocessing.active_children() == []
    assert guessed._closing and guessed._started


def _refuse_to_load() -> Any:
    raise RuntimeError("these plans cannot be taken in")


class _NotLoadable:
    """Pickles in this process; a worker that unpickles it raises."""

    def __reduce__(self) -> Any:
        return (_refuse_to_load, ())


@pytest.mark.slow
@pytest.mark.integration
@pytest.mark.skipif(parallel.cpu_jobs() < 2, reason="one CPU: every emit stays in one process")
def test_a_worker_that_cannot_take_the_plans_in_fails_the_run_instead_of_waiting() -> None:
    import multiprocessing

    plan, expose, root = _rendered(3 * parallel.MIN_ROWS_PER_JOB + 7)
    emits = {"fine": (plan, expose), "broken": (plan, _NotLoadable())}
    with pytest.raises(RuntimeError, match="cannot be taken in"):
        with parallel.framed_pool(emits, root=root, workers=2) as pool:  # type: ignore[arg-type]
            pool.submit("fine").join()
    assert multiprocessing.active_children() == []


def _writers_of_copies() -> set[threading.Thread]:
    """The threads of this process that write queued objects into a pipe for other processes."""
    return {thread for thread in threading.enumerate() if thread.name == "QueueFeederThread"}


@pytest.mark.slow
@pytest.mark.integration
@pytest.mark.skipif(parallel.cpu_jobs() < 3, reason="fewer than three CPUs for three workers")
@pytest.mark.parametrize("ending", ["fewer slices than workers", "refused after the slices"])
def test_a_pool_leaves_no_copy_of_the_plans_behind_however_its_run_ends(
    monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    # Plans larger than a pipe holds: a copy no worker takes would keep the thread writing it
    # waiting for a reader, and the plans with it, for as long as this process lives.
    pairings = parallel._pairings
    monkeypatch.setattr(
        parallel,
        "_pairings",
        lambda emits, root: {**pairings(emits, root), ("padding",): b"x" * (4 << 20)},
    )
    plan, expose, root = _rendered(3 * parallel.MIN_ROWS_PER_JOB + 7)
    before = _writers_of_copies()
    for _ in range(4):
        if ending == "fewer slices than workers":
            with parallel.framed_pool({"fine": (plan, expose)}, root=root, workers=3) as pool:
                pool.submit("fine", rows=(0, 2)).join()
            continue
        with pytest.raises(LookupError, match="refused once its slices"):
            with parallel.framed_pool({"fine": (plan, expose)}, root=root, workers=3) as pool:
                pool.submit("fine")
                raise LookupError("the run is refused once its slices are handed out")
    left = _writers_of_copies() - before
    for thread in left:
        thread.join(timeout=30)
    assert [thread for thread in left if thread.is_alive()] == []


@pytest.mark.unit
def test_no_pool_starts_early_where_its_workers_would_need_the_environment_changed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PYTHONSAFEPATH", raising=False)
    monkeypatch.setattr(parallel, "cpu_jobs", lambda: 8)
    if sys.flags.safe_path:
        pytest.skip("this interpreter runs with -P: its children start safe already")
    early = parallel.EarlyPool()
    assert early.start([100 * parallel.MIN_ROWS_PER_JOB], 4) == 0
    assert early._pool is None


@pytest.mark.unit
def test_an_early_pool_is_sized_from_the_declared_rows_as_a_run_sizes_its_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(parallel, "cpu_jobs", lambda: 16)
    least = parallel.MIN_ROWS_PER_JOB
    # An emit too small for two workers is made in the run's own process, and is no worker's.
    assert parallel.pooled_rows([2 * least - 1, 3 * least, 5 * least], 8) == 8 * least
    assert parallel.workers_for(parallel.pooled_rows([2 * least - 1, 3 * least], 8), 8) == 3
    assert parallel.pooled_rows([2 * least - 1], 8) == 0


@pytest.mark.slow
@pytest.mark.integration
@pytest.mark.skipif(parallel.cpu_jobs() < 3, reason="fewer than three CPUs for three workers")
def test_a_run_starts_its_pool_right_after_the_load_and_makes_the_bytes_one_job_makes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, starts_safe: None
) -> None:
    bundle = _star_with_two_large_emits(tmp_path)
    events: List[str] = []

    def noted(owner: Any, name: str, note: Any) -> None:
        real = getattr(owner, name)

        def call(*args: Any, **kwargs: Any) -> Any:
            found = real(*args, **kwargs)
            events.append(note(args, found))
            return found

        monkeypatch.setattr(owner, name, call)

    noted(pipeline, "load_bundle", lambda args, found: "load")
    noted(parallel.EarlyPool, "start", lambda args, found: f"pool of {found}")
    noted(pipeline, "materialise_population", lambda args, found: "simulate")
    noted(
        parallel.FramedPool,
        "bind",
        lambda args, found: f"plans for {sorted(args[1])}, early={args[0]._starter is not None}",
    )
    many = pipeline.execute(bundle, jobs=3)
    assert events == [
        "load",
        "pool of 3",
        "simulate",
        "plans for ['customer', 'store_sales'], early=True",
    ]
    assert {e.resolved.expose_id for e in many.emits if e.processes == 3} == {
        "customer",
        "store_sales",
    }
    monkeypatch.undo()
    one = pipeline.execute(bundle, jobs=1)
    for mine, theirs in zip(many.emits, one.emits, strict=True):
        assert mine.result == theirs.result
        assert mine.writer.stream_bytes() == theirs.writer.stream_bytes()


@pytest.mark.slow
@pytest.mark.integration
@pytest.mark.skipif(parallel.cpu_jobs() < 3, reason="fewer than three CPUs for three workers")
def test_a_run_stopped_after_its_pool_started_ends_its_workers_and_gives_them_back(
    tmp_path: Path, starts_safe: None
) -> None:
    import multiprocessing

    bundle = _star_with_two_large_emits(tmp_path)
    before = parallel._BUDGET._in_use
    with pytest.raises(pipeline.PlannedRowsAboveCeiling) as pooled:
        pipeline.execute(bundle, jobs=3, most_rows=10)
    with pytest.raises(pipeline.PlannedRowsAboveCeiling) as alone:
        pipeline.execute(bundle, jobs=1, most_rows=10)
    assert str(pooled.value) == str(alone.value)
    _pools_started()
    assert multiprocessing.active_children() == []
    assert parallel._BUDGET._in_use == before
