# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The Kafka sink's records: keys, event time, headers, rows and Debezium's envelope (ADR 0038)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.sinks import _kafka_records
from flux_engine.sinks._kafka_records import (
    BATCH_ROWS,
    ENVELOPE_SOURCE_FIELDS,
    KafkaRecord,
    RecordBatch,
    RecordBuilder,
    encode_key,
    epoch_ms,
    headers_for,
)
from flux_engine.sinks._kafka_serdes import plain_json
from flux_engine.sinks._kafka_shape import Envelope, ShapeSettings, StreamShape, stream_shapes

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "kafka-devices"
DIGEST = "sha256:" + "ab" * 32
DAY = 86_400_000


def refusal(call: Any) -> str:
    with pytest.raises(FluxError) as caught:
        call()
    assert caught.value.code.code == "FLX-3513"
    return str(caught.value)


def shape_of(
    columns: Sequence[Tuple[str, str]],
    *,
    key: Sequence[str],
    timestamp: Optional[str],
    default: Optional[str] = None,
    envelope: Optional[Envelope] = None,
    key_format: str = "string",
    role: str = "table",
) -> StreamShape:
    return StreamShape(
        expose_id="thing",
        role=role,
        topic="sim.thing",
        columns=tuple(name for name, _ in columns),
        types=tuple(kind for _, kind in columns),
        key_columns=tuple(key),
        key_format=key_format,
        timestamp_column=timestamp,
        timestamp_default=default,
        envelope=envelope,
        compacted=role == "snapshot",
        subject=None,
        product_ref="fleet.devices",
        simulation_id="sim-devices",
        contract_digest=DIGEST,
    )


def builder(shape: StreamShape) -> RecordBuilder:
    return RecordBuilder(shape, run_id="run-1", output_digest=DIGEST, engine_version="9.9.9")


# --- epoch_ms --------------------------------------------------------------------------------


def test_a_date_is_its_midnight() -> None:
    assert epoch_ms("1970-01-01", "DATE", column="d", row=0) == 0
    assert epoch_ms("1970-01-02", "DATE", column="d", row=0) == DAY
    assert epoch_ms("2024-02-29", "DATE", column="d", row=0) == 1_709_164_800_000


def test_a_date_before_1970_is_negative() -> None:
    assert epoch_ms("1969-12-31", "DATE", column="d", row=0) == -DAY
    assert epoch_ms("0001-01-01", "DATE", column="d", row=0) == -62_135_596_800_000


def test_a_timestamp_is_exact_to_the_millisecond() -> None:
    assert epoch_ms("1970-01-01T00:00:00.000Z", "TIMESTAMP", column="t", row=0) == 0
    assert epoch_ms("2025-12-31T23:59:59.999Z", "TIMESTAMP", column="t", row=0) == 1_767_225_599_999
    assert epoch_ms("1969-12-31T23:59:59.999Z", "TIMESTAMP", column="t", row=0) == -1


@pytest.mark.parametrize("kind", ["DATE", "TIMESTAMP"])
def test_a_null_has_no_event_time(kind: str) -> None:
    text = refusal(lambda: epoch_ms(None, kind, column="when", row=7))
    assert "when" in text and "row 7" in text and "null" in text


@pytest.mark.parametrize("kind", ["INT", "STRING", "BOOL", "DECIMAL(10,2)"])
def test_another_type_has_no_event_time(kind: str) -> None:
    assert "when" in refusal(lambda: epoch_ms("2024-01-01", kind, column="when", row=0))


def test_an_event_time_column_of_another_type_stops_the_row() -> None:
    made = builder(shape_of([("id", "STRING"), ("when", "STRING")], key=["id"], timestamp="when"))
    assert "when" in refusal(lambda: made.records(["d-1", "2024-01-01T00:00:00Z"], 0, last=True))


@pytest.mark.parametrize(
    ("rendered", "kind"),
    [
        ("2024-13-01", "DATE"),
        ("24-01-01", "DATE"),
        ("2024-01-01T00:00:00Z", "DATE"),
        (5, "DATE"),
        ("2024-01-01", "TIMESTAMP"),
        ("2024-01-01T00:00:00", "TIMESTAMP"),
        (True, "TIMESTAMP"),
    ],
)
def test_text_that_is_not_the_type_is_refused_without_echoing_it(
    rendered: object, kind: str
) -> None:
    text = refusal(lambda: epoch_ms(rendered, kind, column="when", row=3))
    assert "when" in text and "row 3" in text
    if isinstance(rendered, str):
        assert rendered not in text


