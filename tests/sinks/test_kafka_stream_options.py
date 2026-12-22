# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The Kafka sink's stream options, on the devices bundle and an in-memory broker (ADR 0038,
amendment of 2026-12-22): ``compact.EXPOSE``, the one-partition warning and ``lineage-headers``.

Each option is opt-in: a delivery without them writes what it wrote before, record for record,
with the same fingerprint (``test_a_delivery_without_the_options_is_unchanged``).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
from typing import Dict, List, Mapping

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.sinks import kafka
from flux_engine.sinks._kafka_records import lineage_headers
from flux_engine.sinks._kafka_shape import ShapeSettings, stream_shapes
from flux_engine.sinks.kafka import KafkaSettings, settings_fingerprint

from ._kafka_fakes import FakeBroker, Stored
from .test_kafka_sink import (
    BOOTSTRAP,
    DEVICES,
    INTERNAL,
    SIMULATION,
    TOPICS,
    Kept,
    _kept,
    clean_delivery,
    deliver,
    visible,
)

pytestmark = pytest.mark.unit

#: The digest of every record one clean delivery leaves on the devices topics, and the settings
#: fingerprint of each stream, as the engine before these options wrote them (main db2c5405).
BASE_RECORDS_DIGEST = "4957892f9afe526b62502efbe00a54f197f816ad5703386c0ddefd0ae0fe65cf"
BASE_FINGERPRINTS: Mapping[str, str] = {
    "site": "02ac894462f8155f",
    "device_version": "fa781fb9f970f0ab",
    "reading": "ae12c63c82e48666",
    "device_current": "9ca18236eed9bdbc",
    "device_change": "d4d79f71cf4fa4ba",
    "device_month": "b31dce7b632e7c54",
}

LINEAGE = (
    "flux.lineage.job-namespace",
    "flux.lineage.job-name",
    "flux.lineage.dataset-namespace",
    "flux.lineage.dataset-name",
)


@pytest.fixture(scope="module")
def kept(tmp_path_factory: pytest.TempPathFactory) -> Kept:
    return _kept(tmp_path_factory.mktemp("pinned"), pinned=True)


@pytest.fixture(scope="module")
def reference(kept: Kept) -> Dict[str, List[Stored]]:
    return clean_delivery(kept)


def _records_digest(stored: Mapping[str, List[Stored]]) -> str:
    document = {
        topic: [
            [
                record.partition,
                record.key.hex(),
                None if record.value is None else record.value.hex(),
                record.timestamp,
                [[name, value.hex()] for name, value in record.headers],
            ]
            for record in records
        ]
        for topic, records in sorted(stored.items())
    }
    return hashlib.sha256(json.dumps(document, sort_keys=True).encode()).hexdigest()


# -- no option: nothing changes --------------------------------------------------------


def test_a_delivery_without_the_options_is_unchanged(
    reference: Mapping[str, List[Stored]],
) -> None:
    assert _records_digest(reference) == BASE_RECORDS_DIGEST
    settings = KafkaSettings.parse(BOOTSTRAP, INTERNAL)
    shapes = stream_shapes(DEVICES, SIMULATION, settings.shape)
    assert {e: settings_fingerprint(s, settings) for e, s in shapes.items()} == BASE_FINGERPRINTS


def test_options_set_to_false_change_nothing(
    kept: Kept, reference: Mapping[str, List[Stored]]
) -> None:
    broker = FakeBroker()
    receipts = deliver(kept, broker, {"compact.site": "false", "lineage-headers": "false"})
    assert visible(broker) == reference
    assert broker.topics["sim.site"].configs["cleanup.policy"] == "delete"
    assert all(
        "cleanupPolicy" not in r.writer and "lineageHeaders" not in r.writer for r in receipts
    )


# -- compaction --------------------------------------------------------------------------


