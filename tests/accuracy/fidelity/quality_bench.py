# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The quality bench: score generated multi-table worlds by the SDMetrics report properties.

For each neutral world in :mod:`tests.accuracy.fidelity.quality_worlds` the bench

1. draws the world's real rows with NumPy and forms a profile of them;
2. runs ``fluxsim init --contract C --profile P``, then ``fluxsim run``, on the
   contract and the profile alone (the generator never reads a record);
3. scores the generated rows against the real rows with the SDMetrics 0.33.1
   report properties (MIT) as :mod:`tests.accuracy.fidelity.s_metrics` defines them;
4. writes a scored table, one row per case, as Markdown and as JSON.

Bars: each quality property scores at least ``QUALITY_BAR`` and each diagnostic
property exactly 1.0. The bench is held to its own bar by a self-test: with
``--weaken`` the profile drops every dependency between columns and tables,
the generated rows keep each column's shape and lose the rest, and the bench
must report FAIL. ``--self-test`` runs both and exits 0 only when the real run
passes and the weakened run fails.

    python -m tests.accuracy.fidelity.quality_bench --out out/quality
    python -m tests.accuracy.fidelity.quality_bench --out out/weak --weaken
    python -m tests.accuracy.fidelity.quality_bench --out out/self-test --self-test

Exit status is 0 when every case passes (or, with ``--weaken``, when at least
one fails, which is the point of the cell), 1 otherwise. SDMetrics is not used
or installed; NumPy and the engine are all this needs.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from tests.accuracy.fidelity.quality_worlds import (
    WORLDS,
    WorldDecl,
    build_profile,
    contract_text,
    meta_of,
    world_named,
)
from tests.accuracy.fidelity.s_metrics import World, quality_report

__all__ = ["QUALITY_BAR", "Case", "main", "render_markdown", "run_world"]

SCHEMA = "flux-fidelity-bench-quality/1"
#: Each quality property must score at least this much (SDMetrics scores run 0 to 1).
QUALITY_BAR = 0.90
#: A diagnostic property is a share of rows that hold a rule, and must be exactly this.
DIAGNOSTIC_BAR = 1.0
DEFAULT_SEED = 20261207


@dataclass(frozen=True)
class Case:
    """One row of the scored table."""

    case: str
    n: int
    passed: bool
    measured: str
    criterion: str

    def to_json(self) -> Dict[str, Any]:
        return {
            "case": self.case,
            "n": self.n,
            "result": "pass" if self.passed else "fail",
            "measured": self.measured,
            "criterion": self.criterion,
        }


