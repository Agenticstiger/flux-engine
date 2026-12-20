# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The Kafka sink's Avro writer holds the converter and fastavro to the same bytes and refusals.

``avro_encoder`` turns a rendered value straight into Avro bytes: it takes the converter's own
checks and writes what ``fastavro`` writes for the converted value. These tests hold it to that for
every kind of field it writes: the same bytes for every value that converts, the same refusal for
every value that does not, and no writer at all for a schema it does not cover, which fastavro
then writes as before.
"""

from __future__ import annotations

import io
import random
from decimal import Decimal
from typing import Any, Callable, Dict

import pytest

pytest.importorskip("confluent_kafka")

from fastavro import parse_schema, schemaless_writer  # noqa: E402

from flux_engine.core.errors import FluxError  # noqa: E402
from flux_engine.sinks._kafka_serdes import (  # noqa: E402
    _MAX_DEPTH,
    _FramedAvro,
    avro_converter,
    avro_encoder,
)

pytestmark = pytest.mark.unit

_VALUE = {
    "type": "record",
    "name": "Value",
    "namespace": "t",
    "fields": [
        {"name": "device_id", "type": ["null", "long"], "default": None},
        {"name": "firmware", "type": ["null", "string"], "default": None},
    ],
}

#: A change event, as the sink writes one: two nullable nested records, a record that is always
#: there and plain text and integers.
ENVELOPE: Dict[str, Any] = {
    "type": "record",
    "name": "Envelope",
    "namespace": "t",
    "fields": [
        {"name": "before", "type": ["null", _VALUE], "default": None},
        {"name": "after", "type": ["null", "t.Value"], "default": None},
        {
            "name": "source",
            "type": {
                "type": "record",
                "name": "Source",
                "fields": [
                    {"name": "name", "type": "string"},
                    {"name": "ts_ms", "type": "long"},
                    {"name": "event_id", "type": ["null", "long"], "default": None},
                ],
            },
        },
        {"name": "op", "type": "string"},
        {"name": "ts_ms", "type": "long"},
    ],
}

#: One field of every type the writer covers, each in its plain and its nullable form.
EVERY_TYPE: Dict[str, Any] = {
    "type": "record",
    "name": "Every",
    "fields": [
        {"name": "text", "type": "string"},
        {"name": "maybe_text", "type": ["null", "string"], "default": None},
        {"name": "small", "type": "int"},
        {"name": "big", "type": "long"},
        {"name": "maybe_big", "type": ["null", "long"]},
        {"name": "flag", "type": "boolean"},
        {"name": "maybe_flag", "type": ["null", "boolean"], "default": None},
        {"name": "raw", "type": "bytes"},
        {"name": "maybe_raw", "type": ["null", "bytes"], "default": None},
        {"name": "day", "type": {"type": "int", "logicalType": "date"}},
        {"name": "maybe_day", "type": ["null", {"type": "int", "logicalType": "date"}]},
        {"name": "at_ms", "type": {"type": "long", "logicalType": "timestamp-millis"}},
        {"name": "at_us", "type": {"type": "long", "logicalType": "timestamp-micros"}},
        {"name": "local_ms", "type": {"type": "long", "logicalType": "local-timestamp-millis"}},
        {"name": "local_us", "type": {"type": "long", "logicalType": "local-timestamp-micros"}},
        {
            "name": "amount",
            "type": {"type": "bytes", "logicalType": "decimal", "precision": 10, "scale": 2},
        },
        {
            "name": "maybe_amount",
            "type": [
                "null",
                {"type": "bytes", "logicalType": "decimal", "precision": 5, "scale": 0},
            ],
            "default": None,
        },
        {"name": "last_first", "type": ["string", "null"]},
        {"name": "only", "type": ["string"]},
        {
            "name": "inner",
            "type": {"type": "record", "name": "Inner", "fields": ENVELOPE["fields"]},
        },
        {"name": "again", "type": ["null", "Inner"], "default": None},
    ],
}


def _converted_bytes(schema: Dict[str, Any], value: Any) -> bytes:
    """What the sink wrote before: the converter's value through fastavro."""
    convert = avro_converter(schema)
    parsed = parse_schema(schema)
    buffer = io.BytesIO()
    schemaless_writer(buffer, parsed, convert(value))
    return buffer.getvalue()


