# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The benchmark harness's own rules: its verdicts, its readers of the machine and its targets.

``tools/perfbench`` is outside the test paths, so its rules are held here: how a per-PR cell is
judged against its spread, how job counts are named without a core count, how the targets file
is judged (a target that read nothing fails), which exit code wins, and how ``/proc`` and sysfs
are read on Linux. None of it runs the engine; ``tests/stages/test_parallel_repeated_work.py``
runs the probe.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import tarfile
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, List

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS = REPO_ROOT / "tools" / "perfbench"


def _load(name: str, path: Path) -> ModuleType:
    if str(TOOLS) not in sys.path:
        sys.path.insert(0, str(TOOLS))
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # a dataclass looks its module up while the class is made
    spec.loader.exec_module(module)
    return module


bench = _load("perfbench_cli", TOOLS / "perfbench.py")
system = _load("perfbench_system", TOOLS / "perfbench_system.py")
verdicts = _load("perfbench_targets", TOOLS / "perfbench_targets.py")
probe = _load("perfbench_probe_hooks", TOOLS / "probe" / "_perfbench_probe.py")
ceiling = _load("perfbench_ceiling", TOOLS / "perfbench_ceiling.py")

pytestmark = pytest.mark.unit

TOPOLOGY = {"usable_cpus": 16, "equal_cores": 12}


# -- the per-PR rule ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "slower", "faster", "gain"),
    [
        ([1.02, 1.04, 1.06], False, False, -2.0),
        ([1.10, 1.11, 1.12], True, False, -10.0),
        ([0.80, 0.81, 0.82], False, True, 20.0),
    ],
    ids=["inside-the-spread", "past-the-spread", "saves-more-than-the-spread"],
)
def test_a_change_is_judged_against_the_larger_spread(
    change: List[float], slower: bool, faster: bool, gain: float
) -> None:
    cell = verdicts.compare_cell([1.00, 1.03, 1.05], change)

    assert (cell["slower"], cell["faster_beyond_band"], cell["gain_pct"]) == (slower, faster, gain)
    assert cell["band_pct"] == 5.0


def test_a_cell_with_no_runs_is_refused() -> None:
    with pytest.raises(ValueError):
        verdicts.compare_cell([], [1.0])


def test_the_predicted_gains_are_read_as_world_at_jobs() -> None:
    assert verdicts.parse_predict("links@16=3%, links-xl@equal-cores=10") == [
        ("links", "16", 3.0),
        ("links-xl", "equal-cores", 10.0),
    ]
    for wrong in ("links=3%", "links@foo=3%", "links@0=3%"):
        with pytest.raises(ValueError):
            verdicts.parse_predict(wrong)


def _entry(fingerprints: Dict[str, Dict[str, Dict[str, str]]]) -> Dict[str, Any]:
    trees = {}
    for label, per_jobs in fingerprints.items():
        jobs = {
            j: {"best_wall": 1.0, "median_wall": 1.0, "runs": [{"fingerprint": fp}]}
            for j, fp in per_jobs.items()
        }
        trees[label] = {"jobs": jobs, "fingerprint": per_jobs["1"]}
    return {"trees": trees}


def test_a_change_that_differs_only_at_several_jobs_is_a_changed_byte() -> None:
    same, other = {"emits/a": "1"}, {"emits/a": "2"}
    entry = _entry({"A": {"1": same, "4": same}, "B": {"1": same, "4": other}})
    plan = bench.Plan(
        [bench.Tree(None, sys.executable, "A"), bench.Tree(None, sys.executable, "B")],
        system.IdleGate(0),
        1,
        0,
        Path("."),
        per_pr=True,
    )
    res = bench.Results()

    bench._compare_trees(res, bench.CASES["counts"], plan, entry, [1, 4])

    assert res.mismatches and "jobs=4" in res.mismatches[0] and not res.problems


# -- job counts without a core count ----------------------------------------------------------


@pytest.mark.parametrize(
    ("topology", "ladder"),
    [
        ({"usable_cpus": 16, "equal_cores": 12}, [1, 2, 4, 8, 12, 16]),
        ({"usable_cpus": 8, "equal_cores": 8}, [1, 2, 4, 8]),
        ({"usable_cpus": 6, "equal_cores": 6}, [1, 2, 4, 6]),
        ({"usable_cpus": 1, "equal_cores": 1}, [1]),
    ],
)
def test_the_ladder_follows_the_machine(topology: Dict[str, int], ladder: List[int]) -> None:
    assert system.resolve_jobs("ladder", topology) == ladder


def test_named_job_counts_resolve_on_the_machine() -> None:
    assert system.resolve_jobs("1,4,equal-cores,all-cpus", TOPOLOGY) == [1, 4, 12, 16]
    assert system.resolve_jobs("4,4,all-cpus,16", TOPOLOGY) == [4, 16]
    with pytest.raises(ValueError):
        system.resolve_jobs("twelve", TOPOLOGY)
    with pytest.raises(ValueError):
        system.resolve_jobs("0", TOPOLOGY)


