# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A pytest plugin that saves what ``fluxsim init`` is given by the tests, and runs no init.

It wraps ``author_bundle``, which every init with a contract and a profile goes through, writes the files of each distinct
input to a folder of its own under ``LAST_RELEASE_CASES``, and stops the test there. So the tests' results mean
nothing in such a run. A test that is added later adds its inputs by itself. The starter project and a profile request are
written without a profile and are no input here. A test's second init is not reached when it needs what the first one
wrote, and a command that a test starts as a process of its own does not load this plugin.

Two files beside the cases say what is not among them: ``skipped.txt`` for an input the command line cannot be given
again, and ``errors.txt`` for one that was lost, which fails the comparison.
"""

from __future__ import annotations

import hashlib
import json
import os
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Dict, List, Tuple

CASES = Path(os.environ["LAST_RELEASE_CASES"])
#: The lifecycle file each ``DeclaredHistory`` was read from: init is given the read file, not its bytes.
_READ: Dict[int, Tuple[Any, bytes]] = {}
#: The options of the ``init`` under way that act after the bundle is written, so ``author_bundle`` is not told of them.
_LATER: ContextVar[Tuple[str, ...]] = ContextVar("later", default=())


def pytest_configure(config: Any) -> None:
    import flux_engine.author as author
    from flux_engine.author import bundle, declared_history
    from flux_engine.cli import _init

    read_file, run = declared_history.read_history_file, _init.run_init

    def read(path: Any) -> Any:
        found = read_file(path)
        _READ[id(found)] = (found, Path(path).read_bytes())
        return found

    def run_init(directory: str, **options: Any) -> Any:
        later: List[str] = ["--clone"] if options.get("clone") else []
        if options.get("strict"):
            later.append("--strict")
        for pointer in options.get("allow") or ():
            later += ["--allow", pointer]
        held = _LATER.set(tuple(later))
        try:
            return run(directory, **options)
        finally:
            _LATER.reset(held)

    def save_and_stop(inputs: Any) -> Any:
        try:
            save(inputs, _LATER.get())
        except Exception as error:  # noqa: BLE001 - written down, and the comparison fails for it
            _note("errors.txt", f"{type(error).__name__}: {error}")
        raise author.AuthorError("the input is saved and init is not run")

    declared_history.read_history_file = read
    _init.run_init = run_init
    bundle.author_bundle = save_and_stop
    author.author_bundle = save_and_stop


def pytest_collectreport(report: Any) -> None:
    if report.failed:
        _note("errors.txt", f"{report.nodeid} cannot be collected")


def _note(name: str, why: str) -> None:
    with (CASES / name).open("a", encoding="utf-8") as log:
        log.write(f"{' '.join(why.split())}\t{os.environ.get('PYTEST_CURRENT_TEST', '')}\n")


def save(inputs: Any, later: Tuple[str, ...] = ()) -> None:
    """The input as files and options of the command, in a folder named by what they hold."""
    if inputs.overlay is not None:
        return _note("skipped.txt", "an overlay")  # an object here, and a file for the command
    given = (inputs.contract_path, inputs.profile_path, inputs.consumers_path)
    if not all(Path(path).is_file() for path in given if path is not None):
        return _note("skipped.txt", "a file that does not exist")  # a test of that refusal
    contract = Path(inputs.contract_path).name
    files = {
        contract: Path(inputs.contract_path).read_bytes(),
        "profile.json": Path(inputs.profile_path).read_bytes(),
    }
    options = ["--contract", contract, "--profile", "profile.json"]
    if inputs.consumers_path is not None:
        files["consumers.yml"] = Path(inputs.consumers_path).read_bytes()
        options += ["--consumers", "consumers.yml"]
    if inputs.history is not None:
        if id(inputs.history) not in _READ:
            return _note("skipped.txt", "a history that no file holds")
        files["history.yaml"] = _READ[id(inputs.history)][1]
        options += ["--history", "history.yaml"]
    if inputs.window is not None:
        options += ["--window", *map(str, inputs.window)]
    options += later
    digest = hashlib.sha256(json.dumps(options).encode())
    for name in sorted(files):
        digest.update(name.encode() + b"\0" + hashlib.sha256(files[name]).digest())
    case = CASES / digest.hexdigest()[:16]
    try:
        case.mkdir(parents=True)
    except FileExistsError:
        return None
    for name, data in files.items():
        (case / name).write_bytes(data)
    test = os.environ.get("PYTEST_CURRENT_TEST", "").rpartition(" (")[0]
    (case / "case.json").write_text(json.dumps({"test": test, "init": options}), "utf-8")
    return None
