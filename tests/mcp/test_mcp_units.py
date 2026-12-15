# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The MCP server's two small guards: single-use tokens and the one project root.

These tests import no MCP SDK; they hold the rules of ADR 0045 section 6 that sit under the tools.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import List

import pytest

from flux_engine.mcp._errors import ToolFailure
from flux_engine.mcp._paths import ProjectRoot
from flux_engine.mcp._tokens import MAX_OUTSTANDING, TOKEN_SECONDS, TokenStore

pytestmark = pytest.mark.unit


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# -- tokens ---------------------------------------------------------------------------------------


def test_a_token_is_redeemed_once() -> None:
    store = TokenStore(Clock())
    token = store.issue("tool", {"a": 1})
    store.redeem(token, "tool", {"a": 1})
    with pytest.raises(ToolFailure, match="unknown or was already used"):
        store.redeem(token, "tool", {"a": 1})


def test_a_token_is_refused_late_and_on_time_it_is_not() -> None:
    clock = Clock()
    store = TokenStore(clock)
    on_time = store.issue("tool", {})
    late = store.issue("tool", {})
    clock.now += TOKEN_SECONDS - 1
    store.redeem(on_time, "tool", {})
    clock.now += 1
    with pytest.raises(ToolFailure, match="expired"):
        store.redeem(late, "tool", {})


def test_a_token_is_refused_for_other_arguments_and_is_spent_by_the_attempt() -> None:
    store = TokenStore(Clock())
    token = store.issue("tool", {"pace": "x60"})
    with pytest.raises(ToolFailure, match="other arguments"):
        store.redeem(token, "tool", {"pace": "x61"})
    with pytest.raises(ToolFailure, match="unknown or was already used"):
        store.redeem(token, "tool", {"pace": "x60"})


def test_a_token_is_refused_for_another_tool() -> None:
    store = TokenStore(Clock())
    token = store.issue("one", {})
    with pytest.raises(ToolFailure, match="other arguments"):
        store.redeem(token, "two", {})


def test_a_token_is_spent_before_its_arguments_are_looked_at() -> None:
    store = TokenStore(Clock())
    token = store.issue("tool", {"a": 1}, {"bundle digest": "sha256:1"})
    spent = store.spend(token)
    with pytest.raises(ToolFailure, match="unknown or was already used"):
        store.spend(token)
    assert spent.content == {"bundle digest": "sha256:1"}
    with pytest.raises(ToolFailure, match="other arguments"):
        spent.verify("tool", {"a": 2}, {"bundle digest": "sha256:1"})
    spent.verify("tool", {"a": 1}, {"bundle digest": "sha256:1"})


def test_a_token_is_refused_when_the_content_it_was_issued_over_moved() -> None:
    store = TokenStore(Clock())
    token = store.issue("tool", {}, {"cloneId": "a", "head": "h"})
    with pytest.raises(ToolFailure, match="^head changed since the plan was made") as caught:
        store.redeem(token, "tool", {}, {"cloneId": "a", "head": "other"})
    assert "other" not in str(caught.value)
    again = store.issue("tool", {}, {"cloneId": "a"})
    with pytest.raises(ToolFailure, match="^cloneId, head changed since the plan was made"):
        store.redeem(again, "tool", {}, {"head": "h"})


def test_a_late_token_is_spent_by_the_attempt() -> None:
    clock = Clock()
    store = TokenStore(clock)
    token = store.issue("tool", {})
    clock.now += TOKEN_SECONDS + 1
    with pytest.raises(ToolFailure, match="expired"):
        store.spend(token)
    with pytest.raises(ToolFailure, match="unknown or was already used"):
        store.spend(token)


def test_an_invented_token_is_refused() -> None:
    store = TokenStore(Clock())
    for text in ("", "x" * 40):
        with pytest.raises(ToolFailure):
            store.redeem(text, "tool", {})
    with pytest.raises(ToolFailure):
        store.redeem(None, "tool", {})  # type: ignore[arg-type]


def test_tokens_are_random_and_few_are_held() -> None:
    store = TokenStore(Clock())
    issued: List[str] = [store.issue("tool", {}) for _ in range(MAX_OUTSTANDING + 5)]
    assert len(set(issued)) == len(issued)
    with pytest.raises(ToolFailure):
        store.redeem(issued[0], "tool", {})
    store.redeem(issued[-1], "tool", {})


