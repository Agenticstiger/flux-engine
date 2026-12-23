# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The ``identifiers`` key: which columns follow their contract's format, and by what shares."""

from __future__ import annotations

import itertools
import json
import random
import re
import time
from fractions import Fraction
from typing import Any, Dict, Iterator, List

import pytest
import yaml

from flux_engine.core.errors import FluxError
from flux_engine.seam.identifiers import (
    bound_into_h,
    format_expression,
    identifier_entries_of,
    patterns_of,
    read_identifiers_block,
)
from flux_engine.seam.resolve import FLX_3105

pytestmark = pytest.mark.unit

FORMAT: List[Dict[str, Any]] = [
    {"prefixes": ["MSC", "TWR"], "mask": "99999"},
    {"prefixes": ["LEGACY-"], "mask": "A9-99AA"},
]
SHARES = {"MSC99999": "0.6", "TWR99999": "0.3", "LEG\\ACY-A9-99AA": "0.1"}
EXPOSE = {
    "exposeId": "towers",
    "contract": {
        "schema": [
            {"name": "tower_id", "type": "STRING", "identifierFormat": FORMAT},
            {"name": "bay", "type": "STRING", "identifierFormat": [{"mask": "A9"}]},
            {"name": "city", "type": "STRING"},
        ]
    },
}


def _patterns(declared: Any) -> Any:
    return patterns_of(declared, where="format", code=FLX_3105)


def _entries(listed: Any) -> Any:
    return identifier_entries_of(listed, EXPOSE, where="identifiers['towers']", code=FLX_3105)


# --- patterns -----------------------------------------------------------------------------------


def test_a_format_expands_to_one_pattern_per_prefix_in_order() -> None:
    assert [(p.label, p.capacity) for p in _patterns(FORMAT)] == [
        ("MSC99999", 10**5),
        ("TWR99999", 10**5),
        ("LEG\\ACY-A9-99AA", 26 * 10 * 100 * 26 * 26),
    ]


@pytest.mark.parametrize(
    ("prefix", "mask", "label"),
    [
        ("A1", "999", "\\A1999"),
        ("9X", "A", "\\9\\XA"),
        ("a\\b", "9", "a\\\\b9"),
        ("", "\\A9", "\\A9"),
        ("LOC ", "9.9", "LOC 9.9"),
    ],
)
def test_a_label_is_the_mask_of_the_whole_value(prefix: str, mask: str, label: str) -> None:
    (pattern,) = _patterns([{"prefixes": [prefix], "mask": mask}])
    assert pattern.label == label
    (read_back,) = _patterns([{"mask": label}])
    assert read_back.symbols == pattern.symbols


def test_a_value_counts_through_the_mask_with_the_last_symbol_least_significant() -> None:
    (pattern,) = _patterns([{"prefixes": ["K"], "mask": "A9X"}])
    assert [pattern.text(v) for v in (0, 9, 10, 35, 36, 360)] == [
        "KA00",
        "KA09",
        "KA0A",
        "KA0Z",
        "KA10",
        "KB00",
    ]
    assert pattern.text(pattern.capacity - 1) == "KZ9Z"
    with pytest.raises(ValueError):
        pattern.text(pattern.capacity)


@pytest.mark.parametrize(
    ("declared", "said"),
    [
        ([], "non-empty list"),
        ("999", "non-empty list"),
        ([{"prefixes": ["A"]}], "mask"),
        ([{"mask": ""}], "1 to 64"),
        ([{"mask": "9" * 65}], "1 to 64"),
        ([{"mask": "abc"}], "no symbol"),
        ([{"mask": "\\9\\A"}], "no symbol"),
        ([{"mask": "9\\"}], "ends in a backslash"),
        ([{"mask": "9\n"}], "printable ASCII"),
        ([{"prefixes": ["é"], "mask": "9"}], "printable ASCII"),
        ([{"prefixes": [], "mask": "9"}], "prefixes is a list"),
        ([{"prefixes": "AB", "mask": "9"}], "prefixes is a list"),
        ([{"prefixes": ["A" * 257], "mask": "9"}], "at most 256"),
        ([{"mask": "9", "repeat": 3}], "mapping of mask"),
        ([{"prefixes": [str(n) + "-" for n in range(1025)], "mask": "9"}], "more than 1024"),
        ([{"prefixes": ["A", "A"], "mask": "9"}], "share a value"),
        ([{"prefixes": ["A"], "mask": "99"}, {"mask": "X9X"}], "share a value"),
        ([{"prefixes": ["7"], "mask": "9"}, {"mask": "99"}], "share a value"),
    ],
)
def test_a_format_that_cannot_be_read_is_refused(declared: Any, said: str) -> None:
    with pytest.raises(FluxError, match=re.escape(said)) as refused:
        _patterns(declared)
    assert refused.value.code.code == "FLX-3105"