def test_a_linux_cpu_list_is_read() -> None:
    assert system.parse_cpu_list("0-3,8,10-11\n") == [0, 1, 2, 3, 8, 10, 11]


def _cpu(sysfs: Path, cpu: int, capacity: int) -> None:
    path = sysfs / "devices" / "system" / "cpu" / f"cpu{cpu}"
    path.mkdir(parents=True)
    (path / "cpu_capacity").write_text(f"{capacity}\n")


def test_the_fastest_cores_are_read_from_a_hybrid_processors_sysfs(tmp_path: Path) -> None:
    core = tmp_path / "devices" / "cpu_core"
    core.mkdir(parents=True)
    (core / "cpus").write_text("0-7\n")

    assert system._linux_fastest(tmp_path, range(12)) == (8, "sysfs cpu_core")


def test_the_fastest_cores_are_read_from_cpu_capacity(tmp_path: Path) -> None:
    for cpu in range(8):
        _cpu(tmp_path, cpu, 1024 if cpu < 4 else 446)

    assert system._linux_fastest(tmp_path, range(8)) == (4, "sysfs cpu_capacity")


def test_one_kind_of_core_names_no_fastest_kind(tmp_path: Path) -> None:
    for cpu in range(4):
        _cpu(tmp_path, cpu, 1024)

    assert system._linux_fastest(tmp_path, range(4)) == (None, "")


# -- the readers of /proc --------------------------------------------------------------------


def test_proc_stat_counts_iowait_as_idle() -> None:
    text = "cpu  100 5 50 800 40 3 2 0 7 1\ncpu0 1 2 3 4 5 6 7 8\n"

    busy, total = system.parse_proc_stat(text)

    assert (busy, total) == (160, 1000)


def test_pss_is_read_from_smaps_rollup() -> None:
    text = "00400000-7fff [rollup]\nRss:              204800 kB\nPss:              102400 kB\n"

    assert system.parse_pss(text) == 102400 * 1024
    assert system.parse_pss("Rss: 1 kB\n") is None


def test_the_idle_share_survives_a_tick_counter_wrapping() -> None:
    assert system.idle_between((10.0, 100.0, 4), (30.0, 200.0, 4)) == 80.0


def test_foreign_cpu_is_what_the_run_did_not_use() -> None:
    # 4 CPUs for 1 s at 100 ticks a second: 400 ticks, 300 busy, the run used 2 CPU seconds.
    share = bench._foreign_share((0.0, 0.0, 4), (300.0, 400.0, 4), 1.0, 2.0)

    assert share == 0.25


# -- the probe's summary -----------------------------------------------------------------------


def _doc(role: str, **extra: Any) -> Dict[str, Any]:
    hooks = {name: True for name in verdicts.REQUIRED_HOOKS}
    doc = {
        "role": role,
        "cpu": 1.0,
        "counts": {},
        "builds": {},
        "lru_misses": {},
        "slices": [],
        "phases": {},
        "hooks": hooks if role == "main" else {},
    }
    doc.update(extra)
    return doc


def test_a_probe_run_adds_up_its_processes() -> None:
    main = _doc(
        "main",
        cpu=2.0,
        counts={"philox_blocks": 100, "lookups": 10},
        builds={"counted layouts": 2},
        phases={"load": [0.2, 0.2, 1], "emit a": [0.5, 0.9, 1], "frame a": [0.1, 0.1, 1]},
        startup_cpu=0.3,
        last_boundary_cpu=1.9,
    )
    workers = [
        _doc(
            "worker",
            cpu=0.5,
            counts={"philox_blocks": 30},
            builds={"counted layouts": 1},
            slices=[["a", 0, 100, 0.2, 0.2], ["a", 200, 300, 0.2, 0.2]],
        ),
        _doc("worker", cpu=0.4, counts={"philox_blocks": 20}, slices=[["a", 100, 200, 0.3, 0.3]]),
    ]

    got = verdicts.summarize_probe([main, *workers])

    assert got["work"] == {"philox_blocks": 150, "lookups": 10}
    assert got["builds"] == {"counted layouts": 3}
    assert got["parent_cpu"]["serial"] == 0.2 and got["parent_cpu"]["generation"] == 0.6
    assert got["parent_cpu"]["teardown"] == 0.1 and got["workers"] == 2
    assert got["rows_per_worker"] == [200, 100]


def test_a_pool_whose_workers_wrote_nothing_fails() -> None:
    main = _doc("main", counts={"philox_blocks": 5, "pools": 1})

    with pytest.raises(verdicts.ProbeError, match="no worker"):
        verdicts.summarize_probe([main])


def test_a_probe_run_that_counted_nothing_fails() -> None:
    with pytest.raises(verdicts.ProbeError, match="no Philox block"):
        verdicts.summarize_probe([_doc("main")])


