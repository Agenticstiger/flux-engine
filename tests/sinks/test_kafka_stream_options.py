# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The Kafka sink's stream options, on the devices bundle and an in-memory broker (ADR 0038,
amendment of 2026-12-22): ``compact.EXPOSE``, the one-partition warning and ``lineage-headers``.

Each option is opt-in: a delivery without them writes what it wrote before, record for record,
with the same fingerprint (``test_a_delivery_without_the_options_is_unchanged``).
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import itertools
import json
import logging
import re
import shutil
from pathlib import Path
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple

import pytest
import yaml

import flux_engine
from flux_engine.core.digest import digest_of_contract
from flux_engine.core.errors import FluxError
from flux_engine.sinks import kafka
from flux_engine.sinks._kafka_records import lineage_headers
from flux_engine.sinks._kafka_shape import ShapeSettings, stream_shapes
from flux_engine.sinks.kafka import KafkaSettings, settings_fingerprint
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.run import run
from tests.stages.test_unnamed_version_run import _unrefused

from ._kafka_fakes import FakeBroker, FakeClock, Stored
from .test_kafka_sink import (
    BOOTSTRAP,
    DEVICES,
    INTERNAL,
    PROFILE,
    SIMULATION,
    TOPICS,
    WALL_2026,
    Kept,
    _kept,
    clean_delivery,
    deliver,
    visible,
)

pytestmark = pytest.mark.unit

#: The digest of every record one clean delivery leaves on the devices topics, and the settings
#: fingerprint of each stream, as the engine before these options wrote them (main db2c5405).
#: A change event names the engine's version (``source.version``), so the digest is of records
#: written under the version it was taken with.
BASE_VERSION = "0.19.0"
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
    kept: Kept, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(flux_engine, "__version__", BASE_VERSION)
    assert _records_digest(clean_delivery(kept)) == BASE_RECORDS_DIGEST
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


# -- which keys a compacted topic takes ------------------------------------------------------


@pytest.mark.parametrize("key", ["device_id", "device_id,firmware"])
def test_a_snapshot_key_that_holds_its_entity_is_taken_and_no_record_is_lost(
    kept: Kept, reference: Mapping[str, List[Stored]], key: str
) -> None:
    options = {"key.device_current": key, "key-format": "json" if "," in key else "string"}
    for more in ({}, {"compact.device_current": "true"}):
        broker = FakeBroker()
        broker.add_topic("sim.device_current", cleanup_policy="compact")
        deliver(kept, broker, {**options, **more})
        sent = broker.read("sim.device_current")
        assert len({record.key for record in sent}) == len(sent) == 60
        assert len(sent) == len(reference["sim.device_current"])


def _rows(stored: Sequence[Stored]) -> List[Dict[str, object]]:
    rows = [json.loads(record.value) for record in stored if record.value is not None]
    return [row["after"] if set(row) >= {"after", "op"} else row for row in rows]


def test_no_accepted_key_of_one_or_two_columns_repeats_in_the_streams_rows(
    reference: Mapping[str, List[Stored]],
) -> None:
    """The rule against the rows themselves: a key it calls safe never repeats, for any stream."""
    rows = {topic.removeprefix("sim."): _rows(stored) for topic, stored in reference.items()}
    for refused in ("device_version", "device_change", "device_month"):
        del rows[refused]  # an event history: refused whatever its key
    choices = {
        expose: [
            key
            for size in (1, 2)
            for key in itertools.combinations(sorted(found[0]), size)
            if all(row[column] is not None for row in found for column in key)
        ]
        for expose, found in rows.items()
    }
    accepted = 0
    for place in range(max(map(len, choices.values()))):
        keys = {expose: held[place] for expose, held in choices.items() if place < len(held)}
        for expose, key in keys.items():
            if expose != "device_current":
                continue
            settings = ShapeSettings(keys={expose: key}, key_format="json")
            try:
                stream_shapes(DEVICES, SIMULATION, settings, only=[expose])
            except FluxError as error:
                assert error.code.code == "FLX-3504"
                keys = {name: held for name, held in keys.items() if name != expose}
        shapes = stream_shapes(
            DEVICES, SIMULATION, ShapeSettings(keys=keys, key_format="json"), only=list(keys)
        )
        for expose, key in keys.items():
            if shapes[expose].compaction_shortens is None:
                seen = [tuple(str(row[column]) for column in key) for row in rows[expose]]
                assert len(set(seen)) == len(seen), (expose, key)
                accepted += 1
    assert accepted == 6  # site_id, reading_id, and device_id alone and with each other column


