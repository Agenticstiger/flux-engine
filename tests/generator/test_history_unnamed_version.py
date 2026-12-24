# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A read of a history says which version it means, or reads what every version holds (ADR 0017 section 8).

A link into a history names an entity, and the entity has several versions. Without an ``asOf`` entry
the run reads the version the key picked, and a reader of the written rows cannot tell which one that
was. So a ``within`` date over such a link, and a rule that goes on through the history's own foreign
key, are refused where the versions can differ in what is read, and only there. Two reads take the
picked version whatever an entry says, the lifetime of a parent that is a history and the column a
linked ``given`` names, so they are refused there with an entry too.
"""

from __future__ import annotations

from typing import Any, Collection, Dict, List, Mapping, Optional, Sequence, Tuple

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.generator.dates import Duration, WithinLevel
from flux_engine.generator.history import HistoryBinding
from flux_engine.generator.rows import GeneratorPlan
from flux_engine.seam.asof import AsOfEntry
from flux_engine.seam.counts import ChildShape
from flux_engine.seam.dates import Histogram as Days
from flux_engine.seam.history import Histogram, HistoryEntry, HistoryTracked
from flux_engine.seam.links import LinkEntry

from ._history_plans import plans_of
from .test_history_asof import rows_of
from .test_history_layout import _column, _expose, _primary, _rel

pytestmark = pytest.mark.unit

EMIT = "tier_version"
ENTITIES = 12
ROWS = 36
DAYS = {"range": {"min": "2023-01-01", "max": "2025-12-31"}}
NUMBERS = {"range": {"min": "1", "max": "9999"}}
SEVERAL = ChildShape("levels", ("1", "2", "4"), ("0.3", "0.4", "0.3"))
ASOF = AsOfEntry("visit", "tier", "visited_on")
#: A visit copies the desk's code through the tier the visit names.
DESK_CODE = {
    "id": "desk_copy",
    "language": "flux-expr/2",
    "derive": "code",
    "expr": "tier.desk.code",
}


def _contract(
    version_rules: Sequence[Mapping[str, Any]],
    key: Sequence[str],
    unique: Optional[str],
    stated: Optional[Mapping[str, Any]],
) -> Dict[str, Any]:
    """Members of a gym, their tier with its versions and the desk it is held at, and their visits."""
    window = [
        {"name": name, "type": "time", "typeParams": {"validityParams": {side: True}}}
        for name, side in (("valid_from", "isStart"), ("valid_to", "isEnd"))
    ]
    version = _expose(
        EMIT,
        [
            _column("version_id", "INT"),
            _column("sub_id", "INT"),
            _column("tier", "STRING", False),
            _column("hall", "STRING", False),
            _column("desk_id", "INT", False),
            _column("joined_on", "DATE", False),
            _column("left_on", "DATE", False),
            _column("valid_from", "DATE"),
            _column("valid_to", "DATE", False),
        ],
        {
            "entities": [
                {"name": "version", "type": "primary", "expr": "version_id"},
                {"name": "tier", "type": "natural", "expr": "sub_id"},
                *([{"name": "held", "type": "unique", "expr": unique}] if unique else []),
            ],
            "dimensions": window,
            "relationships": [_rel("desk", "desk", ["desk_id"], ["desk_id"])],
        },
    )
    version["contract"]["invariants"] = [dict(rule) for rule in version_rules]
    visit = _expose(
        "visit",
        [
            _column("visit_id", "INT"),
            _column("tier_ref", "DATE" if key[0].startswith("valid_") else "INT", False),
            _column("tier_from", "DATE", False),
            _column("pass_ref", "INT", False),
            _column("front_id", "INT", False),
            _column("visited_on", "DATE"),
            _column("paid_on", "DATE", False),
            _column("code", "INT", False),
        ],
        {
            **_primary("visit", "visit_id"),
            "relationships": [
                _rel("tier", EMIT, ["tier_ref", "tier_from"][: len(key)], list(key)),
                # the plan lays the entity's column out by itself only where a link names it alone
                _rel("pass", EMIT, ["pass_ref"], ["sub_id"]),
                _rel("front", "desk", ["front_id"], ["desk_id"]),
            ],
        },
    )
    if stated is not None:
        visit["contract"]["invariants"] = [{"id": "stated", **stated}]
    desk = _expose(
        "desk",
        [
            _column("desk_id", "INT"),
            _column("code", "INT"),
            _column("opened_on", "DATE"),
            _column("shut_on", "DATE", False),
        ],
        _primary("desk", "desk_id"),
    )
    return {
        "fluidVersion": "0.7.7",
        "kind": "DataProduct",
        "id": "test.history.unnamed",
        "exposes": [desk, version, visit],
    }


def _plans(
    *,
    rules: Sequence[Mapping[str, Any]] = (),
    within: Optional[Tuple[Tuple[str, ...], str, Optional[str]]] = None,
    version_rules: Sequence[Mapping[str, Any]] = (),
    carry: Optional[str] = None,
    nulls: Optional[str] = None,
    condition: Optional[str] = None,
    duration: bool = False,
    asof: Sequence[AsOfEntry] = (),
    versions: ChildShape = SEVERAL,
    rows: int = ROWS,
    key: Sequence[str] = ("sub_id",),
    unique: Optional[str] = None,
    asof_links: Optional[Collection[Tuple[str, str]]] = frozenset(),
    stated: Optional[Mapping[str, Any]] = None,
    desk_rules: Sequence[Mapping[str, Any]] = (),
) -> Dict[str, GeneratorPlan]:
    moves = {"a": (("b", "1"),), "b": (("a", "1"),)}
    entry = HistoryEntry(
        emit=EMIT,
        entities=ENTITIES,
        length=Histogram(("30", "90", "200"), ("0.5", "0.5")),
        until="2025-12-31",
        versions=versions,
        tracked=(HistoryTracked("tier", tuple(moves.items())),),
    )
    levels: Tuple[WithinLevel, ...] = ()
    if within is not None:
        path, start, end = within
        levels = (WithinLevel("paid_on", "DATE", path, start, end, "DATE"),)

    def of(expose_id: str) -> Dict[str, Any]:
        found: Dict[str, Any] = {"history_emits": (EMIT,)}
        if expose_id == EMIT:
            found["history"] = (entry,)
            if carry is not None:
                rule = {"id": "ends", "language": "flux-expr/3", "derive": "left_on", "expr": carry}
                found["flux_rules"] = [rule]
            if nulls is not None:
                found["null_fractions"] = {"left_on": nulls}
            if condition is not None:
                found["links"] = (LinkEntry(EMIT, "desk", when=condition),)
            if duration:
                drawn = Days(("30", "900"), ("1",))
                found["duration"] = Duration("joined_on", "left_on", "DATE", drawn, "kept")
        if expose_id == "desk":
            found["flux_rules"] = list(desk_rules) or None
        if expose_id == "visit":
            found.update(asof=tuple(asof), flux_rules=list(rules) or None, within=levels)
            found["windowed"] = True
        return found

    levels_of = {"levels": {"a": "0.5", "b": "0.5"}}
    declared: Dict[str, Tuple[Dict[str, Any], int]] = {
        "desk": ({"code": NUMBERS, "opened_on": DAYS, "shut_on": DAYS}, ROWS),
        EMIT: (
            {
                "tier": levels_of,
                "hall": {"levels": {"n": "0.5", "s": "0.5"}},
                "joined_on": DAYS,
                "left_on": DAYS if nulls is None else {**DAYS, "nullFraction": nulls},
            },
            rows,
        ),
        "visit": (
            {"visited_on": DAYS, "paid_on": DAYS, "code": NUMBERS}
            | ({"tier_from": DAYS} if len(key) == 1 else {}),
            60,
        ),
    }
    return plans_of(
        _contract(version_rules, key, unique, stated),
        declared,
        {EMIT: HistoryBinding(entry, ENTITIES, "valid_from", "valid_to")},
        emit=EMIT,
        rules_for=of,
        asof_links=asof_links,
    )


def _refused(**how: Any) -> str:
    with pytest.raises(FluxError) as caught:
        _plans(**how)
    assert caught.value.code.code == "FLX-6106", str(caught.value)
    text = str(caught.value)
    assert "asOf" in text and "visit.tier" in text
    return text


LIFE = (("tier",), "joined_on", "left_on")
OPENS = {"id": "opens", "derive": "joined_on", "expr": "valid_from"}
BY_TIER = {"id": "opens", "derive": "joined_on", "expr": "desk.opened_on", "when": "tier = 'a'"}

ENDS = {"id": "ends", "derive": "left_on", "expr": "ADD_DAYS(joined_on, 90)"}
CLOSES = {
    "id": "ends",
    "derive": "left_on",
    "expr": "ADD_DAYS(desk.opened_on, 90)",
    "mustBeLessOrEqualTo": ROWS,
    "unit": "rows",
}
BY_START = {"id": "ends", "dependency": {"from": ["joined_on"], "to": ["left_on"]}}

#: What the versions of one tier can differ in, and the words the refusal says it with.
DIFFERS: List[Any] = [
    pytest.param({"within": LIFE, "duration": True}, "left_on", id="within-a-drawn-end"),
    pytest.param({"within": LIFE, "version_rules": [OPENS]}, "joined_on", id="within-its-window"),
    pytest.param({"within": LIFE, "version_rules": [BY_TIER]}, "joined_on", id="within-some-rows"),
    pytest.param(
        {"within": (("tier",), "valid_from", "valid_to")}, "valid_from", id="within-the-validity"
    ),
    pytest.param(
        {"within": LIFE, "carry": "COALESCE(ADD_DAYS(previous.left_on, 1), joined_on)"},
        "left_on",
        id="within-an-end-that-moves-on",
    ),
    pytest.param(
        {"within": LIFE, "carry": "COALESCE(previous.left_on, valid_to)"},
        "left_on",
        id="within-an-end-kept-once-a-version-has-one",
    ),
    pytest.param(
        {"within": LIFE, "carry": "COALESCE(previous.left_on, valid_from, previous.valid_to)"},
        "left_on",
        id="within-an-end-kept-from-a-version",
    ),
    pytest.param(
        {"within": LIFE, "version_rules": [CLOSES], "nulls": "0.3"},
        "left_on",
        id="within-an-end-with-its-own-nulls",
    ),
    pytest.param(
        {
            "within": LIFE,
            "version_rules": [
                {"id": "opens", "derive": "joined_on", "expr": "desk.opened_on"},
                BY_START,
            ],
        },
        "left_on",
        id="within-an-end-by-a-start-that-can-be-null",
    ),
    pytest.param(
        {"within": (("tier", "desk"), "opened_on", "shut_on"), "condition": "tier = 'a'"},
        "desk_id",
        id="within-a-desk-a-condition-switches",
    ),
    pytest.param(
        {"rules": [DESK_CODE], "condition": "tier = 'a'"}, "desk_id", id="rule-through-a-condition"
    ),
    pytest.param(
        {"rules": [DESK_CODE], "condition": "hall = 'n'"}, "desk_id", id="rule-picked-per-version"
    ),
]


@pytest.mark.parametrize(("how", "column"), DIFFERS)
def test_what_the_versions_can_differ_in_needs_an_asof_entry(
    how: Dict[str, Any], column: str
) -> None:
    text = _refused(**how)
    assert repr(column) in text and repr(EMIT) in text
    # an entity's key that the contract calls unique as well still names every version of it
    assert _refused(**how, unique="sub_id") == text
    assert ("'paid_on'" if "within" in how else "'desk_copy'") in text


@pytest.mark.parametrize(("how", "column"), DIFFERS)
def test_an_asof_entry_a_recorded_plan_and_a_key_of_one_version_are_accepted(
    how: Dict[str, Any], column: str
) -> None:
    _plans(**how, asof=(ASOF,))
    _plans(**how, asof_links=None)
    _plans(**how, key=("version_id",))
    _plans(**how, key=("sub_id", "valid_from"))
    # one version each: whichever is read, it is the entity's only one
    _plans(**how, versions=ChildShape("levels", ("1",), ("1",)), rows=ENTITIES)


@pytest.mark.parametrize(
    "how",
    [
        pytest.param({"within": LIFE}, id="within-carried-dates"),
        pytest.param({"within": (("tier",), "joined_on", None)}, id="within-a-start-alone"),
        pytest.param({"rules": [DESK_CODE]}, id="rule-over-a-carried-key"),
        pytest.param(
            {"within": (("tier", "desk"), "opened_on", "shut_on")}, id="within-over-a-carried-key"
        ),
        pytest.param(
            {
                "within": LIFE,
                "version_rules": [
                    {"id": "opens", "derive": "joined_on", "expr": "desk.opened_on"},
                    ENDS,
                ],
            },
            id="within-dates-derived-from-carried-columns",
        ),
        pytest.param(
            {"within": LIFE, "version_rules": [BY_START]},
            id="within-an-end-a-carried-start-decides",
        ),
        pytest.param(
            {"within": LIFE, "carry": "COALESCE(previous.left_on, joined_on)"},
            id="within-an-end-kept-from-the-first",
        ),
        pytest.param(
            {"within": LIFE, "carry": "COALESCE(previous.left_on, valid_from)"},
            id="within-an-end-kept-from-the-first-start",
        ),
        pytest.param(
            {"within": LIFE, "version_rules": [ENDS], "nulls": "0.3"},
            id="within-an-end-whose-rule-keeps-no-null",
        ),
    ],
)
def test_what_every_version_holds_needs_no_asof_entry(how: Dict[str, Any]) -> None:
    _plans(**how)


@pytest.mark.parametrize("column", ["desk_id", "valid_from", "valid_to"])
def test_a_link_by_a_column_the_versions_repeat_names_none(column: str) -> None:
    """The contract calls the column ``unique``, and the versions hold a carried key or a shared day in it."""
    how: Dict[str, Any] = {"within": LIFE, "version_rules": [OPENS]}
    _refused(**how, key=(column,), unique=column)
    _plans(**how, key=(column,), unique=column, asof_links=None)


TIER_START = {"id": "start", "language": "flux-expr/3", "derive": "paid_on"}


@pytest.mark.parametrize("column", ["valid_from", "valid_to", "joined_on"])
def test_a_rule_reads_any_column_of_the_version_its_link_names(column: str) -> None:
    """By the entity's key a rule may not read what differs; by the version's own key it reads that version."""
    rule = {**TIER_START, "expr": f"ADD_DAYS(tier.{column}, 0)"}
    how: Dict[str, Any] = {"rules": [rule], "version_rules": [OPENS]}
    for key in (("version_id",), ("sub_id", "valid_from")):
        plans = _plans(**how, key=key)
        versions = {tuple(row[name] for name in key): row for row in rows_of(plans, EMIT)}
        visits = rows_of(plans, "visit")
        named = [
            versions[tuple(visit[name] for name in ("tier_ref", "tier_from")[: len(key)])]
            for visit in visits
        ]
        assert len({version["sub_id"] for version in named}) > 1
        for visit, version in zip(visits, named, strict=True):
            assert visit["paid_on"] == version[column]
    for unique in (None, "sub_id"):
        with pytest.raises(FluxError) as caught:
            _plans(**how, unique=unique)
        assert caught.value.code.code == "FLX-6106"
        assert "visit.tier" in str(caught.value) and column in str(caught.value)


def test_an_entry_of_an_emit_with_no_rule_counts_as_declared() -> None:
    """Such an emit's plan holds no entry; the caller, which reads the bundle, says it has one."""
    how: Dict[str, Any] = {"within": LIFE, "duration": True}
    _plans(**how, asof_links={("visit", "tier")})
    _refused(**how, asof_links={("visit", "other"), ("desk", "tier")})


