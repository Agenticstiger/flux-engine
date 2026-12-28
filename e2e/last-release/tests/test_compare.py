# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The comparison on made-up results: what is a difference, what a change note covers, and what is chance."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from flux_last_release import compare
from flux_last_release.compare import Change, Finding

ROOT = Path(__file__).resolve().parents[1]
FINE = {"exit": 0, "code": None, "error": ""}
RULE = "rule loan.q1_fee: 12 of 40 (30.00%) of the rows it covers hold it, outside what the rule allows"
OTHER = RULE.replace("q1", "q2")


def failed(*lines: str, code: Any = None) -> Dict[str, Any]:
    return {"exit": 1, "code": code, "error": "\n".join(lines)}


def result(**given: Any) -> Dict[str, Any]:
    right = {"init": FINE, "bundle": "b", "run": FINE, "plan_digest": "p", "run_digest": "r"}
    return {**right, "verify": FINE, **given}


def kinds(old: Dict[str, Any], new: Dict[str, Any]) -> List[Tuple[str, bool]]:
    return [(one.kind, one.drawn) for one in compare.findings("case", old, new)]


def test_two_right_results_show_nothing() -> None:
    assert kinds(result(), result(verify_release=FINE)) == []


def test_a_run_of_the_release_that_fails_now_counts_at_once_and_is_said_once() -> None:
    new = result(verify=failed(RULE), verify_release=failed(RULE))
    assert kinds(result(), new) == [("release-run", False)]


def test_a_line_that_fails_only_in_the_run_of_this_checkout_is_said_beside_the_others() -> None:
    new = result(verify=failed(RULE, OTHER), verify_release=failed(RULE), plan_digest="q")
    assert kinds(result(), new) == [("release-run", False), ("digest", False), ("verify", False)]


def test_a_new_failing_line_is_found_on_a_run_that_failed_before() -> None:
    """Its counts do not matter. A number in a name does, and so does the table above an indented line."""
    old = result(verify=failed(RULE))
    again = failed(RULE.replace("12", "13"), code="FLX-2124")
    assert kinds(old, result(verify=again, verify_release=again)) == []
    more = failed(OTHER, RULE)
    (found,) = compare.findings("case", old, result(verify=more, verify_release=more))
    assert found.kind == "release-run" and "q2_fee" in found.said
    one = failed("loan: check failed", "  mean of fee")
    two = failed("loan: check failed", "  mean of fee", "visit: check failed", "  mean of fee")
    (found,) = compare.findings("case", result(verify=one), result(verify=two, verify_release=two))
    assert found.said == "visit: check failed mean of fee"


def test_another_digest_of_the_same_bundle_counts_and_one_of_another_bundle_does_not() -> None:
    assert kinds(result(), result(run_digest="s")) == [("digest", False)]
    assert kinds(result(), result(bundle="c", plan_digest="q", run_digest="s")) == []


def test_only_rows_that_were_drawn_anew_leave_room_for_chance() -> None:
    assert kinds(result(), {"init": failed("no", code="FLX-3125")}) == [("init", False)]
    refused = {"init": FINE, "run": failed("no", code="FLX-3403")}
    assert kinds(result(), {**refused, "bundle": "b"}) == [("run", False)]
    assert kinds(result(), {**refused, "bundle": "c"}) == [("run", True)]
    anew = result(bundle="c", run_digest="s", verify=failed(RULE))
    assert kinds(result(), anew) == [("verify", True)]


SLOW = {"exit": compare.TIMEOUT, "code": None, "error": "no answer in 360 s"}


def test_a_step_that_does_not_end_in_time_is_named_and_no_difference() -> None:
    assert kinds(result(), {"init": SLOW}) == []
    assert kinds(result(), result(verify=SLOW)) == []
    assert kinds(result(), result(verify_release=SLOW)) == []
    assert compare.unfinished(result(verify=SLOW, verify_release=SLOW)) == [
        "verify",
        "verify_release",
    ]
    assert compare.unfinished(result()) == []


def test_what_was_made_before_a_step_did_not_end_is_still_compared() -> None:
    assert kinds(result(), result(verify=SLOW, run_digest="s")) == [("digest", False)]
    # What verify says of the release's run is a difference, whether or not it ends on the new one.
    late = result(verify=SLOW, verify_release=failed(RULE))
    assert kinds(result(), late) == [("release-run", False)]
    # The new run fails verify, and only the look at the release's run did not end.
    assert kinds(result(), result(verify=failed(RULE), verify_release=SLOW)) == [("verify", False)]
    # Of a release's run its own verify did not finish, nobody knows what it would have said.
    assert kinds(result(verify=SLOW), result(verify_release=failed(RULE))) == []


def test_what_the_release_did_before_it_ran_out_of_time_counts() -> None:
    refused = {"init": failed("no", code="FLX-3125")}
    for late in (result(verify=SLOW), {"init": FINE, "run": SLOW, "bundle": "b"}):
        assert kinds(late, refused) == [("init", False)]
    stopped = {"init": FINE, "run": failed("no", code="FLX-3403"), "bundle": "b"}
    assert kinds(result(verify=SLOW), stopped) == [("run", False)]
    # The step it did not end says nothing, and neither does one after it.
    assert kinds({"init": FINE, "run": SLOW, "bundle": "b"}, stopped) == []
    assert kinds(result(verify=SLOW), result(verify=failed(RULE))) == []