def test_a_token_is_too_long_to_guess() -> None:
    store = TokenStore(Clock())
    for token in (store.issue("tool", {}) for _ in range(8)):
        assert len(token) >= 32 and re.fullmatch(r"[A-Za-z0-9_-]+", token), token


# -- the project root -----------------------------------------------------------------------------

SYMLINKS = pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symbolic links")


@pytest.fixture()
def root(tmp_path: Path) -> ProjectRoot:
    (tmp_path / "inside" / "deeper").mkdir(parents=True)
    return ProjectRoot(tmp_path)


def test_a_relative_path_resolves_inside_the_root(root: ProjectRoot) -> None:
    assert root.resolve("inside/deeper") == root.path / "inside" / "deeper"
    assert root.resolve("inside/../inside") == root.path / "inside"
    assert root.resolve(".") == root.path
    assert root.resolve("not/yet/made") == root.path / "not" / "yet" / "made"


def test_an_absolute_path_inside_the_root_is_accepted(root: ProjectRoot) -> None:
    assert root.resolve(str(root.path / "inside")) == root.path / "inside"


@pytest.mark.parametrize("text", ["..", "../x", "inside/../..", "/", "/etc", "/etc/passwd"])
def test_a_path_that_leaves_the_root_is_refused_without_naming_it(
    root: ProjectRoot, text: str
) -> None:
    with pytest.raises(ToolFailure) as caught:
        root.resolve(text)
    assert str(caught.value) == "the path leaves the project root"


@pytest.mark.parametrize("value", ["", None, 7, "a\x00b", "x" * 2000])
def test_a_path_that_is_not_a_short_text_is_refused(root: ProjectRoot, value: object) -> None:
    with pytest.raises(ToolFailure, match="short, non-empty text"):
        root.resolve(value)


@SYMLINKS
def test_a_link_out_of_the_root_and_a_link_on_the_way_are_refused(
    root: ProjectRoot, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside")
    (outside / "target").mkdir()
    (root.path / "escape").symlink_to(outside, target_is_directory=True)
    (root.path / "alias").symlink_to(root.path / "inside", target_is_directory=True)
    for text in ("escape", "escape/target", "alias", "alias/deeper"):
        with pytest.raises(ToolFailure) as caught:
            root.resolve(text)
        assert str(caught.value) == "the path crosses a link or is not a directory"
        assert str(outside) not in str(caught.value)


def test_a_file_where_a_directory_is_needed_is_refused(root: ProjectRoot) -> None:
    (root.path / "inside" / "note.txt").write_text("x")
    with pytest.raises(ToolFailure, match="crosses a link or is not a directory"):
        root.resolve("inside/note.txt/more")


def test_relative_shows_the_root_as_a_dot_and_hides_what_is_outside(root: ProjectRoot) -> None:
    assert root.relative(root.path) == "."
    assert root.relative(root.path / "inside" / "deeper") == "inside/deeper"
    assert root.relative("/somewhere/else") == "<outside the project root>"


def test_scrub_keeps_the_root_as_a_dot_and_hides_every_other_absolute_path(
    root: ProjectRoot,
) -> None:
    text = f"{root.path}/inside has no clone.json; saw /var/other/place and C:\\Users\\x\\y"
    shown = root.scrub(text + "\non 2026/01/02 at tick 3/5, and/or not")
    assert shown.startswith("./inside has no clone.json; saw <path>")
    assert "/var/other/place" not in shown and "Users" not in shown
    assert "2026/01/02 at tick 3/5, and/or not" in shown
    assert str(root.path) not in shown


@pytest.mark.parametrize(
    "line, hidden",
    [
        ("cannot read /Users/some one/My Documents/file.json: no such file", "My Documents"),
        ("cannot read \\\\server\\share\\a b\\file", "share"),
        ("cannot read C:\\Program Files\\x y\\z", "Program Files"),
        ("cannot read ~/.aws/x and more", "aws"),
        ("cannot read ~alice/secret dir/x", "secret"),
    ],
)
def test_scrub_hides_an_absolute_path_to_the_end_of_its_line(
    root: ProjectRoot, line: str, hidden: str
) -> None:
    shown = root.scrub(f"first line\n{line}\nlast line")
    assert hidden not in shown
    assert shown == "first line\ncannot read <path>\nlast line"


def test_scrub_hides_a_path_that_only_starts_like_the_root(root: ProjectRoot) -> None:
    assert root.scrub(f"{root.path}-other/x {root.path}") == "<path>"
    assert root.scrub(f"in {root.path}") == "in ."


def test_the_top_of_the_file_system_and_the_home_directory_are_refused_as_a_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ToolFailure, match="pass the project directory"):
        ProjectRoot(Path(tmp_path.anchor))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    with pytest.raises(ToolFailure, match="pass the project directory") as caught:
        ProjectRoot(tmp_path)
    assert str(tmp_path) not in str(caught.value)
    (tmp_path / "project").mkdir()
    assert ProjectRoot(tmp_path / "project").path == (tmp_path / "project").resolve()


