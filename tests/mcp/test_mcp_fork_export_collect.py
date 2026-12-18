# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The fork, export and collect tools of ``fluxsim mcp`` (ADR 0045 section 6).

Each is a prepare tool and a complete tool, as the start and the controls are. One small clone of
the built-in demo world is made for the module; a fork, an export and a sweep run for real once
each, and the token rules run against a fake engine so nothing slow runs twice.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.api.stages import StageResult
from flux_engine.clone import stages
from flux_engine.mcp._errors import ToolFailure
from flux_engine.mcp._paths import ProjectRoot
from flux_engine.mcp._tokens import TokenStore
from flux_engine.mcp.tools import COLLECT_MAX_PATHS, TOOL_TABLE, ToolSet

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(sys.platform == "win32", reason="the write tools are POSIX only"),
]

NEW_TOOLS = [
    "clone_fork_prepare",
    "clone_fork_complete",
    "clone_export_prepare",
    "clone_export_complete",
    "clone_collect_prepare",
    "clone_collect_complete",
]


@pytest.fixture(scope="module")
def project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A root holding the demo clone ``one`` at tick 3, and ``early``, the same clone at tick 2."""
    root = tmp_path_factory.mktemp("project")
    result = stages.up_stage(None, ticks=2, clone_dir=root / "one", state_dir=root / ".flux")
    assert result.success, result.stderr
    shutil.copytree(root / "one", root / "early")
    result = stages.resume_stage(root / "one", ticks=1)
    assert result.success, result.stderr
    assert stages.view_of(root / "one").tick == 3
    return root


def _run(call: Any) -> Any:
    return asyncio.run(call)


def _writer(root: Path) -> ToolSet:
    return ToolSet(ProjectRoot(root), TokenStore(), allow_writes=True)


def _shows_no_absolute_path(root: Path, document: Any) -> None:
    text = json.dumps(document)
    assert str(root) not in text
    assert '"/' not in text


# -- the table ------------------------------------------------------------------------------------


def test_the_table_holds_a_prepare_and_a_complete_tool_for_fork_export_and_collect() -> None:
    specs = {spec.name: spec for spec in TOOL_TABLE}
    for name in NEW_TOOLS:
        spec = specs[name]
        if name.endswith("_prepare"):
            assert spec.read_only and not spec.write, name
        else:
            assert spec.write and not spec.read_only, name
        assert "--allow-writes" in spec.description and "shown to the person" in spec.description
    assert specs["clone_collect_complete"].destructive
    assert not specs["clone_fork_complete"].destructive
    assert not specs["clone_export_complete"].destructive
    assert not specs["clone_fork_complete"].idempotent
    assert not specs["clone_export_complete"].idempotent


@pytest.mark.parametrize(
    "tool, arguments",
    [
        ("clone_fork_prepare", {"clone_dir": "one", "clone_dir_new": "forks/x"}),
        ("clone_fork_complete", {"token": "t", "clone_dir": "one", "clone_dir_new": "forks/x"}),
        ("clone_export_prepare", {"clone_dir": "one", "to": "exports"}),
        ("clone_export_complete", {"token": "t", "clone_dir": "one", "to": "exports"}),
        ("clone_collect_prepare", {"paths": ["forks"]}),
        ("clone_collect_complete", {"token": "t", "paths": ["forks"]}),
    ],
)
def test_each_refuses_when_the_person_did_not_allow_writes(
    project: Path, tool: str, arguments: Dict[str, Any]
) -> None:
    tools = ToolSet(ProjectRoot(project), TokenStore(), allow_writes=False)
    with pytest.raises(ToolFailure, match="--allow-writes"):
        _run(tools.handler(tool)(**arguments))


# -- for real, once each --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def forked(project: Path) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """The demo clone forked at tick 2 into ``forks/short`` with a one-second ttl: the plan and the result."""
    writer = _writer(project)
    planned = _run(writer.clone_fork_prepare("one", "forks/short", at=2, ttl="PT1S"))
    assert not (project / "forks").exists(), "a prepare changes nothing"
    done = _run(writer.clone_fork_complete(planned["token"], "one", "forks/short", 2, "PT1S"))
    return planned, done


def test_a_fork_is_planned_then_made_at_the_planned_tick(
    project: Path, forked: Tuple[Dict[str, Any], Dict[str, Any]]
) -> None:
    planned, done = forked
    plan = planned["plan"]
    assert planned["completeWith"] == "clone_fork_complete"
    assert (plan["clone"], plan["forkAt"], plan["cloneDirNew"]) == ("one", 2, "forks/short")
    assert plan["head"] == stages.head_stage(project / "one", 2).artifacts["head"]
    fork = done["fork"]
    assert fork["tick"] == 2 and fork["head"] == plan["head"]
    assert fork["parent"] == plan["cloneId"] and fork["cloneDir"] == "forks/short"
    assert fork["expiresAt"] is not None
    assert stages.view_of(project / "forks" / "short").tick == 2
    _shows_no_absolute_path(project, planned)
    _shows_no_absolute_path(project, done)


def test_an_export_is_planned_then_written_as_a_run_under_the_root(project: Path) -> None:
    writer = _writer(project)
    planned = _run(writer.clone_export_prepare("one", "exports", through=3))
    assert not (project / "exports").exists(), "a prepare changes nothing"
    assert planned["plan"]["writes"] == "exports/runs/<run id>"
    done = _run(writer.clone_export_complete(planned["token"], "one", "exports", 3))
    export = done["export"]
    assert export["through"] == 3 and export["head"] == planned["plan"]["head"]
    assert export["runDir"] == f"exports/runs/{export['runId']}"
    assert (project / export["runDir"] / "plan.json").is_file()
    _shows_no_absolute_path(project, done)


def test_a_sweep_removes_only_what_its_plan_named(
    project: Path, forked: Tuple[Dict[str, Any], Dict[str, Any]]
) -> None:
    writer = _writer(project)
    keep = _run(writer.clone_fork_prepare("one", "forks/kept", at=1, ttl="P7D"))
    _run(writer.clone_fork_complete(keep["token"], "one", "forks/kept", 1, "P7D"))
    time.sleep(1.1)  # the short fork's ttl runs out
    planned = _run(writer.clone_collect_prepare(["forks"]))
    plan = planned["plan"]
    assert [entry["path"] for entry in plan["removed"]] == ["forks/short"]
    assert [entry["path"] for entry in plan["notExpired"]] == ["forks/kept"]
    assert (project / "forks" / "short").is_dir(), "a prepare changes nothing"
    done = _run(writer.clone_collect_complete(planned["token"], ["forks"]))
    assert done["dryRun"] is False
    assert [entry["path"] for entry in done["removed"]] == ["forks/short"]
    assert not (project / "forks" / "short").exists()
    assert (project / "forks" / "kept").is_dir()
    _shows_no_absolute_path(project, planned)
    _shows_no_absolute_path(project, done)
    with pytest.raises(ToolFailure, match="nothing to collect"):
        _run(writer.clone_collect_prepare(["forks"]))


# -- what a prepare refuses -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "arguments, said",
    [
        ({"at": 9}, "at is a whole number from 1 to the committed tick, 3"),
        ({"at": 0}, "at is a whole number from 1 to the committed tick, 3"),
        ({"at": "2"}, "at is a whole number"),
        ({"ttl": "P1M"}, "ttl is a fixed ISO 8601 duration"),
        ({"ttl": "PT0S"}, "ttl is a duration above zero"),
        ({"ttl": "P" + "9" * 5000 + "D"}, "ttl is a duration of at most 32 characters"),
        ({"clone_dir_new": "one/inner"}, "is the clone itself or inside it"),
        ({"clone_dir_new": "one"}, "is the clone itself or inside it"),
        ({"clone_dir_new": ".flux/runs/x"}, "inside a clone, a run or the demo world"),
        ({"clone_dir_new": "../elsewhere"}, "leaves the project root"),
        ({"clone_dir_new": "/etc/fork"}, "leaves the project root"),
    ],
)
def test_a_fork_prepare_refuses_what_the_fork_would_refuse_and_issues_no_token(
    project: Path, arguments: Dict[str, Any], said: str
) -> None:
    writer = _writer(project)
    given = {"clone_dir": "one", "clone_dir_new": "forks/new", **arguments}
    with pytest.raises(ToolFailure, match=said) as caught:
        _run(writer.clone_fork_prepare(**given))
    assert "/etc" not in str(caught.value) and str(project) not in str(caught.value)
    assert writer.tokens._entries == {}


@pytest.mark.parametrize(
    "arguments, said",
    [
        ({"through": 4}, "through is a whole number from 1 to the committed tick, 3"),
        ({"to": "one"}, "is the clone itself or inside it"),
        ({"to": "one/out"}, "is the clone itself or inside it"),
        ({"to": ".flux/runs"}, "inside a clone, a run or the demo world"),
        ({"to": ".."}, "leaves the project root"),
        ({"clone_dir": "nowhere"}, "FLX-"),
    ],
)
def test_an_export_prepare_refuses_what_the_export_would_refuse_and_issues_no_token(
    project: Path, arguments: Dict[str, Any], said: str
) -> None:
    writer = _writer(project)
    given = {"clone_dir": "one", "to": "exported", **arguments}
    with pytest.raises(ToolFailure, match=said):
        _run(writer.clone_export_prepare(**given))
    assert writer.tokens._entries == {}


@pytest.mark.parametrize(
    "paths",
    [[], "forks", [1], ["forks"] * (COLLECT_MAX_PATHS + 1), ["../elsewhere"], ["/etc"]],
)
def test_a_collect_prepare_refuses_paths_that_are_no_list_of_places_under_the_root(
    project: Path, paths: Any
) -> None:
    writer = _writer(project)
    with pytest.raises(ToolFailure, match="paths is a list|leaves the project root"):
        _run(writer.clone_collect_prepare(paths))
    assert writer.tokens._entries == {}


def test_a_collect_of_a_place_that_does_not_exist_is_refused_with_no_absolute_path(
    project: Path,
) -> None:
    with pytest.raises(ToolFailure) as caught:
        _run(_writer(project).clone_collect_prepare(["missing"]))
    assert str(project) not in str(caught.value)


# -- the token rules, with a fake engine ----------------------------------------------------------


class FakeEngine:
    """Stands in for the facade's fork, export and gc; the status is the real one."""

    def __init__(self) -> None:
        self.calls: List[Tuple[str, Dict[str, Any]]] = []
        self.removes: List[str] = []
        self.slow = False

    async def _maybe_slow(self) -> None:
        if self.slow:
            raise asyncio.TimeoutError

    async def clone_fork(self, clone_dir: Any, **arguments: Any) -> StageResult:
        await self._maybe_slow()
        self.calls.append(("fork", arguments))
        document = {
            "parent": "p",
            "cloneId": "c",
            "tick": arguments["at"],
            "head": "h",
            "expires": None,
            "expiresAt": None,
            "cloneDir": str(arguments["clone_dir_new"]),
        }
        return StageResult(stage="clone-fork", exit_code=0, _artifacts=document)

    async def clone_export(self, clone_dir: Any, **arguments: Any) -> StageResult:
        await self._maybe_slow()
        self.calls.append(("export", arguments))
        run_dir = Path(arguments["to"]) / "runs" / "0123456789abcdef"
        document = {"runId": "0123456789abcdef", "runDir": str(run_dir), "through": 1}
        return StageResult(stage="clone-export", exit_code=0, _artifacts=document)

    async def clone_gc(self, paths: Any, *, dry_run: bool, **_: Any) -> StageResult:
        await self._maybe_slow()
        self.calls.append(("gc", {"paths": list(paths), "dry_run": dry_run}))
        entries = [
            {"path": path, "cloneId": "c", "reason": None, "expires": "1"} for path in self.removes
        ]
        document = {"dryRun": dry_run, "removed": entries, "kept": [], "notExpired": []}
        return StageResult(stage="clone-gc", exit_code=0, _artifacts=document)


