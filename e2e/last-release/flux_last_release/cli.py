# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``python -m flux_last_release``: both engines on every input of the init tests, compared.

* ``run`` does it all and prints the result;
* ``save``, ``compare`` and ``result`` are its three steps, for a run that is cut into shares: the inputs are saved once,
  ``compare --share 2/4`` takes a part of them and writes ``share.json``, and ``result`` joins the parts and says once, for
  all of them, whether the comparison is right. A part that is missing fails it.

Nothing here imports an engine: each runs in its own environment, in processes of its own (``worker.py``).
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Tuple

from flux_last_release import compare
from flux_last_release.selection import files_that_call_init

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = ROOT.parents[1]
CHANGES = ROOT / "changed_on_purpose.toml"
WORKER = Path(__file__).with_name("worker.py")
#: The seeds an input whose rows were drawn anew is run with again.
OTHER_SEEDS = (20_240_607, 713_301)
#: How many seconds one command of the release may take. This checkout gets three times as long, so that one that does
#: not end is seldom a busy machine. It fails nothing either way, and the result names it.
LIMIT = 120
#: With more than one input in ten that did not end in time, too little was compared to call the result green.
MOST_UNENDED = 0.1
#: The tests whose input is too large to run here, each with why. Its bundle is what the test looks at.
TOO_LARGE = {
    "tests/cli/test_init_verifies.py::"
    "test_a_profile_whose_history_would_derive_a_hundred_million_rows_is_written_quickly": (
        "a run of a hundred million rows"
    )
}
#: Fewer inputs than this from all test files means that saving them went wrong.
LEAST_INPUTS = 1000
#: How many inputs one test function may add. One of them cuts a statistic after the other from a profile, about 880
#: inputs that all lead to the same bundle, and would be half of the run.
MOST_OF_ONE_TEST = 40
#: Three in four inputs are right with a release; the others are of tests that want a refusal or a failing run. With
#: fewer than half of them right, the release did not run as it should, and there is nothing to compare with.
LEAST_RIGHT = 0.5
PYPI = "https://pypi.org/pypi/flux-sim-engine/json"


class Side(NamedTuple):
    """One engine: its Python, where the engine and flux-stats have to lie, and the limit of a command."""

    python: Path
    engine: Path
    stats: Path
    limit: int


def environment() -> Dict[str, str]:
    """This process's environment without another engine on the path, and one thread for each library."""
    dropped = ("PYTHONPATH", "VIRTUAL_ENV")
    kept = {name: value for name, value in os.environ.items() if name not in dropped}
    threads = ("OMP", "MKL", "OPENBLAS", "VECLIB_MAXIMUM", "NUMEXPR")
    return {**kept, **{f"{name}_NUM_THREADS": "1" for name in threads}}


def capture(python: Path, cases: Path, workers: int, only: Optional[str]) -> None:
    """Every distinct input of the init tests, saved under *cases*."""
    cases.mkdir(parents=True)
    command = [str(python), "-m", "pytest", "-p", "flux_last_release.capture"]
    command += ["-p", "no:cacheprovider", "-q", "-n", str(workers)]
    command += [only] if only else files_that_call_init(REPOSITORY)
    env = {**environment(), "LAST_RELEASE_CASES": str(cases), "PYTHONPATH": str(ROOT)}
    with (cases.parent / "capture.log").open("w", encoding="utf-8") as log:
        ran = subprocess.run(command, cwd=REPOSITORY, env=env, stdout=log, stderr=log, check=False)
    if ran.returncode not in (0, 1):  # 1: a test whose init was stopped fails, as it should here
        raise SystemExit(
            f"the tests ended with {ran.returncode}: read {cases.parent / 'capture.log'}"
        )


def work(side: Side, cases: Path, out: Path, workers: int, *more: str) -> None:
    """One engine on the saved inputs, *workers* processes at a time."""
    out.mkdir(parents=True)
    command = [str(side.python), "-P", str(WORKER), "--engine-under", str(side.engine)]
    command += ["--stats-under", str(side.stats), "--limit", str(side.limit)]
    command += ["--cases", str(cases), "--out", str(out), *more]
    running = [
        subprocess.Popen([*command, "--share", f"{share}/{workers}"], cwd=out, env=environment())
        for share in range(1, workers + 1)
    ]
    if any([process.wait() != 0 for process in running]):
        raise SystemExit(f"the engine under {side.engine} did not finish the inputs")


