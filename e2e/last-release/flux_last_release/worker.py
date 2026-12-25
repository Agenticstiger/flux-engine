# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``init``, ``run`` and ``verify`` on a share of the saved inputs, with the engine of one environment.

Run as a file by that environment's own Python, with ``-P`` and from the work folder, so that no other engine is on its
import path; it stops when the engine or flux-stats it imports lies elsewhere than it is told. It uses nothing but the
standard library and the engine's command line, since the last release has to run it too.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import signal
import time
from pathlib import Path
from typing import Any, Dict, List

SEED = re.compile(r"^(\s+seed:\s*)\d+\s*$", re.MULTILINE)


class TookTooLong(BaseException):
    """Not an ``Exception``: the engine's own handlers must not take it for a failure of its own."""


def _stop(*_: Any) -> None:
    raise TookTooLong


def call(argv: List[str], limit: int) -> Dict[str, Any]:
    """One ``fluxsim`` command in this process: its exit code, its error, and what its JSON holds."""
    from flux_engine.cli import main

    out, err = io.StringIO(), io.StringIO()
    signal.alarm(limit)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code: Any = main(["-j", *argv])
            except SystemExit as stop:
                code = stop.code
    except TookTooLong:
        return {"exit": "timeout", "error": f"no answer in {limit} s", "artifacts": {}}
    except Exception as crash:  # noqa: BLE001 - a crash is a result to compare
        return {"exit": "crash", "error": f"{type(crash).__name__}: {crash}", "artifacts": {}}
    finally:
        signal.alarm(0)
    try:
        envelope = json.loads(out.getvalue())
    except ValueError:
        envelope = {}
    error = envelope.get("error") or {}
    return {
        "exit": code,
        "code": error.get("code") if code else None,
        "error": (error.get("message") or err.getvalue()) if code else "",
        "artifacts": envelope.get("artifacts") or {},
    }


def bundle_digest(bundle: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(each for each in bundle.rglob("*") if each.is_file()):
        digest.update(str(path.relative_to(bundle)).encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _said(result: Dict[str, Any]) -> Dict[str, Any]:
    return {key: result.get(key) for key in ("exit", "code", "error")}


def verified(work: Path, bundle: Path, state: Path, run_id: str, limit: int) -> Dict[str, Any]:
    argv = ["verify", str(bundle), "--run-id", run_id, "--state-dir", str(state)]
    argv += [
        "--profile",
        str(work / "profile.json"),
        "--scorecard-out",
        str(work / "scorecard.json"),
    ]
    return _said(call(argv, limit))


def one(case: Path, work: Path, seed: int, limit: int) -> Dict[str, Any]:
    """What this engine makes of the saved input *case*, in the folder *work*, with *seed* in its bundle."""
    shutil.copytree(case, work)
    os.chdir(work)
    wanted = json.loads((work / "case.json").read_text("utf-8"))
    bundle, state = work / "bundle", work / "state"
    made = call(["init", str(bundle), *wanted["init"]], limit)
    found: Dict[str, Any] = {"init": _said(made)}
    if made["exit"] != 0:
        return found
    if seed:
        simulation = bundle / "simulation.flux.yml"
        text, count = SEED.subn(rf"\g<1>{seed}", simulation.read_text("utf-8"))
        assert count == 1, "a bundle of init has one seed"
        simulation.write_text(text, "utf-8")
    found["bundle"] = bundle_digest(bundle)
    argv = [
        "run",
        str(bundle),
        "--state-dir",
        str(state),
        "--profile",
        "profile.json",
        "--jobs",
        "1",
    ]
    ran = call(argv, limit)
    found["run"] = _said(ran)
    if ran["exit"] != 0:
        return found
    found["plan_digest"] = ran["artifacts"]["plan"]["plan_digest"]
    found["run_digest"] = ran["artifacts"]["apply"]["run_digest"]
    found["run_id"] = ran["artifacts"]["apply"]["run_id"]
    found["verify"] = verified(work, bundle, state, found["run_id"], limit)
    return found


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine-under", type=Path, required=True)
    parser.add_argument("--stats-under", type=Path, required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--of-release", type=Path, help="the release's --out: verify its runs too")
    parser.add_argument("--only", type=Path, help="a file with the names of the cases to run")
    parser.add_argument("--share", default="1/1")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--limit", type=int, required=True, help="seconds for one command")
    args = parser.parse_args()

    import flux_engine
    import flux_stats

    for package, under in ((flux_engine, args.engine_under), (flux_stats, args.stats_under)):
        home = Path(str(package.__file__)).resolve()
        if under.resolve() not in home.parents:
            raise SystemExit(f"this is {package.__name__} at {home}, not one under {under}")
    signal.signal(signal.SIGALRM, _stop)
    index, shares = (int(part) for part in args.share.split("/"))
    names = sorted(each.name for each in args.cases.iterdir() if each.is_dir())
    if args.only is not None:
        kept = set(args.only.read_text("utf-8").split())
        names = [name for name in names if name in kept]
    for name in names[index - 1 :: shares]:
        begun = time.monotonic()
        found = one(args.cases / name, args.out / name / "work", args.seed, args.limit)
        old = args.of_release / name if args.of_release is not None else None
        if old is not None:
            before = json.loads((old / "result.json").read_text("utf-8"))
            if "run_id" in before:
                # A copy: the release's run is read by nobody but this, and stays as it was made.
                held = args.out / name / "release"
                shutil.copytree(old / "work", held)
                found["verify_release"] = verified(
                    held, held / "bundle", held / "state", before["run_id"], args.limit
                )
                shutil.rmtree(held)
        found["seconds"] = round(time.monotonic() - begun, 2)
        (args.out / name / "result.json").write_text(json.dumps(found), "utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