@pytest.fixture()
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeEngine:
    from flux_engine import engine

    fake_engine = FakeEngine()
    for name in ("clone_fork", "clone_export", "clone_gc"):
        monkeypatch.setattr(engine, name, getattr(fake_engine, name))
    return fake_engine


@pytest.fixture()
def box(project: Path) -> str:
    """A folder of its own under the root, holding a copy of the clone at tick 3, so a test may change it."""
    name = f"box-{uuid.uuid4().hex[:8]}"
    shutil.copytree(project / "one", project / name / "one")
    return name


def _put(project: Path, source: str, box: str) -> None:
    """Put a copy of the clone *source* where the box's clone is."""
    shutil.rmtree(project / box / "one")
    shutil.copytree(project / source, project / box / "one")


def _first_steps(tool: str, box: str) -> Tuple[Dict[str, Any], Tuple[Any, ...]]:
    """The prepare arguments of *tool* in *box* with no tick named, and the complete's in order."""
    if tool == "fork":
        return (
            {"clone_dir": f"{box}/one", "clone_dir_new": f"{box}/forks/x"},
            (f"{box}/one", f"{box}/forks/x", None, None),
        )
    return {"clone_dir": f"{box}/one", "to": f"{box}/exports"}, (
        f"{box}/one",
        f"{box}/exports",
        None,
    )


