# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""An input stream's records carry a key, headers and an illustrative, deterministic envelope."""

from __future__ import annotations

import json
import zlib
from collections import defaultdict
from typing import Any

import pytest

from flux_engine.core.canonical import canonical_bytes
from tests.sample.conftest import contract, fixture_text, rows_of

pytestmark = pytest.mark.unit


def _stream(sample: Any, rows: int = 300) -> Any:
    return sample(fixture_text("streams"), rows=rows, port="ingest-readings/stream")


def test_the_envelope_is_labelled_as_not_from_a_broker(sample: Any) -> None:
    port = _stream(sample)["ports"][0]
    assert port["kind"] == "input-stream"
    assert (
        port["envelope"]["illustrative"] is True
        and "not read from a broker" in port["envelope"]["note"]
    )
    assert [c["name"] for c in port["keyColumns"]] == ["key_bed_id"]


def test_partitions_are_the_crc32_of_the_key_and_offsets_count_up_in_time_order(
    sample: Any,
) -> None:
    records = rows_of(_stream(sample))
    by_partition = defaultdict(list)
    for record in records:
        assert record["partition"] == zlib.crc32(canonical_bytes(record["key"])) % 3
        by_partition[record["partition"]].append(record)
    for items in by_partition.values():
        ordered = sorted(items, key=lambda r: r["offset"])
        assert [r["offset"] for r in ordered] == list(range(len(items)))
        assert [r["timestamp"] for r in ordered] == sorted(r["timestamp"] for r in items)


def test_the_timestamp_is_the_event_time_column_and_headers_follow_the_metadata(
    sample: Any,
) -> None:
    for record in rows_of(_stream(sample)):
        assert record["timestamp"] == record["value"]["read_at"]
        assert set(record["key"]) == {"bed_id"}
        assert 1 <= len(record["headers"]) <= 3


def test_a_stream_without_a_key_or_event_time_counts_back_from_the_as_of_day(sample: Any) -> None:
    builds = [
        {
            "id": "feed",
            "properties": {"stream": {"topic": "t", "schema": [{"name": "v", "type": "int"}]}},
        }
    ]
    text = json.dumps({"fluidVersion": "0.7.7", "builds": builds})
    records = rows_of(sample(text, rows=3))
    assert [r["key"] for r in records] == [None, None, None]
    assert [r["timestamp"] for r in records] == [
        "2026-01-30T23:59:57.000Z",
        "2026-01-30T23:59:58.000Z",
        "2026-01-30T23:59:59.000Z",
    ]
    assert [r["partition"] for r in records] == [zlib.crc32(str(i).encode()) % 3 for i in range(3)]
    assert all(r["headers"] == {} for r in records)


def test_a_raw_key_is_its_one_value(sample: Any) -> None:
    stream = {
        "topic": "t",
        "key": {"format": "raw", "schema": [{"name": "k", "type": "string", "required": True}]},
        "schema": [{"name": "v", "type": "int"}],
    }
    text = json.dumps(
        {"fluidVersion": "0.7.7", "builds": [{"id": "feed", "properties": {"stream": stream}}]}
    )
    assert all(isinstance(r["key"], str) for r in rows_of(sample(text, rows=5)))


def test_input_streams_can_be_left_out(sample: Any) -> None:
    document = sample(fixture_text("streams"), rows=2, input_streams=False)
    assert [p["id"] for p in document["ports"]] == ["readings"]
    assert document["reproducibility"]["options"]["inputStreams"] is False


def test_an_output_port_and_a_stream_never_share_an_id(sample: Any) -> None:
    builds = [
        {
            "id": "shelf",
            "properties": {"stream": {"topic": "t", "schema": [{"name": "v", "type": "int"}]}},
        }
    ]
    ids = [
        p["id"]
        for p in sample(contract([{"name": "a", "type": "int"}], builds=builds), rows=1)["ports"]
    ]
    assert ids == ["shelf", "shelf/stream"]
