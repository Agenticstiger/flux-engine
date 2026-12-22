# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``apply --run-id`` holds a recorded plan to the generator digests it recorded, when it generates the rows.

A recorded plan names, for each emit, the ``generatorDigest`` of the plan the generator drew its
rows from. ``apply`` rebuilds that plan under the plan's own era (the keys of ``plan.json`` that say
how it was made), so the digest it works out is the recorded one for a plan this engine still
makes the same way, and another one only when the engine moved without a plan-era key. Such a plan
could be written out again with other rows and no word; it is refused now (``FLX-2126``), before
the run is written. ``replay`` is the command that reports a moved run, as ``FLX-2106``, so it
does not make the check.

The pins: every recorded fixture plan (kernel 0.2.0, two plan eras) still applies; a plan made under
the first generator version (kernel 0.1.0) applies and records the first version's digests; a
plan-era key moves a fresh plan's digests while the older plan keeps its own and applies; a recorded
digest that is not the one this engine works out is refused and leaves the run as it was; a plan that
records none applies; rows that ``plan`` staged are committed without the check; and ``replay``
still says ``FLX-2106``.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine import engine
from flux_engine.cli import main
from flux_engine.core.digest import build_plan_digest
from flux_engine.core.errors import FluxError
from flux_engine.stages.apply import require_generator_digests
from flux_engine.stages.errors import FLX_2126
from flux_engine.stages.layout import run_id_for
from flux_engine.stages.replay import replay

from ._fleet import apply_module, plan_module
from .test_hidden_tables_run import hidden_bundle

pytestmark = pytest.mark.integration

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
RECORDED = [
    ("facts-run-0.9.0", "d2eff202de47ef18"),
    ("end-share-run-0.11.1", "a28e95573384a621"),
    ("history-pool-runs", "3ca44ce44e9d8fa8"),
    ("history-pool-runs", "aab02235d73a58e0"),
]
TELCO = FIXTURES / "telco-fidelity-small"


def _copy(tmp_path: Path, fixture: str, run_id: str) -> Tuple[Path, Path]:
    shutil.copytree(FIXTURES / fixture, tmp_path / "run")
    state = tmp_path / "run" / "state"
    assert (state / "runs" / run_id / "plan.json").is_file()
    return tmp_path / "run" / "bundle", state


def _digests(plan: Dict[str, Any]) -> Dict[str, str]:
    return {
        expose: entry["generator"]["generatorDigest"]
        for expose, entry in plan["emits"].items()
        if "generator" in entry
    }


def _rewritten(state: Path, run_id: str, change: Any) -> str:
    """Change the recorded plan, give it its own plan digest and run id again, and return that id."""
    path = state / "runs" / run_id / "plan.json"
    document = json.loads(path.read_text("utf-8"))
    change(document)
    document.pop("planDigest", None)
    document["planDigest"] = build_plan_digest(document).ref.value
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    new_id = run_id_for(document["planDigest"])
    (state / "runs" / run_id).rename(state / "runs" / new_id)
    return new_id


