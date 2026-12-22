# Copyright 2026 Agentics Transformation Limited
# SPDX-License-Identifier: Apache-2.0

"""Changelog fragments: one file per pull request under ``changes/``, folded into
CHANGELOG.md by the release pull request (``scripts/changelog_fragments.py``).

The script is adapted from the one of the same name in Agenticstiger/forge-cli, with this
repository's heading forms (``## Unreleased``, ``## X.Y.Z - DATE``), its sections and its paths."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, Optional

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = REPO_ROOT / "scripts" / "changelog_fragments.py"
_spec = importlib.util.spec_from_file_location("changelog_fragments", _SCRIPT)
assert _spec and _spec.loader
cf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cf)

_CHANGELOG = """# Changelog

A garden's record.

## Unreleased

### Fixed

- The gate no longer sticks.

## 1.2.0 - 2026-01-02

### Added

- **A garden planner.**
"""

_SEEDS = """### Added

- **A seed list.** Every bed lists
  what was sown in it.

### Known issues

- Seed lists start empty.
"""

_SHED = """### Fixed

- The shed door closes.

### Added

- **A shed inventory.**
"""


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
    }
    # A developer's commit.gpgsign=true would make every commit ask for a key.
    return subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _write(repo: Path, files: Dict[str, Optional[str]]) -> None:
    for name, text in files.items():
        path = repo / name
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _commit(repo: Path, message: str, files: Dict[str, Optional[str]]) -> None:
    _write(repo, files)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A garden project on ``main``: CHANGELOG.md, changes/README.md, flux_engine/app.py."""
    root = tmp_path / "garden"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _commit(
        root,
        "start",
        {
            "CHANGELOG.md": _CHANGELOG,
            "changes/README.md": "# Changelog fragments\n",
            "flux_engine/app.py": "GATE = 'open'\n",
            "docs/guide.md": "A guide.\n",
        },
    )
    return root


def _branch(repo: Path, name: str, files: Dict[str, Optional[str]]) -> None:
    _git(repo, "checkout", "-q", "-b", name, "main")
    _commit(repo, name, files)


# ── the fragment format ─────────────────────────────────────────────────────────


def test_a_fragment_holds_bullets_under_the_sections_it_names() -> None:
    sections = cf.parse_fragment(_SEEDS, "changes/seeds.md")
    assert sections == {
        "Added": ["- **A seed list.** Every bed lists\n  what was sown in it."],
        "Known issues": ["- Seed lists start empty."],
    }


@pytest.mark.parametrize(
    "text, says",
    [
        ("### Features\n\n- A pond.\n", "is not a section of CHANGELOG.md"),
        ("A pond.\n\n### Added\n\n- A pond.\n", "text before the first"),
        ("## 1.3.0 - 2026-02-01\n\n### Added\n\n- A pond.\n", "only '### <section>'"),
        ("#### Added\n\n- A pond.\n", "text before the first"),
        ("### Added\n\nA pond, as prose.\n", "holds no bullet"),
        ("### Added\n\n### Fixed\n\n- A pond.\n", "holds no bullet"),
        ("\n\n", "no '### <section>' heading"),
    ],
)
def test_a_fragment_that_cannot_be_folded_says_why(text: str, says: str) -> None:
    with pytest.raises(cf.FragmentError, match="changes/pond.md") as raised:
        cf.parse_fragment(text, "changes/pond.md")
    assert says in str(raised.value)


def test_every_fragment_in_this_repository_can_be_folded() -> None:
    """The real CHANGELOG.md and changes/ fold, so the next release pull request can.

    Right after a release pull request has folded them there is nothing left to fold, and
    the fold says so: that tree passes too.
    """
    fragments = [
        (path.name, path.read_text(encoding="utf-8")) for path in cf.fragment_paths(REPO_ROOT)
    ]
    changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    try:
        text, section = cf.fold_text(changelog, "999.0.0", "2099-01-01", fragments)
    except cf.FragmentError as error:
        assert not fragments and str(error).startswith("nothing to fold"), str(error)
        return
    assert section.startswith("## 999.0.0 - 2099-01-01\n")
    assert len(re.findall(r"^## Unreleased", text, re.M)) == 1