def test_a_probe_run_without_its_own_file_fails() -> None:
    with pytest.raises(verdicts.ProbeError, match="not 1"):
        verdicts.summarize_probe([_doc("worker", counts={"philox_blocks": 5})])


def test_a_probe_run_with_a_hook_missing_fails() -> None:
    main = _doc("main", counts={"philox_blocks": 5})
    main["hooks"]["flux_engine.core.kernel2._block"] = False

    with pytest.raises(verdicts.ProbeError, match="_block"):
        verdicts.summarize_probe([main])


def test_every_required_hook_is_one_the_probe_installs() -> None:
    known = {
        f"{module}.{attribute}" for module, hooks in probe.HOOKS.items() for attribute, _ in hooks
    }
    known.add("flux_engine.stages.timings.Timings")

    assert set(verdicts.REQUIRED_HOOKS) <= known


# -- the targets ---------------------------------------------------------------------------------


def _cell(wall: float, rows: int = 1000, memory: float = 100.0) -> Dict[str, Any]:
    return {"best_wall": wall, "rows": rows, "footprint_sum_mib": memory}


def _results(**extra: Any) -> Dict[str, Any]:
    results: Dict[str, Any] = {
        "machine": {"topology": TOPOLOGY, "trees": {"A": None}},
        "timed": {
            "links-xl": {
                "trees": {"A": {"jobs": {"1": _cell(17.0, 2_682_500), "12": _cell(2.5, 2_682_500)}}}
            },
            "links": {"trees": {"A": {"jobs": {"1": _cell(3.6), "16": _cell(0.7)}}}},
        },
        "probe": {
            "counts": {
                "1": {
                    "work": {"philox_blocks": 100, "lookups": 0},
                    "builds": {"counted layouts": 2},
                },
                "16": {
                    "work": {"philox_blocks": 120, "lookups": 0},
                    "builds": {"counted layouts": 2},
                },
            }
        },
        "ceiling": {
            "unit_seconds": 0.2,
            "loops": {"python": {"jobs": {"12": {"ceiling": 7.5}, "16": {"ceiling": 9.8}}}},
        },
        "digests": {"timed:links": {"emits/a": "1"}},
        "problems": [],
    }
    results.update(extra)
    return results


def _row(**row: Any) -> Dict[str, Any]:
    return {"targets": [{"id": "t", **row}]}


def test_a_speed_up_is_judged_as_a_share_of_the_ceiling() -> None:
    row = {
        "kind": "speedup",
        "cases": ["links-xl"],
        "min_rows": 2_500_000,
        "jobs": "equal-cores",
        "share_of_ceiling": 0.8667,
    }
    (met,) = verdicts.evaluate(_row(**row), _results())
    slower = _results()
    slower["timed"]["links-xl"]["trees"]["A"]["jobs"]["12"]["best_wall"] = 3.0
    (missed,) = verdicts.evaluate(_row(**row), slower)

    assert met["verdict"] == "met" and met["lines"][0]["required"] == 6.5
    assert missed["verdict"] == "missed"


def test_a_speed_up_target_that_finds_no_big_world_read_nothing() -> None:
    row = {
        "kind": "speedup",
        "cases": ["links-xl"],
        "min_rows": 10_000_000,
        "jobs": "equal-cores",
        "share_of_ceiling": 0.5,
    }
    (got,) = verdicts.evaluate(_row(**row), _results())

    assert got["verdict"] == "unread"
    assert verdicts.targets_failed([got])


def test_repeated_work_and_builds_are_judged_against_one_job() -> None:
    work = {"kind": "work_ratio", "counter": "philox_blocks", "cases": "all", "jobs": "all-cpus"}
    builds = {"kind": "builds", "cases": "all", "jobs": "all-cpus", "builders": ["counted layouts"]}
    (tight,) = verdicts.evaluate(_row(**work, max_ratio=1.1), _results())
    (loose,) = verdicts.evaluate(_row(**work, max_ratio=1.25), _results())
    (once,) = verdicts.evaluate(_row(**builds), _results())

    assert (tight["verdict"], loose["verdict"], once["verdict"]) == ("missed", "met", "met")


def test_a_counter_one_job_never_moved_is_left_out() -> None:
    row = {
        "kind": "work_ratio",
        "counter": "lookups",
        "cases": "all",
        "jobs": "all-cpus",
        "max_ratio": 1.25,
    }
    (got,) = verdicts.evaluate(_row(**row), _results())

    assert got["verdict"] == "unread"


def test_a_wall_target_is_in_lone_core_units_and_only_where_the_ceiling_allows() -> None:
    row = {"kind": "wall", "cases": ["links"], "jobs": "all-cpus", "max_lone_core_units": 4.0}
    (met,) = verdicts.evaluate(_row(**row, min_ceiling=8.0), _results())
    (out_of_reach,) = verdicts.evaluate(_row(**row, min_ceiling=12.0), _results())

    assert met["verdict"] == "met" and met["lines"][0]["required"] == 0.8
    assert out_of_reach["verdict"] == "n/a"
    assert not verdicts.targets_failed([out_of_reach])


