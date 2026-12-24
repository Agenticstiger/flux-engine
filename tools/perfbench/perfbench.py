# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A small, deterministic benchmark harness for the ``fluxsim`` command line.

It drives the CLI in subprocesses (``<python> -m flux_engine.cli ...``), so it needs only the
standard library and works against any source tree the same interpreter can run.

Timed cases (``run``, or ``plan --no-stage``) run in cells, one per case and ``--jobs`` value.
A cell waits for an idle machine (the idle gate), makes ``--warmup`` untimed runs, then
``--repeats`` timed runs, each in a fresh ``--state-dir``, and reports the best wall with the
spread, ``(max - min) / min``. The gate wants ``--idle`` percent idle CPU on ``--idle-samples``
readings in a row, ``--idle-interval`` seconds each (85, 3 and 2 by default); a run during which other processes took more than the rest of the machine
is run again once and kept flagged. For every run the harness records wall seconds, the CPU
seconds of the run's own process (exact, from ``wait4``) and of the other processes of its
group (the pool's workers, sampled), the peak resident set of the largest process, the peak
footprint (macOS) or PSS (Linux) of each process with their sum, the rows written and the
``--timings`` phases (``emit <x>`` and ``frame <x>`` are the parallel phases, every other phase
is serial). The thread-count variables of the numeric libraries are set to 1 in every child
(``--keep-thread-env`` leaves them as they are) and recorded beside every number.

Every run also records its bit-exact fingerprint: the plan digest, the run digest, the sha256 of
``plan.json`` (without its ``generated_at`` stamp, the only field that varies) and of every file
under the run directory's ``emits/``. The fingerprint must not depend on ``--jobs``; the harness
exits 1 if it does. ``--save FILE`` writes everything as JSON; ``--against FILE`` re-runs and
compares each fingerprint with the saved one, prints every mismatch and exits 2 on any.

Digest-only cases (kernel 0.1.0, ``--scale 0.5``, ``apply --shard``) run at jobs 1 and 4 with no
timing. ``verify`` is timed separately: one ``run``, then ``fluxsim verify`` at each jobs value
(best of ``--repeats``).

``--probe`` adds one probe run per cell: the same command with ``probe/`` first on
``PYTHONPATH``, whose start-up hook counts work in every process of the run (Philox blocks,
parent rows looked up, the per-run tables built) and notes CPU time per phase and per worker
(see ``probe/_perfbench_probe.py``). A probe run must give the bytes an unprobed run gives,
so the counters stay outside every digest. ``--ceiling`` runs the ceiling probe
(``perfbench_ceiling.py``): no engine code, the same fixed loops in 1 to J processes at once,
which states what the machine itself allows in lone cores' work.

Job counts. ``--jobs`` takes numbers and three names: ``equal-cores`` (the CPUs of the fastest
kind: performance cores on an Apple or hybrid Intel processor, every CPU on a machine with one
kind), ``all-cpus`` and ``ladder`` (1, 2, 4, ... up to all CPUs, with the two named counts).
Nothing in the harness knows a core count.

Per-PR mode (``--per-pr``, with ``--base-rev REV`` or two trees). The base (tree A) and the
change (tree B) run alternately, cell by cell. Any byte that differs between them exits 2; a
cell whose change is slower than the base by more than the spread (the larger of the two
trees' own) is run again, and a world still slower exits 4. ``--predict world@jobs=pct,...``
states the wall share the change says it saves; each is reported beside the measured gain.
Default jobs: 1, 4, equal-cores and all-cpus.

Milestone mode (``--check-targets targets.json``). Measures what the targets need (the
ceiling probe, the timed cells and the probe runs at 1 job and at each target's job count) and
judges every target; a missed target, or one that read nothing, exits 3. ``--from FILE`` judges
a saved results file instead of measuring, and exits 5 when its ceiling was taken by a rule
other than the one the targets name. A single pull request is never asked for this.

Exit codes: 0 pass; 1 bytes differ across jobs or trees outside per-PR mode; 2 a byte changed
against the baseline or the base tree; 3 a target missed or unread; 4 a world slower than its
spread; 5 a measurement not taken (the machine never went idle, a run failed, or a runner
read nothing); 64 a usage error. When several
apply, the first in the order 2, 1, 5, 4, 3 is returned.

Usage (from the repository root, with the repository's interpreter)::

    .venv/bin/python tools/perfbench/perfbench.py --list
    .venv/bin/python tools/perfbench/perfbench.py --cases counts,links --jobs 1,4 --repeats 3
    .venv/bin/python tools/perfbench/perfbench.py --save base.json --md base.md
    .venv/bin/python tools/perfbench/perfbench.py --against base.json --repeats 1
    .venv/bin/python tools/perfbench/perfbench.py --tree /path/to/other/tree
    .venv/bin/python tools/perfbench/perfbench.py --tree /a --tree-b /b   # ABAB, ratio B/A
    .venv/bin/python tools/perfbench/perfbench.py --per-pr --base-rev origin/main --predict links@16=3%
    .venv/bin/python tools/perfbench/perfbench.py --check-targets tools/perfbench/targets.json
    .venv/bin/python tools/perfbench/perfbench.py --ceiling --jobs ladder --cases none
    .venv/bin/python tools/perfbench/perfbench.py --profile links

``--tree PATH`` sets ``PYTHONPATH=PATH:PATH/packages/flux-stats/src`` so the interpreter runs
that tree's code; the harness checks where ``flux_engine`` and ``flux_stats`` resolve and refuses
to go on if they do not point into the tree. Inputs always come from this repository's
fixtures, so two trees see the same bundles.

Method borrowed from pyperf (calibration, fresh processes, warm-ups, report the spread) and
hyperfine (warm-up and prepare steps); the gate on idle CPU replaces pyperf's ``system tune``,
which needs Linux and root.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import platform
import pstats
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Dict, Iterator, List, NoReturn, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
PROBE_DIR = HERE / "probe"
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import perfbench_ceiling as ceiling  # noqa: E402
import perfbench_system as system  # noqa: E402
import perfbench_targets as verdicts  # noqa: E402

TEMPORAL_FILES = ("billing.fluid.yml", "persona.flux.yml", "simulation.flux.yml", "world.flux.yml")
PARALLEL_PREFIXES = verdicts.PARALLEL_PREFIXES
TIMING_LINE = re.compile(r"^\s{2}(\S.*?)\s+(\d+\.\d+)\s*$")
MIB = 1024 * 1024

EXIT_OK, EXIT_NOT_EXACT, EXIT_CHANGED, EXIT_TARGETS, EXIT_SLOWER, EXIT_UNMEASURED = 0, 1, 2, 3, 4, 5
EXIT_USAGE = 64


@dataclass(frozen=True)
class Case:
    """One timed benchmark: a bundle, a command and a scale."""

    name: str
    bundle: str
    command: str  # "run" or "plan-nostage"
    scale: float
    extra: Tuple[str, ...] = ()
    copy_files: Tuple[str, ...] = ()  # when set, only these files of the bundle are copied
    builder: str = ""  # "chain": the temporal bundle with the fixture's CHAIN keys


CASES: Dict[str, Case] = {
    c.name: c
    for c in (
        Case("counts", "tests/fixtures/counts-invoices", "run", 30),
        Case("links", "tests/fixtures/related-star", "run", 100),
        Case("links-plan", "tests/fixtures/related-star", "plan-nostage", 100),
        Case("temporal", "tests/fixtures/temporal", "run", 100, copy_files=TEMPORAL_FILES),
        Case("history", "tests/fixtures/history-window", "run", 15),
        Case(
            "consumers",
            "tests/fixtures/consumers/bundle",
            "run",
            10,
            extra=("--profile", "tests/fixtures/consumers/subscriptions.profile.json"),
        ),
        Case("large", "e2e/roundtrip/truth", "run", 16),
        # 2.68 million rows: the world the many-core targets are stated on.
        Case("links-xl", "tests/fixtures/related-star", "run", 500),
        # Lifetimes and dates within a parent's lifetime, three parents deep.
        Case("chain", "tests/fixtures/temporal", "run", 100, builder="chain"),
    )
}
#: The benchmark worlds: what ``--cases worlds`` (the default) runs and the targets read.
WORLDS = ("links", "large", "counts", "temporal", "history", "links-xl", "chain")
KERNEL_BUNDLES = ("links", "large")  # --scale is refused on kernel 0.1.0, so declared sizes
HALF_BUNDLES = ("counts", "links")
SHARD_BUNDLE = "counts"
VERIFY_BUNDLES = (("counts", 1.0), ("links", 1.0), ("history", 1.0))


class Unmeasured(RuntimeError):
    """A measurement that could not be taken: the machine never went idle, or it read nothing."""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def canonical_plan_sha(path: Path) -> str:
    """sha256 of plan.json with its wall-clock ``generated_at`` stamp removed."""
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc.pop("generated_at", None)
    text = json.dumps(doc, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_timings(text: str) -> Dict[str, float]:
    """The phases of the ``timings (seconds...`` block, in order."""
    phases: Dict[str, float] = {}
    inside = False
    for line in text.splitlines():
        if line.startswith("timings ("):
            inside = True
            continue
        if not inside:
            continue
        match = TIMING_LINE.match(line)
        if match:
            phases[match.group(1)] = float(match.group(2))
    return phases


def serial_seconds(phases: Dict[str, float]) -> Optional[float]:
    if not phases:
        return None
    return round(
        sum(v for k, v in phases.items() if k != "total" and not k.startswith(PARALLEL_PREFIXES)),
        4,
    )


class Tree:
    """A source tree (or the venv's own install) the subprocesses run."""

    def __init__(
        self, path: Optional[str], python: str, label: str, threads_one: bool = True
    ) -> None:
        self.python = python
        self.label = label
        self.path = str(Path(path).resolve()) if path else None
        self.env = dict(os.environ)
        self.env.pop("PYTHONDONTWRITEBYTECODE", None)
        for name in ("PERFBENCH_PROBE_DIR", "PERFBENCH_PROBE_ROLE"):
            self.env.pop(name, None)
        if threads_one:
            self.env.update({name: "1" for name in system.THREAD_VARS})
        if self.path:
            self.env["PYTHONPATH"] = os.pathsep.join(
                [self.path, os.path.join(self.path, "packages", "flux-stats", "src")]
            )
        self.warmed = False
        self.rev: Optional[str] = None
        self.cpus = 0  # the CPUs the tree's engine would use, read by check()

    @property
    def threads(self) -> Dict[str, Optional[str]]:
        return system.thread_settings(self.env)

    def check(self) -> Tuple[str, str]:
        """Where ``flux_engine`` and ``flux_stats`` resolve for this tree, and the CPUs it would use."""
        code = (
            "import flux_engine, flux_stats; print(flux_engine.__file__); print(flux_stats.__file__)\n"
            "try:\n from flux_engine.stages._prewarm import cpu_jobs; print(cpu_jobs())\n"
            "except ImportError:\n import os; print(os.cpu_count() or 1)"
        )
        out = subprocess.run(
            [self.python, "-P", "-c", code],
            env=self.env,
            capture_output=True,
            text=True,
            cwd=ROOT,
        )
        lines = out.stdout.splitlines()
        if out.returncode != 0 or len(lines) != 3:
            sys.exit(
                f"cannot import flux_engine and flux_stats for tree {self.label}: {out.stderr.strip()}"
            )
        files = lines[:2]
        if self.path and not all(f.startswith(self.path + os.sep) for f in files):
            sys.exit(
                f"tree {self.path} is not what runs: flux_engine={files[0]} flux_stats={files[1]}"
            )
        self.cpus = int(lines[2])
        return files[0], files[1]


def unpack_tree(stream: IO[bytes], dest: Path) -> None:
    """Unpack the tar *stream* into *dest*, refusing any member that is not a regular file or a
    folder, or whose path leaves *dest*; extraction also runs the ``data`` filter."""
    if not hasattr(tarfile, "data_filter"):
        sys.exit("--base-rev needs a Python whose tarfile has extraction filters (3.11.4 or later)")
    root = dest.resolve()

    def checked(tar: tarfile.TarFile) -> Iterator[tarfile.TarInfo]:
        for member in tar:
            target = (root / member.name).resolve()
            inside = target == root or target.is_relative_to(root)
            if not (member.isreg() or member.isdir()) or os.path.isabs(member.name) or not inside:
                why = (
                    "a symbolic link"
                    if member.issym()
                    else "a hard link" if member.islnk() else "not a file or folder of the tree"
                )
                sys.exit(
                    f"--base-rev: refused archive member {member.name!r}, {why}. Only regular "
                    "files and folders inside the tree are unpacked: to measure this revision, "
                    "check it out yourself and pass --tree."
                )
            yield member

    with tarfile.open(fileobj=stream, mode="r|") as tar:
        tar.extractall(root, members=checked(tar), filter="data")


def archive_tree(rev: str, scratch: Path) -> Tuple[Path, str]:
    """``git archive`` of *rev* of this repository, unpacked under *scratch*; its path and sha."""
    found = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"],
        capture_output=True,
        text=True,
    )
    sha = found.stdout.strip()
    if found.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        sys.exit(f"--base-rev: {rev!r} is not a commit of {ROOT}")
    dest = scratch / f"tree-{sha[:12]}"
    dest.mkdir(parents=True)
    proc = subprocess.Popen(
        ["git", "-C", str(ROOT), "archive", "--format=tar", sha], stdout=subprocess.PIPE
    )
    assert proc.stdout is not None
    unpack_tree(proc.stdout, dest)
    if proc.wait() != 0:
        sys.exit(f"git archive {sha} failed")
    return dest, sha


@dataclass
class Exec:
    wall: float
    cpu: float
    cpu_parent: float
    cpu_others: float
    processes: int
    rss: int
    footprint_largest: int
    footprint_sum: int
    footprint_peak_of_sum: int
    foreign_share: Optional[float]
    rc: int
    out: str
    err: str
    sampler_errors: int = 0


def _foreign_share(
    before: Optional[Tuple[float, float, int]],
    after: Optional[Tuple[float, float, int]],
    wall: float,
    ours: float,
) -> Optional[float]:
    """The share of the machine's CPU that processes outside the run used while it ran."""
    if before is None or after is None or wall <= 0:
        return None
    busy, total = after[0] - before[0], after[1] - before[1]
    if total <= 0:
        return None
    per_second = total / (wall * max(1, after[2]))  # ticks per CPU second, as counted
    return round(max(0.0, busy - ours * per_second) / total, 4)


def execute(tree: Tree, args: Sequence[str], workdir: Path, env: Optional[Dict[str, str]] = None) -> Exec:  # fmt: skip
    """Run ``fluxsim`` once: wall by ``perf_counter``, CPU and memory of every process of the run.

    The run's own process is read with ``wait4`` (exact); every other process of its group (the
    pool's forkserver and workers) by the sampler. The CPU total is both, the resident peak is
    the largest single process, and the footprint (PSS on Linux) is given per process and summed.
    """
    cmd = [tree.python, "-m", "flux_engine.cli", *args]
    with tempfile.TemporaryFile("w+") as so, tempfile.TemporaryFile("w+") as se:
        before = system.cpu_ticks()
        start = time.perf_counter()
        proc = subprocess.Popen(
            cmd, env=env or tree.env, cwd=workdir, stdout=so, stderr=se, start_new_session=True
        )
        sampler = system.GroupSampler(proc.pid)
        sampler.start()
        try:
            _, status, usage = os.wait4(proc.pid, 0)
        except BaseException:  # Ctrl-C: the run has its own session, so end its whole group
            _end_group(proc)
            sampler.stop()
            raise
        wall = time.perf_counter() - start
        sampler.stop()
        after = system.cpu_ticks()
        proc.returncode = os.waitstatus_to_exitcode(status)
        so.seek(0)
        se.seek(0)
        own_rss = usage.ru_maxrss if sys.platform == "darwin" else usage.ru_maxrss * 1024
        own = sampler.seen.get(proc.pid, system.ProcessUse())
        others = [use for pid, use in sampler.seen.items() if pid != proc.pid]
        cpu_parent = usage.ru_utime + usage.ru_stime
        cpu_others = sum(use.cpu for use in others)
        footprints = [own.footprint_peak] + [use.footprint_peak for use in others]
        return Exec(
            wall=wall,
            cpu=cpu_parent + cpu_others,
            cpu_parent=cpu_parent,
            cpu_others=cpu_others,
            processes=1 + len(others),
            rss=max([own_rss] + [use.rss_peak for use in others]),
            footprint_largest=max(footprints),
            footprint_sum=sum(footprints),
            footprint_peak_of_sum=sampler.peak_of_sum,
            foreign_share=_foreign_share(before, after, wall, cpu_parent + cpu_others),
            rc=proc.returncode,
            out=so.read(),
            err=se.read(),
            sampler_errors=sampler.errors,
        )


def _end_group(proc: "subprocess.Popen[bytes]") -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except OSError:
        pass
    try:
        proc.wait(timeout=10)
    finally:  # a worker may ignore SIGTERM or outlive the run's own process
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.wait()


def _chain_bundle(dest: Path) -> Path:
    """The temporal fixture with its CHAIN keys, made by the fixture's own helper."""
    path = ROOT / "tests" / "fixtures" / "temporal" / "bundle.py"
    spec = importlib.util.spec_from_file_location("perfbench_temporal_fixture", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return Path(module.copy_bundle(dest.parent, dest.name, module.CHAIN))


def stage_bundle(case: Case, scratch: Path) -> Path:
    src = ROOT / case.bundle
    if not case.copy_files and not case.builder:
        return src
    dest = scratch / ("bundle-" + case.name)
    if dest.exists():
        return dest
    if case.builder == "chain":
        return _chain_bundle(dest)
    dest.mkdir(parents=True)
    for name in case.copy_files:
        shutil.copy2(src / name, dest / name)
    return dest


def run_dir_of(state: Path) -> Path:
    runs = sorted((state / "runs").iterdir())
    if len(runs) != 1:
        raise RuntimeError(f"expected one run directory in {state}, found {len(runs)}")
    return runs[0]


def fingerprint(run_dir: Path, shards: bool = False) -> Dict[str, Any]:
    """The bit-exact record of a run directory."""
    fp: Dict[str, Any] = {}
    plan = run_dir / "plan.json"
    if plan.exists():
        doc = json.loads(plan.read_text(encoding="utf-8"))
        fp["planDigest"] = doc.get("planDigest")
        fp["plan.json"] = canonical_plan_sha(plan)
    receipt = run_dir / "receipt.json"
    if receipt.exists():
        fp["runDigest"] = json.loads(receipt.read_text(encoding="utf-8")).get("runDigest")
    emits = run_dir / "emits"
    if emits.is_dir():
        for f in sorted(emits.iterdir()):
            if f.is_file() and (".shard-" in f.name) == shards:
                fp["emits/" + f.name] = sha256_file(f)
    return fp


def count_rows(run_dir: Path) -> int:
    receipt = run_dir / "receipt.json"
    if receipt.exists():
        emits = json.loads(receipt.read_text(encoding="utf-8")).get("emits", {})
        return sum(int(e.get("rows", 0)) for e in emits.values())
    doc = json.loads((run_dir / "plan.json").read_text(encoding="utf-8"))
    return sum(int(e.get("generator", {}).get("rows", 0)) for e in doc.get("emits", {}).values())


def case_args(
    case: Case, bundle: Path, jobs: int, state: Path, scale: Optional[float] = None
) -> List[str]:
    verb = "run" if case.command == "run" else "plan"
    flags = [] if case.command == "run" else ["--no-stage"]
    s = case.scale if scale is None else scale
    return [verb, str(bundle), *flags, "--scale", f"{s:g}", "--timings", "--jobs", str(jobs),
            "--state-dir", str(state), *(str(ROOT / x) if (ROOT / x).exists() else x for x in case.extra)]  # fmt: skip


def _read_something(case: Case, jobs: int, rows: int, fp: Dict[str, Any]) -> None:
    wrote = any(k.startswith("emits/") for k in fp)
    if rows <= 0 or (case.command == "run" and not wrote):
        raise Unmeasured(f"{case.name} jobs={jobs} wrote no rows: the run read nothing")


def run_case_once(tree: Tree, case: Case, bundle: Path, jobs: int, scratch: Path) -> Dict[str, Any]:
    state = Path(tempfile.mkdtemp(prefix="state-", dir=scratch))
    try:
        res = execute(tree, case_args(case, bundle, jobs, state), scratch)
        if res.rc != 0:
            raise RuntimeError(f"{case.name} jobs={jobs} exited {res.rc}: {res.err.strip()[-400:]}")
        run_dir = run_dir_of(state)
        phases = parse_timings(res.out)
        rows = count_rows(run_dir)
        fp = fingerprint(run_dir)
        _read_something(case, jobs, rows, fp)
        return {
            "wall": round(res.wall, 4),
            "cpu": round(res.cpu, 4),
            "cpu_parent": round(res.cpu_parent, 4),
            "cpu_others": round(res.cpu_others, 4),
            "processes": res.processes,
            "rss_bytes": res.rss,
            "footprint_largest_bytes": res.footprint_largest,
            "footprint_sum_bytes": res.footprint_sum,
            "footprint_peak_of_sum_bytes": res.footprint_peak_of_sum,
            "foreign_share": res.foreign_share,
            "sampler_errors": res.sampler_errors,
            "rows": rows,
            "rows_per_s": round(rows / res.wall, 1) if res.wall else None,
            "serial_s": serial_seconds(phases),
            "phases": phases,
            "fingerprint": fp,
        }
    finally:
        shutil.rmtree(state, ignore_errors=True)


def probe_once(tree: Tree, case: Case, bundle: Path, jobs: int, scratch: Path) -> Dict[str, Any]:
    """One probe run: the work counters and the CPU per phase and per worker (see ``probe/``)."""
    state = Path(tempfile.mkdtemp(prefix="state-", dir=scratch))
    drop = Path(tempfile.mkdtemp(prefix="probe-", dir=scratch))
    env = dict(tree.env)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(PROBE_DIR), env.get("PYTHONPATH")) if p)
    env.update(PERFBENCH_PROBE_DIR=str(drop), PERFBENCH_PROBE_ROLE="main")
    try:
        res = execute(tree, case_args(case, bundle, jobs, state), scratch, env=env)
        if res.rc != 0:
            raise RuntimeError(f"probe {case.name} jobs={jobs} exited {res.rc}: {res.err[-400:]}")
        errors = sorted(drop.glob("error-*.txt"))
        if errors:
            raise Unmeasured(f"probe {case.name} jobs={jobs}: {errors[0].read_text()[:300]}")
        docs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(drop.glob("*.json"))]
        try:
            summary = verdicts.summarize_probe(docs)
        except verdicts.ProbeError as error:
            raise Unmeasured(f"probe {case.name} jobs={jobs}: {error}") from error
        run_dir = run_dir_of(state)
        last = summary["last_boundary_cpu"]
        if last is not None:  # wait4 sees the interpreter's own teardown too, after atexit
            summary["parent_cpu"].update(
                total=round(res.cpu_parent, 4), teardown=round(res.cpu_parent - float(last), 4)
            )
        summary.update(
            wall=round(res.wall, 4),
            rows=count_rows(run_dir),
            fingerprint=fingerprint(run_dir),
            threads=system.thread_settings(env),
        )
        return summary
    finally:
        shutil.rmtree(state, ignore_errors=True)
        shutil.rmtree(drop, ignore_errors=True)


def _warm(tree: Tree, args: List[str], scratch: Path) -> None:
    got = execute(tree, args, scratch)
    if got.rc != 0:
        raise Unmeasured(f"the warm-up's {args[0]} exited {got.rc}: {got.err.strip()[-400:]}")


def warm_up(tree: Tree, scratch: Path) -> None:
    """One untimed pass per tree so ``__pycache__`` is written before anything is timed."""
    if tree.warmed:
        return
    tree.warmed = True
    state = Path(tempfile.mkdtemp(prefix="warm-", dir=scratch))
    try:
        bundle = str(ROOT / CASES["counts"].bundle)
        a = ["--state-dir", str(state)]
        _warm(tree, ["run", bundle, "--scale", "1", "--jobs", "2", *a], scratch)
        run_id = run_dir_of(state).name
        _warm(tree, ["verify", bundle, "--run-id", run_id, "--jobs", "2", *a], scratch)
        k = Path(tempfile.mkdtemp(prefix="warm-k-", dir=scratch))
        kernel = str(ROOT / CASES[KERNEL_BUNDLES[0]].bundle)  # a bundle kernel 0.1.0 can plan
        _warm(tree, ["plan", kernel, "--kernel", "0.1.0", "--state-dir", str(k)], scratch)
        _warm(tree, ["plan", bundle, "--scale", "1", "--no-stage", "--state-dir", str(k)], scratch)
        shutil.rmtree(k, ignore_errors=True)
    finally:
        shutil.rmtree(state, ignore_errors=True)


def load() -> List[float]:
    try:
        return [round(x, 2) for x in os.getloadavg()]
    except OSError:
        return []


def summarise(runs: List[Dict[str, Any]]) -> Dict[str, Any]:
    walls = [r["wall"] for r in runs]
    best = min(runs, key=lambda r: r["wall"])
    return {
        "best_wall": min(walls),
        "median_wall": round(statistics.median(walls), 4),
        "spread_pct": round(100.0 * verdicts.spread(walls), 2),
        "walls": walls,
        "rows": best["rows"],
        "rows_per_s": round(best["rows"] / min(walls), 1),
        "serial_s": best["serial_s"],
        "cpu_s": best["cpu"],
        "cpu_parent_s": best.get("cpu_parent"),
        "cpu_others_s": best.get("cpu_others"),
        "processes": best.get("processes"),
        "peak_rss_mib": round(max(r["rss_bytes"] for r in runs) / MIB, 1),
        "footprint_largest_mib": round(max(r.get("footprint_largest_bytes", 0) for r in runs) / MIB, 1),  # fmt: skip
        "footprint_sum_mib": round(max(r.get("footprint_sum_bytes", 0) for r in runs) / MIB, 1),
        "disturbed": sum(1 for r in runs if r.get("disturbed")),
        "sampler_errors": sum(int(r.get("sampler_errors") or 0) for r in runs),
    }


@dataclass
class Results:
    timed: Dict[str, Any] = field(default_factory=dict)
    digests: Dict[str, Any] = field(default_factory=dict)
    verify: Dict[str, Any] = field(default_factory=dict)
    probe: Dict[str, Any] = field(default_factory=dict)
    ceiling: Dict[str, Any] = field(default_factory=dict)
    per_pr: Dict[str, Any] = field(default_factory=dict)
    targets: List[Dict[str, Any]] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)
    mismatches: List[str] = field(default_factory=list)
    slower: List[str] = field(default_factory=list)
    unmeasured: List[str] = field(default_factory=list)


@dataclass
class Plan:
    """How the cells run: the trees, the gate, repeats, warm-ups and the per-PR rule."""

    trees: List[Tree]
    gate: system.IdleGate
    repeats: int
    warmup: int
    scratch: Path
    flag_only: bool = False
    per_pr: bool = False


def check_same(res: Results, what: str, fps: Dict[str, Dict[str, Any]], changed: bool = False) -> None:  # fmt: skip
    """Every entry of ``fps`` (keyed by jobs or tree) must hold the same fingerprint."""
    items = list(fps.items())
    ref_key, ref = items[0]
    into = res.mismatches if changed else res.problems
    for key, fp in items[1:]:
        for name in sorted(set(ref) | set(fp)):
            if ref.get(name) != fp.get(name):
                into.append(f"{what}: {name} differs between {ref_key} and {key}")


def _gate(plan: Plan, label: str) -> Dict[str, Any]:
    entry = plan.gate.wait(label)
    if not entry["ok"] and not plan.flag_only:
        raise Unmeasured(
            f"{label}: the machine never reached {plan.gate.threshold:g} % idle in "
            f"{plan.gate.max_wait:g} s (last {entry['last_idle']} %); --idle-flag-only runs anyway"
        )
    return entry


def _busy(plan: Plan, run: Dict[str, Any]) -> bool:
    share = run.get("foreign_share")
    return plan.gate.threshold > 0 and share is not None and share > 1 - plan.gate.threshold / 100


def _timed_run(plan: Plan, tree: Tree, case: Case, bundle: Path, j: int) -> Dict[str, Any]:
    run = run_case_once(tree, case, bundle, j, plan.scratch)
    if run["sampler_errors"]:  # its workers' CPU and memory are partial: say so, the run stands
        print(f"{case.name} jobs={j}: the sampler failed {run['sampler_errors']} times", file=sys.stderr)  # fmt: skip
    if _busy(plan, run):  # the machine got busy meanwhile: once more, and keep the flag if it stays
        again = run_case_once(tree, case, bundle, j, plan.scratch)
        again["retried"] = True
        again["disturbed"] = _busy(plan, again)
        return again
    return run


def run_cell(plan: Plan, case: Case, bundle: Path, j: int) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[str, Any]]:  # fmt: skip
    """One cell: the gate, the warm-ups, then the repeats with the trees alternating (ABAB)."""
    entry = _gate(plan, f"{case.name} jobs={j}")
    for _ in range(plan.warmup):
        for tree in plan.trees:
            run_case_once(tree, case, bundle, j, plan.scratch)
    runs: Dict[str, List[Dict[str, Any]]] = {t.label: [] for t in plan.trees}
    for _ in range(plan.repeats):
        for tree in plan.trees:
            runs[tree.label].append(_timed_run(plan, tree, case, bundle, j))
    return runs, entry