def _check(text: str, **more: Any) -> Dict[str, Any]:
    """A FLUX-side check that sets no column."""
    return {"id": "stated", "language": "flux-expr/2", "check": text, **more}


#: The place of a visit among those of its pass, by the tier each is to.
PLACE = "ROW_NUMBER() OVER (PARTITION BY pass ORDER BY tier.tier, visit_id)"
#: A rule whose reads the plan lists no path for, the column of the tier it reads, and what else is declared.
UNLISTED: List[Any] = [
    pytest.param({"stated": {"check": "tier.tier = 'a'"}}, "tier", id="tracked"),
    pytest.param({"stated": {"check": "visited_on >= tier.valid_from"}}, "valid_from", id="start"),
    pytest.param({"stated": {"check": "code > 0", "when": "tier.tier = 'a'"}}, "tier", id="when"),
    pytest.param(
        {"stated": {"check": "tier.joined_on <= visited_on"}, "version_rules": [OPENS]},
        "joined_on",
        id="set-by-a-rule",
    ),
    pytest.param(
        {"rules": [_check("tier.desk.code > 0")], "condition": "tier = 'a'"},
        "desk_id",
        id="a-further-link",
    ),
    pytest.param({"rules": [_check(f"{PLACE} > 0")]}, "tier", id="in-a-window"),
    pytest.param(
        {"rules": [{"id": "stated", "language": "flux-expr/2", "derive": "code", "expr": PLACE}]},
        "tier",
        id="a-column-set-from-a-window",
    ),
]