@pytest.mark.parametrize("tool", ["fork", "export"])
def test_a_complete_runs_at_the_tick_the_plan_named_after_the_clone_ran_on(
    project: Path, box: str, fake: FakeEngine, tool: str
) -> None:
    writer = _writer(project)
    _put(project, "early", box)
    prepared, completed = _first_steps(tool, box)
    planned = _run(writer.handler(f"clone_{tool}_prepare")(**prepared))
    assert planned["plan"]["forkAt" if tool == "fork" else "through"] == 2
    assert planned["plan"]["recordedRun"] == ".flux"
    _put(project, "one", box)  # the same clone, run on to tick 3
    assert stages.view_of(project / box / "one").tick == 3
    _run(writer.handler(f"clone_{tool}_complete")(planned["token"], *completed))
    verb, arguments = fake.calls[-1]
    assert verb == tool
    assert arguments["at" if tool == "fork" else "through"] == 2
    assert arguments["state_dir"] == project / ".flux"


@pytest.mark.parametrize("tool", ["fork", "export"])
def test_a_complete_is_refused_when_the_clones_history_is_not_the_one_the_plan_named(
    project: Path, box: str, fake: FakeEngine, tool: str
) -> None:
    writer = _writer(project)
    prepared, completed = _first_steps(tool, box)
    planned = _run(writer.handler(f"clone_{tool}_prepare")(**prepared))
    _put(project, "early", box)  # the same clone, as it stood before the planned tick
    assert stages.view_of(project / box / "one").clone_id == planned["plan"]["cloneId"]
    complete = writer.handler(f"clone_{tool}_complete")
    with pytest.raises(ToolFailure, match="^head changed since the plan was made"):
        _run(complete(planned["token"], *completed))
    assert fake.calls == []


