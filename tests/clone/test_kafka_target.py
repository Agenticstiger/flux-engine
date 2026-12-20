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
    settings = KafkaSettings.parse("localhost:9092", {"audience": "internal", **(options or {})})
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


def test_a_clone_with_ticks_and_no_progress_on_a_cluster_that_has_its_topics_is_refused(
    recorded: Recorded, tmp_path: Path
) -> None:
    broker = FakeBroker()
    clone = run(recorded, tmp_path, broker, ticks=2)
    broker.logs[only_progress_topic(broker)].clear()
    resumed = target_of(broker)
    with pytest.raises(TargetRefused, match="holds no progress for this clone"):
        resumed.attach(clone)
    resumed.close()
    assert len(data(broker)) > 0 and not any(
        call[0] == "commit_records" for call in broker.calls[-3:]
    )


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
