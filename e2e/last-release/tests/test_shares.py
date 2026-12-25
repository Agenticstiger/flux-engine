# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The shares of a run, joined: every input is in one of them, and one that is missing is red."""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List

import pytest

from flux_last_release import cli
from flux_last_release.compare import Finding

NAMES = [f"{number:04d}" for number in range(cli.LEAST_INPUTS + 3)]


def part(share: str, every: List[str] = NAMES, **given: Any) -> Dict[str, Any]:
    names = cli.share_of(every, share)
    right = {
        "share": share,
        "every_input": every,
        "inputs": names,
        "lost": [],
        "skipped": ["an overlay"],
        "unended": {},
        "states": {name: ["right", "right"] for name in names},
        "findings": [],
        "again": {},
        "tests": {name: f"test_{name}" for name in names},
        "release": ["3.12", "2.4.6", "0.21.0"],
        "checkout": ["3.12", "2.4.6", "0.21.0"],
        "commit": "4781ef1b",
        "seconds": {"release": 1, "main": 2},
    }
    return json.loads(json.dumps({**right, **given}))


def joined(parts: List[Dict[str, Any]], shares: int = 3, all_files: bool = True) -> Any:
    return cli.result(parts, shares, newest=None, all_files=all_files)


def test_one_test_function_adds_no_more_inputs_than_it_may(tmp_path: Path) -> None:
    tests = {"aa": "t.py::many[1]", "bb": "t.py::many[2]", "cc": "t.py::many[3]", "dd": "t.py::one"}
    for name, test in tests.items():
        (tmp_path / name).mkdir()
        (tmp_path / name / "case.json").write_text(json.dumps({"test": test, "init": []}), "utf-8")
    assert cli.spared(tmp_path, 2) == 1 and cli.inputs(tmp_path) == ["aa", "bb", "dd"]
    assert (
        (tmp_path / "skipped.txt").read_text("utf-8").startswith("more than 2 inputs of one test")
    )


def test_an_input_too_large_to_run_is_left_out_by_name(tmp_path: Path) -> None:
    (test, why), *_ = cli.TOO_LARGE.items()
    path, _, name = test.partition("::")
    assert f"def {name}(" in (cli.REPOSITORY / path).read_text("utf-8")
    (tmp_path / "aa").mkdir()
    (tmp_path / "aa" / "case.json").write_text(json.dumps({"test": test, "init": []}), "utf-8")
    assert cli.spared(tmp_path) == 1 and cli.inputs(tmp_path) == []
    assert (tmp_path / "skipped.txt").read_text("utf-8") == f"{why}\t{test}\n"


def test_inputs_that_did_not_end_fail_nothing_until_they_are_many() -> None:
    def ended_late(count: int) -> Any:
        slow = {name: "verify of this checkout" for name in NAMES[:count]}
        return joined([part("1/1", unended=slow)], shares=1)

    text, red = ended_late(3)
    assert not red and text.count("verify of this checkout") == 3
    text, red = ended_late(len(NAMES) // 5)
    assert red and "too few were compared" in text


def test_the_result_names_the_commit_it_ran_on() -> None:
    text, red = joined([part("1/1")], shares=1)
    assert not red and text.splitlines()[0] == "0.21.0 against commit 4781ef1b."
    text, red = joined([part("1/2"), part("2/2", commit="c85d2ff8")], shares=2)
    assert red and "the shares ran on different commits" in text


def test_the_commit_says_when_something_is_not_committed(tmp_path: Path) -> None:
    def git(*words: str) -> None:
        who = ["-c", "user.name=a", "-c", "user.email=a@example.com", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", *who, *words], cwd=tmp_path, check=True, capture_output=True)

    assert cli.commit_of(tmp_path / "nowhere") == ""
    git("init")
    (tmp_path / "a.txt").write_text("one\n", "utf-8")
    git("add", "a.txt")
    git("commit", "-m", "one")
    held = cli.commit_of(tmp_path)
    assert re.fullmatch(r"[0-9a-f]{40}", held)
    (tmp_path / "a.txt").write_text("two\n", "utf-8")
    assert cli.commit_of(tmp_path) == f"{held}, with changes that are not committed"


def test_the_result_says_when_the_two_ran_on_another_numpy() -> None:
    text, red = joined([part("1/1", release=["3.12", "2.5.5", "0.21.0"])], shares=1)
    assert not red and "another NumPy" in text
    assert "another NumPy" not in joined([part("1/1")], shares=1)[0]


def test_the_shares_hold_each_input_once() -> None:
    held = [name for share in ("1/4", "2/4", "3/4", "4/4") for name in cli.share_of(NAMES, share)]
    assert sorted(held) == NAMES
    for wrong in ("0/4", "5/4"):
        with pytest.raises(SystemExit):
            cli.share_of(NAMES, wrong)


def test_every_share_right_is_green_and_counts_each_input_and_each_skip_once() -> None:
    text, red = joined([part("3/3"), part("1/3"), part("2/3")])
    assert not red and f"| right | right | {len(NAMES)} |" in text
    assert "1 calls of init with an overlay" in text


def test_a_finding_in_one_share_is_red_for_all() -> None:
    case = NAMES[1]
    found = asdict(Finding(case, "release-run", "rule loan.fee: no"))
    text, red = joined([part("1/3"), part("2/3", findings=[found]), part("3/3")])
    assert red and f"`{case}` test_{case}" in text


@pytest.mark.parametrize(
    ("parts", "said"),
    [
        ([part("1/3"), part("3/3")], "share 2/3 has no result"),
        ([], "share 1/3 has no result"),
        ([part("1/3"), part("2/3"), part("2/3"), part("3/3")], "share 2/3 came 2 times"),
        ([part("1/3"), part("2/3"), part("3/3", [*NAMES, "zzzz"])], "not cut from the same inputs"),
        ([part("1/3"), part("2/3"), part("3/3", inputs=[])], "are in no share"),
        ([part(f"{n}/3", NAMES[:5]) for n in (1, 2, 3)], "only 5 inputs were saved"),
        (
            [part("1/3"), part("2/3", lost=["a file cannot be collected"]), part("3/3")],
            "cannot be collected",
        ),
    ],
)
def test_a_run_that_did_not_compare_everything_is_red(parts: List[Any], said: str) -> None:
    text, red = joined(parts)
    assert red and said in text and "is right with this checkout" not in text


def test_a_release_that_does_not_run_is_red() -> None:
    crashed = {name: ["init crash", "right"] for name in cli.share_of(NAMES, "1/1")}
    text, red = joined([part("1/1", states=crashed)], 1)
    assert red and f"only 0 of {len(NAMES)} inputs are right with the release itself" in text


def test_the_inputs_of_one_test_file_may_be_few() -> None:
    assert not joined([part("1/1", NAMES[:5])], 1, all_files=False)[1]


def test_the_command_ends_with_1_for_a_missing_share(tmp_path: Path) -> None:
    (tmp_path / "share.json").write_text(json.dumps(part("1/2")), "utf-8")
    summary = tmp_path / "summary.md"
    argv = ["result", "--shares", "2", "--summary", str(summary), str(tmp_path / "share.json")]
    assert cli.main(argv) == 1
    assert "share 2/2 has no result" in summary.read_text("utf-8")