@pytest.mark.parametrize("tool", ["fork", "export"])
def test_a_complete_is_refused_when_another_clone_stands_where_the_plan_was_made(
    project: Path, box: str, fake: FakeEngine, tmp_path: Path, tool: str
) -> None:
    writer = _writer(project)
    prepared, completed = _first_steps(tool, box)
    planned = _run(writer.handler(f"clone_{tool}_prepare")(**prepared))
    other = tmp_path / "other"
    assert stages.up_stage(None, ticks=1, clone_dir=other, state_dir=tmp_path / "s").success
    shutil.rmtree(project / box / "one")
    shutil.copytree(other, project / box / "one")
    complete = writer.handler(f"clone_{tool}_complete")
    with pytest.raises(ToolFailure, match="changed since the plan was made"):
        _run(complete(planned["token"], *completed))
    assert fake.calls == []
    with pytest.raises(ToolFailure, match="already used"):
        _run(complete(planned["token"], *completed))


@pytest.mark.parametrize(
    "tool, prepared, changed",
    [
        ("fork", ("one", "forks/x", 1, None), ("one", "forks/y", 1, None)),
        ("fork", ("one", "forks/x", 1, None), ("one", "forks/x", 1, "P7D")),
        ("export", ("one", "exports", 1), ("one", "exports", 2)),
        ("export", ("one", "exports", 1), ("one", "elsewhere", 1)),
    ],
)
def test_a_complete_with_another_argument_is_refused_and_spends_its_token(
    project: Path,
    box: str,
    fake: FakeEngine,
    tool: str,
    prepared: Tuple[Any, ...],
    changed: Tuple[Any, ...],
) -> None:
    writer = _writer(project)
    inside = [
        f"{box}/{part}" if isinstance(part, str) and index < 2 else part
        for index, part in enumerate(prepared)
    ]
    moved = [
        f"{box}/{part}" if isinstance(part, str) and index < 2 else part
        for index, part in enumerate(changed)
    ]
    planned = _run(writer.handler(f"clone_{tool}_prepare")(*inside))
    complete = writer.handler(f"clone_{tool}_complete")
    with pytest.raises(ToolFailure, match="other arguments"):
        _run(complete(planned["token"], *moved))
    with pytest.raises(ToolFailure, match="already used"):
        _run(complete(planned["token"], *inside))
    assert fake.calls == []


