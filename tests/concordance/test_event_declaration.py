# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The declaration of an event-log question: which activity follows which, per object type.

The file is the owner's, read as hostile input. The pins are: a good file reads to its edges in
normal form C and one digest however it is spelled, every way a file can be wrong is a refusal
(``FLX-5045``) that names the file and the place and never a value, and nothing of the file hangs
off a refusal.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Any, Dict, List

import pytest

from flux_engine.concordance.boundary.event_declaration import (
    EVENT_LOG_DECLARATION_SCHEMA_URL,
    DeclarationLimits,
    read_event_log_declaration,
)
from flux_engine.concordance.errors import FLX_5045, OWNED_CODES
from flux_engine.core.errors import FluxError

pytestmark = pytest.mark.unit

MARKER = "zz-marker-name-73"


def _good() -> Dict[str, Any]:
    return {
        "_schemaURL": EVENT_LOG_DECLARATION_SCHEMA_URL,
        "objectTypes": [
            {
                "name": "loan",
                "edges": [
                    {"from": "request", "to": "approve"},
                    {"from": "approve", "to": "return"},
                ],
            },
            {"name": "member", "edges": [{"from": "join", "to": "renew"}]},
        ],
    }


def _write(tmp_path: Path, document: Any, name: str = "declaration.json") -> Path:
    path = tmp_path / name
    text = document if isinstance(document, str) else json.dumps(document)
    path.write_text(text, encoding="utf-8")
    return path


def _refused(path: Path, **kwargs: Any) -> FluxError:
    with pytest.raises(FluxError) as caught:
        read_event_log_declaration(path, **kwargs)
    assert caught.value.code.code == "FLX-5045", str(caught.value)
    return caught.value


# ------------------------------------------------------------------ a good file


def test_a_good_declaration_reads_to_its_edges_sorted(tmp_path: Path) -> None:
    declaration = read_event_log_declaration(_write(tmp_path, _good()))
    assert dict(declaration.edges) == {
        "loan": (("approve", "return"), ("request", "approve")),
        "member": (("join", "renew"),),
    }
    assert declaration.edge_count == 3
    assert declaration.digest.startswith("sha256:") and len(declaration.digest) == 71


