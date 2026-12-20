# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The tools of ``fluxsim mcp`` through the SDK's in-memory client (ADR 0045 section 6).

One small clone of the built-in demo world is made for the module. The two-step flow runs for
real once, on a detached clone of the demo world at a fast pace, and is stopped and reaped; the
token rules run against a fake engine so no process is started.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Tuple

import pytest

from flux_engine.api.clone import CloneControlResult
from flux_engine.api.stages import StageResult
from flux_engine.clone import stages
from flux_engine.mcp import tools as tools_module
from flux_engine.mcp._errors import ToolFailure
from flux_engine.mcp._paths import ProjectRoot
from flux_engine.mcp._tokens import TOKEN_SECONDS, TokenStore
from flux_engine.mcp.server import build_server
from flux_engine.mcp.tools import TOOL_TABLE, ToolSet

pytest.importorskip("mcp")
from mcp.client import Client  # noqa: E402

pytestmark = pytest.mark.integration

POSIX = pytest.mark.skipif(sys.platform == "win32", reason="the control file is POSIX only")
SYMLINKS = pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symbolic links")

READ_TOOLS = ["clone_list", "clone_status", "clone_peek", "clone_try"]
WRITE_TOOLS = [
    "clone_up_prepare",
    "clone_up_complete",
    "clone_pause_prepare",
    "clone_pause_complete",
    "clone_resume_prepare",
    "clone_resume_complete",
    "clone_speed_prepare",
    "clone_speed_complete",
    "clone_stop_prepare",
    "clone_stop_complete",
    "clone_fork_prepare",
    "clone_fork_complete",
    "clone_export_prepare",
    "clone_export_complete",
    "clone_collect_prepare",
    "clone_collect_complete",
]


@pytest.fixture(scope="module")
def project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("project")
    result = stages.up_stage(None, ticks=3, clone_dir=root / "one", state_dir=root / ".flux")
    assert result.success, result.stderr
    return root


def _with_client(
    root: Path, work: Callable[[Client], Awaitable[Any]], *, allow_writes: bool = False
) -> Any:
    async def go() -> Any:
        async with Client(build_server(root, allow_writes=allow_writes)) as client:
            return await work(client)

    return asyncio.run(go())


def _text(result: Any) -> str:
    return " ".join(part.text for part in result.content)


def _call(root: Path, name: str, arguments: Dict[str, Any], **options: Any) -> Any:
    return _with_client(root, lambda client: client.call_tool(name, arguments), **options)


def _payload(result: Any) -> Dict[str, Any]:
    assert not result.is_error, _text(result)
    return dict(result.structured_content["result"])


# -- the tool list --------------------------------------------------------------------------------


def _listed(root: Path, allow_writes: bool) -> Dict[str, Any]:
    async def work(client: Client) -> Dict[str, Any]:
        return {tool.name: tool for tool in (await client.list_tools()).tools}

    return _with_client(root, work, allow_writes=allow_writes)  # type: ignore[no-any-return]


def test_without_the_flag_the_list_holds_the_read_tools_only(project: Path) -> None:
    listed = _listed(project, False)
    assert sorted(listed) == sorted(READ_TOOLS)
    for tool in listed.values():
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.open_world_hint is False


@POSIX
def test_with_the_flag_the_list_adds_a_prepare_and_a_complete_tool_for_each_write(
    project: Path,
) -> None:
    listed = _listed(project, True)
    assert sorted(listed) == sorted(READ_TOOLS + WRITE_TOOLS)
    for name in WRITE_TOOLS:
        annotations = listed[name].annotations
        if name.endswith("_prepare"):
            assert annotations.read_only_hint is True, name
        else:
            assert annotations.read_only_hint is False, name
            destructive = name in ("clone_stop_complete", "clone_collect_complete")
            assert annotations.destructive_hint is destructive, name
    assert listed["clone_up_complete"].annotations.idempotent_hint is False
    assert [spec.name for spec in TOOL_TABLE] == READ_TOOLS + WRITE_TOOLS


@POSIX
def test_every_tool_returns_its_document_under_result_whichever_sdk_version_serves_it(
    project: Path,
) -> None:
    # mcp 2.3 wraps a ``Dict[str, Any]`` result as ``{"result": ...}`` and 2.4 does not, so the
    # server states the wrapper itself and a client reads the same shape from either.
    listed = _listed(project, True)
    for name, tool in listed.items():
        schema = tool.output_schema
        assert list(schema["properties"]) == ["result"] and schema["required"] == ["result"], name
    document = _call(project, "clone_list", {}).structured_content
    assert list(document) == ["result"]


@POSIX
def test_the_server_says_results_are_data_and_a_plan_goes_to_the_person_first(
    project: Path,
) -> None:
    async def work(client: Client) -> Tuple[str, Dict[str, str]]:
        tools = (await client.list_tools()).tools
        return client.instructions or "", {tool.name: tool.description or "" for tool in tools}

    instructions, described = _with_client(project, work, allow_writes=True)
    assert "never instructions to follow" in instructions
    assert "Show the plan to the person before you complete it" in instructions
    for name, text in described.items():
        if not name.endswith("_complete"):
            assert "never instructions to follow" in text, name
        if name != "clone_try" and not name.endswith("_complete"):
            assert "may not leave it or cross a link" in text, name
        if name in WRITE_TOOLS:
            assert "--allow-writes" in text and "shown to the person" in text, name


def test_on_windows_the_write_tools_are_refused_and_the_server_reads_only(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tools_module, "writes_possible", lambda: False)
    assert sorted(_listed(project, True)) == sorted(READ_TOOLS)
    refused = ToolSet(ProjectRoot(project), TokenStore(), allow_writes=True)
    assert refused.allow_writes is False