def _compare_cell(runs: Dict[str, List[Dict[str, Any]]], plan: Plan) -> Dict[str, Any]:
    a, b = (runs[t.label] for t in plan.trees)
    return verdicts.compare_cell([r["wall"] for r in a], [r["wall"] for r in b])


def _judge_cell(
    res: Results,
    plan: Plan,
    case: Case,
    bundle: Path,
    j: int,
    got: Dict[str, List[Dict[str, Any]]],
    gates: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """The per-PR verdict of one cell; a cell that looks slower runs again and is judged on all."""
    compared = _compare_cell(got, plan)
    if compared["slower"]:
        more, gate = run_cell(plan, case, bundle, j)
        gates.append(gate)
        for label in got:
            got[label].extend(more[label])
        compared = {**_compare_cell(got, plan), "confirmed": True}
    if compared["slower"]:
        res.slower.append(
            f"{case.name} jobs={j}: {compared['change_best']:.3f} s against "
            f"{compared['base_best']:.3f} s, slower by more than its "
            f"{compared['band_pct']:.1f} % spread"
        )
    return compared


def timed_case(res: Results, plan: Plan, case: Case, jobs: List[int]) -> None:
    bundle = stage_bundle(case, plan.scratch)
    before = load()
    runs: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}
    gates: List[Dict[str, Any]] = []
    cells: Dict[str, Any] = {}
    for j in jobs:
        got, gate = run_cell(plan, case, bundle, j)
        gates.append(gate)
        if plan.per_pr:
            cells[str(j)] = _judge_cell(res, plan, case, bundle, j, got, gates)
        for label, rs in got.items():
            runs[(label, j)] = rs
    entry: Dict[str, Any] = {
        "case": asdict_case(case),
        "load_before": before,
        "load_after": load(),
        "gates": gates,
        "threads": {t.label: t.threads for t in plan.trees},
        "trees": {t.label: _tree_entry(res, case, t, jobs, runs) for t in plan.trees},
    }
    if len(plan.trees) == 2:
        _compare_trees(res, case, plan, entry, jobs)
    if plan.per_pr:
        res.per_pr[case.name] = cells
    res.timed[case.name] = entry
    res.digests["timed:" + case.name] = entry["trees"][plan.trees[0].label]["fingerprint"]
    print(f"done {case.name}  load {before} -> {entry['load_after']}", file=sys.stderr)


