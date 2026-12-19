# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The Kafka sink's only contact with a broker: the protocols it needs and the confluent-kafka adapter.

:class:`Broker` and :class:`TxnProducer` say what the sink asks of a cluster: describe or create a
topic, read a stream's committed progress, and send records in a transaction that also commits that
progress. :class:`ConfluentBroker` answers them with confluent-kafka's admin client, a consumer
that never subscribes (it only reads and commits offsets) and an idempotent transactional producer.
Every call to the library is here; the library is imported inside the methods that use it, so this
module imports without it and a test replaces the whole adapter.

Every error a library raises is shown scrubbed (:func:`~flux_engine.sinks._secrets.scrub`: the
target, the option values and the credential values the operator gave) as ``FLX-3505``, and the
library's exception is never chained. librdkafka's log goes to the ``flux_engine.sinks.kafka``
logger, each line scrubbed the same way, and its error callback is kept for the message of a
failure.

Standard library and :mod:`flux_engine` only, until a method runs.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import time
import weakref
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple

from flux_engine.core.errors import FluxError
from flux_engine.sinks._secrets import Known, scrub
from flux_engine.sinks.errors import FLX_3504, FLX_3505

__all__ = [
    "TOPIC_CONFIGS",
    "Broker",
    "ClientSettings",
    "ConfluentBroker",
    "Credentials",
    "TopicInfo",
    "TxnProducer",
    "UNLIMITED",
    "is_loopback",
]

LOGGER = logging.getLogger("flux_engine.sinks.kafka")

#: The topic configuration the sink reads: the effective values it checks a stream against.
TOPIC_CONFIGS: Tuple[str, ...] = (
    "cleanup.policy",
    "message.timestamp.type",
    "message.timestamp.before.max.ms",
    "message.timestamp.after.max.ms",
    "retention.ms",
    "retention.bytes",
    "min.insync.replicas",
)

#: ``retention.ms`` and ``retention.bytes`` of a topic that keeps what it holds without limit.
UNLIMITED = -1

#: The librdkafka partitioner that picks the partition Java's murmur2 picks.
PARTITIONER = "murmur2_random"

#: The compression codecs a producer may use (``compression.type``), and the default.
COMPRESSIONS: Tuple[str, ...] = ("none", "gzip", "snappy", "lz4", "zstd")
DEFAULT_COMPRESSION = "lz4"

#: What an unpaced stream's producer batches and queues: it waits 20 ms to fill a batch of up to
#: 100,000 records and holds up to a million, so the brokers are given few, large requests.
#: A paced stream keeps librdkafka's own 5 ms, so a record is not held back from its time.
UNPACED_PRODUCER: Mapping[str, Any] = {
    "linger.ms": 20,
    "batch.num.messages": 100_000,
    "queue.buffering.max.messages": 1_000_000,
}
PACED_PRODUCER: Mapping[str, Any] = {"linger.ms": 5}

#: A producer drains its delivery reports once for this many records, and when its queue is full.
POLL_EVERY = 1000
FULL_QUEUE_WAIT = 0.05
#: How many times in all a transaction call is made while the client calls its error retriable.
TXN_ATTEMPTS = 3

#: How long the adapter waits between two reads of metadata that is not yet settled.
_METADATA_WAIT = 0.2


def _resolve(name: str) -> List[str]:
    """Every address *name* resolves to; ``OSError`` when it does not. A test replaces this."""
    return [str(info[4][0]) for info in socket.getaddrinfo(name, None)]


def _is_loopback_address(text: str) -> bool:
    """Whether the address *text* is loopback; an IPv4-mapped IPv6 address counts by its IPv4 one."""
    address = ipaddress.ip_address(text.partition("%")[0])
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_loopback


def is_loopback(host: str) -> bool:
    """Whether *host* (a name or an address, with or without brackets) is this machine.

    A literal address is judged as it is. A name is resolved, and is this machine only when it
    resolves and every address it resolves to is loopback: ``localhost`` is not trusted by its
    spelling, and ``0.0.0.0`` and a name that does not resolve are not loopback.
    """
    name = host.strip("[]")
    try:
        return _is_loopback_address(name)
    except ValueError:
        pass
    try:
        addresses = _resolve(name)
        return bool(addresses) and all(_is_loopback_address(address) for address in addresses)
    except (OSError, UnicodeError, ValueError):
        return False