def test_compact_writes_a_keyed_entity_stream_to_a_compacted_topic_that_keeps_every_record(
    kept: Kept, reference: Mapping[str, List[Stored]]
) -> None:
    broker = FakeBroker()
    receipts = deliver(kept, broker, {"compact.site": "true"})
    configs = broker.topics["sim.site"].configs
    assert configs["cleanup.policy"] == "compact"
    assert (configs["retention.ms"], configs["retention.bytes"]) == ("-1", "-1")
    assert broker.read("sim.site") == reference["sim.site"]
    assert broker.topics["sim.reading"].configs["cleanup.policy"] == "delete"
    (site,) = [r for r in receipts if r.writer["topic"] == "sim.site"]
    assert site.writer["cleanupPolicy"] == "compact"


@pytest.mark.parametrize(
    ("expose", "role"),
    [("device_version", "history"), ("device_change", "events"), ("device_month", "periods")],
)
def test_compact_refuses_an_event_history(kept: Kept, expose: str, role: str) -> None:
    broker = FakeBroker()
    with pytest.raises(FluxError) as caught:
        deliver(kept, broker, {f"compact.{expose}": "true"})
    assert caught.value.code.code == "FLX-3504"
    text = str(caught.value)
    assert f"compact.{expose}" in text and f"event history ({role})" in text
    assert broker.calls == [] and visible(broker) == {}


def test_compact_refuses_a_table_keyed_by_other_columns(kept: Kept) -> None:
    broker = FakeBroker()
    with pytest.raises(FluxError) as caught:
        deliver(kept, broker, {"compact.site": "true", "key.site": "region"})
    assert caught.value.code.code == "FLX-3504"
    assert "whole primary entity (site_id)" in str(caught.value)
    assert broker.calls == []


def test_compact_on_a_snapshot_is_what_it_already_does(
    kept: Kept, reference: Mapping[str, List[Stored]]
) -> None:
    broker = FakeBroker()
    deliver(kept, broker, {"compact.device_current": "true"})
    assert broker.topics["sim.device_current"].configs["cleanup.policy"] == "compact"
    assert visible(broker) == reference


def test_compact_refuses_an_existing_topic_that_is_not_compacted(kept: Kept) -> None:
    broker = FakeBroker()
    broker.add_topic("sim.site")
    with pytest.raises(FluxError) as caught:
        deliver(kept, broker, {"compact.site": "true"})
    assert caught.value.code.code == "FLX-3514"
    assert "the compact.site stream and is not compacted" in str(caught.value)
    assert broker.read("sim.site") == []


def test_compact_on_a_compacted_and_deleting_topic_is_held_to_its_retention(kept: Kept) -> None:
    broker = FakeBroker()
    broker.add_topic("sim.site", cleanup_policy="compact,delete", retention_bytes="1048576")
    with pytest.raises(FluxError) as caught:
        deliver(kept, broker, {"compact.site": "true"})
    assert caught.value.code.code == "FLX-3514"
    assert "retention.bytes=1048576" in str(caught.value)
    assert broker.read("sim.site") == []


@pytest.mark.parametrize("value", ["true", "false"])
def test_compact_names_an_expose_the_run_emits(value: str) -> None:
    settings = KafkaSettings.parse(BOOTSTRAP, {**INTERNAL, "compact.nowhere": value})
    with pytest.raises(FluxError) as caught:
        stream_shapes(DEVICES, SIMULATION, settings.shape)
    assert caught.value.code.code == "FLX-3504" and "compact.nowhere" in str(caught.value)


def test_compact_takes_true_or_false() -> None:
    with pytest.raises(FluxError) as caught:
        KafkaSettings.parse(BOOTSTRAP, {**INTERNAL, "compact.site": "sometimes"})
    assert caught.value.code.code == "FLX-3504" and "compact.site" in str(caught.value)


