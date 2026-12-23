# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init --clone`` writes the clone's ``continuation`` block from the contract and the profile.

Pinned here:

* the block names each history the bundle emits that an events emit reads, with a dwell from the
  history's version lengths and a hazard of ending from its end share, both traced to the profile;
* without the flag every file is the bytes ``init`` always wrote;
* a history that cannot be continued is left out, named with its reason, and when none can be
  continued nothing is written and the exit code is 1;
* the bundle it writes starts a clone: ``fluxsim clone try`` on it exits 0;
* the ``--json`` envelope carries the block's histories, the streams and the refusals.
"""

from __future__ import annotations

import json
import math
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Mapping, Tuple

import pytest
import yaml

from flux_engine.cli import main

pytestmark = pytest.mark.integration

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
CONTINUABLE = FIXTURES / "continue-init"
NAMESPACE = "com.agentics.flux/1"
YEAR_DAYS = Decimal("365.2425")


def _argv(directory: Path, contract: Path, profile: Path, *more: str) -> List[str]:
    return ["init", str(directory), "--contract", str(contract), "--profile", str(profile), *more]


def _continuable(directory: Path, *more: str) -> List[str]:
    return _argv(directory, CONTINUABLE / "contract.fluid.yml", CONTINUABLE / "profile.json", *more)


def _simulation(directory: Path) -> Dict[str, Any]:
    loaded = yaml.safe_load((directory / "simulation.flux.yml").read_text("utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _namespace(directory: Path) -> Dict[str, Any]:
    found: Dict[str, Any] = _simulation(directory)["extensions"][NAMESPACE]
    return found


def _bytes(directory: Path) -> Dict[str, bytes]:
    return {
        str(path.relative_to(directory)): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def _mean_length(length: Mapping[str, Any]) -> Decimal:
    """The mean of a lower-closed whole-day histogram, each bin by the mean of its days."""
    edges = [Decimal(text) for text in length["bins"]]
    weights = [Decimal(text) for text in length["binWeights"]]
    days = [(low + high - 1) / 2 for low, high in zip(edges[:-1], edges[1:], strict=True)]
    return sum((d * w for d, w in zip(days, weights, strict=True)), Decimal(0)) / sum(weights)


def test_the_block_is_written_with_a_dwell_and_a_hazard_traced_to_the_profile(
    tmp_path: Path,
) -> None:
    assert main(_continuable(tmp_path / "bundle", "--clone")) == 0
    namespace = _namespace(tmp_path / "bundle")
    histories = namespace["continuation"]["histories"]
    assert [held["emit"] for held in histories] == ["plan_version"]
    entry = namespace["history"][0]
    held = histories[0]
    # The dwell is the profile's version lengths, as the history entry carries them.
    assert held["dwell"] == entry["length"]
    # The hazard is the profile's end share over the span an entity is watched for: the rows the
    # profile counts per entity times the mean version length, at a constant hazard.
    profile = json.loads((CONTINUABLE / "profile.json").read_text("utf-8"))
    rows = Decimal(profile["tables"]["plan_version"]["rowCount"])
    span = rows / Decimal(entry["entities"]) * _mean_length(entry["length"]) / YEAR_DAYS
    share = float(entry["end"]["share"])
    expected = Decimal(-math.log(1 - share)) / span
    assert abs(Decimal(held["end"]["hazardPerYear"]) - expected) < Decimal("0.001")
    assert set(held) == {"emit", "dwell", "end"}


def test_the_written_bundle_is_the_one_without_the_flag_plus_the_block(tmp_path: Path) -> None:
    assert main(_continuable(tmp_path / "plain")) == 0
    assert main(_continuable(tmp_path / "clone", "--clone")) == 0
    plain, clone = _bytes(tmp_path / "plain"), _bytes(tmp_path / "clone")
    assert plain.keys() == clone.keys()
    for name in plain:
        if name != "simulation.flux.yml":
            assert plain[name] == clone[name], name
    block = yaml.safe_dump(
        {"continuation": _namespace(tmp_path / "clone")["continuation"]}, sort_keys=False
    )
    indented = "".join(f"    {line}\n" for line in block.splitlines())
    assert indented.encode() in clone["simulation.flux.yml"]
    assert (
        clone["simulation.flux.yml"].replace(indented.encode(), b"") == plain["simulation.flux.yml"]
    )
    assert b"continuation" not in plain["simulation.flux.yml"]


def test_init_without_the_flag_writes_every_fixture_pair_as_it_always_did(tmp_path: Path) -> None:
    pairs = [
        (CONTINUABLE / "contract.fluid.yml", CONTINUABLE / "profile.json"),
        (
            FIXTURES / "gym-membership-history" / "contract.fluid.yaml",
            FIXTURES / "gym-membership-history" / "profile.json",
        ),
    ]
    for index, (contract, profile) in enumerate(pairs):
        assert main(_argv(tmp_path / f"a{index}", contract, profile)) == 0
        assert main(_argv(tmp_path / f"b{index}", contract, profile)) == 0
        assert _bytes(tmp_path / f"a{index}") == _bytes(tmp_path / f"b{index}")
        assert b"continuation" not in _bytes(tmp_path / f"a{index}")["simulation.flux.yml"]


def test_a_history_no_events_emit_reads_is_refused_by_name_and_nothing_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gym = FIXTURES / "gym-membership-history"
    target = tmp_path / "bundle"
    code = main(_argv(target, gym / "contract.fluid.yaml", gym / "profile.json", "--clone", "-j"))
    assert code == 1
    document = json.loads(capsys.readouterr().out)
    assert document["error"]["code"] == "FLX-3403"
    refusals = document["artifacts"]["clone"]["refusals"]
    assert [item["emit"] for item in refusals] == ["membership_version"]
    assert "events" in refusals[0]["reason"]
    assert not target.exists()


def test_a_history_the_engine_refuses_is_named_with_its_own_reason(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.author.test_projection_init import CONTRACT, _profile_with

    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps(_profile_with("plan_change")), "utf-8")
    target = tmp_path / "bundle"
    assert main(_argv(target, CONTRACT, profile, "--clone")) == 1
    err = capsys.readouterr().err
    assert "plan_version" in err
    assert "FLX-3403" in err
    assert "version_id" in err and "no room for another row" in err
    assert not target.exists()


def test_the_bundle_it_writes_starts_a_clone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "bundle"
    assert main(_continuable(target, "--clone")) == 0
    capsys.readouterr()
    code = main(
        [
            "clone",
            "try",
            str(target),
            "--profile",
            str(CONTINUABLE / "profile.json"),
            "--ticks",
            "2",
            "-j",
        ]
    )
    assert code == 0
    document = json.loads(capsys.readouterr().out)
    assert document["ok"] is True
    assert len(document["artifacts"]["ticks"]) == 2


def test_the_json_envelope_carries_the_histories_the_streams_and_the_refusals(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(_continuable(tmp_path / "bundle", "--clone", "-j")) == 0
    artifacts = json.loads(capsys.readouterr().out)["artifacts"]
    clone = artifacts["clone"]
    assert clone["histories"] == _namespace(tmp_path / "bundle")["continuation"]["histories"]
    assert clone["streams"] == ["plan_change"]
    assert clone["refusals"] == []
    assert any("clone try" in step for step in clone["next"])
    # What the envelope always carried is still there.
    assert {"directory", "files", "next", "exposes", "ledger"} <= set(artifacts)


def test_clone_needs_a_contract_and_a_profile_and_no_overlay(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["init", str(tmp_path / "a"), "--clone"]) == 2
    assert "--clone needs --contract and --profile" in capsys.readouterr().err
    overlay = tmp_path / "overlay.yml"
    overlay.write_text("name: more\npatch: {}\n", "utf-8")
    assert main(_continuable(tmp_path / "b", "--clone", "--overlay", str(overlay))) == 2
    assert "--overlay" in capsys.readouterr().err
    assert not (tmp_path / "a").exists() and not (tmp_path / "b").exists()


# -- identifier formats ------------------------------------------------------------------------------

EVENT = "{ name: event_id, type: UUID, required: true }"
VERSION = "{ name: version_id, type: UUID, required: true }"


def _formatted(folder: Path, *changes: Tuple[str, str]) -> Path:
    """The continuable contract with columns made STRING keys that declare a format."""
    text = (CONTINUABLE / "contract.fluid.yml").read_text("utf-8")
    for old, prefix in changes:
        name = old.split()[2].rstrip(",")
        new = (
            f"{{ name: {name}, type: STRING, required: true, "
            f'identifierFormat: [{{ prefixes: [{prefix}], mask: "999999999" }}] }}'
        )
        assert old in text
        # The first of its name is plan_change's event, which the clone streams.
        text = text.replace(old, new, 1)
    path = folder / "contract.fluid.yml"
    path.write_text(text, "utf-8")
    return path


@pytest.mark.parametrize(
    ("change", "emit", "column"),
    [((EVENT, "EV-"), "plan_change", "event_id"), ((VERSION, "PV-"), "plan_version", "version_id")],
    ids=["the event's key", "the version's key"],
)
def test_a_format_a_clone_cannot_go_on_with_is_left_off_the_list_and_said(
    change: Tuple[str, str], emit: str, column: str, tmp_path: Path, capsys: Any
) -> None:
    contract, profile = _formatted(tmp_path, change), CONTINUABLE / "profile.json"
    assert main(_argv(tmp_path / "plain", contract, profile)) == 0
    assert _namespace(tmp_path / "plain")["identifiers"] == {
        emit: {column: {"shares": {f"{change[1]}999999999": "1"}}}
    }
    capsys.readouterr()
    assert main(_argv(tmp_path / "clone", contract, profile, "--clone")) == 0
    said = capsys.readouterr().out
    assert "identifiers" not in _namespace(tmp_path / "clone")
    assert _namespace(tmp_path / "clone")["continuation"]["histories"][0]["emit"] == "plan_version"
    (line,) = [line for line in said.splitlines() if "identifierFormat" in line]
    assert column in line and "--clone" in line
    code = main(
        ["clone", "try", str(tmp_path / "clone"), "--profile", str(profile), "--ticks", "2"]
    )
    assert code == 0, capsys.readouterr().err


def test_a_table_the_clone_does_not_add_to_keeps_its_format(tmp_path: Path) -> None:
    """No tick of a clone writes to a table that is neither the history nor its events."""
    contract = _formatted(
        tmp_path, (EVENT, "EV-"), ("{ name: invoice_id, type: INT, required: true }", "IN-")
    )
    argv = _argv(tmp_path / "clone", contract, CONTINUABLE / "profile.json", "--clone")
    assert main(argv) == 0
    assert set(_namespace(tmp_path / "clone")["identifiers"]) == {"plan_invoice"}


# -- the bundle it writes goes on to a clone ---------------------------------------------------------


def test_clone_up_takes_the_profile_the_bundle_pins_and_makes_a_clone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "bundle"
    assert main(_continuable(target, "--clone")) == 0
    capsys.readouterr()
    where = ["--clone-dir", str(tmp_path / "clone"), "--state-dir", str(tmp_path / "state")]
    code = main(
        ["clone", "up", str(target), "--profile", str(CONTINUABLE / "profile.json"), *where]
        + ["--ticks", "2", "-j"]
    )
    assert code == 0, capsys.readouterr().err
    assert json.loads(capsys.readouterr().out)["artifacts"]["tick"] == 2


def test_clone_up_without_the_profile_a_bundle_pins_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "bundle"
    assert main(_continuable(target, "--clone")) == 0
    capsys.readouterr()
    where = ["--clone-dir", str(tmp_path / "clone"), "--state-dir", str(tmp_path / "state")]
    assert main(["clone", "up", str(target), *where, "--ticks", "2"]) != 0
    assert not (tmp_path / "clone").exists()


def test_the_human_next_block_names_the_try_and_the_up_and_no_start_that_needs_a_run_id(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "bundle"
    assert main(_continuable(target, "--clone", "-j")) == 0
    artifacts = json.loads(capsys.readouterr().out)["artifacts"]
    assert any("clone try" in step for step in artifacts["clone"]["next"])
    assert any("clone up" in step and "--ticks 10" in step for step in artifacts["clone"]["next"])
    assert not any("clone start" in step for step in artifacts["clone"]["next"])
    other = tmp_path / "other"
    assert main(_continuable(other, "--clone")) == 0
    out = capsys.readouterr().out
    block = out[out.rindex("next:") :].splitlines()
    assert any("clone try" in line and "--profile" in line for line in block)
    assert any(
        "clone up" in line and "--ticks 10" in line and "--profile" in line for line in block
    )
    assert not any("clone start" in line for line in out.splitlines())


def test_the_hint_it_prints_for_up_runs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import shlex

    target = tmp_path / "bundle"
    assert main(_continuable(target, "--clone", "-j")) == 0
    hint = next(
        step
        for step in json.loads(capsys.readouterr().out)["artifacts"]["clone"]["next"]
        if "clone up" in step
    )
    words = shlex.split(hint)
    assert words[words.index("up") - 1] == "clone"
    argv = words[words.index("clone") :] + [
        "--clone-dir",
        str(tmp_path / "clone"),
        "--state-dir",
        str(tmp_path / "state"),
    ]
    assert main(argv) == 0


def test_a_block_that_does_not_read_back_as_the_original_plus_the_block_is_an_internal_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from flux_engine.author import continuation as continuation_module

    real = continuation_module.with_block
    calls: List[int] = []

    def damaged(files: Any, members: Any) -> Any:
        # The plan check writes the block first; the written bundle's block is the last call, and
        # it comes back without the block.
        calls.append(1)
        return real(files, members) if len(calls) == 1 else tuple(files)

    monkeypatch.setattr(continuation_module, "with_block", damaged)
    target = tmp_path / "bundle"
    code = main(_continuable(target, "--clone"))
    assert code != 0
    assert "internal error" in capsys.readouterr().err
    assert not target.exists()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("edges", "closed", "entities"),
    [(["0", "1"], "lower", 100), (["0", "10"], "upper", 0)],
    ids=["a mean version length of 0 days", "no entities"],
)
def test_a_span_of_no_days_or_no_entities_gives_no_end_and_says_so(
    edges: List[str], closed: str, entities: int
) -> None:
    from types import SimpleNamespace

    from flux_engine.author.continuation import _hazard

    entry = SimpleNamespace(
        end=SimpleNamespace(share="0.15"),
        length=SimpleNamespace(edges=edges, weights=["1"], closed=closed),
        entities=entities,
    )
    hazard, said = _hazard(entry, 1000)
    assert hazard is None
    assert said.startswith("no end:") and "entities do not end" in said