class _ScrubLog(logging.Filter):
    """Masks, in every line librdkafka logs, what each broker in use was given: the target and the
    credentials. One filter serves the logger; a broker is listed while its clients are open."""

    def __init__(self) -> None:
        super().__init__()
        self.owners: "weakref.WeakSet[ConfluentBroker]" = weakref.WeakSet()

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            text = record.getMessage()
            for owner in list(self.owners):
                text = scrub(text, owner._known(), sink="kafka")
        except Exception:  # noqa: BLE001
            text = "(a log line withheld: it could not be scrubbed)"
        record.msg, record.args = text, None
        return True


_SCRUBBER = _ScrubLog()


@dataclass(frozen=True)
class TopicInfo:
    """A topic as the brokers hold it: its partitions, the effective values of
    :data:`TOPIC_CONFIGS`, and the fewest replicas any of its partitions has (``None`` when the
    brokers did not say)."""

    partitions: int
    configs: Mapping[str, str]
    replication_factor: Optional[int] = None


class TxnProducer(Protocol):
    """An idempotent producer inside one ``transactional.id``."""

    def begin(self) -> None:
        """Begin a transaction."""

    def produce(
        self,
        topic: str,
        key: bytes,
        value: Optional[bytes],
        timestamp_ms: int,
        headers: Sequence[Tuple[str, bytes]],
    ) -> None:
        """Queue one record; raises when a delivery already failed."""

    def commit(self, *, topic: str, records: int, metadata: str) -> None:
        """Flush, add the stream's progress to the transaction and commit it.

        Raises when any record was not acknowledged.
        """

    def abort(self) -> None:
        """Abort the open transaction."""

    def close(self) -> None:
        """Release the producer."""


class Broker(Protocol):
    """What the Kafka sink asks of a cluster."""

    def describe(self, topic: str) -> Optional[TopicInfo]:
        """The topic, or ``None`` when it does not exist."""

    def create(
        self,
        topic: str,
        *,
        partitions: Optional[int],
        replication_factor: Optional[int],
        configs: Mapping[str, str],
    ) -> TopicInfo:
        """Create the topic (the brokers' defaults for what is ``None``) and describe it."""

    def progress(self, group: str, topic: str) -> Optional[str]:
        """The metadata *group* committed on partition 0 of *topic*, or ``None``."""

    def transactional_producer(
        self, transactional_id: str, group: str, *, compression: str = "none", paced: bool = False
    ) -> TxnProducer:
        """A producer under *transactional_id* whose transactions commit offsets of *group*.

        Records are compressed with *compression* (one of :data:`COMPRESSIONS`); a *paced*
        producer sends each record soon after it is queued, an unpaced one batches them.
        Initialising it fences any producer under the same id and aborts what that one left open.
        """

    def versions(self) -> Mapping[str, str]:
        """The client library's versions, for the receipt; empty when there are none."""

    def cluster_id(self) -> Optional[str]:
        """The id of the cluster the brokers' metadata named last, or ``None`` when none did."""

    def brokers(self) -> Optional[int]:
        """How many brokers the cluster's metadata named last, or ``None`` when none did.

        :meth:`describe` reads the metadata, so after it this is the cluster the topic is on.
        """

    def close(self) -> None:
        """Release the clients this broker holds; a later call opens them again."""


@dataclass(frozen=True)
class Credentials:
    """What the environment holds for the options that name variables; never printed."""

    sasl_username: Optional[str] = field(default=None, repr=False)
    sasl_password: Optional[str] = field(default=None, repr=False)
    registry_auth: Optional[str] = field(default=None, repr=False)


@dataclass(frozen=True)
class ClientSettings:
    """The connection settings of the brokers: no credential, only where and how."""

    bootstrap: str
    timeout: float = 30.0
    security_protocol: Optional[str] = None
    sasl_mechanism: Optional[str] = None
    ssl_ca_location: Optional[str] = None
    #: The longest a transaction may stay open (``transaction.timeout.ms``), in seconds.
    transaction_timeout: float = 60.0
    #: Set when a credential travels without TLS: every broker the cluster advertises must be local.
    loopback_only: bool = False