# --- keys ------------------------------------------------------------------------------------


def test_a_string_key_is_the_rendered_text() -> None:
    assert encode_key(["abc"], ["k"], "string", row=0) == b"abc"
    assert encode_key([42], ["k"], "string", row=0) == b"42"
    assert encode_key([-7], ["k"], "string", row=0) == b"-7"
    assert encode_key([True], ["k"], "string", row=0) == b"true"
    assert encode_key([False], ["k"], "string", row=0) == b"false"
    assert encode_key(["héllo"], ["k"], "string", row=0) == "héllo".encode()


def test_a_json_key_is_the_compact_object_in_key_column_order() -> None:
    assert encode_key([5], ["id"], "json", row=0) == b'{"id":5}'
    assert encode_key(["x", 2], ["b", "a"], "json", row=0) == b'{"b":"x","a":2}'
    assert encode_key(["é\n"], ["k"], "json", row=0) == '{"k":"é\\n"}'.encode()


@pytest.mark.parametrize("form", ["string", "json"])
def test_a_null_key_value_is_refused_naming_the_column_and_row(form: str) -> None:
    text = refusal(lambda: encode_key([None], ["site_id"], form, row=12))
    assert "site_id" in text and "row 12" in text


def test_a_string_key_of_two_columns_is_refused() -> None:
    assert "key-format=json" in refusal(lambda: encode_key([1, 2], ["a", "b"], "string", row=0))


def test_the_same_key_has_the_same_bytes() -> None:
    assert encode_key([1, "a"], ["x", "y"], "json", row=0) == encode_key(
        [1, "a"], ["x", "y"], "json", row=99
    )


# --- headers ---------------------------------------------------------------------------------


def test_headers_label_a_record_synthetic_and_name_its_stream() -> None:
    assert headers_for(run_id="run-1", expose_id="site", output_digest=DIGEST, row=4) == (
        ("flux.synthetic", b"true"),
        ("flux.run-id", b"run-1"),
        ("flux.expose", b"site"),
        ("flux.output-digest", DIGEST.encode()),
        ("flux.row", b"4"),
    )


# --- rows ------------------------------------------------------------------------------------


TABLE = (
    ("site_id", "INT"),
    ("region", "STRING"),
    ("opened_on", "DATE"),
    ("value", "DECIMAL(10,2)"),
)


def test_a_row_is_one_record_of_its_columns() -> None:
    shape = shape_of(TABLE, key=["site_id"], timestamp="opened_on")
    (record,) = builder(shape).records([7, "eu", "2024-01-02", "10.50"], 3, last=False)
    assert record.key == b"7" and record.entity == b"7"
    assert record.value == {
        "site_id": 7,
        "region": "eu",
        "opened_on": "2024-01-02",
        "value": "10.50",
    }
    assert list(record.value or {}) == ["site_id", "region", "opened_on", "value"]
    assert record.timestamp_ms == epoch_ms("2024-01-02", "DATE", column="d", row=0)
    assert record.row == 3
    assert dict(record.headers)["flux.row"] == b"3"
    assert dict(record.headers)["flux.expose"] == b"thing"


def test_a_json_keyed_row() -> None:
    shape = shape_of(TABLE, key=["site_id", "region"], timestamp="opened_on", key_format="json")
    (record,) = builder(shape).records([7, "eu", "2024-01-02", None], 0, last=False)
    assert record.key == b'{"site_id":7,"region":"eu"}'
    assert record.value is not None and record.value["value"] is None


def test_a_row_before_1970_keeps_its_negative_timestamp() -> None:
    shape = shape_of(TABLE, key=["site_id"], timestamp="opened_on")
    (record,) = builder(shape).records([1, "eu", "1969-12-31", None], 0, last=False)
    assert record.timestamp_ms == -DAY