# ── fold: the release pull request ─────────────────────────────────────────────


def test_fold_moves_unreleased_and_every_fragment_into_the_release(repo: Path) -> None:
    _commit(repo, "seeds", {"changes/seeds.md": _SEEDS})
    _commit(repo, "shed", {"changes/shed.md": _SHED})

    section = cf.fold(repo, "1.3.0", "2026-02-01")

    expected = """## 1.3.0 - 2026-02-01

### Added

- **A seed list.** Every bed lists
  what was sown in it.
- **A shed inventory.**

### Fixed

- The gate no longer sticks.
- The shed door closes.

### Known issues

- Seed lists start empty.
"""
    assert section == expected
    changelog = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    assert changelog == _CHANGELOG.replace(
        "## Unreleased\n\n### Fixed\n\n- The gate no longer sticks.\n\n",
        "## Unreleased\n\n" + expected + "\n",
    )
    assert sorted(p.name for p in (repo / "changes").iterdir()) == ["README.md"]


def test_fold_lists_fragments_in_the_order_they_merged(repo: Path) -> None:
    """Names sort the other way round: the commit that added each one decides."""
    _commit(repo, "the later name first", {"changes/zinnia.md": "### Added\n\n- Zinnias.\n"})
    _commit(repo, "then", {"changes/aster.md": "### Added\n\n- Asters.\n"})
    _write(repo, {"changes/marigold.md": "### Added\n\n- Marigolds.\n"})  # not committed

    section = cf.fold(repo, "1.3.0", "2026-02-01", draft=True)

    assert section.index("Zinnias") < section.index("Asters") < section.index("Marigolds")


def test_a_draft_changes_nothing(repo: Path) -> None:
    _commit(repo, "seeds", {"changes/seeds.md": _SEEDS})
    section = cf.fold(repo, "1.3.0", "2026-02-01", draft=True)
    assert "A seed list." in section
    assert (repo / "CHANGELOG.md").read_text(encoding="utf-8") == _CHANGELOG
    assert (repo / "changes" / "seeds.md").exists()


@pytest.mark.parametrize(
    "version, date, says",
    [
        ("1.2.0", "2026-02-01", "already has a 1.2.0 section"),
        ("1.3", "2026-02-01", "is not a release version"),
        ("1.3.0-rc1", "2026-02-01", "is not a release version"),
        ("1.3.0", "1 February", "is not a date"),
    ],
)
def test_fold_refuses_a_version_or_date_it_cannot_write(
    repo: Path, version: str, date: str, says: str
) -> None:
    with pytest.raises(cf.FragmentError) as raised:
        cf.fold(repo, version, date)
    assert says in str(raised.value)
    assert (repo / "CHANGELOG.md").read_text(encoding="utf-8") == _CHANGELOG


def test_fold_writes_nothing_while_one_fragment_is_wrong(repo: Path) -> None:
    _commit(
        repo,
        "two",
        {"changes/seeds.md": _SEEDS, "changes/pond.md": "### Features\n\n- A pond.\n"},
    )
    with pytest.raises(cf.FragmentError, match="changes/pond.md"):
        cf.fold(repo, "1.3.0", "2026-02-01")
    assert (repo / "CHANGELOG.md").read_text(encoding="utf-8") == _CHANGELOG
    assert (repo / "changes" / "seeds.md").exists()


def test_fold_refuses_a_file_in_changes_that_is_not_a_fragment(repo: Path) -> None:
    _commit(repo, "notes", {"changes/notes.txt": "A note.\n"})
    with pytest.raises(cf.FragmentError, match="changes/notes.txt is not a fragment"):
        cf.fold(repo, "1.3.0", "2026-02-01")


