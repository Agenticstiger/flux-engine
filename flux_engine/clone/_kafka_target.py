# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A clone's Kafka target: ``--to kafka:HOST:PORT`` (ADR 0045 section 2, ADR 0043 section 5).

The clone directory stays the record of reference. A tick reaches Kafka only after its manifest is
committed, as one transaction over the clone's topics: every record of every stream of the tick,
then one progress record on the clone's own compacted topic, all committed together or not at
all::

    {"clone": "sha256:...", "head": "sha256:...", "record": 31, "settings": "ab12...", "tick": 7}

The record is keyed by the clone's id. One ``transactional.id`` belongs to a clone and a target, and
opening its producer fences any earlier one, so a resume reads the progress after nothing else can
commit. The progress tick is the last tick Kafka holds whole. A resume refuses a record that is
another clone's, one whose head the clone's leaves do not give at its tick, one for a tick the clone
has not committed and one made with other key or value settings; then it sends the ticks the topics
do not have yet from the clone directory, and goes on.

The pieces are the Kafka sink's (ADR 0038): the audience gate, the stream shapes and the record
builder, the topic checks (a size limit, a retention that would delete the stream, the durability of
the topic: :func:`~flux_engine.sinks.kafka.checked_topic`), the time guard and the settings
fingerprint. A topic this target makes keeps every record (``retention.ms=-1`` unless ``retention``
says another). Values are plain JSON: a registry and a pace are not built for a clone.