def test_the_digest_is_that_of_the_normalised_sorted_declaration(tmp_path: Path) -> None:
    declaration = read_event_log_declaration(_write(tmp_path, _good()))
    normal = {
        "_schemaURL": EVENT_LOG_DECLARATION_SCHEMA_URL,
        "objectTypes": [
            {
                "name": "loan",
                "edges": [
                    {"from": "approve", "to": "return"},
                    {"from": "request", "to": "approve"},
                ],
            },
            {"name": "member", "edges": [{"from": "join", "to": "renew"}]},
        ],
    }
    text = json.dumps(normal, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert declaration.digest == "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_two_spellings_of_one_question_have_one_digest(tmp_path: Path) -> None:
    """Order, white space and Unicode form are not part of the question."""
    first = _good()
    second = copy.deepcopy(first)
    second["objectTypes"].reverse()
    second["objectTypes"][1]["edges"].reverse()
    second["objectTypes"][0]["name"] = "member"
    text = json.dumps(second, indent=4)
    a = read_event_log_declaration(_write(tmp_path, first, "a.json"))
    b = read_event_log_declaration(_write(tmp_path, text, "b.json"))
    assert a.digest == b.digest
    composed = _good()
    composed["objectTypes"][0]["name"] = "caf\u00e9"
    decomposed = copy.deepcopy(composed)
    decomposed["objectTypes"][0]["name"] = "cafe\u0301"
    c = read_event_log_declaration(_write(tmp_path, composed, "c.json"))
    d = read_event_log_declaration(_write(tmp_path, decomposed, "d.json"))
    assert c.digest == d.digest
    assert "caf\u00e9" in c.edges and "caf\u00e9" in d.edges


def test_a_different_question_has_a_different_digest(tmp_path: Path) -> None:
    other = _good()
    other["objectTypes"][1]["edges"][0]["to"] = "lapse"
    a = read_event_log_declaration(_write(tmp_path, _good(), "a.json"))
    b = read_event_log_declaration(_write(tmp_path, other, "b.json"))
    assert a.digest != b.digest


def test_a_file_name_may_be_a_string_or_a_path(tmp_path: Path) -> None:
    path = _write(tmp_path, _good())
    assert read_event_log_declaration(str(path)).digest == read_event_log_declaration(path).digest


def test_an_edge_from_an_activity_to_itself_is_allowed(tmp_path: Path) -> None:
    document = _good()
    document["objectTypes"][0]["edges"][0] = {"from": "retry", "to": "retry"}
    declaration = read_event_log_declaration(_write(tmp_path, document))
    assert ("retry", "retry") in declaration.edges["loan"]


# ----------------------------------------------------------- a file that is wrong


def _mutated(change: Any) -> Dict[str, Any]:
    document = _good()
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


SHAPES = [
    ("no object types", _set(["objectTypes"], []), "objectTypes"),
    ("object types not a list", _set(["objectTypes"], {"a": "x"}), "objectTypes"),
    ("an unknown member", _set(["extra"], "x"), "top level"),
    ("no _schemaURL", _drop(["_schemaURL"]), "_schemaURL"),
    (
        "an unknown version",
        _set(["_schemaURL"], EVENT_LOG_DECLARATION_SCHEMA_URL.replace("1-0-0", "2-0-0")),
        "format or version",
    ),
    ("a schema URL that is not text", _set(["_schemaURL"], ["x"]), "format or version"),
    ("an object type that is not an object", _set(["objectTypes", 0], "loan"), "objectTypes[0]"),
    (
        "an unknown member of an object type",
        _set(["objectTypes", 0, "color"], "x"),
        "objectTypes[0]",
    ),
    ("no name", _drop(["objectTypes", 0, "name"]), "objectTypes[0]"),
    ("an empty name", _set(["objectTypes", 0, "name"], ""), "objectTypes[0].name"),
    ("a name that is not text", _set(["objectTypes", 1, "name"], ["m"]), "objectTypes[1].name"),
    ("an object type with no edges", _set(["objectTypes", 1, "edges"], []), "objectTypes[1].edges"),
    ("edges that are not a list", _set(["objectTypes", 0, "edges"], "x"), "objectTypes[0].edges"),
    ("an edge that is not an object", _set(["objectTypes", 0, "edges", 1], ["a", "b"]), "edges[1]"),
    ("an edge with no to", _drop(["objectTypes", 0, "edges", 0, "to"]), "edges[0]"),
    ("an edge with an unknown member", _set(["objectTypes", 0, "edges", 1, "n"], "x"), "edges[1]"),
    ("an empty activity", _set(["objectTypes", 0, "edges", 0, "from"], ""), "edges[0].from"),
    (
        "an activity that is not text",
        _set(["objectTypes", 0, "edges", 1, "to"], None),
        "edges[1].to",
    ),
    (
        "an object type twice",
        _set(["objectTypes", 1, "name"], "loan"),
        "objectTypes[1].name",
    ),
    (
        "an edge twice",
        _set(["objectTypes", 0, "edges", 1], {"from": "request", "to": "approve"}),
        "edges[1]",
    ),
    (
        "an object type twice once normalised",
        _set(["objectTypes", 1, "name"], "lo\u0061n"),
        "objectTypes[1].name",
    ),
]


@pytest.mark.parametrize(
    "change, place", [(c, p) for _, c, p in SHAPES], ids=[n for n, _, _ in SHAPES]
)
def test_every_wrong_shape_is_refused_with_its_place(
    tmp_path: Path, change: Any, place: str
) -> None:
    error = _refused(_write(tmp_path, _mutated(change)))
    assert place in str(error)
    assert "declaration.json" in str(error)


def test_two_spellings_of_one_activity_are_refused(tmp_path: Path) -> None:
    document = _good()
    document["objectTypes"][0]["edges"][0] = {"from": "caf\u00e9", "to": "approve"}
    document["objectTypes"][1]["edges"][0] = {"from": "cafe\u0301", "to": "renew"}
    error = _refused(_write(tmp_path, document))
    assert "two spellings" in str(error) and "edges[0].from" in str(error)


def test_two_names_that_are_one_once_normalised_are_refused_as_object_types(
    tmp_path: Path,
) -> None:
    document = _good()
    document["objectTypes"][0]["name"] = "caf\u00e9"
    document["objectTypes"][1]["name"] = "cafe\u0301"
    error = _refused(_write(tmp_path, document))
    assert "twice" in str(error) and "objectTypes[1].name" in str(error)


def test_a_name_that_is_not_unicode_is_refused(tmp_path: Path) -> None:
    text = json.dumps(_good()).replace('"loan"', '"\\ud800"')
    error = _refused(_write(tmp_path, text))
    assert "not Unicode" in str(error)


# --------------------------------------------------------------------- hostile files


@pytest.mark.parametrize(
    "text, why",
    [
        ("", "not JSON"),
        ("{", "not JSON"),
        ("[]", "not a JSON object"),
        ('"text"', "not a JSON object"),
        ("null", "not a JSON object"),
        ("1", "holds a number"),
        ("1.5", "holds a number"),
        ('{"a": NaN}', "holds a number"),
        ('{"a": Infinity}', "holds a number"),
        ('{"a": -Infinity}', "holds a number"),
        ('{"a": 1}', "holds a number"),
        ('{"a": 1.0}', "holds a number"),
        ('{"a": 1e3}', "holds a number"),
        ('{"a": 1, "a": 2}', "holds a number"),
        ('{"a": "x", "a": "y"}', "duplicate key"),
        ("\ufeff{}", "byte order mark"),
    ],
)
def test_hostile_text_is_refused(tmp_path: Path, text: str, why: str) -> None:
    error = _refused(_write(tmp_path, text))
    assert why in str(error)


def test_a_number_anywhere_in_a_declaration_is_refused(tmp_path: Path) -> None:
    document = _good()
    document["objectTypes"][0]["edges"][0]["weight"] = 3
    error = _refused(_write(tmp_path, document))
    assert "holds a number" in str(error)


def test_a_key_twice_in_the_declaration_is_refused(tmp_path: Path) -> None:
    text = (
        '{"_schemaURL": "' + EVENT_LOG_DECLARATION_SCHEMA_URL + '", "objectTypes": [], '
        '"objectTypes": []}'
    )
    assert "duplicate key" in str(_refused(_write(tmp_path, text)))


def test_a_file_that_is_not_utf8_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "bin.json"
    path.write_bytes(b"\xff\xfe{}")
    assert "not UTF-8" in str(_refused(path))


def test_a_file_past_the_byte_bound_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, _good())
    error = _refused(path, limits=DeclarationLimits(max_bytes=64))
    assert "max_bytes" in str(error)


