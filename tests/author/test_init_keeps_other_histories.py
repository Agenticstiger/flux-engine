# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` leaves out the one history the plan refuses, and keeps the others.

The contract has two tables with a history: the plan versions of ``history-init`` and, beside
them, the versions of a seat, whose profile is the same under other names. The seat's natural
entity can be made a foreign key as well, which no history lays out, so the plan refuses it.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest
import yaml

from flux_engine.author import bundle as authoring
from flux_engine.cli._init import run_init

from .test_history_init import CONTRACT, _bins, _metrics, _namespace, _profile, _states
from .test_projection_init import CONTRACT as PROJECTED
from .test_projection_init import _profile_with

pytestmark = pytest.mark.integration

CONTINUABLE = CONTRACT.parents[1] / "continue-init"
WINDOW = ("2024-01-01", "2026-01-01")
SEAT = "seat_version"


def _named(value: Any) -> Any:
    """*value* with each name of the plan's columns turned into the seat's."""
    text = json.dumps(value)
    for old, new in (("plan_version", SEAT), ("plan_id", "seat_id"), ("version_id", "seat_row")):
        text = text.replace(old, new)
    return json.loads(text)


def _contract(path: Path, *, refused: bool) -> str:
    """*path* with both tables; with *refused* the seat's natural entity is its foreign key to the account."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    (versions,) = [item for item in contract["exposes"] if item["exposeId"] == "plan_version"]
    seat = _named(copy.deepcopy(versions))
    if refused:
        for entity in seat["semantics"]["entities"]:
            if entity["type"] == "natural":
                entity["expr"] = "account_id"
    contract["exposes"].append(seat)
    return str(yaml.safe_dump(contract, sort_keys=False))


def _both(profile: Dict[str, Any], *, refused: bool) -> Dict[str, Any]:
    seat = _named(copy.deepcopy(profile["tables"]["plan_version"]))
    if refused:
        seat["history"]["entity"] = ["account_id"]
    profile["tables"][SEAT] = seat
    return profile


def _run(
    tmp_path: Path,
    *,
    refused: bool,
    of: Path = CONTRACT,
    profile: Optional[Dict[str, Any]] = None,
    **options: Any,
) -> Any:
    """init over the contract *of* with the seat beside it, and its *profile*, the plan's when none is given."""
    held = _both(profile or _profile(), refused=refused)
    (tmp_path / "plans.fluid.yml").write_text(_contract(of, refused=refused), encoding="utf-8")
    (tmp_path / "plans.profile.json").write_text(json.dumps(held), encoding="utf-8")
    return run_init(
        str(tmp_path / "bundle"),
        contract=str(tmp_path / "plans.fluid.yml"),
        profile=str(tmp_path / "plans.profile.json"),
        **options,
    )


def _histories(tmp_path: Path) -> List[str]:
    return [str(entry["emit"]) for entry in _namespace(tmp_path).get("history", [])]


def _note(result: Any, expose: str) -> Tuple[str, str]:
    held = _states(result)[f"/tables/{expose}/history/versionsPerEntity"]
    return held["state"], held["note"]


def test_both_histories_are_written_when_the_plan_takes_both(tmp_path: Path) -> None:
    result = _run(tmp_path, refused=False)
    assert result.exit_code == 0, result.stderr
    assert _histories(tmp_path) == ["plan_version", SEAT]


@pytest.mark.parametrize("window", [None, WINDOW], ids=["", "window"])
def test_a_refused_history_goes_alone_and_the_report_says_why(
    tmp_path: Path, window: Optional[Tuple[str, str]]
) -> None:
    result = _run(tmp_path, refused=True, **({"window": window} if window else {}))
    assert result.exit_code == 0, result.stderr
    assert _histories(tmp_path) == ["plan_version"]
    assert _note(result, "plan_version")[0] == "used"
    state, note = _note(result, SEAT)
    assert state == "unused" and "refused, so none is written" in note and SEAT in note


