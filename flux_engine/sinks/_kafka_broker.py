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
import json
import logging
import math
import re
import socket
import time
import weakref
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple

from flux_engine.core.canonical import sha256_hex
from flux_engine.core.errors import FluxError
from flux_engine.sinks._kafka_auth import ClientCertificate, OAuth, auth_conf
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
    "pin_loopback",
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
#: The partition argument that leaves the choice to the producer's partitioner.
_ANY_PARTITION = -1
# A record is queued with positional arguments, which the client parses faster than keywords: its
# ``produce`` takes (topic, value, key, partition, callback, on_delivery, timestamp, headers). The
# delivery callback goes in the fifth place: the sixth is its alias, which the client reads only
# when the fifth is missing, and a ``None`` there counts as given. A test queues a record in every
# place on librdkafka's mock cluster, so a client that moves one fails there.
FULL_QUEUE_WAIT = 0.05
#: How many times in all a transaction call is made while the client calls its error retriable.
TXN_ATTEMPTS = 3

#: How long the adapter waits between two reads of metadata that is not yet settled.
_METADATA_WAIT = 0.2

#: How often a producer reports its statistics (``statistics.interval.ms``, in milliseconds).
STATISTICS_INTERVAL_MS = 10_000
#: The longest a client name is (the brokers' logs and quotas carry it), and what it may hold.
CLIENT_NAME_LIMIT = 200
_CLIENT_NAME_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")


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


def pin_loopback(target: str) -> str:
    """*target* (``HOST:PORT[,HOST:PORT...]``) with each host written as the loopback addresses it
    resolves to now; ``FLX-3504`` when a host does not resolve, or resolves to any other address.

    A target that carries a password is judged by what its names resolve to, and the client resolves
    them again when it connects. A name that answers "this machine" to the first question and another
    address to the second (a resolver that changes its answer, a changed hosts file) would take the
    login to that address. The client is given the addresses that were judged, so there is no second
    answer. This settles where each client begins; the brokers the cluster then names are judged from
    its metadata when the client opens (:meth:`ConfluentBroker._check_brokers`), which is after the
    client has begun to reach them, and not again if the metadata changes later.
    """
    pinned: List[str] = []
    for item in target.split(","):
        name, _, port = item.rpartition(":")
        name = name.strip("[]")
        try:
            addresses = [name] if _is_literal(name) else _resolve(name)
            local = bool(addresses) and all(_is_loopback_address(a) for a in addresses)
        except (OSError, UnicodeError, ValueError):
            local = False
        if not local:
            raise FluxError(
                FLX_3504,
                "a host of the target did not resolve, or resolved to an address that is not this "
                "machine, when the client was built, and a password over SASL_PLAINTEXT goes only "
                "to this machine; use security-protocol=SASL_SSL",
            )
        for address in dict.fromkeys(a.partition("%")[0] for a in addresses):
            pinned.append(f"[{address}]:{port}" if ":" in address else f"{address}:{port}")
    return ",".join(pinned)


def _is_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.partition("%")[0])
    except ValueError:
        return False
    return True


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
            if "OIDC" in text:
                # The login's failures come out of the library as log lines, not as errors.
                for owner in list(self.owners):
                    owner._note(text)
        except Exception:  # noqa: BLE001
            text = "(a log line withheld: it could not be scrubbed)"
        record.msg, record.args = text, None
        return True


_SCRUBBER = _ScrubLog()
#: How librdkafka begins the log line of a transaction that failed, and the thread it names after.
_TXN_FAILED = "TXNERR"
_THREAD = re.compile(r"^\[thrd:[^\]]*\]:\s*")