def results(out: Path) -> Dict[str, Any]:
    paths = sorted(out.glob("*/result.json"))
    return {path.parent.name: json.loads(path.read_text("utf-8")) for path in paths}


def both(out: Dict[str, Path], names: Sequence[str]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """The results of the two engines, each of which has to have one for every input of *names*."""
    old, new = results(out["release"]), results(out["main"])
    if sorted(old) != sorted(names) or sorted(new) != sorted(names):
        raise SystemExit(
            f"{len(names)} inputs, {len(old)} results of the release and {len(new)} of this checkout"
        )
    return old, new


def newest_release() -> str:
    """The newest version on PyPI, or ``""`` when it cannot be read: that is no reason to fail."""
    try:
        with urllib.request.urlopen(PYPI, timeout=20) as answer:
            return str(json.load(answer)["info"]["version"])
    except Exception:  # noqa: BLE001 - whatever went wrong, the comparison stands
        return ""


def versions_of(python: Path) -> List[str]:
    """The Python, NumPy and engine versions of an environment."""
    code = (
        "import sys; from importlib.metadata import version as v; "
        "print('%d.%d' % sys.version_info[:2], v('numpy'), v('flux-sim-engine'))"
    )
    ran = subprocess.run(
        [str(python), "-P", "-c", code], capture_output=True, text=True, check=True
    )
    return ran.stdout.split()


def commit_of(repository: Path) -> str:
    """The commit *repository* stands on, and whether something in it is not committed; ``""`` outside of git."""

    def git(*words: str) -> str:
        command = ["git", "-C", str(repository), *words]
        ran = subprocess.run(command, capture_output=True, text=True, check=False)
        return ran.stdout.strip() if ran.returncode == 0 else ""

    held = git("rev-parse", "HEAD")
    changed = held and git("status", "--porcelain", "--untracked-files=no")
    return f"{held}, with changes that are not committed" if changed else held


def notes(path: Path) -> List[str]:
    """What the plugin wrote down beside the cases, one line each: the reason, a tab, and the test."""
    return path.read_text("utf-8").splitlines() if path.exists() else []


def inputs(cases: Path) -> List[str]:
    return sorted(each.name for each in cases.iterdir() if each.is_dir())


def spared(cases: Path, most: int = MOST_OF_ONE_TEST) -> int:
    """Take out the inputs of :data:`TOO_LARGE`, and what one test function adds beyond *most*, and count them.

    They are the same ones in every run.
    """
    held: Dict[str, List[str]] = {}
    for name in inputs(cases):
        test = json.loads((cases / name / "case.json").read_text("utf-8"))["test"]
        held.setdefault(test.partition("[")[0], []).append(name)
    left: Dict[str, str] = {}
    for test, names in held.items():
        if test in TOO_LARGE:
            left.update(dict.fromkeys(names, f"{TOO_LARGE[test]}\t{test}"))
        else:
            left.update(dict.fromkeys(names[most:], f"more than {most} inputs of one test\t"))
    for name in left:
        shutil.rmtree(cases / name)
    if left:
        with (cases / "skipped.txt").open("a", encoding="utf-8") as log:
            log.writelines(f"{line}\n" for line in left.values())
    return len(left)


def share_of(names: Sequence[str], share: str) -> List[str]:
    """The inputs of *share*, ``2/4`` being the second of four: together the shares hold each input once."""
    index, shares = (int(part) for part in share.split("/"))
    if not 1 <= index <= shares:
        raise SystemExit(f"--share {share}: the first of four is 1/4 and the last is 4/4")
    return list(names[index - 1 :: shares])


def saved(args: argparse.Namespace, root: Path) -> Path:
    cases = root / "cases"
    begun = time.monotonic()
    capture(args.main_python, cases, args.workers, args.only)
    spared(cases)
    print(f"{len(inputs(cases))} inputs saved in {round(time.monotonic() - begun)} s", flush=True)
    return cases


def compared(args: argparse.Namespace, root: Path, cases: Path) -> Dict[str, Any]:
    """One share of the inputs with both engines, as ``share.json`` holds it."""
    every = inputs(cases)
    names = share_of(every, args.share)
    chosen = root / "inputs.txt"
    chosen.write_text("\n".join(names), "utf-8")
    seconds: Dict[str, int] = {}
    installed = args.release_python.parent.parent
    stats = REPOSITORY / "packages/flux-stats"
    sides = {
        "release": Side(args.release_python, installed, installed, LIMIT),
        "main": Side(args.main_python, REPOSITORY / "flux_engine", stats, 3 * LIMIT),
    }

    def of_both(suffix: str, only: Path, wanted: Sequence[str], *more: str) -> Tuple[Any, Any]:
        out = {name: root / f"{name}{suffix}" for name in sides}
        for name, side in sides.items():
            begun = time.monotonic()
            release = ["--of-release", str(out["release"])] if name == "main" and not suffix else []
            work(side, cases, out[name], args.workers, "--only", str(only), *release, *more)
            seconds[f"{name}{suffix}"] = round(time.monotonic() - begun)
        return both(out, wanted)

    old, new = of_both("", chosen, names)
    unended: Dict[str, List[str]] = {}
    for case in names:
        for whose, made in (("the release", old[case]), ("this checkout", new[case])):
            unended.setdefault(case, []).extend(
                f"{step.replace('_', ' of ')} of {whose}" for step in compare.unfinished(made)
            )
    found = [one for case in names for one in compare.findings(case, old[case], new[case])]
    drawn = sorted({one.case for one in found if one.drawn})
    again: Dict[str, List[Tuple[str, str]]] = {case: [] for case in drawn}
    if drawn:
        only = root / "drawn-anew.txt"
        only.write_text("\n".join(drawn), "utf-8")
        for seed in OTHER_SEEDS:
            first, second = of_both(f"-{seed}", only, drawn, "--seed", str(seed))
            for case in drawn:
                again[case].append((compare.state(first[case]), compare.state(second[case])))
    released, current = versions_of(args.release_python), versions_of(args.main_python)
    return {
        "share": args.share,
        "every_input": every,
        "inputs": names,
        "lost": sorted(set(notes(cases / "errors.txt"))),
        "skipped": [line.split("\t")[0] for line in notes(cases / "skipped.txt")],
        "unended": {case: ", ".join(which) for case, which in unended.items() if which},
        "states": {case: [compare.state(old[case]), compare.state(new[case])] for case in names},
        "findings": [asdict(one) for one in found],
        "again": again,
        "tests": {
            case: json.loads((cases / case / "case.json").read_text("utf-8"))["test"]
            for case in names
        },
        "release": released,
        "checkout": current,
        "commit": commit_of(REPOSITORY),
        "seconds": seconds,
    }


def missing(parts: Sequence[Dict[str, Any]], shares: int) -> List[str]:
    """What keeps *parts* from being a comparison of every input, in words."""
    held = collections.Counter(part["share"] for part in parts)
    wanted = [f"{index}/{shares}" for index in range(1, shares + 1)]
    lost = [f"share {share} has no result" for share in wanted if not held[share]]
    lost += [f"share {share} came {count} times" for share, count in held.items() if count > 1]
    lost += [f"share {share} is not one of {shares}" for share in held if share not in wanted]
    if len({(*part["every_input"], *part["release"], *part["checkout"]) for part in parts}) > 1:
        lost.append("the shares were not cut from the same inputs, or ran other versions")
    if len({part["commit"] for part in parts}) > 1:
        lost.append("the shares ran on different commits")
    every = {case for part in parts for case in part["every_input"]}
    left = every - {case for part in parts for case in part["inputs"]}
    if left and not lost:
        lost.append(f"{len(left)} inputs are in no share")
    return lost


def result(
    parts: Sequence[Dict[str, Any]], shares: int, *, newest: Optional[str], all_files: bool
) -> Tuple[str, bool]:
    """The parts joined: the result as Markdown, and whether it is red."""
    lost = missing(parts, shares) + sorted({why for part in parts for why in part["lost"]})
    count = len({case for part in parts for case in part["every_input"]})
    if not count or (all_files and count < LEAST_INPUTS):
        lost.append(f"only {count} inputs were saved, and there were at least {LEAST_INPUTS}")
    states = [tuple(pair) for part in parts for pair in part["states"].values()]
    right = sum(1 for before, _ in states if before == "right")
    if all_files and right < LEAST_RIGHT * count:
        lost.append(f"only {right} of {count} inputs are right with the release itself")
    unended = {case: which for part in parts for case, which in part["unended"].items()}
    if len(unended) > MOST_UNENDED * count:
        lost.append(
            f"{len(unended)} of {count} inputs did not end in time, so too few were compared"
        )
    found = [compare.Finding(**one) for part in parts for one in part["findings"]]
    again = {
        case: [(first, second) for first, second in states]
        for part in parts
        for case, states in part["again"].items()
    }
    listed = compare.changes(CHANGES, REPOSITORY)
    verdict = compare.judged(
        found, listed, again, every_input=all_files and not lost, all_ended=not unended
    )
    released, current = (
        (parts[0]["release"], parts[0]["checkout"]) if parts else (["", "", "?"], ["", ""])
    )
    commit = parts[0]["commit"] if parts else ""
    text = f"{released[2]} against commit {commit or 'unknown'}.\n\n"
    text += compare.summary(
        verdict,
        collections.Counter((before, now) for before, now in states),
        {case: test for part in parts for case, test in part["tests"].items()},
        release=released[2],
        newest=newest,
        lost=lost,
        skipped=collections.Counter(parts[0]["skipped"]) if parts else {},
        unended=unended,
    )
    text += (
        f"\n{released[2]} on Python {released[0]} and NumPy {released[1]}, "
        f"this checkout on {current[0]} and {current[1]}. {count} inputs.\n\n"
    )
    if parts and released[1] != current[1]:
        text += (
            "The two ran on another NumPy, which can move rows by itself: set the one of uv.lock in "
            "e2e/last-release/pyproject.toml and lock that project again.\n\n"
        )
    for part in sorted(parts, key=lambda part: str(part["share"])):
        took = ", ".join(f"{name} {seconds} s" for name, seconds in part["seconds"].items())
        text += f"- Share {part['share']}, {len(part['inputs'])} inputs: {took}\n"
    return text, bool(verdict.red or lost)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="flux_last_release", description=__doc__)
    steps = parser.add_subparsers(dest="step", required=True)
    engines = argparse.ArgumentParser(add_help=False)
    engines.add_argument("--main-python", type=Path, default=REPOSITORY / ".venv/bin/python")
    engines.add_argument("--release-python", type=Path, default=ROOT / ".venv/bin/python")
    engines.add_argument(
        "--work-root", type=Path, required=True, help="a folder that does not exist"
    )
    engines.add_argument("--workers", type=int, default=3)
    files = argparse.ArgumentParser(add_help=False)
    files.add_argument("--only", help="one test file, or one test, instead of all that call init")
    told = argparse.ArgumentParser(add_help=False)
    told.add_argument("--summary", type=Path, help="append the result to this file as Markdown")
    told.add_argument(
        "--newest", action="store_true", help="ask PyPI whether the pin is the last release"
    )
    steps.add_parser(
        "run", parents=[engines, files, told], help="save, compare and print the result"
    )
    steps.add_parser("save", parents=[engines, files], help="save the inputs, under cases")
    share = steps.add_parser(
        "compare", parents=[engines], help="both engines on a share of the inputs"
    )
    share.add_argument("--cases", type=Path, required=True, help="the cases folder that save made")
    share.add_argument("--share", default="1/1", help="2/4 is the second of four shares")
    joined = steps.add_parser("result", parents=[told], help="join the shares and say red or green")
    joined.add_argument("--shares", type=int, required=True, help="how many there have to be")
    joined.add_argument("parts", type=Path, nargs="*", help="the share.json files")
    args = parser.parse_args(argv)

    if args.step == "result":
        parts = [json.loads(path.read_text("utf-8")) for path in args.parts]
        shares, all_files = args.shares, True
    else:
        compare.changes(CHANGES, REPOSITORY)  # a list that cannot be read is said before the work
        root = args.work_root.resolve()
        root.mkdir(parents=True)
        if args.step == "save":
            saved(args, root)
            return 0
        if args.step == "run":
            args.share = "1/1"
        cases = args.cases.resolve() if args.step == "compare" else saved(args, root)
        part = compared(args, root, cases)
        (root / "share.json").write_text(json.dumps(part), "utf-8")
        if args.step == "compare":
            print(f"share {part['share']}: {len(part['findings'])} differences, judged by `result`")
            return 0
        parts, shares, all_files = [part], 1, args.only is None
    newest = newest_release() if args.newest else None
    text, red = result(parts, shares, newest=newest, all_files=all_files)
    print(text)
    if args.summary is not None:
        with args.summary.open("a", encoding="utf-8") as written:
            written.write(text)
    return 1 if red else 0


if __name__ == "__main__":
    sys.exit(main())