def test_the_history_that_is_kept_keeps_its_projections(tmp_path: Path) -> None:
    profile = _profile_with("plan_current", "plan_change")
    result = _run(tmp_path, refused=True, of=PROJECTED, profile=profile)
    assert result.exit_code == 0, result.stderr
    namespace = _namespace(tmp_path)
    assert _histories(tmp_path) == ["plan_version"]
    assert [entry["emit"] for entry in namespace["snapshots"]] == ["plan_current"]
    assert [entry["emit"] for entry in namespace["events"]] == ["plan_change"]
    assert _note(result, SEAT)[0] == "unused"


def test_a_clone_continues_the_history_that_is_kept(tmp_path: Path) -> None:
    profile = json.loads((CONTINUABLE / "profile.json").read_text(encoding="utf-8"))
    of = CONTINUABLE / "contract.fluid.yml"
    result = _run(tmp_path, refused=True, of=of, profile=profile, clone=True)
    assert result.exit_code == 0, result.stderr
    assert _histories(tmp_path) == ["plan_version"]
    continued = _namespace(tmp_path)["continuation"]["histories"]
    assert [held["emit"] for held in continued] == ["plan_version"]


def test_a_window_that_the_plan_refuses_the_histories_in_is_still_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window is the person's, so what it alone breaks is not answered by dropping a history."""
    real = authoring._check

    def refused_in_the_window(files: Any, *args: Any, **options: Any) -> None:
        if any(b"2024-01-01" in entry.data for entry in files):
            raise authoring.AuthorError("FLX-3403: history (plan_version): the window is too short")
        real(files, *args, **options)

    monkeypatch.setattr(authoring, "_check", refused_in_the_window)
    result = _run(tmp_path, refused=False, window=WINDOW)
    assert result.exit_code == 1 and "window given with --window" in (result.stderr or "")
    assert "the window is too short" in (result.stderr or "")
    assert not (tmp_path / "bundle").exists()