def test_a_null_event_time_or_key_stops_the_row() -> None:
    shape = shape_of(TABLE, key=["site_id"], timestamp="opened_on")
    assert "opened_on" in refusal(
        lambda: builder(shape).records([1, "eu", None, None], 5, last=False)
    )
    assert "site_id" in refusal(
        lambda: builder(shape).records([None, "eu", "2024-01-01", None], 5, last=False)
    )


def test_the_default_time_stands_in_when_no_column_has_one() -> None:
    shape = shape_of(TABLE, key=["site_id"], timestamp=None, default="2025-12-31")
    (record,) = builder(shape).records([1, "eu", "2024-01-01", None], 0, last=False)
    assert record.timestamp_ms == epoch_ms("2025-12-31", "DATE", column="d", row=0)


def test_a_default_that_is_an_instant_with_a_time_is_read_as_one() -> None:
    shape = shape_of(TABLE, key=["site_id"], timestamp=None, default="2025-12-31T10:00:00.000Z")
    (record,) = builder(shape).records([1, "eu", "2024-01-01", None], 0, last=False)
    assert record.timestamp_ms == 1_767_175_200_000


def test_the_same_row_gives_equal_records() -> None:
    shape = shape_of(TABLE, key=["site_id"], timestamp="opened_on")
    row = [7, "eu", "2024-01-02", "10.50"]
    assert builder(shape).records(row, 1, last=False) == builder(shape).records(
        list(row), 1, last=False
    )


# --- events and snapshots --------------------------------------------------------------------


# event_id, device_id, op, changed_at, recorded_at, before_firmware, after_firmware
def event(
    op: str, before: Optional[str], after: Optional[str], *, at: str = "2024-03-01"
) -> List[object]:
    return [90, 17, op, at, "2024-03-05", before, after]


def build(
    shape: StreamShape, row: List[object], index: int = 0, *, last: bool = False
) -> List[KafkaRecord]:
    return builder(shape).records(row, index, last=last)


def test_a_create_has_no_before() -> None:
    (record,) = build(shapes_cache()["device_change"], event("c", None, "v2"))
    assert record.value == {
        "before": None,
        "after": {"device_id": 17, "firmware": "v2"},
        "source": {
            "version": "9.9.9",
            "connector": "flux",
            "name": "sim-devices",
            "ts_ms": epoch_ms("2024-03-01", "DATE", column="d", row=0),
            "snapshot": "false",
            "db": "fleet.devices",
            "table": "device_version",
            "event_id": 90,
        },
        "op": "c",
        "ts_ms": epoch_ms("2024-03-05", "DATE", column="d", row=0),
    }
    assert record.timestamp_ms == epoch_ms("2024-03-05", "DATE", column="d", row=0)
    assert record.key == b"17"
    assert list(record.value or {}) == ["before", "after", "source", "op", "ts_ms"]


def test_an_update_has_the_key_and_the_previous_values_before() -> None:
    (record,) = build(shapes_cache()["device_change"], event("u", "v1", "v2"))
    assert record.value is not None
    assert record.value["before"] == {"device_id": 17, "firmware": "v1"}
    assert record.value["after"] == {"device_id": 17, "firmware": "v2"}
    assert record.value["op"] == "u"


def test_an_update_carries_no_copied_column_but_the_key_before_and_every_one_after() -> None:
    # A column the history copies by name and that is not a key (a status here) is the new
    # version's: the change's `before` holds only the key and what `before` maps, and `after`
    # holds the whole new version.
    shape = shape_of(
        [("id", "INT"), ("status", "STRING"), ("op", "STRING"), ("recorded_on", "DATE")],
        key=["id"],
        timestamp="recorded_on",
        envelope=Envelope(
            op_column="op",
            date_column="recorded_on",
            at_column=None,
            fields=(("id", "INT"), ("status", "STRING")),
            before={},
            after={},
            copied={"id": "id", "status": "status"},
            key_fields=("id",),
            extra=(),
            table="thing_history",
        ),
    )
    (update,) = build(shape, [17, "closed", "u", "2024-03-05"])
    assert update.value is not None
    assert update.value["before"] == {"id": 17, "status": None}
    assert update.value["after"] == {"id": 17, "status": "closed"}
    delete, _ = build(shape, [17, "closed", "d", "2024-03-06"], 1)
    assert delete.value is not None and delete.value["before"] == {"id": 17, "status": "closed"}


