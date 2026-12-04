# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The MCP server's two small guards: single-use tokens and the one project root.

These tests import no MCP SDK; they hold the rules of ADR 0045 section 6 that sit under the tools.
"""

from __future__ import annotations

import os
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
    text = f"{root.path}/inside has no clone.json; saw /var/other/place and C:\\Users\\x\\y (2026/01/02)"
    shown = root.scrub(text)
    assert shown.startswith("./inside has no clone.json")
    assert "/var/other/place" not in shown and "Users" not in shown
    assert "2026/01/02" in shown
    assert str(root.path) not in shown


def test_a_root_that_is_not_a_directory_is_refused(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("x")
    with pytest.raises(ToolFailure):
        ProjectRoot(tmp_path / "file")