def test_a_window_is_reported_for_a_history_that_only_it_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the window the plan refuses the other history, which says nothing of this one."""
    real = authoring._check

    def refuse(files: Any, *args: Any, **options: Any) -> None:
        text = "\n".join(entry.data.decode("utf-8") for entry in files)
        if "2024-01-01" in text:
            raise authoring.AuthorError(f"FLX-3403: history ({SEAT}): the window is too short")
        if "- emit: plan_version" in text:
            raise authoring.AuthorError("FLX-3403: history (plan_version): refused anyway")
        real(files, *args, **options)

    monkeypatch.setattr(authoring, "_check", refuse)
    result = _run(tmp_path, refused=False, window=WINDOW)
    assert result.exit_code == 1 and "the window is too short" in (result.stderr or "")
    assert not (tmp_path / "bundle").exists()


def test_a_window_that_makes_room_for_one_history_keeps_it_when_the_other_is_refused(
    tmp_path: Path,
) -> None:
    """Without the window the plan refuses both, and with it only the seat, whatever the window."""
    profile = _profile()
    plan = profile["tables"]["plan_version"]
    plan["rowCount"] = 18_500
    plan["history"]["versionsPerEntity"] = _bins(["900", "950"], [20], 20)
    plan["columns"]["plan_id"]["metrics"] = _metrics("1", "20", 1850)
    alone = tmp_path / "alone"
    alone.mkdir()
    assert _run(alone, refused=True, profile=copy.deepcopy(profile)).exit_code == 0
    assert _histories(alone) == []
    window = ("2012-01-01", "2026-01-01")
    result = _run(tmp_path, refused=True, profile=profile, window=window)
    assert result.exit_code == 0, result.stderr
    assert _histories(tmp_path) == ["plan_version"]
    assert _note(result, "plan_version")[0] == "used"
    state, note = _note(result, SEAT)
    assert state == "unused" and SEAT in note and "plan_version" not in note


def test_two_refused_histories_go_one_after_the_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    passes: List[List[str]] = []

    def refuse_each(files: Any, *args: Any, **options: Any) -> None:
        (text,) = [e.data.decode("utf-8") for e in files if e.name.startswith("simulation")]
        block = yaml.safe_load(text)["extensions"]["com.agentics.flux/1"]
        held = [entry["emit"] for entry in block.get("history", [])]
        passes.append(held)
        if held:
            raise authoring.AuthorError(f"FLX-3403: history ({held[-1]}): refused")

    monkeypatch.setattr(authoring, "_check", refuse_each)
    result = _run(tmp_path, refused=False)
    assert result.exit_code == 0, result.stderr
    assert passes == [["plan_version", SEAT], ["plan_version"], []]
    assert f"history ({SEAT}): refused" in _note(result, SEAT)[1]
    assert "history (plan_version): refused" in _note(result, "plan_version")[1]


@pytest.mark.parametrize(
    ("reason", "named"),
    [
        ("history (b): its parent 'a' has none", ["b"]),
        ("expose 'a' relationship 'x' reaches 'b', which declares a history", ["b"]),
        ("emit 'b': rule 'a' determines a column", ["b"]),
        ("column 'c' of ('b') and 'a'", ["b", "a"]),
        ("the ab table and a plain b", []),
    ],
)
def test_the_history_a_refusal_names(reason: str, named: List[str]) -> None:
    assert authoring._named_in(reason, ("a", "b")) == named


def test_a_projection_of_the_refused_history_goes_first_and_the_others_stay() -> None:
    held = {"now_a": "a", "now_b": "b"}
    refusal = authoring._LayersRefused(authoring.AuthorError("history (a): no"), ["a", "b"], held)
    first = authoring._leave_out(authoring._LeftOut(), refusal)
    assert (dict(first.histories), list(first.projections)) == ({}, ["now_a"])
    again = authoring._LayersRefused(
        authoring.AuthorError("history (a): no"), ["a", "b"], {"now_b": "b"}
    )
    second = authoring._leave_out(first, again)
    assert (list(second.histories), list(second.projections)) == (["a"], ["now_a"])
    unnamed = authoring._LayersRefused(authoring.AuthorError("no"), ["a", "b"], held)
    everything = authoring._leave_out(authoring._LeftOut(), unnamed)
    assert list(everything.projections) == ["now_a", "now_b"] and not everything.named


@pytest.mark.parametrize(
    ("alone", "in_the_window", "held", "blamed"),
    [
        (["a"], "history (a): no", {"now_a": "a"}, True),
        (["a", "a"], "history (a): no", {}, True),
        (["a", "a"], "snapshots (now_a): no", {"now_a": "a"}, False),
        (["now_a"], "snapshots (now_a): no", {"now_a": "a"}, True),
        (["now_a"], "history (a): no", {"now_a": "a"}, False),
        (["a"], "history (a): no", {}, False),
        (["a", "a"], "history (b): no", {"now_a": "a"}, False),
        (["a", "a"], "no", {"now_a": "a"}, False),
    ],
    ids=[
        "the same history, its projections first",
        "the same history, with none left",
        "a projection that only went with its history",
        "the same projection",
        "a history of which only a projection was refused",
        "a history that stayed without its projections",
        "another history",
        "a refusal that names none",
    ],
)
def test_a_refusal_in_the_window_is_not_the_windows_when_the_same_one_is_refused_without_it(
    alone: List[str], in_the_window: str, held: Dict[str, str], blamed: bool
) -> None:
    """*alone* is what each refusal without the window named, *held* the projections left in the window."""
    left_out, projections = authoring._LeftOut(), {"now_a": "a", "month_a": "a"}
    for name in alone:
        kind = "history" if name == "a" else "snapshots"
        error = authoring.AuthorError(f"{kind} ({name}): no")
        still = {emit: of for emit, of in projections.items() if emit not in left_out.projections}
        left_out = authoring._leave_out(
            left_out, authoring._LayersRefused(error, ["a", "b"], still)
        )
    refusal = authoring._LayersRefused(authoring.AuthorError(in_the_window), ["a", "b"], held)
    assert authoring._blames(refusal, left_out) is blamed
