# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""How a delivery reads the rows of an emitted stream, line by line.

Each line of an emit is one JSON array. A delivery reads them with one decoder for the whole
stream (``json.loads`` with a keyword builds a new decoder for each call, which cost more than the
parse), and it takes a line as the decoder reads it only when the line is exactly one JSON value.
Anything else, a float, a malformed line, a byte order mark, leading or trailing white space, goes
to ``json.loads`` as before, so what a delivery returns or raises for any line is what it always
was. These tests hold it to that against the call it replaced.
"""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace
from typing import Any, Callable, Iterable, Iterator, List, Tuple
from unittest import mock

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.stages import deliver
from flux_engine.stages.deliver import _refuse_float, _rows_ahead, _rows_of, stream_rows

pytestmark = pytest.mark.unit


def _old_rows_of(lines: Iterable[bytes]) -> Iterator[List[Any]]:
    """The generator a delivery ran before the decoder was shared, line for line."""
    for line in lines:
        yield json.loads(line, parse_float=_refuse_float, parse_constant=_refuse_float)


def _outcome_of(rows: Callable[[], Iterator[List[Any]]]) -> Tuple[str, Any]:
    """The rows as text (``repr`` tells 1 from True and keeps the order of keys), or the error.

    Every path is called the same way, so a limit that depends on how deep the call is (Python's
    recursion limit) meets each of them at the same depth.
    """
    try:
        return "row", repr(list(rows()))
    except Exception as error:  # noqa: BLE001 - the class and the text are what is compared
        return type(error).__name__, str(error)


def _both(lines: List[bytes]) -> Tuple[Tuple[str, Any], Tuple[str, Any], Tuple[str, Any]]:
    """What the old generator, the file path and the run path give for the same lines."""
    data = b"\n".join(lines) + b"\n"  # a file ends its last line, so an empty line is a line
    outcome = SimpleNamespace(writer=SimpleNamespace(iter_lines=lambda: iter(lines)))
    old = _outcome_of(lambda: _old_rows_of(data.splitlines()))
    from_file = _outcome_of(lambda: _rows_of(data))
    from_run = _outcome_of(lambda: stream_rows(outcome))  # type: ignore[arg-type]
    return old, from_file, from_run


CLEAN = [
    b'[1,1,"c","2023-08-08","2023-08-08",null,"v1"]',
    b"[]",
    b"[0,-1,9223372036854775807,-9223372036854775808,123456789012345678901234567890]",
    b'["", "a b", "tab\\t", "quote\\"", "back\\\\slash", "\\u00e9\\u65e5\\ud83d\\ude00"]',
    '["é", "日本語", "😀"]'.encode("utf-8"),
    b'[true,false,null,[1,[2,[3,[]]]],{"k":[1,2],"j":{}}]',
    b'["a"]\r',
    b"  [1]  ",
    b"\t[2]",
]


def test_every_line_of_every_shape_is_the_row_json_loads_gives() -> None:
    old, from_file, from_run = _both(CLEAN)
    assert old[0] == "row"
    assert from_file == old == from_run


@pytest.mark.parametrize(
    "line",
    [
        b"[1.5]",
        b"[1e3]",
        b'[1,[2,{"a":0.1}]]',
        b"[NaN]",
        b"[Infinity]",
        b"[-Infinity]",
        b"[1.0, NaN]",
        b"[NaN, 1.5]",
        b"[1,",
        b"[1",
        b"",
        b"   ",
        b"1 2",
        b"[1] [2]",
        b"[1] x",
        b"[1,]",
        b"[,1]",
        b"[1,,2]",
        b'{"a":}',
        b'["unterminated',
        b'["bad \\q escape"]',
        b'["raw\x01control"]',
        b"\xef\xbb\xbf[1]",
        b"\xef\xbb\xbf",
        b"[1]\x00",
        b"\x00[1]",
        b"[\x00",
        b"\xff\xfe[\x001\x00]\x00",
        b"\xfe\xff\x00[\x001\x00]",
        b'["\xff"]',
        b'["\xc3"]',
        b'["\xed\xa0\x80"]',
        b"[" * 10000 + b"]" * 10000,
        b"[" * 100000,
        b"nul",
        b"[nul]",
        b"0123",
        b"-",
        b"+1",
    ],
    ids=lambda line: repr(line[:20]),
)
def test_a_line_that_is_not_one_clean_value_gives_what_it_always_gave(line: bytes) -> None:
    old, from_file, from_run = _both([b"[0]", line, b"[9]"])
    assert from_file == old == from_run


def test_the_first_bad_line_is_the_one_that_stops_the_stream_and_the_lines_before_it_are_read() -> (
    None
):
    lines = [b"[1]", b"[2]", b"[3.5]", b"[not json", b"[5]"]
    seen: List[Any] = []
    outcome = SimpleNamespace(writer=SimpleNamespace(iter_lines=lambda: iter(lines)))
    with pytest.raises(FluxError) as caught:
        for row in stream_rows(outcome):  # type: ignore[arg-type]
            seen.append(row)
    assert seen == [[1], [2]]
    assert caught.value.code.code == "FLX-3505" and "holds a float" in str(caught.value)


def test_a_line_is_read_when_the_row_is_asked_for_and_not_before() -> None:
    taken: List[int] = []

    def lines() -> Iterator[bytes]:
        for number in range(5):
            taken.append(number)
            yield b"[%d]" % number

    outcome = SimpleNamespace(writer=SimpleNamespace(iter_lines=lines))
    rows = stream_rows(outcome)  # type: ignore[arg-type]
    assert taken == []
    assert next(rows) == [0] and taken == [0]
    assert next(rows) == [1] and taken == [0, 1]


def test_a_failure_of_the_source_of_lines_is_the_stream_s_failure_after_the_rows_before_it() -> (
    None
):
    def lines() -> Iterator[bytes]:
        yield b"[1]"
        yield b"[2]"
        raise RuntimeError("the writer failed")

    outcome = SimpleNamespace(writer=SimpleNamespace(iter_lines=lines))
    rows = stream_rows(outcome)  # type: ignore[arg-type]
    assert next(rows) == [1] and next(rows) == [2]
    with pytest.raises(RuntimeError, match="the writer failed"):
        next(rows)


def test_a_stream_is_read_with_one_decoder_and_no_call_of_json_loads_for_a_clean_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    decoders = mock.Mock(wraps=json.JSONDecoder)
    loads = mock.Mock(wraps=json.loads)
    monkeypatch.setattr(json, "JSONDecoder", decoders)
    monkeypatch.setattr(json, "loads", loads)
    data = b"\n".join(b'[%d,"a"]' % number for number in range(500))
    assert list(_rows_of(data)) == [[number, "a"] for number in range(500)]
    assert decoders.call_count == 1, "one decoder for the stream, not one for each line"
    assert loads.call_count == 0, "a clean line is not given to json.loads"


def test_a_line_that_is_not_clean_is_given_to_json_loads_so_its_error_is_the_old_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loads = mock.Mock(wraps=json.loads)
    monkeypatch.setattr(json, "loads", loads)
    list(_rows_of(b"[1]\n  [2]  \n[3]"))
    assert [call.args[0] for call in loads.call_args_list] == [b"  [2]  "]


def test_a_line_nested_near_the_recursion_limit_gives_what_it_always_gave() -> None:
    """Where the limit stops a parse depends on how deep the call is; such a line is json.loads's."""
    limit = sys.getrecursionlimit()
    for depth in range(max(1, limit - 40), limit + 10):
        for middle in (b"", b"1.5"):
            line = b"[" * depth + middle + b"]" * depth
            old, from_file, from_run = _both([line])
            assert from_file == old == from_run, depth