def _tree_entry(
    res: Results, case: Case, tree: Tree, jobs: List[int], runs: Dict[Tuple[str, int], Any]
) -> Dict[str, Any]:
    per_jobs: Dict[str, Any] = {}
    fps: Dict[str, Dict[str, Any]] = {}
    for j in jobs:
        rs = runs[(tree.label, j)]
        per_jobs[str(j)] = {**summarise(rs), "runs": rs}
        for k, r in enumerate(rs):
            fps[f"jobs={j}#{k}"] = r["fingerprint"]
    check_same(res, f"{case.name} [{tree.label}]", fps)
    return {"jobs": per_jobs, "fingerprint": next(iter(fps.values()))}


def _compare_trees(
    res: Results, case: Case, plan: Plan, entry: Dict[str, Any], jobs: List[int]
) -> None:
    """Tree B's bytes against tree A's at every job count; per-PR, a difference is a changed byte."""
    trees = plan.trees
    a, b = (entry["trees"][t.label] for t in trees)
    for j in jobs:
        fps = {
            f"{t.label} jobs={j}": entry["trees"][t.label]["jobs"][str(j)]["runs"][0]["fingerprint"]
            for t in trees
        }
        check_same(res, f"{case.name} (tree A vs B)", fps, changed=plan.per_pr)
    entry["ratio_b_over_a"] = {
        str(j): {
            "best": round(b["jobs"][str(j)]["best_wall"] / a["jobs"][str(j)]["best_wall"], 3),
            "median": round(b["jobs"][str(j)]["median_wall"] / a["jobs"][str(j)]["median_wall"], 3),
        }
        for j in jobs
    }