def test_fold_with_nothing_to_fold_says_so(repo: Path) -> None:
    _commit(
        repo,
        "released",
        {"CHANGELOG.md": _CHANGELOG.replace("### Fixed\n\n- The gate no longer sticks.\n\n", "")},
    )
    with pytest.raises(cf.FragmentError, match="nothing to fold"):
        cf.fold(repo, "1.3.0", "2026-02-01")


# ── check: what a pull request carries ─────────────────────────────────────────


def test_a_change_to_flux_engine_without_a_fragment_fails(repo: Path) -> None:
    _branch(repo, "gate", {"flux_engine/app.py": "GATE = 'shut'\n"})
    problems = cf.check(repo, "main")
    assert len(problems) == 1 and "adds no changelog fragment" in problems[0], problems
    assert "skip-changelog" in problems[0]


def test_a_change_to_flux_engine_with_a_fragment_passes(repo: Path) -> None:
    _branch(
        repo,
        "gate",
        {"flux_engine/app.py": "GATE = 'shut'\n", "changes/gate.md": "### Fixed\n\n- Shut.\n"},
    )
    assert cf.check(repo, "main") == []


def test_updating_a_fragment_that_is_there_counts(repo: Path) -> None:
    _commit(repo, "seeds", {"changes/seeds.md": _SEEDS})
    _branch(
        repo,
        "more-seeds",
        {"flux_engine/app.py": "SEEDS = 2\n", "changes/seeds.md": _SEEDS + "- Two kinds.\n"},
    )
    assert cf.check(repo, "main") == []


def test_the_opt_out_needs_no_fragment(repo: Path) -> None:
    _branch(repo, "tidy", {"flux_engine/app.py": "GATE = 'open'  # tidy\n"})
    assert cf.check(repo, "main", opt_out=True) == []


def test_a_change_outside_flux_engine_needs_no_fragment(repo: Path) -> None:
    _branch(repo, "guide", {"docs/guide.md": "A longer guide.\n", "tests/test_app.py": "\n"})
    assert cf.check(repo, "main") == []


def test_a_new_line_under_unreleased_fails_even_with_a_fragment(repo: Path) -> None:
    changelog = _CHANGELOG.replace(
        "- The gate no longer sticks.\n", "- The gate no longer sticks.\n- A path.\n"
    )
    _branch(
        repo,
        "path",
        {
            "CHANGELOG.md": changelog,
            "flux_engine/app.py": "PATH = 1\n",
            "changes/path.md": "### Added\n\n- A path.\n",
        },
    )
    problems = cf.check(repo, "main")
    assert len(problems) == 1, problems
    assert "gains lines under '## Unreleased'" in problems[0] and "'- A path.'" in problems[0]


def test_an_edit_to_a_released_section_passes(repo: Path) -> None:
    changelog = _CHANGELOG.replace("**A garden planner.**", "**A garden planner, by bed.**")
    _branch(repo, "wording", {"CHANGELOG.md": changelog})
    assert cf.check(repo, "main") == []


def test_the_release_pull_request_passes(repo: Path) -> None:
    _commit(repo, "seeds", {"changes/seeds.md": _SEEDS})
    _git(repo, "checkout", "-q", "-b", "release", "main")
    cf.fold(repo, "1.3.0", "2026-02-01")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "cut")
    assert cf.check(repo, "main") == []


def test_a_wrong_fragment_fails_even_with_the_opt_out(repo: Path) -> None:
    _branch(repo, "pond", {"changes/pond.md": "### Features\n\n- A pond.\n"})
    problems = cf.check(repo, "main", opt_out=True)
    assert len(problems) == 1 and "'### Features' is not a section" in problems[0], problems


@pytest.mark.parametrize("name", ["changes/notes.txt", "changes/beds/seeds.md", "changes/.md"])
def test_a_file_in_changes_that_is_not_a_fragment_fails(repo: Path, name: str) -> None:
    _branch(repo, "stray", {name: "### Added\n\n- A bed.\n"})
    problems = cf.check(repo, "main")
    assert len(problems) == 1 and f"{name} is not a fragment" in problems[0], problems