The pattern, a transaction that holds the records and the progress that says they are there, is
that of exactly-once source connectors (KIP-618 of Apache Kafka); no code is taken from it.
"""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

from flux_engine import safeio
from flux_engine.clone import leaf as leaf_mod
from flux_engine.clone import tree
from flux_engine.clone.targets import TargetRefused
from flux_engine.core.canonical import canonical_bytes, sha256_hex
from flux_engine.core.errors import FluxError
from flux_engine.sinks._kafka_broker import Broker, TopicInfo, TxnProducer
from flux_engine.sinks._kafka_gate import require_grade
from flux_engine.sinks._kafka_records import RecordBuilder, lineage_headers
from flux_engine.sinks._kafka_shape import StreamShape, stream_shapes
from flux_engine.sinks.errors import FLX_3504, FLX_3514
from flux_engine.sinks.kafka import (
    _TRANSACTION_SHARE,
    DURABLE_MIN_INSYNC,
    UNLIMITED,
    Clock,
    KafkaSettings,
    TimeGuard,
    _durable,
    _refuse_weak_durability,
    _replication_factor,
    checked_topic,
    settings_fingerprint,
)

__all__ = ["KafkaRowTarget", "PROGRESS_OPTION", "open_kafka_target", "split_options"]

#: The option that names the clone's progress topic; the default is made from the clone's id.
PROGRESS_OPTION = "progress-topic"
#: The option that names the profile file an external audience is held to (the gate's).
PROFILE_OPTION = "profile"
#: The most bytes of a stream's tick a catch-up reads.
_MOST_TICK_BYTES = 1 << 30
#: The topic names the sink takes (``flux_engine.sinks._kafka_shape``): letters, digits, ``.``, ``_``, ``-``.
_TOPIC = re.compile(r"[A-Za-z0-9._-]{1,249}", re.ASCII)
_PROGRESS_KEYS = frozenset({"clone", "head", "record", "settings", "tick"})


@contextmanager
def _clone_words() -> Iterator[None]:
    """Say a sink's refusal in a clone's words: its settings are ``--to-opt``, not ``--sink-opt``."""
    try:
        yield
    except FluxError as error:
        said = error.detail.replace("--sink-opt", "--to-opt").replace(
            "which --profile must name", "which --to-opt profile=FILE must name"
        )
        if said == error.detail:
            raise
        raise FluxError(error.code, said) from None


def split_options(
    options: Mapping[str, str],
) -> Tuple[Dict[str, str], Optional[str], Optional[str]]:
    """The sink's options, the progress topic and the profile file *options* name.

    The last two are the clone's own options, so the sink's parser never sees them.
    """
    rest = dict(options)
    return rest, rest.pop(PROGRESS_OPTION, None), rest.pop(PROFILE_OPTION, None)


def open_kafka_target(target: str, options: Mapping[str, str]) -> "KafkaRowTarget":
    """The Kafka target of ``--to kafka:TARGET`` with ``--to-opt`` *options*, checked, nothing contacted.

    Every option is checked here, before the clone starts, as the sink's are: ``confluent-kafka`` is
    required (``FLX-3501`` without the ``[kafka]`` extra) and the credentials the ``-env`` options
    name are read when the first topic is opened. A secret is never an option's value.
    """
    from flux_engine.sinks._kafka_broker import ConfluentBroker
    from flux_engine.sinks._optional import require
    from flux_engine.sinks.kafka import known_strings_of, read_credentials

    rest, progress, profile = split_options(options)
    if progress is not None and (
        _TOPIC.fullmatch(progress) is None or progress in (".", "..") or progress.startswith("_")
    ):
        raise FluxError(
            FLX_3504,
            "the option progress-topic takes a topic name: letters, digits, '.', '_' and '-', "
            "at most 249 of them, and not one that starts with '_' (those are the brokers' own)",
        )
    with _clone_words():
        settings = KafkaSettings.parse(target, rest)
    require("confluent_kafka", extra="kafka", feature="the Kafka target of a clone")
    broker = ConfluentBroker(
        settings.client(), lambda: read_credentials(settings), lambda: known_strings_of(settings)
    )
    return KafkaRowTarget(
        settings,
        broker=broker,
        progress_topic=progress,
        profile=profile,
        prefix_given="topic-prefix" in rest,
    )


class KafkaRowTarget:
    """Where a clone's ticks go: Kafka, one transaction a tick, with the progress in it."""

    def __init__(
        self,
        settings: KafkaSettings,
        *,
        broker: Broker,
        clock: Optional[Clock] = None,
        progress_topic: Optional[str] = None,
        profile: Optional[str] = None,
        prefix_given: bool = False,
    ) -> None:
        if settings.registry is not None:
            raise FluxError(
                FLX_3504,
                "a clone's Kafka target writes plain JSON values: the option registry is not built "
                "for a clone yet",
            )
        if settings.pace.paced:
            raise FluxError(
                FLX_3504,
                "a clone sets its own pace: the option pace is not for a clone's Kafka target",
            )
        self._settings = settings
        self._broker = broker
        self._clock = clock or Clock()
        self._progress_topic = progress_topic
        self._profile = profile
        #: Whether ``topic-prefix`` was given; without it a clone's topics are named from its id.
        self._prefix_given = prefix_given
        #: A resume may name the bundle and the state directory (``--bundle``, ``--state-dir``).
        self._bundle_given: Optional[Path] = None
        self._state_given: Optional[Path] = None
        #: Set by the caller that records the run (``up``); a clone names its columns itself.
        self.columns_of: Any = None
        self._bound = False
        self._closed = False
        self._clone_id = ""
        self._key = b""
        self._streams: Tuple[str, ...] = ()
        self._shapes: Dict[str, StreamShape] = {}
        self._builders: Dict[str, RecordBuilder] = {}
        self._guards: Dict[str, TimeGuard] = {}
        self._index: Dict[str, int] = {}
        self._fingerprint = ""
        self._producer: Optional[TxnProducer] = None
        self._edge: Tuple[bytes, ...] = ()
        self._size = 0
        self._last_tick = 0

    def __repr__(self) -> str:
        return f"KafkaRowTarget(audience={self._settings.audience!r})"

    # -- the Relay protocol: the driver binds the target, begins it and hands it each tick ------

    def attach(
        self,
        clone_dir: Path,
        *,
        bundle: Optional[Path] = None,
        state_dir: Optional[Path] = None,
    ) -> None:
        """Bind to the clone at *clone_dir* and send what Kafka lacks of its committed ticks.

        A resume does this before it starts, as it does for a file. *bundle* and *state_dir* are the
        resume's own (``--bundle``, ``--state-dir``) and stand where the clone's source names the
        bundle and the run's state directory.
        """
        from flux_engine.clone.directory import CloneDirectory

        self._bundle_given = None if bundle is None else Path(bundle)
        self._state_given = None if state_dir is None else Path(state_dir)
        with CloneDirectory.open(clone_dir) as directory:
            self.bind(directory)

    def preflight(self, bundle: Path, state: Path, run_id: str) -> None:
        """The audience gate for the run of a clone that is not made yet, so a refusal leaves no clone.

        Nothing is contacted and nothing is written. The gate is a fact of the run, the same for
        every stream, so one refusal here is the refusal :meth:`bind` would make.
        """
        self._gate(state, run_id, bundle, ("the clone's streams",))

    def bind(self, directory: Any) -> None:
        """Check the clone against the gate, the topics and the progress; send what is missing.

        Nothing is sent before the producer is opened, which fences an earlier one, and the
        progress is read after it. Once bound, a call does nothing.
        """
        if self._bound:
            return
        self._bound = True
        try:
            self._bind(directory)
        except BaseException:
            self.close()
            raise

    def begin(self, leaves: Sequence[bytes]) -> None:
        """The clone's leaves, genesis first, as the run starts."""
        self._edge, self._size = tree.edge_of(leaves), len(leaves)

    def tick(self, tick: int, streams: Mapping[str, bytes], leaf: bytes) -> None:
        """Send tick *tick* and its progress as one transaction."""
        if not self._bound:
            raise TargetRefused("the Kafka target was not bound to a clone before its first tick")
        self._edge, self._size = tree.edge_append(self._edge, self._size, leaf)
        head = "sha256:" + tree.edge_root(self._edge, self._size).hex()
        self._send(tick, streams, head)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        producer, self._producer = self._producer, None
        if producer is not None:
            try:
                producer.abort()
            except Exception:  # noqa: BLE001 - the error that got here is the one to show
                pass
            try:
                producer.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            self._broker.close()
        except Exception:  # noqa: BLE001
            pass

    def __enter__(self) -> "KafkaRowTarget":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    # -- the binding -------------------------------------------------------------------------

    def _bind(self, directory: Any) -> None:
        manifest = directory.manifest
        source = directory.read_source()
        self._clone_id = str(manifest["cloneId"])
        self._key = self._clone_id.encode("ascii")
        self._streams = tuple(manifest["streams"])
        bundle = self._bundle_given or Path(source["bundle"])
        state = self._state_given or Path(
            source["stateDir"] if source["stateDir"] is not None else ".flux"
        )
        run_id = str(source["runId"])
        self._require_the_clones_run(state, run_id, manifest)
        simulation_id = self._simulation_id(bundle, source["simulationId"])
        output_digests = self._gate(state, run_id, bundle)
        self._shapes = self._shape_streams(bundle, simulation_id, state, run_id)
        self._fingerprint = self._target_fingerprint()
        engine_version = _engine_version()
        for name, shape in self._shapes.items():
            self._builders[name] = RecordBuilder(
                shape,
                run_id=run_id,
                output_digest=output_digests[name],
                engine_version=engine_version,
                extra_headers=lineage_headers(shape) if self._settings.lineage_headers else (),
            )
        identify = getattr(self._broker, "identify", None)
        if callable(identify):
            identify(f"flux-clone.{self._clone_hex()}")
        created, any_created = self._topics()
        progress_created = self._progress_topic_checked()
        # The producer first: opening it fences an earlier producer of this id, so nothing it
        # left open can commit after the progress is read.
        self._producer = self._broker.transactional_producer(
            self._transactional_id(),
            self._transactional_id(),
            compression=self._settings.compression,
        )
        leaves = directory.leaves()
        committed = directory.committed_tick()
        found = self._read_progress(leaves, committed)
        if found is not None and any_created:
            raise TargetRefused(
                "the progress record says Kafka holds ticks of this clone, and a topic of a "
                "stream is not there: its records are gone, and sending on would leave a gap; "
                "give a new topic-prefix and progress-topic to send the whole clone again"
            )
        # Every commit holds a progress record, so a clone with no record has had nothing committed,
        # and a send that failed before its first commit is sent again. The one case that could
        # repeat records is a progress topic made just now (the earlier one was deleted) beside
        # data topics that were there already.
        if found is None and committed > 0 and progress_created and not created:
            raise TargetRefused(
                "the cluster holds no progress topic for this clone, which has ticks, and its "
                "topics are there already: sending them again could repeat records; give a new "
                "topic-prefix and progress-topic, or delete the topics"
            )
        have = 0 if found is None else found
        for stream in self._streams:
            self._index[stream] = sum(
                directory.segment_manifest(tick)["streams"][stream].rows
                for tick in range(1, have + 1)
            )
        self._edge, self._size = tree.edge_of(leaves[: have + 1]), have + 1
        self._last_tick = have
        for tick in range(have + 1, committed + 1):
            held: Dict[str, bytes] = {}
            for name in self._streams:
                held[name] = self._verified(directory, name, tick)
            self.tick(tick, held, leaves[tick])

    @staticmethod
    def _require_the_clones_run(state: Path, run_id: str, manifest: Mapping[str, Any]) -> None:
        """Refuse a run that is not the one the clone was made from, before the gate reads it.

        A resume may name another state directory, and the gate and the shapes are the run's: the
        digest of the run's ``run-digest.json`` is the clone's ``genesis``, so a send that is checked
        against another run never starts. The clone's own check, later, says the same of the bundle.
        """
        from flux_engine.core.digest import digest_of_document
        from flux_engine.stages.errors import FLX_2109
        from flux_engine.stages.layout import RUN_FILE_REMEDY, RunLayout, read_json_object

        layout = RunLayout.for_state_dir(state, run_id)
        try:
            recorded = read_json_object(
                layout.run_digest_path, code=FLX_2109, remedy=RUN_FILE_REMEDY
            )
        except (FluxError, OSError):
            raise TargetRefused(
                f"the run {run_id} of this clone is not in the state directory {state}, or its "
                "run-digest.json cannot be read: give --state-dir of the clone's run"
            ) from None
        if digest_of_document(dict(recorded), subject="runDigest").value != manifest["genesis"]:
            raise TargetRefused(
                "the run in the state directory is not the run this clone was made from, so the "
                "gate would be read from another run: give the state directory of the clone's run"
            )

    @staticmethod
    def _verified(directory: Any, name: str, tick: int) -> bytes:
        """The bytes of *name* at *tick* once they are the bytes the tick's manifest names.

        A catch-up sends what the directory holds, and a commit to Kafka cannot be undone, so the
        bytes are checked here, as the clone's own check would check them later.
        """
        data = directory.read_stream_tick(name, tick, limit=_MOST_TICK_BYTES)
        if data is None:
            raise TargetRefused(f"tick {tick} is too large to send again")
        expected = directory.segment_manifest(tick)["streams"][name]
        if "sha256:" + sha256_hex(data) != expected.digest:
            raise TargetRefused(
                f"tick {tick} of {name!r} is not the bytes its manifest names: it was changed "
                "after it was committed, and is not sent"
            )
        return data

    def _simulation_id(self, bundle: Path, named: Optional[str]) -> str:
        if named is not None:
            return str(named)
        from flux_engine.runtime.cast import resolve_cast
        from flux_engine.seam.resolve import load_bundle

        loaded = load_bundle(bundle)
        return str(resolve_cast(loaded.flux_documents, simulation_id=None).simulation_id)

    def _gate(
        self, state: Path, run_id: str, bundle: Path, streams: Optional[Sequence[str]] = None
    ) -> Dict[str, str]:
        """The audience gate for every stream, and each stream's output digest as the run recorded it."""
        from flux_engine.stages.deliver import privacy_grade_of
        from flux_engine.stages.errors import FLX_2109
        from flux_engine.stages.layout import RUN_FILE_REMEDY, RunLayout, read_json_object

        layout = RunLayout.for_state_dir(state, run_id)
        # The receipt is read once, and the gate and the digests come from that one reading.
        try:
            receipt = read_json_object(layout.receipt_path, code=FLX_2109, remedy=RUN_FILE_REMEDY)
        except OSError:
            raise FluxError(
                FLX_3504,
                "the run's receipt.json cannot be read, so the records could not say which "
                "output they continue",
            ) from None
        recorded = privacy_grade_of(layout, bundle, profile=self._profile, receipt=receipt)
        with _clone_words():
            for name in streams if streams is not None else self._streams:
                require_grade(self._settings.audience, recorded, expose_id=name)
        if streams is not None:
            return {}
        emits = receipt.get("emits", {})
        digests: Dict[str, str] = {}
        for name in self._streams:
            entry = emits.get(name) if isinstance(emits, dict) else None
            digest = entry.get("outputDigest") if isinstance(entry, dict) else None
            if not isinstance(digest, str):
                raise FluxError(
                    FLX_3504,
                    f"the run's receipt names no output digest for the stream {name!r}, so its "
                    "records cannot say which output they continue",
                )
            digests[name] = digest
        return digests

    def _shape_streams(
        self, bundle: Path, simulation_id: str, state: Path, run_id: str
    ) -> Dict[str, StreamShape]:
        from flux_engine.clone.targets import stream_columns

        shape_settings = self._settings.shape
        if not self._prefix_given:
            # Two clones of one run, or a clone and a `run --sink kafka:` delivery, must not write
            # into one topic: their records carry no clone id and would interleave.
            shape_settings = replace(
                shape_settings, topic_prefix=f"flux-clone-{self._clone_hex()}."
            )
        with _clone_words():
            shapes = dict(
                stream_shapes(bundle, simulation_id, shape_settings, only=set(self._streams))
            )
        for name in self._streams:
            columns = tuple(stream_columns(state, run_id, name))
            if shapes[name].columns != columns:
                raise FluxError(
                    FLX_3504,
                    f"stream {name!r}: the columns of the clone's rows are not the columns the "
                    "bundle declares for it, so its records cannot be written",
                )
        return shapes

    def _target_fingerprint(self) -> str:
        parts = {
            name: settings_fingerprint(shape, self._settings)
            for name, shape in self._shapes.items()
        }
        topics = {name: shape.topic for name, shape in self._shapes.items()}
        return sha256_hex(canonical_bytes({"streams": parts, "topics": topics}))[:16]

    def _clone_hex(self) -> str:
        return self._clone_id.split(":", 1)[-1][:32]

    def _transactional_id(self) -> str:
        target = sha256_hex(self._settings.target.encode("utf-8"))[:8]
        return f"flux-clone.{self._clone_hex()}.{target}"

    @property
    def progress_topic(self) -> str:
        """The clone's compacted progress topic: its option, or one made from the clone's id."""
        return self._progress_topic or f"flux-clone-{self._clone_hex()}.progress"

    def _topics(self) -> Tuple[bool, bool]:
        """Check every data topic, with the sink's checks; whether this call made all, and any."""
        made = []
        for name, shape in self._shapes.items():
            with _clone_words():
                info, created = checked_topic(self._broker, self._settings, shape)
            made.append(created)
            self._guards[name] = TimeGuard(shape.topic, info, self._clock)
        return all(made), any(made)

    def _progress_topic_checked(self) -> bool:
        """The progress topic, made compacted when it is missing; refused unless it is compacted alone."""
        topic = self.progress_topic
        if topic in {shape.topic for shape in self._shapes.values()}:
            raise FluxError(FLX_3504, f"the progress topic {topic!r} is also the topic of a stream")
        info: Optional[TopicInfo] = self._broker.describe(topic)
        created = info is None
        brokers = self._broker.brokers()
        if info is None:
            info = self._broker.create(
                topic,
                partitions=1,
                replication_factor=_replication_factor(
                    topic, self._settings.replication_factor, brokers
                ),
                configs={
                    "cleanup.policy": "compact",
                    "retention.bytes": str(UNLIMITED),
                    **(
                        {"min.insync.replicas": str(DURABLE_MIN_INSYNC)}
                        if _durable(brokers)
                        else {}
                    ),
                },
            )
        try:
            _refuse_weak_durability(topic, info, brokers)
        except FluxError as error:
            raise FluxError(
                error.code,
                error.detail.replace(
                    "--sink-opt topic.EXPOSE=NAME", "--to-opt progress-topic=NAME"
                ),
            ) from None
        policy = info.configs.get("cleanup.policy", "delete")
        if policy != "compact":
            raise FluxError(
                FLX_3514,
                f"the progress topic {topic!r} has cleanup.policy={policy}: a clone's progress "
                "is kept by compaction alone, and deletion would lose it; set "
                "cleanup.policy=compact, or choose another topic with progress-topic=NAME",
            )
        if info.partitions != 1:
            raise FluxError(
                FLX_3514,
                f"the progress topic {topic!r} has {info.partitions} partitions: a clone's "
                "progress is read from one; choose another topic with progress-topic=NAME",
            )
        return created

    def _read_progress(self, leaves: Sequence[bytes], committed: int) -> Optional[int]:
        """The tick the progress record says Kafka holds, after the record is checked; ``None`` for none."""
        raw = self._broker.read_last(self.progress_topic, self._key)
        if raw is None:
            return None
        try:
            document = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            document = None
        if (
            not isinstance(document, dict)
            or set(document) != _PROGRESS_KEYS
            or isinstance(document["tick"], bool)
            or not isinstance(document["tick"], int)
            or document["tick"] < 0
            or not isinstance(document["head"], str)
        ):
            raise TargetRefused(
                f"the progress topic {self.progress_topic!r} holds a record under this clone's id "
                "that is not a clone's progress record: it is not overwritten; give another "
                "progress-topic"
            )
        if document["clone"] != self._clone_id:
            raise TargetRefused(
                f"the progress record under this clone's key in {self.progress_topic!r} names "
                "another clone: it is not overwritten; give another progress-topic"
            )
        if document["settings"] != self._fingerprint:
            raise TargetRefused(
                "the topics hold a delivery of this clone made with other key, value or topic "
                "settings; send it to other topics (topic-prefix) with a new progress-topic, or "
                "delete the topics and the progress"
            )
        tick, head = int(document["tick"]), str(document["head"])
        if tick > committed or leaf_mod.head(leaves[: tick + 1]) != head:
            raise TargetRefused(
                f"the progress record (tick {tick}) does not match the clone's leaves: it is not "
                "the progress of this clone, or the clone was restored from an older copy"
            )
        return tick

    # -- the send ---------------------------------------------------------------------------

    def _send(self, tick: int, streams: Mapping[str, bytes], head: str) -> None:
        producer = self._producer
        if producer is None:
            raise TargetRefused("the Kafka target is closed")
        batches: List[Tuple[str, Any, int]] = []
        records = 0
        for name in self._streams:
            content = streams.get(name, b"")
            if not content:
                continue
            rows = [json.loads(line) for line in safeio.json_lines(content.decode("utf-8"))]
            batch = self._builders[name].batch(rows, self._index[name], last=-1, text=True)
            with _clone_words():
                self._guards[name].check(batch.timestamps, batch.rows)
            batches.append((name, batch, len(rows)))
            records += len(batch.values)
        started = self._clock.monotonic()
        producer.begin()
        try:
            for name, batch, _ in batches:
                topic = self._shapes[name].topic
                for key, value, stamp, headers in zip(
                    batch.keys, batch.values, batch.timestamps, batch.headers, strict=True
                ):
                    producer.produce(topic, key, value, stamp, headers)
                self._require_time_left(started)
            producer.produce(
                self.progress_topic,
                self._key,
                _progress_value(self._clone_id, head, records, self._fingerprint, tick),
                self._clock.wall_ms(),
                (),
            )
            self._require_time_left(started)
            producer.commit_records()
        except BaseException:
            try:
                producer.abort()
            except Exception:  # noqa: BLE001 - the error that got here is the one to show
                pass
            raise
        for name, _, count in batches:
            self._index[name] += count
        self._last_tick = tick

    def _require_time_left(self, started: float) -> None:
        limit = self._settings.transaction_timeout
        if self._clock.monotonic() - started >= _TRANSACTION_SHARE * limit:
            raise FluxError(
                FLX_3514,
                f"a tick did not fit in one transaction of transaction-timeout={limit:g} s; "
                "raise transaction-timeout (and the brokers' transaction.max.timeout.ms)",
            )


def _progress_value(clone_id: str, head: str, records: int, fingerprint: str, tick: int) -> bytes:
    document = {
        "clone": clone_id,
        "head": head,
        "record": records,
        "settings": fingerprint,
        "tick": tick,
    }
    return json.dumps(document, sort_keys=True, separators=(",", ":")).encode("ascii")


def _engine_version() -> str:
    import flux_engine

    return str(flux_engine.__version__)