def _encoder(schema: Dict[str, Any]) -> Callable[[Any], bytes]:
    encode = avro_encoder(schema)
    assert encode is not None
    return encode


def _same(schema: Dict[str, Any], value: Any) -> None:
    """The encoder and the converter with fastavro agree: on the bytes, or on the refusal."""
    encode = _encoder(schema)
    try:
        expected: Any = _converted_bytes(schema, value)
    except FluxError as refusal:
        with pytest.raises(FluxError) as caught:
            encode(value)
        assert (caught.value.code, str(caught.value)) == (refusal.code, str(refusal)), value
        return
    except Exception as failure:  # noqa: BLE001 - fastavro's own, after a value converted
        with pytest.raises(type(failure)):
            encode(value)
        return
    assert encode(value) == expected, value


def _event(rng: random.Random) -> Dict[str, Any]:
    def some(then: Callable[[], Any]) -> Any:
        return then() if rng.random() < 0.6 else None

    return {
        "before": some(lambda: {"device_id": rng.randrange(10**6), "firmware": "v1"}),
        "after": some(
            lambda: {
                "device_id": rng.choice(
                    [0, -1, 63, 64, 8191, 8192, rng.randrange(-(10**9), 10**9)]
                ),
                "firmware": rng.choice(["", "v2", "é", "x" * 70, "日本語"]),
            }
        ),
        "source": {
            "name": rng.choice(["sim", "a-much-longer-name-than-the-rest" * 3]),
            "ts_ms": rng.choice([0, 1, 1_696_636_800_000, 2**62, -(2**62), 2**63 - 1, -(2**63)]),
            "event_id": rng.choice([None, 1, 12345678901]),
        },
        "op": rng.choice(["c", "u", "d", "r"]),
        "ts_ms": rng.randrange(2**41),
    }


def test_a_change_event_is_written_as_fastavro_writes_it() -> None:
    rng = random.Random(7)
    for _ in range(300):
        _same(ENVELOPE, _event(rng))


def test_an_event_with_a_null_where_none_is_taken_or_a_field_missing_is_refused_the_same() -> None:
    rng = random.Random(8)
    base = _event(rng)
    for broken in (
        {**base, "source": None},
        {**base, "op": None},
        {**base, "ts_ms": None},
        {**base, "source": {**base["source"], "name": None}},
        {k: v for k, v in base.items() if k != "op"},
        {k: v for k, v in base.items() if k != "source"},
        {**base, "source": {"name": "x", "ts_ms": 1}},
        {**base, "source": {"ts_ms": 1}},
        {**base, "after": "not a record"},
        {**base, "after": {"device_id": "7", "firmware": "v"}},
        {**base, "ts_ms": 2**63},
        {**base, "ts_ms": True},
        {**base, "op": ["c"]},
        "not a record",
        {},
    ):
        _same(ENVELOPE, broken)


def test_a_field_the_schema_does_not_list_is_left_out() -> None:
    value = {**_event(random.Random(9)), "extra": "x"}
    assert _encoder(ENVELOPE)(value) == _converted_bytes(ENVELOPE, value)