def test_two_pull_requests_with_a_fragment_each_merge_without_a_conflict(repo: Path) -> None:
    _branch(repo, "seeds", {"flux_engine/seeds.py": "SEEDS = 1\n", "changes/seeds.md": _SEEDS})
    _branch(repo, "shed", {"flux_engine/shed.py": "SHED = 1\n", "changes/shed.md": _SHED})
    for branch in ("seeds", "shed"):
        assert cf.check(repo, "main", branch) == []

    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--no-ff", "-m", "seeds", "seeds")
    _git(repo, "merge", "-q", "--no-ff", "-m", "shed", "shed")  # check=True: no conflict

    section = cf.fold(repo, "1.3.0", "2026-02-01", draft=True)
    assert section.index("A seed list.") < section.index("A shed inventory.")


# ── the command and the workflow ───────────────────────────────────────────────


def _run(repo: Path, *args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "--root", str(repo), *args],
        capture_output=True,
        text=True,
        env=env,
    )


def test_the_command_reads_the_opt_out_label_from_the_event(repo: Path, tmp_path: Path) -> None:
    _branch(repo, "tidy", {"flux_engine/app.py": "GATE = 'open'  # tidy\n"})
    event = tmp_path / "event.json"

    event.write_text(json.dumps({"pull_request": {"labels": [{"name": "cli"}]}}))
    failed = _run(repo, "check", "--base", "main", "--event", str(event))
    assert failed.returncode == 1 and "adds no changelog fragment" in failed.stdout, failed

    labels = [{"name": "cli"}, {"name": cf.OPT_OUT_LABEL}]
    event.write_text(json.dumps({"pull_request": {"labels": labels}}))
    passed = _run(repo, "check", "--base", "main", "--event", str(event))
    assert passed.returncode == 0 and "skip-changelog" in passed.stdout, passed


def test_the_command_folds_and_prints_the_release(repo: Path) -> None:
    _commit(repo, "seeds", {"changes/seeds.md": _SEEDS})
    done = _run(repo, "fold", "1.3.0", "--date", "2026-02-01")
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.startswith("## 1.3.0 - 2026-02-01\n")
    assert "## 1.3.0 - 2026-02-01" in (repo / "CHANGELOG.md").read_text(encoding="utf-8")

    again = _run(repo, "fold", "1.3.0")
    assert again.returncode == 1 and "already has a 1.3.0 section" in again.stdout, again


def test_the_command_says_when_git_cannot_compare(repo: Path) -> None:
    done = _run(repo, "check", "--base", "no-such-branch")
    assert done.returncode == 2 and "failed" in done.stdout, done


def test_an_annotation_cannot_start_a_workflow_command_of_its_own(capsys) -> None:
    """A path a pull request chose, with a line break, stays inside one error annotation."""
    cf._report("changes/a\n::warning::b%.txt is not a fragment", annotate=True)
    out = capsys.readouterr().out
    assert out == "::error::changes/a%0A::warning::b%25.txt is not a fragment\n"
    cf._report("changes/a\rb", annotate=False)
    assert capsys.readouterr().out == "error: changes/a\rb\n"


def _workflow() -> dict:
    doc = yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / "changelog.yml").read_text(encoding="utf-8")
    )
    assert isinstance(doc, dict)
    return doc


def test_the_workflow_runs_on_every_label_change_and_on_a_merge_group() -> None:
    triggers = _workflow().get("on", _workflow().get(True))
    pull_request = triggers["pull_request"]
    assert {"labeled", "unlabeled", "synchronize", "opened"} <= set(pull_request["types"])
    assert "paths" not in pull_request and "paths-ignore" not in pull_request
    assert triggers["merge_group"] == {"types": ["checks_requested"]}