def _edited(
    tmp_path: Path, expose: str, *edits: Tuple[str, str], bundle: Optional[Path] = None
) -> Path:
    """The devices bundle, or *bundle*, with *expose*'s contract edited and each emit's digest new."""
    if bundle is None:
        bundle = tmp_path / "bundle"
        shutil.copytree(DEVICES, bundle)
    contract, simulation = bundle / "devices.fluid.yml", bundle / "simulation.flux.yml"
    head, mark, tail = contract.read_text(encoding="utf-8").partition(f"  - exposeId: {expose}\n")
    for old, new in edits:
        assert old in tail
        tail = tail.replace(old, new, 1)
    text = head + mark + tail
    contract.write_text(text, encoding="utf-8")
    digest = digest_of_contract(yaml.safe_load(text), subject="the contract").value
    pinned = re.sub(
        r'contractDigest: "sha256:[0-9a-f]+"',
        f'contractDigest: "{digest}"',
        simulation.read_text(encoding="utf-8"),
    )
    simulation.write_text(pinned, encoding="utf-8")
    return bundle


@pytest.mark.parametrize("keys", [{}, {"device_current": ("firmware",)}], ids=["default", "named"])
def test_a_snapshot_without_its_entitys_column_is_told_so_and_not_to_pick_a_key(
    tmp_path: Path, keys: Mapping[str, Tuple[str, ...]]
) -> None:
    """No key of such a snapshot is safe on its compacted topic, so no key is suggested."""
    bundle = _edited(
        tmp_path,
        "device_current",
        ("        - { name: device_id, type: INT, required: true }\n", ""),
        (
            "name: device, type: primary, expr: device_id",
            "name: device, type: primary, expr: status",
        ),
    )
    with pytest.raises(FluxError) as caught:
        stream_shapes(bundle, SIMULATION, ShapeSettings(keys=keys))
    text = str(caught.value)
    assert "device_id" in text and "the snapshot needs" in text and "--sink-opt" not in text
    assert "use key." not in text


def _with_a_card(root: Path) -> Kept:
    """The devices run with one card per device: a unique foreign key each version carries over.

    ``plan`` refuses such a history (``FLX-3403``), so the run is one recorded before it did.
    """
    bundle = root / "bundle"
    shutil.copytree(DEVICES, bundle)
    contract = yaml.safe_load((bundle / "devices.fluid.yml").read_text(encoding="utf-8"))
    simulation = yaml.safe_load((bundle / "simulation.flux.yml").read_text(encoding="utf-8"))
    exposes = {expose["exposeId"]: expose for expose in contract["exposes"]}
    card = copy.deepcopy(exposes["site"])
    card["exposeId"] = card["binding"]["location"]["table"] = "card"
    card["contract"]["schema"] = [
        {"name": "card_id", "type": "INT", "required": True},
        {"name": "issued_on", "type": "DATE", "required": True},
    ]
    card["semantics"] = {
        "entities": [{"name": "card", "type": "primary", "expr": "card_id"}],
        "dimensions": [{"name": "issued_on", "type": "time"}],
    }
    contract["exposes"].append(card)
    for name in ("device_version", "device_current"):
        exposes[name]["contract"]["schema"].append(
            {"name": "card_id", "type": "INT", "required": True}
        )
    semantics = exposes["device_version"]["semantics"]
    semantics["entities"].append({"name": "card", "type": "unique", "expr": "card_id"})
    semantics["relationships"].append(
        {
            "name": "card",
            "to": "card",
            "fromColumns": ["card_id"],
            "toColumns": ["card_id"],
            "cardinality": "many_to_one",
            "joinType": "inner",
        }
    )
    digest = digest_of_contract(contract, subject="the contract").value
    simulation["spec"]["emits"].append(
        {"productRef": "fleet.devices", "exposeId": "card", "fluidVersion": "0.7.7"}
    )
    for emit in simulation["spec"]["emits"]:
        emit["provenance"] = {"contractDigest": digest}
    emits = simulation["extensions"]["com.agentics.flux/1"]["emits"]
    emits["card"] = {**copy.deepcopy(emits["site"]), "rows": 300}
    ids = {"range": {"min": "1", "max": "300"}}
    dates = {"range": {"min": "2023-01-01", "max": "2025-12-31"}}
    emits["card"]["fidelity"]["columns"] = {"card_id": ids, "issued_on": dates}
    emits["card"]["fidelity"]["properties"][0]["column"] = "card_id"
    for name in ("device_version", "device_current"):
        emits[name]["fidelity"]["columns"]["card_id"] = ids
    for name, document in (("devices.fluid.yml", contract), ("simulation.flux.yml", simulation)):
        (bundle / name).write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    with pytest.MonkeyPatch.context() as patched:
        _unrefused(patched)
        result = run(bundle, state_dir=root / "state", profile=PROFILE)
    assert result.success, result.stderr
    return Kept(bundle, RunLayout.for_state_dir(root / "state", result.artifacts["plan"]["run_id"]))