def _ahead_of(blocks: List[bytes]) -> Tuple[str, Any]:
    return _outcome_of(lambda: _rows_ahead(lambda: blocks))


@pytest.mark.parametrize("stretch", [1, 20, 1 << 16])
def test_the_rows_read_ahead_are_the_rows_of_the_lines(
    monkeypatch: pytest.MonkeyPatch, stretch: int
) -> None:
    monkeypatch.setattr(deliver, "_AHEAD_BYTES", stretch)
    lines = [line + b"\n" for line in CLEAN]
    data = b"".join(lines)
    wanted = _outcome_of(lambda: _rows_of(data))
    assert wanted[0] == "row"
    assert _ahead_of([data]) == wanted
    assert _ahead_of([b"".join(lines[:4]), b"", b"".join(lines[4:])]) == wanted
    assert _ahead_of([data[:-1]]) == wanted, "a last line that is not ended"
    assert _ahead_of([]) == _ahead_of([b""]) == ("row", "[]")


@pytest.mark.parametrize("line", [b"[1.5]", b"[NaN]", b"[1,", b"", b"1 2", b'["\xff"]', b"[1],[2]"])
def test_a_bad_line_read_ahead_gives_what_the_line_gives(line: bytes) -> None:
    data = b"[0]\n" + line + b"\n[9]\n"
    wanted = _outcome_of(lambda: _rows_of(data))
    assert wanted[0] != "row" and _ahead_of([data]) == wanted
