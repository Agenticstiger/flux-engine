# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The object-centric event log reader inside the boundary.

An OCEL 2.0 JSON log is read from a ``file://`` URL and one thing leaves: the
count, per declared object type, of how often one declared activity directly
follows another on the same object. The tests pin three things.

* The counts: a log with a known answer, time order over file order, an event
  counted once per object, zero counts kept, counts that add over logs with
  disjoint objects.
* What does not leave: no id, no time and no value in the result, in the
  ``repr`` of the log, or in any refusal. A refusal names the file and a path
  inside it, never a value.
* The parser: every way a file can be hostile or malformed is a ``FLX-5043``
  that names the file, and none of them reads past a bound.
"""

from __future__ import annotations

import copy
import json
import os
import stat
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from flux_engine.concordance.boundary.ocel import (
    DirectlyFollowsCounts,
    OcelLimits,
    directly_follows_counts,
    read_ocel_log,
)
from flux_engine.core.errors import FluxError

pytestmark = pytest.mark.unit

#: A value planted in the field a refusal is about. No refusal may repeat it.
SECRET = "zz-secret-value-91"

ACTIVITIES = ("request", "approve", "renew", "return")

EDGES: Dict[str, List[Tuple[str, str]]] = {
    "loan": [
        ("request", "approve"),
        ("approve", "renew"),
        ("renew", "renew"),
        ("renew", "return"),
        ("approve", "return"),
    ],
    "book": [("approve", "return"), ("return", "approve")],
}

BASE_COUNTS = {
    ("loan", "request", "approve"): 2,
    ("loan", "approve", "renew"): 1,
    ("loan", "renew", "renew"): 1,
    ("loan", "renew", "return"): 1,
    ("loan", "approve", "return"): 1,
    ("book", "approve", "return"): 1,
    ("book", "return", "approve"): 0,
}


def _event(event_id: str, activity: str, time: str, *objects: str) -> Dict[str, Any]:
    return {
        "id": event_id,
        "type": activity,
        "time": time,
        "attributes": [],
        "relationships": [{"objectId": o, "qualifier": "about"} for o in objects],
    }


def _object(object_id: str, object_type: str) -> Dict[str, Any]:
    return {"id": object_id, "type": object_type, "attributes": [], "relationships": []}


def _log(events: Sequence[Dict[str, Any]], objects: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "objectTypes": [{"name": "loan", "attributes": []}, {"name": "book", "attributes": []}],
        "eventTypes": [{"name": a, "attributes": []} for a in ACTIVITIES],
        "objects": list(objects),
        "events": list(events),
    }


def _base() -> Dict[str, Any]:
    """Two loans and one book; the first loan is renewed twice."""
    return _log(
        [
            _event("ev-k7q1", "request", "2026-01-05T09:00:00Z", "loan-k7q1"),
            _event("ev-k7q2", "approve", "2026-01-05T09:05:00Z", "loan-k7q1", "book-k7q1"),
            _event("ev-k7q3", "renew", "2026-01-12T10:00:00Z", "loan-k7q1"),
            _event("ev-k7q4", "renew", "2026-01-19T10:00:00+00:00", "loan-k7q1"),
            _event("ev-k7q5", "return", "2026-01-26T10:00:00Z", "loan-k7q1", "book-k7q1"),
            _event("ev-k7q6", "request", "2026-01-06T09:00:00Z", "loan-k7q2"),
            _event("ev-k7q7", "approve", "2026-01-06T09:30:00Z", "loan-k7q2"),
            _event("ev-k7q8", "return", "2026-01-07T09:30:00Z", "loan-k7q2"),
        ],
        [
            _object("loan-k7q1", "loan"),
            _object("loan-k7q2", "loan"),
            _object("book-k7q1", "book"),
        ],
    )


def _write(tmp_path: Path, document: Any, name: str = "log.json") -> str:
    path = tmp_path / name
    path.write_text(json.dumps(document), encoding="utf-8")
    return path.as_uri()


def _write_text(tmp_path: Path, text: str, name: str = "log.json") -> str:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path.as_uri()


_DEFAULT: Any = object()


def _counts(
    uri: str, limits: Optional[OcelLimits] = None, edges: Any = _DEFAULT
) -> DirectlyFollowsCounts:
    log = read_ocel_log(uri) if limits is None else read_ocel_log(uri, limits=limits)
    return directly_follows_counts(log, EDGES if edges is _DEFAULT else edges)


def _as_dict(result: DirectlyFollowsCounts) -> Dict[Tuple[str, str, str], int]:
    return dict(result.counts)


# --------------------------------------------------------------------------- the counts


def test_a_log_with_a_known_answer_gives_that_answer(tmp_path: Path) -> None:
    result = _counts(_write(tmp_path, _base()))
    assert _as_dict(result) == BASE_COUNTS


def test_time_orders_the_events_not_the_file(tmp_path: Path) -> None:
    document = _base()
    document["events"].reverse()
    assert _as_dict(_counts(_write(tmp_path, document))) == BASE_COUNTS


def test_events_at_one_instant_follow_each_other_in_file_order(tmp_path: Path) -> None:
    same = "2026-02-01T00:00:00Z"
    forward = _log(
        [
            _event("ev-k7q1", "request", same, "loan-k7q1"),
            _event("ev-k7q2", "approve", same, "loan-k7q1"),
        ],
        [_object("loan-k7q1", "loan")],
    )
    backward = copy.deepcopy(forward)
    backward["events"].reverse()
    assert (
        _as_dict(_counts(_write(tmp_path, forward, "a.json")))[("loan", "request", "approve")] == 1
    )
    assert (
        _as_dict(_counts(_write(tmp_path, backward, "b.json")))[("loan", "request", "approve")] == 0
    )


def test_an_offset_is_an_instant_not_a_label(tmp_path: Path) -> None:
    # 10:00 at +02:00 is 08:00 UTC, before 09:00 UTC, though it is listed second.
    document = _log(
        [
            _event("ev-k7q1", "return", "2026-03-01T09:00:00Z", "loan-k7q1"),
            _event("ev-k7q2", "approve", "2026-03-01T10:00:00+02:00", "loan-k7q1"),
        ],
        [_object("loan-k7q1", "loan")],
    )
    result = _as_dict(_counts(_write(tmp_path, document)))
    assert result[("loan", "approve", "return")] == 1


def test_an_event_that_names_an_object_twice_counts_once(tmp_path: Path) -> None:
    document = _base()
    document["events"][1]["relationships"].append({"objectId": "loan-k7q1", "qualifier": "again"})
    assert _as_dict(_counts(_write(tmp_path, document))) == BASE_COUNTS


def test_every_declared_edge_is_in_the_result_even_at_zero(tmp_path: Path) -> None:
    result = _as_dict(_counts(_write(tmp_path, _base())))
    assert set(result) == {(t, a, b) for t, edges in EDGES.items() for a, b in edges}
    assert result[("book", "return", "approve")] == 0


def test_counts_over_logs_with_disjoint_objects_add_up(tmp_path: Path) -> None:
    first = _log(
        [
            _event("ev-k7q1", "request", "2026-01-05T09:00:00Z", "loan-k7q1"),
            _event("ev-k7q2", "approve", "2026-01-05T09:05:00Z", "loan-k7q1"),
        ],
        [_object("loan-k7q1", "loan")],
    )
    second = _log(
        [
            _event("ev-k7q3", "request", "2026-01-06T09:00:00Z", "loan-k7q2"),
            _event("ev-k7q4", "approve", "2026-01-06T09:30:00Z", "loan-k7q2"),
            _event("ev-k7q5", "approve", "2026-01-06T09:40:00Z", "book-k7q1"),
            _event("ev-k7q6", "return", "2026-01-06T09:50:00Z", "book-k7q1"),
        ],
        [_object("loan-k7q2", "loan"), _object("book-k7q1", "book")],
    )
    both = _log(first["events"] + second["events"], first["objects"] + second["objects"])
    a = _as_dict(_counts(_write(tmp_path, first, "a.json")))
    b = _as_dict(_counts(_write(tmp_path, second, "b.json")))
    whole = _as_dict(_counts(_write(tmp_path, both, "c.json")))
    assert whole == {key: a[key] + b[key] for key in whole}
    assert whole[("loan", "request", "approve")] == 2


def test_an_object_with_no_events_adds_nothing(tmp_path: Path) -> None:
    document = _base()
    document["objects"].append(_object("loan-k7q3", "loan"))
    assert _as_dict(_counts(_write(tmp_path, document))) == BASE_COUNTS


def test_an_object_of_an_undeclared_type_is_not_counted(tmp_path: Path) -> None:
    only_loans = {"loan": EDGES["loan"]}
    document = _base()
    result = _as_dict(_counts(_write(tmp_path, document), edges=only_loans))
    assert {key[0] for key in result} == {"loan"}


# ---------------------------------------------------------- what does not leave


def test_the_result_holds_only_declared_names_and_integers(tmp_path: Path) -> None:
    result = _counts(_write(tmp_path, _base()))
    document = result.to_document()
    assert document == sorted(document, key=lambda row: (row["objectType"], row["from"], row["to"]))
    for row in document:
        assert set(row) == {"objectType", "from", "to", "count"}
        assert type(row["count"]) is int
    text = json.dumps(document)
    assert "k7q" not in text
    assert "2026" not in text


def test_the_log_does_not_print_its_records(tmp_path: Path) -> None:
    log = read_ocel_log(_write(tmp_path, _base()))
    assert "k7q" not in repr(log)
    assert "2026" not in repr(log)


# --------------------------------------------------------------- the refusals


def _refused(uri: str, **kwargs: Any) -> FluxError:
    with pytest.raises(FluxError) as caught:
        _counts(uri, **kwargs)
    assert caught.value.code.code == "FLX-5043"
    assert SECRET not in str(caught.value)
    return caught.value


def _mutated(mutate: Callable[[Dict[str, Any]], None]) -> Dict[str, Any]:
    document = _base()
    mutate(document)
    return document


def _plant(document: Dict[str, Any], section: str, index: int, key: str) -> None:
    document[section][index][key] = SECRET


REFUSED_DOCUMENTS: List[Tuple[str, Callable[[Dict[str, Any]], None], str]] = [
    (
        "an object entry that is not an object",
        lambda d: d["objects"].__setitem__(0, 5),
        "objects[0]",
    ),
    ("an event entry that is not an object", lambda d: d["events"].__setitem__(0, 5), "events[0]"),
    (
        "a relationship entry that is not an object",
        lambda d: d["events"][1]["relationships"].__setitem__(0, 5),
        "events[1].relationships[0]",
    ),
    (
        "a relationship whose object id is a list",
        lambda d: d["events"][1]["relationships"][0].__setitem__("objectId", [1]),
        "events[1].relationships[0].objectId",
    ),
    (
        "a leap second",
        lambda d: d["events"][2].__setitem__("time", "2026-06-30T23:59:60Z"),
        "events[2].time",
    ),
    (
        "a duplicate event id",
        lambda d: d["events"][1].__setitem__("id", d["events"][0]["id"]),
        "events[1].id",
    ),
    (
        "a duplicate object id",
        lambda d: d["objects"][1].__setitem__("id", d["objects"][0]["id"]),
        "objects[1].id",
    ),
    ("an event of an undeclared type", lambda d: _plant(d, "events", 2, "type"), "events[2].type"),
    (
        "an object of an undeclared type",
        lambda d: _plant(d, "objects", 1, "type"),
        "objects[1].type",
    ),
    (
        "a dangling object reference",
        lambda d: d["events"][3]["relationships"][0].__setitem__("objectId", SECRET),
        "events[3].relationships[0].objectId",
    ),
    (
        "a time with no offset",
        lambda d: d["events"][4].__setitem__("time", "2026-01-26T10:00:00"),
        "events[4].time",
    ),
    (
        "a time that is not a string",
        lambda d: d["events"][4].__setitem__("time", 20260126),
        "events[4].time",
    ),
    (
        "a time past a millisecond",
        lambda d: d["events"][4].__setitem__("time", "2026-01-26T10:00:00.1234Z"),
        "events[4].time",
    ),
    ("an event with no time", lambda d: d["events"][5].pop("time"), "events[5].time"),
    (
        "a relationships entry that is not a list",
        lambda d: d["events"][5].__setitem__("relationships", {}),
        "events[5].relationships",
    ),
    ("an id that is not a string", lambda d: d["events"][6].__setitem__("id", 7), "events[6].id"),
    ("an events section that is not a list", lambda d: d.__setitem__("events", {}), "events"),
    ("a missing objects section", lambda d: d.pop("objects"), "objects"),
    ("a missing objectTypes section", lambda d: d.pop("objectTypes"), "objectTypes"),
    ("a type entry with no name", lambda d: d["eventTypes"][0].pop("name"), "eventTypes[0].name"),
    (
        "a duplicate event type",
        lambda d: d["eventTypes"].append(d["eventTypes"][0]),
        "eventTypes[4].name",
    ),
    (
        "two ids that differ only in Unicode form",
        lambda d: (
            d["objects"][0].__setitem__("id", "café-k7q"),
            d["objects"][1].__setitem__("id", "café-k7q"),
        ),
        "objects[1].id",
    ),
    (
        "a string no UTF-8 can hold",
        lambda d: d["events"][0].__setitem__("id", "ev-\ud800"),
        "events[0].id",
    ),
]


@pytest.mark.parametrize(
    "mutate,path",
    [(m, p) for _name, m, p in REFUSED_DOCUMENTS],
    ids=[name for name, _m, _p in REFUSED_DOCUMENTS],
)
def test_a_malformed_log_is_refused_naming_the_file_and_the_path(
    tmp_path: Path, mutate: Callable[[Dict[str, Any]], None], path: str
) -> None:
    uri = _write(tmp_path, _mutated(mutate))
    error = _refused(uri)
    assert str(tmp_path / "log.json") in str(error)
    assert path in str(error)


def test_a_top_level_that_is_not_an_object_is_refused(tmp_path: Path) -> None:
    error = _refused(_write(tmp_path, [1, 2, 3]))
    assert str(tmp_path / "log.json") in str(error)


def test_a_log_that_is_not_json_is_refused_without_echoing_it(tmp_path: Path) -> None:
    error = _refused(_write_text(tmp_path, '{"objects": [' + SECRET + "]}"))
    assert str(tmp_path / "log.json") in str(error)


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity"])
def test_a_non_finite_token_is_refused(tmp_path: Path, token: str) -> None:
    text = json.dumps(_base()).replace(
        '"attributes": []', f'"attributes": [{{"name": "n", "value": {token}}}]', 1
    )
    error = _refused(_write_text(tmp_path, text))
    assert "Infinity" not in str(error)
    assert "NaN" not in str(error)
    assert "not finite" in str(error)


def test_a_key_that_appears_twice_is_refused(tmp_path: Path) -> None:
    text = json.dumps(_base()).replace('"type": "loan"', '"type": "loan", "type": "book"', 1)
    error = _refused(_write_text(tmp_path, text))
    assert "duplicate" in str(error)


def test_a_file_that_is_not_utf8_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "log.json"
    path.write_bytes(b'{"objects": "\xff\xfe"}')
    error = _refused(path.as_uri())
    assert str(path) in str(error)


def test_a_byte_order_mark_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "log.json"
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps(_base()).encode("utf-8"))
    _refused(path.as_uri())


def test_nesting_too_deep_for_the_reader_is_refused_not_a_crash(tmp_path: Path) -> None:
    error = _refused(_write_text(tmp_path, "[" * 200_000))
    assert str(tmp_path / "log.json") in str(error)


def test_nesting_past_the_bound_is_refused_and_inside_it_is_read(tmp_path: Path) -> None:
    document = _base()
    nested: Any = 1
    for _ in range(10):
        nested = [nested]
    document["events"][0]["attributes"] = [{"name": "deep", "value": nested}]
    uri = _write(tmp_path, document)
    assert _as_dict(_counts(uri)) == BASE_COUNTS
    error = _refused(uri, limits=OcelLimits(max_depth=8))
    assert "nested" in str(error)


def test_a_string_past_the_bound_is_refused(tmp_path: Path) -> None:
    document = _base()
    document["events"][0]["attributes"] = [{"name": "note", "value": "x" * 300}]
    uri = _write(tmp_path, document)
    assert _as_dict(_counts(uri)) == BASE_COUNTS
    error = _refused(uri, limits=OcelLimits(max_string_chars=200))
    assert "string" in str(error)


def test_more_events_than_the_bound_are_refused(tmp_path: Path) -> None:
    error = _refused(_write(tmp_path, _base()), limits=OcelLimits(max_events=7))
    assert "events" in str(error)


def test_more_objects_than_the_bound_are_refused(tmp_path: Path) -> None:
    error = _refused(_write(tmp_path, _base()), limits=OcelLimits(max_objects=2))
    assert "objects" in str(error)


def test_more_relationships_than_the_bound_are_refused(tmp_path: Path) -> None:
    error = _refused(_write(tmp_path, _base()), limits=OcelLimits(max_relationships=9))
    assert "relationships" in str(error)


def test_a_file_past_the_byte_bound_is_refused_without_reading_it_all(tmp_path: Path) -> None:
    path = tmp_path / "log.json"
    path.write_bytes(b" " * 5_000)
    error = _refused(path.as_uri(), limits=OcelLimits(max_bytes=1_000))
    assert "bytes" in str(error)


def test_a_bound_that_is_not_positive_is_refused() -> None:
    for name in (
        "max_bytes",
        "max_events",
        "max_objects",
        "max_relationships",
        "max_depth",
        "max_string_chars",
    ):
        with pytest.raises(ValueError):
            OcelLimits(**{name: 0})


# ------------------------------------------------------------------- the file


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symbolic links here")
def test_a_link_is_not_followed(tmp_path: Path) -> None:
    real = tmp_path / "real.json"
    real.write_text(json.dumps(_base()), encoding="utf-8")
    link = tmp_path / "log.json"
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("cannot make a symbolic link here")
    error = _refused(link.as_uri())
    assert str(link) in str(error)


def test_a_directory_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "log.json"
    target.mkdir()
    _refused(target.as_uri())


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes here")
def test_a_named_pipe_is_refused_not_waited_on(tmp_path: Path) -> None:
    target = tmp_path / "log.json"
    os.mkfifo(target)
    assert stat.S_ISFIFO(os.stat(target).st_mode)
    _refused(target.as_uri())


def test_a_missing_file_is_refused_naming_it(tmp_path: Path) -> None:
    error = _refused((tmp_path / "absent.json").as_uri())
    assert str(tmp_path / "absent.json") in str(error)


@pytest.mark.parametrize(
    "uri",
    [
        "/tmp/log.json",
        "http://localhost/log.json",
        "kafka://broker/topic",
        "file://elsewhere.example/log.json",
        "file:///tmp/log%00.json",
    ],
    ids=["a bare path", "an http url", "a kafka url", "a remote host", "a NUL in the path"],
)
def test_only_a_local_file_url_is_read(uri: str) -> None:
    with pytest.raises(FluxError) as caught:
        read_ocel_log(uri)
    assert caught.value.code.code == "FLX-5043"


# --------------------------------------------------------------- the declarations

DECLARATION_CASES: List[Tuple[str, Dict[str, Any], str]] = [
    ("no object type", {}, "no edges"),
    ("a type with no edge", {"loan": []}, "no edges in the declared edges"),
    (
        "an edge declared twice",
        {"loan": [("request", "approve"), ("request", "approve")]},
        "same edge twice",
    ),
    ("an edge that is not a pair", {"loan": [("request", "approve", "renew")]}, "not a pair"),
]


@pytest.mark.parametrize(
    "edges,fragment",
    [(e, f) for _n, e, f in DECLARATION_CASES],
    ids=[n for n, _e, _f in DECLARATION_CASES],
)
def test_a_malformed_declaration_is_refused(
    tmp_path: Path, edges: Dict[str, Any], fragment: str
) -> None:
    error = _refused(_write(tmp_path, _base()), edges=edges)
    assert fragment in str(error)
    assert str(tmp_path / "log.json") in str(error)


def _three(first: str, second: str, third: str) -> Dict[str, Any]:
    return _log(
        [
            _event("ev-k7q1", first, "2026-03-01T00:00:00Z", "loan-k7q1"),
            _event("ev-k7q2", second, "2026-03-02T00:00:00Z", "loan-k7q1"),
            _event("ev-k7q3", third, "2026-03-03T00:00:00Z", "loan-k7q1"),
        ],
        [_object("loan-k7q1", "loan")],
    )


def test_an_event_of_an_undeclared_activity_is_not_counted_but_still_separates_its_neighbours(
    tmp_path: Path,
) -> None:
    edges = {"loan": [("request", "return")]}
    # request, approve, return: approve is not declared, so return does not follow request.
    between = _write(tmp_path, _three("request", "approve", "return"), "between.json")
    assert _as_dict(_counts(between, edges=edges)) == {("loan", "request", "return"): 0}
    # request, return, approve: nothing stands between request and return.
    adjacent = _write(tmp_path, _three("request", "return", "approve"), "adjacent.json")
    assert _as_dict(_counts(adjacent, edges=edges)) == {("loan", "request", "return"): 1}


def test_a_declared_name_the_log_does_not_hold_gives_zeros_not_a_refusal(tmp_path: Path) -> None:
    uri = _write(tmp_path, _base())
    absent_type = _as_dict(_counts(uri, edges={"shelf": [("request", "approve")]}))
    assert absent_type == {("shelf", "request", "approve"): 0}
    absent_activity = _as_dict(_counts(uri, edges={"loan": [("request", "lost")]}))
    assert absent_activity == {("loan", "request", "lost"): 0}


# ------------------------------------------------- names in normal form C


def _accent_log(object_type: str, first: str, second: str) -> Dict[str, Any]:
    return {
        "objectTypes": [{"name": object_type, "attributes": []}],
        "eventTypes": [{"name": first, "attributes": []}, {"name": second, "attributes": []}],
        "objects": [_object("thing-k7q1", object_type)],
        "events": [
            _event("ev-k7q1", first, "2026-04-01T00:00:00Z", "thing-k7q1"),
            _event("ev-k7q2", second, "2026-04-02T00:00:00Z", "thing-k7q1"),
        ],
    }


COMPOSED = "caf\u00e9"
DECOMPOSED = "cafe\u0301"


def test_a_declaration_is_matched_in_normal_form_c_and_keyed_in_it(tmp_path: Path) -> None:
    uri = _write(tmp_path, _accent_log(COMPOSED, COMPOSED, "close"))
    log = read_ocel_log(uri)
    result = directly_follows_counts(log, {DECOMPOSED: [(DECOMPOSED, "close")]})
    assert dict(result.counts) == {(COMPOSED, COMPOSED, "close"): 1}
    assert (DECOMPOSED, DECOMPOSED, "close") not in result.counts


def test_a_log_in_decomposed_form_is_matched_by_a_composed_declaration(tmp_path: Path) -> None:
    uri = _write(tmp_path, _accent_log(DECOMPOSED, DECOMPOSED, "close"))
    result = directly_follows_counts(read_ocel_log(uri), {COMPOSED: [(COMPOSED, "close")]})
    assert dict(result.counts) == {(COMPOSED, COMPOSED, "close"): 1}


COLLIDING_DECLARATIONS: List[Tuple[str, Dict[str, Any], str]] = [
    (
        "two spellings of one activity in different edges",
        {COMPOSED: [(COMPOSED, "close"), ("close", DECOMPOSED)]},
        "two spellings",
    ),
    (
        "two spellings of one activity in one edge",
        {COMPOSED: [(COMPOSED, DECOMPOSED)]},
        "two spellings",
    ),
    (
        "two spellings of one object type",
        {COMPOSED: [(COMPOSED, "close")], DECOMPOSED: [(COMPOSED, "close")]},
        "one object type twice",
    ),
    (
        "one edge spelled two ways",
        {COMPOSED: [(COMPOSED, "close"), (COMPOSED, "close")]},
        "same edge twice",
    ),
]


@pytest.mark.parametrize(
    "edges,fragment",
    [(e, f) for _n, e, f in COLLIDING_DECLARATIONS],
    ids=[n for n, _e, _f in COLLIDING_DECLARATIONS],
)
def test_names_that_collide_after_normalisation_are_refused(
    tmp_path: Path, edges: Dict[str, Any], fragment: str
) -> None:
    uri = _write(tmp_path, _accent_log(COMPOSED, COMPOSED, "close"))
    error = _refused(uri, edges=edges)
    assert fragment in str(error)


# ---------------------------------------------------- odd declarations and URLs


class _Name(str):
    """A str that is not exactly a str."""


ODD_DECLARATIONS: List[Tuple[str, Any]] = [
    ("a key that is a number", {1: [("request", "approve")]}),
    ("a key that is None", {None: [("request", "approve")]}),
    ("a key that is a str subclass", {_Name("loan"): [("request", "approve")]}),
    ("an edge of a str subclass", {"loan": [(_Name("request"), "approve")]}),
    ("edges that are a number", {"loan": 5}),
    ("edges that are a string", {"loan": "request"}),
    ("an edge that is a number", {"loan": [5]}),
    ("an edge that is a set", {"loan": [{"request", "approve"}]}),
    ("an edge that is a dict", {"loan": [{"a": 1, "b": 2}]}),
    ("an edge that is an iterator", {"loan": [iter("ab")]}),
    ("an edge of numbers", {"loan": [(1, 2)]}),
    ("an edge of bytes", {"loan": [("request", b"approve")]}),
    ("an edge with a list inside", {"loan": [([], "approve")]}),
    ("the declaration is None", None),
    ("the declaration is a string", "loan"),
]


@pytest.mark.parametrize(
    "edges", [e for _n, e in ODD_DECLARATIONS], ids=[n for n, _e in ODD_DECLARATIONS]
)
def test_a_declaration_of_the_wrong_shape_is_refused_not_a_type_error(
    tmp_path: Path, edges: Any
) -> None:
    _refused(_write(tmp_path, _base()), edges=edges)


@pytest.mark.parametrize(
    "uri",
    [
        "file://[::1/x",
        "file:///tmp/\ud800",
        "file:rel.json",
        "file:///%ff",
        "file://",
        "file:///tmp/o\nk.json",
        "file:///tmp/o\tk.json",
        "file:///tmp/o k.json",
        "file:///tmp/ok.json?q=1",
        "file:///tmp/ok.json#part",
        "file:///tmp/ok.json?",
        "file:///tmp/ok.json#",
    ],
    ids=[
        "an unclosed address",
        "a lone surrogate",
        "a relative path",
        "bytes that are not UTF-8",
        "no path",
        "a newline",
        "a tab",
        "a space",
        "a query",
        "a fragment",
        "an empty query",
        "an empty fragment",
    ],
)
def test_a_url_that_cannot_be_read_as_a_local_path_is_refused(uri: str) -> None:
    with pytest.raises(FluxError) as caught:
        read_ocel_log(uri)
    assert caught.value.code.code == "FLX-5043"


def test_a_relative_path_is_refused_even_when_the_file_is_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "log.json").write_text(json.dumps(_base()), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(FluxError) as caught:
        read_ocel_log("file:log.json")
    assert caught.value.code.code == "FLX-5043"
    assert "absolute" in str(caught.value)


def test_a_very_large_byte_bound_reads_the_log_without_an_overflow(tmp_path: Path) -> None:
    uri = _write(tmp_path, _base())
    expected = _counts(uri)
    for bound in (2**50, 2**63, 2**64, 2**70):
        assert _counts(uri, limits=OcelLimits(max_bytes=bound)) == expected


def test_a_long_path_is_cut_in_the_message(tmp_path: Path) -> None:
    error = _refused((tmp_path / ("x" * 3000)).as_uri())
    assert len(str(error)) < 1500


# ------------------------------------------------- containers, and no carried text


def test_more_containers_than_the_bound_are_refused_before_the_parse(tmp_path: Path) -> None:
    document = _base()
    document["events"][0]["attributes"] = [{"name": "n", "value": [[], [], [], []]}]
    uri = _write(tmp_path, document)
    assert _as_dict(_counts(uri)) == BASE_COUNTS
    error = _refused(uri, limits=OcelLimits(max_containers=40))
    assert "containers" in str(error)


def test_empty_containers_past_the_depth_bound_are_still_refused(tmp_path: Path) -> None:
    document = _base()
    nested: Any = []
    for _ in range(7):
        nested = [nested]
    document["events"][0]["attributes"] = [{"name": "deep", "value": nested}]
    uri = _write(tmp_path, document)
    _refused(uri, limits=OcelLimits(max_depth=8))


CARRYING_FILES: List[Tuple[str, bytes]] = [
    ("not JSON", b'{"ssn": "123-45-6789", "bad": tru}'),
    ("not UTF-8", b'{"ssn": "123-45-6789\xff"}'),
    ("a repeated key", b'{"ssn": 1, "ssn": 2}'),
    ("a number too long", b'{"ssn": ' + b"9" * 6000 + b"}"),
]


@pytest.mark.parametrize(
    "content", [c for _n, c in CARRYING_FILES], ids=[n for n, _c in CARRYING_FILES]
)
def test_a_refusal_carries_no_exception_that_holds_the_file(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "log.json"
    path.write_bytes(content)
    error = _refused(path.as_uri())
    assert error.__cause__ is None
    assert error.__context__ is None


def test_the_counts_cannot_be_changed_after_they_are_made(tmp_path: Path) -> None:
    result = _counts(_write(tmp_path, _base()))
    with pytest.raises(TypeError):
        result.counts[("loan", "x", "y")] = 1  # type: ignore[index]


# ------------------------------------------------------------------ partitions


def test_an_event_that_touches_objects_in_two_partitions_must_be_written_out_in_each(
    tmp_path: Path,
) -> None:
    whole = _base()
    loan_ids = {o["id"] for o in whole["objects"] if o["type"] == "loan"}
    # The book is not in this partition, and two of the events name it.
    loans = _log(
        copy.deepcopy(whole["events"]), [o for o in whole["objects"] if o["type"] == "loan"]
    )
    error = _refused(_write(tmp_path, loans))
    assert "relationships[1].objectId" in str(error)
    for event in loans["events"]:
        event["relationships"] = [r for r in event["relationships"] if r["objectId"] in loan_ids]
    books = _log(
        [
            dict(e, relationships=[r for r in e["relationships"] if r["objectId"] not in loan_ids])
            for e in whole["events"]
            if any(r["objectId"] not in loan_ids for r in e["relationships"])
        ],
        [o for o in whole["objects"] if o["type"] == "book"],
    )
    loan_counts = _as_dict(_counts(_write(tmp_path, loans, "loans.json")))
    book_counts = _as_dict(_counts(_write(tmp_path, books, "books.json")))
    for key, count in BASE_COUNTS.items():
        part = loan_counts if key[0] == "loan" else book_counts
        assert part[key] == count


def test_a_partition_that_lacks_a_declared_activity_gives_zeros_for_its_edges(
    tmp_path: Path,
) -> None:
    document = _base()
    document["eventTypes"] = [t for t in document["eventTypes"] if t["name"] != "renew"]
    document["events"] = [e for e in document["events"] if e["type"] != "renew"]
    result = _as_dict(_counts(_write(tmp_path, document)))
    assert result[("loan", "renew", "renew")] == 0
    assert result[("loan", "approve", "return")] == 2


# ------------------------------------------------------------- the rest of the pins


def test_an_event_with_no_relationships_touches_no_object(tmp_path: Path) -> None:
    document = _base()
    document["events"].append({"id": "ev-k7q9", "type": "request", "time": "2026-02-01T00:00:00Z"})
    assert _as_dict(_counts(_write(tmp_path, document))) == BASE_COUNTS


def test_events_at_one_instant_under_two_offsets_keep_file_order(tmp_path: Path) -> None:
    # 12:00 at +02:00 and 10:00 at Z are the same instant.
    document = _log(
        [
            _event("ev-k7q1", "request", "2026-02-01T12:00:00+02:00", "loan-k7q1"),
            _event("ev-k7q2", "approve", "2026-02-01T10:00:00Z", "loan-k7q1"),
        ],
        [_object("loan-k7q1", "loan")],
    )
    assert _as_dict(_counts(_write(tmp_path, document)))[("loan", "request", "approve")] == 1


def test_a_fraction_of_zeros_past_the_millisecond_is_read(tmp_path: Path) -> None:
    document = _base()
    document["events"][0]["time"] = "2026-01-05T09:00:00.123000Z"
    assert _as_dict(_counts(_write(tmp_path, document))) == BASE_COUNTS


def test_an_object_of_an_undeclared_type_may_carry_any_activity(tmp_path: Path) -> None:
    document = _base()
    document["eventTypes"].append({"name": "lost", "attributes": []})
    document["events"].append(_event("ev-k7q9", "lost", "2026-02-01T00:00:00Z", "book-k7q1"))
    result = _as_dict(_counts(_write(tmp_path, document), edges={"loan": EDGES["loan"]}))
    assert result[("loan", "request", "approve")] == 2


def test_the_container_bound_is_checked_before_the_parse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.concordance.boundary import ocel

    def parsed(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the document was parsed")

    monkeypatch.setattr(ocel.json, "loads", parsed)
    _refused(_write(tmp_path, _base()), limits=OcelLimits(max_containers=5))


def test_the_default_bounds_are_the_documented_ones() -> None:
    limits = OcelLimits()
    assert limits.max_bytes == 16 * 1024 * 1024
    assert limits.max_containers == 2_000_000
    assert limits.max_events == 1_000_000
    assert limits.max_objects == 1_000_000
    assert limits.max_relationships == 4_000_000
    assert limits.max_depth == 16
    assert limits.max_string_chars == 65_536


@pytest.mark.parametrize(
    "decorate",
    [
        lambda uri: uri.replace("log.json", "l\nog.json"),
        lambda uri: uri.replace("log.json", "l\tog.json"),
        lambda uri: uri.replace("log.json", "log.json?q=1"),
        lambda uri: uri + "#part",
        lambda uri: uri + "?",
        lambda uri: uri + "#",
        lambda uri: _Name(uri),
        lambda uri: " " + uri,
    ],
    ids=[
        "a newline",
        "a tab",
        "a query",
        "a fragment",
        "an empty query",
        "an empty fragment",
        "a str subclass",
        "a leading space",
    ],
)
def test_a_url_that_parsing_would_change_is_refused_even_when_the_file_it_leaves_is_there(
    tmp_path: Path, decorate: Callable[[str], str]
) -> None:
    uri = _write(tmp_path, _base())
    assert _as_dict(_counts(uri)) == BASE_COUNTS
    _refused(decorate(uri))


def test_a_path_that_holds_a_lone_surrogate_is_refused_with_a_message_that_encodes() -> None:
    with pytest.raises(FluxError) as caught:
        read_ocel_log("file:///tmp/\ud800")
    assert caught.value.code.code == "FLX-5043"
    assert "byte bound" not in str(caught.value)
    str(caught.value).encode("utf-8")


def test_a_control_character_in_a_path_is_written_out(tmp_path: Path) -> None:
    error = _refused("file://" + str(tmp_path) + "/a%0Ab.json")
    assert "\n" not in str(error)
    assert "\\u000a" in str(error)


def test_a_format_character_in_a_path_is_written_out_too(tmp_path: Path) -> None:
    # U+202E reverses the text after it where it is shown.
    error = _refused("file://" + str(tmp_path) + "/a%E2%80%AEb.json")
    assert "\u202e" not in str(error)
    assert "\\u202e" in str(error)


def _a_lone_surrogate_id(folder: Path) -> str:
    document = _base()
    document["events"][0]["id"] = "ev-\ud800"
    return _write(folder, document)


def _a_bad_time(folder: Path) -> str:
    document = _base()
    document["events"][0]["time"] = "yesterday"
    return _write(folder, document)


def _an_absent_file(folder: Path) -> str:
    return (folder / "absent.json").as_uri()


def _a_link(folder: Path) -> str:
    real = folder / "real.json"
    real.write_text(json.dumps(_base()), encoding="utf-8")
    link = folder / "link.json"
    try:
        link.symlink_to(real)
    except (OSError, NotImplementedError):
        pytest.skip("cannot make a symbolic link here")
    return link.as_uri()


def _an_unclosed_address(folder: Path) -> str:
    return "file://[::1/x"


@pytest.mark.parametrize(
    "make",
    [_a_lone_surrogate_id, _a_bad_time, _an_absent_file, _a_link, _an_unclosed_address],
    ids=["a lone surrogate id", "a bad time", "an absent file", "a link", "an unclosed address"],
)
def test_no_refusal_carries_the_exception_it_came_from(
    tmp_path: Path, make: Callable[[Path], str]
) -> None:
    error = _refused(make(tmp_path))
    assert error.__cause__ is None
    assert error.__context__ is None


# ------------------------------------------------ scalars and what a traceback holds


@pytest.mark.parametrize("text", ["1", "null", "true", "1.5", '"text"', "[]"])
def test_a_document_that_is_not_an_object_is_refused_whatever_it_is(
    tmp_path: Path, text: str
) -> None:
    error = _refused(_write_text(tmp_path, text))
    assert "not a JSON object" in str(error)


def _walk_locals(error: BaseException) -> List[str]:
    found = []
    frame_tb = error.__traceback__
    while frame_tb is not None:
        for value in frame_tb.tb_frame.f_locals.values():
            found.append(repr(value) if isinstance(value, (str, bytes, dict, list)) else "")
        frame_tb = frame_tb.tb_next
    return found


def _secret_documents(folder: Path) -> List[str]:
    dangling = _base()
    dangling["events"][3]["relationships"][0]["objectId"] = SECRET
    bad_time = _base()
    bad_time["events"][0]["time"] = SECRET
    repeated = '{"' + SECRET + '": 1, "' + SECRET + '": 2}'
    a_secret_id = _base()
    a_secret_id["events"][0]["id"] = SECRET
    a_secret_id["events"][1]["id"] = SECRET
    a_long_string = _base()
    a_long_string["events"][0]["attributes"] = [{"name": "n", "value": SECRET + "x" * 70_000}]
    (folder / "bytes.json").write_bytes(b'{"x": "' + SECRET.encode() + b'\xff"}')
    return [
        _write(folder, a_secret_id, "id.json"),
        _write(folder, a_long_string, "long.json"),
        _write_text(folder, '{"x": ' + SECRET.replace("-", "") + ("9" * 5000) + "}", "digits.json"),
        (folder / "bytes.json").as_uri(),
        _write(folder, dangling, "dangling.json"),
        _write(folder, bad_time, "time.json"),
        _write_text(folder, repeated, "repeated.json"),
        _write_text(folder, '{"x": "' + SECRET + '" tru}', "broken.json"),
    ]


def test_a_refusal_traceback_holds_no_frame_that_holds_the_file(tmp_path: Path) -> None:
    for uri in _secret_documents(tmp_path):
        error = _refused(uri)
        assert not any(SECRET in held for held in _walk_locals(error))
        import traceback

        text = "".join(
            traceback.TracebackException.from_exception(error, capture_locals=True).format()
        )
        assert SECRET not in text


def test_c1_controls_and_line_separators_in_a_path_are_written_out(tmp_path: Path) -> None:
    for encoded, written in (
        ("%C2%85", "\\u0085"),
        ("%E2%80%A8", "\\u2028"),
        ("%E2%80%A9", "\\u2029"),
    ):
        error = _refused("file://" + str(tmp_path) + "/a" + encoded + "b.json")
        assert written in str(error)


def test_a_character_outside_the_basic_plane_is_written_out_in_full(tmp_path: Path) -> None:
    # U+E0001 is a tag character, a format character that prints as nothing.
    error = _refused("file://" + str(tmp_path) + "/a%F3%A0%80%81b.json")
    assert "\\U000e0001" in str(error)


def test_a_named_tuple_pair_of_names_is_a_declaration(tmp_path: Path) -> None:
    from typing import NamedTuple

    class Edge(NamedTuple):
        source: str
        target: str

    uri = _write(tmp_path, _base())
    result = _as_dict(_counts(uri, edges={"loan": [Edge("request", "approve")]}))
    assert result == {("loan", "request", "approve"): 2}


def test_a_file_name_that_holds_a_semicolon_is_read_as_named(tmp_path: Path) -> None:
    path = tmp_path / "log.json;v=1"
    path.write_text(json.dumps(_base()), encoding="utf-8")
    assert _as_dict(_counts(path.as_uri())) == BASE_COUNTS


def test_a_question_mark_in_a_file_name_is_read_when_percent_encoded(tmp_path: Path) -> None:
    path = tmp_path / "what?.json"
    path.write_text(json.dumps(_base()), encoding="utf-8")
    assert "%3F" in path.as_uri()
    assert _as_dict(_counts(path.as_uri())) == BASE_COUNTS


def test_a_declared_name_that_utf8_cannot_hold_is_refused(tmp_path: Path) -> None:
    uri = _write(tmp_path, _base())
    _refused(uri, edges={"loan": [("request", "ap\ud800prove")]})
    _refused(uri, edges={"lo\ud800an": [("request", "approve")]})


@pytest.mark.parametrize("limits", [None, 5, {"max_bytes": 5}], ids=["None", "a number", "a dict"])
def test_bounds_that_are_not_ocel_limits_are_refused(tmp_path: Path, limits: Any) -> None:
    uri = _write(tmp_path, _base())
    with pytest.raises(FluxError) as caught:
        read_ocel_log(uri, limits=limits)
    assert caught.value.code.code == "FLX-5043"


# ----------------------------------------------------- against a plain reference

ACTIVITY_NAMES = ("open", "check", "close")
ALL_EDGES = [(a, b) for a in ACTIVITY_NAMES for b in ACTIVITY_NAMES]


@settings(max_examples=60, deadline=None)
@given(
    st.lists(
        st.tuples(
            st.sampled_from(ACTIVITY_NAMES),
            st.lists(st.integers(0, 2), min_size=1, max_size=3, unique=True),
        ),
        min_size=0,
        max_size=12,
    ),
    st.randoms(use_true_random=False),
    st.sets(st.sampled_from(ALL_EDGES), min_size=1),
)
def test_the_counts_equal_a_plain_reference_on_small_random_logs(
    tmp_path_factory: pytest.TempPathFactory, rows: List[Any], shuffler: Any, wanted: Any
) -> None:
    objects = [_object(f"thing-k7q{n}", "thing") for n in range(3)]
    events = []
    for position, (activity, touched) in enumerate(rows):
        minute = position * 7 % 60 + (position // 8)  # distinct instants
        events.append(
            _event(
                f"ev-k7q{position}",
                activity,
                f"2026-05-01T10:{minute:02d}:{position % 60:02d}Z",
                *[f"thing-k7q{n}" for n in touched],
            )
        )
    document = {
        "objectTypes": [{"name": "thing", "attributes": []}],
        "eventTypes": [{"name": a, "attributes": []} for a in ACTIVITY_NAMES],
        "objects": objects,
        "events": events,
    }
    expected: Dict[Tuple[str, str, str], int] = {("thing", a, b): 0 for a, b in wanted}
    by_thing: Dict[str, List[Tuple[str, str]]] = {}
    for event in events:
        for relationship in event["relationships"]:
            by_thing.setdefault(relationship["objectId"], []).append((event["time"], event["type"]))
    for sequence in by_thing.values():
        ordered = [activity for _time, activity in sorted(sequence)]
        for before, after in zip(ordered, ordered[1:], strict=False):
            if ("thing", before, after) in expected:
                expected[("thing", before, after)] += 1
    shuffler.shuffle(document["events"])
    folder = tmp_path_factory.mktemp("reference")
    result = _as_dict(_counts(_write(folder, document), edges={"thing": sorted(wanted)}))
    assert result == expected


# ----------------------------------------------------------------- properties


@settings(max_examples=40, deadline=None)
@given(st.permutations(range(8)))
def test_listing_the_events_in_any_order_gives_the_same_counts(
    tmp_path_factory: pytest.TempPathFactory, order: Sequence[int]
) -> None:
    document = _base()
    # Every instant is distinct, so file order cannot matter.
    document["events"] = [document["events"][i] for i in order]
    folder = tmp_path_factory.mktemp("order")
    assert _as_dict(_counts(_write(folder, document))) == BASE_COUNTS