def test_the_workflow_passes_a_merge_group_and_checks_a_pull_request() -> None:
    steps = _workflow()["jobs"]["fragment"]["steps"]
    merge_group = [s for s in steps if s.get("if") == "github.event_name == 'merge_group'"]
    pull_request = [s for s in steps if s.get("if") == "github.event_name == 'pull_request'"]
    assert len(merge_group) == 1 and "run" in merge_group[0], steps
    assert len(pull_request) == len(steps) - 1, "a step runs on both events"
    checkout = next(s for s in steps if str(s.get("uses", "")).startswith("actions/checkout@"))
    assert len(checkout["uses"].split("@")[1]) == 40, "actions are pinned by commit"
    assert checkout["with"] == {"fetch-depth": 2, "persist-credentials": False}
    run = next(s["run"] for s in pull_request if "run" in s)
    assert "scripts/changelog_fragments.py check --base HEAD^1" in run
    assert '--event "$GITHUB_EVENT_PATH"' in run


def test_the_guides_name_the_opt_out_label_and_the_fold() -> None:
    for guide in (
        "changes/README.md",
        "CONTRIBUTING.md",
        ".github/pull_request_template.md",
    ):
        text = (REPO_ROOT / guide).read_text(encoding="utf-8")
        assert f"`{cf.OPT_OUT_LABEL}`" in text, guide
    for guide in ("changes/README.md", "docs/RELEASING.md"):
        text = (REPO_ROOT / guide).read_text(encoding="utf-8")
        assert "scripts/changelog_fragments.py fold" in text, guide


def test_the_readme_lists_the_sections_the_script_takes() -> None:
    readme = (REPO_ROOT / "changes" / "README.md").read_text(encoding="utf-8")
    listed = [
        line[len("- `### ") : -1] for line in readme.splitlines() if line.startswith("- `### ")
    ]
    assert tuple(listed) == cf.SECTIONS


# ── what a review of the first version found ───────────────────────────────────


def test_a_fragment_that_is_not_utf8_fails_the_check_before_it_reaches_the_fold(
    repo: Path,
) -> None:
    _git(repo, "checkout", "-q", "-b", "latin", "main")
    (repo / "changes" / "latin.md").write_bytes(b"### Fixed\n\n- A caf\xe9 table.\n")
    _commit(repo, "latin", {"flux_engine/app.py": "CAFE = 1\n"})
    problems = cf.check(repo, "main")
    assert len(problems) == 1 and "changes/latin.md is not UTF-8 text" in problems[0], problems
    with pytest.raises(cf.FragmentError, match="changes/latin.md is not UTF-8 text"):
        cf.fold(repo, "1.3.0", "2026-02-01", draft=True)


def test_a_fragment_saved_with_a_byte_order_mark_reads_as_its_text(repo: Path) -> None:
    (repo / "changes" / "bom.md").write_bytes("﻿### Fixed\n\n- A gate.\n".encode("utf-8"))
    assert "- A gate." in cf.fold(repo, "1.3.0", "2026-02-01", draft=True)


def test_a_hidden_file_the_desktop_left_in_changes_does_not_stop_the_fold(repo: Path) -> None:
    _commit(repo, "seeds", {"changes/seeds.md": _SEEDS})
    (repo / "changes" / ".DS_Store").write_bytes(b"\x00\x01")
    assert "A seed list." in cf.fold(repo, "1.3.0", "2026-02-01")
    assert (repo / "changes" / ".DS_Store").exists()


def test_deleting_the_changelog_fails(repo: Path) -> None:
    _branch(repo, "gone", {"CHANGELOG.md": None})
    problems = cf.check(repo, "main", opt_out=True)
    assert len(problems) == 1 and "deletes CHANGELOG.md" in problems[0], problems


def test_the_opt_out_does_not_let_a_line_under_unreleased_through(repo: Path) -> None:
    changelog = _CHANGELOG.replace(
        "- The gate no longer sticks.\n", "- The gate no longer sticks.\n- A path.\n"
    )
    _branch(repo, "path", {"CHANGELOG.md": changelog})
    problems = cf.check(repo, "main", opt_out=True)
    assert len(problems) == 1 and "gains lines under '## Unreleased'" in problems[0]