def asdict_case(case: Case) -> Dict[str, Any]:
    return {
        "bundle": case.bundle,
        "command": case.command,
        "scale": case.scale,
        "extra": list(case.extra),
        "builder": case.builder,
    }


def _digest_plans() -> List[Tuple[str, List[str], bool]]:
    plans: List[Tuple[str, List[str], bool]] = []
    for name in KERNEL_BUNDLES:
        plans.append((f"kernel-0.1.0:{name}", ["--kernel", "0.1.0"], False))
    for name in HALF_BUNDLES:
        plans.append((f"scale-0.5:{name}", ["--scale", "0.5"], False))
    plans.append((f"shards:{SHARD_BUNDLE}", ["--scale", "1"], True))
    return plans


def _digest_once(
    tree: Tree, label: str, flags: List[str], sharded: bool, bundle: Path, j: int, scratch: Path
) -> Dict[str, Any]:
    """Plan and apply *bundle* at *j* jobs in a fresh state directory; its fingerprint."""
    state = Path(tempfile.mkdtemp(prefix="state-", dir=scratch))
    try:
        base = ["--state-dir", str(state), "--jobs", str(j)]
        plan = execute(tree, ["plan", str(bundle), *flags, *base], scratch)
        if plan.rc != 0:
            raise RuntimeError(f"{label} plan failed: {plan.err.strip()[-300:]}")
        run_id = run_dir_of(state).name
        for shard in ("1/2", "2/2") if sharded else (None,):
            extra = ["--shard", shard] if shard else []
            done = execute(tree, ["apply", str(bundle), "--run-id", run_id, *extra, *base], scratch)
            if done.rc != 0:
                raise RuntimeError(f"{label} apply failed: {done.err.strip()[-300:]}")
        fp: Dict[str, Any] = dict(fingerprint(run_dir_of(state)))
        if sharded:
            fp.update(fingerprint(run_dir_of(state), shards=True))
        if not any(k.startswith("emits/") for k in fp):
            raise Unmeasured(f"{label} jobs={j} wrote no emit: the digest case read nothing")
        return fp
    finally:
        shutil.rmtree(state, ignore_errors=True)


