# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A Simulation that emits one ``exposeId`` from two contracts is refused (``FLX-3105``).

A run names an emit by its ``exposeId`` alone: ``emits/<exposeId>.ndjson``, and the entry in the plan,
the receipt and the run digest. Two contracts that each hold an expose of that name gave one file, the
rows of the emit listed last, at exit 0, and ``verify`` and ``replay`` agreed with it.

The pins: ``validate``, ``plan`` and ``run`` refuse such a bundle, name both contracts and the
``exposeId`` and write no run; the same two contracts under two names each keep their rows; and a plan
or a run recorded before the refusal is refused by ``apply``, ``replay``, ``verify`` and ``ship``, which
leave its files as they were.
"""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest
import yaml

from flux_engine.cli import main
from flux_engine.core.digest import digest_of_contract
from flux_engine.seam import resolve

pytestmark = pytest.mark.integration

STAR = Path(__file__).resolve().parents[1] / "fixtures" / "shared-copies"
NAMESPACE = "com.agentics.flux/1"


def _bundle(root: Path, names: Tuple[str, str]) -> Path:
    """Two contracts of one table each, ``retail.a`` and ``retail.b``, their exposes called *names*.

    The key column is ``a_id`` in the one and ``b_id`` in the other, so a stream says whose it is.
    """
    shutil.copytree(STAR, root)
    star = yaml.safe_load((root / "store-star.fluid.yml").read_text("utf-8"))
    (root / "store-star.fluid.yml").unlink()
    path = root / "simulation.flux.yml"
    simulation = yaml.safe_load(path.read_text("utf-8"))
    blocks = simulation["extensions"][NAMESPACE]["emits"]
    emits: List[Dict[str, Any]] = []
    for letter, name in zip("ab", names, strict=True):
        contract = {**copy.deepcopy(star), "id": f"retail.{letter}"}
        expose = contract["exposes"][0]
        contract["exposes"] = [expose]
        expose["exposeId"] = name
        expose["contract"]["schema"][0]["name"] = f"{letter}_id"
        expose["semantics"]["entities"][0]["expr"] = f"{letter}_id"
        (root / f"{letter}.fluid.yml").write_text(
            yaml.safe_dump(contract, sort_keys=False), "utf-8"
        )
        pin = digest_of_contract(contract, subject="contract").value
        emits.append(
            {
                "productRef": contract["id"],
                "exposeId": name,
                "fluidVersion": contract["fluidVersion"],
                "provenance": {"contractDigest": pin},
            }
        )
    simulation["spec"]["emits"] = emits
    simulation["extensions"][NAMESPACE]["emits"] = {
        name: copy.deepcopy(blocks["customer"]) for name in names
    }
    path.write_text(yaml.safe_dump(simulation, sort_keys=False), "utf-8")
    return root


def _recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *command: str) -> Tuple[Path, Path]:
    """The bundle with one name twice, and the state of *command* run on it without the refusal."""
    bundle, state = _bundle(tmp_path / "bundle", ("customer", "customer")), tmp_path / "state"
    with monkeypatch.context() as earlier:
        earlier.setattr(resolve, "require_one_emit_per_expose", lambda simulation, *, where: None)
        assert main([command[0], str(bundle), *command[1:], "--state-dir", str(state)]) == 0
    return bundle, state


def _files(state: Path) -> Dict[str, bytes]:
    return {
        str(path.relative_to(state)): path.read_bytes()
        for path in sorted(state.rglob("*"))
        if path.is_file()
    }


def _assert_refused(err: str) -> None:
    assert "FLX-3105" in err
    assert "emits[0] of 'retail.a' and emits[1] of 'retail.b'" in err
    assert "the same exposeId 'customer'" in err


@pytest.mark.parametrize("command", ["validate", "plan", "run"])
def test_two_contracts_that_share_an_expose_id_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    bundle, state = _bundle(tmp_path / "bundle", ("customer", "customer")), tmp_path / "state"
    placed = [] if command == "validate" else ["--state-dir", str(state)]
    assert main([command, str(bundle), *placed]) == 1
    _assert_refused(capsys.readouterr().err)
    assert not list(state.rglob("plan.json"))


def test_two_contracts_with_an_expose_id_each_keep_their_rows(tmp_path: Path) -> None:
    bundle, state = _bundle(tmp_path / "bundle", ("customer", "client")), tmp_path / "state"
    assert main(["run", str(bundle), "--verify", "--state-dir", str(state)]) == 0
    (run,) = (state / "runs").iterdir()
    plan = json.loads((run / "plan.json").read_text("utf-8"))
    keys = {name: entry["generator"]["columns"][0] for name, entry in plan["emits"].items()}
    assert keys == {"customer": "a_id", "client": "b_id"}
    for name in keys:
        assert (run / "emits" / f"{name}.ndjson").read_bytes().count(b"\n") == 40


@pytest.mark.parametrize("options", [[], ["--no-stage"]], ids=["staged", "not staged"])
def test_a_recorded_plan_of_such_a_bundle_is_not_applied(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    options: List[str],
) -> None:
    bundle, state = _recorded(tmp_path, monkeypatch, "plan", *options)
    (run,) = (state / "runs").iterdir()
    held = _files(state)
    capsys.readouterr()
    assert main(["apply", str(bundle), "--run-id", run.name, "--state-dir", str(state)]) == 1
    _assert_refused(capsys.readouterr().err)
    assert _files(state) == held


@pytest.mark.parametrize("command", ["apply", "replay", "verify", "ship"])
def test_a_recorded_run_of_such_a_bundle_is_refused_and_kept_as_it_was(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
) -> None:
    """The run holds one stream of the two, so no command may say it is the bundle's run."""
    bundle, state = _recorded(tmp_path, monkeypatch, "run")
    (run,) = (state / "runs").iterdir()
    receipt = json.loads((run / "receipt.json").read_text("utf-8"))
    assert list(receipt["emits"]) == ["customer"]
    held = _files(state)
    extra = {
        "replay": ["--assert-digest", receipt["runDigest"]],
        "ship": ["--out", str(tmp_path / "out")],
    }.get(command, [])
    capsys.readouterr()
    place = ["--run-id", run.name, *extra, "--state-dir", str(state)]
    assert main([command, str(bundle), *place]) == 1
    _assert_refused(capsys.readouterr().err)
    assert _files(state) == held
    assert not (tmp_path / "out").exists()