def test_memory_needs_a_baseline() -> None:
    row = {"kind": "memory", "cases": "all", "jobs": "all-cpus", "max_growth": 0.1}
    (alone,) = verdicts.evaluate(_row(**row), _results())
    baseline = _results()
    baseline["timed"]["links"]["trees"]["A"]["jobs"]["16"]["footprint_sum_mib"] = 95.0
    (compared,) = verdicts.evaluate(_row(**row), _results(), baseline)

    assert alone["verdict"] == "unread"
    assert compared["verdict"] == "met"


def test_bytes_that_differ_miss_the_bytes_target_and_none_compared_read_nothing() -> None:
    row = {"kind": "bytes", "jobs": "all-cpus"}
    (across_jobs,) = verdicts.evaluate(_row(**row), _results(problems=["emits/x differs"]))
    (changed,) = verdicts.evaluate(_row(**row), _results(mismatches=["emits/x: baseline 1 now 2"]))
    (nothing,) = verdicts.evaluate(_row(**row), _results(digests={}))

    assert (across_jobs["verdict"], changed["verdict"], nothing["verdict"]) == (
        "missed",
        "missed",
        "unread",
    )


def test_a_saved_run_keeps_its_own_failures_when_judged_again(tmp_path: Path) -> None:
    saved = tmp_path / "saved.json"
    saved.write_text(json.dumps(_results(mismatches=["emits/x: baseline 1 now 2"])))
    targets = tmp_path / "targets.json"
    targets.write_text(
        json.dumps(_row(kind="wall", cases=["links"], jobs="all-cpus", max_lone_core_units=9))
    )

    assert bench.main(["--check-targets", str(targets), "--from", str(saved)]) == bench.EXIT_CHANGED


def test_the_repositorys_targets_name_what_the_harness_measures() -> None:
    targets = verdicts.load_targets(TOOLS / "targets.json")
    builders = {
        "counted layouts",
        "period layouts",
        "history rows",
        "history chains",
        "projection sources",
    }
    kinds = {"speedup", "work_ratio", "builds", "wall", "memory", "bytes"}

    for row in targets["targets"]:
        assert row["kind"] in kinds, row
        assert row["jobs"] in ("equal-cores", "all-cpus"), "a target names no core count"
        cases = row.get("cases", "all")
        assert cases == "all" or set(cases) <= set(bench.WORLDS), row
        assert set(row.get("builders", ())) <= builders, row
    assert verdicts.needed_jobs(targets, TOPOLOGY) == [1, 12, 16]


def test_a_targets_file_needs_its_own_ids(tmp_path: Path) -> None:
    path = tmp_path / "targets.json"
    path.write_text(
        json.dumps({"targets": [{"id": "a", "kind": "bytes"}, {"id": "a", "kind": "bytes"}]})
    )

    with pytest.raises(ValueError, match="own id"):
        verdicts.load_targets(path)


# -- the exit codes ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({}, 0),
        ({"targets_failed": True}, 3),
        ({"slower": ["x"], "targets_failed": True}, 4),
        ({"unmeasured": ["x"], "slower": ["x"]}, 5),
        ({"problems": ["x"], "unmeasured": ["x"]}, 1),
        ({"mismatches": ["x"], "problems": ["x"]}, 2),
    ],
)
def test_the_most_serious_failure_sets_the_exit_code(fields: Dict[str, Any], code: int) -> None:
    failed = fields.pop("targets_failed", False)
    res = bench.Results(**fields)

    assert bench._verdict(res, False, failed) == code