def test_a_complete_with_an_argument_of_the_wrong_type_still_spends_its_token(
    project: Path, box: str, fake: FakeEngine
) -> None:
    writer = _writer(project)
    planned = _run(writer.clone_fork_prepare(f"{box}/one", f"{box}/forks/x", at=1))
    with pytest.raises(ToolFailure, match="at is a whole number"):
        _run(
            writer.clone_fork_complete(planned["token"], f"{box}/one", f"{box}/forks/x", "1", None)
        )
    with pytest.raises(ToolFailure, match="already used"):
        _run(writer.clone_fork_complete(planned["token"], f"{box}/one", f"{box}/forks/x", 1, None))


def test_a_place_that_is_another_clone_or_inside_one_is_refused(
    project: Path, box: str, fake: FakeEngine
) -> None:
    shutil.copytree(project / box / "one", project / box / "two")
    writer = _writer(project)
    for call in (
        writer.clone_fork_prepare(f"{box}/one", f"{box}/two"),
        writer.clone_fork_prepare(f"{box}/one", f"{box}/two/inner"),
        writer.clone_export_prepare(f"{box}/one", f"{box}/two"),
        writer.clone_export_prepare(f"{box}/one", f"{box}/two/out"),
    ):
        with pytest.raises(ToolFailure, match="is a clone, or lies inside a clone"):
            _run(call)
    assert writer.tokens._entries == {}


def test_a_fork_into_a_directory_that_holds_anything_is_refused_at_the_plan(
    project: Path, box: str, fake: FakeEngine
) -> None:
    (project / box / "full").mkdir()
    (project / box / "full" / "note.txt").write_text("kept")
    writer = _writer(project)
    with pytest.raises(ToolFailure, match="not empty"):
        _run(writer.clone_fork_prepare(f"{box}/one", f"{box}/full"))
    (project / box / "empty").mkdir()
    planned = _run(writer.clone_fork_prepare(f"{box}/one", f"{box}/empty"))
    assert planned["plan"]["cloneDirNew"] == f"{box}/empty"


def test_a_recorded_run_inside_the_root_is_read_where_the_clone_names_it(
    project: Path, box: str, fake: FakeEngine
) -> None:
    alt = project / box / "alt"
    made = stages.up_stage(None, ticks=1, clone_dir=project / box / "near", state_dir=alt)
    assert made.success, made.stderr
    writer = _writer(project)
    planned = _run(writer.clone_export_prepare(f"{box}/near", f"{box}/exports"))
    assert planned["plan"]["recordedRun"] == f"{box}/alt"
    _run(writer.clone_export_complete(planned["token"], f"{box}/near", f"{box}/exports", None))
    assert fake.calls[-1][1]["state_dir"] == alt


def test_a_recorded_run_outside_the_root_is_refused_at_the_plan(
    project: Path, box: str, fake: FakeEngine, tmp_path: Path
) -> None:
    made = stages.up_stage(
        None, ticks=1, clone_dir=project / box / "far", state_dir=tmp_path / "elsewhere"
    )
    assert made.success, made.stderr
    writer = _writer(project)
    for call in (
        writer.clone_fork_prepare(f"{box}/far", f"{box}/forks/x"),
        writer.clone_export_prepare(f"{box}/far", f"{box}/exports"),
    ):
        with pytest.raises(ToolFailure, match="kept outside the project root") as caught:
            _run(call)
        assert str(tmp_path) not in str(caught.value)
    assert writer.tokens._entries == {}


@pytest.mark.parametrize("tool", ["fork", "export"])
def test_a_wait_that_ends_first_says_the_work_goes_on(
    project: Path, box: str, fake: FakeEngine, tool: str
) -> None:
    writer = _writer(project)
    prepared, completed = _first_steps(tool, box)
    planned = _run(writer.handler(f"clone_{tool}_prepare")(**prepared))
    fake.slow = True
    with pytest.raises(ToolFailure, match=f"no answer after 150 seconds: the {tool} goes on"):
        _run(writer.handler(f"clone_{tool}_complete")(planned["token"], *completed))