@pytest.mark.parametrize("date", ["20260201", "2026-W05-7", "2026-2-1", "2026-02-01T00:00"])
def test_fold_takes_only_a_yyyy_mm_dd_date(repo: Path, date: str) -> None:
    with pytest.raises(cf.FragmentError, match="is not a date"):
        cf.fold(repo, "1.3.0", date, draft=True)


def test_fold_writes_bullets_one_under_another_as_the_changelog_does() -> None:
    """A blank line between two bullets would make the release a loose list; one between
    the paragraphs of one bullet stays."""
    fragment = "### Added\n\n- One.\n\n- Two.\n\n  A second paragraph of two.\n- Three.\n"
    _, section = cf.fold_text(_CHANGELOG, "1.3.0", "2026-02-01", [("changes/n.md", fragment)])
    assert "- One.\n- Two.\n\n  A second paragraph of two.\n- Three.\n" in section, section


def test_a_document_or_release_heading_in_a_fragment_says_to_indent_it() -> None:
    for line in ("# The garden", "## Beds"):
        fragment = f"### Fixed\n\n- A bed.\n{line}\n"
        with pytest.raises(cf.FragmentError, match="indent it by two spaces"):
            cf.parse_fragment(fragment, "changes/run.md")


def test_a_fence_and_a_subheading_are_part_of_the_section() -> None:
    """A shell comment in a fence and a #### subheading are text, as in older releases."""
    fragment = (
        "### Fixed\n\n#### The gate\n\n- Run this:\n\n```sh\n# the bed\n### not a section\n"
        "ls\n```\n- Then #1234 closes.\n"
    )
    assert cf.parse_fragment(fragment, "changes/run.md") == {
        "Fixed": [
            "#### The gate\n\n- Run this:\n\n```sh\n# the bed\n### not a section\nls\n```\n"
            "- Then #1234 closes."
        ]
    }


def test_a_release_heading_inside_a_fence_is_refused_too() -> None:
    """Flush left in CHANGELOG.md it would end the release notes and add a release."""
    fragment = "### Added\n\n- The format:\n\n```markdown\n## 1.0.0 - 2026-01-01\n```\n"
    with pytest.raises(cf.FragmentError, match="indent it by two spaces"):
        cf.parse_fragment(fragment, "changes/format.md")


def test_a_unicode_line_separator_stays_inside_its_bullet() -> None:
    fragment = "### Added\n\n- A bed and a path\x85too.\n"
    assert cf.parse_fragment(fragment, "changes/beds.md") == {
        "Added": ["- A bed and a path\x85too."]
    }


def test_check_reads_only_what_the_branch_changed_not_what_main_did_since(repo: Path) -> None:
    """``base...head``: a change main made after the branch left it is not the branch's."""
    _branch(repo, "guide", {"docs/guide.md": "A longer guide.\n"})
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "main moves", {"flux_engine/app.py": "GATE = 'shut'\n"})
    assert cf.check(repo, "main", "guide") == []


def test_a_second_copy_of_a_line_under_unreleased_is_a_new_line(repo: Path) -> None:
    changelog = _CHANGELOG.replace(
        "- The gate no longer sticks.\n",
        "- The gate no longer sticks.\n- The gate no longer sticks.\n",
    )
    _branch(repo, "twice", {"CHANGELOG.md": changelog})
    problems = cf.check(repo, "main")
    assert len(problems) == 1 and "gains lines under '## Unreleased'" in problems[0], problems


def test_the_label_is_read_whatever_its_case(repo: Path, tmp_path: Path) -> None:
    _branch(repo, "tidy", {"flux_engine/app.py": "GATE = 'open'  # tidy\n"})
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"labels": [{"name": "Skip-Changelog"}]}}))
    assert _run(repo, "check", "--base", "main", "--event", str(event)).returncode == 0


def test_an_event_file_that_cannot_be_read_says_so(repo: Path, tmp_path: Path) -> None:
    done = _run(repo, "check", "--base", "main", "--event", str(tmp_path / "missing.json"))
    assert done.returncode == 2 and "cannot read the event file" in done.stdout, done