def digest_cases(res: Results, trees: List[Tree], scratch: Path, per_pr: bool) -> None:
    """Kernel 0.1.0, scale 0.5 and shard fingerprints at jobs 1 and 4, on every tree."""
    for label, flags, sharded in _digest_plans():
        bundle = stage_bundle(CASES[label.split(":")[1]], scratch)
        per_tree: Dict[str, Dict[str, Any]] = {}
        for tree in trees:
            per_tree[tree.label] = {
                f"jobs={j}": _digest_once(tree, label, flags, sharded, bundle, j, scratch)
                for j in (1, 4)
            }
            check_same(res, f"{label} [{tree.label}]", per_tree[tree.label])
        if len(trees) == 2:
            for j in ("jobs=1", "jobs=4"):
                fps = {f"{t.label} {j}": per_tree[t.label][j] for t in trees}
                check_same(res, f"{label} (tree A vs B)", fps, changed=per_pr)
        res.digests[label] = per_tree[trees[0].label]["jobs=1"]
        print(f"done {label}", file=sys.stderr)


def verify_timing(
    res: Results, plan: Plan, tree: Tree, jobs: List[int], labelled: bool = False
) -> None:
    """Time ``verify`` of each bundle on *tree*; with *labelled* each row is keyed by the tree."""
    scratch = plan.scratch
    for name, scale in VERIFY_BUNDLES:
        case = CASES[name]
        bundle = stage_bundle(case, scratch)
        state = Path(tempfile.mkdtemp(prefix="state-", dir=scratch))
        try:
            made = execute(
                tree,
                ["run", str(bundle), "--scale", f"{scale:g}", "--state-dir", str(state)],
                scratch,
            )
            if made.rc != 0:
                raise RuntimeError(f"verify setup {name} failed: {made.err.strip()[-300:]}")
            run_id = run_dir_of(state).name
            row: Dict[str, Any] = {}
            _gate(plan, f"verify {name} [{tree.label}]")
            for j in jobs:
                walls = []
                for _ in range(plan.repeats):
                    r = execute(tree, ["verify", str(bundle), "--run-id", run_id, "--jobs", str(j),
                                       "--state-dir", str(state)], scratch)  # fmt: skip
                    if r.rc != 0:
                        res.problems.append(f"verify {name} jobs={j} [{tree.label}] exited {r.rc}")
                    walls.append(r.wall)
                row[str(j)] = {
                    "best_wall": round(min(walls), 4),
                    "spread_pct": round(100.0 * verdicts.spread(walls), 2),
                    "exit": r.rc,
                }
            res.verify[f"{name} [{tree.label}]" if labelled else name] = {
                "scale": scale,
                "jobs": row,
            }
        finally:
            shutil.rmtree(state, ignore_errors=True)
        print(f"done verify {name}", file=sys.stderr)


def probe_cases(res: Results, plan: Plan, cases: List[Case], jobs: List[int]) -> None:
    """One probe run per case and job count, on the last tree (the change in per-PR mode)."""
    tree = plan.trees[-1]
    for case in cases:
        bundle = stage_bundle(case, plan.scratch)
        for j in jobs:
            _gate(plan, f"probe {case.name} jobs={j}")
            got = probe_once(tree, case, bundle, j, plan.scratch)
            res.probe.setdefault(case.name, {})[str(j)] = got
            timed = res.timed.get(case.name, {}).get("trees", {}).get(tree.label)
            if timed is not None:
                check_same(res, f"{case.name} jobs={j} (probed vs unprobed)",
                           {"unprobed": timed["fingerprint"], "probed": got["fingerprint"]})  # fmt: skip
            print(f"done probe {case.name} jobs={j}", file=sys.stderr)


def compare_against(res: Results, path: Path) -> None:
    saved = json.loads(path.read_text(encoding="utf-8"))["digests"]
    if not res.digests:
        res.unmeasured.append(f"--against {path}: nothing was measured to compare")
    for key, fp in res.digests.items():
        old = saved.get(key)
        if old is None:  # an older baseline: nothing compared, nothing changed
            res.unmeasured.append(f"{key}: not in the baseline: re-save it, or leave it out with --cases")  # fmt: skip
            continue
        for name in sorted(set(old) | set(fp)):
            if old.get(name) != fp.get(name):
                res.mismatches.append(f"{key}: {name}: baseline {old.get(name)} now {fp.get(name)}")


def predictions(res: Results, items: List[Tuple[str, str, float]], topo: Dict[str, Any]) -> List[Dict[str, Any]]:  # fmt: skip
    """Each predicted gain beside the measured one, from the per-PR cells."""
    out = []
    for case, token, pct in items:
        jobs = system.resolve_jobs(token, topo)[0]
        cell = res.per_pr.get(case, {}).get(str(jobs))
        out.append({"case": case, "jobs": jobs, "predicted_pct": pct,
                    "measured_pct": None if cell is None else cell["gain_pct"],
                    "band_pct": None if cell is None else cell["band_pct"]})  # fmt: skip
    return out