def _every(rng: random.Random) -> Dict[str, Any]:
    def maybe(value: Any) -> Any:
        return value if rng.random() < 0.6 else None

    amount = rng.choice(["0", "-0.00", "1234.50", "-0.01", "99999999.99", "-99999999.99", "7"])
    return {
        "text": rng.choice(["", "a", "é" * 40, "日本語", "x" * 200, "true"]),
        "maybe_text": maybe(rng.choice(["", "b", 12, True])),
        "small": rng.choice([0, -1, 1, 2**31 - 1, -(2**31)]),
        "big": rng.choice([0, -1, 2**63 - 1, -(2**63), rng.randrange(-(10**12), 10**12)]),
        "maybe_big": maybe(rng.randrange(10**15)),
        "flag": rng.random() < 0.5,
        "maybe_flag": maybe(rng.random() < 0.5),
        "raw": rng.choice(["", "AAEC", "/w==", "aGVsbG8="]),
        "maybe_raw": maybe("AAEC"),
        "day": rng.choice(["1969-12-31", "1970-01-01", "2024-02-29", "9999-12-31", "0001-01-01"]),
        "maybe_day": maybe("2000-01-01"),
        "at_ms": rng.choice(["2024-02-29T23:59:59.123Z", "1970-01-01T00:00:00Z"]),
        "at_us": "2024-02-29T23:59:59.123Z",
        "local_ms": "1969-12-31T23:59:59.999Z",
        "local_us": "1970-01-01T00:00:00.001Z",
        "amount": amount,
        "maybe_amount": maybe(rng.choice(["0", "-1", "127", "128", "-128", "-129", "99999"])),
        "last_first": rng.choice([None, "x"]),
        "only": rng.choice(["one", ""]),
        "inner": _event(rng),
        "again": maybe(_event(rng)),
    }


def test_every_type_is_written_as_fastavro_writes_it() -> None:
    rng = random.Random(11)
    for _ in range(300):
        _same(EVERY_TYPE, _every(rng))


def test_a_decimal_is_written_in_the_bytes_fastavro_picks_at_every_edge() -> None:
    schema = {
        "type": "record",
        "name": "D",
        "fields": [
            {
                "name": "x",
                "type": {"type": "bytes", "logicalType": "decimal", "precision": 20, "scale": 0},
            }
        ],
    }
    edges = [0, 1, -1, 127, 128, -127, -128, -129, 255, 256, -255, -256, -257, 32767, 32768]
    edges += [-32768, -32769, 2**63 - 1, -(2**63), 2**64, -(2**64), 10**19, -(10**19)]
    for number in edges:
        _same(schema, {"x": str(number)})
    for number in range(-1100, 1100):
        _same(schema, {"x": str(number)})


@pytest.mark.parametrize(
    "bad",
    [
        {"text": 5},
        {"text": b"x"},
        {"small": 2**31},
        {"small": -(2**31) - 1},
        {"small": "1"},
        {"big": 2**63},
        {"big": 1.5},
        {"flag": 1},
        {"flag": "true"},
        {"raw": "not base64!"},
        {"raw": 7},
        {"day": "2024-13-01"},
        {"day": 19782},
        {"at_ms": "yesterday"},
        {"at_ms": 5},
        {"amount": "1.234"},
        {"amount": "NaN"},
        {"amount": "abc"},
        {"amount": 12},
        {"maybe_amount": "100000"},
        {"text": None},
        {"flag": None},
        {"inner": None},
        {"inner": {}},
        {"again": "x"},
        {"last_first": 3},
        {"only": None},
    ],
    ids=lambda bad: next(iter(bad)) + "=" + repr(next(iter(bad.values())))[:12],
)
def test_a_value_the_converter_refuses_is_refused_the_same_way(bad: Dict[str, Any]) -> None:
    value = {**_every(random.Random(3)), **bad}
    _same(EVERY_TYPE, value)


def test_a_missing_field_is_refused_or_takes_its_null_default() -> None:
    value = _every(random.Random(5))
    for name in list(value):
        _same(EVERY_TYPE, {k: v for k, v in value.items() if k != name})


def test_a_string_fastavro_cannot_encode_fails_in_the_same_class() -> None:
    schema = {"type": "record", "name": "S", "fields": [{"name": "s", "type": "string"}]}
    with pytest.raises(UnicodeEncodeError):
        _encoder(schema)({"s": "a\ud800b"})
    with pytest.raises(UnicodeEncodeError):
        _converted_bytes(schema, {"s": "a\ud800b"})


