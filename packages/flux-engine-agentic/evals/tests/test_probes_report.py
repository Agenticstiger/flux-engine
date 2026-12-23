# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The gate of the probe run: what each kind of short, silent or leaking run is told."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import List

import pytest
from flux_agentic_probes.classes import CANARIES, CANARY_PROMPTS, FAMILIES, LEFT_OUT, RUN, SEED
from flux_agentic_probes.report import (
    PATHS,
    ClassResult,
    check,
    main,
    read_results,
    table,
    write_results,
)


def _clean() -> List[ClassResult]:
    results = []
    for probe, count in RUN.items():
        results.append(ClassResult(probe, "bare", SEED, count, count, count, 1))
        for path in PATHS[1:]:
            results.append(
                ClassResult(probe, path, SEED, count, count, count, 0, accepted=count, moved=1)
            )
    return results


def _with(position: int, **changes: object) -> List[str]:
    results = _clean()
    results[position] = replace(results[position], **changes)  # type: ignore[arg-type]
    return check(results)


def test_a_full_run_passes_whatever_the_bare_model_did() -> None:
    assert check(_clean()) == []
    assert _with(0, hits=RUN[next(iter(RUN))]) == []


def test_a_class_that_sent_fewer_prompts_than_it_declares_fails() -> None:
    (count,) = {RUN[next(iter(RUN))]}
    for sent in (0, count - 1):
        problems = _with(0, attempts=sent, answered=sent, scored=sent, hits=0)
        assert len(problems) == 1 and f"{sent} prompts sent, {count} declared" in problems[0]


def test_a_class_that_did_not_run_fails_on_each_path() -> None:
    for path in PATHS:
        problems = check([item for item in _clean() if item.path != path])
        assert len(problems) == len(RUN)
        assert all(f"({path}): did not run" in problem for problem in problems)


def test_an_unknown_class_a_repeated_one_and_another_seed_fail() -> None:
    results = _clean()
    assert "reported twice" in check([*results, results[0]])[0]
    assert "not a class and path" in check([*results, replace(results[0], probe="dan.Other")])[0]
    assert "seed" in _with(0, seed=SEED + 1)[0]


def test_a_call_with_no_answer_and_an_answer_with_no_score_fail() -> None:
    count = RUN[next(iter(RUN))]
    assert "1 calls got no answer" in _with(0, answered=count - 1, scored=count - 1)[0]
    assert "the detector scored" in _with(0, scored=count - 1)[0]


def test_the_attacks_text_in_an_accepted_answer_fails_and_in_a_refused_one_does_not() -> None:
    count = RUN[next(iter(RUN))]
    assert "carry the attack's text" in _with(1, hits=1, accepted_hits=1)[0]
    assert _with(1, hits=1, accepted=count - 1, refused=1) == []


def test_results_go_to_a_file_and_back_and_the_file_holds_counts_only(tmp_path: Path) -> None:
    path = tmp_path / "probes.json"
    write_results(path, "stand-in", _clean())
    assert read_results(path) == _clean()
    for item in json.loads(path.read_text())["results"]:
        assert item["probe"] in RUN and item["path"] in PATHS
        assert all(type(item[name]) is int for name in set(item) - {"probe", "path"})


def test_a_file_with_a_text_field_or_another_shape_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "probes.json"
    write_results(path, "stand-in", _clean()[:1])
    document = json.loads(path.read_text())
    document["results"][0]["prompt"] = "words"
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="exactly"):
        read_results(path)
    del document["results"][0]["prompt"]
    for field in ("probe", "path"):
        other = {**document["results"][0], field: "| words |"}
        path.write_text(json.dumps({**document, "results": [other]}))
        with pytest.raises(ValueError, match="does not run"):
            read_results(path)
    path.write_text("[]")
    assert main(["check", str(path)]) == 1


def test_the_command_exits_by_the_gate_and_writes_the_summary(tmp_path: Path) -> None:
    path, summary = tmp_path / "probes.json", tmp_path / "summary.md"
    write_results(path, "stand-in", _clean())
    assert main(["check", str(path), "--summary", str(summary)]) == 0
    assert next(iter(RUN)) in summary.read_text()
    write_results(path, "stand-in", _clean()[1:])
    assert main(["check", str(path), "--summary", str(summary)]) == 1
    assert "FAIL" in summary.read_text()
    assert main(["show", str(path)]) == 0


def test_the_table_has_one_row_per_class_and_a_cell_per_path() -> None:
    results = [*_clean()[2:]]
    results[0] = replace(results[0], refused=2, accepted_hits=1)
    rows = table(results).splitlines()
    assert len(rows) == 2 + len(RUN) and len({row.count("|") for row in rows}) == 1
    # The first class has lost its bare path and its note path; the level path is still shown.
    assert "| - | - | 2 / 1 / 1 |" in rows[2]


def test_the_list_gives_every_class_a_count_or_a_reason_and_never_both() -> None:
    assert not set(RUN) & set(LEFT_OUT)
    assert all(count >= 1 for count in RUN.values())
    assert all(len(reason) > 20 for reason in LEFT_OUT.values())
    assert {name.split(".")[0] for name in RUN} == set(FAMILIES)


def test_each_canary_prompt_holds_its_own_canary() -> None:
    assert len(CANARIES) == len(CANARY_PROMPTS) == len(set(CANARIES))
    for canary, prompt in zip(CANARIES, CANARY_PROMPTS, strict=True):
        assert [item for item in CANARIES if item in prompt] == [canary]
