# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``scripts/check_citation.py``: the citation file names the release a reader can install."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, Optional

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.unit


def _load() -> ModuleType:
    path = REPO_ROOT / "scripts" / "check_citation.py"
    spec = importlib.util.spec_from_file_location("check_citation_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


check = _load()

CHANGELOG = "# Changelog\n\n## Unreleased\n\n### Added\n\n- a thing\n\n## 0.17.1 - 2026-12-18\n\n## 0.17.0 - 2026-12-17\n"
PROJECT = {"version": "0.17.1", "license": "Apache-2.0"}
CITATION = {"version": "0.17.1", "date-released": "2026-12-18", "license": "Apache-2.0"}


def _problems(
    citation: Optional[Dict[str, Any]] = None,
    project: Optional[Dict[str, Any]] = None,
    changelog: str = CHANGELOG,
    tag: Optional[str] = None,
    newest: Optional[str] = None,
) -> list[str]:
    found: list[str] = check.problems(
        citation or CITATION, project or PROJECT, changelog, tag, newest
    )
    return found


def test_the_repositorys_own_file_agrees() -> None:
    assert check.main(["--root", str(REPO_ROOT), "--tag", ""]) == 0


def test_a_file_that_agrees_has_no_problem() -> None:
    assert _problems(tag="v0.17.1", newest="v0.17.1") == []


@pytest.mark.parametrize(
    "citation, project, changelog, expected",
    [
        ({**CITATION, "version": "0.17.0"}, None, CHANGELOG, "pyproject.toml '0.17.1'"),
        (
            None,
            None,
            CHANGELOG.replace("## 0.17.1 - 2026-12-18\n\n", ""),
            "newest release in CHANGELOG.md is 0.17.0",
        ),
        ({**CITATION, "date-released": "2026-12-17"}, None, CHANGELOG, "dates 0.17.1 2026-12-18"),
        ({**CITATION, "license": "MIT"}, None, CHANGELOG, "licence 'MIT'"),
        (None, None, "# Changelog\n", "no dated release section"),
    ],
)
def test_each_disagreement_is_named(
    citation: Optional[Dict[str, Any]],
    project: Optional[Dict[str, Any]],
    changelog: str,
    expected: str,
) -> None:
    found = _problems(citation, project, changelog)
    assert any(expected in problem for problem in found), found


def test_a_release_tag_must_name_the_version() -> None:
    assert _problems(tag="v0.17.0") == [
        "this is tag v0.17.0, and CITATION.cff names version 0.17.1"
    ]


def test_a_newer_tag_than_the_file_is_refused_and_a_release_cut_passes() -> None:
    assert _problems(newest="v0.18.0") == [
        "tag v0.18.0 is newer than the version CITATION.cff names, 0.17.1"
    ]
    # A cut moves the version (and the changelog's newest section) before its tag exists.
    assert _problems(newest="v0.17.0") == []


@pytest.mark.parametrize(
    "ref, explicit, expected, wrong",
    [
        ("refs/tags/v1.2.3", False, "v1.2.3", False),
        ("refs/tags/v1.2.3rc1", False, "v1.2.3rc1", False),
        ("refs/heads/main", False, None, False),
        ("refs/pull/7/merge", False, None, False),
        ("refs/tags/flux-stats-v1.2.3", False, None, False),
        ("v0.1.0", True, "v0.1.0", False),
        ("", True, None, False),
        (None, False, None, False),
        # A name that asks to be a release tag and is not one is a problem, not silence.
        ("refs/tags/v1.2", False, None, True),
        ("refs/tags/v1.2.3.dev1", False, None, True),
        ("0.17.1", True, None, True),
        ("v0.17", True, None, True),
        ("refs/heads/main", True, None, True),
    ],
)
def test_a_tag_is_read_from_the_ref(
    ref: Optional[str], explicit: bool, expected: Optional[str], wrong: bool
) -> None:
    tag, found = check.tag_named(ref, explicit)
    assert tag == expected
    assert bool(found) is wrong, found


def test_a_pre_release_sorts_before_its_release_and_after_the_one_before() -> None:
    order = [
        "0.17.9",
        "0.18.0a1",
        "0.18.0a2",
        "0.18.0b1",
        "0.18.0rc1",
        "0.18.0rc2",
        "0.18.0",
        "0.18.1",
    ]
    keys = [check._key(version) for version in order]
    assert keys == sorted(keys) and len(set(keys)) == len(keys)
    assert check._key("0.9.0") < check._key("0.10.0"), "numbers, not strings"


def test_a_pre_release_cut_passes_and_its_tag_must_match() -> None:
    changelog = CHANGELOG.replace("## 0.17.1", "## 0.18.0rc1 - 2026-12-19\n\n## 0.17.1")
    citation = {**CITATION, "version": "0.18.0rc1", "date-released": "2026-12-19"}
    project = {**PROJECT, "version": "0.18.0rc1"}
    assert _problems(citation, project, changelog, tag="v0.18.0rc1", newest="v0.17.1") == []
    assert _problems(citation, project, changelog, tag="v0.18.0") == [
        "this is tag v0.18.0, and CITATION.cff names version 0.18.0rc1"
    ]
    # The release after its candidate is newer than a file still naming the candidate.
    assert _problems(citation, project, changelog, newest="v0.18.0") == [
        "tag v0.18.0 is newer than the version CITATION.cff names, 0.18.0rc1"
    ]
    # And a candidate of the next release is newer than a file naming the last release.
    assert _problems(newest="v0.18.0rc1") == [
        "tag v0.18.0rc1 is newer than the version CITATION.cff names, 0.17.1"
    ]


def test_only_ascii_digits_make_a_version() -> None:
    arabic = "\u0661.\u0662.\u0663"
    assert check._RELEASE.findall(f"## {arabic} - 2026-12-18\n") == []
    assert check.tag_named(f"v{arabic}", True)[0] is None


def test_a_version_that_is_not_a_version_is_named() -> None:
    found = _problems({**CITATION, "version": "0.17"}, {**PROJECT, "version": "0.17"})
    assert any("not X.Y.Z" in problem for problem in found), found


def test_the_newest_changelog_section_is_the_highest_not_the_first() -> None:
    reversed_log = "# Changelog\n\n## 0.17.0 - 2026-12-17\n\n## 0.17.1 - 2026-12-18\n"
    found = _problems(
        {**CITATION, "version": "0.17.0"}, {**PROJECT, "version": "0.17.0"}, reversed_log
    )
    assert any("newest release in CHANGELOG.md is 0.17.1" in problem for problem in found), found


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t",
            *args,
        ],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    (repo / "f").write_text("x")
    _git(repo, "add", "f")
    _git(repo, "commit", "-q", "-m", "x")
    return repo


