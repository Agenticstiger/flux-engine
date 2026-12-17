# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The nested-join check of a child's joined-row statistics: its verdicts and its running time.

A profiler leaves out a relationship whose keys strictly hold another's to the same parent, once the
child table holds joined-row statistics. The reader checks that for every relationship of such a
child. Here the check is held to the pairwise definition on a seeded corpus, to a handful of cases
worked out by hand, and to a time that grows in proportion to the number of relationships and not
with its square. Nothing here imports the engine.
"""

from __future__ import annotations

import itertools
import random
import time
from typing import Callable, List, Optional, Sequence, Tuple

import pytest

from flux_stats.errors import FluxError
from flux_stats.profile import RelationshipEntry, RelationshipRuleEntry, _check_joined_rows
from flux_stats.spelling import refuse

pytestmark = pytest.mark.unit

#: A rule over the joined rows; the check of nesting reads only that an entry holds one.
RULE = RelationshipRuleEntry(rule="blossom_follows_bud", statistics=())

Pair = Tuple[str, str]


def _entry(
    child: str, parent: str, pairs: Sequence[Pair], joined: bool = False
) -> RelationshipEntry:
    """A relationship of *child* to *parent* over *pairs* of (child column, parent column)."""
    return RelationshipEntry(
        parent_table=parent,
        parent_columns=tuple(p for _, p in pairs),
        child_table=child,
        child_columns=tuple(c for c, _ in pairs),
        statistics=(),
        name="bed" if joined else None,
        rules=(RULE,) if joined else (),
    )


def _pairwise_nested_join_check(relationships: Sequence[RelationshipEntry]) -> None:
    """The pairwise definition the fast check must agree with: every relationship against every other.

    This is the check as first written, kept here as the reference. For each relationship of a child
    that holds joined-row statistics, in order, it looks for the first other relationship of the same
    child and parent whose key pairs are a strict subset of its own.
    """
    joined = {entry.child_table for entry in relationships if entry.rules or entry.expressions}
    for index, entry in enumerate(relationships):
        if entry.child_table not in joined:
            continue
        pairs = set(zip(entry.child_columns, entry.parent_columns, strict=True))
        for other, inner in enumerate(relationships):
            if other == index:
                continue
            inner_pairs = set(zip(inner.child_columns, inner.parent_columns, strict=True))
            if (
                inner.child_table == entry.child_table
                and inner.parent_table == entry.parent_table
                and inner_pairs < pairs
            ):
                raise refuse(
                    f"profile.relationships[{index}]",
                    f"its keys hold those of relationships[{other}] to the same parent, "
                    "and a profiler leaves such a relationship out",
                )


def _verdict(check: Callable[[], None]) -> Optional[str]:
    """None when *check* accepts, else the text of its refusal."""
    try:
        check()
    except FluxError as refusal:
        return str(refusal)
    return None


def _real(relationships: Sequence[RelationshipEntry]) -> Optional[str]:
    return _verdict(lambda: _check_joined_rows(tuple(relationships), {}))


def _reference(relationships: Sequence[RelationshipEntry]) -> Optional[str]:
    return _verdict(lambda: _pairwise_nested_join_check(relationships))


def _says(index: int, other: int) -> str:
    return (
        f"profile.relationships[{index}]: its keys hold those of relationships[{other}] "
        "to the same parent, and a profiler leaves such a relationship out"
    )


# ---------------------------------------------------------------------------
# Cases worked out by hand
# ---------------------------------------------------------------------------

A = ("seed_id", "seed_id")
B = ("bed_id", "bed_id")
C = ("row_no", "row_no")
D = ("seed_id", "row_no")


def test_a_relationship_whose_keys_strictly_hold_another_s_is_refused() -> None:
    relationships = [_entry("sprout", "bed", [A], joined=True), _entry("sprout", "bed", [A, B])]
    refusal = _real(relationships)
    assert refusal is not None and _says(1, 0) in refusal
    assert refusal == _reference(relationships)


def test_equal_relationships_are_no_nesting() -> None:
    relationships = [
        _entry("sprout", "bed", [A, B], joined=True),
        _entry("sprout", "bed", [B, A]),
        _entry("sprout", "bed", [A, B]),
    ]
    assert _real(relationships) is None
    assert _reference(relationships) is None


def test_keys_of_another_parent_are_no_nesting() -> None:
    relationships = [
        _entry("sprout", "bed", [A], joined=True),
        _entry("sprout", "greenhouse", [A, B]),
    ]
    assert _real(relationships) is None
    assert _reference(relationships) is None


def test_keys_of_another_child_are_no_nesting() -> None:
    relationships = [_entry("sprout", "bed", [A], joined=True), _entry("seedling", "bed", [A, B])]
    assert _real(relationships) is None
    assert _reference(relationships) is None


def test_a_child_without_joined_row_statistics_is_not_checked() -> None:
    relationships = [
        _entry("sprout", "bed", [A]),
        _entry("sprout", "bed", [A, B]),
        _entry("seedling", "bed", [C], joined=True),
    ]
    assert _real(relationships) is None
    assert _reference(relationships) is None


def test_every_relationship_of_a_child_with_joined_row_statistics_is_weighed() -> None:
    # The larger relationship carries no statistics of its own and is still left out.
    relationships = [_entry("sprout", "bed", [A]), _entry("sprout", "bed", [A, B], joined=True)]
    refusal = _real(relationships)
    assert refusal is not None and _says(1, 0) in refusal


def test_the_smallest_relationship_and_the_smallest_other_are_named() -> None:
    relationships = [
        _entry("sprout", "bed", [A], joined=True),  # 0: holds nothing smaller
        _entry("sprout", "bed", [D, C]),  # 1: holds nothing smaller
        _entry("sprout", "bed", [A, B, C]),  # 2: holds 0 and 3; the first is named
        _entry("sprout", "bed", [B]),  # 3
        _entry("sprout", "bed", [A, B]),  # 4: holds 0 and 3
    ]
    refusal = _real(relationships)
    assert refusal is not None and _says(2, 0) in refusal
    assert refusal == _reference(relationships)


def test_a_duplicate_of_the_smaller_keys_names_the_first_of_them() -> None:
    relationships = [
        _entry("sprout", "bed", [A, C]),
        _entry("sprout", "bed", [B], joined=True),
        _entry("sprout", "bed", [B]),
        _entry("sprout", "bed", [A, B, C]),
    ]
    refusal = _real(relationships)
    assert refusal is not None and _says(3, 0) in refusal


def test_the_first_relationship_that_has_a_smaller_one_is_refused_not_the_biggest() -> None:
    relationships = [
        _entry("sprout", "bed", [A, B, C], joined=True),
        _entry("sprout", "bed", [A, B]),
        _entry("sprout", "bed", [A]),
    ]
    refusal = _real(relationships)
    assert refusal is not None and _says(0, 1) in refusal


def test_no_relationship_at_all_is_accepted() -> None:
    assert _real([]) is None


# ---------------------------------------------------------------------------
# The fast check against the pairwise definition
# ---------------------------------------------------------------------------

_CHILDREN = ("sprout", "seedling")
_PARENTS = ("bed", "greenhouse")
_PAIRS: Sequence[Pair] = (A, B, C, D, ("row_no", "bed_id"))


def _corpus_list(rng: random.Random) -> List[RelationshipEntry]:
    """0 to 12 relationships over two children and two parents, one to three key pairs each."""
    sources = {child: rng.random() < 0.6 for child in _CHILDREN}
    entries: List[RelationshipEntry] = []
    for child, parent in itertools.product(_CHILDREN, _PARENTS):
        for _ in range(rng.randint(0, 4)):
            pairs = [
                rng.choice(_PAIRS) for _ in range(rng.randint(0 if rng.random() < 0.05 else 1, 3))
            ]
            joined = sources[child] and rng.random() < 0.4
            entries.append(_entry(child, parent, pairs, joined=joined))
    rng.shuffle(entries)
    return entries[:12]


def _dense_list(rng: random.Random) -> List[RelationshipEntry]:
    """8 to 24 relationships of one child to one parent, over five pairs, so that many are nested."""
    entries = []
    for _ in range(rng.randint(8, 24)):
        pairs = rng.sample(_PAIRS, rng.randint(1, 4))
        entries.append(_entry("sprout", "bed", pairs, joined=rng.random() < 0.2))
    return entries


def test_the_check_agrees_with_the_pairwise_definition_on_a_seeded_corpus() -> None:
    rng = random.Random(20261217)
    verdicts = []
    for number in range(400):
        relationships = _corpus_list(rng) if number % 4 else _dense_list(rng)
        got = _real(relationships)
        assert got == _reference(relationships), number
        verdicts.append(got)
    # The corpus is no use if it only ever answers one way.
    assert sum(v is None for v in verdicts) >= 40
    assert sum(v is not None for v in verdicts) >= 150


# ---------------------------------------------------------------------------
# Time in proportion to the number of relationships
# ---------------------------------------------------------------------------


def _duplicates(count: int) -> List[RelationshipEntry]:
    """One relationship with joined-row statistics and *count* plain duplicates of its keys."""
    plain = _entry("sprout", "bed", [A, B])
    return [_entry("sprout", "bed", [A, B], joined=True), *([plain] * count)]


def _distinct(count: int) -> List[RelationshipEntry]:
    """*count* relationships over keys of one column each, all different, the first with statistics."""
    return [
        _entry("sprout", "bed", [(f"c{number}", f"p{number}")], joined=number == 0)
        for number in range(count)
    ]


def _cpu_seconds(call: Callable[[], object]) -> float:
    """The CPU time of one run of *call*, so a machine busy with other jobs does not move it."""
    started = time.process_time()
    call()
    return time.process_time() - started


def _least_cpu_seconds(calls: Sequence[Callable[[], object]], rounds: int = 5) -> List[float]:
    """The least CPU time of each of *calls* over *rounds* rounds, the calls taken in turn.

    The least of several rounds, so that a run which lost its core is not the one measured, and the
    calls in turn, so that a busy spell falls on all of them. A round in which a call took seconds is
    the last: a check that slow gains nothing from being repeated.
    """
    least = [float("inf")] * len(calls)
    for _ in range(rounds):
        slowest = 0.0
        for position, call in enumerate(calls):
            elapsed = _cpu_seconds(call)
            least[position] = min(least[position], elapsed)
            slowest = max(slowest, elapsed)
        if slowest > 2.0:
            break
    return least


#: Halfway on a log scale between 4, a check that does work in proportion to the number of
#: relationships when there are four times as many, and 16, one that compares every pair.
RATIO_LIMIT = 8.0


def _ratio(build: Callable[[int], List[RelationshipEntry]], small: int, large: int) -> float:
    few, many = tuple(build(small)), tuple(build(large))
    shorter, longer = _least_cpu_seconds(
        [lambda: _check_joined_rows(few, {}), lambda: _check_joined_rows(many, {})]
    )
    return longer / max(shorter, 1e-9)


def test_the_check_takes_time_in_proportion_to_the_number_of_duplicates() -> None:
    assert _ratio(_duplicates, 2000, 8000) < RATIO_LIMIT


def test_the_check_takes_time_in_proportion_to_the_number_of_distinct_relationships() -> None:
    assert _ratio(_distinct, 1000, 4000) < RATIO_LIMIT


class _Counted(tuple):  # type: ignore[type-arg]
    """A tuple of column names that counts how often it is read through."""

    reads = 0

    def __iter__(self):  # type: ignore[no-untyped-def]
        type(self).reads += 1
        return super().__iter__()


def test_the_keys_of_each_relationship_are_read_once() -> None:
    entries = _duplicates(300)
    counted = [
        RelationshipEntry(
            parent_table=entry.parent_table,
            parent_columns=entry.parent_columns,
            child_table=entry.child_table,
            child_columns=_Counted(entry.child_columns),
            statistics=(),
            name=entry.name,
            rules=entry.rules,
        )
        for entry in entries
    ]
    _Counted.reads = 0
    _check_joined_rows(tuple(counted), {})
    assert _Counted.reads <= len(counted)