def test_a_file_past_the_bracket_bound_is_refused_before_it_is_parsed(tmp_path: Path) -> None:
    text = "[" * 50 + "]" * 50
    error = _refused(_write(tmp_path, text), limits=DeclarationLimits(max_containers=40))
    assert "max_containers" in str(error)


def test_nesting_past_the_bound_is_refused(tmp_path: Path) -> None:
    deep: Any = "x"
    for _ in range(10):
        deep = {"a": deep}
    document = _good()
    document["objectTypes"][0]["name"] = deep
    error = _refused(_write(tmp_path, document))
    assert "max_depth" in str(error)


@pytest.mark.parametrize(
    "raised, why",
    [
        (RecursionError("depth"), "nested too deeply"),
        (MemoryError(), "too large to read"),
        (ValueError("odd"), "could not be read as JSON"),
    ],
)
def test_a_parser_that_gives_up_is_refused_the_same_way_on_every_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raised: BaseException, why: str
) -> None:
    """How deep an interpreter can parse differs; the refusal and its words do not."""

    def gives_up(*args: object, **kwargs: object) -> None:
        raise raised

    path = _write(tmp_path, _good())
    monkeypatch.setattr(json, "loads", gives_up)
    error = _refused(path)
    assert why in str(error)
    assert error.__cause__ is None and error.__context__ is None


def test_a_name_longer_than_the_bound_is_refused(tmp_path: Path) -> None:
    document = _good()
    document["objectTypes"][0]["edges"][0]["to"] = "a" * 257
    error = _refused(_write(tmp_path, document))
    assert "max_string_chars" in str(error)
    document["objectTypes"][0]["edges"][0]["to"] = "a" * 256
    assert read_event_log_declaration(_write(tmp_path, document, "ok.json"))


def test_a_key_longer_than_the_bound_is_refused(tmp_path: Path) -> None:
    text = '{"' + "k" * 300 + '": "x"}'
    assert "max_string_chars" in str(_refused(_write(tmp_path, text)))


def test_too_many_object_types_are_refused(tmp_path: Path) -> None:
    document = _good()
    document["objectTypes"] = [
        {"name": f"t{index}", "edges": [{"from": "a", "to": "b"}]} for index in range(65)
    ]
    error = _refused(_write(tmp_path, document))
    assert "more than 64 object types" in str(error)
    document["objectTypes"].pop()
    assert len(read_event_log_declaration(_write(tmp_path, document, "ok.json")).edges) == 64


def test_too_many_edges_for_one_object_type_are_refused(tmp_path: Path) -> None:
    document = _good()
    document["objectTypes"][0]["edges"] = [{"from": f"a{index}", "to": "b"} for index in range(257)]
    error = _refused(_write(tmp_path, document))
    assert "more than 256 edges" in str(error)
    document["objectTypes"][0]["edges"].pop()
    assert read_event_log_declaration(_write(tmp_path, document, "ok.json")).edge_count == 257