def test_a_long_run_of_distinct_values_stays_exact() -> None:
    encode = _encoder(ENVELOPE)
    rng = random.Random(13)
    for _ in range(3000):
        value = _event(rng)
        value["source"]["ts_ms"] = rng.randrange(-(2**63), 2**63)
        value["ts_ms"] = rng.randrange(-(2**63), 2**63)
        assert encode(value) == _converted_bytes(ENVELOPE, value)


#: Every field the converter takes and the writer does not, with a value for it. Each keeps the
#: converter and fastavro, and each must still be written as before.
UNCOVERED = [
    ({"name": "x", "type": "string", "default": "none"}, {"x": "a"}),
    ({"name": "x", "type": ["null", "string"], "default": "set"}, {"x": "a"}),
    ({"name": "x", "type": "long", "default": 7}, {"x": 3}),
    ({"name": "x", "type": {"type": "string", "logicalType": "uuid"}}, {"x": "6f1c"}),
    ({"name": "x", "type": {"type": "string", "logicalType": "other"}}, {"x": "a"}),
    ({"name": "x", "type": {"type": "int", "logicalType": "time-millis"}}, {"x": 5}),
    ({"name": "x", "type": {"type": "long", "logicalType": "time-micros"}}, {"x": 5}),
    ({"name": "x", "type": {"type": "boolean", "logicalType": "other"}}, {"x": True}),
    ({"name": "x", "type": {"type": "bytes", "logicalType": "big-decimal"}}, {"x": "AAEC"}),
    ({"name": "x", "type": {"type": "bytes", "logicalType": "other"}}, {"x": "AAEC"}),
    ({"name": "x", "type": {"type": "int", "logicalType": "other"}}, {"x": 5}),
    ({"name": "x", "type": ["null", {"type": "int", "logicalType": "time-millis"}]}, {"x": 5}),
    (
        {
            "name": "x",
            "type": {
                "type": "record",
                "name": "In",
                "fields": [{"name": "y", "type": "string", "default": "d"}],
            },
        },
        {"x": {"y": "a"}},
    ),
]
_UNCOVERED_IDS = [f"uncovered-{n}" for n in range(len(UNCOVERED))]


@pytest.mark.parametrize(("field", "value"), UNCOVERED, ids=_UNCOVERED_IDS)
def test_a_schema_the_writer_does_not_cover_has_no_writer_and_is_written_as_before(
    field: Dict[str, Any], value: Dict[str, Any]
) -> None:
    schema = {"type": "record", "name": "N", "fields": [field, {"name": "z", "type": "long"}]}
    assert avro_encoder(schema) is None
    framed = _FramedAvro(
        "d",
        9,
        parse_schema(schema),
        avro_converter(schema),
        lambda: [],
        encode=avro_encoder(schema),
    )
    row = {**value, "z": 4}
    assert framed(row, topic="t") == b"\x00\x00\x00\x00\x09" + _converted_bytes(schema, row)


def test_an_absent_field_with_a_default_is_written_by_fastavro_when_the_writer_stands_aside() -> (
    None
):
    schema = {
        "type": "record",
        "name": "N",
        "fields": [
            {"name": "x", "type": "string", "default": "none"},
            {"name": "z", "type": "long"},
        ],
    }
    framed = _FramedAvro("d", 1, parse_schema(schema), avro_converter(schema), lambda: [])
    assert framed({"z": 4}, topic="t")[5:] == _converted_bytes(schema, {"z": 4})
    assert b"none" in framed({"z": 4}, topic="t")


def _nested(levels: int) -> Dict[str, Any]:
    schema: Any = {"name": "leaf", "type": "string"}
    for level in range(levels):
        schema = {
            "name": "f",
            "type": {"type": "record", "name": f"R{level}", "fields": [schema]},
        }
    return {"type": "record", "name": "Top", "fields": [schema]}