def _tree(directory: Path) -> Dict[str, bytes]:
    return {
        str(path.relative_to(directory)): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def _apply(bundle: Path, state: Path, run_id: str, *, check: bool = True) -> Any:
    return apply_module.apply(
        bundle,
        run_id=run_id,
        state_dir=state,
        auto_plan=False,
        use_stage=False,
        check_generator_digests=check,
    )


def _stale(plan: Dict[str, Any]) -> None:
    for entry in plan["emits"].values():
        if "generator" in entry:
            entry["generator"]["generatorDigest"] = "sha256:" + "0" * 64
            return
    raise AssertionError("the plan records no generator digest")


# --------------------------------------------------------------- a recorded plan still applies


@pytest.mark.parametrize("fixture, run_id", RECORDED)
def test_every_recorded_fixture_plan_applies_under_the_digests_it_recorded(
    tmp_path: Path, fixture: str, run_id: str
) -> None:
    (
        bundle,
        state,
    ) = _copy(tmp_path, fixture, run_id)
    recorded = json.loads((state / "runs" / run_id / "plan.json").read_text("utf-8"))
    assert _digests(recorded), "the fixture records no generator digest"
    applied = _apply(bundle, state, run_id)
    assert applied.success, applied.stderr


def test_the_recorded_plans_cover_the_generator_of_kernel_two() -> None:
    kernels = set()
    for fixture, run_id in RECORDED:
        document = json.loads(
            (FIXTURES / fixture / "state" / "runs" / run_id / "plan.json").read_text("utf-8")
        )
        kernels.add(document["kernelVersion"])
    assert kernels == {"0.2.0"}


def test_a_plan_of_the_first_generator_applies_and_differs_from_the_second(tmp_path: Path) -> None:
    first = plan_module.plan(TELCO, state_dir=tmp_path / "one", kernel="0.1.0", stage=False)
    second = plan_module.plan(TELCO, state_dir=tmp_path / "two", kernel="0.2.0", stage=False)
    assert first.success and second.success
    one = json.loads(
        (tmp_path / "one" / "runs" / first.artifacts["run_id"] / "plan.json").read_text("utf-8")
    )
    two = json.loads(
        (tmp_path / "two" / "runs" / second.artifacts["run_id"] / "plan.json").read_text("utf-8")
    )
    assert one["kernelVersion"] == "0.1.0" and two["kernelVersion"] == "0.2.0"
    assert _digests(one) and _digests(one) != _digests(two)
    applied = _apply(TELCO, tmp_path / "one", first.artifacts["run_id"])
    assert applied.success, applied.stderr
    assert _apply(TELCO, tmp_path / "two", second.artifacts["run_id"]).success


# --------------------------------------------------------- plan eras keep an older plan applying


def test_a_plan_era_key_moves_a_fresh_plans_digests_and_the_older_plan_keeps_its_own(
    tmp_path: Path,
) -> None:
    bundle, state = _copy(tmp_path, "end-share-run-0.11.1", "a28e95573384a621")
    old = json.loads((state / "runs" / "a28e95573384a621" / "plan.json").read_text("utf-8"))
    assert "historyEndShare" not in old and "versionCounts" not in old
    fresh = plan_module.plan(bundle, state_dir=tmp_path / "fresh", kernel="0.2.0", stage=False)
    assert fresh.success, fresh.stderr
    new = json.loads(
        (tmp_path / "fresh" / "runs" / fresh.artifacts["run_id"] / "plan.json").read_text("utf-8")
    )
    assert new["historyEndShare"] == "entities" and new["versionCounts"] == "fit"
    moved = [
        expose for expose, digest in _digests(old).items() if _digests(new).get(expose) != digest
    ]
    assert sorted(moved) == [
        "service_visit",
        "vehicle_change",
        "vehicle_current",
        "vehicle_month",
        "vehicle_version",
    ]
    applied = _apply(bundle, state, "a28e95573384a621")
    assert applied.success, applied.stderr
    assert _apply(bundle, tmp_path / "fresh", fresh.artifacts["run_id"]).success


# ------------------------------------------------------------------ a moved digest is refused


def test_a_plan_whose_recorded_digest_is_not_the_one_this_engine_works_out_is_refused(
    tmp_path: Path,
) -> None:
    bundle, state = _copy(tmp_path, "facts-run-0.9.0", "d2eff202de47ef18")
    run_id = _rewritten(state, "d2eff202de47ef18", _stale)
    before = _tree(state / "runs" / run_id)
    applied = _apply(bundle, state, run_id)
    assert not applied.success
    assert applied.error_code == "FLX-2126"
    assert _tree(state / "runs" / run_id) == before


def test_the_refusal_names_the_emit_and_both_digests_and_quotes_no_row(tmp_path: Path) -> None:
    bundle, state = _copy(tmp_path, "facts-run-0.9.0", "d2eff202de47ef18")
    recorded = json.loads((state / "runs" / "d2eff202de47ef18" / "plan.json").read_text("utf-8"))
    expose = next(iter(_digests(recorded)))
    run_id = _rewritten(state, "d2eff202de47ef18", _stale)
    message = _apply(bundle, state, run_id).stderr
    assert "FLX-2126" in message and expose in message and "sha256:" + "0" * 64 in message
    assert _digests(recorded)[expose] in message
    assert "plan again" in message


def test_a_plan_that_records_no_generator_digest_applies(tmp_path: Path) -> None:
    def forget(plan: Dict[str, Any]) -> None:
        for entry in plan["emits"].values():
            entry.pop("generator", None)

    bundle, state = _copy(tmp_path, "facts-run-0.9.0", "d2eff202de47ef18")
    run_id = _rewritten(state, "d2eff202de47ef18", forget)
    applied = _apply(bundle, state, run_id)
    assert applied.success, applied.stderr


def test_each_emit_is_checked_not_only_the_first(tmp_path: Path) -> None:
    def last(plan: Dict[str, Any]) -> None:
        with_digest: List[str] = [e for e, entry in plan["emits"].items() if "generator" in entry]
        assert len(with_digest) > 1
        plan["emits"][with_digest[-1]]["generator"]["generatorDigest"] = "sha256:" + "1" * 64

    bundle, state = _copy(tmp_path, "facts-run-0.9.0", "d2eff202de47ef18")
    run_id = _rewritten(state, "d2eff202de47ef18", last)
    assert _apply(bundle, state, run_id).error_code == "FLX-2126"


# ------------------------------------------------------------------------ replay keeps its code


def test_replay_reports_a_moved_run_as_flx_2106_and_not_as_this_check(tmp_path: Path) -> None:
    bundle, state = _copy(tmp_path, "facts-run-0.9.0", "d2eff202de47ef18")
    run_id = _rewritten(state, "d2eff202de47ef18", _stale)
    wrong = "sha256:" + "2" * 64
    replayed = replay(bundle, run_id=run_id, assert_digest=wrong, state_dir=state)
    assert not replayed.success and replayed.error_code == "FLX-2106"


def test_a_recorded_value_that_is_long_is_cut_in_the_message(tmp_path: Path) -> None:
    def long(plan: Dict[str, Any]) -> None:
        for entry in plan["emits"].values():
            if "generator" in entry:
                entry["generator"]["generatorDigest"] = "x" * 5_000
                return

    bundle, state = _copy(tmp_path, "facts-run-0.9.0", "d2eff202de47ef18")
    run_id = _rewritten(state, "d2eff202de47ef18", long)
    applied = _apply(bundle, state, run_id)
    assert applied.error_code == "FLX-2126"
    assert len(applied.stderr) < 1_000 and "x" * 200 not in applied.stderr


@pytest.mark.parametrize("value", [None, 7, ["sha256:abc"], {"a": 1}])
def test_a_recorded_value_that_is_not_text_is_not_a_digest_to_hold_the_plan_to(
    tmp_path: Path, value: Any
) -> None:
    def odd(plan: Dict[str, Any]) -> None:
        for entry in plan["emits"].values():
            if "generator" in entry:
                entry["generator"]["generatorDigest"] = value
                return

    bundle, state = _copy(tmp_path, "facts-run-0.9.0", "d2eff202de47ef18")
    run_id = _rewritten(state, "d2eff202de47ef18", odd)
    assert _apply(bundle, state, run_id).success


def _outcome(expose_id: str, digest: Any) -> Any:
    plan = None if digest is None else SimpleNamespace(digest=lambda: SimpleNamespace(value=digest))
    return SimpleNamespace(plan=plan, resolved=SimpleNamespace(expose_id=expose_id))


def test_an_emit_with_no_generator_plan_is_not_held_to_a_recorded_digest() -> None:
    recorded = {"emits": {"a": {"generator": {"generatorDigest": "sha256:" + "3" * 64}}}}
    require_generator_digests(
        recorded, SimpleNamespace(hidden_emits=[], emits=[_outcome("a", None)])
    )


def test_a_plan_with_no_emits_member_holds_nothing_to_check() -> None:
    result = SimpleNamespace(hidden_emits=[], emits=[_outcome("a", "sha256:" + "4" * 64)])
    for document in ({}, {"emits": None}, {"emits": []}, {"emits": "x"}):
        require_generator_digests(document, result)


def test_the_check_compares_the_emit_it_names_and_no_other() -> None:
    right, other = "sha256:" + "5" * 64, "sha256:" + "6" * 64
    recorded = {
        "emits": {
            "a": {"generator": {"generatorDigest": right}},
            "b": {"generator": {"generatorDigest": other}},
        }
    }
    require_generator_digests(
        recorded,
        SimpleNamespace(hidden_emits=[], emits=[_outcome("a", right), _outcome("b", other)]),
    )
    with pytest.raises(FluxError) as caught:
        require_generator_digests(
            recorded, SimpleNamespace(hidden_emits=[], emits=[_outcome("a", other)])
        )
    assert caught.value.code.code == "FLX-2126" and "'a'" in str(caught.value)


# ------------------------------------------------- who makes the check, and what else is covered


def _stale_run(tmp_path: Path) -> Tuple[Path, Path, str]:
    bundle, state = _copy(tmp_path, "facts-run-0.9.0", "d2eff202de47ef18")
    return bundle, state, _rewritten(state, "d2eff202de47ef18", _stale)


def test_the_function_that_applies_a_plan_does_not_make_the_check_unless_asked(
    tmp_path: Path,
) -> None:
    bundle, state, run_id = _stale_run(tmp_path)
    applied = apply_module.apply(
        bundle, run_id=run_id, state_dir=state, auto_plan=False, use_stage=False
    )
    assert applied.success and applied.error_code is None
    assert not _apply(bundle, state, run_id).success


def test_the_apply_command_makes_the_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle, state, run_id = _stale_run(tmp_path)
    code = main(["apply", str(bundle), "--run-id", run_id, "--state-dir", str(state)])
    assert code != 0
    assert "FLX-2126" in capsys.readouterr().err


def test_rows_that_plan_staged_are_committed_without_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The stage holds the rows made with the plan, so an engine that moved since writes no others."""

    def moved(*_: object) -> None:
        raise FluxError(FLX_2126, "the engine moved")

    codes = {}
    for name, options in (("staged", []), ("generated", ["--no-stage"])):
        state = ["--state-dir", str(tmp_path / name)]
        with monkeypatch.context() as patched:
            assert main(["plan", str(TELCO), *state, *options, "--json"]) == 0
            run_id = json.loads(capsys.readouterr().out)["artifacts"]["run_id"]
            patched.setattr(apply_module, "require_generator_digests", moved)
            codes[name] = main(["apply", str(TELCO), "--run-id", run_id, *state])
            assert ("FLX-2126" in capsys.readouterr().err) is (name == "generated")
    assert codes["staged"] == 0 and codes["generated"] != 0


def test_the_engine_facade_makes_the_check(tmp_path: Path) -> None:
    bundle, state, run_id = _stale_run(tmp_path)
    applied = asyncio.run(engine.apply(bundle, run_id=run_id, state_dir=state))
    assert not applied.success and applied.error_code == "FLX-2126"


def test_a_hidden_table_is_held_to_its_recorded_digest_as_a_written_emit_is() -> None:
    right, wrong = "sha256:" + "7" * 64, "sha256:" + "8" * 64
    recorded = {"emits": {"h": {"hidden": True, "generator": {"generatorDigest": right}}}}
    hidden = SimpleNamespace(emits=[], hidden_emits=[_outcome("h", right)])
    require_generator_digests(recorded, hidden)
    with pytest.raises(FluxError) as caught:
        require_generator_digests(
            recorded, SimpleNamespace(emits=[], hidden_emits=[_outcome("h", wrong)])
        )
    assert caught.value.code.code == "FLX-2126" and "'h'" in str(caught.value)


def test_a_recorded_value_that_is_not_a_digest_is_written_out_and_not_echoed() -> None:
    recorded = {"emits": {"a": {"generator": {"generatorDigest": "\x1b[2J\nFAKE"}}}}
    result = SimpleNamespace(emits=[_outcome("a", "sha256:" + "9" * 64)], hidden_emits=[])
    with pytest.raises(FluxError) as caught:
        require_generator_digests(recorded, result)
    message = str(caught.value)
    assert "\x1b" not in message and "\n" not in message.split("works out")[0]
    assert "FAKE" in message


def test_a_planned_hidden_table_is_held_to_its_recorded_digest(tmp_path: Path) -> None:
    bundle = hidden_bundle(tmp_path)
    state = tmp_path / "state"
    planned = plan_module.plan(bundle, state_dir=state, stage=False)
    assert planned.success, planned.stderr
    run_id = planned.artifacts["run_id"]
    recorded = json.loads((state / "runs" / run_id / "plan.json").read_text("utf-8"))
    assert recorded["emits"]["customer"]["hidden"] is True
    assert _apply(bundle, state, run_id).success

    def stale_hidden(plan: Dict[str, Any]) -> None:
        plan["emits"]["customer"]["generator"]["generatorDigest"] = "sha256:" + "0" * 64

    other = _rewritten(state, run_id, stale_hidden)
    applied = _apply(bundle, state, other)
    assert not applied.success and applied.error_code == "FLX-2126"
    assert "'customer'" in applied.stderr