@pytest.mark.parametrize(("how", "column"), UNLISTED)
def test_a_check_and_a_window_say_which_version_they_read(how: Dict[str, Any], column: str) -> None:
    """``verify`` counts a check that sets no column on the rows, by the version the link reads."""
    text = _refused(**how)
    assert "rule 'stated' of 'visit'" in text and f"reads {column!r} of {EMIT!r}" in text
    _plans(**how, asof=(ASOF,))
    _plans(**how, asof_links=None)
    _plans(**how, versions=ChildShape("levels", ("1",), ("1",)), rows=ENTITIES)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("COUNT(CHILDREN.visit, tier.tier = 'a') >= 0", id="of-its-visits"),
        pytest.param(
            f"MAX(CHILDREN.{EMIT}, COUNT(CHILDREN.visit.tier, tier.tier = 'a')) >= 0",
            id="of-the-visits-of-its-tiers",
        ),
    ],
)
def test_a_summary_in_a_check_says_which_version_its_children_read(text: str) -> None:
    """The check is the desk's, and the link that needs the entry is a visit's."""
    rule = _check(text)
    assert "rule 'stated' of 'desk'" in _refused(desk_rules=[rule])
    _plans(desk_rules=[rule], asof_links={("visit", "tier")})
    _plans(desk_rules=[rule], asof_links=None)
    _plans(desk_rules=[rule], versions=ChildShape("levels", ("1",), ("1",)), rows=ENTITIES)
    _plans(
        desk_rules=[_check(text.replace("tier.tier = 'a'", "tier.joined_on > DATE '2024-01-01'"))]
    )


def test_a_check_over_the_key_of_one_version_needs_no_entry() -> None:
    how: Dict[str, Any] = {"stated": {"check": "tier.tier = 'a'"}}
    _plans(**how, key=("version_id",))
    _plans(**how, key=("sub_id", "valid_from"))


@pytest.mark.parametrize(
    "how",
    [
        pytest.param({"stated": {"check": "tier.joined_on <= visited_on"}}, id="carried"),
        pytest.param({"rules": [_check("tier.desk.code > 0")]}, id="over-a-carried-key"),
        pytest.param(
            {
                "stated": {"check": "tier.left_on >= visited_on"},
                "carry": "COALESCE(previous.left_on, joined_on)",
            },
            id="kept-from-the-first",
        ),
    ],
)
def test_a_check_of_what_every_version_holds_needs_no_entry(how: Dict[str, Any]) -> None:
    _plans(**how)