@pytest.mark.parametrize(
    "argv",
    [
        ["--jobs", "twelve", "--cases", "none"],
        ["--per-pr", "--cases", "none"],
        ["--repeats", "0", "--cases", "none"],
        ["--predict", "links@foo=3%", "--cases", "none"],
        ["--from", "saved.json"],
    ],
    ids=["unknown-jobs", "per-pr-without-a-base", "no-repeat", "bad-prediction", "from-alone"],
)
def test_a_usage_error_has_its_own_exit_code(argv: List[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        bench.main(argv)

    assert raised.value.code == bench.EXIT_USAGE != bench.EXIT_CHANGED


# -- the ceiling probe ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ceiling.KINDS)
def test_a_probe_process_counts_its_chunks(kind: str) -> None:
    import time

    got = ceiling.child(kind, time.time(), 0.05)

    assert got["chunks"] >= 1 and got["seconds"] >= 0.05 and got["kind"] == kind


def test_the_ceiling_is_read_per_loop_and_job_count() -> None:
    measured = {"loops": {"python": {"jobs": {"12": {"ceiling": 7.6}}}}}

    assert ceiling.ceiling_at(measured, "python", 12) == 7.6
    assert ceiling.ceiling_at(measured, "python", 16) is None


# -- the failure paths ---------------------------------------------------------------------------


def _exec(rc: int = 0) -> Any:
    return bench.Exec(1.0, 1.0, 1.0, 0.0, 1, 0, 0, 0, 0, None, rc, "", "boom")


def test_a_warm_up_that_fails_measures_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:  # fmt: skip
    monkeypatch.setattr(bench, "execute", lambda *a, **k: _exec(rc=1))
    tree = bench.Tree.__new__(bench.Tree)
    tree.warmed = False

    with pytest.raises(bench.Unmeasured, match="warm-up"):
        bench.warm_up(tree, tmp_path)


def test_any_error_while_measuring_is_saved_and_exits_unmeasured(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def broken(*_: Any) -> None:
        raise FileNotFoundError("no such run directory")

    monkeypatch.setattr(bench, "_measure", broken)
    saved = tmp_path / "out.json"

    code = bench.main(["--cases", "none", "--idle", "0", "--save", str(saved)])

    assert code == bench.EXIT_UNMEASURED
    assert "no such run directory" in " ".join(json.loads(saved.read_text())["unmeasured"])


def _linux_sampler(monkeypatch: pytest.MonkeyPatch, pids: List[List[int]], rss: Dict[int, List[int]]) -> Any:  # fmt: skip
    """A sampler over a scripted ``/proc``: *pids* alive per sample, *rss* per pid per sample."""
    reads: List[int] = []
    step = {"n": -1}
    monkeypatch.setattr(system, "_linux_all_pids", lambda: pids[step["n"]])
    monkeypatch.setattr(system, "_linux_stat", lambda pid: (1, 0.0, rss[pid][step["n"]]))

    def read(path: Path) -> str:
        pid = int(path.parts[2])
        reads.append(pid)
        return f"Pss: {rss[pid][step['n']] // 2048} kB\n"

    monkeypatch.setattr(system, "_read", read)
    # The same processes whether the host walks the children files or lists every pid.
    monkeypatch.setattr(system, "_linux_children", lambda pid: [p for p in pids[step["n"]] if pid == 1 != p])  # fmt: skip
    sampler = system.GroupSampler(1)
    sampler._known = [1]

    def sample() -> None:
        step["n"] += 1
        sampler.samples += 1
        sampler.peak_of_sum = max(sampler.peak_of_sum, sampler._sample_linux())

    return sampler, sample, reads


def test_linux_pss_is_read_for_every_new_process_and_when_it_grows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mib = 1 << 20
    sampler, sample, reads = _linux_sampler(
        monkeypatch,
        pids=[[1], [1, 2], [1, 2], [1, 2]],
        rss={1: [100 * mib, 101 * mib, 101 * mib, 101 * mib], 2: [0, 40 * mib, 41 * mib, 80 * mib]},
    )
    sample()
    sample()
    assert sampler.seen[2].footprint_peak == 20 * mib  # read on the sample that first saw it
    sample()
    sample()

    assert reads == [1, 2, 2]  # pid 1 grew 1 %: not read again; pid 2 doubled: read again
    assert sampler.peak_of_sum == 50 * mib + 40 * mib


def test_linux_pss_is_read_again_when_a_process_shrinks(monkeypatch: pytest.MonkeyPatch) -> None:
    mib = 1 << 20
    sampler, sample, reads = _linux_sampler(monkeypatch, pids=[[1], [1]], rss={1: [100 * mib, 50 * mib]})  # fmt: skip
    sample()
    sample()

    assert reads == [1, 1]


def test_repeated_work_from_none_at_one_job_is_a_miss() -> None:
    results = _results()
    results["probe"]["counts"]["16"]["work"]["lookups"] = 7
    row = {"kind": "work_ratio", "counter": "lookups", "cases": "all", "jobs": "all-cpus"}

    (got,) = verdicts.evaluate(_row(**row, max_ratio=1.25), results)

    assert got["verdict"] == "missed"


def test_no_tick_between_two_readings_is_not_idle() -> None:
    assert system.idle_between((0.0, 0.0, 4), (0.0, 0.0, 4)) is None


def test_an_idle_interval_too_short_to_read_is_refused() -> None:
    with pytest.raises(SystemExit) as raised:
        bench.main(["--idle-interval", "0.001", "--cases", "none"])

    assert raised.value.code == bench.EXIT_USAGE


def test_a_case_the_baseline_never_saved_is_unmeasured_not_changed(tmp_path: Path) -> None:
    saved = tmp_path / "base.json"
    saved.write_text(json.dumps({"digests": {"timed:links": {"emits/a": "1"}}}))
    res = bench.Results(digests={"timed:links": {"emits/a": "1"}, "timed:chain": {"emits/b": "2"}})

    bench.compare_against(res, saved)

    assert res.mismatches == []
    assert any("timed:chain" in u and "--cases" in u for u in res.unmeasured)


def test_a_ceiling_run_whose_processes_opened_late_is_run_again(monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    late = [{"chunks": 5, "seconds": 1.0, "late_s": 0.5}]
    on_time = [{"chunks": 5, "seconds": 1.0, "late_s": 0.01}]
    calls: List[int] = []

    def launch(*_: Any, lead: float) -> List[Dict[str, Any]]:
        calls.append(1)
        return late if len(calls) == 1 else on_time

    monkeypatch.setattr(ceiling, "_launch_once", launch)
    assert ceiling._launch("py", "python", 1, 1.0, None) == on_time

    leads: List[float] = []

    def record(*_: Any, lead: float) -> List[Dict[str, Any]]:
        leads.append(lead)
        return late

    monkeypatch.setattr(ceiling, "_launch_once", record)
    with pytest.raises(RuntimeError):
        ceiling._launch("py", "python", 1, 1.0, None)
    assert leads == sorted(set(leads)) and len(leads) == ceiling.LAUNCHES  # more time each launch

    monkeypatch.setattr(ceiling, "_launch_once", lambda *_, lead: late)
    with pytest.raises(RuntimeError, match="late"):
        ceiling._launch("py", "python", 1, 1.0, None)


def test_a_ceiling_process_that_fails_leaves_none_running(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    started: List[Any] = []
    real = subprocess.Popen

    def popen(cmd: List[str], **kwargs: Any) -> Any:
        argv = [sys.executable, "-c", "import sys; sys.exit(3)"] if not started else ["sleep", "30"]
        started.append(real(argv, **kwargs))
        return started[-1]

    monkeypatch.setattr(ceiling.subprocess, "Popen", popen)
    with pytest.raises(RuntimeError, match="exited 3"):
        ceiling._launch_once(sys.executable, "python", 3, 0.1, None, lead=0.5)

    assert all(p.poll() is not None for p in started)


def test_a_probe_hook_that_failed_fails_the_probe_run() -> None:
    main = _doc("main", counts={"philox_blocks": 5, "probe_errors": 2})

    with pytest.raises(verdicts.ProbeError, match="hook"):
        verdicts.summarize_probe([main])


def _kept_table(monkeypatch: pytest.MonkeyPatch, *, counts_builds: bool) -> Any:
    """A function that keeps one table per key in a store, wrapped as the probe wraps ``sources_of``."""
    module = ModuleType("kept_tables")
    module.STORE = {}  # type: ignore[attr-defined]
    worked: Dict[str, int] = {}
    handed = {"sources": object()}
    handover = ModuleType("flux_engine.generator.handover")
    if counts_builds:
        handover.builds = lambda: dict(worked)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "flux_engine.generator.handover", handover)

    def table(key: str) -> Any:
        if key not in module.STORE:
            if key in handed:
                module.STORE[key] = handed[key]
            else:
                worked["sources"] = worked.get("sources", 0) + 1
                module.STORE[key] = object()
        return module.STORE[key]

    probe.BUILDS.clear()
    return probe._kept("sources", "STORE")(table, module)


def test_a_table_handed_to_a_process_is_no_build_of_its_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = _kept_table(monkeypatch, counts_builds=True)

    table("sources")  # handed over, held in the store
    table("sources")
    table("made")  # worked out here
    table("made")

    assert probe.BUILDS == {"sources": 1}
    probe.BUILDS.clear()


def test_an_engine_that_does_not_count_its_builds_is_read_from_its_store(monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    table = _kept_table(monkeypatch, counts_builds=False)

    table("sources")
    table("sources")
    table("made")

    assert probe.BUILDS == {"sources": 2}
    probe.BUILDS.clear()


def test_the_probe_counts_a_table_the_engine_works_out_again_and_not_one_it_was_handed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from flux_engine.generator import handover

    monkeypatch.setattr(handover, "_BUILT", {})
    monkeypatch.setattr(handover, "_HANDED", {})
    module = ModuleType("kept_real_tables")
    module.STORE = {}  # type: ignore[attr-defined]

    def sources(key: str) -> Any:
        return handover.table("sources", module.STORE, 8, (key,), object)

    wrapped = probe._kept("sources", "STORE")(sources, module)
    handed = object()
    handover.seed({"sources": {("handed",): handed}})
    probe.BUILDS.clear()

    assert wrapped("handed") is handed and wrapped("handed") is handed
    assert probe.BUILDS == {}, "a handed table counted as a build"
    wrapped("again")  # a worker that works the table out itself, as it did before the hand-over
    wrapped("again")
    assert probe.BUILDS == {"sources": 1}
    probe.BUILDS.clear()


def test_the_linux_probe_reports_no_footprint_it_did_not_read(monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    import io

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(probe, "open", lambda *a, **k: io.StringIO("VmHWM:\t 2048 kB\n"), raising=False)  # fmt: skip

    assert probe._footprint_peak() is None


def test_an_interrupted_run_leaves_no_process_behind(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:  # fmt: skip
    import os
    import subprocess

    started: List[Any] = []
    real = subprocess.Popen

    def popen(cmd: List[str], **kwargs: Any) -> Any:
        started.append(real(["sleep", "30"], **kwargs))
        return started[-1]

    def interrupted(*_: Any) -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr(bench.subprocess, "Popen", popen)
    monkeypatch.setattr(bench.os, "wait4", interrupted)
    tree = bench.Tree.__new__(bench.Tree)
    tree.python, tree.env = sys.executable, dict(os.environ)

    with pytest.raises(KeyboardInterrupt):
        bench.execute(tree, ["run"], tmp_path)

    assert started and started[0].poll() is not None


def test_a_sampler_that_fails_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    sampler = system.GroupSampler(1, interval=0.01)

    def broken() -> None:
        raise OSError("gone")

    monkeypatch.setattr(sampler, "sample", broken)
    sampler.start()
    sampler.stop()

    assert sampler.errors >= 1
    runs = [{"wall": 1.0, "rows": 1, "rss_bytes": 0, "serial_s": None, "cpu": 1.0, "sampler_errors": 2}]  # fmt: skip
    assert bench.summarise(runs)["sampler_errors"] == 2


def test_memory_is_not_judged_on_a_footprint_that_was_not_read() -> None:
    row = {"kind": "memory", "cases": "all", "jobs": "all-cpus", "max_growth": 0.1}
    unread = _results()
    unread["timed"]["links"]["trees"]["A"]["jobs"]["16"]["footprint_sum_mib"] = 0.0

    (got,) = verdicts.evaluate(_row(**row), unread, _results())

    assert got["verdict"] == "unread"


def test_a_profile_whose_warm_up_fails_exits_unmeasured(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: Any) -> None:
        raise bench.Unmeasured("the warm-up's run exited 1")

    monkeypatch.setattr(bench, "warm_up", broken)

    assert bench.main(["--profile", "counts", "--idle", "0"]) == bench.EXIT_UNMEASURED


def test_a_worker_that_ignores_sigterm_is_ended_with_its_run() -> None:
    import os
    import subprocess
    import time

    ignores = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(1, flush=True); time.sleep(30)"  # fmt: skip
    code = (
        "import subprocess, sys, time; "
        f"c = subprocess.Popen([sys.executable, '-c', {ignores!r}], stdout=subprocess.PIPE); "
        "c.stdout.readline(); print(c.pid, flush=True); time.sleep(30)"
    )
    leader = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, start_new_session=True)  # fmt: skip
    assert leader.stdout is not None
    worker = int(leader.stdout.readline())

    bench._end_group(leader)
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            os.kill(worker, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        os.killpg(leader.pid, 9)
        pytest.fail("the worker outlived its run")


def test_the_first_launch_at_each_job_count_warms_the_machine_and_is_not_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launches: List[int] = []

    def launch(python: str, kind: str, jobs: int, duration: float, env: Any) -> List[Dict[str, Any]]:  # fmt: skip
        launches.append(jobs)
        chunks = 1 if launches.count(jobs) == 1 else 10  # the warm-up launch is slow
        return [{"chunks": chunks, "seconds": 1.0, "cpu": 1.0, "late_s": 0.0}] * jobs

    monkeypatch.setattr(ceiling, "_launch", launch)
    got = ceiling.probe("py", [4], repeats=2, kinds=("python",))

    assert launches == [1, 1, 1, 4, 4, 4]
    assert got["loops"]["python"]["jobs"]["4"]["ceiling_runs"] == [4.0, 4.0]


@pytest.mark.slow
def test_the_warm_up_runs_clean_on_this_tree(tmp_path: Path) -> None:
    tree = bench.Tree(None, sys.executable, "A")

    bench.warm_up(tree, tmp_path)  # every step's exit code is checked

    assert tree.warmed


def test_the_ceiling_is_the_best_launch_since_a_busy_neighbour_only_lowers_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chunks = iter([10, 20, 12, 10])  # at two jobs: the warm-up, then three launches

    def launch(python: str, kind: str, jobs: int, duration: float, env: Any) -> List[Dict[str, Any]]:  # fmt: skip
        n = next(chunks) if jobs == 2 else 10
        return [{"chunks": n, "seconds": 1.0, "cpu": 1.0, "late_s": 0.0}] * jobs

    monkeypatch.setattr(ceiling, "_launch", launch)
    got = ceiling.probe("py", [2], repeats=3, kinds=("python",))["loops"]["python"]["jobs"]["2"]

    assert got["ceiling_runs"] == [4.0, 2.4, 2.0] and got["ceiling"] == 4.0


def test_the_ceiling_records_the_rule_it_was_taken_by(monkeypatch: pytest.MonkeyPatch) -> None:
    def launch(python: str, kind: str, jobs: int, duration: float, env: Any) -> List[Dict[str, Any]]:  # fmt: skip
        return [{"chunks": 10, "seconds": 1.0, "cpu": 1.0, "late_s": 0.0}] * jobs

    monkeypatch.setattr(ceiling, "_launch", launch)

    assert ceiling.probe("py", [2], repeats=1, kinds=("python",))["rule"] == ceiling.RULE
    assert verdicts.load_targets(TOOLS / "targets.json")["ceiling"]["rule"] == ceiling.RULE


def test_a_saved_ceiling_taken_by_another_rule_is_not_judged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    targets = tmp_path / "targets.json"
    rows = _row(kind="wall", cases=["links"], jobs="all-cpus", max_lone_core_units=9)
    targets.write_text(json.dumps({**rows, "ceiling": {"loop": "python", "rule": "best-launch"}}))
    old, same = tmp_path / "old.json", tmp_path / "same.json"
    old.write_text(json.dumps(_results()))  # a ceiling saved before the rule was recorded
    now = _results()
    now["ceiling"]["rule"] = "best-launch"
    same.write_text(json.dumps(now))

    refused = bench.main(["--check-targets", str(targets), "--from", str(old)])
    err = capsys.readouterr().err

    assert refused == bench.EXIT_UNMEASURED and "best-launch" in err
    assert bench.main(["--check-targets", str(targets), "--from", str(same)]) == bench.EXIT_OK


# -- unpacking the base tree -------------------------------------------------------------------


def _tar(tmp_path: Path, *members: tarfile.TarInfo) -> Path:
    path = tmp_path / "tree.tar"
    with tarfile.open(path, "w") as tar:
        for member in members:
            data = b"x" if member.isreg() else b""
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data) if data else None)
    return path


def _member(name: str, kind: bytes = b"0", link: str = "") -> tarfile.TarInfo:
    member = tarfile.TarInfo(name)
    member.type = kind
    member.linkname = link
    member.mode = 0o755 if kind == tarfile.DIRTYPE else 0o644
    return member


@pytest.mark.parametrize(
    "escaping",
    [
        _member("../outside"),
        _member("pkg/../../outside"),
        _member("/absolute-outside"),
        _member("pkg/link", b"2", "../../outside"),
        _member("pkg/abs-link", b"2", "/etc/passwd"),
        _member("pkg/hard", b"1", "../outside"),
        _member("pkg/fifo", b"6"),
        _member("pkg/dev", b"3"),
    ],
    ids=[
        "dotdot",
        "nested-dotdot",
        "absolute",
        "symlink",
        "absolute-symlink",
        "hardlink",
        "fifo",
        "device",
    ],
)
def test_a_base_tree_member_that_is_not_a_file_or_folder_inside_it_is_refused(
    tmp_path: Path, escaping: Any
) -> None:
    if escaping.name == "/absolute-outside":
        escaping = escaping.replace(name=str(tmp_path / "absolute-outside"))
    archive = _tar(tmp_path, _member("pkg", b"5"), _member("pkg/ok.py"), escaping)
    dest = tmp_path / "out" / "tree"
    dest.mkdir(parents=True)
    with archive.open("rb") as stream, pytest.raises(SystemExit, match="refused"):
        bench.unpack_tree(stream, dest)
    assert not (tmp_path / "out" / "outside").exists()
    assert not (tmp_path / "outside").exists()
    assert not (tmp_path / "absolute-outside").exists()
    assert not (dest / tmp_path.relative_to(tmp_path.anchor)).exists()
    assert {p.relative_to(dest).as_posix() for p in dest.rglob("*")} <= {"pkg", "pkg/ok.py"}


def test_the_refusal_of_a_link_says_why_and_what_to_do(tmp_path: Path) -> None:
    link = _member("pkg/link", tarfile.SYMTYPE, "ok.py")
    archive = _tar(tmp_path, _member("pkg", b"5"), link)
    dest = tmp_path / "tree"
    dest.mkdir()
    with archive.open("rb") as stream, pytest.raises(SystemExit) as refused:
        bench.unpack_tree(stream, dest)
    assert "'pkg/link', a symbolic link." in str(refused.value)
    assert "pass --tree" in str(refused.value)


def test_a_base_tree_of_files_and_folders_unpacks(tmp_path: Path) -> None:
    archive = _tar(
        tmp_path,
        _member("pkg", b"5"),
        _member("pkg/ok.py"),
        _member("pkg/sub", b"5"),
        _member("pkg/sub/a.txt"),
    )
    dest = tmp_path / "tree"
    dest.mkdir()
    with archive.open("rb") as stream:
        bench.unpack_tree(stream, dest)
    assert sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*")) == [
        "pkg",
        "pkg/ok.py",
        "pkg/sub",
        "pkg/sub/a.txt",
    ]
    assert (dest / "pkg" / "ok.py").read_bytes() == b"x"