class _TxnLog(logging.LoggerAdapter):
    """The logger of one producer, which keeps why its open transaction failed.

    An error that requires abort is reported by the call that meets it, but adding a partition is
    no call of ours: the client does it while records are queued, writes the failure to its log
    and gives it to no callback. Each line goes on to :data:`LOGGER` as before.
    """

    def __init__(self) -> None:
        super().__init__(LOGGER, {})
        #: The client's words, not scrubbed yet; ``None`` while it has not said that it failed.
        self.failure: Optional[str] = None

    def log(self, level: int, msg: object, *args: object, **kwargs: Any) -> None:
        # The client calls this, so an exception here would come out of one of its own calls.
        try:
            if len(args) == 3 and args[0] == _TXN_FAILED:
                self.failure = _THREAD.sub("", str(args[2]))
        except Exception:  # noqa: BLE001
            LOGGER.debug("reading a client log line failed", exc_info=False)
        super().log(level, msg, *args, **kwargs)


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

    def produce_many(
        self,
        topic: str,
        keys: Sequence[bytes],
        values: Sequence[Optional[bytes]],
        timestamps: Sequence[int],
        headers: Sequence[Sequence[Tuple[str, bytes]]],
    ) -> None:
        """Queue a chunk of records, in order, as :meth:`produce` queues each of them.

        The same stops hold: a failed delivery, a record the client refuses, or a queue that stays
        full ends the chunk at that record, and the records before it stay queued.
        """

    def commit(self, *, topic: str, records: int, metadata: str) -> None:
        """Flush, add the stream's progress to the transaction and commit it.

        Raises when any record was not acknowledged.
        """

    def commit_records(self) -> None:
        """Flush and commit the transaction as it is, with no offsets added.

        A clone's tick is one transaction over its topics and a progress record on the clone's
        own topic, so there is no consumer group's offset to commit with it. Raises when any
        record was not acknowledged.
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

    def read_last(self, topic: str, key: bytes) -> Optional[bytes]:
        """The value of the last committed record of *topic* with *key*, or ``None`` when there is none.

        A tombstone (a record with no value) is ``b""``, so a deleted key is not read as a key that
        was never written.

        Read as a ``read_committed`` consumer reads, from the start of partition 0 to its end; a
        topic that is not there holds nothing. It is for a small compacted topic of one writer (a
        clone's progress), and a caller opens the producer that writes it first, which fences an
        earlier one, so nothing it left open can commit after this read.
        """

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
    #: The OAuth client's id and secret (``OAUTHBEARER``), and the passphrases of the private keys.
    oauth_client_id: Optional[str] = field(default=None, repr=False)
    oauth_client_secret: Optional[str] = field(default=None, repr=False)
    mtls_key_password: Optional[str] = field(default=None, repr=False)
    registry_token: Optional[str] = field(default=None, repr=False)
    registry_key_password: Optional[str] = field(default=None, repr=False)


@dataclass(frozen=True)
class ClientSettings:
    """The connection settings of the brokers: no credential, only where and how."""

    bootstrap: str
    timeout: float = 30.0
    security_protocol: Optional[str] = None
    sasl_mechanism: Optional[str] = None
    ssl_ca_location: Optional[str] = None
    #: Where the OAuth login goes (``sasl-mechanism=OAUTHBEARER``) and the client certificate of
    #: mutual TLS, as the options name them; the secrets are in :class:`Credentials`.
    oauth: Optional[OAuth] = None
    mtls: Optional[ClientCertificate] = None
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


def _purged(text: str) -> bool:
    """Whether a record's failure says only that the client dropped it with its transaction."""
    return "_PURGE_QUEUE" in text or "_PURGE_INFLIGHT" in text


def _first_line(text: str) -> str:
    lines = text.strip().splitlines()
    return (lines or [""])[0][:300]


def _count(value: Any) -> float:
    """*value* when it is a finite number a statistics report gave, else 0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return value if math.isfinite(value) else 0


def _p99(window: Any) -> float:
    """The 99th percentile of one of a report's window statistics, or 0 when it has none."""
    return _count(window.get("p99") if isinstance(window, dict) else None)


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
        #: What an error and a log line are scrubbed of: *known*, and the addresses a login that
        #: must stay on this machine was pinned to (:meth:`_conf`).
        self._pinned: Tuple[str, ...] = ()
        self._known: Callable[[], Sequence[Known]] = lambda: [*known(), *self._pinned]
        self._admin: Any = None
        self._errors: List[str] = []
        #: Set once the client reported a fatal error: whatever its next call raises is fatal too.
        self._fatal_seen = False
        self._cluster: Optional[str] = None
        self._brokers: Optional[int] = None
        #: What the clients call themselves to the brokers (``client.id``); the library's own
        #: name until :meth:`identify` is called.
        self._client_id: Optional[str] = None
        #: The numbers of the producer's last statistics report; see :meth:`_on_stats`.
        self._stats: Dict[str, float] = {}

    # -- plumbing -----------------------------------------------------------------

    def _fail(self, exc: BaseException, doing: str, note: str = "") -> FluxError:
        """The error to show for *exc*: scrubbed, one line, and never chained.

        *note* is what a caller can say about where the failure leaves the stream."""
        detail = _first_line(scrub(str(exc), self._known(), sink="kafka"))
        last = self._errors[-1] if self._errors else ""
        if not detail and last:
            detail = _first_line(scrub(last, self._known(), sink="kafka"))
        trouble = self._trouble()
        login = next((line for line in reversed(self._errors) if "OIDC" in line), "")
        said = _first_line(scrub(login, self._known(), sink="kafka")) if login else ""
        return FluxError(
            FLX_3505,
            f"kafka: {doing}: {type(exc).__name__}{': ' + detail if detail else ''}"
            f"{'; ' + note if note else ''}{'; the login said: ' + said if said else ''}"
            f"{'; ' + trouble if trouble else ''}",
        )

    def _trouble(self) -> str:
        """What the producer's last report counted going wrong, or ``""`` when it counted none."""
        stats = self._stats
        retries, errors, timeouts = (
            int(stats.get(name, 0)) for name in ("retries", "errors", "timeouts")
        )
        if not (retries or errors or timeouts):
            return ""
        return (
            f"the client had counted {retries} {'retry' if retries == 1 else 'retries'}, "
            f"{errors} transmission {'error' if errors == 1 else 'errors'} and "
            f"{timeouts} {'timeout' if timeouts == 1 else 'timeouts'}, "
            f"p99 round trip {stats.get('roundTripP99Ms', 0):g} ms"
        )

    def identify(self, name: str) -> None:
        """Name the clients made from now on, for the run and slice they work for.

        The brokers show the name in their logs, request metrics and quotas, so one delivery can
        be told from another. A name that differs from the last one drops the admin client, which
        carried it, and the next call makes a new one.
        """
        clean = _CLIENT_NAME_UNSAFE.sub("_", name)
        if clean != name or len(clean) > CLIENT_NAME_LIMIT:
            # Two names that clean to one text, or a name cut short of the slice that tells its
            # stream apart, would be one client to the brokers: keep a hash of the whole name.
            tag = sha256_hex(name.encode("utf-8", "replace"))[:8]
            clean = f"{clean[: CLIENT_NAME_LIMIT - 9]}-{tag}"
        if clean != self._client_id:
            self._client_id = clean
            self._admin = None

    def _stats_conf(self) -> Dict[str, Any]:
        """The settings that make a producer report its statistics to :meth:`_on_stats`.

        An unpaced producer is polled every :data:`POLL_EVERY` records, which hands the client's
        reports over. A paced one can sleep between two records for as long as the pace says
        without polling, and the reports would pile up in the client, so it is not asked for them.
        """
        return {"statistics.interval.ms": STATISTICS_INTERVAL_MS, "stats_cb": self._on_stats}

    def statistics(self) -> Mapping[str, float]:
        """The numbers of the producer's last statistics report; empty before it made one."""
        return dict(self._stats)

    def _on_stats(self, text: Any) -> None:
        """Keep the numbers of one statistics report (a JSON object the client hands over).

        Only counts and times are kept, so nothing the report names (a broker's address, a topic,
        a client's name) is carried on. An exception raised here would come out of the client's
        next call, so nothing here may raise, and a report that cannot be read is ignored.
        """
        try:
            report = json.loads(text)
            if not isinstance(report, dict):
                return
            named = report.get("brokers")
            brokers = (
                [b for b in named.values() if isinstance(b, dict)]
                if isinstance(named, dict)
                else []
            )
            self._stats = {
                "queuedRecords": _count(report.get("msg_cnt")),
                "queuedBytes": _count(report.get("msg_size")),
                "requests": _count(report.get("tx")),
                "requestBytes": _count(report.get("tx_bytes")),
                "records": _count(report.get("txmsgs")),
                "recordBytes": _count(report.get("txmsg_bytes")),
                "retries": sum(_count(b.get("txretries")) for b in brokers),
                "errors": sum(_count(b.get("txerrs")) for b in brokers),
                "timeouts": sum(_count(b.get("req_timeouts")) for b in brokers),
                # The library reports a round trip in microseconds and a throttle in milliseconds.
                "roundTripP99Ms": round(
                    max((_p99(b.get("rtt")) for b in brokers), default=0) / 1000, 1
                ),
                "throttleP99Ms": round(
                    max((_p99(b.get("throttle")) for b in brokers), default=0), 1
                ),
            }
            LOGGER.debug("kafka client statistics: %s", self._stats)
        except Exception:  # noqa: BLE001
            LOGGER.debug("reading a client statistics report failed", exc_info=False)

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
        self._note(text)

    def _note(self, text: str) -> None:
        """Keep *text* among the last things the client said went wrong."""
        self._errors.append(text)
        del self._errors[:-8]

    def _conf(self) -> Dict[str, Any]:
        client = self._client
        credentials = self._credentials()
        if _SCRUBBER not in LOGGER.filters:
            LOGGER.addFilter(_SCRUBBER)
        _SCRUBBER.owners.add(self)
        bootstrap = client.bootstrap
        if client.loopback_only:
            # A login that must stay on this machine is given the addresses judged to be it.
            bootstrap = pin_loopback(bootstrap)
            self._pinned = tuple(bootstrap.split(","))
        conf: Dict[str, Any] = {
            "bootstrap.servers": bootstrap,
            "logger": LOGGER,
            "error_cb": self._on_error,
            # The client sends the brokers no metrics of its own (KIP-714).
            "enable.metrics.push": False,
            # A producer and an admin client ask the brokers to create a topic they are asked
            # about, when the brokers allow it, and the topic would take the brokers' defaults
            # (seven days of retention) before the sink creates it with its own configuration.
            "allow.auto.create.topics": False,
        }
        if self._client_id:
            conf["client.id"] = self._client_id
        conf.update(auth_conf(client, credentials))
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
                    "machine, and SASL_PLAINTEXT does not encrypt the login (the client library "
                    "starts one with each broker the cluster names, so it may have begun with "
                    "this one); use security-protocol=SASL_SSL",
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

    @staticmethod
    def _coordinator_unsettled(error: Any) -> bool:
        """Whether *error* says the group coordinator is not there yet.

        A cluster that has just started builds its offsets topic when the first group asks, so
        until a coordinator is elected an offset read answers one of these three, and the brokers
        clear each by themselves. The client raises them from a plain code, with no retriable flag,
        so the codes are matched, as the Kafka protocol marks all three retriable.
        """
        from confluent_kafka import KafkaError

        code = getattr(error, "code", None)
        return callable(code) and code() in (
            KafkaError.COORDINATOR_LOAD_IN_PROGRESS,
            KafkaError.COORDINATOR_NOT_AVAILABLE,
            KafkaError.NOT_COORDINATOR,
        )

    def _committed(self, consumer: Any, topic: str) -> Any:
        """What *consumer* reads as committed on partition 0 of *topic*.

        An error that says the coordinator is not there yet is waited out, up to the timeout. When
        the time is up that error, or the partition that carries it, is what comes back: no call is
        made past the deadline, since it could only answer that it timed out.
        """
        from confluent_kafka import KafkaException, TopicPartition

        deadline = time.monotonic() + self._client.timeout
        outcome: Any = None
        while True:
            left = deadline - time.monotonic()
            if outcome is not None and left <= 0:
                if isinstance(outcome, BaseException):
                    raise outcome
                return outcome
            try:
                found = consumer.committed([TopicPartition(topic, 0)], timeout=max(left, 0.001))
            except KafkaException as exc:
                if not self._coordinator_unsettled(exc.args[0] if exc.args else None):
                    raise
                outcome = exc
            else:
                if not found or not self._coordinator_unsettled(found[0].error):
                    return found
                outcome = found
            time.sleep(max(min(_METADATA_WAIT, deadline - time.monotonic()), 0.0))

    def progress(self, group: str, topic: str) -> Optional[str]:
        """The metadata *group* committed on partition 0 of *topic*, read committed."""
        from confluent_kafka import Consumer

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
            found = self._committed(consumer, topic)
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

    def read_last(self, topic: str, key: bytes) -> Optional[bytes]:
        """The value of the last committed record of *topic* with *key*, read to the end of partition 0."""
        from confluent_kafka import Consumer, KafkaError, TopicPartition

        consumer = None
        try:
            consumer = Consumer(
                {
                    **self._conf(),
                    "group.id": f"flux-read.{sha256_hex(topic.encode('utf-8'))[:16]}",
                    "enable.auto.commit": False,
                    "enable.partition.eof": True,
                    "auto.offset.reset": "earliest",
                    "isolation.level": "read_committed",
                }
            )
            if self._client.loopback_only:
                self._check_brokers(consumer.list_topics(topic=topic, timeout=self._client.timeout))
            consumer.assign([TopicPartition(topic, 0, 0)])
            deadline = time.monotonic() + self._client.timeout
            found: Optional[bytes] = None
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError("the end of the topic was not reached in time")
                message = consumer.poll(min(left, 1.0))
                if message is None:
                    continue
                error = message.error()
                if error is not None:
                    code = error.code()
                    if code == KafkaError._PARTITION_EOF:
                        return found
                    if code == KafkaError.UNKNOWN_TOPIC_OR_PART:
                        return None
                    raise RuntimeError(str(error))
                if message.key() == key:
                    # A tombstone is a record: it says the key was deleted, which is not "never written".
                    value = message.value()
                    found = b"" if value is None else value
        except FluxError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._fail(exc, "could not read the clone's progress") from None
        finally:
            if consumer is not None:
                try:
                    consumer.close()
                except Exception:  # noqa: BLE001
                    LOGGER.debug("closing the progress reader failed", exc_info=False)

    def transactional_producer(
        self, transactional_id: str, group: str, *, compression: str = "none", paced: bool = False
    ) -> TxnProducer:
        """An initialised transactional producer; fences the previous one of the same id."""
        from confluent_kafka import Consumer, Producer

        timeout = self._client.timeout
        producer: Any = None
        consumer: Any = None
        log = _TxnLog()
        # The counts of an earlier producer are not this one's.
        self._stats = {}
        try:
            producer = Producer(
                {
                    **self._conf(),
                    "logger": log,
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
                    **({} if paced else self._stats_conf()),
                }
            )
            if self._client.loopback_only:
                self._check_brokers(producer.list_topics(timeout=timeout))
            producer.init_transactions(timeout)
            consumer = Consumer({**self._conf(), "group.id": group, "enable.auto.commit": False})
            return _ConfluentTxn(producer, consumer, self, log)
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


def _queue_chunk(
    txn: "_ConfluentTxn",
    topic: str,
    keys: Sequence[bytes],
    values: Sequence[Optional[bytes]],
    timestamps: Sequence[int],
    headers: Sequence[Sequence[Tuple[str, bytes]]],
) -> None:
    """Queue the records of a chunk, in order, with the client's positional call.

    A failed delivery is looked for before every record. Deliveries are reported, and so failures
    can appear, only when the client is polled, which happens after every :data:`POLL_EVERY`-th
    record counted by the producer: the chunk is cut at those records, so a failure is seen before
    the next record, as it is when a record is queued on its own.
    """
    send, on_delivery, failures = txn._send, txn._on_delivery, txn._failures
    total = len(keys)
    at = 0
    while at < total:
        stop = min(total, at + POLL_EVERY - txn._queued % POLL_EVERY)
        queued = 0
        try:
            for key, value, stamp, header in zip(
                keys[at:stop], values[at:stop], timestamps[at:stop], headers[at:stop], strict=True
            ):
                if failures:
                    txn._raise_failures()
                try:
                    send(topic, value, key, _ANY_PARTITION, on_delivery, None, stamp, list(header))
                except BufferError:
                    txn._send_when_room(topic, key, value, stamp, header)
                except Exception as exc:  # noqa: BLE001
                    raise txn._refused(exc) from None
                queued += 1
        finally:
            txn._queued += queued
        if txn._queued % POLL_EVERY == 0:
            txn._poll(0)
        at = stop


class _ConfluentTxn:
    """:class:`TxnProducer` over one ``Producer`` and the group consumer that names its offsets.

    A call that fails is acted on by the class the client gives its error (:func:`error_class`): a
    retriable error is answered by calling again (:data:`TXN_ATTEMPTS` calls in all); an error that
    requires abort by aborting the transaction at once, which leaves none of its records visible
    and the stream resumable from its last commit; a fatal one, or any other error of the
    transactional calls (librdkafka's advice), by dropping the producer, which is never called
    again (not even to abort), since only a new delivery's producer can settle the transaction.

    A transaction can also fail between two calls, while records are queued. The client then refuses
    the next record for its state, or reports the records it held as dropped, with no class and
    without the cause (:meth:`_failed_meanwhile`).
    """

    def __init__(
        self,
        producer: Any,
        consumer: Any,
        owner: ConfluentBroker,
        log: Optional[_TxnLog] = None,
    ) -> None:
        self._producer = producer
        self._log = log if log is not None else _TxnLog()
        self._consumer = consumer
        self._owner = owner
        self._timeout = owner._client.timeout
        self._failures: List[Tuple[str, Optional[str]]] = []
        self._queued = 0
        #: When to stop trying to abort the open transaction, set by the first try.
        self._give_up: Optional[float] = None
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
            if kind is None and self._state == "open" and (self._log.failure or _purged(text)):
                # The client drops the records it still holds once the transaction has failed; a
                # record that failed for a reason of its own is what made it fail.
                doing = (
                    "a record was not acknowledged, because its transaction had already failed"
                    if _purged(text)
                    else "a record was not acknowledged, and its transaction failed"
                )
                raise self._failed_meanwhile(RuntimeError(text), doing) from None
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
            return self._owner._fail(exc, doing, self._given_up())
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

    def _given_up(self) -> str:
        """Abort the open transaction, and what that leaves, for the message."""
        self._abort_now()
        how = (
            "the transaction was aborted"
            if self._state == "aborted"
            else "the transaction failed and could not be aborted, which the next delivery does"
        )
        return (
            f"{how}, so none of its records is visible, and a new delivery resumes after the last "
            "commit"
        )

    def _refused(self, exc: BaseException) -> FluxError:
        """The error to show for a record the client did not take.

        ``_STATE`` without a class, while our transaction is open, means that it has failed since
        the last call. A fatal error comes from here without its class and its reason, too, and is
        known by its code.
        """
        from confluent_kafka import KafkaError

        kind = error_class(exc)
        read = getattr(exc.args[0] if exc.args else None, "code", None)
        code = read() if kind is None and callable(read) else None
        if self._state != "open" or code not in (KafkaError._STATE, KafkaError._FATAL):
            return self._classed(exc, "could not queue a record", kind)
        try:
            self._producer.poll(0)  # what the client has to say waits for a poll
        except Exception as raised:  # noqa: BLE001
            return self._poll_failed(raised)
        if code == KafkaError._STATE:
            return self._failed_meanwhile(
                exc, "could not queue a record, because its transaction had already failed"
            )
        said = self._log.failure
        return self._classed(
            RuntimeError(said) if said else exc, "could not queue a record", "fatal"
        )

    def _failed_meanwhile(self, exc: BaseException, doing: str) -> FluxError:
        """Give the open transaction up, which failed between two calls, and say why it failed.

        The reason is what the client said about it, in its log or about a record it could not
        deliver. The client is never asked by a commit or by sending offsets: were the transaction
        healthy after all, that would commit half a stream.
        """
        undelivered = next((text for text, _ in self._failures if not _purged(text)), None)
        left = self._given_up()  # its log line may come out only here
        cause = self._log.failure or undelivered
        return self._owner._fail(RuntimeError(cause) if cause else exc, doing, left)

    def _flush_failed(self, exc: BaseException) -> FluxError:
        kind = error_class(exc)
        if kind is None and self._state == "open" and self._log.failure:
            # The records on their way to a silent broker held the flush up, not the failure.
            return self._failed_meanwhile(
                exc, "could not commit the transaction, which had already failed"
            )
        return self._classed(exc, "could not commit the transaction", kind)

    def _poll(self, seconds: float) -> None:
        try:
            self._producer.poll(seconds)
        except Exception as exc:  # noqa: BLE001
            raise self._poll_failed(exc) from None

    def _poll_failed(self, exc: BaseException) -> FluxError:
        """The client gives a fatal error to whichever call polls next, with its class."""
        return self._classed(exc, "could not queue a record", error_class(exc))

    def _abort_now(self, *, raising: bool = False) -> None:
        """Abort the open transaction, trying again while the error is retriable.

        Nothing is raised unless *raising*: a transaction that could not be aborted is the next
        delivery's producer's to abort, and the error that led here is the one shown."""
        if self._state != "open":
            return
        # One timeout in all, the clean-up of the stream included, so a stream that ends against
        # unreachable brokers is not held for a timeout per try.
        if self._give_up is None:
            self._give_up = time.monotonic() + self._timeout
        elif time.monotonic() >= self._give_up:
            return
        for tries in range(1, TXN_ATTEMPTS + 1):
            try:
                self._producer.abort_transaction(max(self._give_up - time.monotonic(), 0.001))
                self._state = "aborted"
                return
            except Exception as exc:  # noqa: BLE001
                kind = error_class(exc)
                if (
                    kind == "retriable"
                    and tries < TXN_ATTEMPTS
                    and time.monotonic() < self._give_up
                ):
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
        self._log.failure = None
        self._give_up = None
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
        self.produce_many(topic, (key,), (value,), (timestamp_ms,), (headers,))

    def produce_many(
        self,
        topic: str,
        keys: Sequence[bytes],
        values: Sequence[Optional[bytes]],
        timestamps: Sequence[int],
        headers: Sequence[Sequence[Tuple[str, bytes]]],
    ) -> None:
        total = len(keys)
        if not total == len(values) == len(timestamps) == len(headers):
            raise ValueError("a chunk of records needs a value, a time and headers for each key")
        self._require_usable()
        _queue_chunk(self, topic, keys, values, timestamps, headers)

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
            self._poll(FULL_QUEUE_WAIT)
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
                    value,
                    key,
                    _ANY_PARTITION,
                    self._on_delivery,
                    None,
                    timestamp_ms,
                    list(headers),
                )
                return
            except BufferError:
                continue
            except Exception as exc:  # noqa: BLE001
                raise self._refused(exc) from None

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
            raise self._flush_failed(exc) from None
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

    def commit_records(self) -> None:
        self._require_usable()
        try:
            self._flush()
        except Exception as exc:  # noqa: BLE001
            raise self._flush_failed(exc) from None
        self._raise_failures()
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