def _fluxsim(arguments: Sequence[str], cwd: Path) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(
        [sys.executable, "-m", "flux_engine.cli", *arguments],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def _read_generated(run_dir: Path, decl: WorldDecl) -> World:
    """The rows of every table of a run, keyed by the contract's column names."""
    out: Dict[str, Dict[str, List[Any]]] = {}
    for table in decl.tables:
        names = [column.name for column in table.columns]
        columns: Dict[str, List[Any]] = {name: [] for name in names}
        path = run_dir / "emits" / f"{table.name}.ndjson"
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            for name, value in zip(names, row, strict=True):
                columns[name].append(value)
        out[table.name] = columns
    return out


def generate(decl: WorldDecl, real: World, workdir: Path, *, weaken: bool) -> World:
    """Run the engine on the contract and the profile of *real*; return what it generated."""
    contract = workdir / f"{decl.name}.fluid.yaml"
    profile = workdir / f"{decl.name}.profile.json"
    contract.write_text(contract_text(decl), encoding="utf-8")
    profile.write_text(
        json.dumps(build_profile(decl, real, drop_dependencies=weaken), sort_keys=True),
        encoding="utf-8",
    )
    bundle = workdir / "bundle"
    state = workdir / "state"
    for step, arguments in (
        ("init", ["init", str(bundle), "--contract", str(contract), "--profile", str(profile)]),
        ("run", ["run", str(bundle), "--profile", str(profile), "--state-dir", str(state)]),
    ):
        result = _fluxsim(arguments, workdir)
        if result.returncode != 0:
            raise RuntimeError(
                f"{decl.name}: fluxsim {step} exited {result.returncode}: {result.stderr[-600:]}"
            )
    runs = sorted((state / "runs").iterdir())
    if len(runs) != 1:
        raise RuntimeError(f"{decl.name}: expected one run directory, found {len(runs)}")
    return _read_generated(runs[0], decl)


def _cases(decl: WorldDecl, real: World, generated: World, bar: float, fresh: World) -> List[Case]:
    """Score *generated* against *real*; *fresh* is a second draw of the real world.

    The score a fresh draw earns against the real rows is the ceiling a generator that
    knew the world exactly could reach, so it is listed beside every measured score: a
    table too small for the bar shows a ceiling below it.
    """
    meta = meta_of(decl)
    report = quality_report(real, generated, meta)
    ceiling = quality_report(real, fresh, meta).properties()
    rows = sum(len(next(iter(table.values()))) for table in generated.values())
    out: List[Case] = []
    for name, score in report.properties().items():
        passed = score is not None and score >= bar
        reference = ceiling[name]
        measured = "no scored part" if score is None else f"score={score:.4f}"
        if reference is not None:
            measured += f", ceiling={reference:.4f}"
        out.append(Case(f"{decl.name}: {name}", rows, passed, measured, f"score >= {bar:.2f}"))
    for name, value in report.diagnostic.properties().items():
        out.append(
            Case(
                f"{decl.name}: {name}",
                rows,
                value >= DIAGNOSTIC_BAR,
                f"score={value:.4f}",
                f"score == {DIAGNOSTIC_BAR:.1f}",
            )
        )
    return out


def run_world(decl: WorldDecl, *, seed: int, weaken: bool, bar: float = QUALITY_BAR) -> List[Case]:
    """Generate *decl* from the profile of its real rows at *seed* and score it."""
    real = decl.real(seed)
    fresh = decl.real(seed + 1)
    with tempfile.TemporaryDirectory(prefix=f"fidelity-bench-{decl.name}-") as scratch:
        generated = generate(decl, real, Path(scratch), weaken=weaken)
    return _cases(decl, real, generated, bar, fresh)


WEAKENED_MUST_FAIL = ("Column Pair Trends", "Intertable Trends")


def weakness_caught(weak: Sequence[Case], names: Sequence[str]) -> bool:
    """True when, in every world of *names*, the weakened run fails each relating property.

    Any one failing case is not enough: a bench that failed an unrelated case, or only one
    world, would still report the weakening as caught.
    """
    by_case = {case.case: case for case in weak}
    return all(
        f"{name}: {prop}" in by_case and not by_case[f"{name}: {prop}"].passed
        for name in names
        for prop in WEAKENED_MUST_FAIL
    )


def render_markdown(title: str, cases: Sequence[Case], notes: Sequence[str] = ()) -> str:
    verdict = "passed" if all(case.passed for case in cases) else "FAILED"
    lines = [f"## {title}", "", f"Verdict: **{verdict}**.", ""]
    lines += [f"{note}" for note in notes]
    if notes:
        lines.append("")
    lines += ["| Case | n | Result | Measured | Criterion |", "|---|---|---|---|---|"]
    for case in cases:
        result = "pass" if case.passed else "FAIL"
        lines.append(
            f"| {case.case} | {case.n:,} | {result} | {case.measured} | {case.criterion} |"
        )
    return "\n".join(lines) + "\n"


def _write(
    out: Path, stem: str, title: str, cases: Sequence[Case], seed: int, weaken: bool
) -> None:
    out.mkdir(parents=True, exist_ok=True)
    notes = [
        f"Real rows drawn at seed {seed}; generator fed {'a profile with every dependency removed' if weaken else 'the profile of those rows'}.",
        "Scores follow the SDMetrics 0.33.1 report property definitions (MIT), reimplemented in `tests/accuracy/fidelity/s_metrics.py`.",
    ]
    (out / f"{stem}.md").write_text(render_markdown(title, cases, notes), encoding="utf-8")
    document = {
        "schema": SCHEMA,
        "seed": seed,
        "weakened": weaken,
        "verdict": "pass" if all(case.passed for case in cases) else "fail",
        "cases": [case.to_json() for case in cases],
    }
    (out / f"{stem}.json").write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _run(names: Sequence[str], seed: int, weaken: bool) -> List[Case]:
    cases: List[Case] = []
    for name in names:
        started = time.monotonic()
        cases += run_world(world_named(name), seed=seed, weaken=weaken)
        print(f"{name}: scored in {time.monotonic() - started:.1f}s", file=sys.stderr)
    return cases


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    parser.add_argument("--out", type=Path, required=True, help="directory for the table")
    parser.add_argument("--world", action="append", choices=[w.name for w in WORLDS])
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="seed of the real rows")
    parser.add_argument(
        "--weaken", action="store_true", help="generate from a profile with no dependencies"
    )
    parser.add_argument(
        "--self-test", action="store_true", help="real run must pass, weakened run must fail"
    )
    options = parser.parse_args(argv)
    names = options.world or [w.name for w in WORLDS]
    if options.self_test:
        real = _run(names, options.seed, weaken=False)
        weak = _run(names, options.seed, weaken=True)
        _write(
            options.out,
            "quality",
            "Quality bench: neutral multi-table worlds",
            real,
            options.seed,
            False,
        )
        _write(
            options.out,
            "quality-weakened",
            "Quality bench: weakened generator (expected FAIL)",
            weak,
            options.seed,
            True,
        )
        good = all(case.passed for case in real)
        caught = weakness_caught(weak, names)
        print(f"real run passes: {good}; weakened run reported FAIL: {caught}", file=sys.stderr)
        return 0 if good and caught else 1
    cases = _run(names, options.seed, options.weaken)
    stem = "quality-weakened" if options.weaken else "quality"
    title = (
        "Quality bench: weakened generator"
        if options.weaken
        else "Quality bench: neutral multi-table worlds"
    )
    _write(options.out, stem, title, cases, options.seed, options.weaken)
    print(render_markdown(title, cases))
    if options.weaken:
        # Caught means the relating properties fail in every world, not that some case failed.
        return 0 if weakness_caught(cases, names) else 1
    return 1 if any(not case.passed for case in cases) else 0


if __name__ == "__main__":
    raise SystemExit(main())