class _Counted(List[str]):
    """A list that counts the items read from it, by position or by a walk."""

    read = 0

    def __getitem__(self, index: Any) -> Any:
        self.read += 1
        return super().__getitem__(index)

    def __iter__(self) -> Iterator[str]:
        for item in super().__iter__():
            self.read += 1
            yield item


def test_a_list_of_too_many_prefixes_is_refused_by_its_length_alone() -> None:
    """A list far over the limit was checked, escaped and expanded in full before its refusal."""
    prefixes = _Counted([f"{number:06d}-" for number in range(100_000)])
    with pytest.raises(FluxError, match="expands to more than 1024 patterns"):
        _patterns([{"prefixes": prefixes, "mask": "9"}])
    assert prefixes.read == 0
    allowed = _Counted(prefixes[:1024])
    assert len(_patterns([{"prefixes": allowed, "mask": "9"}])) == 1024
    assert allowed.read >= 1024  # the count sees a walk


def test_patterns_of_one_length_that_differ_at_one_place_do_not_overlap() -> None:
    assert (
        len(_patterns([{"prefixes": ["A"], "mask": "99"}, {"prefixes": ["B"], "mask": "XX"}])) == 2
    )


def test_the_overlap_check_agrees_with_comparing_every_two_patterns() -> None:
    drawn = random.Random(7)
    masks = ["".join(drawn.choices("9AXab17", k=drawn.randint(1, 3))) for _ in range(6_000)]
    held = [mask for mask in masks if set(mask) & set("9AX")]
    seen = set()
    for start in range(0, len(held) - 4, 4):
        some = [_patterns([{"mask": mask}])[0] for mask in held[start : start + 4]]
        shared = any(
            len(a.symbols) == len(b.symbols)
            and all(set(x) & set(y) for x, y in zip(a.symbols, b.symbols, strict=True))
            for a, b in itertools.combinations(some, 2)
        )
        seen.add(shared)
        try:
            _patterns([{"mask": mask} for mask in held[start : start + 4]])
        except FluxError:
            assert shared, held[start : start + 4]
        else:
            assert not shared, held[start : start + 4]
    assert seen == {True, False}


def test_the_largest_format_is_read_without_comparing_every_two_patterns() -> None:
    """1,024 prefixes that differ in their last places alone took over ten seconds pair by pair."""
    prefixes = ["Q" * 252 + f"{number:04d}" for number in range(1024)]
    started = time.process_time()
    assert len(_patterns([{"prefixes": prefixes, "mask": "9" * 64}])) == 1024
    assert time.process_time() - started < 3


# --- the expression -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "held"),
    [
        ("MSC00042", True),
        ("LEGACY-Q7-01ZZ", True),
        ("MSC0004", False),
        ("MSC000421", False),
        ("msc00042", False),
        ("MSC00042\n", False),
        (" MSC00042", False),
        ("MSC0004\u0662", False),  # an Arabic-Indic digit is no `9`
        ("LEGACY-Q7-01ZZTWR00001", False),
    ],
)
def test_the_expression_holds_a_value_whole(value: str, held: bool) -> None:
    assert bool(format_expression(_patterns(FORMAT)).fullmatch(value)) is held


def test_every_metacharacter_of_a_format_is_a_literal() -> None:
    marks = ".^$*+?{}[]|()#&-~ /\"'`<>=!@%,;:_\\"
    (pattern,) = _patterns([{"prefixes": [marks], "mask": "9"}])
    expression = format_expression((pattern,))
    assert expression.fullmatch(marks + "7")
    assert not expression.fullmatch(marks[1:] + "77")
    assert expression.groups == 0


def test_the_expression_repeats_nothing_so_it_cannot_backtrack() -> None:
    parser = re._parser
    declared = [{"prefixes": ["+*?{2}", "(a|b)*"], "mask": "X9A" * 20}]
    kinds = set()

    def walk(items: Any) -> None:
        for kind, argument in items:
            kinds.add(str(kind))
            if str(kind) == "BRANCH":
                for branch in argument[1]:
                    walk(branch)

    walk(parser.parse(format_expression(_patterns(declared)).pattern))
    assert kinds <= {"BRANCH", "LITERAL", "IN"}


# --- entries ------------------------------------------------------------------------------------


def test_an_entry_holds_each_patterns_share_in_the_formats_order() -> None:
    (entry,) = _entries({"tower_id": {"shares": dict(reversed(SHARES.items()))}})
    assert entry.shares == (Fraction(3, 5), Fraction(3, 10), Fraction(1, 10))