def test_a_delete_has_the_last_version_before_and_a_tombstone_after() -> None:
    records = build(shapes_cache()["device_change"], event("d", "v2", None), 4)
    assert len(records) == 2
    delete, tombstone = records
    assert delete.value is not None
    assert delete.value["after"] is None
    assert delete.value["before"] == {"device_id": 17, "firmware": "v2"}
    assert tombstone.value is None
    assert (tombstone.key, tombstone.timestamp_ms, tombstone.headers, tombstone.row) == (
        delete.key,
        delete.timestamp_ms,
        delete.headers,
        delete.row,
    )
    assert tombstone.entity == delete.entity == b"17"


def test_the_source_instant_is_the_change_and_the_event_time_is_the_recording() -> None:
    (record,) = build(shapes_cache()["device_change"], event("c", None, "v2", at="2024-01-01"))
    assert record.value is not None
    assert record.value["source"]["ts_ms"] == epoch_ms("2024-01-01", "DATE", column="d", row=0)
    assert record.value["ts_ms"] == epoch_ms("2024-03-05", "DATE", column="d", row=0)


@pytest.mark.parametrize("op", ["r", "x", "", None, 3])
def test_an_op_that_is_not_c_u_or_d_is_refused(op: object) -> None:
    text = refusal(lambda: build(shapes_cache()["device_change"], event(op, None, "v2"), 6))  # type: ignore[arg-type]
    assert "op" in text and "row 6" in text


def test_an_events_row_without_a_date_has_no_event_time() -> None:
    row = event("c", None, "v2")
    row[4] = None
    assert "recorded_at" in refusal(lambda: build(shapes_cache()["device_change"], row))


def test_an_event_without_an_at_column_uses_the_date_for_the_source() -> None:
    shape = shapes_cache()["device_change"]
    assert shape.envelope is not None
    flat = replace(shape, envelope=replace(shape.envelope, at_column=None))
    (record,) = build(flat, event("c", None, "v2", at="2000-01-01"))
    assert record.value is not None
    assert record.value["source"]["ts_ms"] == record.value["ts_ms"]


def test_a_snapshot_row_is_a_read_of_the_table() -> None:
    shape = shapes_cache()["device_current"]
    row = [17, "v2", "active", "2023-02-02"]
    (first,) = build(shape, row, 0, last=False)
    (final,) = build(shape, row, 1, last=True)
    ts = epoch_ms("2025-12-31", "DATE", column="d", row=0)
    assert first.value == {
        "before": None,
        "after": {
            "device_id": 17,
            "firmware": "v2",
            "status": "active",
            "installed_on": "2023-02-02",
        },
        "source": {
            "version": "9.9.9",
            "connector": "flux",
            "name": "sim-devices",
            "ts_ms": ts,
            "snapshot": "true",
            "db": "fleet.devices",
            "table": "device_version",
        },
        "op": "r",
        "ts_ms": ts,
    }
    assert first.timestamp_ms == ts and first.key == b"17"
    assert final.value is not None and final.value["source"]["snapshot"] == "last"
    assert first.value is not None and first.value["source"]["snapshot"] == "true"


def test_the_other_roles_are_written_as_rows() -> None:
    month = shapes_cache()["device_month"]
    (record,) = build(month, [1, 17, "2024-03-01", "v2"])
    assert record.value == {
        "period_id": 1,
        "device_id": 17,
        "month": "2024-03-01",
        "firmware": "v2",
    }
    assert record.key == b"17"
    assert record.timestamp_ms == epoch_ms("2024-03-01", "DATE", column="d", row=0)


def test_the_envelope_names_the_connectors_source_fields() -> None:
    assert ENVELOPE_SOURCE_FIELDS == (
        "version",
        "connector",
        "name",
        "ts_ms",
        "snapshot",
        "db",
        "table",
    )


def test_envelope_records_are_the_same_every_time() -> None:
    shape = shapes_cache()["device_change"]
    assert build(shape, event("d", "v2", None), 2) == build(shape, event("d", "v2", None), 2)