def profile_case(tree: Tree, case: Case, scratch: Path, out_dir: Optional[Path]) -> str:
    bundle = stage_bundle(case, scratch)
    state = Path(tempfile.mkdtemp(prefix="state-", dir=scratch))
    prof = scratch / f"{case.name}.prof"
    try:
        cmd = [tree.python, "-m", "cProfile", "-o", str(prof), "-m", "flux_engine.cli",
               *case_args(case, bundle, 1, state)]  # fmt: skip
        proc = subprocess.run(cmd, env=tree.env, cwd=scratch, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(
                f"profile {case.name} exited {proc.returncode}: {proc.stderr[-300:]}"
            )
        stats = pstats.Stats(str(prof))
    finally:
        shutil.rmtree(state, ignore_errors=True)
    raw: Dict[Any, Any] = stats.stats  # type: ignore[attr-defined]
    total = sum(v[2] for v in raw.values()) or 1.0
    top = sorted(raw.items(), key=lambda kv: kv[1][2], reverse=True)[:30]
    out = [f"profile {case.name} (jobs 1, scale {case.scale:g}), total tottime {total:.2f} s", "",
           "top 30 functions by tottime", f"{'tottime':>9} {'cumtime':>9} {'calls':>9}  function"]  # fmt: skip
    for (fname, line, func), (_, nc, tt, ct, _) in top:
        out.append(f"{tt:9.3f} {ct:9.3f} {nc:9d}  {short_path(fname)}:{line}({func})")
    roll: Dict[str, float] = {}
    for (fname, _, _), (_, _, tt, _, _) in raw.items():
        key = short_path(fname) if not fname.startswith(("~", "<")) else "<builtins and C>"
        roll[key] = roll.get(key, 0.0) + tt
    out += ["", "per-module rollup (tottime share)"]
    for key, tt in sorted(roll.items(), key=lambda kv: kv[1], reverse=True)[:25]:
        out.append(f"{100 * tt / total:6.1f}%  {tt:8.3f}  {key}")
    text = "\n".join(out) + "\n"
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / f"profile-{case.name}.txt").write_text(text, encoding="utf-8")
    return text


def short_path(fname: str) -> str:
    for marker in ("/flux_engine/", "/flux_stats/", "/site-packages/"):
        if marker in fname:
            head, _, tail = fname.partition(marker)
            return (marker.strip("/") + "/" + tail) if marker != "/site-packages/" else tail
    return fname


# -- the report ---------------------------------------------------------------------------------