def test_fold_in_a_shallow_clone_warns_that_the_order_may_be_lost(
    repo: Path, tmp_path: Path
) -> None:
    _commit(repo, "seeds", {"changes/seeds.md": _SEEDS})
    shallow = tmp_path / "shallow"
    _git(tmp_path, "clone", "-q", "--depth", "1", f"file://{repo}", str(shallow))
    done = _run(shallow, "fold", "1.3.0", "--date", "2026-02-01", "--draft")
    assert done.returncode == 0 and "A seed list." in done.stdout, done
    assert "shallow clone" in done.stderr, done.stderr
    assert "shallow clone" not in _run(repo, "fold", "1.3.0", "--draft").stderr


# ── what this repository's CHANGELOG.md needs ──────────────────────────────────


def test_a_pre_release_version_can_be_folded(repo: Path) -> None:
    """The release guard reads ``## 0.18.0rc1 - DATE`` as a section of its own."""
    _commit(repo, "seeds", {"changes/seeds.md": _SEEDS})
    section = cf.fold(repo, "1.3.0rc1", "2026-02-01")
    assert section.startswith("## 1.3.0rc1 - 2026-02-01\n")
    assert "## 1.3.0rc1 - 2026-02-01" in (repo / "CHANGELOG.md").read_text(encoding="utf-8")


def test_the_paragraph_unreleased_holds_before_its_sections_opens_the_release() -> None:
    changelog = _CHANGELOG.replace(
        "## Unreleased\n\n### Fixed",
        "## Unreleased\n\nA patch release.\n\nIt mends the gate.\n\n### Fixed",
    )
    _, section = cf.fold_text(changelog, "1.3.0", "2026-02-01", [("changes/s.md", _SEEDS)])
    assert section.startswith(
        "## 1.3.0 - 2026-02-01\n\nA patch release.\n\nIt mends the gate.\n\n### Added\n"
    ), section


def test_a_paragraph_before_the_first_heading_of_a_fragment_is_still_refused() -> None:
    with pytest.raises(cf.FragmentError, match="text before the first"):
        cf.parse_fragment("A patch release.\n\n### Added\n\n- A pond.\n", "changes/pond.md")


def test_a_changelog_with_no_unreleased_heading_gets_one_above_the_newest_release() -> None:
    changelog = _CHANGELOG.replace(
        "## Unreleased\n\n### Fixed\n\n- The gate no longer sticks.\n\n", ""
    )
    text, section = cf.fold_text(changelog, "1.3.0", "2026-02-01", [("changes/s.md", _SEEDS)])
    assert section.startswith("## 1.3.0 - 2026-02-01\n")
    assert text.index("## Unreleased") < text.index("## 1.3.0") < text.index("## 1.2.0")
    assert "- The gate no longer sticks." not in text


def test_the_release_heading_it_writes_is_the_one_the_release_guard_reads(repo: Path) -> None:
    guard_spec = importlib.util.spec_from_file_location(
        "release_guard", REPO_ROOT / "scripts" / "release_guard.py"
    )
    assert guard_spec and guard_spec.loader
    guard = importlib.util.module_from_spec(guard_spec)
    guard_spec.loader.exec_module(guard)
    _commit(repo, "seeds", {"changes/seeds.md": _SEEDS})
    cf.fold(repo, "1.3.0", "2026-02-01")
    assert guard.check_changelog(repo, "1.3.0") == "CHANGELOG.md has a `## 1.3.0` section"


@pytest.mark.parametrize(
    "path",
    [
        "flux_engine/core/app.py",
        "packages/flux-stats/src/flux_stats/app.py",
        "packages/flux-engine-agentic/src/flux_engine_agentic/app.py",
    ],
)
def test_a_change_to_the_engine_or_a_package_released_with_it_needs_a_fragment(
    repo: Path, path: str
) -> None:
    _branch(repo, "pond", {path: "POND = 1\n"})
    problems = cf.check(repo, "main")
    assert len(problems) == 1 and "adds no changelog fragment" in problems[0], problems


