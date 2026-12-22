# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A clone's Kafka target (:mod:`flux_engine.clone._kafka_target`), against the sink's fake broker.

The fixture is the recorded fleet bundle of the clone tests: its events stream ``vehicle_change``
is what a clone sends. The audience gate is the sink's, so most tests give the run a recorded grade
and one test lets the real gate refuse a run that pins no profile.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from flux_engine.clone import leaf as leaf_mod
from flux_engine.clone._kafka_target import KafkaRowTarget, open_kafka_target
from flux_engine.clone.directory import CloneDirectory
from flux_engine.clone.run import resume_clone, start_clone
from flux_engine.clone.targets import TargetRefused, open_target
from flux_engine.core.errors import FluxError
from flux_engine.sinks.errors import FLX_3505
from flux_engine.sinks.kafka import KafkaSettings
from flux_engine.sinks.receipts import RecordedGrade
from tests.clone._recorded import EVENTS, Recorded, build
from tests.sinks._kafka_fakes import FakeBroker, FakeClock, FakeTxn, Stored

pytestmark = pytest.mark.integration

#: January 2027, after every event time the fixture's first ticks hold.
WALL = 1_800_000_000_000
DAY = 86_400_000
DATA_TOPIC = f"sim.{EVENTS}"


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"))


@pytest.fixture(autouse=True)
def grade(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every run has a grade an internal audience accepts, unless the test undoes it."""
    monkeypatch.setattr(
        "flux_engine.stages.deliver.privacy_grade_of",
        lambda *args, **kwargs: RecordedGrade(grade="P1"),
    )


def target_of(
    broker: FakeBroker, options: Optional[Dict[str, str]] = None, **named: Any
) -> KafkaRowTarget:
    settings = KafkaSettings.parse(
        "localhost:9092", {"audience": "internal", "topic-prefix": "sim.", **(options or {})}
    )
    named.setdefault("prefix_given", True)
    return KafkaRowTarget(settings, broker=broker, clock=FakeClock(WALL), **named)


def run(
    recorded: Recorded, where: Path, broker: FakeBroker, *, ticks: int, options: Any = None
) -> Path:
    clone = where / "clone"
    target = target_of(broker, options)
    try:
        start_clone(
            recorded.bundle,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            clone_dir=clone,
            tick_ms=DAY,
            ticks=ticks,
            relay=target,
        )
    finally:
        target.close()
    return clone


def progress_records(broker: FakeBroker, topic: str) -> List[Dict[str, Any]]:
    return [json.loads(record.value or b"") for record in broker.read(topic)]


def only_progress_topic(broker: FakeBroker) -> str:
    (name,) = [name for name in broker.topics if name.endswith(".progress")]
    return name


def data(broker: FakeBroker) -> List[Stored]:
    return broker.read(DATA_TOPIC)


def clone_leaves(clone: Path) -> List[bytes]:
    with CloneDirectory.open(clone) as directory:
        return directory.leaves()


def test_each_tick_is_one_transaction_that_holds_its_rows_and_its_progress(
    recorded: Recorded, tmp_path: Path
) -> None:
    broker = FakeBroker()
    clone = run(recorded, tmp_path, broker, ticks=3)
    commits = [call for call in broker.calls if call[0] == "commit_records"]
    assert len(commits) == 3
    leaves = clone_leaves(clone)
    held = progress_records(broker, only_progress_topic(broker))
    assert [record["tick"] for record in held] == [1, 2, 3]
    for record in held:
        assert record["head"] == leaf_mod.head(leaves[: record["tick"] + 1])
        assert record["clone"] == json.loads((clone / "clone.json").read_text())["cloneId"]
    assert sum(record["record"] for record in held) == len(data(broker))
    assert len(data(broker)) > 0


def test_a_record_reaches_the_topic_after_its_tick_is_committed_in_the_clone_directory(
    recorded: Recorded, tmp_path: Path
) -> None:
    broker = FakeBroker()
    clone = tmp_path / "clone"
    seen: List[int] = []

    class Spy(KafkaRowTarget):
        def _send(self, tick: int, streams: Any, head: str) -> None:
            with CloneDirectory.open(clone) as directory:
                seen.append(directory.committed_tick() - tick)
            super()._send(tick, streams, head)

    settings = KafkaSettings.parse("localhost:9092", {"audience": "internal"})
    target = Spy(settings, broker=broker, clock=FakeClock(WALL))
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=clone,
        tick_ms=DAY,
        ticks=2,
        relay=target,
    )
    target.close()
    assert seen == [0, 0], "the tick was committed before it was sent, and no later one was"


def test_topics_are_made_to_keep_every_record_and_the_progress_topic_to_be_compacted(
    recorded: Recorded, tmp_path: Path
) -> None:
    broker = FakeBroker()
    run(recorded, tmp_path, broker, ticks=1)
    configs = broker.topics[DATA_TOPIC].configs
    assert configs["retention.ms"] == "-1" and configs["retention.bytes"] == "-1"
    progress = broker.topics[only_progress_topic(broker)]
    assert progress.partitions == 1 and progress.configs["cleanup.policy"] == "compact"


def test_the_producer_is_opened_before_the_progress_is_read(
    recorded: Recorded, tmp_path: Path
) -> None:
    broker = FakeBroker()
    run(recorded, tmp_path, broker, ticks=1)
    names = [call[0] for call in broker.calls]
    assert names.index("producer") < names.index("read_last")
    assert not any(call[0] == "progress" for call in broker.calls), "no consumer group is used"


def test_a_resume_sends_only_the_ticks_kafka_does_not_hold(
    recorded: Recorded, tmp_path: Path
) -> None:
    whole = FakeBroker()
    (tmp_path / "whole").mkdir()
    run(recorded, tmp_path / "whole", whole, ticks=4)
    broker = FakeBroker()
    first = tmp_path / "first"
    first.mkdir()
    clone = run(recorded, first, broker, ticks=2)
    resumed = target_of(broker)
    resumed.attach(clone)
    resume_clone(clone, ticks=2, relay=resumed)
    resumed.close()
    assert [record.value for record in data(broker)] == [record.value for record in data(whole)]
    ticks = [r["tick"] for r in progress_records(broker, only_progress_topic(broker))]
    assert ticks == [1, 2, 3, 4]


def test_a_tick_the_directory_committed_and_kafka_did_not_is_sent_on_resume(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reference = FakeBroker()
    (tmp_path / "ref").mkdir()
    run(recorded, tmp_path / "ref", reference, ticks=3)

    broker = FakeBroker()
    original = FakeTxn.commit_records
    state = {"commits": 0}

    def commit_records(self: FakeTxn) -> None:
        state["commits"] += 1
        if state["commits"] == 3:
            raise FluxError(FLX_3505, "kafka: could not commit the transaction")
        original(self)

    monkeypatch.setattr(FakeTxn, "commit_records", commit_records)
    (tmp_path / "cut").mkdir()
    with pytest.raises(FluxError):
        run(recorded, tmp_path / "cut", broker, ticks=3)
    monkeypatch.setattr(FakeTxn, "commit_records", original)
    clone = tmp_path / "cut" / "clone"
    assert [r["tick"] for r in progress_records(broker, only_progress_topic(broker))] == [1, 2]
    with CloneDirectory.open(clone) as directory:
        assert directory.committed_tick() == 3
    resumed = target_of(broker)
    resumed.attach(clone)
    resumed.close()
    assert [r["tick"] for r in progress_records(broker, only_progress_topic(broker))] == [1, 2, 3]
    assert [record.value for record in data(broker)] == [record.value for record in data(reference)]


def _resume_with(
    recorded: Recorded, tmp_path: Path, tamper: Any, options: Optional[Dict[str, str]] = None
) -> FakeBroker:
    """A clone of two ticks sent, *tamper* changes the broker, then a resume that must refuse."""
    broker = FakeBroker()
    clone = run(recorded, tmp_path, broker, ticks=2)
    tamper(broker, only_progress_topic(broker), clone)
    resumed = target_of(broker, options)
    with pytest.raises(TargetRefused) as caught:
        resumed.attach(clone)
    resumed.close()
    assert caught.value is not None
    broker.refused = str(caught.value)  # type: ignore[attr-defined]
    return broker


def _last(broker: FakeBroker, topic: str) -> Dict[str, Any]:
    return json.loads(broker.logs[topic][-1].value or b"")


def _replace_last(broker: FakeBroker, topic: str, document: Dict[str, Any]) -> None:
    record = broker.logs[topic][-1]
    broker.logs[topic][-1] = Stored(
        record.partition,
        record.key,
        json.dumps(document, sort_keys=True, separators=(",", ":")).encode("ascii"),
        record.timestamp,
        record.headers,
    )


def test_a_progress_record_of_another_clone_is_refused_and_not_overwritten(
    recorded: Recorded, tmp_path: Path
) -> None:
    def tamper(broker: FakeBroker, topic: str, clone: Path) -> None:
        document = _last(broker, topic)
        document["clone"] = "sha256:" + "0" * 64
        _replace_last(broker, topic, document)

    broker = _resume_with(recorded, tmp_path, tamper)
    assert "names another clone" in broker.refused  # type: ignore[attr-defined]
    topic = only_progress_topic(broker)
    assert len(broker.logs[topic]) == 2, "nothing was written over it"
    assert _last(broker, topic)["clone"] == "sha256:" + "0" * 64


def test_a_progress_record_made_with_other_settings_is_refused_and_not_overwritten(
    recorded: Recorded, tmp_path: Path
) -> None:
    def tamper(broker: FakeBroker, topic: str, clone: Path) -> None:
        document = _last(broker, topic)
        document["settings"] = "0" * 16
        _replace_last(broker, topic, document)

    broker = _resume_with(recorded, tmp_path, tamper)
    assert "other key, value or topic settings" in broker.refused  # type: ignore[attr-defined]
    assert len(broker.logs[only_progress_topic(broker)]) == 2


def test_a_progress_record_whose_head_the_clones_leaves_do_not_give_is_refused(
    recorded: Recorded, tmp_path: Path
) -> None:
    def tamper(broker: FakeBroker, topic: str, clone: Path) -> None:
        document = _last(broker, topic)
        document["head"] = "sha256:" + "1" * 64
        _replace_last(broker, topic, document)

    broker = _resume_with(recorded, tmp_path, tamper)
    assert "does not match the clone's leaves" in broker.refused  # type: ignore[attr-defined]


def test_a_progress_record_for_a_tick_the_clone_has_not_committed_is_refused(
    recorded: Recorded, tmp_path: Path
) -> None:
    def tamper(broker: FakeBroker, topic: str, clone: Path) -> None:
        document = _last(broker, topic)
        document["tick"] = 9
        _replace_last(broker, topic, document)

    broker = _resume_with(recorded, tmp_path, tamper)
    assert "does not match the clone's leaves" in broker.refused  # type: ignore[attr-defined]


@pytest.mark.parametrize("value", [b"not json", b'{"tick": 1}', b"[]", b'{"tick": true}'])
def test_a_record_under_the_clones_key_that_is_no_progress_record_is_refused(
    recorded: Recorded, tmp_path: Path, value: bytes
) -> None:
    def tamper(broker: FakeBroker, topic: str, clone: Path) -> None:
        record = broker.logs[topic][-1]
        broker.logs[topic][-1] = Stored(
            record.partition, record.key, value, record.timestamp, record.headers
        )

    broker = _resume_with(recorded, tmp_path, tamper)
    assert "is not a clone's progress record" in broker.refused  # type: ignore[attr-defined]
    assert broker.logs[only_progress_topic(broker)][-1].value == value


def test_a_clone_whose_progress_topic_is_gone_beside_its_data_topics_is_refused(
    recorded: Recorded, tmp_path: Path
) -> None:
    broker = FakeBroker()
    clone = run(recorded, tmp_path, broker, ticks=2)
    topic = only_progress_topic(broker)
    del broker.topics[topic], broker.logs[topic]
    resumed = target_of(broker)
    with pytest.raises(TargetRefused, match="holds no progress topic for this clone"):
        resumed.attach(clone)
    resumed.close()
    assert not any(call[0] == "commit_records" for call in broker.calls[-3:])


def test_a_send_that_failed_before_its_first_commit_is_sent_again_and_not_refused(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reference = FakeBroker()
    (tmp_path / "ref").mkdir()
    run(recorded, tmp_path / "ref", reference, ticks=1)

    broker = FakeBroker()
    original = FakeTxn.commit_records
    state = {"commits": 0}

    def commit_records(self: FakeTxn) -> None:
        state["commits"] += 1
        if state["commits"] == 1:
            raise FluxError(FLX_3505, "kafka: could not commit the transaction")
        original(self)

    monkeypatch.setattr(FakeTxn, "commit_records", commit_records)
    (tmp_path / "cut").mkdir()
    with pytest.raises(FluxError):
        run(recorded, tmp_path / "cut", broker, ticks=2)
    monkeypatch.setattr(FakeTxn, "commit_records", original)
    assert broker.read(DATA_TOPIC) == [], "nothing of the failed transaction is visible"
    clone = tmp_path / "cut" / "clone"
    resumed = target_of(broker)
    resumed.attach(clone)
    resumed.close()
    assert [record.value for record in data(broker)] == [record.value for record in data(reference)]
    assert [r["tick"] for r in progress_records(broker, only_progress_topic(broker))] == [1]


def test_a_fresh_clone_on_a_cluster_with_no_topics_catches_up_from_nothing(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone = tmp_path / "plain"
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=clone,
        tick_ms=DAY,
        ticks=2,
    )
    broker = FakeBroker()
    attached = target_of(broker)
    attached.attach(clone)
    attached.close()
    assert [r["tick"] for r in progress_records(broker, only_progress_topic(broker))] == [1, 2]


def test_the_gate_refuses_a_run_that_pins_no_profile_before_anything_is_made(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.undo()
    broker = FakeBroker()
    with pytest.raises(FluxError) as caught:
        run(recorded, tmp_path, broker, ticks=1)
    assert caught.value.code.code == "FLX-3512"
    assert not any(call[0] in ("create", "producer", "describe") for call in broker.calls)


def test_a_topic_whose_retention_would_delete_the_stream_is_refused_before_anything_is_sent(
    recorded: Recorded, tmp_path: Path
) -> None:
    broker = FakeBroker()
    broker.add_topic(DATA_TOPIC, retention_ms="86400000")
    with pytest.raises(FluxError) as caught:
        run(recorded, tmp_path, broker, ticks=2)
    assert caught.value.code.code == "FLX-3514" and "retention.ms" in str(caught.value)
    assert "--sink-opt" not in str(caught.value), "the message names a clone's options"
    assert broker.read(DATA_TOPIC) == []
    assert not any(call[0] in ("commit_records", "commit") for call in broker.calls)


def test_a_topic_with_a_size_limit_is_refused_before_anything_is_sent(
    recorded: Recorded, tmp_path: Path
) -> None:
    broker = FakeBroker()
    broker.add_topic(DATA_TOPIC, retention_bytes="1000000")
    with pytest.raises(FluxError) as caught:
        run(recorded, tmp_path, broker, ticks=1)
    assert caught.value.code.code == "FLX-3514" and "retention.bytes" in str(caught.value)
    assert broker.read(DATA_TOPIC) == []


def test_a_progress_topic_that_deletes_is_refused(recorded: Recorded, tmp_path: Path) -> None:
    broker = FakeBroker()
    broker.add_topic("kept.progress", cleanup_policy="compact,delete")
    with pytest.raises(FluxError) as caught:
        _run_named(recorded, tmp_path, broker)
    assert caught.value.code.code == "FLX-3514" and "compaction alone" in str(caught.value)
    assert broker.read(DATA_TOPIC) == []


def _run_named(recorded: Recorded, where: Path, broker: FakeBroker) -> Path:
    clone = where / "clone"
    target = target_of(broker, None, progress_topic="kept.progress")
    try:
        start_clone(
            recorded.bundle,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            clone_dir=clone,
            tick_ms=DAY,
            ticks=1,
            relay=target,
        )
    finally:
        target.close()
    return clone


def test_a_progress_topic_with_more_than_one_partition_is_refused(
    recorded: Recorded, tmp_path: Path
) -> None:
    broker = FakeBroker()
    broker.add_topic("kept.progress", partitions=3, cleanup_policy="compact")
    with pytest.raises(FluxError, match="3 partitions"):
        _run_named(recorded, tmp_path, broker)


def test_the_progress_topic_can_be_named_and_is_then_made_there(
    recorded: Recorded, tmp_path: Path
) -> None:
    broker = FakeBroker()
    _run_named(recorded, tmp_path, broker)
    assert broker.topics["kept.progress"].configs["cleanup.policy"] == "compact"
    assert [r["tick"] for r in progress_records(broker, "kept.progress")] == [1]


def test_a_registry_and_a_pace_are_refused_for_a_clone() -> None:
    broker = FakeBroker()
    for options in ({"registry": "http://localhost:8081"}, {"pace": "x60"}):
        settings = KafkaSettings.parse("localhost:9092", {"audience": "internal", **options})
        with pytest.raises(FluxError) as caught:
            KafkaRowTarget(settings, broker=broker)
        assert caught.value.code.code == "FLX-3504"
    assert broker.calls == []


def test_an_option_that_carries_a_password_is_refused_and_not_echoed() -> None:
    with pytest.raises(FluxError) as caught:
        open_kafka_target("localhost:9092", {"audience": "internal", "sasl-password": "hunter2"})
    assert caught.value.code.code == "FLX-3504" and "hunter2" not in str(caught.value)


def test_the_options_of_a_kafka_target_are_refused_for_a_file(tmp_path: Path) -> None:
    with pytest.raises(TargetRefused, match="--to-opt is for a Kafka target"):
        open_target(str(tmp_path / "rows.ndjson"), options={"audience": "internal"})
    assert not (tmp_path / "rows.ndjson").exists()


def test_the_progress_and_profile_options_are_the_clones_own_and_the_sinks_never_see_them() -> None:
    from flux_engine.clone._kafka_target import split_options

    rest, progress, profile = split_options(
        {"audience": "external", "progress-topic": "p", "profile": "f.json", "retention": "7d"}
    )
    assert rest == {"audience": "external", "retention": "7d"}
    assert (progress, profile) == ("p", "f.json")


def _cli(argv: List[str], capsys: pytest.CaptureFixture[str]) -> Any:
    from flux_engine.cli import main

    code = main(argv)
    out, err = capsys.readouterr()
    return code, out, err


def test_to_opt_without_a_target_is_a_usage_error_before_anything_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    code, _, err = _cli(["clone", "up", "--ticks", "1", "--to-opt", "audience=internal"], capsys)
    assert code == 2 and "--to-opt is for a target" in err
    assert not any(tmp_path.iterdir())


def test_to_opt_with_a_file_target_is_refused_before_anything_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    argv = ["clone", "up", "--ticks", "1", "--to", "rows.ndjson", "--to-opt", "audience=internal"]
    code, _, err = _cli(argv, capsys)
    assert code == 2 and "--to-opt is for a Kafka target" in err
    assert not any(tmp_path.iterdir())


def test_a_kafka_target_with_no_audience_is_refused_before_the_genesis_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    code, _, err = _cli(["clone", "up", "--ticks", "1", "--to", "kafka:localhost:9092"], capsys)
    assert code == 1 and "FLX-3504" in err and "audience" in err
    assert not any(tmp_path.iterdir()), "no state directory, no clone and no topic"


def test_a_password_given_as_an_option_is_refused_and_never_echoed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    argv = ["clone", "up", "--ticks", "1", "--to", "kafka:localhost:9092"]
    code, out, err = _cli(
        [*argv, "--to-opt", "audience=internal", "--to-opt", "sasl-password=hunter2"], capsys
    )
    assert code == 1 and "hunter2" not in out + err
    assert not any(tmp_path.iterdir())


def test_a_sinks_refusal_names_the_options_of_a_clone() -> None:
    with pytest.raises(FluxError) as caught:
        open_kafka_target("localhost:9092", {})
    assert "--to-opt audience=" in str(caught.value) and "--sink-opt" not in str(caught.value)


def test_a_resume_reads_the_bundle_and_state_directory_it_is_given(tmp_path: Path) -> None:
    import shutil

    own = build(tmp_path / "own") if (tmp_path / "own").mkdir() is None else None
    assert own is not None
    broker = FakeBroker()
    clone = run(own, tmp_path, broker, ticks=2)
    moved_bundle, moved_state = tmp_path / "moved-bundle", tmp_path / "moved-state"
    shutil.move(str(own.bundle), moved_bundle)
    shutil.move(str(own.state), moved_state)
    stale = target_of(broker)
    with pytest.raises(TargetRefused, match="is not in the state directory"):
        stale.attach(clone)
    stale.close()
    given = target_of(broker)
    given.attach(clone, bundle=moved_bundle, state_dir=moved_state)
    given.close()
    assert [r["tick"] for r in progress_records(broker, only_progress_topic(broker))] == [1, 2]


def test_a_data_topic_that_is_gone_while_the_progress_survives_is_refused(
    recorded: Recorded, tmp_path: Path
) -> None:
    broker = FakeBroker()
    clone = run(recorded, tmp_path, broker, ticks=3)
    del broker.topics[DATA_TOPIC], broker.logs[DATA_TOPIC]
    resumed = target_of(broker)
    with pytest.raises(TargetRefused, match="a topic of a stream is not there"):
        resumed.attach(clone)
    resumed.close()
    assert DATA_TOPIC not in broker.logs or broker.logs[DATA_TOPIC] == []


def test_a_tick_changed_after_it_was_committed_is_not_sent(
    recorded: Recorded, tmp_path: Path
) -> None:
    plain = tmp_path / "plain"
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=plain,
        tick_ms=DAY,
        ticks=2,
    )
    stream = next((plain / "segments" / "streams" / EVENTS).glob("*0002.ndjson"))
    stream.write_bytes(stream.read_bytes().replace(b"1", b"7", 1))
    broker = FakeBroker()
    attached = target_of(broker)
    with pytest.raises(TargetRefused, match="not the bytes its manifest names"):
        attached.attach(plain)
    attached.close()
    assert [r["tick"] for r in progress_records(broker, only_progress_topic(broker))] == [1]


def test_a_receipt_that_cannot_be_read_is_refused_and_not_left_as_an_empty_header(
    tmp_path: Path,
) -> None:
    own = build(tmp_path / "own") if (tmp_path / "own").mkdir() is None else None
    assert own is not None
    (own.state / "runs" / own.run_id / "receipt.json").rename(tmp_path / "receipt.json")
    broker = FakeBroker()
    with pytest.raises((FluxError, OSError)):
        run(own, tmp_path, broker, ticks=1)
    assert broker.logs.get(DATA_TOPIC, []) == []


def test_a_progress_topic_with_weak_durability_is_refused(
    recorded: Recorded, tmp_path: Path
) -> None:
    broker = FakeBroker()
    broker.broker_count = 3
    broker.add_topic("kept.progress", partitions=1, replicas=1, cleanup_policy="compact")
    with pytest.raises(FluxError) as caught:
        _run_named(recorded, tmp_path, broker)
    assert caught.value.code.code == "FLX-3514"


@pytest.mark.parametrize("name", ["bad name", "", "a/b"])
def test_a_progress_topic_name_that_is_no_topic_name_is_refused_before_the_clone_starts(
    name: str,
) -> None:
    with pytest.raises(FluxError) as caught:
        open_kafka_target("localhost:9092", {"audience": "internal", "progress-topic": name})
    assert caught.value.code.code == "FLX-3504" and "progress-topic" in str(caught.value)


def test_resume_to_opt_without_a_target_is_a_usage_error(
    recorded: Recorded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clone = tmp_path / "clone"
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=clone,
        tick_ms=DAY,
        ticks=1,
    )
    code, _, err = _cli(
        ["clone", "resume", str(clone), "--ticks", "1", "--to-opt", "audience=internal"], capsys
    )
    assert code == 2 and "--to-opt is for a target" in err


def test_a_to_opt_that_is_no_pair_names_the_right_flag(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        _cli(["clone", "up", "--ticks", "1", "--to-opt", "badoption"], capsys)
    err = capsys.readouterr().err
    assert "--to-opt" in err and "expected KEY=VALUE" in err and "sink-opt" not in err


def test_a_clone_up_that_a_kafka_target_refuses_leaves_no_clone_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the Kafka client the gate refuses the demo world (FLX-3512) after its genesis run is made;
    without the extra the command stops at FLX-3501 before any work. Either way no clone is made."""
    try:
        import confluent_kafka  # noqa: F401

        installed = True
    except ImportError:
        installed = False
    monkeypatch.undo()
    monkeypatch.chdir(tmp_path)
    argv = ["clone", "up", "--ticks", "1", "--clone-dir", "c", "--state-dir", "s"]
    code, _, err = _cli(
        [*argv, "--to", "kafka:localhost:9092", "--to-opt", "audience=internal"], capsys
    )
    assert code == 1
    assert not (tmp_path / "c").exists(), "no clone directory is left"
    if installed:
        assert "FLX-3512" in err
        assert any((tmp_path / "s" / "runs").iterdir()), "the genesis run is a record of its own"
    else:
        assert "FLX-3501" in err
        assert not (tmp_path / "s").exists(), "refused before the genesis run: nothing is written"


def test_the_gate_of_an_external_audience_names_the_clones_profile_option(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "flux_engine.stages.deliver.privacy_grade_of",
        lambda *args, **kwargs: RecordedGrade(grade="P1"),
    )
    broker = FakeBroker()
    with pytest.raises(FluxError) as caught:
        run(recorded, tmp_path, broker, ticks=1, options={"audience": "external"})
    assert caught.value.code.code == "FLX-3512"
    assert "--to-opt profile=FILE" in str(caught.value) and "--profile must" not in str(
        caught.value
    )


def test_a_run_that_is_not_the_clones_is_refused_before_the_gate_reads_it(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    one = build(tmp_path / "a")
    other = build(tmp_path / "b", last_day="2024-06-01")
    assert one.run_id != other.run_id or one.state != other.state
    broker = FakeBroker()
    clone = run(one, tmp_path, broker, ticks=1)
    again = target_of(broker)
    with pytest.raises(TargetRefused, match="state directory"):
        again.attach(clone, bundle=other.bundle, state_dir=other.state)
    again.close()
    assert [r["tick"] for r in progress_records(broker, only_progress_topic(broker))] == [1]


def test_a_state_directory_whose_run_digest_is_another_is_refused_before_the_gate(
    recorded: Recorded, tmp_path: Path
) -> None:
    import shutil

    broker = FakeBroker()
    clone = run(recorded, tmp_path, broker, ticks=1)
    copy = tmp_path / "copy"
    shutil.copytree(recorded.state, copy)
    path = copy / "runs" / recorded.run_id / "run-digest.json"
    document = json.loads(path.read_text())
    document["kernelVersion"] = "9.9.9"
    path.write_text(json.dumps(document))
    again = target_of(broker)
    with pytest.raises(TargetRefused, match="not the run this clone was made from"):
        again.attach(clone, state_dir=copy)
    again.close()
    assert not any(call[0] in ("describe", "producer") for call in broker.calls[-4:])


def test_a_receipt_that_is_missing_is_a_refusal_and_not_a_raw_error(tmp_path: Path) -> None:
    (tmp_path / "own").mkdir()
    own = build(tmp_path / "own")
    broker = FakeBroker()
    clone = run(own, tmp_path, broker, ticks=1)
    (own.state / "runs" / own.run_id / "receipt.json").rename(tmp_path / "receipt.json")
    again = target_of(broker)
    with pytest.raises(FluxError, match="receipt.json cannot be read"):
        again.attach(clone)
    again.close()


@pytest.mark.parametrize("name", [".", "..", "_schemas", "__consumer_offsets"])
def test_a_progress_topic_that_is_a_dot_name_or_one_of_the_brokers_own_is_refused(
    name: str,
) -> None:
    with pytest.raises(FluxError, match="progress-topic"):
        open_kafka_target("localhost:9092", {"audience": "internal", "progress-topic": name})


def test_the_durability_refusal_of_the_progress_topic_names_the_option_that_fixes_it(
    recorded: Recorded, tmp_path: Path
) -> None:
    broker = FakeBroker()
    broker.broker_count = 3
    broker.add_topic("kept.progress", partitions=1, replicas=1, cleanup_policy="compact")
    with pytest.raises(FluxError) as caught:
        _run_named(recorded, tmp_path, broker)
    assert "--to-opt progress-topic=NAME" in str(caught.value)
    assert "--sink-opt" not in str(caught.value)


def test_a_refusal_after_the_clone_was_made_says_where_the_clone_is_and_how_to_go_on(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone import stages

    broker = FakeBroker()
    broker.add_topic(DATA_TOPIC, retention_ms="86400000")
    monkeypatch.setattr(
        "flux_engine.clone._kafka_target.open_kafka_target",
        lambda target, options: target_of(broker, options),
    )
    clone = tmp_path / "clone"
    result = stages.up_stage(
        recorded.bundle,
        ticks=1,
        clone_dir=clone,
        state_dir=tmp_path / "state",
        to="kafka:localhost:9092",
        to_options={"audience": "internal"},
    )
    assert not result.success and result.error_code == "FLX-3514"
    assert f"the clone was made at {clone}" in result.stderr
    assert "fluxsim clone resume" in result.stderr and "--to kafka:localhost:9092" in result.stderr
    assert clone.exists()


def test_a_tombstone_under_the_clones_key_is_refused_and_not_read_as_no_progress(
    recorded: Recorded, tmp_path: Path
) -> None:
    broker = FakeBroker()
    clone = run(recorded, tmp_path, broker, ticks=2)
    topic = only_progress_topic(broker)
    before = len(data(broker))
    last = broker.logs[topic][-1]
    broker.logs[topic].append(Stored(last.partition, last.key, None, last.timestamp, last.headers))
    resumed = target_of(broker)
    with pytest.raises(TargetRefused, match="is not a clone's progress record"):
        resumed.attach(clone)
    resumed.close()
    assert len(data(broker)) == before, "nothing was sent again"


def test_two_clones_of_one_run_write_to_topics_of_their_own_by_default(
    recorded: Recorded, tmp_path: Path
) -> None:
    broker = FakeBroker()
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        target = target_of(broker, prefix_given=False)
        clone = tmp_path / name / "clone"
        try:
            start_clone(
                recorded.bundle,
                run_id=recorded.run_id,
                state_dir=recorded.state,
                clone_dir=clone,
                tick_ms=DAY,
                ticks=1,
                relay=target,
            )
        finally:
            target.close()
    topics = sorted(name for name in broker.topics if not name.endswith(".progress"))
    assert len(topics) == 2 and all(t.startswith("flux-clone-") for t in topics)
    assert DATA_TOPIC not in broker.topics
    held = [len(broker.logs[t]) for t in topics]
    assert held[0] == held[1] > 0, "each clone's records are in its own topic"
    progress = sorted(name for name in broker.topics if name.endswith(".progress"))
    assert len(progress) == 2 and not set(progress) & set(topics), "no topic is shared"


def test_a_prefix_that_is_given_is_the_one_used(recorded: Recorded, tmp_path: Path) -> None:
    broker = FakeBroker()
    run(recorded, tmp_path, broker, ticks=1, options={"topic-prefix": "mine."})
    assert f"mine.{EVENTS}" in broker.topics and DATA_TOPIC not in broker.topics


def test_a_detached_start_refuses_a_password_option_before_the_child_is_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone import stages

    spawned: List[Any] = []
    monkeypatch.setattr(stages, "_up_command_available", lambda: True)
    monkeypatch.setattr(stages, "_fluxsim", lambda: "/bin/fluxsim")
    monkeypatch.setattr(stages, "_spawn_clone_up", lambda argv, stderr=None: spawned.append(argv))
    result = stages.up_stage(
        None,
        detach=True,
        pace="x60",
        clone_dir=tmp_path / "c",
        state_dir=tmp_path / "s",
        to="kafka:localhost:9092",
        to_options={"audience": "internal", "sasl-password": "hunter2"},
    )
    assert not result.success and result.error_code == "FLX-3504"
    assert "hunter2" not in result.stderr
    assert spawned == []


def test_a_failure_after_the_clone_exists_gets_no_resume_hint_for_a_file_target(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone import stages
    from flux_engine.clone.run import CloneError

    def made_then_failed(*args: Any, **kwargs: Any) -> Any:
        kwargs["clone_dir"].mkdir()
        raise CloneError("the clone did not hold")

    monkeypatch.setattr("flux_engine.clone.run.start_clone", made_then_failed)
    result = stages.up_stage(
        recorded.bundle,
        ticks=1,
        clone_dir=tmp_path / "clone",
        state_dir=tmp_path / "state",
        to=str(tmp_path / "rows.ndjson"),
    )
    assert not result.success
    assert "the clone did not hold" in result.stderr and "clone resume" not in result.stderr


def test_lineage_headers_are_on_every_record_of_a_clone(recorded: Recorded, tmp_path: Path) -> None:
    broker = FakeBroker()
    run(recorded, tmp_path, broker, ticks=2, options={"lineage-headers": "true"})
    records = data(broker)
    assert records
    for record in records:
        names = [name for name, _ in record.headers]
        assert names[-1] == "flux.row"
        assert {name for name in names if name.startswith("flux.lineage.")} == {
            "flux.lineage.job-namespace",
            "flux.lineage.job-name",
            "flux.lineage.dataset-namespace",
            "flux.lineage.dataset-name",
        }


def test_a_compacted_data_topic_is_refused_before_anything_is_sent(
    recorded: Recorded, tmp_path: Path
) -> None:
    broker = FakeBroker()
    broker.add_topic(DATA_TOPIC, cleanup_policy="compact")
    with pytest.raises(FluxError) as caught:
        run(recorded, tmp_path, broker, ticks=1)
    assert caught.value.code.code == "FLX-3514" and "is compacted" in str(caught.value)
    assert "--sink-opt" not in str(caught.value), "the message names a clone's options"
    assert broker.read(DATA_TOPIC) == []