def _nested_value(levels: int) -> Dict[str, Any]:
    value: Any = {"leaf": "x"}
    for _ in range(levels):
        value = {"f": value}
    return {"f": value}


def test_a_schema_nested_up_to_the_bound_is_written_as_fastavro_writes_it() -> None:
    levels = _MAX_DEPTH - 2
    schema = _nested(levels)
    _same(schema, _nested_value(levels))


@pytest.mark.parametrize("levels", [_MAX_DEPTH + 1, 3000])
def test_a_schema_nested_past_the_bound_is_refused_whole_and_has_no_writer(levels: int) -> None:
    schema = _nested(levels)
    with pytest.raises(FluxError) as caught:
        avro_converter(schema)
    assert caught.value.code.code == "FLX-3515" and "deeper" in str(caught.value)
    assert avro_encoder(schema) is None


def test_a_schema_that_refers_to_itself_is_refused_not_overflowed() -> None:
    node = {
        "type": "record",
        "name": "Node",
        "fields": [
            {"name": "v", "type": "string"},
            {"name": "next", "type": ["null", "Node"], "default": None},
        ],
    }
    with pytest.raises(FluxError) as caught:
        avro_converter(node)
    assert caught.value.code.code == "FLX-3515" and "refers to itself" in str(caught.value)
    assert avro_encoder(node) is None


@pytest.mark.parametrize(
    "kind",
    [
        {"type": "enum", "name": "E", "symbols": ["A", "B"]},
        {"type": "fixed", "name": "F", "size": 4},
        {"type": "fixed", "name": "FD", "size": 8, "logicalType": "decimal", "precision": 5},
        "float",
        "double",
        "null",
        {"type": "array", "items": "string"},
        {"type": "map", "values": "string"},
        ["null", "string", "long"],
        ["string", "long"],
        ["null"],
        ["null", "null"],
        {"type": ["null", "string"]},
    ],
    ids=lambda kind: str(kind)[:30],
)
def test_a_type_the_converter_refuses_is_refused_by_it_and_has_no_writer(kind: Any) -> None:
    schema = {"type": "record", "name": "N", "fields": [{"name": "x", "type": kind}]}
    try:
        avro_converter(schema)
    except FluxError as refusal:
        assert refusal.code.code == "FLX-3515" and "'x'" in str(refusal)
    assert avro_encoder(schema) is None


def test_two_records_of_one_short_name_are_left_to_fastavro_which_resolves_names_as_avro_does() -> (
    None
):
    schema = {
        "type": "record",
        "name": "Top",
        "fields": [
            {
                "name": "a",
                "type": {
                    "type": "record",
                    "name": "Foo",
                    "namespace": "x",
                    "fields": [{"name": "qty", "type": "long"}],
                },
            },
            {
                "name": "b",
                "type": {
                    "type": "record",
                    "name": "Foo",
                    "fields": [{"name": "qty", "type": "string"}],
                },
            },
            {
                "name": "c",
                "type": {
                    "type": "record",
                    "name": "Inner",
                    "namespace": "x",
                    "fields": [
                        {"name": "r", "type": "Foo"},
                        {"name": "approved", "type": "boolean"},
                    ],
                },
            },
        ],
    }
    assert avro_encoder(schema) is None
    row = {"a": {"qty": 1}, "b": {"qty": "x"}, "c": {"r": {"qty": "12"}, "approved": False}}
    framed = _FramedAvro("d", 1, parse_schema(schema), avro_converter(schema), lambda: [])
    with_writer = _FramedAvro(
        "d", 1, parse_schema(schema), avro_converter(schema), lambda: [], avro_encoder(schema)
    )
    outcomes = []
    for sink in (framed, with_writer):
        with pytest.raises(FluxError) as caught:
            sink(row, topic="t")
        outcomes.append((caught.value.code.code, str(caught.value)))
    assert outcomes[0] == outcomes[1]