@pytest.mark.parametrize(
    "path",
    [
        "tests/test_app.py",
        "docs/guide.md",
        "scripts/tidy.py",
        "packages/flux-stats/tests/test_app.py",
        "packages/flux-stats/pyproject.toml",
    ],
)
def test_a_change_outside_the_sources_needs_no_fragment(repo: Path, path: str) -> None:
    _branch(repo, "tidy", {path: "TIDY = 1\n"})
    assert cf.check(repo, "main") == []


# ── what a review of the engine's version found ────────────────────────────────


def test_the_release_pull_request_needs_no_fragment_or_label(repo: Path) -> None:
    """It folds the fragments (so it deletes them) and bumps the version in the engine's own files."""
    _commit(repo, "seeds", {"changes/seeds.md": _SEEDS})
    _git(repo, "checkout", "-q", "-b", "release", "main")
    cf.fold(repo, "1.3.0", "2026-02-01")
    _write(repo, {"flux_engine/app.py": "GATE = 'open'  # 1.3.0\n"})
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "cut")
    assert cf.check(repo, "main") == []


def test_a_change_that_only_mentions_a_release_still_needs_a_fragment(repo: Path) -> None:
    """Editing a released section adds no release, so it does not take the release's waiver."""
    changelog = _CHANGELOG.replace("**A garden planner.**", "**A garden planner, by bed.**")
    _branch(repo, "gate", {"CHANGELOG.md": changelog, "flux_engine/app.py": "GATE = 'shut'\n"})
    problems = cf.check(repo, "main")
    assert len(problems) == 1 and "adds no changelog fragment" in problems[0], problems


def test_a_heading_inside_a_code_block_is_refused_not_cut_at() -> None:
    """It does not end ``Unreleased`` (the section is not cut short and its tail moved out), and
    it is refused as in a fragment: flush left in CHANGELOG.md it would read as a heading."""
    changelog = _CHANGELOG.replace(
        "- The gate no longer sticks.\n",
        "- The gate no longer sticks.\n  ```\n## A heading in an example\n  ```\n- The latch holds.\n",
    )
    with pytest.raises(cf.FragmentError, match="indent it by two spaces"):
        cf.fold_text(changelog, "1.3.0", "2026-02-01", [("changes/s.md", _SEEDS)])


def test_an_unreleased_heading_inside_a_code_block_is_not_the_heading() -> None:
    changelog = _CHANGELOG.replace(
        "A garden's record.\n",
        "A garden's record.\n\n```markdown\n## Unreleased\n\n### Added\n\n- An example.\n```\n",
    )
    text, section = cf.fold_text(changelog, "1.3.0", "2026-02-01", [("changes/s.md", _SEEDS)])
    assert "- The gate no longer sticks." in section and "An example." not in section
    assert text.count("## Unreleased") == 2  # the example's, and the real one, left empty


@pytest.mark.parametrize("closing", ["", "\n"])
def test_a_code_block_a_fragment_never_closes_is_refused(closing: str) -> None:
    fragment = "### Added\n\n- A command:\n\n  ```sh\n  ls" + closing
    with pytest.raises(cf.FragmentError, match="never closed"):
        cf.parse_fragment(fragment, "changes/open.md")


def test_a_code_block_left_open_under_unreleased_is_refused_by_the_fold() -> None:
    changelog = _CHANGELOG.replace("- The gate no longer sticks.\n", "- A command:\n  ```\n  ls\n")
    with pytest.raises(cf.FragmentError):
        cf.fold_text(changelog, "1.3.0", "2026-02-01", [("changes/s.md", _SEEDS)])


def test_a_second_copy_of_a_version_written_with_a_v_is_refused(repo: Path) -> None:
    _commit(repo, "v", {"CHANGELOG.md": _CHANGELOG.replace("## 1.2.0 -", "## v1.2.0 -")})
    with pytest.raises(cf.FragmentError, match="already has a 1.2.0 section"):
        cf.fold(repo, "1.2.0", "2026-02-01")