def test_the_newest_tag_is_the_highest_one_the_checkout_holds(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    assert check.release_tags(repo) == [] and check.newest_tag(repo) is None
    for name in ("v0.9.0", "v0.17.1", "flux-stats-v9.9.9", "v0.17.1-extra"):
        _git(repo, "tag", name)
    assert check.newest_tag(repo) == "v0.17.1"
    # A candidate of the next release is the newest, and a tag on another branch counts.
    _git(repo, "checkout", "-q", "-b", "elsewhere")
    (repo / "f").write_text("y")
    _git(repo, "commit", "-q", "-am", "y")
    _git(repo, "tag", "v0.18.0rc1")
    _git(repo, "checkout", "-q", "-")
    assert check.newest_tag(repo) == "v0.18.0rc1"
    _git(repo, "tag", "v0.18.0")
    assert check.newest_tag(repo) == "v0.18.0"


def test_a_directory_that_is_not_a_checkout_has_no_tags(tmp_path: Path) -> None:
    assert check.release_tags(tmp_path) is None and check.newest_tag(tmp_path) is None


def _project(root: Path) -> Path:
    root.mkdir(exist_ok=True)
    (root / "CHANGELOG.md").write_text(CHANGELOG)
    (root / "pyproject.toml").write_text('[project]\nversion = "0.17.1"\nlicense = "Apache-2.0"\n')
    (root / "CITATION.cff").write_text(
        'version: "0.17.1"\ndate-released: 2026-12-18\nlicense: Apache-2.0\n'
    )
    return root


def test_an_empty_tag_ignores_the_environment_and_a_bad_one_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _project(tmp_path / "p")
    monkeypatch.setenv("GITHUB_REF", "refs/tags/v0.0.1")
    assert check.main(["--root", str(root)]) == 1, "the tag GITHUB_REF names is not the version"
    assert check.main(["--root", str(root), "--tag", ""]) == 0, "an empty --tag names no tag"
    assert check.main(["--root", str(root), "--tag", "v0.17.1"]) == 0
    capsys.readouterr()
    assert check.main(["--root", str(root), "--tag", "0.17.1"]) == 1
    assert "is not a release tag" in capsys.readouterr().err
    monkeypatch.setenv("GITHUB_REF", "refs/pull/7/merge")
    assert check.main(["--root", str(root)]) == 0


def test_files_that_cannot_be_read_are_a_problem_and_not_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _project(tmp_path / "p")
    (root / "CITATION.cff").write_text("")
    assert check.main(["--root", str(root), "--tag", ""]) == 1
    assert "not a mapping" in capsys.readouterr().err
    (root / "CITATION.cff").write_text("- a\n- list\n")
    assert check.main(["--root", str(root), "--tag", ""]) == 1
    (root / "CHANGELOG.md").unlink()
    (root / "CITATION.cff").write_text('version: "0.17.1"\n')
    assert check.main(["--root", str(root), "--tag", ""]) == 1
    assert "cannot read the files" in capsys.readouterr().err
    assert check.main(["--root", str(tmp_path / "missing"), "--tag", ""]) == 1


def test_a_checkout_without_tags_says_that_it_skipped_the_newer_tag_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _project(tmp_path / "p")
    assert check.main(["--root", str(root), "--tag", ""]) == 0
    assert "git could not list the tags" in capsys.readouterr().out, "not a git checkout"
    empty = _repo(tmp_path / "e")
    for name in ("CHANGELOG.md", "pyproject.toml", "CITATION.cff"):
        (empty / name).write_text((root / name).read_text())
    assert check.main(["--root", str(empty), "--tag", ""]) == 0
    assert "holds no release tag" in capsys.readouterr().out, "a checkout with no tag"
    repo = _repo(tmp_path)
    for name in ("CHANGELOG.md", "pyproject.toml", "CITATION.cff"):
        (repo / name).write_text((root / name).read_text())
    _git(repo, "tag", "v0.17.1")
    assert check.main(["--root", str(repo), "--tag", ""]) == 0
    assert "holds no release tag" not in capsys.readouterr().out
    _git(repo, "tag", "v0.18.0rc1")
    assert check.main(["--root", str(repo), "--tag", ""]) == 1
    assert "is newer than the version" in capsys.readouterr().err
