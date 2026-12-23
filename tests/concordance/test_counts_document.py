# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The counts document: what leaves the owner's side of an event log, written and read back.

The pins are: the document is the counts the reader gives, to the byte, under a closed set of
members; a count above zero and below the owner's minimum refuses the document and writes nothing,
naming edges and never counts; the writer never replaces a name; the reader refuses every file that
is not a document of its format under its bounds; and nothing of the log reaches the document.
"""

from __future__ import annotations

import copy
import errno
import hashlib
import json
import os
import random
import stat
from pathlib import Path
from types import MappingProxyType
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.concordance.boundary import counts_document as module
from flux_engine.concordance.boundary.counts_document import (
    COUNTS_DOCUMENT_SCHEMA_URL,
    DEFAULT_MIN_COUNT,
    MAX_MIN_COUNT,
    MAX_ROWS,
    CountsDocumentLimits,
    check_document_fits,
    check_min_count,
    check_output_name,
    counts_document,
    load_counts_document,
    read_counts_document,
    refuse_small_counts,
    render_counts_document,
    write_counts_document,
)
from flux_engine.concordance.boundary.event_declaration import EVENT_LOG_DECLARATION_SCHEMA_URL
from flux_engine.concordance.boundary.ocel import (
    DirectlyFollowsCounts,
    directly_follows_counts,
    read_ocel_log,
)
from flux_engine.core.errors import FluxError

pytestmark = pytest.mark.unit


def _rows_digest(table: Dict[Tuple[str, str, str], int]) -> str:
    """The digest of the declaration the rows are, taken here from the definition."""
    types: Dict[str, List[Tuple[str, str]]] = {}
    for object_type, source, target in table:
        types.setdefault(object_type, []).append((source, target))
    normal = {
        "_schemaURL": EVENT_LOG_DECLARATION_SCHEMA_URL,
        "objectTypes": [
            {"name": name, "edges": [{"from": a, "to": b} for a, b in sorted(types[name])]}
            for name in sorted(types)
        ],
    }
    text = json.dumps(normal, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _counts(table: Dict[Tuple[str, str, str], int]) -> DirectlyFollowsCounts:
    return DirectlyFollowsCounts(counts=MappingProxyType(dict(table)))


GOOD = {
    ("loan", "request", "approve"): 40,
    ("loan", "approve", "return"): 12,
    ("loan", "return", "request"): 0,
    ("member", "join", "renew"): 5,
}


def _refused(action: Any, code: str = "FLX-5044") -> FluxError:
    with pytest.raises(FluxError) as caught:
        action()
    assert caught.value.code.code == code, str(caught.value)
    return caught.value


def _good_text() -> str:
    return render_counts_document(_counts(GOOD), min_count=5)


def _good_document() -> Dict[str, Any]:
    return json.loads(_good_text())


def _file(tmp_path: Path, document: Any, name: str = "counts.json") -> Path:
    path = tmp_path / name
    path.write_text(
        document if isinstance(document, str) else json.dumps(document), encoding="utf-8"
    )
    return path


# ---------------------------------------------------------------------- the document


def test_the_document_is_the_envelope_around_the_rows() -> None:
    document = counts_document(_counts(GOOD), min_count=5)
    assert set(document) == {"_producer", "_schemaURL", "counts"}
    assert document["_schemaURL"] == COUNTS_DOCUMENT_SCHEMA_URL
    assert set(document["counts"]) == {"declaration", "directlyFollows", "minCount"}
    assert document["counts"]["declaration"] == {"digest": _rows_digest(GOOD)}
    assert document["counts"]["minCount"] == 5
    assert document["counts"]["directlyFollows"] == _counts(GOOD).to_document()


def test_the_rows_are_sorted_and_zeros_are_kept() -> None:
    rows = _good_document()["counts"]["directlyFollows"]
    assert [(r["objectType"], r["from"], r["to"]) for r in rows] == sorted(GOOD)
    assert {"objectType": "loan", "from": "return", "to": "request", "count": 0} in rows


def test_the_text_is_ascii_sorted_and_ends_in_one_newline() -> None:
    text = render_counts_document(_counts({("caf\u00e9", "a\u202eb", "c"): 9}), min_count=5)
    assert text.isascii() and text.endswith("}\n") and not text.endswith("\n\n")
    assert "\\u00e9" in text and "\\u202e" in text
    assert json.loads(text)["counts"]["directlyFollows"][0]["objectType"] == "caf\u00e9"


def test_the_document_round_trips_through_the_reader() -> None:
    read = load_counts_document(_good_text().encode("ascii"))
    assert (read.declaration_digest, read.min_count) == (_rows_digest(GOOD), 5)
    assert [dict(row) for row in read.rows] == _counts(GOOD).to_document()


def test_the_defaults_are_pinned() -> None:
    assert (DEFAULT_MIN_COUNT, MAX_MIN_COUNT, MAX_ROWS) == (5, 1_000, 16_384)


def test_the_command_line_spells_the_floor_as_this_module_does() -> None:
    from flux_engine.cli.commands import boundary

    assert (boundary.DEFAULT_MIN_COUNT, boundary.MAX_MIN_COUNT) == (
        DEFAULT_MIN_COUNT,
        MAX_MIN_COUNT,
    )


# ------------------------------------------------------------------------ the floor


@pytest.mark.parametrize("count", [1, 2, 3, 4])
def test_a_count_beneath_the_minimum_is_refused_and_nothing_is_written(
    tmp_path: Path, count: int
) -> None:
    table = {**GOOD, ("loan", "approve", "return"): count}
    target = tmp_path / "counts.json"
    error = _refused(lambda: write_counts_document(target, _counts(table), min_count=5))
    assert "loan" in str(error) and "approve" in str(error) and "return" in str(error)
    assert not target.exists() and list(tmp_path.iterdir()) == []


def test_a_zero_and_a_count_at_the_minimum_and_above_it_pass(tmp_path: Path) -> None:
    table = {("a", "x", "y"): 0, ("a", "y", "z"): 5, ("a", "z", "x"): 6}
    path = write_counts_document(tmp_path / "ok.json", _counts(table), min_count=5)
    assert read_counts_document(path).min_count == 5


def test_the_refusal_names_edges_and_never_counts(tmp_path: Path) -> None:
    table = {("a", "x", "y"): 37, ("a", "y", "z"): 61, ("a", "z", "x"): 900}
    error = _refused(lambda: refuse_small_counts(_counts(table), 1_000))
    text = str(error)
    for count in ("37", "61", "900"):
        assert count not in text
    assert "3 edges" in text and "'x'" in text and "'z'" in text


def test_a_refusal_for_many_edges_names_ten_and_counts_the_rest() -> None:
    table = {("t", f"a{index:02d}", "b"): 1 for index in range(14)}
    text = str(_refused(lambda: refuse_small_counts(_counts(table), 5)))
    assert "14 edges" in text and "and 4 more" in text
    assert "a09" in text and "a10" not in text


def test_a_lower_minimum_lets_a_small_count_through_and_is_recorded(tmp_path: Path) -> None:
    table = {("a", "x", "y"): 2}
    path = write_counts_document(tmp_path / "low.json", _counts(table), min_count=2)
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["counts"]["minCount"] == 2
    assert read_counts_document(path).min_count == 2


@pytest.mark.parametrize("floor", [0, -1, MAX_MIN_COUNT + 1, True, False, 5.0, "5", None])
def test_a_minimum_that_is_not_a_whole_number_from_one_to_a_thousand_is_refused(
    tmp_path: Path, floor: Any
) -> None:
    _refused(lambda: write_counts_document(tmp_path / "x.json", _counts(GOOD), min_count=floor))
    assert not (tmp_path / "x.json").exists()


@pytest.mark.parametrize("floor", [1, 5, 1_000])
def test_the_bounds_of_the_minimum_are_allowed(tmp_path: Path, floor: int) -> None:
    table = {("a", "x", "y"): 0, ("a", "y", "z"): 1_000}
    path = write_counts_document(tmp_path / "x.json", _counts(table), min_count=floor)
    assert read_counts_document(path).min_count == floor


# ------------------------------------------------------------------------ the writer


def test_the_document_is_written_with_mode_0600_and_is_the_rendered_text(tmp_path: Path) -> None:
    path = write_counts_document(tmp_path / "out.json", _counts(GOOD), min_count=5)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.read_text(encoding="ascii") == _good_text()


def test_a_taken_name_is_refused_and_left_as_it_was(tmp_path: Path) -> None:
    taken = tmp_path / "taken.json"
    taken.write_text("mine", encoding="utf-8")
    error = _refused(lambda: write_counts_document(taken, _counts(GOOD)))
    assert "taken" in str(error)
    assert taken.read_text(encoding="utf-8") == "mine"


def test_a_link_is_refused_even_a_dangling_one(tmp_path: Path) -> None:
    link = tmp_path / "link.json"
    link.symlink_to(tmp_path / "nowhere.json")
    _refused(lambda: write_counts_document(link, _counts(GOOD)))
    assert link.is_symlink() and not (tmp_path / "nowhere.json").exists()


def test_a_directory_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "folder"
    folder.mkdir()
    _refused(lambda: write_counts_document(folder, _counts(GOOD)))
    assert folder.is_dir() and list(folder.iterdir()) == []


def test_a_missing_directory_is_not_made(tmp_path: Path) -> None:
    error = _refused(lambda: write_counts_document(tmp_path / "nope" / "out.json", _counts(GOOD)))
    assert "no directory beside it" in str(error)
    assert not (tmp_path / "nope").exists()


def test_a_file_system_with_no_hard_links_is_refused_not_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_links(*args: Any, **kwargs: Any) -> None:
        raise OSError(errno.EPERM, "no hard links here")

    monkeypatch.setattr(os, "link", no_links)
    target = tmp_path / "out.json"
    error = _refused(lambda: write_counts_document(target, _counts(GOOD)))
    assert "without replacing" in str(error)
    assert not target.exists()


def test_a_name_no_file_can_have_is_refused(tmp_path: Path) -> None:
    _refused(lambda: write_counts_document(tmp_path / "a\x00b.json", _counts(GOOD)))


def test_a_document_the_reader_would_refuse_is_not_written(tmp_path: Path) -> None:
    table = {("a" * 2_000, "x", "y"): 9}
    target = tmp_path / "long.json"
    error = _refused(lambda: write_counts_document(target, _counts(table)))
    assert "would not be a document this reader reads" in str(error)
    assert not target.exists()


def test_no_rows_is_not_a_document(tmp_path: Path) -> None:
    target = tmp_path / "empty.json"
    _refused(lambda: write_counts_document(target, _counts({})))
    assert not target.exists()


# ------------------------------------------------------------------------ the reader


def _mutate(change: Any) -> Dict[str, Any]:
    document = _good_document()
    change(document)
    return document


def _set(path: List[Any], value: Any) -> Any:
    def apply(document: Dict[str, Any]) -> None:
        node: Any = document
        for step in path[:-1]:
            node = node[step]
        node[path[-1]] = value

    return apply


def _drop(path: List[Any]) -> Any:
    def apply(document: Dict[str, Any]) -> None:
        node: Any = document
        for step in path[:-1]:
            node = node[step]
        del node[path[-1]]

    return apply


ROW = ["counts", "directlyFollows", 0]
SHAPES = [
    ("an unknown envelope member", _set(["x"], 1), "the document"),
    ("no counts", _drop(["counts"]), "the document"),
    (
        "an unknown format",
        _set(["_schemaURL"], COUNTS_DOCUMENT_SCHEMA_URL.replace("1-0-0", "9-0-0")),
        "_schemaURL",
    ),
    ("a format that is not text", _set(["_schemaURL"], 3), "_schemaURL"),
    ("a producer that is not a URI", _set(["_producer"], "nowhere"), "_producer"),
    ("a producer that is not text", _set(["_producer"], 1), "_producer"),
    ("an unknown member of counts", _set(["counts", "x"], 1), "counts"),
    ("no minCount", _drop(["counts", "minCount"]), "counts"),
    ("minCount 0", _set(["counts", "minCount"], 0), "counts.minCount"),
    ("minCount past the bound", _set(["counts", "minCount"], 1_001), "counts.minCount"),
    ("minCount true", _set(["counts", "minCount"], True), "counts.minCount"),
    ("minCount as text", _set(["counts", "minCount"], "5"), "counts.minCount"),
    ("no declaration", _drop(["counts", "declaration"]), "counts"),
    (
        "an unknown member of declaration",
        _set(["counts", "declaration", "x"], 1),
        "counts.declaration",
    ),
    ("a digest that is not one", _set(["counts", "declaration", "digest"], "sha256:xyz"), "digest"),
    (
        "an upper-case digest",
        _set(["counts", "declaration", "digest"], "sha256:" + "AB" * 32),
        "digest",
    ),
    ("rows that are not a list", _set(["counts", "directlyFollows"], {}), "directlyFollows"),
    ("no rows", _set(["counts", "directlyFollows"], []), "directlyFollows"),
    ("a row that is not an object", _set(ROW, "x"), "directlyFollows[0]"),
    ("an unknown member of a row", _set(ROW + ["x"], 1), "directlyFollows[0]"),
    ("a row without count", _drop(ROW + ["count"]), "directlyFollows[0]"),
    ("a negative count", _set(ROW + ["count"], -1), "directlyFollows[0].count"),
    ("a count that is true", _set(ROW + ["count"], True), "directlyFollows[0].count"),
    ("a count as text", _set(ROW + ["count"], "9"), "directlyFollows[0].count"),
    ("a count past 2^53 - 1", _set(ROW + ["count"], 2**53), "count"),
    ("an empty object type", _set(ROW + ["objectType"], ""), "objectType"),
    ("a name that is not text", _set(ROW + ["from"], 1), "from"),
    ("a name that is not in normal form C", _set(ROW + ["to"], "cafe\u0301"), "normal form C"),
    ("a count beneath the floor", _set(ROW + ["count"], 3), "beneath its own minCount"),
]


@pytest.mark.parametrize(
    "change, place", [(c, p) for _, c, p in SHAPES], ids=[n for n, _, _ in SHAPES]
)
def test_every_wrong_shape_is_refused_with_its_place(
    tmp_path: Path, change: Any, place: str
) -> None:
    path = _file(tmp_path, _mutate(change))
    error = _refused(lambda: read_counts_document(path))
    assert place in str(error) and "counts.json" in str(error)


def test_rows_out_of_order_or_twice_are_refused(tmp_path: Path) -> None:
    document = _good_document()
    rows = document["counts"]["directlyFollows"]
    rows[0], rows[1] = rows[1], rows[0]
    error = _refused(lambda: read_counts_document(_file(tmp_path, document)))
    assert "out of order" in str(error) and "directlyFollows[1]" in str(error)
    twice = _good_document()
    twice["counts"]["directlyFollows"][1] = dict(twice["counts"]["directlyFollows"][0])
    assert "out of order" in str(
        _refused(lambda: read_counts_document(_file(tmp_path, twice, "t.json")))
    )


def test_more_rows_than_a_declaration_can_make_are_refused(tmp_path: Path) -> None:
    document = _good_document()
    document["counts"]["directlyFollows"] = [
        {"objectType": "t", "from": f"a{index:06d}", "to": "b", "count": 0}
        for index in range(MAX_ROWS + 1)
    ]
    error = _refused(lambda: read_counts_document(_file(tmp_path, document)))
    assert "more than 16384 rows" in str(error)


def test_the_most_rows_a_declaration_can_make_are_read(tmp_path: Path) -> None:
    table = {("t", f"a{index:06d}", "b"): 0 for index in range(MAX_ROWS)}
    path = write_counts_document(tmp_path / "wide.json", _counts(table))
    assert len(read_counts_document(path).rows) == MAX_ROWS


@pytest.mark.parametrize(
    "text, why",
    [
        ("", "not JSON"),
        ("[]", "not a JSON object"),
        ('{"a": 1.5}', "floating-point"),
        ('{"a": NaN}', "not finite"),
        ('{"a": 1, "a": 2}', "duplicate key"),
        ('{"a": 99999999999999999999}', "past 9007199254740991"),
        ('{"a": ' + "9" * 5000 + "}", "digits"),
    ],
)
def test_hostile_text_is_refused(tmp_path: Path, text: str, why: str) -> None:
    assert why in str(_refused(lambda: read_counts_document(_file(tmp_path, text))))


def test_a_file_that_is_not_utf8_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "bin.json"
    path.write_bytes(b"\xff\xfe")
    assert "not UTF-8" in str(_refused(lambda: read_counts_document(path)))


def test_a_file_past_the_byte_bound_is_refused(tmp_path: Path) -> None:
    path = _file(tmp_path, _good_text())
    error = _refused(lambda: read_counts_document(path, limits=CountsDocumentLimits(max_bytes=64)))
    assert "max_bytes" in str(error)


def test_nesting_and_long_strings_past_the_bounds_are_refused(tmp_path: Path) -> None:
    deep = _good_document()
    node: Any = "x"
    for _ in range(12):
        node = {"a": node}
    deep["counts"]["declaration"]["x"] = node
    assert "max_depth" in str(_refused(lambda: read_counts_document(_file(tmp_path, deep))))
    long = _good_document()
    long["counts"]["directlyFollows"][0]["objectType"] = "a" * 1_025
    assert "max_string_chars" in str(
        _refused(lambda: read_counts_document(_file(tmp_path, long, "long.json")))
    )


def test_a_name_with_more_than_30_combining_marks_in_a_row_is_refused_as_in_a_state_document(
    tmp_path: Path,
) -> None:
    document = _good_document()
    document["counts"]["directlyFollows"][0]["objectType"] = "a" + "\u0301" * 31
    error = _refused(lambda: read_counts_document(_file(tmp_path, document)))
    assert "more than 30 combining marks in a row" in str(error)


def test_the_bounds_must_be_whole_numbers_and_of_the_right_kind() -> None:
    _refused(lambda: CountsDocumentLimits(max_bytes=-1))
    _refused(lambda: CountsDocumentLimits(max_depth=1.5))  # type: ignore[arg-type]
    _refused(lambda: read_counts_document("x", limits=object()))  # type: ignore[arg-type]


def test_a_link_a_directory_a_pipe_and_a_missing_file_are_refused(tmp_path: Path) -> None:
    real = _file(tmp_path, _good_text(), "real.json")
    link = tmp_path / "link.json"
    link.symlink_to(real)
    folder = tmp_path / "folder.json"
    folder.mkdir()
    pipe = tmp_path / "pipe.json"
    os.mkfifo(pipe)
    for path in (link, folder, pipe, tmp_path / "gone.json", Path("/dev/zero")):
        _refused(lambda path=path: read_counts_document(path))  # type: ignore[misc]


def test_a_name_no_file_can_have_is_refused_on_reading(tmp_path: Path) -> None:
    _refused(lambda: read_counts_document(tmp_path / "a\x00b.json"))


def test_a_refusal_holds_no_frame_and_no_context_with_the_file(tmp_path: Path) -> None:
    marker = "zz-secret-name-58"
    document = _good_document()
    document["counts"]["directlyFollows"][0]["objectType"] = marker
    document["counts"]["directlyFollows"][0][marker] = 1
    path = _file(tmp_path, document)
    error = _refused(lambda: read_counts_document(path))
    assert marker not in str(error)
    assert error.__cause__ is None and error.__context__ is None
    frame = error.__traceback__
    while frame is not None:
        for value in frame.tb_frame.f_locals.values():
            assert marker not in repr(value)
        frame = frame.tb_next


def test_the_catalogued_title_names_both_documents() -> None:
    from flux_engine.concordance.errors import FLX_5044

    assert FLX_5044.title == "a boundary document cannot be written or read"


# ----------------------------------------------------- nothing of the log leaves


def _log_text(rng: random.Random, tag: str) -> Tuple[str, List[str]]:
    """A log whose every id, instant and attribute carries a marker, and the markers."""
    activities = ["open", "check", "close", "reopen"]
    objects = [f"{tag}-object-{index}-{rng.randrange(10**9)}" for index in range(rng.randint(5, 9))]
    events: List[Dict[str, Any]] = []
    markers = list(objects)
    for index in range(rng.randint(12, 30)):
        event_id = f"{tag}-event-{index}-{rng.randrange(10**9)}"
        note = f"{tag}-note-{index}-{rng.randrange(10**9)}"
        markers += [event_id, note]
        touched = rng.sample(objects, rng.randint(1, min(4, len(objects))))
        events.append(
            {
                "id": event_id,
                "type": rng.choice(activities),
                "time": f"2026-0{rng.randint(1, 9)}-{rng.randint(10, 28)}T0{rng.randint(0, 9)}:00:00Z",
                "attributes": [{"name": "note", "value": note}],
                "relationships": [{"objectId": item, "qualifier": "q"} for item in touched],
            }
        )
    document = {
        "objectTypes": [{"name": "item"}],
        "eventTypes": [{"name": name} for name in activities],
        "objects": [{"id": item, "type": "item"} for item in objects],
        "events": events,
    }
    return json.dumps(document), markers


@pytest.mark.parametrize("seed", range(25))
def test_nothing_of_the_log_is_in_the_document(tmp_path: Path, seed: int) -> None:
    rng = random.Random(seed)
    text, markers = _log_text(rng, f"zz{seed}")
    log_path = tmp_path / f"zz{seed}-log.json"
    log_path.write_text(text, encoding="utf-8")
    edges = {
        "item": [("open", "check"), ("check", "close"), ("close", "reopen"), ("open", "close")]
    }
    counts = directly_follows_counts(read_ocel_log(f"file://{log_path}"), edges)
    path = write_counts_document(tmp_path / "counts.json", counts, min_count=1)
    written = path.read_text(encoding="utf-8")
    for marker in markers:
        assert marker not in written
    assert str(log_path) not in written and log_path.name not in written
    document = json.loads(written)
    keys = set()
    stack: List[Any] = [document]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            keys |= set(node)
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    assert keys == {
        "_producer",
        "_schemaURL",
        "counts",
        "declaration",
        "digest",
        "directlyFollows",
        "minCount",
        "objectType",
        "from",
        "to",
        "count",
    }
    assert document["counts"]["directlyFollows"] == counts.to_document()


def test_a_refusal_for_a_small_count_holds_no_value_of_the_log(tmp_path: Path) -> None:
    rng = random.Random(7)
    text, markers = _log_text(rng, "zzq")
    log_path = tmp_path / "log.json"
    log_path.write_text(text, encoding="utf-8")
    counts = directly_follows_counts(
        read_ocel_log(f"file://{log_path}"), {"item": [("open", "check"), ("check", "open")]}
    )
    error = _refused(lambda: refuse_small_counts(counts, 1_000))
    for marker in markers:
        assert marker not in str(error)


def test_the_module_names_what_it_exports() -> None:
    for name in module.__all__:
        assert hasattr(module, name)


def test_a_copy_of_a_document_reads_the_same(tmp_path: Path) -> None:
    document = _good_document()
    assert (
        read_counts_document(_file(tmp_path, document)).rows
        == read_counts_document(_file(tmp_path, copy.deepcopy(document), "b.json")).rows
    )


# ------------------------------------------- the floor is held to objects, not to steps


def _log_file(tmp_path: Path, objects: List[List[str]]) -> str:
    """A log with one object per list, each taking its activities in order, one a day."""
    activities = sorted({name for steps in objects for name in steps})
    events: List[Dict[str, Any]] = []
    for who, steps in enumerate(objects):
        for when, name in enumerate(steps):
            events.append(
                {
                    "id": f"ev-{who}-{when}",
                    "type": name,
                    "time": f"2026-04-{when + 1:02d}T0{who % 10}:00:00Z",
                    "relationships": [{"objectId": f"ob-{who}"}],
                }
            )
    document = {
        "objectTypes": [{"name": "t"}],
        "eventTypes": [{"name": name} for name in activities],
        "objects": [{"id": f"ob-{who}", "type": "t"} for who in range(len(objects))],
        "events": events,
    }
    path = tmp_path / "log.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return f"file://{path}"


def test_the_counts_carry_the_objects_behind_each_edge_and_the_counts_are_unchanged(
    tmp_path: Path,
) -> None:
    uri = _log_file(tmp_path, [["a", "b", "a", "b"], ["a", "b"], ["b", "a"]])
    counts = directly_follows_counts(
        read_ocel_log(uri), {"t": [("a", "b"), ("b", "a"), ("a", "a")]}
    )
    assert dict(counts.counts) == {("t", "a", "b"): 3, ("t", "b", "a"): 2, ("t", "a", "a"): 0}
    assert counts.objects is not None
    assert dict(counts.objects) == {("t", "a", "b"): 2, ("t", "b", "a"): 2, ("t", "a", "a"): 0}


def test_one_object_that_repeats_a_step_does_not_stand_for_five(tmp_path: Path) -> None:
    uri = _log_file(tmp_path, [["a", "b"] * 6])
    counts = directly_follows_counts(read_ocel_log(uri), {"t": [("a", "b")]})
    assert counts.counts[("t", "a", "b")] == 6 and counts.objects[("t", "a", "b")] == 1  # type: ignore[index]
    target = tmp_path / "out.json"
    error = _refused(lambda: write_counts_document(target, counts, min_count=5))
    assert "fewer than 5 objects" in str(error) and "'a'" in str(error)
    assert not target.exists()


def test_a_self_loop_by_one_object_does_not_pass_either(tmp_path: Path) -> None:
    uri = _log_file(tmp_path, [["a"] * 12])
    counts = directly_follows_counts(read_ocel_log(uri), {"t": [("a", "a")]})
    assert counts.counts[("t", "a", "a")] == 11
    _refused(lambda: refuse_small_counts(counts, 5))


def test_enough_objects_pass_whatever_the_counts_are(tmp_path: Path) -> None:
    uri = _log_file(tmp_path, [["a", "b"]] * 5)
    counts = directly_follows_counts(read_ocel_log(uri), {"t": [("a", "b")]})
    refuse_small_counts(counts, 5)
    _refused(lambda: refuse_small_counts(counts, 6))


def test_an_edge_no_object_took_passes_beside_one_that_enough_took(tmp_path: Path) -> None:
    uri = _log_file(tmp_path, [["a", "b"]] * 5)
    counts = directly_follows_counts(read_ocel_log(uri), {"t": [("a", "b"), ("b", "a")]})
    refuse_small_counts(counts, 5)


def test_counts_built_by_hand_are_held_to_their_counts() -> None:
    assert _counts({("t", "a", "b"): 3}).objects is None
    _refused(lambda: refuse_small_counts(_counts({("t", "a", "b"): 3}), 5))


def test_no_document_is_built_that_holds_a_small_edge() -> None:
    small = DirectlyFollowsCounts(
        counts=MappingProxyType({("t", "a", "b"): 40}),
        objects=MappingProxyType({("t", "a", "b"): 2}),
    )
    for build in (
        lambda: counts_document(small, min_count=5),
        lambda: render_counts_document(small, min_count=5),
    ):
        _refused(build)


# --------------------------------------------- what can be known without the log


def test_the_floor_check_is_the_one_every_caller_uses() -> None:
    for good in (1, 5, 1_000):
        assert check_min_count(good) == good
    for bad in (0, -1, 1_001, True, 5.0, "5", None):
        _refused(lambda bad=bad: check_min_count(bad))  # type: ignore[misc]


def test_a_declaration_that_gives_a_document_past_the_readers_bounds_is_refused() -> None:
    astral = "\U0001f600" * 254
    wide = {
        f"{astral}{index:02d}": [(f"a{edge}", "b") for edge in range(256)] for index in range(64)
    }
    error = _refused(lambda: check_document_fits(wide, 5))
    assert "would give a document this reader does not read" in str(error)
    check_document_fits({"loan": [("a", "b")] * 1}, 5)


def test_the_largest_documents_that_fit_are_accepted() -> None:
    plain = {
        f"t{index:02d}" + "x" * 240: [(f"a{edge}", "b") for edge in range(256)]
        for index in range(64)
    }
    check_document_fits(plain, 5)


def test_an_output_that_cannot_be_written_is_found_before_anything_is_read(tmp_path: Path) -> None:
    taken = tmp_path / "taken.json"
    taken.write_text("x", encoding="utf-8")
    assert "taken" in str(_refused(lambda: check_output_name(taken)))
    assert "no directory beside it" in str(
        _refused(lambda: check_output_name(tmp_path / "no" / "x.json"))
    )
    link = tmp_path / "link.json"
    link.symlink_to(tmp_path / "nowhere.json")
    _refused(lambda: check_output_name(link))
    folder = tmp_path / "folder"
    folder.mkdir()
    _refused(lambda: check_output_name(folder))
    for bad in (None, 3, b"x"):
        _refused(lambda bad=bad: check_output_name(bad))  # type: ignore[misc]
    check_output_name(tmp_path / "fresh.json")


def test_a_directory_that_cannot_be_written_to_is_found_first(tmp_path: Path) -> None:
    folder = tmp_path / "locked"
    folder.mkdir()
    folder.chmod(0o500)
    try:
        if os.access(folder, os.W_OK):
            pytest.skip("this user can write to a read-only directory")
        error = _refused(lambda: check_output_name(folder / "x.json"))
        assert "cannot be written to" in str(error)
    finally:
        folder.chmod(0o700)


def test_the_writer_refuses_an_output_of_the_wrong_kind_not_a_type_error() -> None:
    for bad in (None, 3, b"x"):
        _refused(
            lambda bad=bad: write_counts_document(bad, _counts(GOOD))  # type: ignore[misc,arg-type]
        )


def test_a_file_system_that_cannot_link_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_links(*args: Any, **kwargs: Any) -> None:
        raise OSError(errno.EPERM, "no hard links here")

    monkeypatch.setattr(os, "link", no_links)
    error = _refused(lambda: write_counts_document(tmp_path / "x.json", _counts(GOOD)))
    assert "without replacing a name: " in str(error) and "hard links" in str(error)


# -------------------------------------------------------------------- the reader's checks


def test_the_bounds_of_the_counts_reader_must_be_whole_numbers_of_at_least_one() -> None:
    for name in ("max_bytes", "max_containers", "max_depth", "max_string_chars"):
        for bad in (0, -1, True, 1.5):
            error = _refused(lambda name=name, bad=bad: CountsDocumentLimits(**{name: bad}))  # type: ignore[misc]
            assert "counts document bounds" in str(error)


@pytest.mark.parametrize("producer", [":", "not a uri: x y", "1http://x", ""])
def test_a_producer_that_is_not_a_uri_is_refused(tmp_path: Path, producer: str) -> None:
    document = _good_document()
    document["_producer"] = producer
    _refused(lambda: read_counts_document(_file(tmp_path, document)))


@pytest.mark.parametrize("floor", [0, -1, 1_001, True, "5", 10**6])
def test_a_minimum_outside_one_to_a_thousand_says_so(tmp_path: Path, floor: Any) -> None:
    document = _good_document()
    document["counts"]["minCount"] = floor
    error = _refused(lambda: read_counts_document(_file(tmp_path, document)))
    assert "from 1 to 1000 at counts.minCount" in str(error)


def test_a_name_with_a_control_character_is_written_out_once_in_the_refusal() -> None:
    table = {("t\u0001x", "a", "b"): 1}
    error = _refused(lambda: refuse_small_counts(_counts(table), 5))
    assert "t\\u0001x" in str(error) and "t\\\\u0001x" not in str(error)


def test_one_patient_with_five_admissions_is_refused_under_the_default_floor(
    tmp_path: Path,
) -> None:
    """The case a count alone passes: five admit and discharge cycles of one object."""
    uri = _log_file(tmp_path, [["admit", "discharge"] * 5])
    counts = directly_follows_counts(read_ocel_log(uri), {"t": [("admit", "discharge")]})
    assert counts.counts[("t", "admit", "discharge")] == 5
    assert counts.objects[("t", "admit", "discharge")] == 1  # type: ignore[index]
    target = tmp_path / "out.json"
    error = _refused(lambda: write_counts_document(target, counts, min_count=DEFAULT_MIN_COUNT))
    assert "fewer than 5 objects" in str(error) and not target.exists()


def test_five_patients_with_one_admission_each_pass_the_default_floor(tmp_path: Path) -> None:
    uri = _log_file(tmp_path, [["admit", "discharge"]] * 5)
    counts = directly_follows_counts(read_ocel_log(uri), {"t": [("admit", "discharge")]})
    assert counts.counts[("t", "admit", "discharge")] == 5
    assert counts.objects[("t", "admit", "discharge")] == 5  # type: ignore[index]
    path = write_counts_document(tmp_path / "out.json", counts, min_count=DEFAULT_MIN_COUNT)
    assert read_counts_document(path).rows[0]["count"] == 5


def test_the_digest_is_the_hash_of_the_definition_over_the_rows_for_random_declarations() -> None:
    from flux_engine.concordance.boundary.event_declaration import declaration_digest

    rng = random.Random(3)
    names = ["a", "b", "caf\u00e9", "\U0001f600", "z", "\ue000", "\uffff", "A"]
    for _ in range(50):
        table = {
            (rng.choice(names), rng.choice(names), rng.choice(names)): 0
            for _ in range(rng.randint(1, 12))
        }
        types: Dict[str, List[Tuple[str, str]]] = {}
        for object_type, source, target in table:
            types.setdefault(object_type, []).append((source, target))
        assert declaration_digest(types) == _rows_digest(table)


def test_a_document_that_names_another_declaration_is_refused(tmp_path: Path) -> None:
    document = _good_document()
    document["counts"]["declaration"]["digest"] = "sha256:" + "11" * 32
    error = _refused(lambda: read_counts_document(_file(tmp_path, document)))
    assert "other than the rows answer" in str(error)


def test_a_document_with_a_row_dropped_or_added_names_another_declaration(tmp_path: Path) -> None:
    dropped = _good_document()
    del dropped["counts"]["directlyFollows"][1]
    _refused(lambda: read_counts_document(_file(tmp_path, dropped, "a.json")))
    added = _good_document()
    added["counts"]["directlyFollows"].append(
        {"objectType": "zz", "from": "a", "to": "b", "count": 0}
    )
    _refused(lambda: read_counts_document(_file(tmp_path, added, "b.json")))


def test_counts_whose_objects_do_not_agree_with_them_are_refused() -> None:
    table = {("t", "a", "b"): 7}
    cases = [
        {},  # a key missing
        {("t", "a", "b"): 0},  # a count with nobody behind it
        {("t", "a", "b"): 8},  # more objects than steps
        {("t", "a", "b"): 7, ("t", "x", "y"): 0},  # another key
    ]
    for objects in cases:
        built = DirectlyFollowsCounts(
            counts=MappingProxyType(table), objects=MappingProxyType(objects)
        )
        error = _refused(lambda built=built: refuse_small_counts(built, 5))  # type: ignore[misc]
        assert "do not agree" in str(error)
    agree = DirectlyFollowsCounts(
        counts=MappingProxyType(table), objects=MappingProxyType({("t", "a", "b"): 7})
    )
    refuse_small_counts(agree, 5)


def test_the_counts_do_not_print_themselves() -> None:
    built = DirectlyFollowsCounts(
        counts=MappingProxyType({("t", "a", "b"): 123456}),
        objects=MappingProxyType({("t", "a", "b"): 654321}),
    )
    assert "123456" not in repr(built) and "654321" not in repr(built)