def _with_a_copied_start(root: Path) -> Kept:
    """The devices run with a snapshot that holds its version's start, which the history calls unique."""
    entity = "        - { name: device, type: natural, expr: device_id }\n"
    claim = "        - { name: started, type: unique, expr: valid_from }\n"
    bundle = _edited(root, "device_version", (entity, entity + claim))
    schema = "        - { name: device_id, type: INT, required: true }\n"
    column = "        - { name: valid_from, type: DATE, required: true }\n"
    bundle = _edited(root, "device_current", (schema, schema + column), bundle=bundle)
    result = run(bundle, state_dir=root / "state", profile=PROFILE)
    assert result.success, result.stderr
    return Kept(bundle, RunLayout.for_state_dir(root / "state", result.artifacts["plan"]["run_id"]))


@pytest.mark.parametrize(
    ("made", "key"), [(_with_a_card, "card_id"), (_with_a_copied_start, "valid_from")]
)
def test_a_snapshot_keyed_by_a_column_its_history_calls_unique_is_refused(
    tmp_path: Path, made: Callable[[Path], Kept], key: str
) -> None:
    """Only the entity is unique by construction in a snapshot, whatever a contract says."""
    kept = made(tmp_path)
    broker = FakeBroker()
    with pytest.raises(FluxError) as caught:
        deliver(kept, broker, {"key.device_current": key})
        sent = broker.read("sim.device_current")
        assert len({record.key for record in sent}) == len(sent), "a key repeats"
    assert caught.value.code.code == "FLX-3504"
    assert "use key.device_current=device_id" in str(caught.value)
    assert broker.calls == []
    deliver(kept, broker, {"key.device_current": f"device_id,{key}", "key-format": "json"})
    sent = broker.read("sim.device_current")
    assert len({record.key for record in sent}) == len(sent) == 60


def _scenario_run(root: Path) -> Kept:
    """The starter bundle's run, its table keyed by a primary entity and its profile pinned.

    The table declares no fidelity block, so its rows are the scenario's moments: a subscriber has
    as many as it had moments, whatever the contract calls the column.
    """
    bundle = root / "bundle"
    shutil.copytree(Path(flux_engine.__file__).parent / "starter" / "bundle", bundle)
    contract = bundle / "payment-recovery.fluid.yml"
    document = yaml.safe_load(contract.read_text(encoding="utf-8"))
    document["fluidVersion"] = "0.7.7"
    (expose,) = document["exposes"]
    expose["semantics"] = {
        "defaultAggTimeDimension": "aborted_at",
        "entities": [{"name": "subscriber", "type": "primary", "expr": "subscriber_id"}],
        "dimensions": [{"name": "aborted_at", "type": "time"}],
    }
    contract.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    path = bundle / "simulation.flux.yml"
    simulation = yaml.safe_load(path.read_text(encoding="utf-8"))
    (emit,) = simulation["spec"]["emits"]
    emit["fluidVersion"] = "0.7.7"
    digest = digest_of_contract(document, subject="the contract").value
    emit["provenance"] = {"contractDigest": digest}
    devices = yaml.safe_load((DEVICES / "simulation.flux.yml").read_text(encoding="utf-8"))
    pinned = devices["extensions"]["com.agentics.flux/1"]["profile"]
    simulation["extensions"] = {"com.agentics.flux/1": {"profile": pinned}}
    path.write_text(yaml.safe_dump(simulation, sort_keys=False), encoding="utf-8")
    result = run(bundle, state_dir=root / "state", profile=PROFILE)
    assert result.success, result.stderr
    return Kept(bundle, RunLayout.for_state_dir(root / "state", result.artifacts["plan"]["run_id"]))


def test_a_table_whose_rows_the_scenario_makes_is_refused_on_a_compacted_topic(
    tmp_path: Path,
) -> None:
    """Nothing keeps such a table's keys unique, so its whole primary entity may repeat."""
    expose, topic = "payment_recovery_moment", "sim.billing.payment-recovery.v1"
    kept = _scenario_run(tmp_path)
    later = FakeClock(WALL_2026 + 400 * 86_400_000)
    broker = FakeBroker()
    with pytest.raises(FluxError) as caught:
        deliver(kept, broker, {f"compact.{expose}": "true"}, clock=later)
        sent = broker.read(topic)
        assert len({record.key for record in sent}) == len(sent), "a key repeats"
    assert caught.value.code.code == "FLX-3504" and "the scenario" in str(caught.value)
    assert broker.calls == []
    broker.add_topic(topic, cleanup_policy="compact")
    with pytest.raises(FluxError) as caught:
        deliver(kept, broker, clock=later)
    assert caught.value.code.code == "FLX-3514" and "the scenario" in str(caught.value)
    assert broker.read(topic) == []
    # On a topic that deletes it is sent as before, repeated keys and all.
    broker = FakeBroker()
    deliver(kept, broker, clock=later)
    sent = broker.read(topic)
    assert 0 < len({record.key for record in sent}) < len(sent)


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