@pytest.mark.parametrize(
    ("again", "unjudged"),
    [
        ([("right", "verify timeout"), ("run timeout", "right")], True),
        ([("right", "verify timeout"), ("verify 1", "right")], True),
        # One seed ended with both engines, and it differs again.
        ([("right", "verify timeout"), ("right", "verify 1")], False),
        ([("verify 1", "right"), ("verify 1", "right")], False),
    ],
)
def test_a_finding_whose_other_seeds_did_not_end_is_named_and_fails_nothing(
    again: Any, unjudged: bool
) -> None:
    drawn = Finding("a1", "verify", RULE, True)
    held = compare.judged([drawn], [], {"a1": again})
    assert held.unjudged == ((drawn,) if unjudged else ()) and held.red is not unjudged
    if unjudged:
        assert "nobody knows whether by chance" in _summary(held)


def test_an_entry_is_only_named_while_an_input_did_not_end() -> None:
    change = Change("rule loan", "changes/fee.md", "why")
    held = compare.judged([], [change], {}, all_ended=False)
    assert held.unsure == (change,) and not held.red and "They may be old" in _summary(held)


def test_an_input_that_was_not_right_before_is_no_finding() -> None:
    assert kinds({"init": failed("no")}, result(verify=failed(RULE))) == []


@pytest.mark.parametrize(
    ("again", "chance"),
    [
        ([("right", "right"), ("right", "verify 1")], True),
        ([("right", "verify 1"), ("right", "run 1")], False),
        # A seed with which the release is not right says nothing.
        ([("verify 1", "right"), ("run 1", "right")], False),
        ([], False),
    ],
)
def test_chance_is_an_input_that_is_right_again_with_another_seed(again: Any, chance: bool) -> None:
    drawn = Finding("a", "verify", RULE, True)
    held = compare.judged([drawn], [], {"a": again})
    assert held.by_chance == ((drawn,) if chance else ()) and held.red is not chance
    # The same finding about the same rows is never chance.
    assert compare.judged([Finding("a", "verify", RULE)], [], {"a": again}).red


def test_a_wanted_change_is_copied_from_the_result_and_named_with_its_note() -> None:
    found = Finding("a", "release-run", RULE)
    change = Change(found.text, "changes/fee.md", "The fee is held to its limit.")
    wider = Change("rule loan", "changes/loan.md", "Another note about the same line.")
    held = compare.judged([found], [change, wider], {})
    assert not held.red and held.wanted == ((change, (found,)),) and held.stale == ()


def test_a_stale_entry_is_red_when_every_input_was_compared() -> None:
    change = Change("rule loan", "changes/fee.md", "why")
    assert compare.judged([], [change], {}).stale == (change,)
    assert compare.judged([], [change], {}).red
    assert not compare.judged([], [change], {}, every_input=False).red


def test_an_entry_names_a_note_that_exists(tmp_path: Path) -> None:
    (tmp_path / "changes").mkdir()
    (tmp_path / "changes" / "fee.md").write_text("### Fixed\n", "utf-8")
    (tmp_path / "CHANGELOG.md").write_text("## 0.22.0 - 2027-01-10\n", "utf-8")
    listed = tmp_path / "list.toml"

    def read(note: str, why: str = "why") -> Any:
        listed.write_text(f'[[change]]\nsays = "x"\nnote = "{note}"\nwhy = "{why}"\n', "utf-8")
        return compare.changes(listed, tmp_path)

    assert [one.note for one in read("changes/fee.md")] == ["changes/fee.md"]
    assert len(read("CHANGELOG.md#0.22.0")) == 1
    for note, why in (
        ("changes/gone.md", "why"),
        ("CHANGELOG.md#0.23.0", "why"),
        ("CHANGELOG.md#0.22", "why"),
        ("changes/fee.md", " "),
    ):
        with pytest.raises(ValueError):
            read(note, why)


def test_the_committed_list_can_be_read() -> None:
    compare.changes(ROOT / "changed_on_purpose.toml", ROOT.parents[1])


def _summary(verdict: compare.Verdict, **given: Any) -> str:
    options: Dict[str, Any] = {
        "release": "0.21.0",
        "newest": None,
        "lost": [],
        "skipped": {},
        "unended": {},
    }
    tests = {"a1": "tests/author/test_x.py::test_y", "b2": "tests/cli/test_z.py::test_slow"}
    return compare.summary(verdict, {("right", "right"): 3}, tests, **{**options, **given})


def test_the_first_lines_name_an_old_pin_and_the_inputs_that_fail() -> None:
    verdict = compare.judged([Finding("a1", "release-run", RULE)], [], {})
    text = _summary(
        verdict, newest="0.22.0", skipped={"an overlay": 2}, unended={"b2": "run of the release"}
    )
    first, _, second, _, third, fourth, *_ = text.splitlines()
    assert "0.22.0" in first and "0.21.0" in first
    assert "1 input differs from 0.21.0" in second
    assert "release-run" in third and "tests/author/test_x.py::test_y" in fourth
    assert "2 calls of init with an overlay" in text and "run of the release: `b2`" in text
    assert "test_slow" in text


def test_the_summary_says_when_pypi_was_not_read_and_when_inputs_were_lost() -> None:
    clean = compare.judged([], [], {})
    assert "is right with this checkout" in _summary(clean)
    assert _summary(clean, newest="").startswith("PyPI could not be read")
    lost = _summary(clean, lost=["tests/author/test_x.py cannot be collected"])
    assert "cannot be collected" in lost and "is right with this checkout" not in lost