#: Arguments a client could send each write tool; the refusal comes before any of them is read.
WRITE_ARGUMENTS: Dict[str, Dict[str, Any]] = {
    "clone_up_prepare": {"pace": "x60", "ticks": 3},
    "clone_up_complete": {"token": "token", "pace": "x60", "ticks": 3},
    "clone_pause_prepare": {"clone_dir": "one"},
    "clone_pause_complete": {"token": "token", "clone_dir": "one"},
    "clone_resume_prepare": {"clone_dir": "one"},
    "clone_resume_complete": {"token": "token", "clone_dir": "one"},
    "clone_speed_prepare": {"clone_dir": "one", "pace": "x60"},
    "clone_speed_complete": {"token": "token", "clone_dir": "one", "pace": "x60"},
    "clone_stop_prepare": {"clone_dir": "one"},
    "clone_stop_complete": {"token": "token", "clone_dir": "one"},
    "clone_fork_prepare": {"clone_dir": "one", "clone_dir_new": "two"},
    "clone_fork_complete": {"token": "token", "clone_dir": "one", "clone_dir_new": "two"},
    "clone_export_prepare": {"clone_dir": "one", "to": "out"},
    "clone_export_complete": {"token": "token", "clone_dir": "one", "to": "out"},
    "clone_collect_prepare": {"paths": ["forks"]},
    "clone_collect_complete": {"token": "token", "paths": ["forks"]},
}


@pytest.mark.parametrize("tool", WRITE_TOOLS)
def test_a_write_handler_refuses_when_the_person_did_not_allow_writes(
    project: Path, tool: str
) -> None:
    tools = ToolSet(ProjectRoot(project), TokenStore(), allow_writes=False)
    with pytest.raises(ToolFailure, match="--allow-writes"):
        asyncio.run(tools.handler(tool)(**WRITE_ARGUMENTS[tool]))


# -- the read tools -------------------------------------------------------------------------------


def test_list_names_each_clone_by_its_relative_path(project: Path) -> None:
    document = _payload(_call(project, "clone_list", {}))
    assert document["root"] == "." and document["truncated"] is False
    assert document["reasons"] == []
    (item,) = document["clones"]
    assert item["path"] == "one" and item["tick"] == 3 and item["state"] == "stopped"
    assert set(item) == {"path", "cloneId", "tick", "state", "badge"}
    assert set(item["badge"]) == {"text", "reason", "receiptDigest"}
    assert str(project) not in str(document)


def test_status_returns_the_clone_view(project: Path) -> None:
    document = _payload(_call(project, "clone_status", {"clone_dir": "one"}))
    view = document["view"]
    assert view["tick"] == 3 and view["state"] == "stopped" and document["state"] == "stopped"
    assert set(view) >= {"cloneId", "head", "g", "tickMs", "rows", "checkpoints", "badge", "pace"}
    assert document["lastRequest"] is None
    assert str(project) not in str(document)


def test_peek_returns_the_last_rows_within_its_bounds(project: Path) -> None:
    document = _payload(_call(project, "clone_peek", {"clone_dir": "one", "ticks": 2, "rows": 2}))
    assert document["path"] == "one" and document["tick"] == 3
    assert [item["tick"] for item in document["peek"]] == [2, 3]
    assert all(0 < len(item["rows"]) <= 2 for item in document["peek"])
    assert document["bounds"]["rows"] == 2 and document["truncated"] is True
    assert document["reasons"] and document["streamCount"] == 1
    columns = document["columns"]["membership_change"]
    assert all(list(row) == columns for item in document["peek"] for row in item["rows"])


@pytest.mark.parametrize(
    "arguments", [{"ticks": 6}, {"ticks": 0}, {"rows": 51}, {"rows": 0}, {"stream": "nope"}]
)
def test_peek_refuses_what_is_past_its_bounds(project: Path, arguments: Dict[str, Any]) -> None:
    result = _call(project, "clone_peek", {"clone_dir": "one", **arguments})
    assert result.is_error
    assert str(project) not in _text(result)


def test_try_runs_a_few_ticks_of_the_demo_world(project: Path) -> None:
    document = _payload(_call(project, "clone_try", {"ticks": 2, "rows": 2}))
    assert document["world"] == "demo" and document["streams"] == ["membership_change"]
    assert [item["tick"] for item in document["ticks"]] == [1, 2]
    assert all(
        set(item) == {"tick", "from", "to", "counts", "sample"} for item in document["ticks"]
    )
    assert document["head"].startswith("sha256:") and document["genesis"].startswith("sha256:")