def _home_at(where: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home directory at *where*/users/me, for both ``$HOME`` and the password database."""
    import pwd

    home = where / "users" / "me"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    real = pwd.getpwuid(os.getuid())
    fake = type("Entry", (), {"pw_dir": str(home)})()
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: fake if uid == os.getuid() else real)
    return home


def test_a_root_above_the_home_directory_or_a_dot_directory_in_it_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _home_at(tmp_path, monkeypatch)
    (home / ".ssh").mkdir()
    (home / ".config" / "tool").mkdir(parents=True)
    (home / "work" / "project").mkdir(parents=True)
    for refused in (home.parent, tmp_path, home / ".ssh", home / ".config" / "tool"):
        with pytest.raises(ToolFailure, match="pass the project directory"):
            ProjectRoot(refused)
    assert ProjectRoot(home / "work").path == (home / "work").resolve()
    assert ProjectRoot(home / "work" / "project").path == (home / "work" / "project").resolve()


def test_a_root_the_password_database_calls_home_is_refused_when_home_says_otherwise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _home_at(tmp_path, monkeypatch)
    other = tmp_path / "elsewhere"
    other.mkdir()
    monkeypatch.setenv("HOME", str(other))
    with pytest.raises(ToolFailure, match="pass the project directory"):
        ProjectRoot(home)


@SYMLINKS
def test_a_root_given_through_a_link_is_judged_as_the_directory_it_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _home_at(tmp_path, monkeypatch)
    (home / "work").mkdir()
    (tmp_path / "to-home").symlink_to(home, target_is_directory=True)
    (tmp_path / "to-work").symlink_to(home / "work", target_is_directory=True)
    with pytest.raises(ToolFailure, match="pass the project directory"):
        ProjectRoot(tmp_path / "to-home")
    assert ProjectRoot(tmp_path / "to-work").path == (home / "work").resolve()


@SYMLINKS
def test_a_home_named_through_a_link_is_still_the_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pwd

    home = tmp_path / "users" / "me"
    (home / ".ssh").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(home, target_is_directory=True)
    monkeypatch.setenv("HOME", str(alias))
    monkeypatch.setenv("USERPROFILE", str(alias))
    real = pwd.getpwuid(os.getuid())
    other = type("Entry", (), {"pw_dir": str(tmp_path / "elsewhere")})()
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: other if uid == os.getuid() else real)
    for refused in (home, home.parent, home / ".ssh"):
        with pytest.raises(ToolFailure, match="pass the project directory"):
            ProjectRoot(refused)


@pytest.mark.skipif(os.name == "nt", reason="a POSIX top-level directory")
def test_a_root_with_one_path_part_is_refused() -> None:
    top = next(path for path in (Path("/private"), Path("/usr"), Path("/etc")) if path.is_dir())
    with pytest.raises(ToolFailure, match="pass the project directory"):
        ProjectRoot(top)


def test_a_root_that_is_not_a_directory_is_refused(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("x")
    with pytest.raises(ToolFailure):
        ProjectRoot(tmp_path / "file")


def test_no_surface_imports_the_clone_run_module() -> None:
    """The MCP server and the terminal view reach a clone through the stage functions alone."""
    import ast

    root = Path(__file__).resolve().parents[2] / "flux_engine"
    offenders: List[str] = []
    for path in [*(root / "mcp").glob("*.py"), *(root / "clone" / "tui").glob("*.py")]:
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            names: List[str] = []
            if isinstance(node, ast.ImportFrom) and node.module is not None:
                names = [node.module] + [f"{node.module}.{alias.name}" for alias in node.names]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            if any(name == "flux_engine.clone.run" for name in names):
                offenders.append(str(path.relative_to(root)))
    assert offenders == []


def test_the_stage_functions_give_a_surface_the_pace_and_the_date_text() -> None:
    from flux_engine.clone import stages

    assert stages.parse_pace("x60").kind == "scaled"
    assert stages.utc_text(0) == "1970-01-01T00:00:00Z"
    assert issubclass(stages.CloneUsageError, Exception) and stages.CloneError is not None