def test_a_format_with_one_pattern_may_leave_its_share_out() -> None:
    (entry,) = _entries({"bay": {}})
    assert entry.shares == (Fraction(1),)


def test_what_h_binds_is_read_back_and_spells_a_share_one_way() -> None:
    short = _entries({"tower_id": {"shares": SHARES}, "bay": {}})
    padded = {label: share + "00" for label, share in SHARES.items()}
    long = _entries({"tower_id": {"shares": padded}, "bay": {"shares": {"A9": 1}}})
    member = bound_into_h(short)
    assert member == bound_into_h(long)
    assert member == {"bay": {"shares": {"A9": "1"}}, "tower_id": {"shares": SHARES}}
    assert _entries(member) == short
    assert bound_into_h(()) is None


@pytest.mark.parametrize(
    ("listed", "said"),
    [
        ({"height": {}}, "no column of the expose"),
        ({"city": {}}, "declares no identifierFormat"),
        ({"tower_id": {}}, "is missing"),
        ({"tower_id": {"shares": ["0.6"]}}, "mapping of pattern labels"),
        ({"tower_id": {"shares": {**SHARES, "ZZZ99": "0"}}}, "no pattern of the column"),
        ({"tower_id": {"shares": {"MSC99999": "1"}}}, "no share"),
        ({"bay": {"shares": {99999: "1"}}}, "names '99999' without quotes"),
        ({"tower_id": {"shares": {**SHARES, "MSC99999": "0.61"}}}, "exactly 1"),
        ({"tower_id": {"shares": {**SHARES, "MSC99999": 0.6}}}, "exact decimal"),
        ({"tower_id": {"shares": {**SHARES, "MSC99999": "-0.6"}}}, "exact decimal"),
        ({"tower_id": {"shares": {**SHARES, "MSC99999": "1.5"}}}, "exact decimal"),
        ({"tower_id": {"shares": {**SHARES, "MSC99999": "6e-1"}}}, "exact decimal"),
        ({"tower_id": {"shares": {**SHARES, "MSC99999": True}}}, "exact decimal"),
        ({"bay": {"prefixFrom": "region.code"}}, "prefixFrom, which this version"),
        ({"bay": {"prefixMap": {}}}, "prefixMap, which this version"),
        ({"bay": {"share": "1"}}, "an entry carries shares"),
    ],
)
def test_an_entry_the_format_does_not_carry_is_refused(listed: Any, said: str) -> None:
    with pytest.raises(FluxError, match=re.escape(said)) as refused:
        _entries(listed)
    assert refused.value.code.code == "FLX-3105"


def test_an_unescaped_label_is_refused_with_the_labels_to_copy() -> None:
    unescaped = {"MSC99999": "0.6", "TWR99999": "0.3", "LEGACY-A9-99AA": "0.1"}
    with pytest.raises(FluxError) as refused:
        _entries({"tower_id": {"shares": unescaped}})
    said = str(refused.value)
    assert "names 'LEGACY-A9-99AA', which is no pattern" in said
    assert "its labels are `MSC99999`, `TWR99999`, `LEG\\ACY-A9-99AA` (a backslash" in said


def test_a_label_reads_alike_from_yaml_and_from_json() -> None:
    """The spellings docs/how-to/write-a-bundle-from-a-profile.md gives for one label."""
    label = "LEG\\ACY-A9-99AA"
    assert yaml.safe_load("{'LEG\\ACY-A9-99AA': '0.1'}") == {label: "0.1"}
    assert yaml.safe_load('{"LEG\\\\ACY-A9-99AA": "0.1"}') == {label: "0.1"}
    assert json.loads('{"LEG\\\\ACY-A9-99AA": "0.1"}') == {label: "0.1"}


@pytest.mark.parametrize(
    ("block", "said"),
    [
        ([], "mapping of exposeIds"),
        ({"masts": {"tower_id": {}}}, "does not emit"),
        ({"towers": {}}, "one column or more"),
        ({"towers": ["tower_id"]}, "one column or more"),
        ({"towers": {"tower_id": "0.6"}}, "mapping that may hold shares"),
        ({"towers": {"caf\u00e9": {}, "cafe\u0301": {}}}, "twice"),
    ],
)
def test_a_malformed_block_is_refused(block: Any, said: str) -> None:
    with pytest.raises(FluxError, match=re.escape(said)) as refused:
        read_identifiers_block(
            block, emits=frozenset({"towers"}), where="identifiers", code=FLX_3105
        )
    assert refused.value.code.code == "FLX-3105"