_CACHE: Dict[str, StreamShape] = {}


def shapes_cache() -> Dict[str, StreamShape]:
    if not _CACHE:
        _CACHE.update(stream_shapes(FIXTURE, "sim-devices", ShapeSettings()))
    return _CACHE


# --- a batch of rows, a column at a time -----------------------------------------------------

Built = Tuple[bytes, Any, int, Tuple[Tuple[str, bytes], ...], int]

#: Text the compact JSON writer escapes, or that a template could mistake for its own syntax.
TRICKY = [
    "",
    "plain",
    'a "quoted" word',
    "back\\slash",
    "tab\tnew\nline\rfeed\fbell\b",
    "\x00\x01\x1f\x7f",
    "émoji 🚀 and ünïcödé",
    "  ",
    "%s %d %% %(name)s",
    '{"looks":"like json"}',
]


def by_row(
    shape: StreamShape, rows: Sequence[Sequence[object]], *, last: int, text: bool = True
) -> List[Built]:
    """Each row's records from :meth:`RecordBuilder.records`, values serialized as the sink does."""
    made = builder(shape)
    serialize = plain_json(shape)
    found: List[Built] = []
    for index, row in enumerate(rows):
        for record in made.records(row, index, last=index == last):
            value: Any = record.value
            if text and value is not None:
                value = serialize(value, topic=shape.topic)
            found.append((record.key, value, record.timestamp_ms, record.headers, record.row))
    return found


def by_batch(
    shape: StreamShape,
    rows: Sequence[Sequence[object]],
    *,
    last: int,
    size: int,
    text: bool = True,
    columns_only: bool = False,
) -> List[Built]:
    made = builder(shape)
    if columns_only:

        def refuse(*_: object) -> RecordBatch:
            raise AssertionError("the rows were built row by row")

        made._by_row = refuse  # type: ignore[method-assign]
    found: List[Built] = []
    for start in range(0, len(rows), size):
        batch = made.batch(rows[start : start + size], start, last=last, text=text)
        found.extend(zip(*batch, strict=True))
    return found


def same_both_ways(
    shape: StreamShape,
    rows: Sequence[Sequence[object]],
    *,
    last: Optional[int] = None,
    columns_only: bool = True,
) -> List[Built]:
    """Assert a batch builds what the rows build, at several batch sizes, as text and objects."""
    final = len(rows) - 1 if last is None else last
    for text in (True, False):
        expected = by_row(shape, rows, last=final, text=text)
        for size in (1, 2, 3, len(rows) or 1):
            got = by_batch(shape, rows, last=final, size=size, text=text, columns_only=columns_only)
            assert got == expected, (text, size)
    return by_row(shape, rows, last=final)


def events(count: int) -> List[List[object]]:
    """Change events of every op, with a delete first, last and twice in a row."""
    ops = ["d", "c", "u", "d", "d", "c", "u", "u", "c", "d"]
    rows = []
    for number in range(count):
        op = ops[number % len(ops)]
        firmware = TRICKY[number % len(TRICKY)]
        rows.append(
            [
                number,
                number % 7,
                op,
                f"2024-03-{number % 28 + 1:02d}",
                f"2024-04-{number % 28 + 1:02d}",
                None if op == "c" else firmware,
                None if op == "d" else firmware + "'",
            ]
        )
    return rows


def test_a_batch_of_change_events_is_the_records_row_by_row() -> None:
    rows = events(40)
    found = same_both_ways(shapes_cache()["device_change"], rows)
    tombstones = [record for record in found if record[1] is None]
    assert len(tombstones) == sum(1 for row in rows if row[2] == "d")


def test_a_batch_of_snapshot_rows_marks_only_the_streams_last_row() -> None:
    shape = shapes_cache()["device_current"]
    rows: List[List[object]] = [
        [number, TRICKY[number % len(TRICKY)], "active", "2023-02-02"] for number in range(9)
    ]
    for last in (8, 4, 0, 100):
        same_both_ways(shape, rows, last=last)
    found = by_batch(shape, rows, last=8, size=4)
    snapshots = [json.loads(value)["source"]["snapshot"] for _, value, _, _, _ in found]
    assert snapshots == ["true"] * 8 + ["last"]