def test_the_bounds_must_be_whole_numbers_of_at_least_one() -> None:
    for name in ("max_bytes", "max_containers", "max_depth", "max_string_chars"):
        for bad in (0, -1, True, 1.5, "1"):
            with pytest.raises(ValueError):
                DeclarationLimits(**{name: bad})  # type: ignore[arg-type]
    with pytest.raises(FluxError) as caught:
        read_event_log_declaration("x", limits=object())  # type: ignore[arg-type]
    assert caught.value.code.code == "FLX-5045"


# ----------------------------------------------------------------- the file system


def test_a_missing_file_is_refused_and_named(tmp_path: Path) -> None:
    error = _refused(tmp_path / "nope.json")
    assert "nope.json" in str(error) and "does not exist" in str(error)


def test_a_link_is_refused(tmp_path: Path) -> None:
    real = _write(tmp_path, _good(), "real.json")
    link = tmp_path / "link.json"
    link.symlink_to(real)
    assert "cannot be opened" in str(_refused(link))


def test_a_dangling_link_is_refused(tmp_path: Path) -> None:
    link = tmp_path / "link.json"
    link.symlink_to(tmp_path / "gone.json")
    _refused(link)


def test_a_directory_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "folder.json"
    folder.mkdir()
    _refused(folder)


def test_a_pipe_is_refused(tmp_path: Path) -> None:
    pipe = tmp_path / "pipe.json"
    os.mkfifo(pipe)
    assert stat.S_ISFIFO(pipe.lstat().st_mode)
    _refused(pipe)


def test_a_device_is_refused() -> None:
    _refused(Path("/dev/zero"))


def test_a_name_no_file_can_have_is_refused(tmp_path: Path) -> None:
    _refused(tmp_path / "a\x00b.json")


def test_a_path_of_the_wrong_kind_is_refused() -> None:
    with pytest.raises(FluxError) as caught:
        read_event_log_declaration(3)  # type: ignore[arg-type]
    assert caught.value.code.code == "FLX-5045"


def test_a_long_path_is_cut_in_a_refusal(tmp_path: Path) -> None:
    path = tmp_path / ("n" * 150) / ("m" * 150) / "missing.json"
    assert "..." in str(_refused(path))


def test_a_control_character_in_a_path_is_written_out(tmp_path: Path) -> None:
    error = _refused(tmp_path / "a\u202eb.json")
    assert "\u202e" not in str(error) and "\\u202e" in str(error)


# ------------------------------------------------------- nothing of the file survives


def _marked_documents(folder: Path) -> List[Path]:
    extra = _good()
    extra["objectTypes"][0]["name"] = MARKER
    extra["objectTypes"][1]["name"] = MARKER
    unknown = _good()
    unknown[MARKER] = "x"
    nested_unknown = _good()
    nested_unknown["objectTypes"][0][MARKER] = "x"
    wrong_version = _good()
    wrong_version["_schemaURL"] = MARKER
    twice = '{"' + MARKER + '": "a", "' + MARKER + '": "b"}'
    numeric = _good()
    numeric["objectTypes"][0][MARKER] = 1
    spelled = _good()
    spelled["objectTypes"][0]["edges"][0] = {"from": MARKER + "\u00e9", "to": "x"}
    spelled["objectTypes"][1]["edges"][0] = {"from": MARKER + "e\u0301", "to": "y"}
    texts: List[Any] = [extra, unknown, nested_unknown, wrong_version, twice, numeric, spelled]
    return [_write(folder, text, f"marked{index}.json") for index, text in enumerate(texts)]


def test_no_refusal_repeats_a_value_of_the_file(tmp_path: Path) -> None:
    for path in _marked_documents(tmp_path):
        error = _refused(path)
        assert MARKER not in str(error), path.name


def test_a_refusal_holds_no_frame_and_no_context_with_the_file(tmp_path: Path) -> None:
    for path in _marked_documents(tmp_path):
        error = _refused(path)
        assert error.__cause__ is None and error.__context__ is None
        frame = error.__traceback__
        while frame is not None:
            for value in frame.tb_frame.f_locals.values():
                assert MARKER not in repr(value), path.name
            frame = frame.tb_next


def test_the_code_is_catalogued() -> None:
    assert FLX_5045 in OWNED_CODES
    assert FLX_5045.title == "an event log declaration cannot be read"