def error_class(exc: BaseException) -> Optional[str]:
    """How the client sorts the error of a transactional call: ``fatal``, ``abortable``, ``retriable``.

    librdkafka's rule: a fatal error leaves the producer unusable; an error that requires abort is
    answered by aborting the transaction; a retriable one by making the call again. The first of
    the three that holds is the class, and an error the client does not sort is ``None``.
    """
    return error_class_of(exc.args[0] if exc.args else None)


def error_class_of(error: Any) -> Optional[str]:
    """:func:`error_class` of a client's error object, as a delivery report gives it."""
    for name, label in (
        ("fatal", "fatal"),
        ("txn_requires_abort", "abortable"),
        ("retriable", "retriable"),
    ):
        test = getattr(error, name, None)
        if callable(test) and test():
            return label
    return None


def _first_line(text: str) -> str:
    lines = text.strip().splitlines()
    return (lines or [""])[0][:300]


class ConfluentBroker:
    """:class:`Broker` over confluent-kafka's ``AdminClient``, ``Consumer`` and ``Producer``.

    *credentials* is called when a client is first needed (never when the target is built) and
    *known* when an error is shown: the strings a message is scrubbed of.
    """

    def __init__(
        self,
        client: ClientSettings,
        credentials: Callable[[], Credentials],
        known: Callable[[], Sequence[Known]],
    ) -> None:
        self._client = client
        self._credentials = credentials
        self._known = known
        self._admin: Any = None
        self._errors: List[str] = []
        #: Set once the client reported a fatal error: whatever its next call raises is fatal too.
        self._fatal_seen = False
        self._cluster: Optional[str] = None
        self._brokers: Optional[int] = None

    # -- plumbing -----------------------------------------------------------------

    def _fail(self, exc: BaseException, doing: str, note: str = "") -> FluxError:
        """The error to show for *exc*: scrubbed, one line, and never chained.

        *note* is what a caller can say about where the failure leaves the stream."""
        detail = _first_line(scrub(str(exc), self._known(), sink="kafka"))
        last = self._errors[-1] if self._errors else ""
        if not detail and last:
            detail = _first_line(scrub(last, self._known(), sink="kafka"))
        return FluxError(
            FLX_3505,
            f"kafka: {doing}: {type(exc).__name__}{': ' + detail if detail else ''}"
            f"{'; ' + note if note else ''}",
        )

    def _on_error(self, error: Any) -> None:
        """Keep the last errors the client reported, and whether one was fatal.

        An exception raised here would come out of the client's next call, in place of the error
        that call had to report, so nothing here may raise."""
        try:
            if bool(error.fatal()):
                self._fatal_seen = True
        except Exception:  # noqa: BLE001
            LOGGER.debug("reading the class of a client error failed", exc_info=False)
        try:
            text = str(error)
        except Exception:  # noqa: BLE001
            text = type(error).__name__
        self._errors.append(text)
        del self._errors[:-8]

    def _conf(self) -> Dict[str, Any]:
        client = self._client
        credentials = self._credentials()
        if _SCRUBBER not in LOGGER.filters:
            LOGGER.addFilter(_SCRUBBER)
        _SCRUBBER.owners.add(self)
        conf: Dict[str, Any] = {
            "bootstrap.servers": client.bootstrap,
            "logger": LOGGER,
            "error_cb": self._on_error,
            # The client sends the brokers no metrics of its own (KIP-714).
            "enable.metrics.push": False,
            # A producer and an admin client ask the brokers to create a topic they are asked
            # about, when the brokers allow it, and the topic would take the brokers' defaults
            # (seven days of retention) before the sink creates it with its own configuration.
            "allow.auto.create.topics": False,
        }
        if client.security_protocol:
            conf["security.protocol"] = client.security_protocol
        if client.sasl_mechanism:
            conf["sasl.mechanism"] = client.sasl_mechanism
        if credentials.sasl_username is not None and credentials.sasl_password is not None:
            conf["sasl.username"] = credentials.sasl_username
            conf["sasl.password"] = credentials.sasl_password
        if client.ssl_ca_location:
            conf["ssl.ca.location"] = client.ssl_ca_location
        return conf

    def _admin_client(self) -> Any:
        if self._admin is None:
            from confluent_kafka.admin import AdminClient

            self._admin = AdminClient(self._conf())
        return self._admin

    # -- Broker -------------------------------------------------------------------

    def _check_brokers(self, metadata: Any) -> None:
        """Note the cluster's id and size; ``FLX-3504`` when a credential would go to an advertised
        broker that is not this machine."""
        cluster = getattr(metadata, "cluster_id", None)
        if isinstance(cluster, str) and cluster:
            self._cluster = cluster
        self._brokers = len(metadata.brokers)
        if not self._client.loopback_only:
            return
        for broker in metadata.brokers.values():
            if not is_loopback(str(broker.host)):
                raise FluxError(
                    FLX_3504,
                    f"the brokers the target names include {broker.host}, which is not this "
                    "machine, and SASL_PLAINTEXT would send the credential to it in the clear; "
                    "use security-protocol=SASL_SSL",
                )

    @staticmethod
    def _unsettled(error: Any) -> bool:
        """Whether a metadata error is one the brokers clear by themselves."""
        from confluent_kafka import KafkaError

        return bool(error.retriable()) or error.code() == KafkaError.LEADER_NOT_AVAILABLE

    def describe(self, topic: str) -> Optional[TopicInfo]:
        """The topic's partitions and effective configuration, or ``None`` when it is absent.

        A retriable error on the topic or a partition (a leader not yet elected) and a topic the
        configuration read does not yet know are waited out, up to the timeout.
        """
        from confluent_kafka import KafkaError, KafkaException
        from confluent_kafka.admin import ConfigResource

        timeout = self._client.timeout
        try:
            admin = self._admin_client()
            deadline = time.monotonic() + timeout
            while True:
                metadata = admin.list_topics(topic=topic, timeout=timeout)
                self._check_brokers(metadata)
                found = metadata.topics.get(topic)
                if found is None:
                    return None
                if found.error is not None:
                    if found.error.code() == KafkaError.UNKNOWN_TOPIC_OR_PART:
                        return None
                    if not self._unsettled(found.error) or time.monotonic() >= deadline:
                        raise RuntimeError(str(found.error))
                    time.sleep(_METADATA_WAIT)
                    continue
                broken = [p.error for p in found.partitions.values() if p.error is not None]
                if broken:
                    if not self._unsettled(broken[0]) or time.monotonic() >= deadline:
                        raise RuntimeError(str(broken[0]))
                    time.sleep(_METADATA_WAIT)
                    continue
                resource = ConfigResource(ConfigResource.Type.TOPIC, topic)
                try:
                    entries = admin.describe_configs([resource])[resource].result(timeout)
                except KafkaException as exc:
                    error = exc.args[0] if exc.args else None
                    waiting = error is not None and (
                        error.code() == KafkaError.UNKNOWN_TOPIC_OR_PART or self._unsettled(error)
                    )
                    if not waiting or time.monotonic() >= deadline:
                        raise
                    time.sleep(_METADATA_WAIT)
                    continue
                configs = {
                    name: str(entries[name].value)
                    for name in TOPIC_CONFIGS
                    if name in entries and entries[name].value is not None
                }
                replicas = [len(p.replicas) for p in found.partitions.values()]
                return TopicInfo(
                    partitions=len(found.partitions),
                    configs=configs,
                    replication_factor=min(replicas) if replicas else None,
                )
        except FluxError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._fail(exc, "could not describe the topic") from None

    def create(
        self,
        topic: str,
        *,
        partitions: Optional[int],
        replication_factor: Optional[int],
        configs: Mapping[str, str],
    ) -> TopicInfo:
        """Create *topic* with the brokers' defaults for what is ``None``, then describe it."""
        from confluent_kafka import KafkaError, KafkaException
        from confluent_kafka.admin import NewTopic

        timeout = self._client.timeout
        try:
            admin = self._admin_client()
            wanted = NewTopic(
                topic,
                num_partitions=partitions if partitions is not None else -1,
                replication_factor=replication_factor if replication_factor is not None else -1,
                config=dict(configs),
            )
            future = admin.create_topics(
                [wanted], operation_timeout=timeout, request_timeout=timeout
            )[topic]
            try:
                future.result(timeout)
            except KafkaException as exc:
                if exc.args[0].code() != KafkaError.TOPIC_ALREADY_EXISTS:
                    raise
            deadline = time.monotonic() + timeout
            while True:
                info = self.describe(topic)
                if info is not None:
                    return info
                if time.monotonic() >= deadline:
                    raise RuntimeError("the topic was created and is not yet visible")
                time.sleep(_METADATA_WAIT)
        except FluxError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._fail(exc, "could not create the topic") from None

    def progress(self, group: str, topic: str) -> Optional[str]:
        """The metadata *group* committed on partition 0 of *topic*, read committed."""
        from confluent_kafka import Consumer, TopicPartition

        consumer = None
        try:
            consumer = Consumer(
                {
                    **self._conf(),
                    "group.id": group,
                    "enable.auto.commit": False,
                    "isolation.level": "read_committed",
                }
            )
            if self._client.loopback_only:
                self._check_brokers(consumer.list_topics(topic=topic, timeout=self._client.timeout))
            found = consumer.committed([TopicPartition(topic, 0)], timeout=self._client.timeout)
            if not found:
                return None
            if found[0].error is not None:
                raise RuntimeError(str(found[0].error))
            if found[0].offset < 0:
                return None
            metadata = found[0].metadata
            return metadata if metadata else None
        except FluxError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._fail(exc, "could not read the stream's progress") from None
        finally:
            if consumer is not None:
                try:
                    consumer.close()
                except Exception:  # noqa: BLE001
                    LOGGER.debug("closing the progress consumer failed", exc_info=False)

    def transactional_producer(
        self, transactional_id: str, group: str, *, compression: str = "none", paced: bool = False
    ) -> TxnProducer:
        """An initialised transactional producer; fences the previous one of the same id."""
        from confluent_kafka import Consumer, Producer

        timeout = self._client.timeout
        producer: Any = None
        consumer: Any = None
        try:
            producer = Producer(
                {
                    **self._conf(),
                    "enable.idempotence": True,
                    "transactional.id": transactional_id,
                    "partitioner": PARTITIONER,
                    "transaction.timeout.ms": int(self._client.transaction_timeout * 1000),
                    "compression.type": compression,
                    # Only a failed delivery is reported. An acknowledged record needs no word
                    # back, since a commit flushes until every record is acknowledged or failed,
                    # and a report costs a Python call and a message object per record.
                    "delivery.report.only.error": True,
                    **(PACED_PRODUCER if paced else UNPACED_PRODUCER),
                }
            )
            if self._client.loopback_only:
                self._check_brokers(producer.list_topics(timeout=timeout))
            producer.init_transactions(timeout)
            consumer = Consumer({**self._conf(), "group.id": group, "enable.auto.commit": False})
            return _ConfluentTxn(producer, consumer, self)
        except FluxError:
            raise
        except Exception as exc:  # noqa: BLE001
            if consumer is not None:
                try:
                    consumer.close()
                except Exception:  # noqa: BLE001
                    LOGGER.debug("closing the group consumer failed", exc_info=False)
            if self._invalid_transaction_timeout(exc):
                raise FluxError(
                    FLX_3505,
                    "kafka: could not open a transactional producer: the brokers refuse "
                    f"transaction-timeout={self._client.transaction_timeout:g} s "
                    "(INVALID_TRANSACTION_TIMEOUT); lower transaction-timeout to at most the "
                    "brokers' transaction.max.timeout.ms, or raise that setting on the brokers",
                ) from None
            raise self._fail(exc, "could not open a transactional producer") from None

    @staticmethod
    def _invalid_transaction_timeout(exc: BaseException) -> bool:
        from confluent_kafka import KafkaError

        error = exc.args[0] if exc.args else None
        code = getattr(error, "code", None)
        return callable(code) and code() == KafkaError.INVALID_TRANSACTION_TIMEOUT

    def versions(self) -> Mapping[str, str]:
        """``confluent-kafka`` and ``librdkafka`` versions."""
        import confluent_kafka

        return {
            "confluentKafka": str(confluent_kafka.version()[0]),
            "librdkafka": str(confluent_kafka.libversion()[0]),
        }

    def cluster_id(self) -> Optional[str]:
        """The cluster id the last metadata read named, or ``None``."""
        return self._cluster

    def brokers(self) -> Optional[int]:
        """How many brokers the last metadata read named, or ``None``."""
        return self._brokers

    def close(self) -> None:
        """Drop the admin client and the log scrubbing; the next call opens them again."""
        self._admin = None
        _SCRUBBER.owners.discard(self)