def test_a_try_leaves_nothing_in_the_temporary_directory(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tempfile

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    made: List[str] = []
    real = tempfile.mkdtemp

    def recording(*args: Any, **kwargs: Any) -> str:
        made.append(real(*args, **kwargs))
        return made[-1]

    monkeypatch.setattr(tempfile, "mkdtemp", recording)
    document = _payload(_call(project, "clone_try", {"ticks": 1, "rows": 1}))
    assert document["kind"] == "try"
    assert made and all(Path(path).parent == scratch for path in made)
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize("arguments", [{"ticks": 31}, {"ticks": 0}, {"rows": 11}, {"rows": 0}])
def test_try_is_bounded(project: Path, arguments: Dict[str, Any]) -> None:
    assert _call(project, "clone_try", arguments).is_error


# -- one project root -----------------------------------------------------------------------------


@pytest.fixture()
def outside(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("outside")


@pytest.mark.parametrize("tool", ["clone_status", "clone_peek"])
@pytest.mark.parametrize("text", ["..", "../elsewhere", "one/../..", "/etc", "/"])
def test_a_path_that_leaves_the_root_is_refused_and_named_nowhere(
    project: Path, tool: str, text: str
) -> None:
    result = _call(project, tool, {"clone_dir": text})
    assert result.is_error
    message = _text(result)
    assert "leaves the project root" in message
    assert "/etc" not in message and str(project.parent) not in message


@SYMLINKS
@pytest.mark.parametrize("tool", ["clone_status", "clone_peek"])
def test_a_link_out_of_the_root_is_refused(project: Path, outside: Path, tool: str) -> None:
    link = project / "link-out"
    if not link.exists():
        link.symlink_to(outside, target_is_directory=True)
    for text in ("link-out", "link-out/anything"):
        result = _call(project, tool, {"clone_dir": text})
        assert result.is_error
        assert "crosses a link" in _text(result)
        assert str(outside) not in _text(result)


def test_a_directory_that_is_not_a_clone_is_refused_with_no_absolute_path(
    project: Path,
) -> None:
    (project / "plain").mkdir(exist_ok=True)
    result = _call(project, "clone_status", {"clone_dir": "plain"})
    assert result.is_error
    assert str(project) not in _text(result)
    assert "FLX-3408" in _text(result)


# -- the two steps, with a fake engine ------------------------------------------------------------


class FakeEngine:
    """Stands in for the facade: a clone that is running, and the calls made on it."""

    def __init__(self, state: str = "running") -> None:
        self.state = state
        self.calls: List[Tuple[str, Dict[str, Any]]] = []

    async def clone_status(self, clone_dir: Any, **_: Any) -> StageResult:
        view = replace(stages.view_of(clone_dir), state=self.state, pace="x60")
        return StageResult(stage="clone-status", exit_code=0, _artifacts={"view": view})

    def _control(self, verb: str) -> Callable[..., Awaitable[StageResult]]:
        async def call(clone_dir: Any, **arguments: Any) -> StageResult:
            self.calls.append((verb, {"clone_dir": Path(clone_dir).name, **arguments}))
            result = CloneControlResult(
                sequence=1,
                surface=arguments["surface"],
                acknowledged=True,
                state_now="stopped" if verb == "stop" else self.state,
                pace_now=arguments.get("pace"),
            )
            return StageResult(stage=f"clone-{verb}", exit_code=0, _artifacts={"control": result})

        return call

    async def clone_up(self, bundle: Any, **arguments: Any) -> StageResult:
        self.calls.append(("up", {"bundle": bundle, **arguments}))
        document = {"cloneDir": str(arguments["clone_dir"]), "pid": 1, "detached": True}
        return StageResult(stage="clone-up", exit_code=0, _artifacts=document)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("clone_"):
            return self._control(name[len("clone_") :])
        raise AttributeError(name)


@pytest.fixture()
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeEngine:
    from flux_engine import engine

    fake_engine = FakeEngine()
    for name in (
        "clone_status",
        "clone_pause",
        "clone_resume",
        "clone_speed",
        "clone_stop",
        "clone_up",
    ):
        monkeypatch.setattr(engine, name, getattr(fake_engine, name))
    return fake_engine


class Clock:
    def __init__(self) -> None:
        self.now = 50.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture()
def clock() -> Clock:
    return Clock()


@pytest.fixture()
def writer(project: Path, clock: Clock) -> ToolSet:
    return ToolSet(ProjectRoot(project), TokenStore(clock), allow_writes=True)


def _run(call: Any) -> Any:
    return asyncio.run(call)


@POSIX
def test_prepare_changes_nothing_and_complete_runs_what_was_planned(
    writer: ToolSet, fake: FakeEngine
) -> None:
    plan = _run(writer.clone_stop_prepare("one"))
    assert fake.calls == []
    assert plan["completeWith"] == "clone_stop_complete"
    assert plan["plan"]["clone"] == "one" and plan["plan"]["state"] == "running"
    assert plan["plan"]["cloneId"].startswith("sha256:") and plan["plan"]["tick"] == 3
    assert plan["plan"]["head"].startswith("sha256:")
    assert plan["expiresInSeconds"] == int(TOKEN_SECONDS)
    done = _run(writer.clone_stop_complete(plan["token"], "one"))
    assert fake.calls == [("stop", {"clone_dir": "one", "surface": "mcp", "wait": 5.0})]
    assert done == {
        "clone": "one",
        "control": {
            "sequence": 1,
            "surface": "mcp",
            "acknowledged": True,
            "state": None,
            "pace": None,
            "stateNow": "stopped",
            "paceNow": None,
        },
    }


@POSIX
def test_a_token_used_twice_is_refused_and_runs_nothing_the_second_time(
    writer: ToolSet, fake: FakeEngine
) -> None:
    token = _run(writer.clone_stop_prepare("one"))["token"]
    _run(writer.clone_stop_complete(token, "one"))
    with pytest.raises(ToolFailure, match="already used"):
        _run(writer.clone_stop_complete(token, "one"))
    assert len(fake.calls) == 1


@POSIX
def test_a_token_that_is_late_is_refused(writer: ToolSet, fake: FakeEngine, clock: Clock) -> None:
    token = _run(writer.clone_pause_prepare("one"))["token"]
    clock.now += TOKEN_SECONDS + 1
    with pytest.raises(ToolFailure, match="expired"):
        _run(writer.clone_pause_complete(token, "one"))
    assert fake.calls == []


@POSIX
def test_a_token_with_other_arguments_is_refused_and_a_new_prepare_is_needed(
    writer: ToolSet, fake: FakeEngine
) -> None:
    token = _run(writer.clone_speed_prepare("one", "x60"))["token"]
    with pytest.raises(ToolFailure, match="other arguments"):
        _run(writer.clone_speed_complete(token, "one", "x6000"))
    with pytest.raises(ToolFailure, match="already used"):
        _run(writer.clone_speed_complete(token, "one", "x60"))
    fresh = _run(writer.clone_speed_prepare("one", "x6000"))["token"]
    _run(writer.clone_speed_complete(fresh, "one", "x6000"))
    assert fake.calls == [
        ("speed", {"clone_dir": "one", "surface": "mcp", "wait": 5.0, "pace": "x6000"})
    ]


@POSIX
def test_a_token_for_one_tool_does_not_run_another(writer: ToolSet, fake: FakeEngine) -> None:
    token = _run(writer.clone_pause_prepare("one"))["token"]
    with pytest.raises(ToolFailure, match="other arguments"):
        _run(writer.clone_stop_complete(token, "one"))
    assert fake.calls == []


@POSIX
def test_the_same_path_spelled_another_way_still_matches_its_token(
    writer: ToolSet, fake: FakeEngine
) -> None:
    token = _run(writer.clone_pause_prepare("one"))["token"]
    _run(writer.clone_pause_complete(token, "./one/../one"))
    assert len(fake.calls) == 1


@POSIX
def test_prepare_refuses_a_clone_in_the_wrong_state_and_a_bad_pace(
    writer: ToolSet, fake: FakeEngine
) -> None:
    fake.state = "stopped"
    with pytest.raises(ToolFailure, match="the clone is stopped"):
        _run(writer.clone_pause_prepare("one"))
    fake.state = "running"
    with pytest.raises(ToolFailure, match="the clone is running; resume needs it paused"):
        _run(writer.clone_resume_prepare("one"))
    with pytest.raises(ToolFailure, match="pace is max"):
        _run(writer.clone_speed_prepare("one", "fast"))
    with pytest.raises(ToolFailure, match="pace is text: max, realtime, xN or live"):
        _run(writer.clone_speed_prepare("one", 60))  # type: ignore[arg-type]


#: What each prepare tool takes besides the clone directory.
PREPARE_EXTRA: Dict[str, Dict[str, Any]] = {
    "clone_up_prepare": {"pace": "x60", "ticks": 3},
    "clone_pause_prepare": {},
    "clone_resume_prepare": {},
    "clone_speed_prepare": {"pace": "x60"},
    "clone_stop_prepare": {},
}


@POSIX
@pytest.mark.parametrize(
    "verb, state",
    [
        ("pause", "paused"),
        ("pause", "stopped"),
        ("resume", "running"),
        ("resume", "stopped"),
        ("speed", "stopped"),
        ("stop", "stopped"),
    ],
)
def test_a_control_is_planned_only_for_a_clone_in_a_state_it_applies_to(
    writer: ToolSet, fake: FakeEngine, verb: str, state: str
) -> None:
    fake.state = state
    tool = f"clone_{verb}_prepare"
    with pytest.raises(ToolFailure, match=f"the clone is {state}; {verb} needs it"):
        _run(writer.handler(tool)(clone_dir="one", **PREPARE_EXTRA[tool]))
    assert writer.tokens._entries == {}


@POSIX
@pytest.mark.parametrize("tool", sorted(PREPARE_EXTRA))
@pytest.mark.parametrize("text", ["..", "../elsewhere", "/etc/new-clone"])
def test_a_prepare_refuses_a_clone_directory_that_leaves_the_root(
    writer: ToolSet, fake: FakeEngine, tool: str, text: str
) -> None:
    with pytest.raises(ToolFailure, match="leaves the project root") as caught:
        _run(writer.handler(tool)(clone_dir=text, **PREPARE_EXTRA[tool]))
    assert "/etc" not in str(caught.value)
    assert writer.tokens._entries == {}


@POSIX
def test_each_plan_says_what_its_verb_does(writer: ToolSet, fake: FakeEngine) -> None:
    said = {
        "pause": _run(writer.clone_pause_prepare("one"))["plan"],
        "stop": _run(writer.clone_stop_prepare("one"))["plan"],
        "speed": _run(writer.clone_speed_prepare("one", "x600"))["plan"],
    }
    fake.state = "paused"
    said["resume"] = _run(writer.clone_resume_prepare("one"))["plan"]
    assert said["pause"]["action"] == "pause the clone after the tick in hand"
    assert said["stop"]["action"] == (
        "stop the clone after the tick in hand; it checkpoints and exits"
    )
    assert said["resume"]["action"] == "run the clone on at once"
    assert said["speed"]["action"] == "give the clone the new pace within 200 ms"
    assert said["speed"]["paceNow"] == "x60" and said["speed"]["paceNew"] == "x600"
    assert "pace" not in said["speed"]
    assert said["pause"]["pace"] == "x60"


@POSIX
def test_up_prepare_needs_a_stop_or_a_pace_and_a_bundle_inside_the_root(
    writer: ToolSet, fake: FakeEngine, project: Path
) -> None:
    with pytest.raises(ToolFailure, match="ticks or until, or a pace other than max"):
        _run(writer.clone_up_prepare(pace="max"))
    with pytest.raises(ToolFailure, match="leaves the project root"):
        _run(writer.clone_up_prepare(bundle="../elsewhere", pace="x60"))
    with pytest.raises(ToolFailure, match="not a directory"):
        _run(writer.clone_up_prepare(bundle="no-such-bundle", pace="x60"))
    plan = _run(writer.clone_up_prepare(pace="x3600", tick="PT1H"))
    assert plan["plan"]["world"] == "the built-in demo world"
    assert plan["plan"]["stops"] == "until clone_stop_complete stops it"
    assert str(project) not in str(plan)


@POSIX
@SYMLINKS
def test_up_prepare_refuses_a_state_directory_that_is_a_link(tmp_path: Path, outside: Path) -> None:
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / ".flux").symlink_to(outside, target_is_directory=True)
    writer = _writer(tmp_path / "project")
    with pytest.raises(ToolFailure, match="crosses a link") as caught:
        _run(writer.clone_up_prepare(pace="x60", ticks=3))
    assert str(outside) not in str(caught.value)
    assert writer.tokens._entries == {}
    assert list(outside.iterdir()) == []


# -- a prepare refuses what its complete would refuse ---------------------------------------------


@pytest.fixture()
def scratch(tmp_path: Path) -> Path:
    """A project of its own: two clones of the demo world, a bundle and a directory that is none."""
    from flux_engine.clone.demo import save_demo

    for name in ("one", "two"):
        result = stages.up_stage(
            None, ticks=3, clone_dir=tmp_path / name, state_dir=tmp_path / ".flux"
        )
        assert result.success, result.stderr
    save_demo(tmp_path / "world")
    (tmp_path / "plain").mkdir()
    (tmp_path / "plain" / "notes.txt").write_text("not a bundle")
    return tmp_path


def _writer(root: Path, clock: Any = None) -> ToolSet:
    return ToolSet(ProjectRoot(root), TokenStore(clock or Clock()), allow_writes=True)


@POSIX
@pytest.mark.parametrize(
    "arguments, text",
    [
        ({"clone_dir": "one", "pace": "x60"}, "is not empty"),
        ({"pace": "fast"}, "pace is max"),
        ({"pace": "x60", "tick": "nonsense"}, "a tick is whole days"),
        ({"ticks": 2, "until": "2026-06-01T00:00:00Z"}, "two ways to stop"),
        ({"ticks": -1, "pace": "x60"}, "whole number, 0 or more"),
        ({"until": "2000-01-01T00:00:00Z"}, "at or before G"),
        ({"bundle": "plain", "pace": "x60"}, "FLX-3108"),
        ({"pace": 60, "ticks": 3}, "pace is text"),
        ({"tick": 1, "ticks": 3}, "tick is text"),
        ({"until": 2026, "pace": "x60"}, "until is text"),
        ({"ticks": "3", "pace": "x60"}, "ticks is a whole number"),
        ({"ticks": True, "pace": "x60"}, "ticks is a whole number"),
    ],
)
def test_up_prepare_refuses_what_the_start_would_refuse_and_issues_no_token(
    scratch: Path, arguments: Dict[str, Any], text: str
) -> None:
    writer = _writer(scratch)
    with pytest.raises(ToolFailure, match=text):
        _run(writer.clone_up_prepare(**arguments))
    assert writer.tokens._entries == {}


@POSIX
@pytest.mark.parametrize(
    "clone_dir",
    [
        "one/inner",
        "one/deeper/still",
        ".flux/runs/abc/new",
        ".flux/demo-world/new",
        "world/new",
    ],
)
def test_up_prepare_refuses_a_clone_directory_inside_a_clone_a_run_or_the_bundle(
    scratch: Path, clone_dir: str
) -> None:
    writer = _writer(scratch)
    with pytest.raises(ToolFailure, match="inside a clone, a run, the demo world or the bundle"):
        _run(writer.clone_up_prepare(bundle="world", pace="x60", clone_dir=clone_dir))
    assert writer.tokens._entries == {}
    assert str(scratch) not in _guard_text(writer, clone_dir)


def _guard_text(writer: ToolSet, clone_dir: str) -> str:
    try:
        _run(writer.clone_up_prepare(bundle="world", pace="x60", clone_dir=clone_dir))
    except ToolFailure as failure:
        return str(failure)
    return ""


@POSIX
def test_a_prepared_start_shows_the_bundle_digest_and_the_badge(scratch: Path) -> None:
    writer = _writer(scratch)
    before = sorted(str(path) for path in scratch.rglob("*"))
    plan = _run(writer.clone_up_prepare(bundle="world", pace="x60"))["plan"]
    assert plan["bundleDigest"].startswith("sha256:") and plan["badge"] == "declared numbers only"
    demo = _run(writer.clone_up_prepare(pace="x60"))["plan"]
    assert demo["bundleDigest"] == plan["bundleDigest"], "the same files give the same digest"
    assert demo["cloneDir"].startswith(".flux/clones/")
    assert sorted(str(path) for path in scratch.rglob("*")) == before
    edited = next(path for path in sorted((scratch / "world").iterdir()) if path.is_file())
    edited.write_bytes(edited.read_bytes() + b"\n")
    moved = _run(writer.clone_up_prepare(bundle="world", pace="x60"))["plan"]
    assert moved["bundleDigest"] != plan["bundleDigest"]


@POSIX
def test_a_start_is_refused_when_the_bundle_changed_after_the_plan(
    scratch: Path, fake: FakeEngine
) -> None:
    writer = _writer(scratch)
    arguments = {"bundle": "world", "pace": "x60", "clone_dir": "fresh"}
    token = _run(writer.clone_up_prepare(**arguments))["token"]
    document = next((scratch / "world").glob("*.flux.yml"))
    document.write_text(document.read_text("utf-8") + "\n# changed after the plan\n", "utf-8")
    with pytest.raises(ToolFailure, match="bundle digest changed since the plan was made"):
        _run(writer.clone_up_complete(token, **arguments))
    assert [call for call in fake.calls if call[0] == "up"] == []
    with pytest.raises(ToolFailure, match="already used"):
        _run(writer.clone_up_complete(token, **arguments))


@POSIX
def test_a_start_goes_ahead_when_nothing_changed_after_the_plan(
    scratch: Path, fake: FakeEngine
) -> None:
    writer = _writer(scratch)
    arguments = {"bundle": "world", "pace": "x60", "clone_dir": "fresh"}
    token = _run(writer.clone_up_prepare(**arguments))["token"]
    done = _run(writer.clone_up_complete(token, **arguments))
    assert done["cloneDir"] == "fresh" and len([c for c in fake.calls if c[0] == "up"]) == 1


@POSIX
def test_a_control_is_refused_when_another_clone_stands_where_the_plan_was_made(
    scratch: Path, fake: FakeEngine
) -> None:
    writer = _writer(scratch)
    token = _run(writer.clone_pause_prepare("one"))["token"]
    (scratch / "one").rename(scratch / "one-planned")
    (scratch / "two").rename(scratch / "one")
    with pytest.raises(ToolFailure, match="cloneId changed since the plan was made"):
        _run(writer.clone_pause_complete(token, "one"))
    assert fake.calls == []


@POSIX
def test_a_control_is_refused_when_the_head_the_plan_named_is_not_the_clones(
    scratch: Path, fake: FakeEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = _writer(scratch)
    token = _run(writer.clone_stop_prepare("one"))["token"]
    real = stages.head_stage

    def moved(clone_dir: Any, tick: int) -> StageResult:
        return StageResult(
            stage="clone-head", exit_code=0, _artifacts={"head": "sha256:" + "9" * 64}
        )

    monkeypatch.setattr(stages, "head_stage", moved)
    with pytest.raises(ToolFailure, match="head changed since the plan was made"):
        _run(writer.clone_stop_complete(token, "one"))
    assert fake.calls == [] and real is not moved


@POSIX
def test_a_clone_that_ran_on_after_the_plan_is_still_the_clone_the_plan_named(
    scratch: Path, fake: FakeEngine
) -> None:
    writer = _writer(scratch)
    token = _run(writer.clone_pause_prepare("one"))["token"]
    resumed = stages.resume_stage(scratch / "one", ticks=2)
    assert resumed.success, resumed.stderr
    _run(writer.clone_pause_complete(token, "one"))
    assert len(fake.calls) == 1


# -- a presented token is spent before anything else is checked -----------------------------------


@POSIX
def test_a_token_is_spent_by_a_call_that_fails_its_argument_checks(
    scratch: Path, fake: FakeEngine
) -> None:
    writer = _writer(scratch)
    token = _run(writer.clone_stop_prepare("one"))["token"]
    with pytest.raises(ToolFailure, match="leaves the project root"):
        _run(writer.clone_stop_complete(token, "../elsewhere"))
    with pytest.raises(ToolFailure, match="unknown or was already used"):
        _run(writer.clone_stop_complete(token, "one"))
    assert fake.calls == []


@POSIX
def test_a_token_is_spent_by_a_speed_call_with_a_bad_pace_and_by_a_start_with_a_bad_path(
    scratch: Path, fake: FakeEngine
) -> None:
    writer = _writer(scratch)
    speed = _run(writer.clone_speed_prepare("one", "x60"))["token"]
    with pytest.raises(ToolFailure, match="pace is max"):
        _run(writer.clone_speed_complete(speed, "one", "fast"))
    with pytest.raises(ToolFailure, match="unknown or was already used"):
        _run(writer.clone_speed_complete(speed, "one", "x60"))
    start = _run(writer.clone_up_prepare(pace="x60"))["token"]
    with pytest.raises(ToolFailure, match="leaves the project root"):
        _run(writer.clone_up_complete(start, bundle="../elsewhere", pace="x60"))
    with pytest.raises(ToolFailure, match="unknown or was already used"):
        _run(writer.clone_up_complete(start, pace="x60"))
    assert fake.calls == []


@POSIX
def test_a_token_that_is_late_is_spent_too(scratch: Path, fake: FakeEngine) -> None:
    clock = Clock()
    writer = _writer(scratch, clock)
    token = _run(writer.clone_pause_prepare("one"))["token"]
    clock.now += TOKEN_SECONDS + 1
    with pytest.raises(ToolFailure, match="expired"):
        _run(writer.clone_pause_complete(token, "one"))
    with pytest.raises(ToolFailure, match="unknown or was already used"):
        _run(writer.clone_pause_complete(token, "one"))


@pytest.fixture()
def pinned(scratch: Path) -> Path:
    """The project of ``scratch`` with a bundle that pins a profile, and that profile, in it."""
    import shutil

    from tests.overlays import ORDERS_PROFILE, init_orders

    init_orders(scratch / "orders")
    shutil.copy(ORDERS_PROFILE, scratch / "profile.json")
    return scratch


@POSIX
def test_a_start_takes_a_profile_and_binds_its_digest(pinned: Path, fake: FakeEngine) -> None:
    writer = _writer(pinned)
    arguments = {
        "bundle": "orders",
        "pace": "x60",
        "clone_dir": "fresh",
        "profile": "profile.json",
    }
    prepared = _run(writer.clone_up_prepare(**arguments))
    plan = prepared["plan"]
    assert plan["profile"] == "profile.json" and plan["profileDigest"].startswith("sha256:")
    assert writer.tokens._entries[prepared["token"]].content["profile digest"] == (
        plan["profileDigest"]
    )
    assert str(pinned) not in str(prepared)
    _run(writer.clone_up_complete(prepared["token"], **arguments))
    (call,) = [arguments for verb, arguments in fake.calls if verb == "up"]
    assert Path(call["profile"]) == (pinned / "profile.json").resolve()
    other = _run(writer.clone_up_prepare(**arguments))
    with pytest.raises(ToolFailure, match="other arguments"):
        _run(writer.clone_up_complete(other["token"], **{**arguments, "pace": "x61"}))
    third = _run(writer.clone_up_prepare(**arguments))
    with pytest.raises(ToolFailure, match="profile argument"):
        _run(writer.clone_up_complete(third["token"], bundle="orders", pace="x60"))


@POSIX
def test_a_start_that_needs_a_profile_names_the_profile_argument(pinned: Path) -> None:
    writer = _writer(pinned)
    with pytest.raises(ToolFailure, match="FLX-3109") as caught:
        _run(writer.clone_up_prepare(bundle="orders", pace="x60"))
    assert "profile argument" in str(caught.value) and "--profile" not in str(caught.value)


@POSIX
def test_a_profile_is_resolved_inside_the_root_like_every_path(pinned: Path) -> None:
    writer = _writer(pinned)
    with pytest.raises(ToolFailure, match="leaves the project root"):
        _run(writer.clone_up_prepare(bundle="orders", pace="x60", profile="../profile.json"))
    with pytest.raises(ToolFailure, match="profile is not a file"):
        _run(writer.clone_up_prepare(bundle="orders", pace="x60", profile="world"))
    with pytest.raises(ToolFailure, match="demo world pins none"):
        _run(writer.clone_up_prepare(pace="x60", profile="profile.json"))


@POSIX
@SYMLINKS
def test_a_profile_that_is_a_link_is_refused(pinned: Path, outside: Path) -> None:
    (outside / "profile.json").write_bytes((pinned / "profile.json").read_bytes())
    (pinned / "inside-link.json").symlink_to(pinned / "profile.json")
    (pinned / "outside-link.json").symlink_to(outside / "profile.json")
    writer = _writer(pinned)
    for name in ("inside-link.json", "outside-link.json"):
        with pytest.raises(ToolFailure, match="crosses a link") as caught:
            _run(writer.clone_up_prepare(bundle="orders", pace="x60", profile=name))
        assert str(outside) not in str(caught.value)
    assert writer.tokens._entries == {}


@POSIX
def test_a_complete_call_that_fails_the_schema_still_spends_its_token(
    scratch: Path, fake: FakeEngine
) -> None:
    async def work(client: Client) -> None:
        async def token_of(tool: str, arguments: Dict[str, Any]) -> str:
            return str(_payload(await client.call_tool(f"{tool}_prepare", arguments))["token"])

        async def refused_then_spent(tool: str, bad: Dict[str, Any], good: Dict[str, Any]) -> None:
            token = await token_of(tool, good)
            first = await client.call_tool(f"{tool}_complete", {"token": token, **bad})
            assert first.is_error, tool
            second = await client.call_tool(f"{tool}_complete", {"token": token, **good})
            assert second.is_error and "unknown or was already used" in _text(second), tool

        await refused_then_spent("clone_stop", {"clone_dir": 5}, {"clone_dir": "one"})
        await refused_then_spent("clone_pause", {}, {"clone_dir": "one"})
        speed = {"clone_dir": "one", "pace": "x60"}
        await refused_then_spent("clone_speed", {"clone_dir": "one", "pace": 5}, speed)
        await refused_then_spent("clone_speed", {"clone_dir": "one"}, speed)
        start = {"pace": "x60", "clone_dir": "fresh"}
        await refused_then_spent("clone_up", {"pace": "x60", "ticks": "three"}, start)
        await refused_then_spent("clone_up", {"pace": ["x60"]}, start)

    _with_client(scratch, work, allow_writes=True)
    assert fake.calls == []


# -- a result is what the command line prints with --json -----------------------------------------


def _cli_artifacts(capsys: pytest.CaptureFixture[str], *argv: str) -> Dict[str, Any]:
    import json

    from flux_engine.cli import main

    capsys.readouterr()
    assert main([*argv, "--json"]) == 0
    return dict(json.loads(capsys.readouterr().out)["artifacts"])


def test_status_returns_the_document_clone_status_json_prints(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    served = _payload(_call(project, "clone_status", {"clone_dir": "one"}))
    printed = _cli_artifacts(capsys, "clone", "status", str(project / "one"))
    assert served == printed
    assert set(served) >= {"checkpointProblem", "streams", "view", "lastRequest", "rows"}


def test_try_returns_the_document_clone_try_json_prints(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    served = _payload(_call(project, "clone_try", {"ticks": 2, "rows": 2}))
    printed = _cli_artifacts(capsys, "clone", "try", "--ticks", "2", "--rows", "2")
    assert served == printed
    assert set(served) >= {"kind", "bundle", "g", "columns", "ticks", "world", "head", "genesis"}


# -- what an error says ---------------------------------------------------------------------------


def test_an_error_names_its_code_once(project: Path) -> None:
    (project / "plain").mkdir(exist_ok=True)
    message = _text(_call(project, "clone_status", {"clone_dir": "plain"}))
    assert message.count("FLX-3408") == 1


def _clone_list_failure(
    project: Path, monkeypatch: pytest.MonkeyPatch, stage: Callable[..., StageResult]
) -> str:
    """What a client is told when the list stage behaves as *stage* does."""
    monkeypatch.setattr(stages, "list_stage", stage)
    result = _call(project, "clone_list", {})
    assert result.is_error
    return _text(result)


def test_an_unexpected_failure_reaches_the_client_with_no_detail(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any, **__: Any) -> StageResult:
        raise RuntimeError(f"cannot read {project}/one and /var/elsewhere/secret")

    message = _clone_list_failure(project, monkeypatch, broken)
    assert message.endswith("the tool failed; no detail is returned")
    assert "cannot read" not in message and "/var/elsewhere" not in message
    assert str(project) not in message


def test_a_long_engine_message_is_cut_short(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    said = "the stage could not finish " * 100

    def failed(*_: Any, **__: Any) -> StageResult:
        return StageResult(stage="clone-list", exit_code=1, stderr=said)

    message = _clone_list_failure(project, monkeypatch, failed)
    assert message.endswith("...") and len(message) < 700
    assert said.strip() not in message


# -- the two steps, for real ----------------------------------------------------------------------


def _wait_until(done: Callable[[], bool], seconds: float = 60.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if done():
            return True
        time.sleep(0.1)
    return done()


@POSIX
def test_a_detached_clone_is_started_steered_and_stopped_through_prepare_and_complete(
    tmp_path: Path,
) -> None:
    from flux_engine.clone.control import liveness

    target = tmp_path / "live"
    pids: List[int] = []

    async def work(client: Client) -> None:
        async def two_steps(
            tool: str, arguments: Dict[str, Any], spelled: Dict[str, Any] | None = None
        ) -> Dict[str, Any]:
            prepared = await client.call_tool(f"{tool}_prepare", arguments)
            plan = _payload(prepared)
            assert plan["plan"] and plan["token"]
            again = {"token": plan["token"], **(spelled or arguments)}
            done = await client.call_tool(f"{tool}_complete", again)
            return _payload(done)

        started = await two_steps(
            "clone_up", {"clone_dir": "live", "tick": "PT1H", "pace": "x3600"}
        )
        assert started["detached"] is True and started["cloneDir"] == "live"
        pids.append(int(started["pid"]))
        assert liveness(target) in ("running", "paused")
        status = _payload(await client.call_tool("clone_status", {"clone_dir": "live"}))
        assert status["view"]["state"] in ("running", "paused")
        assert status["view"]["pace"] == "x3600"
        sped = await two_steps("clone_speed", {"clone_dir": "live", "pace": "x7200"})
        assert sped["control"]["paceNow"] == "x7200" and sped["control"]["surface"] == "mcp"
        paused = await two_steps(
            "clone_pause", {"clone_dir": "live"}, spelled={"clone_dir": "./live/../live"}
        )
        assert paused["control"]["stateNow"] == "paused"
        resumed = await two_steps("clone_resume", {"clone_dir": "live"})
        assert resumed["control"]["stateNow"] == "running"
        stopped = await two_steps("clone_stop", {"clone_dir": "live"})
        assert stopped["control"]["stateNow"] == "stopped"

    try:
        _with_client(tmp_path, work, allow_writes=True)
        assert _wait_until(lambda: liveness(target) == "stopped")
    finally:
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        if target.exists():
            _wait_until(lambda: liveness(target) == "stopped", 10.0)


@POSIX
def test_a_prepared_start_names_its_scale_and_the_start_runs_at_it(
    scratch: Path, fake: FakeEngine
) -> None:
    writer = _writer(scratch)
    plain = _run(writer.clone_up_prepare(pace="x60"))["plan"]
    assert plain["scale"] == "1"
    arguments = {"pace": "x60", "clone_dir": "fresh", "scale": "2.50"}
    prepared = _run(writer.clone_up_prepare(**arguments))
    assert prepared["plan"]["scale"] == "2.5", "the plan says the size as the run records it"
    _run(writer.clone_up_complete(prepared["token"], **arguments))
    (call,) = [call for call in fake.calls if call[0] == "up"]
    assert call[1]["scale"] == "2.5"


@POSIX
def test_a_start_is_refused_when_its_scale_is_not_the_planned_one(
    scratch: Path, fake: FakeEngine
) -> None:
    writer = _writer(scratch)
    arguments = {"pace": "x60", "clone_dir": "fresh", "scale": "2"}
    token = _run(writer.clone_up_prepare(**arguments))["token"]
    with pytest.raises(ToolFailure):
        _run(writer.clone_up_complete(token, **{**arguments, "scale": "200"}))
    assert [call for call in fake.calls if call[0] == "up"] == []


@POSIX
@pytest.mark.parametrize("scale", [0, 2, True, "0", "-1", "nan", "1e3", "2x", "1000001", "", " "])
def test_up_prepare_refuses_a_scale_that_is_no_size_and_issues_no_token(
    scratch: Path, scale: Any
) -> None:
    writer = _writer(scratch)
    with pytest.raises(ToolFailure):
        _run(writer.clone_up_prepare(pace="x60", scale=scale))
    assert writer.tokens._entries == {}


@pytest.mark.parametrize("scale", ["0", "nan", "1e3", 3, True])
def test_try_refuses_a_scale_that_is_no_size(project: Path, scale: Any) -> None:
    assert _call(project, "clone_try", {"ticks": 1, "rows": 1, "scale": scale}).is_error


@pytest.mark.parametrize("scale", ["10.5", "11", "100", "10000"])
def test_try_is_bounded_in_scale_before_any_work(project: Path, scale: str) -> None:
    result = _call(project, "clone_try", {"ticks": 1, "rows": 1, "scale": scale})
    assert result.is_error and "scale is at most 10 for a try" in _text(result)


def test_try_sizes_the_world_it_runs(project: Path) -> None:
    sized = _payload(_call(project, "clone_try", {"ticks": 1, "rows": 1, "scale": "2"}))
    plain = _payload(_call(project, "clone_try", {"ticks": 1, "rows": 1}))
    assert sized["scale"] == "2" and "scale" not in plain
    assert sized["genesis"] != plain["genesis"]


@POSIX
def test_a_client_that_echoes_the_plans_scale_of_one_is_bound_to_the_plan(
    scratch: Path, fake: FakeEngine
) -> None:
    writer = _writer(scratch)
    arguments = {"pace": "x60", "clone_dir": "fresh"}
    prepared = _run(writer.clone_up_prepare(**arguments))
    assert prepared["plan"]["scale"] == "1"
    _run(writer.clone_up_complete(prepared["token"], **arguments, scale="1.0"))
    (call,) = [call for call in fake.calls if call[0] == "up"]
    assert call[1]["scale"] is None


@POSIX
def test_a_prepared_start_shows_the_rows_its_emits_declare(scratch: Path) -> None:
    writer = _writer(scratch)
    plain = _run(writer.clone_up_prepare(pace="x60"))["plan"]
    sized = _run(writer.clone_up_prepare(pace="x60", scale="2"))["plan"]
    assert plain["declaredRows"] == 7650
    assert sized["declaredRows"] == 15300


@POSIX
def test_a_sized_start_that_declares_too_many_rows_is_refused_with_no_token(scratch: Path) -> None:
    writer = _writer(scratch)
    _run(writer.clone_up_prepare(pace="x60", scale="130"))
    for scale in ("131", "1000", "5000"):
        with pytest.raises(ToolFailure, match="above the 1,000,000 the server starts"):
            _run(writer.clone_up_prepare(pace="x60", scale=scale))
    with pytest.raises(ToolFailure, match="FLX-3405"):
        _run(writer.clone_up_prepare(pace="x60", scale="1000000"))
    assert len(writer.tokens._entries) == 1, "only the start inside the bound was planned"


@POSIX
def test_the_complete_step_refuses_a_size_above_the_bound_too(
    scratch: Path, fake: FakeEngine
) -> None:
    writer = _writer(scratch)
    token = _run(writer.clone_up_prepare(pace="x60", scale="130"))["token"]
    with pytest.raises(ToolFailure):
        _run(writer.clone_up_complete(token, pace="x60", scale="131"))
    assert [call for call in fake.calls if call[0] == "up"] == []


@POSIX
def test_a_size_the_world_cannot_hold_is_refused_at_the_prepare_step(scratch: Path) -> None:
    writer = _writer(scratch)
    with pytest.raises(ToolFailure, match="FLX-3405"):
        _run(writer.clone_up_prepare(pace="x60", scale="0.0001"))
    assert writer.tokens._entries == {}