def test_a_batch_of_rows_is_the_records_row_by_row() -> None:
    rows: List[List[object]] = [
        [number, number * 31 % 200, f"2024-{number % 12 + 1:02d}-01", text]
        for number, text in enumerate(TRICKY * 3)
    ]
    same_both_ways(shapes_cache()["device_month"], rows)


def test_a_json_key_of_several_columns_and_values_of_every_class() -> None:
    shape = shape_of(
        [
            ("id", "INT"),
            ("name", "STRING"),
            ("open", "BOOL"),
            ("big", "INT"),
            ("when", "TIMESTAMP"),
        ],
        key=["name", "id", "open"],
        key_format="json",
        timestamp="when",
    )
    rows: List[List[object]] = [
        [
            number,
            TRICKY[number % len(TRICKY)],
            [True, False, None][number % 3] if number % 3 != 2 else number % 2 == 0,
            [0, -1, 2**63, -(2**70), None][number % 5],
            f"2024-01-01T00:00:{number % 60:02d}.{number:03d}Z",
        ]
        for number in range(30)
    ]
    same_both_ways(shape, rows)


def test_column_names_with_template_syntax_are_written_as_they_are() -> None:
    shape = shape_of(
        [("%s", "INT"), ("a%db", "STRING"), ('q"uote', "DATE")],
        key=["%s"],
        timestamp='q"uote',
    )
    rows: List[List[object]] = [[number, "x%sy", "2024-02-29"] for number in range(5)]
    found = same_both_ways(shape, rows)
    assert json.loads(found[0][1]) == {"%s": 0, "a%db": "x%sy", 'q"uote': "2024-02-29"}


def test_an_extra_column_named_like_a_source_field_takes_its_place() -> None:
    shape = shape_of(
        [("id", "INT"), ("op", "STRING"), ("d", "DATE"), ("table", "STRING"), ("n", "INT")],
        key=["id"],
        timestamp="d",
        envelope=Envelope(
            op_column="op",
            date_column="d",
            at_column=None,
            fields=(("id", "INT"), ("n", "INT")),
            before={},
            after={},
            copied={"id": "id", "n": "n"},
            key_fields=("id",),
            extra=(("table", "STRING"), ("n", "INT")),
            table="thing_history",
        ),
        role="events",
    )
    rows: List[List[object]] = [
        [number, "cud"[number % 3], "2024-05-01", f"t{number}", number * 2] for number in range(9)
    ]
    found = same_both_ways(shape, rows)
    source = json.loads(found[0][1])["source"]
    assert list(source) == [*ENVELOPE_SOURCE_FIELDS, "n"] and source["table"] == "t0"


@pytest.mark.parametrize(
    "rows",
    [
        [[1, 1.25, "2024-01-01"], [2, "b", "2024-01-02"]],  # a float value
        [[1, ["a"], "2024-01-01"], [2, {"b": 1}, "2024-01-02"]],  # containers
    ],
)
def test_rows_the_column_builder_does_not_take_are_built_row_by_row(
    rows: List[List[object]],
) -> None:
    shape = shape_of([("id", "INT"), ("v", "STRING"), ("d", "DATE")], key=["id"], timestamp="d")
    same_both_ways(shape, rows, columns_only=False)


@pytest.mark.parametrize(
    "keys",
    [[True, False, True], [1, "2", True], ["héllo", "x%sy", ""]],
    ids=["booleans", "mixed", "text"],
)
def test_a_string_key_of_text_integers_or_booleans_is_built_a_column_at_a_time(
    keys: List[object],
) -> None:
    shape = shape_of([("id", "INT"), ("v", "STRING"), ("d", "DATE")], key=["v"], timestamp="d")
    rows: List[List[object]] = [[number, key, "2024-01-01"] for number, key in enumerate(keys)]
    found = same_both_ways(shape, rows)
    assert [record[0] for record in found] == [
        encode_key([key], ["v"], "string", row=0) for key in keys
    ]