class _ConfluentTxn:
    """:class:`TxnProducer` over one ``Producer`` and the group consumer that names its offsets.

    A call that fails is acted on by the class the client gives its error (:func:`error_class`): a
    retriable error is answered by calling again (:data:`TXN_ATTEMPTS` calls in all); an error that
    requires abort by aborting the transaction at once, which leaves none of its records visible
    and the stream resumable from its last commit; a fatal one, or any other error of the
    transactional calls (librdkafka's advice), by dropping the producer, which is never called
    again (not even to abort), since only a new delivery's producer can settle the transaction.
    """

    def __init__(self, producer: Any, consumer: Any, owner: ConfluentBroker) -> None:
        self._producer = producer
        self._consumer = consumer
        self._owner = owner
        self._timeout = owner._client.timeout
        self._failures: List[Tuple[str, Optional[str]]] = []
        self._queued = 0
        #: ``open``: a transaction is begun; ``idle``: it was committed; ``aborted``: it was aborted;
        #: ``fatal``: the producer is gone.
        self._state = "open"
        # Bound once: :meth:`produce` runs for every record, and binding is a cost of its own.
        self._send: Any = producer.produce
        self._on_delivery: Any = self._delivered

    def _delivered(self, error: Any, _message: Any) -> None:
        if error is not None:
            self._failures.append((str(error), error_class_of(error)))

    def _raise_failures(self) -> None:
        if self._failures:
            text, kind = self._failures[0]
            raise self._classed(RuntimeError(text), "a record was not acknowledged", kind) from None

    def _classed(
        self, exc: BaseException, doing: str, kind: Optional[str], tries: int = 0
    ) -> FluxError:
        """The error to show for *exc*, after doing what its class asks of the producer.

        *tries* is how many times the call was made, when it was made again for a retriable error.
        """
        if kind == "unclassed":
            self._state = "fatal"
            return self._owner._fail(
                exc,
                doing,
                "the client gave the error no class, which librdkafka asks to be treated as "
                "fatal, so this producer cannot be used again; a new delivery reads the stream's "
                "committed progress and sends only what is missing",
            )
        if kind == "fatal":
            self._state = "fatal"
            return self._owner._fail(
                exc,
                doing,
                "the error is fatal, so this producer cannot be used again; the brokers settle "
                "whether the transaction committed, and a new delivery reads the stream's "
                "committed progress and sends only what is missing",
            )
        if kind == "abortable":
            self._abort_now()
            return self._owner._fail(
                exc,
                doing,
                "the transaction was aborted, so none of its records is visible, and a new "
                "delivery resumes after the last commit",
            )
        if kind == "retriable":
            return self._owner._fail(
                exc,
                doing,
                (
                    f"the error is retriable but did not clear in {tries} tries"
                    if tries > 1
                    else "the error is retriable, and the call was not made again"
                ),
            )
        return self._owner._fail(exc, doing)

    def _abort_now(self, *, raising: bool = False) -> None:
        """Abort the open transaction, trying again while the error is retriable.

        Nothing is raised unless *raising*: a transaction that could not be aborted is the next
        delivery's producer's to abort, and the error that led here is the one shown."""
        if self._state != "open":
            return
        # One timeout in all, so a stream that ends against unreachable brokers is not held for
        # a timeout per try.
        give_up = time.monotonic() + self._timeout
        for tries in range(1, TXN_ATTEMPTS + 1):
            try:
                self._producer.abort_transaction(self._timeout)
                self._state = "aborted"
                return
            except Exception as exc:  # noqa: BLE001
                kind = error_class(exc)
                if kind == "retriable" and tries < TXN_ATTEMPTS and time.monotonic() < give_up:
                    continue
                if kind == "fatal":
                    self._state = "fatal"
                if raising:
                    raise self._owner._fail(exc, "could not abort the transaction") from None
                LOGGER.debug("aborting the transaction failed (%s)", kind, exc_info=False)
                return

    def _call(self, doing: str, call: Callable[..., Any], *args: Any) -> Any:
        """``call(*args)``, again while its error is retriable; any other error is shown by class."""
        tries = 0
        while True:
            tries += 1
            try:
                return call(*args)
            except FluxError:
                raise
            except Exception as exc:  # noqa: BLE001
                kind = error_class(exc)
                if kind is None and hasattr(exc.args[0] if exc.args else None, "fatal"):
                    # librdkafka: an error of the transactional API that is none of the three
                    # classes is to be treated as fatal.
                    kind = "unclassed"
                elif kind is None and self._owner._fatal_seen:
                    # The binding raised something of its own (not a client error) after the
                    # client reported a fatal error: the producer is gone.
                    kind = "fatal"
                if kind == "retriable" and tries < TXN_ATTEMPTS:
                    continue
                raise self._classed(exc, doing, kind, tries) from None

    def _require_usable(self) -> None:
        if self._state == "fatal":
            raise FluxError(
                FLX_3505,
                "kafka: the producer failed with a fatal error and cannot be used again",
            )

    def begin(self) -> None:
        self._require_usable()
        self._call("could not begin a transaction", self._producer.begin_transaction)
        self._state = "open"

    def produce(
        self,
        topic: str,
        key: bytes,
        value: Optional[bytes],
        timestamp_ms: int,
        headers: Sequence[Tuple[str, bytes]],
    ) -> None:
        self._require_usable()
        if self._failures:
            self._raise_failures()
        try:
            self._send(
                topic,
                key=key,
                value=value,
                timestamp=timestamp_ms,
                headers=list(headers),
                on_delivery=self._on_delivery,
            )
        except BufferError:
            self._send_when_room(topic, key, value, timestamp_ms, headers)
        except Exception as exc:  # noqa: BLE001
            raise self._classed(exc, "could not queue a record", error_class(exc)) from None
        self._queued += 1
        if self._queued % POLL_EVERY == 0:
            self._producer.poll(0)

    def _send_when_room(
        self,
        topic: str,
        key: bytes,
        value: Optional[bytes],
        timestamp_ms: int,
        headers: Sequence[Tuple[str, bytes]],
    ) -> None:
        """Queue a record that found the local queue full, once deliveries have made room.

        A whole timeout with the queue still full is a failure.
        """
        deadline = 0.0
        while True:
            self._producer.poll(FULL_QUEUE_WAIT)
            now = time.monotonic()
            if deadline == 0.0:
                deadline = now + self._timeout
            elif now >= deadline:
                raise self._owner._fail(
                    BufferError("the local queue stayed full"), "could not queue a record"
                ) from None
            try:
                self._send(
                    topic,
                    key=key,
                    value=value,
                    timestamp=timestamp_ms,
                    headers=list(headers),
                    on_delivery=self._on_delivery,
                )
                return
            except BufferError:
                continue
            except Exception as exc:  # noqa: BLE001
                raise self._classed(exc, "could not queue a record", error_class(exc)) from None

    def _flush(self) -> None:
        """Flush until nothing is unacknowledged; a whole timeout with no progress is a failure."""
        left = self._producer.flush(self._timeout)
        while left > 0:
            before, left = left, self._producer.flush(self._timeout)
            if left >= before:
                raise TimeoutError("records were still unacknowledged at the timeout")

    def commit(self, *, topic: str, records: int, metadata: str) -> None:
        from confluent_kafka import TopicPartition

        self._require_usable()
        try:
            self._flush()
        except Exception as exc:  # noqa: BLE001
            raise self._classed(exc, "could not commit the transaction", error_class(exc)) from None
        self._raise_failures()
        try:
            group = self._consumer.consumer_group_metadata()
        except Exception as exc:  # noqa: BLE001
            raise self._owner._fail(exc, "could not commit the transaction") from None
        self._call(
            "could not commit the transaction",
            self._producer.send_offsets_to_transaction,
            [TopicPartition(topic, 0, records, metadata)],
            group,
            self._timeout,
        )
        self._call(
            "could not commit the transaction", self._producer.commit_transaction, self._timeout
        )
        self._state = "idle"

    def abort(self) -> None:
        """Abort the open transaction; nothing when it was aborted already or the producer is gone."""
        self._abort_now(raising=True)

    def close(self) -> None:
        try:
            self._consumer.close()
        except Exception:  # noqa: BLE001
            LOGGER.debug("closing the group consumer failed", exc_info=False)
        # The bound callables hold the producer and this object too: let both go.
        self._producer = self._send = self._on_delivery = None
