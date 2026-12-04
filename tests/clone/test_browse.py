# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Finding clones under a directory and peeking at their last rows (ADR 0045 section 6).

One small clone of the built-in demo world is made for the module; the other tests read it or
build a directory around it.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, List

import pytest

from flux_engine.clone import browse, stages
from flux_engine.clone.run import CloneUsageError

pytestmark = pytest.mark.integration

TICKS = 4


@pytest.fixture(scope="module")
def project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("project")
    result = stages.up_stage(None, ticks=TICKS, clone_dir=root / "one", state_dir=root / ".flux")
    assert result.success, result.stderr
    return root


def _stream(project: Path) -> str:
    return next((project / "one" / "segments" / "streams").iterdir()).name


def test_a_peek_returns_the_last_ticks_and_the_first_rows_of_each(project: Path) -> None:
    document = browse.peek_clone(project / "one", ticks=2, rows=3)
    assert document["tick"] == TICKS
    assert [item["tick"] for item in document["peek"]] == [TICKS - 1, TICKS]
    for item in document["peek"]:
        assert item["stream"] == _stream(project)
        assert 0 < len(item["rows"]) <= 3
        assert item["rowCount"] >= len(item["rows"])
        assert all(isinstance(row, list) for row in item["rows"])
    assert document["truncated"] is False
    assert document["bounds"] == {"ticks": 2, "rows": 3, "bytes": browse.PEEK_MAX_BYTES}


def test_a_peek_never_goes_below_the_first_tick(project: Path) -> None:
    document = browse.peek_clone(project / "one", ticks=browse.PEEK_MAX_TICKS)
    assert [item["tick"] for item in document["peek"]][0] == 1


@pytest.mark.parametrize(
    "arguments",
    [
        {"ticks": 0},
        {"ticks": browse.PEEK_MAX_TICKS + 1},
        {"rows": 0},
        {"rows": browse.PEEK_MAX_ROWS + 1},
        {"max_bytes": browse.PEEK_MAX_BYTES + 1},
        {"ticks": True},
    ],
)
def test_a_peek_past_its_bounds_is_refused(project: Path, arguments: Any) -> None:
    with pytest.raises(CloneUsageError):
        browse.peek_clone(project / "one", **arguments)


def test_the_byte_bound_cuts_the_rows_short_and_says_so(project: Path) -> None:
    document = browse.peek_clone(project / "one", ticks=1, rows=50, max_bytes=40)
    assert document["truncated"] is True
    held = sum(len(str(row)) for item in document["peek"] for row in item["rows"])
    assert held <= 80


def test_an_unknown_stream_is_refused_and_a_known_one_is_read(project: Path) -> None:
    with pytest.raises(CloneUsageError, match="no stream"):
        browse.peek_clone(project / "one", stream="nope")
    document = browse.peek_clone(project / "one", stream=_stream(project))
    assert [item["stream"] for item in document["peek"]] == [_stream(project)]


def test_a_peek_writes_nothing(project: Path) -> None:
    before = sorted(str(path) for path in (project / "one").rglob("*"))
    stamps = {path: path.stat().st_mtime_ns for path in (project / "one").rglob("*")}
    browse.peek_clone(project / "one", ticks=3, rows=5)
    assert sorted(str(path) for path in (project / "one").rglob("*")) == before
    assert stamps == {path: path.stat().st_mtime_ns for path in (project / "one").rglob("*")}


def test_the_peek_stage_reports_a_refusal_as_a_failed_result(project: Path) -> None:
    refused = stages.peek_stage(project / "one", ticks=99)
    assert refused.exit_code == 2 and "ticks" in refused.stderr
    missing = stages.peek_stage(project / "nothing-here")
    assert not missing.success


def test_a_listing_finds_the_clone_by_its_relative_path_and_nothing_else(
    project: Path, tmp_path: Path
) -> None:
    root = tmp_path / "root"
    (root / "deep" / "er").mkdir(parents=True)
    (root / "plain").mkdir()
    (root / "plain" / "file.txt").write_text("not a clone")
    shutil.copytree(project / "one", root / "deep" / "er" / "copy")
    listing = browse.list_clones(root)
    assert [item.path for item in listing.clones] == [Path("deep/er/copy")]
    assert listing.clones[0].reading.view.tick == TICKS
    assert listing.truncated is False and listing.reasons == ()


def test_a_directory_that_has_the_two_files_but_does_not_open_is_not_listed(tmp_path: Path) -> None:
    (tmp_path / "fake").mkdir()
    (tmp_path / "fake" / "clone.json").write_text("{}")
    (tmp_path / "fake" / "source.json").write_text("{}")
    assert browse.list_clones(tmp_path).clones == ()


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symbolic links")
def test_a_listing_follows_no_link(project: Path, tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "alias").symlink_to(project / "one", target_is_directory=True)
    assert browse.list_clones(root).clones == ()