def test_running_out_of_memory_is_not_hidden_by_building_row_by_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made = builder(shapes_cache()["device_month"])

    def full(*_: object) -> RecordBatch:
        raise MemoryError

    monkeypatch.setattr(made._by_column, "build", full)
    with pytest.raises(MemoryError):
        made.batch([[1, 17, "2024-03-01", "v2"]], 0, last=0)


def test_an_envelope_with_repeated_field_names_is_built_row_by_row() -> None:
    shape = shape_of(
        [("id", "INT"), ("a", "STRING"), ("op", "STRING"), ("d", "DATE")],
        key=["id"],
        timestamp="d",
        envelope=Envelope(
            op_column="op",
            date_column="d",
            at_column=None,
            fields=(("id", "INT"), ("x", "STRING"), ("x", "STRING")),
            before={},
            after={"x": "a"},
            copied={"id": "id"},
            key_fields=("id",),
            extra=(),
            table="thing_history",
        ),
        role="events",
    )
    rows: List[List[object]] = [[n, "v", "cud"[n % 3], "2024-05-01"] for n in range(6)]
    found = same_both_ways(shape, rows, columns_only=False)
    assert json.loads(found[1][1])["after"] == {"id": 1, "x": "v"}


def test_repeated_column_names_are_built_row_by_row() -> None:
    shape = shape_of([("id", "INT"), ("v", "STRING"), ("v", "STRING")], key=["id"], timestamp=None)
    shape = replace(shape, timestamp_default="2024-01-01")
    same_both_ways(shape, [[1, "a", "b"], [2, "c", "d"]], columns_only=False)


@pytest.mark.parametrize(
    ("at", "column", "value"),
    [
        (3, 1, None),  # a null key
        (5, 2, "x"),  # an op that is not c, u or d
        (2, 4, "2024-02-30"),  # a date that is not one
        (7, 4, None),  # no event time
        (0, 3, 20240101),  # a date that is not text
    ],
)
def test_a_refusal_in_a_batch_is_the_row_builders_own(at: int, column: int, value: object) -> None:
    shape = shapes_cache()["device_change"]
    rows = events(10)
    rows[at][column] = value
    with pytest.raises(FluxError) as by_rows:
        by_row(shape, rows, last=9)
    with pytest.raises(FluxError) as batched:
        by_batch(shape, rows, last=9, size=4)
    assert str(batched.value) == str(by_rows.value) and f"row {at}" in str(batched.value)


def test_text_that_cannot_be_utf_8_fails_as_it_does_row_by_row() -> None:
    shape = shapes_cache()["device_month"]
    rows: List[List[object]] = [[1, 17, "2024-03-01", "\ud800"]]
    with pytest.raises(UnicodeEncodeError):
        by_row(shape, rows, last=0)
    with pytest.raises(UnicodeEncodeError):
        by_batch(shape, rows, last=0, size=1)


def test_an_empty_batch_has_no_records() -> None:
    assert builder(shapes_cache()["device_change"]).batch([], 0, last=0) == ([], [], [], [], [])


def test_the_batch_size_is_a_few_thousand_rows() -> None:
    assert 1024 <= BATCH_ROWS <= 16384


# --- the event times alone -------------------------------------------------------------------


def _changes() -> Tuple[RecordBuilder, List[List[Any]]]:
    """Ten change events, not in event-time order, every third a delete."""
    shape = shape_of(
        [("id", "INT"), ("op", "STRING"), ("d", "DATE"), ("n", "INT")],
        key=["id"],
        timestamp="d",
        envelope=Envelope(
            op_column="op",
            date_column="d",
            at_column=None,
            fields=(("id", "INT"), ("n", "INT")),
            before={},
            after={},
            copied={"id": "id", "n": "n"},
            key_fields=("id",),
            extra=(),
            table="thing_history",
        ),
        role="events",
    )
    rows = [
        [number, "cud"[number % 3], f"2024-05-{1 + number * 7 % 10:02d}", number]
        for number in range(10)
    ]
    return builder(shape), rows


class _Watched(List[Any]):
    """A row that notes which of its cells were read."""

    def __init__(self, cells: Sequence[Any], read: Set[int]) -> None:
        super().__init__(cells)
        self._read = read

    def __getitem__(self, at: Any) -> Any:
        self._read.add(at)
        return super().__getitem__(at)

    def __iter__(self) -> Any:
        raise AssertionError("a whole row was read")