def test_a_sweep_is_refused_when_what_it_would_remove_changed_since_the_plan(
    project: Path, box: str, fake: FakeEngine
) -> None:
    (project / box / "forks").mkdir()
    writer = _writer(project)
    fake.removes = [str(project / box / "forks" / "a")]
    planned = _run(writer.clone_collect_prepare([f"{box}/forks"]))
    fake.removes.append(str(project / box / "forks" / "b"))
    with pytest.raises(ToolFailure, match="removes changed since the plan was made"):
        _run(writer.clone_collect_complete(planned["token"], [f"{box}/forks"]))
    assert [call for call in fake.calls if not call[1]["dry_run"]] == []


def test_a_sweep_removes_only_the_forks_its_plan_named_each_by_its_own_directory(
    project: Path, box: str, fake: FakeEngine
) -> None:
    (project / box / "forks").mkdir()
    writer = _writer(project)
    fake.removes = [str(project / box / "forks" / "a")]
    planned = _run(writer.clone_collect_prepare([f"{box}/forks/"]))
    done = _run(writer.clone_collect_complete(planned["token"], [f"./{box}/forks"]))
    assert [entry["path"] for entry in done["removed"]] == [f"{box}/forks/a"]
    assert [call[1]["dry_run"] for call in fake.calls] == [True, True, False]
    assert fake.calls[-1][1]["paths"] == [project / box / "forks" / "a"]


def test_a_sweep_token_is_used_once_and_only_with_the_paths_it_was_issued_for(
    project: Path, box: str, fake: FakeEngine
) -> None:
    (project / box / "forks").mkdir()
    (project / box / "more").mkdir()
    writer = _writer(project)
    fake.removes = [str(project / box / "forks" / "a")]
    planned = _run(writer.clone_collect_prepare([f"{box}/forks"]))
    with pytest.raises(ToolFailure, match="other arguments"):
        _run(writer.clone_collect_complete(planned["token"], [f"{box}/forks", f"{box}/more"]))
    with pytest.raises(ToolFailure, match="already used"):
        _run(writer.clone_collect_complete(planned["token"], [f"{box}/forks"]))
    again = _run(writer.clone_collect_prepare([f"{box}/forks"]))
    _run(writer.clone_collect_complete(again["token"], [f"{box}/forks"]))
    with pytest.raises(ToolFailure, match="already used"):
        _run(writer.clone_collect_complete(again["token"], [f"{box}/forks"]))
    assert [call[1]["dry_run"] for call in fake.calls].count(False) == 1


def test_a_sweep_finishes_a_leftover_of_a_cut_sweep_its_plan_named(project: Path, box: str) -> None:
    forks = project / box / "forks"
    forks.mkdir()
    leftover = forks / ".flux-gc-0123456789abcdef"
    shutil.copytree(project / box / "one", leftover)
    writer = _writer(project)
    planned = _run(writer.clone_collect_prepare([f"{box}/forks"]))
    assert [entry["path"] for entry in planned["plan"]["removed"]] == [
        f"{box}/forks/.flux-gc-0123456789abcdef"
    ]
    done = _run(writer.clone_collect_complete(planned["token"], [f"{box}/forks"]))
    assert [entry["path"] for entry in done["removed"]] == [
        f"{box}/forks/.flux-gc-0123456789abcdef"
    ]
    assert not leftover.exists()


def test_a_sweep_whose_wait_ends_first_says_the_sweep_goes_on(
    project: Path, box: str, fake: FakeEngine
) -> None:
    (project / box / "forks").mkdir()
    writer = _writer(project)
    fake.removes = [str(project / box / "forks" / "a")]
    planned = _run(writer.clone_collect_prepare([f"{box}/forks"]))
    fake.slow = True
    with pytest.raises(ToolFailure, match="the sweep goes on in the server"):
        _run(writer.clone_collect_complete(planned["token"], [f"{box}/forks"]))


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symbolic links")
def test_a_new_clone_directory_through_a_link_is_refused(
    project: Path, box: str, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (project / box / "out").symlink_to(outside)
    with pytest.raises(ToolFailure, match="crosses a link"):
        _run(_writer(project).clone_fork_prepare(f"{box}/one", f"{box}/out/fork"))
    with pytest.raises(ToolFailure, match="crosses a link"):
        _run(_writer(project).clone_export_prepare(f"{box}/one", f"{box}/out"))