def test_a_listing_stops_at_its_bounds_and_says_so(project: Path, tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    for name in ("a", "b", "c"):
        shutil.copytree(project / "one", root / name)
    capped = browse.list_clones(root, max_clones=2)
    assert [str(item.path) for item in capped.clones] == ["a", "b"]
    assert capped.truncated is True and "clone limit (2)" in capped.reasons[0]
    cut = browse.list_clones(root, max_entries=1)
    assert cut.truncated is True and "entry limit (1)" in cut.reasons[0]
    assert browse.list_clones(root, max_depth=0).clones == ()


def test_the_list_stage_pairs_each_path_with_its_view(project: Path) -> None:
    result = stages.list_stage(project)
    assert result.success, result.stderr
    (item,) = result.artifacts["clones"]
    assert item["path"] == Path("one")
    assert item["view"].tick == TICKS and item["view"].state == "stopped"
    assert result.artifacts["truncated"] is False


# -- a listing is bounded in the work it does ---------------------------------------------------


def _count_opens(monkeypatch: pytest.MonkeyPatch) -> List[Path]:
    from flux_engine.clone.directory import CloneDirectory

    opened: List[Path] = []
    real = CloneDirectory.open.__func__  # type: ignore[attr-defined]

    def counting(cls: Any, path: Any, **options: Any) -> Any:
        opened.append(Path(path))
        return real(cls, path, **options)

    monkeypatch.setattr(CloneDirectory, "open", classmethod(counting))
    return opened


def test_each_listed_clone_is_opened_in_full_once(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    for name in ("a", "b"):
        shutil.copytree(project / "one", root / name)
    opened = _count_opens(monkeypatch)
    result = stages.list_stage(root)
    assert result.success, result.stderr
    assert sorted(path.name for path in opened) == ["a", "b"]


def test_a_directory_with_an_oversized_or_unreadable_clone_json_is_not_opened(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    (root / "huge").mkdir(parents=True)
    (root / "huge" / "clone.json").write_text(" " * (browse.CLONE_JSON_LIMIT + 1))
    (root / "huge" / "source.json").write_text("{}")
    (root / "list").mkdir()
    (root / "list" / "clone.json").write_text("[1, 2]")
    (root / "list" / "source.json").write_text("{}")
    opened = _count_opens(monkeypatch)
    assert browse.list_clones(root).clones == ()
    assert opened == []


def test_the_walk_stops_reading_a_directory_at_the_entry_cap(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    for number in range(400):
        (root / f"file-{number:04d}").write_text("x")
    shutil.copytree(project / "one", root / "zzz")
    read: List[int] = []
    real = os.scandir

    class Counting:
        def __init__(self, path: Any) -> None:
            self._scan = real(path)

        def __enter__(self) -> "Counting":
            return self

        def __exit__(self, *_: Any) -> None:
            self._scan.close()

        def __iter__(self) -> "Counting":
            return self

        def __next__(self) -> Any:
            entry = next(self._scan)
            read.append(1)
            return entry

    monkeypatch.setattr(browse.os, "scandir", lambda path: Counting(path))
    found = browse.find_clones(root, max_entries=50)
    assert found.truncated is True and "entry limit (50)" in found.reasons[0]
    assert len(read) <= 51


def test_the_time_budget_ends_a_listing_and_says_so(project: Path, tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    for name in ("a", "b", "c"):
        shutil.copytree(project / "one", root / name)

    class Clock:
        now = 0.0

        def __call__(self) -> float:
            self.now += 1.0
            return self.now

    listing = browse.list_clones(root, seconds=5.0, clock=Clock())
    assert listing.truncated is True
    assert any("time budget (5 s)" in reason for reason in listing.reasons)
    assert len(listing.clones) < 3


def test_the_depth_limit_says_it_hid_a_directory(project: Path, tmp_path: Path) -> None:
    root = tmp_path / "root"
    shutil.copytree(project / "one", root / "a" / "b" / "c" / "reached")
    shutil.copytree(project / "one", root / "a" / "b" / "c" / "d" / "hidden")
    listing = browse.list_clones(root)
    assert [str(item.path) for item in listing.clones] == ["a/b/c/reached"]
    assert listing.truncated is True and "depth limit (4)" in listing.reasons[0]
    shallow = tmp_path / "shallow"
    shutil.copytree(project / "one", shallow / "a" / "one")
    assert browse.list_clones(shallow).truncated is False


def test_a_clone_in_the_default_directory_of_up_is_listed(tmp_path: Path) -> None:
    result = stages.up_stage(None, ticks=1, state_dir=tmp_path / ".flux")
    assert result.success, result.stderr
    listing = browse.list_clones(tmp_path)
    (item,) = listing.clones
    assert item.path.parts[:2] == (".flux", "clones") and len(item.path.parts) == 3
    assert [entry["path"] for entry in stages.list_stage(tmp_path).artifacts["clones"]] == [
        item.path
    ]


def test_the_list_stage_names_the_reasons_it_stopped(project: Path, tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    for name in ("a", "b"):
        shutil.copytree(project / "one", root / name)
    whole = stages.list_stage(root)
    assert whole.artifacts["truncated"] is False and whole.artifacts["reasons"] == []
    (root / "c").mkdir()
    shutil.copytree(project / "one", root / "c" / "d" / "e" / "f" / "g" / "deep")
    deep = stages.list_stage(root)
    assert deep.artifacts["truncated"] is True
    assert deep.artifacts["reasons"] and "depth limit" in deep.artifacts["reasons"][0]