@pytest.mark.parametrize("options", [{"compact.site": "true"}, {}])
def test_retention_is_not_applied_to_a_compacted_topic_and_says_so(
    kept: Kept,
    reference: Mapping[str, List[Stored]],
    options: Mapping[str, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A compact-only topic ignores ``retention.ms``: it is made with -1, and the log and the
    receipt name it, so the option is never silently dropped."""
    broker = FakeBroker()
    with caplog.at_level(logging.WARNING, logger="flux_engine.sinks.kafka"):
        receipts = deliver(kept, broker, {**options, "retention": "315360000"})
    compacted = {"sim.device_current", *(["sim.site"] if options else [])}
    for topic in TOPICS:
        configs = broker.topics[topic].configs
        want = "-1" if topic in compacted else "315360000000"
        assert configs["retention.ms"] == want, topic
    warned = [r.getMessage() for r in caplog.records if "was not applied" in r.getMessage()]
    assert sorted(t for t in compacted if any(repr(t) in w for w in warned)) == sorted(compacted)
    by_topic = {r.writer["topic"]: r.writer["retention"] for r in receipts}
    for topic, retention in by_topic.items():
        assert retention["option"] == 315360000000
        assert retention["applied"] is (topic not in compacted), topic
    assert visible(broker) == reference


# -- an event history on a compacted topic --------------------------------------------------


@pytest.mark.parametrize(
    ("topic", "role"),
    [
        ("sim.device_version", "history"),
        ("sim.device_change", "events"),
        ("sim.device_month", "periods"),
    ],
)
@pytest.mark.parametrize("policy", ["compact", "compact,delete"])
def test_an_event_history_on_a_compacted_topic_is_refused_before_sending(
    kept: Kept, topic: str, role: str, policy: str
) -> None:
    broker = FakeBroker()
    broker.add_topic(topic, cleanup_policy=policy)
    with pytest.raises(FluxError) as caught:
        deliver(kept, broker)
    assert caught.value.code.code == "FLX-3514"
    text = str(caught.value)
    assert f"topic {topic!r} is compacted" in text and f"event history ({role})" in text
    assert broker.read(topic) == []


def test_a_table_keyed_by_other_columns_on_a_compacted_topic_is_refused_before_sending(
    kept: Kept,
) -> None:
    broker = FakeBroker()
    broker.add_topic("sim.reading", cleanup_policy="compact")
    with pytest.raises(FluxError) as caught:
        deliver(kept, broker, {"key.reading": "device_id"})
    assert caught.value.code.code == "FLX-3514"
    text = str(caught.value)
    assert "topic 'sim.reading' is compacted" in text
    assert "keyed by device_id, not its whole primary entity (reading_id)" in text
    assert broker.read("sim.reading") == []


def test_a_table_keyed_by_its_primary_entity_on_a_compacted_topic_is_accepted(
    kept: Kept, reference: Mapping[str, List[Stored]]
) -> None:
    broker = FakeBroker()
    broker.add_topic("sim.site", cleanup_policy="compact")
    deliver(kept, broker)
    assert broker.read("sim.site") == reference["sim.site"]


# -- one partition ---------------------------------------------------------------------------


def test_a_large_stream_on_one_partition_is_logged(
    kept: Kept,
    reference: Mapping[str, List[Stored]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(kafka, "LARGE_STREAM_ROWS", 50)  # site holds 50 rows, reading more
    broker = FakeBroker(partitions=1)
    with caplog.at_level(logging.WARNING, logger="flux_engine.sinks.kafka"):
        deliver(kept, broker)
    warned = [r.getMessage() for r in caplog.records if "1 partition" in r.getMessage()]
    assert any("'sim.site'" in text and "partitions=N" in text for text in warned)
    assert [record.value for record in broker.read("sim.site")] == [
        record.value for record in reference["sim.site"]
    ]


def test_a_small_stream_or_several_partitions_is_not_logged(
    kept: Kept, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="flux_engine.sinks.kafka"):
        deliver(kept, FakeBroker(partitions=1))
        deliver(kept, FakeBroker(partitions=3))
    assert not [r for r in caplog.records if "1 partition" in r.getMessage()]


def test_the_large_stream_line_is_a_million_rows() -> None:
    assert kafka.LARGE_STREAM_ROWS == 1_000_000


# -- lineage headers -------------------------------------------------------------------------


def test_lineage_headers_name_the_runs_job_and_dataset(
    kept: Kept, reference: Mapping[str, List[Stored]]
) -> None:
    broker = FakeBroker()
    receipts = deliver(kept, broker, {"lineage-headers": "true"})
    for topic, records in visible(broker).items():
        assert len(records) == len(reference[topic])
        for record, before in zip(records, reference[topic], strict=True):
            extra = dict(record.headers[len(before.headers) - 1 : -1])
            assert extra == {
                "flux.lineage.job-namespace": b"flux://sim-devices",
                "flux.lineage.job-name": b"sim-devices",
                "flux.lineage.dataset-namespace": b"flux",
                "flux.lineage.dataset-name": b"fleet",
            }, topic
            assert (record.key, record.value, record.timestamp) == (
                before.key,
                before.value,
                before.timestamp,
            )
    assert all(r.writer["lineageHeaders"] is True for r in receipts)


def test_lineage_headers_change_the_fingerprint_only_when_set() -> None:
    plain = KafkaSettings.parse(BOOTSTRAP, INTERNAL)
    lined = KafkaSettings.parse(BOOTSTRAP, {**INTERNAL, "lineage-headers": "true"})
    shape = stream_shapes(DEVICES, SIMULATION, plain.shape)["site"]
    assert settings_fingerprint(shape, plain) != settings_fingerprint(shape, lined)


def test_lineage_headers_are_refused_for_an_external_audience() -> None:
    with pytest.raises(FluxError) as caught:
        KafkaSettings.parse(BOOTSTRAP, {"audience": "external", "lineage-headers": "true"})
    assert caught.value.code.code == "FLX-3504"
    assert "internal audience" in str(caught.value)


@pytest.mark.parametrize(
    "dataset",
    [
        ("postgresql://app:hunter2@dbhost:5432", "shop/orders"),  # pragma: allowlist secret
        ("flux", "Server=db;Password=hunter2"),  # pragma: allowlist secret
        ("flux", "AKIAIOSFODNN7EXAMPLE"),  # pragma: allowlist secret
    ],
)
def test_a_lineage_header_that_holds_a_credential_is_left_out(dataset: tuple) -> None:
    shape = stream_shapes(DEVICES, SIMULATION, ShapeSettings())["site"]
    headers = dict(lineage_headers(dataclasses.replace(shape, dataset=dataset)))
    assert headers["flux.lineage.job-name"] == b"sim-devices"
    for name, value in headers.items():
        assert b"hunter2" not in value and b"AKIA" not in value, name
    assert len(headers) < len(LINEAGE)


def test_a_lineage_header_with_no_utf8_form_is_left_out() -> None:
    shape = stream_shapes(DEVICES, SIMULATION, ShapeSettings())["site"]
    headers = dict(lineage_headers(dataclasses.replace(shape, dataset=("flux", "fleet\ud800"))))
    assert "flux.lineage.dataset-name" not in headers
    assert headers["flux.lineage.dataset-namespace"] == b"flux"


def test_the_retention_warning_writes_its_seconds_in_full(caplog: pytest.LogCaptureFixture) -> None:
    settings = KafkaSettings.parse(BOOTSTRAP, {**INTERNAL, "retention": "2592000"})
    snapshot = stream_shapes(DEVICES, SIMULATION, settings.shape)["device_current"]
    with caplog.at_level(logging.WARNING, logger="flux_engine.sinks.kafka"):
        assert kafka.retention_of(snapshot, settings) == -1
    assert any("retention=2592000 s was not applied" in r.getMessage() for r in caplog.records)


def test_retention_is_applied_on_a_topic_an_earlier_attempt_made(kept: Kept) -> None:
    """The receipt says the option applies when the deleting topic holds its value, whoever made it."""
    broker = FakeBroker()
    broker.add_topic("sim.reading", retention_ms="315360000000")
    broker.add_topic("sim.site", retention_ms="-1")
    receipts = deliver(kept, broker, {"retention": "315360000"})
    by_topic = {r.writer["topic"]: r.writer["retention"] for r in receipts}
    assert by_topic["sim.reading"]["applied"] is True
    assert by_topic["sim.site"] == {"option": 315360000000, "topicMs": "-1", "applied": False}