def _times_of(
    made: RecordBuilder, rows: Sequence[Sequence[Any]], skip: int
) -> List[Tuple[int, int]]:
    found = made.event_times(iter(rows), skip)
    return [pair for stamps, numbers in found for pair in zip(stamps, numbers, strict=True)]


@pytest.mark.parametrize("size", [1, 3, 4096])
def test_the_event_times_are_the_ones_of_the_records_after_the_first_skipped(
    monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    monkeypatch.setattr(_kafka_records, "BATCH_ROWS", size)
    made, rows = _changes()
    records = made.batch(rows, 0, last=len(rows) - 1)
    assert records.values.count(None) > 1, "the stream has deletes, each with a tombstone"
    for skip in range(len(records.rows) + 2):
        # A row whose tombstone alone is still to send is still to send.
        wanted = dict(zip(records.rows[skip:], records.timestamps[skip:], strict=True))
        assert _times_of(made, rows, skip) == [(ms, row) for row, ms in wanted.items()], skip


def test_the_event_times_read_no_other_cell_of_a_row() -> None:
    made, rows = _changes()
    read: Set[int] = set()
    watched = [_Watched(row, read) for row in rows]
    _times_of(made, watched, 0)
    assert len(read) == 1, "the event time"
    _times_of(made, watched, 3)
    assert len(read) == 2, "and the op, while records are left out"


def test_an_event_time_that_is_none_is_refused_as_its_record_is() -> None:
    made = builder(shape_of([("id", "STRING"), ("when", "DATE")], key=["id"], timestamp="when"))
    rows = [["a", "2024-01-01"], ["b", None]]
    whole = refusal(lambda: made.batch(rows, 0, last=1))
    assert refusal(lambda: _times_of(made, rows, 0)) == whole and "row 1" in whole
    odd = [["a", "2024-01-01"], ["b", ["2024-01-01"]]]
    assert "row 1" in refusal(lambda: _times_of(made, odd, 0))


def test_a_stream_with_one_event_time_gives_it_once_while_a_row_is_left() -> None:
    made = builder(
        shape_of([("id", "STRING")], key=["id"], timestamp=None, default="2024-01-01T00:00:00Z")
    )
    assert _times_of(made, [["a"], ["b"]], 0) == [(1_704_067_200_000, 0)]
    assert _times_of(made, [["a"], ["b"]], 1) == [(1_704_067_200_000, 1)]
    assert _times_of(made, [["a"], ["b"]], 2) == []


def test_a_batch_that_fits_is_left_out_by_its_earliest_and_latest_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_kafka_records, "BATCH_ROWS", 4)
    made, rows = _changes()
    whole = _times_of(made, rows, 0)
    asked: List[Tuple[int, int]] = []

    def fits(low: int, high: int) -> bool:
        asked.append((low, high))
        return len(asked) != 2

    found = [
        pair
        for stamps, numbers in made.event_times(iter(rows), fits=fits)
        for pair in zip(stamps, numbers, strict=True)
    ]
    batches = [whole[0:4], whole[4:8], whole[8:10]]
    assert found == batches[1], "the one batch that does not fit, with its own rows"
    assert asked == [(min(ms for ms, _ in b), max(ms for ms, _ in b)) for b in batches]


@pytest.mark.parametrize("odd", ["2024-01-01T00:00:00Z", "not a time, 24 letters..", None])
def test_times_that_are_not_all_written_alike_are_read_one_by_one(odd: Optional[str]) -> None:
    made = builder(shape_of([("id", "STRING"), ("at", "TIMESTAMP")], key=["id"], timestamp="at"))
    rows = [["a", "2024-01-02T00:00:00.000Z"], ["b", odd]]

    def fits(low: int, high: int) -> bool:
        raise AssertionError("the order as text says nothing here")

    def read() -> List[Any]:
        return list(made.event_times(iter(rows), fits=fits))

    if odd == "2024-01-01T00:00:00Z":
        assert read() == [([1_704_153_600_000, 1_704_067_200_000], range(0, 2))]
    else:
        assert "row 1" in refusal(read)