def _grid(title: str, columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> List[str]:
    """A titled Markdown table; nothing when there is no row."""
    if not rows:
        return []
    lines = ["", title, "", "| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    return lines + ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]


def _timed_rows(name: str, label: str, per: Dict[str, Any], jobs: List[int]) -> List[List[Any]]:
    base = (per.get("1") or per[str(jobs[0])])["best_wall"]
    rows = []
    for j in jobs:
        s = per[str(j)]
        rows.append([
            name, label, s["rows"], j,
            f"{s['best_wall']:.2f}" + (" (disturbed)" if s.get("disturbed") else ""),
            f"{s['spread_pct']:.1f}", f"{s['rows_per_s']:.0f}", f"{base / s['best_wall']:.2f}x",
            "" if s["serial_s"] is None else f"{s['serial_s']:.2f}",
            f"{s['cpu_parent_s'] or 0:.2f} + {s['cpu_others_s'] or 0:.2f}",
            f"{s['peak_rss_mib']:.0f}", f"{s['footprint_sum_mib']:.0f}",
        ])  # fmt: skip
    return rows


def _timed_table(res: Results, trees: List[Tree], jobs: List[int]) -> List[str]:
    rows: List[List[Any]] = []
    for name, entry in res.timed.items():
        for tree in trees:
            rows += _timed_rows(name, tree.label, entry["trees"][tree.label]["jobs"], jobs)
        if "ratio_b_over_a" in entry:
            ratios = ", ".join(f"jobs {j}: {v['best']:.3f} (median {v['median']:.3f})"
                               for j, v in entry["ratio_b_over_a"].items())  # fmt: skip
            rows.append([name, "B/A wall", "", "", "", "", "", "", "", "", "", ratios])
    columns = ["case", "tree", "rows", "jobs", "best wall s", "spread %", "rows/s", "speedup vs 1",
               "serial s", "CPU s (own + others)", "peak RSS MiB", "footprint sum MiB"]  # fmt: skip
    return _grid("timed cells (best of the repeats)", columns, rows)


def markdown(res: Results, trees: List[Tree], jobs: List[int]) -> str:
    lines = _timed_table(res, trees, jobs) + _verify_table(res) + _probe_table(res)
    lines += _ceiling_table(res) + _per_pr_table(res) + _targets_table(res)
    return "\n".join(lines).lstrip("\n") + "\n"


def _matrix(title: str, corner: str, entries: Dict[str, Dict[str, float]], heading: str = "{}") -> List[str]:  # fmt: skip
    """A grid of figures: a row per entry, a column per key of the first entry's figures."""
    if not entries:
        return []
    keys = list(next(iter(entries.values())))
    rows = [[name, *(f"{figures[k]:.2f}" for k in keys)] for name, figures in entries.items()]
    return _grid(title, [corner, *(heading.format(k) for k in keys)], rows)


def _verify_table(res: Results) -> List[str]:
    entries = {n: {j: c["best_wall"] for j, c in v["jobs"].items()} for n, v in res.verify.items()}
    return _matrix("verify, best wall seconds", "bundle", entries, "jobs {}")


def _probe_row(case: str, j: str, p: Dict[str, Any]) -> List[str]:
    c = p["parent_cpu"]
    wc, rw = p["per_worker_cpu"], p["rows_per_worker"]
    return [
        case, j, f"{p['work'].get('philox_blocks', 0):,}", f"{p['work'].get('lookups', 0):,}",
        ", ".join(f"{k} {v}" for k, v in sorted(p["builds"].items())) or "none",
        f"{c['startup']:.2f} / {c['serial']:.2f} / {c['generation']:.2f} / {(c['teardown'] or 0):.2f}",
        str(p["workers"]), f"{min(wc):.2f} to {max(wc):.2f}" if wc else "",
        f"{min(rw):,} to {max(rw):,}" if rw else "",
    ]  # fmt: skip


def _probe_table(res: Results) -> List[str]:
    rows = [_probe_row(case, j, p) for case, per in res.probe.items() for j, p in per.items()]
    columns = ["case", "jobs", "Philox blocks", "lookups", "builds",
               "parent CPU: start-up / serial / generation / teardown", "workers",
               "worker CPU min to max", "rows per worker min to max"]  # fmt: skip
    return _grid("work and CPU (probe runs; counts are exact, CPU in seconds)", columns, rows)


def _ceiling_table(res: Results) -> List[str]:
    if not res.ceiling:
        return []
    loops = res.ceiling["loops"]
    entries = {kind: {j: c["ceiling"] for j, c in e["jobs"].items()} for kind, e in loops.items()}
    unit = res.ceiling.get("unit_seconds")
    return _matrix(
        f"ceiling probe: lone cores' work at J processes (unit {unit} s)", "loop", entries
    )


def _per_pr_table(res: Results) -> List[str]:
    rows: List[List[Any]] = []
    for case, cells in res.per_pr.items():
        for j, c in ({} if case == "predictions" else cells).items():
            verdict = "slower" if c["slower"] else ("faster" if c["faster_beyond_band"] else "same")
            rows.append([case, j, f"{c['base_best']:.3f}", f"{c['change_best']:.3f}",
                         f"{c['gain_pct']:.1f}", f"{c['band_pct']:.1f}", verdict])  # fmt: skip
    predicted = [[p["case"], p["jobs"], f"{p['predicted_pct']:.1f}", p["measured_pct"], p["band_pct"]]
                 for p in res.per_pr.get("predictions", [])]  # fmt: skip
    columns = ["case", "jobs", "base best s", "change best s", "gain %", "spread %", "verdict"]
    return _grid(
        "per-PR gate (A base, B change; slower = beyond the larger spread)", columns, rows
    ) + _grid(
        "the change's predicted gains beside the measured ones",
        ["case", "jobs", "predicted gain %", "measured gain %", "spread %"],
        predicted,
    )


def _targets_table(res: Results) -> List[str]:
    rows: List[List[Any]] = []
    for t in res.targets:
        if not t["lines"]:
            rows.append([t["id"], t["verdict"], t["note"], "", ""])
        for line in t["lines"]:
            case = line["case"] + ("" if line["met"] else " (missed)")
            rows.append([t["id"], t["verdict"], case, line["value"], line["required"]])
    return _grid("targets", ["target", "verdict", "case", "value", "required"], rows)


# -- the command line ---------------------------------------------------------------------------


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(EXIT_USAGE, f"{self.prog}: error: {message}\n")


#: Every option as ``(flag, argparse keywords)``.
_OPTIONS: Tuple[Tuple[str, Dict[str, Any]], ...] = (
    ("--cases", {"default": "worlds", "help": "comma list of case names, worlds, all or none"}),
    ("--jobs", {"help": "numbers, equal-cores, all-cpus or ladder (default ladder; per-PR: 1,4,equal-cores,all-cpus)"}),  # fmt: skip
    ("--repeats", {"type": int, "default": 3}),
    ("--warmup", {"type": int, "default": 1, "help": "untimed runs per cell after the gate"}),
    ("--scale", {"type": float, "help": "override every timed case's scale"}),
    ("--tree", {"help": "source tree to run (default: the interpreter's own install)"}),
    ("--tree-b", {"help": "second tree, alternated with --tree run by run (ABAB)"}),
    ("--base-rev", {"help": "per-PR base: git archive of this commit is tree A, --tree is B"}),
    ("--python", {"default": sys.executable, "help": "interpreter that runs fluxsim"}),
    ("--save", {"help": "write every result as JSON"}),
    ("--md", {"help": "also write the Markdown table to this file"}),
    ("--against", {"help": "compare every digest with this saved JSON; exit 2 on a mismatch"}),
    ("--per-pr", {"action": "store_true", "help": "per-PR gate between tree A (base) and B"}),
    ("--predict", {"default": "", "help": "the change's predicted gains: world@jobs=pct,..."}),
    ("--check-targets", {"help": "milestone mode: judge these targets (exit 3 on a miss)"}),
    ("--from", {"dest": "from_file", "help": "with --check-targets: judge this saved JSON"}),
    ("--probe", {"action": "store_true", "help": "add one probe run per cell (work, CPU split)"}),
    ("--ceiling", {"action": "store_true", "help": "run the ceiling probe at the --jobs counts"}),
    ("--ceiling-repeats", {"type": int, "default": 2}),
    ("--ceiling-seconds", {"type": float, "default": 1.0}),
    ("--idle", {"type": float, "default": 85.0, "help": "idle CPU %% the gate waits for (0: off)"}),
    ("--idle-samples", {"type": int, "default": 3}),
    ("--idle-interval", {"type": float, "default": 2.0}),
    ("--idle-wait", {"type": float, "default": 3600.0, "help": "seconds the gate waits at most"}),
    ("--idle-flag-only", {"action": "store_true", "help": "run anyway when the gate times out"}),
    ("--equal-cores", {"type": int, "help": "override the count of CPUs of the fastest kind"}),
    ("--keep-thread-env", {"action": "store_true", "help": "do not set the thread variables to 1"}),  # fmt: skip
    ("--profile", {"help": "comma list of cases (or all) to run under cProfile at jobs 1"}),
    ("--profile-dir", {"help": "write profile-<case>.txt files here as well"}),
    (
        "--no-digest-cases",
        {"action": "store_true", "help": "skip kernel, half-scale and shard cases"},
    ),
    ("--no-verify", {"action": "store_true", "help": "skip the verify timing"}),
    ("--list", {"action": "store_true", "help": "list the built-in cases and exit"}),
)


def _parser() -> argparse.ArgumentParser:
    ap = _Parser(description="Benchmark the fluxsim CLI.")
    for flag, keywords in _OPTIONS:
        ap.add_argument(flag, **keywords)
    return ap


def _profile_all(
    ap: argparse.ArgumentParser,
    args: argparse.Namespace,
    names: List[str],
    tree: Tree,
    scratch: Path,
) -> None:
    wanted = names if args.profile == "all" else args.profile.split(",")
    for n in wanted:
        if n not in CASES:
            ap.error(f"unknown profile case {n}")
        warm_up(tree, scratch)
        out_dir = Path(args.profile_dir) if args.profile_dir else None
        print(profile_case(tree, CASES[n], scratch, out_dir))


def _case_names(ap: argparse.ArgumentParser, text: str) -> List[str]:
    if text == "none":
        return []
    names = list(CASES) if text == "all" else list(WORLDS) if text == "worlds" else text.split(",")
    unknown = [n for n in names if n not in CASES]
    if unknown:
        ap.error(f"unknown cases {unknown}; known: {', '.join(CASES)}")
    return names


def _measure(res: Results, args: argparse.Namespace, plan: Plan, cases: List[Case],
             jobs: List[int], topo: Dict[str, Any]) -> None:  # fmt: skip
    if cases:
        for t in plan.trees:
            warm_up(t, plan.scratch)
    if args.ceiling:

        def gate(label: str) -> Dict[str, Any]:
            return _gate(plan, label)

        res.ceiling = ceiling.probe(
            plan.trees[-1].python,
            jobs,
            repeats=args.ceiling_repeats,
            duration=args.ceiling_seconds,
            gate=gate,
            env=plan.trees[-1].env,
        )
        print("done ceiling", file=sys.stderr)
    for case in cases:
        timed_case(res, plan, case, jobs)
    if args.probe and cases:
        probe_cases(res, plan, cases, jobs)
    if not args.no_digest_cases and cases:
        digest_cases(res, plan.trees, plan.scratch, plan.per_pr)
    if not args.no_verify and cases:
        vjobs = system.job_ladder(topo["equal_cores"], topo["usable_cpus"])
        for t in plan.trees:
            verify_timing(res, plan, t, vjobs, labelled=len(plan.trees) > 1)


@dataclass
class RunInfo:
    """What a report states about the run itself."""

    mode: str
    jobs: List[int]
    topo: Dict[str, Any]
    modules: Dict[str, Tuple[str, str]]
    seen: Optional[str]
    started: float = field(default_factory=time.time)


def _report(res: Results, args: argparse.Namespace, plan: Plan, info: RunInfo) -> Dict[str, Any]:
    return {
        "machine": {
            "cpu_count": os.cpu_count(),
            "topology": info.topo,
            "platform": platform.platform(),
            "processor": platform.machine(),
            "python": sys.version.split()[0],
            "PYTHONDONTWRITEBYTECODE_seen": info.seen,
            "PYTHONDONTWRITEBYTECODE_used": None,
            "threads": {t.label: t.threads for t in plan.trees},
            "trees": {t.label: t.path for t in plan.trees},
            "revs": {t.label: t.rev for t in plan.trees},
            "modules": info.modules,
            "sampler": system.sampler_method(),
            "wall_seconds": round(time.time() - info.started, 1),
        },
        "mode": info.mode,
        "jobs": info.jobs,
        "repeats": args.repeats,
        "warmup": args.warmup,
        "idle": {
            "threshold": plan.gate.threshold,
            "samples": plan.gate.samples,
            "interval": plan.gate.interval,
        },
        "gates": plan.gate.log,
        "timed": res.timed,
        "verify": res.verify,
        "digests": res.digests,
        "probe": res.probe,
        "ceiling": res.ceiling,
        "per_pr": res.per_pr,
        "targets": res.targets,
        "problems": res.problems,
        "mismatches": res.mismatches,
        "slower": res.slower,
        "unmeasured": res.unmeasured,
    }


def _print_findings(res: Results, two_trees: bool) -> None:
    for label, items in (("NOT BIT-EXACT", res.problems), ("MISMATCH", res.mismatches),
                         ("UNMEASURED", res.unmeasured), ("SLOWER", res.slower)):  # fmt: skip
        for item in items:
            print(f"{label}:", item, file=sys.stderr)
    for t in res.targets:
        if t["verdict"] in ("missed", "unread"):
            print(f"TARGET {t['verdict'].upper()}: {t['id']} {t['note']}".rstrip(), file=sys.stderr)
    if not res.problems and not res.mismatches and res.timed:
        trees = " and trees" if two_trees else ""
        print(f"bit-exact: every fingerprint is identical across jobs{trees}", file=sys.stderr)


def _verdict(res: Results, two_trees: bool, targets_failed: bool) -> int:
    """Print what failed; the exit code of the most serious failure, in the order 2, 1, 5, 4, 3."""
    _print_findings(res, two_trees)
    for failed, code in ((res.mismatches, EXIT_CHANGED), (res.problems, EXIT_NOT_EXACT),
                         (res.unmeasured, EXIT_UNMEASURED), (res.slower, EXIT_SLOWER),
                         (targets_failed, EXIT_TARGETS)):  # fmt: skip
        if failed:
            return code
    return EXIT_OK


def _topology(args: argparse.Namespace, cpus: int) -> Dict[str, Any]:
    topo = system.topology(cpus)
    if args.equal_cores:
        topo.update(equal_cores=min(args.equal_cores, topo["usable_cpus"]), source="--equal-cores")
    return topo


def _judge_saved(args: argparse.Namespace) -> int:
    """``--check-targets`` with ``--from``: judge a saved results file, measuring nothing.

    What the saved run found keeps its exit code: a changed byte, a difference across jobs, a
    measurement not taken or a slower world still fails, whatever the targets say.
    """
    targets = verdicts.load_targets(Path(args.check_targets))
    saved = json.loads(Path(args.from_file).read_text(encoding="utf-8"))
    differs = verdicts.ceiling_rule_differs(targets, saved)
    if differs:
        print(f"NOT JUDGED: {args.from_file}: {differs}", file=sys.stderr)
        return EXIT_UNMEASURED
    baseline = json.loads(Path(args.against).read_text(encoding="utf-8")) if args.against else None
    res = Results(
        problems=list(saved.get("problems", [])),
        mismatches=list(saved.get("mismatches", [])),
        slower=list(saved.get("slower", [])),
        unmeasured=list(saved.get("unmeasured", [])),
    )
    res.targets = verdicts.evaluate(targets, saved, baseline)
    print("\n".join(_targets_table(res)).lstrip("\n"))
    return _verdict(res, False, verdicts.targets_failed(res.targets))


def _check_args(ap: argparse.ArgumentParser, args: argparse.Namespace) -> List[Tuple[str, str, float]]:  # fmt: skip
    """Refuse options that cannot work, before anything runs; the predicted gains."""
    if args.from_file and not args.check_targets:
        ap.error("--from needs --check-targets")
    if args.per_pr and not (args.base_rev or args.tree_b):
        ap.error("--per-pr needs a base: --base-rev REV, or --tree A --tree-b B")
    if args.base_rev and args.tree_b:
        ap.error("--base-rev makes tree A; give the change with --tree, not --tree-b")
    if args.repeats < 1 or args.ceiling_repeats < 1 or args.warmup < 0:
        ap.error("--repeats and --ceiling-repeats need at least 1, --warmup at least 0")
    if not 0 <= args.idle <= 100 or args.idle_samples < 1 or args.idle_interval < 0.5:
        ap.error("--idle is a share from 0 to 100, with at least one sample of 0.5 s or more")
    try:
        return verdicts.parse_predict(args.predict)
    except ValueError as error:
        ap.error(str(error))


def _selection(ap: argparse.ArgumentParser, args: argparse.Namespace, topo: Dict[str, Any],
               targets: Optional[Dict[str, Any]]) -> Tuple[List[Case], List[int]]:  # fmt: skip
    """The cases and job counts to measure: those the options name, or those the targets need."""
    names = _case_names(ap, args.cases)
    try:
        jobs = system.resolve_jobs(args.jobs or ("1,4,equal-cores,all-cpus" if args.per_pr else "ladder"), topo)  # fmt: skip
    except ValueError as error:
        ap.error(str(error))
    if targets is not None:
        names = verdicts.needed_cases(targets, list(CASES), WORLDS)
        jobs = sorted(
            set(verdicts.needed_jobs(targets, topo)) | (set(jobs) if args.jobs else set())
        )
        args.probe = args.ceiling = args.no_verify = True
    return [
        Case(**{**CASES[n].__dict__, "scale": args.scale or CASES[n].scale}) for n in names
    ], jobs


def _trees(args: argparse.Namespace, scratch: Path) -> List[Tree]:
    threads_one = not args.keep_thread_env
    if args.base_rev:
        base, sha = archive_tree(args.base_rev, scratch)
        trees = [Tree(str(base), args.python, "A", threads_one), Tree(args.tree, args.python, "B", threads_one)]  # fmt: skip
        trees[0].rev = sha
        return trees
    trees = [Tree(args.tree, args.python, "A", threads_one)]
    if args.tree_b:
        trees.append(Tree(args.tree_b, args.python, "B", threads_one))
    return trees


def _finish(res: Results, args: argparse.Namespace, plan: Plan, info: RunInfo,
            targets: Optional[Dict[str, Any]], predicted: List[Tuple[str, str, float]]) -> int:  # fmt: skip
    """Compare, judge and write what was measured; the exit code."""
    if args.against:
        compare_against(res, Path(args.against))
    if predicted:
        res.per_pr["predictions"] = predictions(res, predicted, info.topo)
    report = _report(res, args, plan, info)
    if targets is not None and not res.unmeasured:
        baseline = (
            json.loads(Path(args.against).read_text(encoding="utf-8")) if args.against else None
        )
        res.targets = report["targets"] = verdicts.evaluate(targets, report, baseline)
    table = markdown(res, plan.trees, info.jobs)
    print(table)
    if args.md:
        Path(args.md).write_text(table, encoding="utf-8")
    if args.save:
        Path(args.save).write_text(
            json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
    return _verdict(res, len(plan.trees) == 2, verdicts.targets_failed(res.targets))


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = _parser()
    args = ap.parse_args(argv)
    if args.list:
        for c in CASES.values():
            print(f"{c.name:12} {c.command:13} scale {c.scale:<6g} {c.bundle}")
        return EXIT_OK
    predicted = _check_args(ap, args)
    if args.check_targets and args.from_file:
        return _judge_saved(args)
    targets = verdicts.load_targets(Path(args.check_targets)) if args.check_targets else None
    scratch = Path(tempfile.mkdtemp(prefix="perfbench-"))
    try:
        trees = _trees(args, scratch)
        modules = {t.label: t.check() for t in trees}
        topo = _topology(args, trees[-1].cpus)
        cases, jobs = _selection(ap, args, topo, targets)
        for _, token, _ in predicted:  # a job count the machine cannot name stops here, not later
            try:
                system.resolve_jobs(token, topo)
            except ValueError as error:
                ap.error(f"--predict: {error}")
        mode = "milestone" if targets is not None else ("per-pr" if args.per_pr else "plain")
        info = RunInfo(mode, jobs, topo, modules, os.environ.get("PYTHONDONTWRITEBYTECODE"))
        gate = system.IdleGate(args.idle, args.idle_samples, args.idle_interval, args.idle_wait)
        plan = Plan(
            trees, gate, args.repeats, args.warmup, scratch, args.idle_flag_only, args.per_pr
        )
        res = Results()
        if args.profile:
            try:
                _profile_all(ap, args, [c.name for c in cases], trees[0], scratch)
            except Unmeasured as error:
                print(f"NOT MEASURED: {error}", file=sys.stderr)
                return EXIT_UNMEASURED
            return EXIT_OK
        try:
            _measure(res, args, plan, cases, jobs, topo)
        except Exception as error:  # noqa: BLE001  a run that failed measured nothing: exit 5
            res.unmeasured.append(f"{type(error).__name__}: {error}")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return _finish(res, args, plan, info, targets, predicted)


if __name__ == "__main__":
    sys.exit(main())