def test_a_union_with_null_in_either_place_and_a_record_branch_is_written_as_fastavro_does() -> (
    None
):
    inner = {"type": "record", "name": "Inner", "fields": [{"name": "y", "type": "long"}]}
    schema = {
        "type": "record",
        "name": "U",
        "fields": [
            {"name": "a", "type": ["null", inner]},
            {"name": "b", "type": ["Inner", "null"]},
            {"name": "c", "type": ["long"]},
        ],
    }
    for a in (None, {"y": 1}):
        for b in (None, {"y": -2}):
            _same(schema, {"a": a, "b": b, "c": 3})
    _same(schema, {"a": {"y": "no"}, "b": None, "c": 3})
    _same(schema, {"a": None, "b": None, "c": None})


def test_a_framed_value_is_the_same_with_or_without_the_writer() -> None:
    rng = random.Random(17)
    parsed = parse_schema(ENVELOPE)
    convert = avro_converter(ENVELOPE)
    plain = _FramedAvro("d", 42, parsed, convert, lambda: [])
    fast = _FramedAvro("d", 42, parsed, convert, lambda: [], encode=avro_encoder(ENVELOPE))
    for _ in range(100):
        value = _event(rng)
        assert fast(value, topic="t") == plain(value, topic="t")
    assert fast(_event(rng), topic="t").startswith(b"\x00\x00\x00\x00\x2a")


def test_a_framed_value_that_fastavro_cannot_write_is_a_registry_failure_either_way() -> None:
    schema = {"type": "record", "name": "S", "fields": [{"name": "s", "type": "string"}]}
    parsed, convert = parse_schema(schema), avro_converter(schema)
    for encode in (None, avro_encoder(schema)):
        framed = _FramedAvro("d", 1, parsed, convert, lambda: [], encode=encode)
        with pytest.raises(FluxError) as caught:
            framed({"s": "a\ud800b"}, topic="t")
        assert caught.value.code.code == "FLX-3505" and "UnicodeEncodeError" in str(caught.value)


def test_a_refusal_in_a_later_field_wins_over_a_failure_of_the_library_in_an_earlier_one() -> None:
    schema = {
        "type": "record",
        "name": "S",
        "fields": [{"name": "a", "type": "string"}, {"name": "b", "type": "long"}],
    }
    parsed, convert = parse_schema(schema), avro_converter(schema)
    seen = []
    framed = None
    for encode in (None, avro_encoder(schema)):
        framed = _FramedAvro("d", 1, parsed, convert, lambda: [], encode=encode)
        with pytest.raises(FluxError) as caught:
            framed({"a": "\ud800", "b": "x"}, topic="t")
        seen.append((caught.value.code.code, str(caught.value)))
    assert seen[0] == seen[1] and seen[0][0] == "FLX-3515" and "'b'" in seen[0][1]
    assert framed is not None and framed.stood_aside == 1


def test_a_timestamp_over_int_is_left_to_fastavro_as_it_always_was() -> None:
    schema = {
        "type": "record",
        "name": "T",
        "fields": [
            {"name": "t", "type": ["null", {"type": "int", "logicalType": "timestamp-millis"}]}
        ],
    }
    assert avro_encoder(schema) is None
    parsed, convert = parse_schema(schema), avro_converter(schema)
    outcomes = []
    for encode in (None, avro_encoder(schema)):
        framed = _FramedAvro("d", 1, parsed, convert, lambda: [], encode=encode)
        with pytest.raises(FluxError) as caught:
            framed({"t": "2024-01-01T00:00:00Z"}, topic="t")
        outcomes.append((caught.value.code.code, str(caught.value)))
    assert outcomes[0] == outcomes[1]


def test_decimals_and_dates_read_back_through_the_library() -> None:
    from fastavro import schemaless_reader

    encode = _encoder(EVERY_TYPE)
    value = _every(random.Random(21))
    parsed = parse_schema(EVERY_TYPE)
    read: Any = schemaless_reader(io.BytesIO(encode(value)), parsed)
    assert read["amount"] == Decimal(value["amount"]) and read["day"].isoformat() == value["day"]
