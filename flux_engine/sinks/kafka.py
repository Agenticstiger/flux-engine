# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The Kafka sink: every stream of a run, as keyed records on topics, exactly once.

``fluxsim run BUNDLE --sink kafka:HOST:PORT[,HOST:PORT...] --sink-opt audience=internal`` delivers
each stream of a run to the cluster those bootstrap servers name (ADR 0038). The sink is the
optional ``[kafka]`` extra, on confluent-kafka; nothing here imports it at module scope.

**Who may read it.** Every target says ``audience=internal`` or ``audience=external``. The run's
own plan records a privacy grade, and the engine hands it to the sink with each stream: an internal
audience needs ``P1`` or better, an external one ``P3`` or better, and a run whose plan records no
grade (it pins no profile) is refused for both. The check comes first, before the stream's
declarations are read and before anything is contacted.

**Where it goes.** A stream's topic is ``topic-prefix`` (``sim.``, never empty) plus the contract's
topic for the expose, else the expose id; ``topic.EXPOSE=NAME`` names another. A missing topic is
created (``partitions``, ``replication-factor``; a snapshot's topic is compacted) and keeps what it
holds without limit (``retention.ms`` and ``retention.bytes`` of -1), unless ``retention`` gives
the seconds it keeps a record; an existing one must keep event time (not ``LogAppendTime``), for a
snapshot be compacted, and not delete the stream: a topic with a ``retention.bytes`` limit is
refused before anything is sent, and so is a stream that holds a record with less than an hour of
the topic's ``retention.ms`` left (``FLX-3514``). On a cluster of three brokers or
more, a topic must keep three replicas of each partition and need two in sync for a commit
(``min.insync.replicas``), and a topic the sink creates there is made so. Only the
bootstrap servers and the ``registry`` named here are contacted: a topic, host or registry the
contract writes is never used.

**Keys.** A history's records and those of its projections are keyed by the history's natural
entity, any other stream by its primary entity; ``key.EXPOSE=COLUMN[,COLUMN]`` names the columns
and ``key-format=json`` writes them as a compact JSON object, in the order named. The partitioner is
``murmur2_random``, Java's, so a record lands where a Java producer would put it.

**Time.** The record timestamp is the event's time in milliseconds (``timestamp.EXPOSE=COLUMN``
chooses it where the declarations do not). Each timestamp is checked against zero and the topic's
``message.timestamp.before.max.ms`` and ``after.max.ms`` before its record is sent. On a topic with
a limit on time all of them are checked before the first record too, when the caller can read the
rows again (``StreamContext.read_again``). The sink never moves a timestamp to fit.

**Values.** A history's events and a snapshot are written in Debezium's envelope, each delete
followed by a tombstone; every other stream is written as its rows. With ``registry`` the values
go through the registry's Avro (or, with ``value-format=json``, JSON Schema) serializers: against
the contract's subject when it names one, otherwise a schema derived from the columns and
registered under the topic's ``-value`` subject. Without it a value is compact JSON in the
stream's column order.

**Exactly once.** One idempotent transactional producer per stream and run, under a stable
``transactional.id``. An unpaced stream commits every ``commit-every`` seconds (20 by default, a
third of ``transaction-timeout``, at most 30), so a stream that finishes sooner is one transaction;
``commit-every=never`` keeps it in one. A transaction may stay open for ``transaction-timeout``
seconds (60 by default; at least 1, the producer's minimum), and an unpaced stream held to one
transaction that cannot finish inside it is refused rather than left to the brokers' timeout. Each
transaction also commits the stream's progress as an offset of a consumer group of the same name,
so a retried delivery resumes after its last committed record and a second delivery of a finished
stream sends nothing. The producer is opened (which fences an earlier one) before the progress is
read. A read committed consumer sees each record once.

The brokers drop that progress after ``offsets.retention.minutes`` (7 days by default), so the run
keeps its own record in ``sink-receipts.json``: each stream's receipt, and after every commit a
receipt of the stream so far (handed over in ``StreamContext.delivered`` and
``StreamContext.committed``). A stream that record says reached this topic of this cluster, whole
or in part, is then refused (``FLX-3514``) rather than sent again, unless its topic is not there
yet: a topic the delivery creates holds nothing to send twice. An entry is about this cluster when
it names the cluster id the brokers name, or, when either names none, the same target.
Without that record (another machine, a removed run directory) a re-send after the retention
duplicates.

**Pace.** ``pace=realtime`` or ``pace=xN`` sends each record when the wall clock reaches its event
time (divided by N), in event-time order within each key's order, and commits at least every
``commit-every`` seconds (1 by default). Keys, values, timestamps and headers are the same at every pace.

**Credentials.** Never an option: ``sasl-username-env``, ``sasl-password-env``,
``oauth-client-id-env``, ``oauth-client-secret-env``, ``mtls-key-password-env``,
``registry-auth-env``, ``registry-token-env`` and ``registry-key-password-env`` name environment
variables, read when a stream starts. A credential goes only over TLS (``SASL_SSL``, ``SSL``, an
``https`` registry), except a SASL password to brokers that are all on this machine; a bearer token
has no such exception, and the registry's credential never goes in clear, since its client
follows the environment's proxies. ``sasl-mechanism=OAUTHBEARER`` is the client library's own OIDC
login against ``oauth-endpoint``. Errors are scrubbed of every credential, and librdkafka logs to
the ``flux_engine.sinks.kafka`` logger.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import time
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from typing import (
    Any,
    Callable,
    ClassVar,
    Dict,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

from flux_engine.api.emit import EmitHeader
from flux_engine.core.canonical import canonical_bytes, sha256_hex
from flux_engine.core.errors import FluxError
from flux_engine.core.grades import Pattern, weakest
from flux_engine.core.target_label import target_label
from flux_engine.seam.emit import FLX_3301
from flux_engine.sinks._kafka_auth import (
    AUTH_OPTIONS,
    ClientCertificate,
    OAuth,
    bearer_token,
    check_private_key,
    clean_url,
    parse_connection,
    parse_registry_auth,
    require_files,
)
from flux_engine.sinks._kafka_broker import (
    COMPRESSIONS,
    DEFAULT_COMPRESSION,
    LOGGER,
    UNLIMITED,
    Broker,
    ClientSettings,
    ConfluentBroker,
    Credentials,
    TopicInfo,
    TxnProducer,
    is_loopback,
)
from flux_engine.sinks._kafka_gate import parse_audience, require_grade
from flux_engine.sinks._kafka_pace import Pace, Pacer, parse_pace, scheduled_times, time_order
from flux_engine.sinks._kafka_records import (
    BATCH_ROWS,
    KafkaRecord,
    RecordBatch,
    RecordBuilder,
    lineage_headers,
    rows_per_batch,
)
from flux_engine.sinks._kafka_serdes import (
    ConfluentSerdes,
    RegistryAccess,
    Serdes,
    ValueSerializer,
    plain_json,
    require_supported_subject,
)
from flux_engine.sinks._kafka_shape import (
    KEY_FORMATS,
    ShapeSettings,
    StreamShape,
    check_settings,
    stream_shapes,
)
from flux_engine.sinks._optional import require
from flux_engine.sinks._options import bool_option, int_option, require_known, text_option
from flux_engine.sinks._secrets import Known
from flux_engine.sinks.errors import FLX_3504, FLX_3514, FLX_3515
from flux_engine.sinks.receipts import SinkReceipt, StreamContext

__all__ = [
    "OPTIONS",
    "Clock",
    "KafkaSettings",
    "KafkaSink",
    "KafkaTarget",
    "read_credentials",
    "target",
]

#: The options with a fixed name; ``topic.EXPOSE``, ``key.EXPOSE``, ``timestamp.EXPOSE`` and
#: ``compact.EXPOSE`` are the four families (ADR 0038 section 12 and its amendment of 2026-12-22).
OPTIONS: Tuple[str, ...] = (
    *AUTH_OPTIONS,
    "audience",
    "commit-every",
    "compression",
    "key-format",
    "lineage-headers",
    "pace",
    "partitions",
    "registry",
    "registry-auth-env",
    "registry-ca-location",
    "replication-factor",
    "retention",
    "sasl-mechanism",
    "sasl-password-env",
    "sasl-username-env",
    "security-protocol",
    "ssl-ca-location",
    "timeout",
    "topic-prefix",
    "transaction-timeout",
    "value-format",
)
FAMILIES: Tuple[str, ...] = ("topic.", "key.", "timestamp.", "compact.")

#: Rows between looks at a batch's width, less one (a mask: 16 rows).
_WIDTH_EVERY = 15

#: How many unpaced records are sent between two checks of the age of the open transaction.
_AGE_EVERY = 1024
#: The share of ``transaction-timeout`` an unpaced stream's single transaction may use up.
_TRANSACTION_SHARE = 0.9

#: The longest ``transaction-timeout``, in whole seconds, the producer's int32 of milliseconds holds.
MAX_TRANSACTION_TIMEOUT = 2147483
#: The shortest ``transaction-timeout`` the producer takes, in seconds: 1000 milliseconds.
MIN_TRANSACTION_TIMEOUT = 1
VALUE_FORMATS: Tuple[str, ...] = ("avro", "json")
PROGRESS_VERSION = 1

#: The bounds of the numeric options: a topic's partition count is an int32, its replication factor
#: an int16, ``commit-every`` is at least a tenth of a second and ``timeout`` at most an hour.
MAX_PARTITIONS = 2147483647
MAX_REPLICATION_FACTOR = 32767
#: How long a record must still have of its topic's ``retention.ms`` when it is sent: the brokers
#: check retention every 5 minutes by default, and their clocks and this machine's may differ.
RETENTION_MARGIN_MS = 3_600_000
#: On a cluster of this many brokers or more, a topic keeps this many replicas of each partition
#: and needs this many of them in sync before a commit is acknowledged.
DURABLE_BROKERS = 3
DURABLE_REPLICATION = 3
DURABLE_MIN_INSYNC = 2
#: ``retention`` is at least two hours, so a record sent at once still has the margin, and at most
#: the milliseconds a double holds exactly, in seconds.
MIN_RETENTION = 7200
MAX_RETENTION = 9_007_199_254_740
MIN_COMMIT_EVERY = 0.1
#: The seconds a transaction may stay open unless ``transaction-timeout`` says otherwise: the
#: longest a killed producer can hold back a read committed consumer, which waits for its
#: transaction to be settled.
DEFAULT_TRANSACTION_TIMEOUT = 60.0
#: The seconds between the commits of an unpaced stream unless ``commit-every`` says otherwise, at
#: most; a third of the transaction timeout when that is less (the commit keeps two thirds of it).
DEFAULT_COMMIT_EVERY = 30.0
MAX_TIMEOUT = 3600
#: The most a paced stream may hold in memory, as serialized keys and values, before it is sent.
MAX_PACED_BUFFER = 1 << 30
#: A stream of this many rows or more on a topic of one partition is logged as a warning. A
#: partition is read by one consumer of a group at a time, so such a topic gives a large stream no
#: parallel readers; Confluent's guidance has many users settle on 12 to 24 partitions a topic,
#: and names no fixed throughput of one. The warning is a log line: it refuses nothing and
#: changes no byte the sink writes.
LARGE_STREAM_ROWS = 1_000_000

_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", re.ASCII)
_SECONDS = re.compile(r"[0-9]+(?:\.[0-9]+)?", re.ASCII)
#: A topic configuration value that is a Java long: at most 19 digits, maybe negative.
_LONG = re.compile(r"-?[0-9]{1,19}", re.ASCII)
#: The timestamp limit of a topic that has none: the largest Java long, as brokers report it.
_NO_TIME_LIMIT = 9_223_372_036_854_775_807


# -- the clock ---------------------------------------------------------------------


@dataclass(frozen=True)
class Clock:
    """The time the sink reads and waits on; a test replaces all three."""

    monotonic: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    wall_ms: Callable[[], int] = lambda: time.time_ns() // 1_000_000


# -- reading the options -----------------------------------------------------------


def _bootstrap_hosts(target: str) -> Tuple[str, ...]:
    """The hosts of ``HOST:PORT[,HOST:PORT...]``; ``FLX-3504`` for anything else."""
    shape = "the kafka target is HOST:PORT[,HOST:PORT...]: a DNS name, an IPv4 address or [IPv6], and a port"
    if not target:
        raise FluxError(FLX_3504, f"the kafka sink needs a target; {shape}")
    hosts: List[str] = []
    for item in target.split(","):
        if item.startswith("["):
            host, bracket, rest = item[1:].partition("]")
            port = rest[1:] if rest.startswith(":") else ""
            if not bracket:
                raise FluxError(FLX_3504, shape)
            try:
                if not isinstance(ipaddress.ip_address(host), ipaddress.IPv6Address):
                    raise ValueError
            except ValueError:
                raise FluxError(FLX_3504, shape) from None
            name = f"[{host}]"
        else:
            name, colon, port = item.rpartition(":")
            if not colon or not name or not _hostname(name):
                raise FluxError(FLX_3504, shape)
        if not (port.isascii() and port.isdigit() and 1 <= int(port) <= 65535):
            raise FluxError(FLX_3504, shape)
        hosts.append(name)
    return tuple(hosts)


def _hostname(name: str) -> bool:
    try:
        ipaddress.IPv4Address(name)
        return True
    except ValueError:
        pass
    return len(name) <= 253 and all(_LABEL.fullmatch(label) for label in name.split("."))


def _seconds(
    options: Mapping[str, str],
    key: str,
    default: float,
    *,
    least: float = 0.0,
    most: Optional[float] = None,
) -> float:
    raw = options.get(key)
    if raw is None:
        return default
    text = raw.strip()
    if _SECONDS.fullmatch(text) is None or Fraction(text) <= 0:
        raise FluxError(FLX_3504, f"{key} must be a positive number of seconds")
    value = Fraction(text)
    if value < Fraction(str(least)):
        raise FluxError(FLX_3504, f"{key} is at least {least:g} seconds")
    if most is not None and value > Fraction(str(most)):
        raise FluxError(FLX_3504, f"{key} is at most {most:g} seconds")
    return float(value)


def _bounded(options: Mapping[str, str], key: str, *, most: int) -> Optional[int]:
    """A positive integer option of at most *most*; ``FLX-3504`` naming the option and the limit."""
    value = int_option(options, key, None)
    if value is not None and value > most:
        raise FluxError(FLX_3504, f"{key} is at most {most}")
    return value


def _retention_ms(options: Mapping[str, str]) -> int:
    """``retention`` as the milliseconds a created topic keeps a record; -1 for ``forever``."""
    raw = options.get("retention")
    if raw is None:
        return UNLIMITED
    text = raw.strip()
    if text == "forever":
        return UNLIMITED
    shape = "retention is forever, or a number of seconds"
    if _SECONDS.fullmatch(text) is None or len(text) > 32:
        raise FluxError(FLX_3504, f"{shape}, at least {MIN_RETENTION}")
    seconds = Fraction(text)
    if seconds < MIN_RETENTION:
        raise FluxError(FLX_3504, f"{shape}, at least {MIN_RETENTION}")
    if seconds > MAX_RETENTION:
        raise FluxError(FLX_3504, f"retention is at most {MAX_RETENTION} seconds")
    return int(seconds * 1000)


def _family(options: Mapping[str, str], prefix: str) -> Dict[str, str]:
    found: Dict[str, str] = {}
    for key, value in options.items():
        if key.startswith(prefix):
            expose_id = key[len(prefix) :]
            if not expose_id:
                raise FluxError(FLX_3504, f"the option {prefix}EXPOSE needs an expose id")
            found[expose_id] = value
    return found


def _compact_family(options: Mapping[str, str]) -> Dict[str, bool]:
    """``compact.EXPOSE``, by expose, as true or false; ``FLX-3504`` for any other value."""
    return {
        expose_id: bool_option({f"compact.{expose_id}": value}, f"compact.{expose_id}", False)
        for expose_id, value in _family(options, "compact.").items()
    }


def _lineage_headers(fixed: Mapping[str, str], audience: str) -> bool:
    """``lineage-headers``; ``FLX-3504`` for an external audience, which may not see the dataset."""
    lineage = bool_option(fixed, "lineage-headers", False)
    if lineage and audience == "external":
        raise FluxError(
            FLX_3504,
            "the option lineage-headers is for an internal audience: the dataset it names is the "
            "contract's own binding, its real host and topic, which an external audience may not "
            "be shown",
        )
    return lineage


def _registry_urls(value: str) -> List[str]:
    """The URLs of ``registry``: one, or several separated by commas (the client fails over)."""
    return [_registry_url(part) for part in value.split(",")]


def _registry_url(value: str) -> str:
    if clean_url(value, ("http", "https")):
        return value.rstrip("/")
    raise FluxError(
        FLX_3504,
        "the option registry is an http or https URL (or several, separated by commas), each "
        "with no user information, query or fragment: the registry's credentials come from "
        "registry-auth-env",
    )


@dataclass(frozen=True)
class KafkaSettings:
    """The Kafka sink's checked options: everything a delivery needs that needs no network."""

    target: str
    hosts: Tuple[str, ...]
    audience: str
    shape: ShapeSettings = field(default_factory=ShapeSettings)
    registry: Optional[str] = None
    registry_auth_env: Optional[str] = None
    registry_ca_location: Optional[str] = None
    value_format: str = "avro"
    pace: Pace = field(default_factory=lambda: parse_pace(None))
    #: Seconds between the commits of an unpaced stream; ``None`` keeps it in one transaction.
    commit_every: Optional[float] = None
    transaction_timeout: float = DEFAULT_TRANSACTION_TIMEOUT
    compression: str = DEFAULT_COMPRESSION
    partitions: Optional[int] = None
    replication_factor: Optional[int] = None
    #: ``retention.ms`` of a topic the sink creates, in milliseconds; -1 keeps every record.
    retention_ms: int = UNLIMITED
    #: ``lineage-headers=true``: each record also names the run's OpenLineage job and dataset.
    lineage_headers: bool = False
    timeout: float = 30.0
    security_protocol: str = "PLAINTEXT"
    sasl_mechanism: Optional[str] = None
    sasl_username_env: Optional[str] = None
    sasl_password_env: Optional[str] = None
    ssl_ca_location: Optional[str] = None
    #: OAUTHBEARER's issuer, and the brokers' and the registry's client certificates.
    oauth: Optional[OAuth] = None
    mtls: Optional[ClientCertificate] = None
    registry_token_env: Optional[str] = None
    registry_certificate: Optional[ClientCertificate] = None

    @property
    def uses_sasl(self) -> bool:
        """Whether a user and a password log in: the credential that must not travel in clear."""
        return self.sasl_username_env is not None

    @property
    def commit_interval(self) -> float:
        """The seconds between commits of a paced stream: ``commit-every``, else one."""
        return self.commit_every if self.commit_every is not None else 1.0

    def client(self) -> ClientSettings:
        """The settings the broker adapter connects with."""
        return ClientSettings(
            bootstrap=self.target,
            timeout=self.timeout,
            security_protocol=self.security_protocol,
            sasl_mechanism=self.sasl_mechanism,
            ssl_ca_location=self.ssl_ca_location,
            oauth=self.oauth,
            mtls=self.mtls,
            transaction_timeout=self.transaction_timeout,
            loopback_only=self.uses_sasl and self.security_protocol == "SASL_PLAINTEXT",
        )

    @classmethod
    def parse(cls, target: str, options: Mapping[str, str]) -> "KafkaSettings":
        """The settings *options* and *target* name; ``FLX-3504`` for any that cannot be used."""
        hosts = _bootstrap_hosts(target)
        fixed = {k: v for k, v in options.items() if not k.startswith(FAMILIES)}
        require_known("kafka", fixed, (*OPTIONS, *(f"{p}EXPOSE" for p in FAMILIES)))
        audience = parse_audience(text_option(fixed, "audience"))
        lineage = _lineage_headers(fixed, audience)
        prefix = text_option(fixed, "topic-prefix", "sim.")
        key_format = text_option(fixed, "key-format", "string") or "string"
        if key_format not in KEY_FORMATS:
            raise FluxError(
                FLX_3504,
                f"the option key-format takes one of {', '.join(KEY_FORMATS)}, not {key_format!r}",
            )
        keys = {
            expose_id: tuple(column.strip() for column in value.split(","))
            for expose_id, value in _family(options, "key.").items()
        }
        for expose_id, columns in keys.items():
            if not all(columns):
                raise FluxError(FLX_3504, f"the option key.{expose_id} names no column")
        shape = ShapeSettings(
            topic_prefix=prefix if prefix is not None else "sim.",
            topics=_family(options, "topic."),
            keys=keys,
            timestamps=_family(options, "timestamp."),
            key_format=key_format,
            compact=_compact_family(options),
        )
        check_settings(shape)
        registry = text_option(fixed, "registry")
        registry_urls: List[str] = []
        if registry is not None:
            registry_urls = _registry_urls(registry)
            registry = ",".join(registry_urls)
        auth_env = text_option(fixed, "registry-auth-env")
        ca = text_option(fixed, "registry-ca-location")
        value_format = text_option(fixed, "value-format")
        if registry is None:
            for name, value in (
                ("registry-auth-env", auth_env),
                ("registry-ca-location", ca),
                ("value-format", value_format),
            ):
                if value is not None:
                    raise FluxError(FLX_3504, f"the option {name} needs --sink-opt registry=URL")
        else:
            secure = all(url.startswith("https://") for url in registry_urls)
            if auth_env is not None and not secure:
                raise FluxError(
                    FLX_3504,
                    "registry-auth-env needs every registry URL to be https: the credential goes "
                    "with every request, and through any proxy the environment names "
                    "(HTTP_PROXY, ALL_PROXY), even for a registry on this machine",
                )
            if ca is not None and not secure:
                raise FluxError(FLX_3504, "registry-ca-location needs an https registry")
        registry_auth = parse_registry_auth(fixed, registry_urls, has_basic=auth_env is not None)
        if value_format is not None and value_format not in VALUE_FORMATS:
            raise FluxError(
                FLX_3504,
                f"the option value-format takes one of {', '.join(VALUE_FORMATS)}, "
                f"not {value_format!r}",
            )
        compression = text_option(fixed, "compression", DEFAULT_COMPRESSION) or ""
        if compression not in COMPRESSIONS:
            raise FluxError(
                FLX_3504,
                f"the option compression takes one of {', '.join(COMPRESSIONS)}, "
                f"not {compression!r}",
            )
        connection = parse_connection(fixed, hosts, is_loopback=is_loopback)
        pace = parse_pace(text_option(fixed, "pace"))
        never = fixed.get("commit-every", "").strip().lower() == "never"
        if never and pace.paced:
            raise FluxError(
                FLX_3504,
                "the option commit-every=never is for an unpaced stream: a paced stream commits "
                "at least every commit-every seconds",
            )
        commit_every = (
            _seconds(fixed, "commit-every", 1.0, least=MIN_COMMIT_EVERY)
            if "commit-every" in fixed and not never
            else None
        )
        transaction_timeout = _seconds(fixed, "transaction-timeout", DEFAULT_TRANSACTION_TIMEOUT)
        if transaction_timeout < MIN_TRANSACTION_TIMEOUT:
            raise FluxError(
                FLX_3504,
                f"the option transaction-timeout is at least {MIN_TRANSACTION_TIMEOUT} second "
                "(1000 ms, the producer's minimum)",
            )
        if transaction_timeout > MAX_TRANSACTION_TIMEOUT:
            raise FluxError(
                FLX_3504,
                f"the option transaction-timeout is at most {MAX_TRANSACTION_TIMEOUT} seconds "
                f"({MAX_TRANSACTION_TIMEOUT * 1000} ms, within the producer's limit of 2147483647 ms)",
            )
        if "commit-every" not in fixed and not pace.paced:
            commit_every = min(DEFAULT_COMMIT_EVERY, transaction_timeout / 3)
        interval = commit_every if commit_every is not None else (1.0 if pace.paced else None)
        if interval is not None and interval > transaction_timeout / 3:
            raise FluxError(
                FLX_3504,
                f"commit-every={interval:g} s is more than a third of "
                f"transaction-timeout={transaction_timeout:g} s; lower commit-every or raise "
                "transaction-timeout",
            )
        return cls(
            target=target,
            hosts=hosts,
            audience=audience,
            shape=shape,
            registry=registry,
            registry_auth_env=auth_env,
            registry_ca_location=ca,
            value_format=value_format or "avro",
            pace=pace,
            commit_every=commit_every,
            transaction_timeout=transaction_timeout,
            compression=compression,
            partitions=_bounded(fixed, "partitions", most=MAX_PARTITIONS),
            replication_factor=_bounded(fixed, "replication-factor", most=MAX_REPLICATION_FACTOR),
            retention_ms=_retention_ms(fixed),
            lineage_headers=lineage,
            timeout=_seconds(fixed, "timeout", 30.0, most=MAX_TIMEOUT),
            security_protocol=connection.security_protocol,
            sasl_mechanism=connection.sasl_mechanism,
            sasl_username_env=connection.sasl_username_env,
            sasl_password_env=connection.sasl_password_env,
            ssl_ca_location=connection.ssl_ca_location,
            oauth=connection.oauth,
            mtls=connection.mtls,
            registry_token_env=registry_auth.token_env,
            registry_certificate=registry_auth.certificate,
        )


def _environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise FluxError(FLX_3504, f"the environment variable {name} is not set")
    return value


def _secret_variables(settings: KafkaSettings) -> Dict[str, Optional[str]]:
    """The environment variable each secret of the settings comes from, by what it is."""
    oauth, mtls, certificate = settings.oauth, settings.mtls, settings.registry_certificate
    return {
        "sasl_username": settings.sasl_username_env,
        "sasl_password": settings.sasl_password_env,
        "registry_auth": settings.registry_auth_env,
        "oauth_client_id": oauth.client_id_env if oauth else None,
        "oauth_client_secret": oauth.client_secret_env if oauth else None,
        "mtls_key_password": mtls.key_password_env if mtls else None,
        "registry_token": settings.registry_token_env,
        "registry_key_password": certificate.key_password_env if certificate else None,
    }


def read_credentials(settings: KafkaSettings) -> Credentials:
    """The credentials the ``-env`` options name, read now; ``FLX-3504`` naming a missing variable.

    The variables are read first, then the files the certificate options name: a missing one is
    refused here, naming its option, before a client is built.
    """
    values = {
        field_name: None if name is None else _environment(name)
        for field_name, name in _secret_variables(settings).items()
    }
    oauth, mtls, certificate = settings.oauth, settings.mtls, settings.registry_certificate
    require_files(
        {
            "oauth-ca-location": oauth.ca_location if oauth else None,
            "mtls-certificate-location": mtls.certificate if mtls else None,
            "mtls-key-location": mtls.key if mtls else None,
            "registry-certificate-location": certificate.certificate if certificate else None,
            "registry-key-location": certificate.key if certificate else None,
        },
        directories=("oauth-ca-location",),
    )
    auth = values["registry_auth"]
    if auth is not None and ":" not in auth:
        raise FluxError(
            FLX_3504,
            f"the environment variable {settings.registry_auth_env} holds USER:PASSWORD, "
            "and this one has no colon",
        )
    if mtls:
        check_private_key(
            "mtls-key-location", mtls.key, values["mtls_key_password"], "mtls-key-password-env"
        )
    if certificate:
        check_private_key(
            "registry-key-location",
            certificate.key,
            values["registry_key_password"],
            "registry-key-password-env",
        )
    token = values["registry_token"]
    if token is not None:
        bearer_token(token, variable=str(settings.registry_token_env))
    return Credentials(**values)


def known_strings_of(settings: KafkaSettings) -> List[Known]:
    """What a library may echo of this target: the bootstrap servers, the registry, the credentials."""
    known: List[Known] = [settings.target]
    if settings.registry:
        known.append(settings.registry)
    for name in _secret_variables(settings).values():
        value = os.environ.get(name) if name else None
        if value:
            known.append((value, f"${name}"))
            for part in value.split(":", 1)[1:]:
                if part:
                    known.append((part, f"${name}"))
    return known


# -- the target --------------------------------------------------------------------


class TimeGuard:
    """The time checks of one topic: what its limits and its retention refuse of a record's time.

    The sink checks each batch of a stream with it, and a clone's target checks each tick's
    records: a record the topic would refuse, or one its retention would delete within the hour of
    the commit, is ``FLX-3514`` before anything is sent.
    """

    def __init__(self, topic: str, info: Optional[TopicInfo], clock: "Clock") -> None:
        self.topic = topic
        #: Both are empty for a topic not read yet (*info* ``None``): nothing is refused for it.
        self.retention = None if info is None else _time_limit(info)
        self.limits = () if info is None else self._limits_of(info)
        self._clock = clock

    @staticmethod
    def _limits_of(info: TopicInfo) -> Tuple[Tuple[str, int, bool], ...]:
        """The topic's timestamp limits that are numbers: ``(name, limit, how late is refused)``."""
        found = []
        for name, late in (
            ("message.timestamp.before.max.ms", True),
            ("message.timestamp.after.max.ms", False),
        ):
            limit = info.configs.get(name)
            if limit is not None and limit.lstrip("-").isdigit():
                found.append((name, int(limit), late))
        return tuple(found)

    @property
    def limited(self) -> bool:
        """Whether the topic refuses any time after 1970: its retention, or a limit that is one."""
        return self.retention is not None or any(
            limit < _NO_TIME_LIMIT for _, limit, _ in self.limits
        )

    def wall_ms(self) -> int:
        """The wall clock when a time limit or the topic's retention needs it, else 0."""
        if self.limits or self.retention is not None:
            return self._clock.wall_ms()
        return 0

    def fits(self, low: int, high: int) -> bool:
        """Whether the topic takes every record from the time *low* to *high* as it is now."""
        return self._within(low, high, self.wall_ms())

    def _within(self, low: int, high: int, now: int) -> bool:
        if low <= 0 or any(
            (now - low > limit) if late else (high - now > limit) for _, limit, late in self.limits
        ):
            return False
        return self.retention is None or now - low <= self.retention - RETENTION_MARGIN_MS

    def check(self, stamps: Sequence[int], rows: Sequence[int]) -> None:
        """``FLX-3514`` for the first of a batch's records the topic would refuse.

        The wall clock is read once for the batch, which takes milliseconds to send against
        limits that are hours; the records are looked at one by one only when the batch's
        earliest or latest time is out of bounds, to name the first that is.
        """
        if not stamps:
            return
        if not self.limits and self.retention is None and min(stamps) > 0:
            return
        now = self.wall_ms()
        if self._within(min(stamps), max(stamps), now):
            return
        for stamp, row in zip(stamps, rows, strict=True):
            self.check_one(stamp, row, now)

    def check_one(self, stamp: int, row: int, now: int) -> None:
        """``FLX-3514`` when a record at *stamp* would be refused, or misread, at wall time *now*."""
        if stamp <= 0:
            raise FluxError(
                FLX_3514,
                f"topic {self.topic!r}: the record of row {row} is at or before "
                "1970-01-01T00:00:00Z; brokers refuse a negative timestamp and a producer reads "
                "0 as the current time; run a window that starts after it",
            )
        _refuse_expired(self.topic, self.retention, row, stamp, now)
        for name, limit, late in self.limits:
            if (now - stamp > limit) if late else (stamp - now > limit):
                raise FluxError(
                    FLX_3514,
                    f"topic {self.topic!r}: the record of row {row} is outside "
                    f"{name}={limit}; configure the topic for a backfill (a larger limit) or run "
                    "a window nearer the present",
                )


def checked_topic(
    broker: Broker, settings: "KafkaSettings", shape: StreamShape
) -> Tuple[TopicInfo, bool]:
    """*shape*'s topic as the brokers hold it, made when it is missing, and whether this call made it.

    A topic is made with ``retention.ms`` as the settings say (``-1``, no limit, by default) and no
    size limit; a compacted one keeps ``retention.ms=-1`` whatever ``retention`` says, since a
    compact-only topic ignores it, and the log names it (:func:`retention_of`). One that was
    there is refused (``FLX-3514``) when it would drop the records it is given: a size limit, or
    a ``LogAppendTime`` that replaces each record's event time, or too weak a durability, a
    compacted stream on a topic that is not compacted, and a stream compaction would shorten (an
    event history, a table not keyed by its whole primary entity, or one whose rows the scenario
    makes) on a topic that is.
    """
    info = broker.describe(shape.topic)
    created = info is None
    # The metadata `describe` read names the brokers, so this is the cluster the topic is on.
    brokers = broker.brokers()
    if info is None:
        info = broker.create(
            shape.topic,
            partitions=settings.partitions,
            replication_factor=_replication_factor(
                shape.topic, settings.replication_factor, brokers
            ),
            configs={
                "retention.ms": str(retention_of(shape, settings)),
                "retention.bytes": str(UNLIMITED),
                **({"min.insync.replicas": str(DURABLE_MIN_INSYNC)} if _durable(brokers) else {}),
                **({"cleanup.policy": "compact"} if shape.compacted else {}),
            },
        )
    if info.configs.get("message.timestamp.type") == "LogAppendTime":
        raise FluxError(
            FLX_3514,
            f"topic {shape.topic!r} has message.timestamp.type=LogAppendTime, which would "
            "replace each record's event time with the time of the write; set it to "
            "CreateTime, or choose another topic with --sink-opt topic.EXPOSE=NAME",
        )
    if shape.compaction_shortens is not None and _compacts(info):
        raise FluxError(
            FLX_3514,
            f"topic {shape.topic!r} is compacted "
            f"(cleanup.policy={info.configs.get('cleanup.policy')}), and expose "
            f"{shape.expose_id!r} {shape.compaction_shortens}; set cleanup.policy=delete with "
            "retention.ms=-1, or choose another topic with --sink-opt topic.EXPOSE=NAME",
        )
    if shape.compacted and not _compacts(info):
        held = "a snapshot" if shape.role == "snapshot" else f"the compact.{shape.expose_id} stream"
        raise FluxError(
            FLX_3514,
            f"topic {shape.topic!r} holds {held} and is not compacted "
            f"(cleanup.policy={info.configs.get('cleanup.policy', 'delete')}); set "
            "cleanup.policy=compact, or choose another topic with --sink-opt topic.EXPOSE=NAME",
        )
    _refuse_size_limit(shape.topic, info)
    _refuse_weak_durability(shape.topic, info, brokers)
    _warn_unreported(shape.topic, info)
    return info, created


def retention_of(shape: StreamShape, settings: "KafkaSettings") -> int:
    """The ``retention.ms`` a topic the sink creates for *shape* is given.

    ``retention`` applies to a topic that deletes. A compacted topic (a snapshot's, or one
    ``compact.EXPOSE`` names) keeps each key's latest value and, compacting alone, ignores
    ``retention.ms``: it is made with ``-1``, and a warning names it when ``retention`` was given,
    so the option is never silently dropped (ADR 0038, amendment of 2026-12-22).
    """
    if not shape.compacted:
        return settings.retention_ms
    if settings.retention_ms != UNLIMITED:
        LOGGER.warning(
            "topic %r is compacted, so retention=%s s was not applied to it: it keeps each key's "
            "latest value with retention.ms=-1",
            shape.topic,
            str(Decimal(settings.retention_ms) / 1000),
        )
    return UNLIMITED


def _compacts(info: TopicInfo) -> bool:
    """Whether the topic's cleanup policy compacts (``compact``, alone or with ``delete``)."""
    return "compact" in _policies(info)


def _policies(info: TopicInfo) -> List[str]:
    """The topic's cleanup policies, as Kafka reads ``cleanup.policy``: a list, without case."""
    return [
        part.strip().lower() for part in info.configs.get("cleanup.policy", "delete").split(",")
    ]


def settings_fingerprint(shape: StreamShape, settings: "KafkaSettings") -> str:
    """The first 16 hex digits of a digest of what decides a record's bytes besides its row.

    The key columns and format, and the value form: plain JSON, or the registry's value format
    and subject (never the schema's id, which a registry hands out by its own count).
    """
    value: Any
    if settings.registry is None:
        value = "json"
    elif shape.subject is not None:
        value = [shape.subject.value_format.lower(), shape.subject.subject]
    else:
        value = [settings.value_format, f"{shape.topic}-value"]
    document = {
        "key": list(shape.key_columns),
        "keyFormat": shape.key_format,
        "value": value,
        "timestamp": [shape.timestamp_column, shape.timestamp_default],
        "pinnedVersion": shape.subject.version if shape.subject is not None else None,
    }
    if settings.lineage_headers:
        # Present only when set, so a stream without lineage headers keeps its fingerprint.
        document["lineageHeaders"] = True
    return sha256_hex(canonical_bytes(document))[:16]


class KafkaTarget:
    """The Kafka sink's checked settings, handing out one sink per stream.

    *broker* and *serdes* are the adapters (:class:`~flux_engine.sinks._kafka_broker.ConfluentBroker`
    and :class:`~flux_engine.sinks._kafka_serdes.ConfluentSerdes` for a real run); a test passes
    fakes. Streams are shaped once per target and bundle.
    """

    name: ClassVar[str] = "kafka"

    def __init__(
        self,
        settings: KafkaSettings,
        *,
        broker: Broker,
        serdes: Serdes,
        clock: Optional[Clock] = None,
    ) -> None:
        self.settings = settings
        self.broker = broker
        self.serdes = serdes
        self.clock = clock or Clock()
        self._shapes: Dict[Tuple[str, str], Mapping[str, StreamShape]] = {}

    def __repr__(self) -> str:
        return f"KafkaTarget(audience={self.settings.audience!r})"

    @property
    def _flux_known_strings(self) -> Tuple[Known, ...]:
        """What the registry scrubs a delivery's errors of: the credentials, not the plain options."""
        return tuple(known_strings_of(self.settings))

    def sink_for(self, context: StreamContext) -> "KafkaSink":
        """A fresh sink for one stream; the gate and the stream's declarations are checked first."""
        settings = self.settings
        grade = require_grade(settings.audience, context.privacy_grade, expose_id=context.expose_id)
        if context.bundle_directory is None or context.simulation_id is None:
            raise FluxError(
                FLX_3504,
                "the kafka sink needs the engine to hand it the run's bundle and the "
                f"Simulation's id; expose {context.expose_id!r} came with neither",
            )
        key = (str(context.bundle_directory), context.simulation_id)
        if key not in self._shapes:
            self._shapes[key] = stream_shapes(
                context.bundle_directory, context.simulation_id, settings.shape
            )
        shape = self._shapes[key].get(context.expose_id)
        if shape is None:
            raise FluxError(
                FLX_3504,
                f"expose {context.expose_id!r} is not a stream of Simulation "
                f"{context.simulation_id!r}",
            )
        require_supported_subject(shape)
        if shape.subject is not None and settings.registry is None:
            raise FluxError(
                FLX_3515,
                f"expose {context.expose_id!r}: its contract names the registry subject "
                f"{shape.subject.subject!r}, so its values are written with registry framing; "
                "pass --sink-opt registry=URL",
            )
        credentials = read_credentials(settings)
        return KafkaSink(self, context, shape, grade, credentials)


# -- the sink ----------------------------------------------------------------------


@dataclass(frozen=True)
class _Progress:
    records: int
    order: str
    complete: bool
    settings: Optional[str]


def _progress_text(records: int, order: str, complete: bool, digest: str, settings: str) -> str:
    document = {
        "v": PROGRESS_VERSION,
        "records": records,
        "order": order,
        "complete": complete,
        "digest": digest,
        "settings": settings,
    }
    return canonical_bytes(document).decode("utf-8")


def _read_progress(text: Optional[str], digest: str) -> Optional[_Progress]:
    """The progress a stream's group committed, when it is this stream's (the same digest)."""
    if not text:
        return None
    try:
        document = json.loads(text)
    except ValueError:
        return None
    if not isinstance(document, dict) or document.get("digest") != digest:
        return None
    records = document.get("records")
    order = document.get("order")
    if (
        document.get("v") != PROGRESS_VERSION
        or isinstance(records, bool)
        or not isinstance(records, int)
        or records < 0
        or order not in ("stream", "time")
    ):
        return None
    settings = document.get("settings")
    return _Progress(
        records,
        str(order),
        bool(document.get("complete")),
        settings if isinstance(settings, str) else None,
    )


# -- retention ---------------------------------------------------------------------


def _deletes(info: TopicInfo) -> bool:
    """Whether the topic's cleanup policy deletes records (``delete``, the default) at all."""
    return "delete" in _policies(info)


def _limit(info: TopicInfo, name: str) -> Optional[int]:
    """The topic's *name* as a number when it is a limit (not -1) and the topic deletes, else
    ``None``. A topic that reports no value, or one that is not a number, is not held to it."""
    value = info.configs.get(name, "").strip()
    if not _deletes(info) or _LONG.fullmatch(value) is None or int(value) < 0:
        return None
    return int(value)


def _time_limit(info: TopicInfo) -> Optional[int]:
    """The topic's ``retention.ms`` when it deletes records by their time, else ``None``."""
    return _limit(info, "retention.ms")


def _refuse_size_limit(topic: str, info: TopicInfo) -> None:
    """``FLX-3514`` when the topic deletes by size, checked before anything is sent.

    ``retention.bytes`` caps each partition's log and drops its oldest records past the cap. A
    stream is read row by row, so its size is not known before it is sent, and a stream that
    outgrew the cap would lose its first records after it was committed.
    """
    limit = _limit(info, "retention.bytes")
    if limit is None:
        return
    raise FluxError(
        FLX_3514,
        f"topic {topic!r} has retention.bytes={limit}, which deletes a partition's oldest records "
        "once its log is larger, and the stream's size is not known before it is sent; set "
        "retention.bytes=-1, or choose another topic with --sink-opt topic.EXPOSE=NAME",
    )


def _refuse_expired(topic: str, retention: Optional[int], row: int, stamp: int, now: int) -> None:
    """``FLX-3514`` when a record's event time *stamp* leaves it less than
    :data:`RETENTION_MARGIN_MS` of the topic's *retention*.

    The brokers delete a record once its time (for a log segment, the latest time in it) is older
    than ``retention.ms``, at their next check, so a stream that sent it would be committed and
    then lost within the hour.
    """
    if retention is not None and now - stamp > retention - RETENTION_MARGIN_MS:
        raise FluxError(
            FLX_3514,
            f"topic {topic!r}: the record of row {row} has less than an hour left of the topic's "
            f"retention.ms={retention}, so the brokers would delete it within the hour of the "
            "commit; set retention.ms=-1 on the topic, or choose another topic with "
            "--sink-opt topic.EXPOSE=NAME, or run a window nearer the present",
        )


def _warn_unreported(topic: str, info: TopicInfo) -> None:
    """Log a deleting topic that reports no retention value the sink can read: it is not held to
    one, so a cluster that hides them is shown and not refused."""
    names = ("retention.ms", "retention.bytes")
    missing = [n for n in names if _LONG.fullmatch(info.configs.get(n, "").strip()) is None]
    if missing and _deletes(info):
        LOGGER.warning(
            "topic %r reports no %s the sink can read, so it cannot check that the topic keeps "
            "the stream",
            topic,
            " or ".join(missing),
        )


def _option_receipt(
    shape: StreamShape, settings: "KafkaSettings", info: Optional[TopicInfo]
) -> Dict[str, Any]:
    """What a receipt says of the stream options, each only when its option is given.

    ``retention`` is the retention the topic holds the stream to, and whether it is the option's:
    a topic that deletes and keeps what the option sets (a resumed delivery may have made it).
    """
    configs = info.configs if info is not None else {}
    found: Dict[str, Any] = {}
    if settings.shape.compact.get(shape.expose_id, False):
        found["cleanupPolicy"] = configs.get("cleanup.policy", "compact")
    if settings.lineage_headers:
        found["lineageHeaders"] = True
    if settings.retention_ms != UNLIMITED:
        topic_ms = configs.get("retention.ms")
        found["retention"] = {
            "option": settings.retention_ms,
            "topicMs": topic_ms,
            "applied": not shape.compacted and topic_ms == str(settings.retention_ms),
        }
    return found


def _warn_one_partition(topic: str, info: Optional[TopicInfo], rows: int) -> None:
    """Log a stream of :data:`LARGE_STREAM_ROWS` rows or more sent to a topic of one partition."""
    if info is None or info.partitions != 1 or rows < LARGE_STREAM_ROWS:
        return
    LOGGER.warning(
        "topic %r has 1 partition for a stream of %d rows, so one consumer of a group reads "
        "all of it; a topic the sink creates takes --sink-opt partitions=N, and adding "
        "partitions to an existing topic moves keys to other partitions",
        topic,
        rows,
    )


# -- durability --------------------------------------------------------------------


def _durable(brokers: Optional[int]) -> bool:
    """Whether a cluster of *brokers* holds its topics to :data:`DURABLE_REPLICATION`."""
    return brokers is not None and brokers >= DURABLE_BROKERS


def _replication_factor(topic: str, wanted: Optional[int], brokers: Optional[int]) -> Optional[int]:
    """The replication factor to create *topic* with: ``replication-factor``, else three on a
    cluster of three brokers or more and the brokers' default on a smaller one.

    ``FLX-3504`` for a ``replication-factor`` below three on such a cluster, before the topic is
    created.
    """
    if not _durable(brokers):
        return wanted
    if wanted is None:
        return DURABLE_REPLICATION
    if wanted < DURABLE_REPLICATION:
        raise FluxError(
            FLX_3504,
            f"topic {topic!r}: replication-factor={wanted} on a cluster of {brokers} brokers keeps "
            f"fewer than {DURABLE_REPLICATION} copies of each record, so one failed broker can "
            f"lose a committed record; give at least {DURABLE_REPLICATION}, or leave the option "
            "out",
        )
    return wanted


def _refuse_weak_durability(topic: str, info: TopicInfo, brokers: Optional[int]) -> None:
    """``FLX-3514`` before anything is sent when a cluster of three brokers or more keeps the topic
    in fewer than three replicas, or acknowledges a commit with fewer than two in sync.

    Both are what the brokers report for the topic; one that reports neither is not held to them,
    and a cluster that hides them is logged and not refused.
    """
    if not _durable(brokers):
        return
    replicas = info.replication_factor
    value = info.configs.get("min.insync.replicas", "").strip()
    unread = [
        name
        for name, known in (
            ("replication", replicas is not None),
            ("min.insync.replicas", _LONG.fullmatch(value) is not None),
        )
        if not known
    ]
    if unread:
        LOGGER.warning(
            "topic %r reports no %s the sink can read, so it cannot check that the topic keeps "
            "its records on three replicas",
            topic,
            " or ".join(unread),
        )
    if replicas is not None and replicas < DURABLE_REPLICATION:
        raise FluxError(
            FLX_3514,
            f"topic {topic!r} keeps {replicas} replica{'' if replicas == 1 else 's'} of a "
            f"partition on a cluster of {brokers} brokers, so one failed broker can lose a "
            f"committed record; reassign its partitions to {DURABLE_REPLICATION} replicas, or "
            "choose another topic with --sink-opt topic.EXPOSE=NAME",
        )
    if _LONG.fullmatch(value) is not None and int(value) < DURABLE_MIN_INSYNC:
        raise FluxError(
            FLX_3514,
            f"topic {topic!r} has min.insync.replicas={int(value)} on a cluster of {brokers} "
            "brokers, so a commit can be acknowledged by one replica and lost with it; set "
            f"min.insync.replicas={DURABLE_MIN_INSYNC} on the topic, or choose another topic with "
            "--sink-opt topic.EXPOSE=NAME",
        )


class KafkaSink:
    """Writes one stream to one topic, exactly once.

    The three calls arrive as :class:`~flux_engine.api.emit.EmitSink` says: :meth:`open`, then
    :meth:`write` for each row, then :meth:`close`, which also runs when the run failed. A stream
    is delivered only when every row arrived and every record was acknowledged; otherwise its
    transaction is aborted and no receipt is made.
    """

    name: ClassVar[str] = "kafka"

    def __init__(
        self,
        owner: KafkaTarget,
        context: StreamContext,
        shape: StreamShape,
        grade: Pattern,
        credentials: Credentials,
    ) -> None:
        self.receipt: Optional[SinkReceipt] = None
        self._owner = owner
        self._settings = owner.settings
        self.context = context
        self.shape = shape
        self.grade = grade
        self._credentials = credentials
        self._paced = owner.settings.pace.paced
        self._order = "time" if self._paced else "stream"
        self._opened = False
        self._closed = False
        self._failed = False
        self._rows = 0
        self._seq = 0
        self._done = 0
        self._complete = False
        self._sent = 0
        self._skipped = 0
        self._transactions = 0
        self._txn_open = False
        self._txn_since = 0.0
        self._since_age = 0
        self._fingerprint = ""
        self._info: Optional[TopicInfo] = None
        self._times = TimeGuard(shape.topic, None, owner.clock)
        self._serialize: Optional[ValueSerializer] = None
        self._text = False
        self._producer: Optional[TxnProducer] = None
        self._builder: Optional[RecordBuilder] = None
        self._pending: List[Sequence[object]] = []
        self._batch_rows = BATCH_ROWS
        self._buffer: List[Tuple[KafkaRecord, Optional[bytes]]] = []
        self._buffered = 0

    # -- identity ---------------------------------------------------------------

    @property
    def transactional_id(self) -> str:
        """The producer's identity and the progress group: stable for the run, stream and topic."""
        return f"flux-sink.{self.context.run_id}.{self.context.slice_key}.{self.shape.topic}"

    @property
    def client_name(self) -> str:
        """What the clients of this run and slice call themselves to the brokers (``client.id``)."""
        return f"flux-sink.{self.context.run_id}.{self.context.slice_key}"

    # -- the EmitSink protocol --------------------------------------------------

    def open(self, header: EmitHeader) -> None:
        """Check the stream against its declarations, then the topic, the schema and the progress."""
        if self._opened:
            raise FluxError(FLX_3301, f"expose {header.expose_id!r}: sink already open")
        if self._closed:
            raise FluxError(FLX_3301, f"expose {header.expose_id!r}: sink is closed")
        self._opened = True
        try:
            self._open(header)
        except BaseException:
            # The deliver stage closes only a sink that opened, so one that failed to open lets go
            # of its producer and clients here. The failure that got here is the one shown.
            self._closed = True
            try:
                self._release()
            except Exception:  # noqa: BLE001
                LOGGER.debug("releasing a sink that failed to open failed", exc_info=False)
            raise

    def _open(self, header: EmitHeader) -> None:
        shape = self.shape
        if header.expose_id != self.context.expose_id:
            raise FluxError(
                FLX_3504,
                f"this kafka sink was set up for expose {self.context.expose_id!r} "
                f"and opened on {header.expose_id!r}",
            )
        if (
            tuple(header.columns) != shape.columns
            or tuple(header.types) != shape.types
            or header.contract_digest.value != shape.contract_digest
        ):
            raise FluxError(
                FLX_3504,
                f"expose {header.expose_id!r}: the stream's columns, types or contract digest "
                "are not the ones the bundle declares",
            )
        self._builder = RecordBuilder(
            shape,
            run_id=self.context.run_id,
            output_digest=self.context.output_digest.value,
            engine_version=_engine_version(),
            extra_headers=lineage_headers(shape) if self._settings.lineage_headers else (),
        )
        broker = self._owner.broker
        # A broker that can name its clients is told before it makes one (the fakes of the tests
        # and the benchmarks do not take a name).
        identify = getattr(broker, "identify", None)
        if callable(identify):
            identify(self.client_name)
        self._info, created = self._topic(broker)
        _warn_one_partition(shape.topic, self._info, self.context.rows)
        self._times = TimeGuard(shape.topic, self._info, self._owner.clock)
        self._serialize = self._serializer()
        # Without a registry a value is its compact JSON, which the builder writes itself.
        self._text = self._settings.registry is None
        self._fingerprint = self._settings_fingerprint()
        # The producer first: opening it fences an earlier producer of this id, so nothing it
        # commits can land after the progress below is read.
        self._producer = broker.transactional_producer(
            self.transactional_id,
            self.transactional_id,
            compression=self._settings.compression,
            paced=self._paced,
        )
        found = _read_progress(
            broker.progress(self.transactional_id, shape.topic), self.context.digest_hex
        )
        if found is not None:
            if found.settings != self._fingerprint:
                raise FluxError(
                    FLX_3504,
                    f"topic {shape.topic!r} holds a delivery of this stream made with other key "
                    "or value settings; deliver it to another topic (topic-prefix or "
                    f"topic.{shape.expose_id}), or delete the topic and the group "
                    f"{self.transactional_id!r}",
                )
            if not found.complete and found.order != self._order:
                raise FluxError(
                    FLX_3504,
                    f"topic {shape.topic!r} holds a delivery of this stream begun in "
                    f"{found.order} order and this one is in {self._order} order; resume it with "
                    "the pace it began with",
                )
            self._done, self._complete = found.records, found.complete
            if found.complete:
                self._skipped = found.records
        elif not created:
            # A topic this delivery created holds nothing to send twice, so only a topic that was
            # already there is held to the run's record: a cluster made again under the id it had
            # (a fixed CLUSTER_ID, a recreated compose cluster) is delivered to.
            self._refuse_lost_progress(broker)
        if self._complete:
            producer, self._producer = self._producer, None
            producer.close()
        elif not self._paced:
            self._look_ahead()

    def _look_ahead(self) -> None:
        """``FLX-3514`` before the first record when the topic would refuse any record still to send.

        Rows are not in event-time order, so a record that is too old can come after parts of
        the stream were committed. The event times are read once ahead of the stream when the
        topic has a limit and the caller can read the rows again. Each batch is checked again
        when it is sent, since time goes on meanwhile. A paced stream is held whole before it is
        sent, so :meth:`_send_paced` checks it there.
        """
        read = self.context.read_again
        if read is None or not self._times.limited:
            return
        assert self._builder is not None
        try:
            times = self._times
            for stamps, rows in self._builder.event_times(read(), self._done, fits=times.fits):
                times.check(stamps, rows)
        except FluxError as error:
            raise self._unsent(error) from None

    def _unsent(self, error: FluxError, when: str = "") -> FluxError:
        """*error*, met before the first record is sent, with what the topic holds of the stream:
        nothing, or what an earlier delivery committed. *when* says at what time it will be so."""
        held = (
            f"nothing more of this stream was sent, and the topic holds {self._done} of its "
            "records from an earlier delivery"
            if self._done
            else "nothing of this stream was sent"
        )
        return FluxError(error.code, f"{error.detail}{when}; {held}")

    def _refuse_lost_progress(self, broker: Broker) -> None:
        """``FLX-3514`` when the run's record says this stream reached this topic, whole or in
        part, and the brokers no longer hold its progress.

        The progress is a consumer group's committed offset, which the brokers drop after
        ``offsets.retention.minutes`` (7 days by default); sending the stream again then would
        duplicate what reached the topic. The record is the run's ``sink-receipts.json``: the
        stream's receipt (``StreamContext.delivered``), or the receipt of the stream so far that
        each commit keeps (``StreamContext.committed``).
        """
        shape = self.shape
        label = target_label(self.name, self._settings.target)
        cluster = broker.cluster_id()
        said = ""
        for entry in self.context.delivered:
            if self._reached(entry, cluster, label):
                said = f"this run's receipts say expose {shape.expose_id!r} was delivered to it"
                break
        else:
            for entry in self.context.committed:
                count = self._reached(entry, cluster, label)
                if count:
                    said = (
                        f"this run's sink-receipts.json says {count} "
                        f"record{'' if count == 1 else 's'} of expose {shape.expose_id!r} "
                        "were committed to it"
                    )
                    break
        if said:
            raise FluxError(
                FLX_3514,
                f"topic {shape.topic!r}: {said}, and the brokers no longer hold the stream's "
                "progress (it expires after offsets.retention.minutes, 7 days by default); "
                "sending the stream again would duplicate what reached the topic. To deliver it "
                "again on purpose, use another topic-prefix, or remove this stream's entry from "
                "sink-receipts.json",
            )

    def _reached(self, entry: Mapping[str, Any], cluster: Optional[str], label: str) -> int:
        """How many records *entry*, a receipt document, says reached this topic of this cluster.

        An entry of another sink or topic says nothing. When the entry and the brokers both name a
        cluster id, the entry is about this cluster when the ids are the same, however the target
        was written; when either names none, when it names the same target.
        """
        writer = entry.get("writer")
        if (
            entry.get("sink") != self.name
            or entry.get("table") != self.shape.topic
            or not isinstance(writer, Mapping)
        ):
            return 0
        then = writer.get("clusterId")
        if isinstance(then, str) and cluster is not None:
            if then != cluster:
                return 0
        elif entry.get("target") != label:
            return 0
        counts = [writer.get(name) for name in ("records", "skipped", "committed")]
        return sum(n for n in counts if isinstance(n, int) and not isinstance(n, bool) and n > 0)

    def write(self, row: Sequence[object]) -> None:
        """Take one rendered row. Its records are built with the rows around it, a batch at a
        time (:func:`rows_per_batch` of the batch's first row), and sent (unpaced) or kept for
        ``close`` (paced)."""
        if self._builder is None:
            raise FluxError(FLX_3301, "sink written to before open")
        if self._closed:
            raise FluxError(FLX_3301, f"expose {self.context.expose_id!r}: sink is closed")
        self._rows += 1
        if self._complete:
            return
        pending = self._pending
        if not pending:
            self._batch_rows = rows_per_batch(row)
        elif not len(pending) & _WIDTH_EVERY:
            # A stream can widen after its first row: look again, so a batch of what follows
            # stays within the bytes a batch is meant to hold.
            self._batch_rows = min(self._batch_rows, rows_per_batch(row))
        pending.append(row)
        if len(pending) >= self._batch_rows:
            self._take_pending()

    def _take_pending(self) -> None:
        """Build the records of the rows held since the last batch, then send or keep them.

        Nothing of a batch is sent before all of it is built, serialized and checked against the
        topic's time limits. When any of that refuses a row, the batch goes again a row at a
        time, as rows went before they were batched: the stream stops on the first refusal in
        row order, whichever check makes it, and the records before it are sent as they were.
        """
        rows, self._pending = self._pending, []
        if not rows:
            return
        first = self._rows - len(rows)
        try:
            try:
                ready = self._ready(rows, first)
            except Exception:  # noqa: BLE001 - a row at a time finds the refusal that comes first
                for offset, row in enumerate(rows):
                    self._dispatch(*self._ready([row], first + offset))
                return
            self._dispatch(*ready)
        except BaseException:
            self._failed = True
            raise

    def _ready(
        self, rows: Sequence[Sequence[object]], first: int
    ) -> Tuple[RecordBatch, List[Optional[bytes]], int]:
        """A batch's records, their values' bytes, and how many of them an earlier delivery
        committed; an unpaced batch's other records are checked against the topic's time limits.
        Nothing is sent."""
        builder, serialize = self._builder, self._serialize
        assert builder is not None and serialize is not None
        batch = builder.batch(rows, first, last=self.context.rows - 1, text=self._text)
        values: List[Optional[bytes]]
        if self._text:
            values = batch.values
        else:
            topic = self.shape.topic
            values = [
                None if body is None else serialize(body, topic=topic) for body in batch.values
            ]
        done = 0
        if not self._paced:
            done = min(max(self._done - self._seq, 0), len(values))
            self._times.check(batch.timestamps[done:], batch.rows[done:])
        return batch, values, done

    def _dispatch(self, batch: RecordBatch, values: List[Optional[bytes]], done: int) -> None:
        if self._paced:
            self._keep(batch, values)
        else:
            self._send_batch(batch, values, done)

    def _keep(self, batch: RecordBatch, values: Sequence[Optional[bytes]]) -> None:
        """Hold a paced stream's records until ``close``: their bytes, not the objects they came from."""
        for key, value, stamp, headers, row in zip(
            batch.keys, values, batch.timestamps, batch.headers, batch.rows, strict=True
        ):
            self._buffered += len(key) + (0 if value is None else len(value))
            if self._buffered > MAX_PACED_BUFFER:
                raise FluxError(
                    FLX_3504,
                    f"expose {self.shape.expose_id!r}: a paced stream is held in memory "
                    f"until its last row and this one is past {MAX_PACED_BUFFER} bytes of "
                    "keys and values; deliver it with pace=max",
                )
            self._buffer.append((KafkaRecord(key, None, stamp, headers, row, key), value))

    def _send_batch(self, batch: RecordBatch, values: Sequence[Optional[bytes]], done: int) -> None:
        """Send an unpaced batch but its first *done* records, which an earlier delivery committed.

        As record by record, the open transaction's age is checked (and it is committed when
        ``commit-every`` is due) before every ``_AGE_EVERY``-th record; the records between
        two checks are queued with one call.
        """
        count = len(values)
        at = done
        self._seq += at
        self._skipped += at
        if at == count:
            return
        keys, stamps, headers = batch.keys, batch.timestamps, batch.headers
        producer = self._producer
        assert producer is not None
        produce_many, topic = producer.produce_many, self.shape.topic
        while at < count:
            due = at + _AGE_EVERY - 1 - self._since_age
            stop = min(due, count)
            if stop > at:
                if not self._txn_open:
                    self._begin()
                produce_many(
                    topic, keys[at:stop], values[at:stop], stamps[at:stop], headers[at:stop]
                )
                sent = stop - at
                self._seq += sent
                self._sent += sent
                self._since_age += sent
                at = stop
            if at == due and at < count:
                position = self._seq
                self._seq += 1
                self._since_age = 0
                self._roll(position)
                self._send(keys[at], values[at], stamps[at], headers[at])
                at += 1

    def close(self) -> None:
        """Commit when the whole stream arrived and was acknowledged; abort otherwise."""
        if self._closed:
            return
        self._closed = True
        try:
            if not self._opened or self._builder is None:
                return
            if self._failed or self._rows != self.context.rows:
                self._abort()
                return
            try:
                if not self._complete:
                    self._take_pending()
                    if self._paced:
                        self._send_paced()
                    self._finish()
            except BaseException:
                self._abort()
                raise
            self.receipt = self._make_receipt()
        finally:
            self._release()

    # -- topic, schema -----------------------------------------------------------

    def _topic(self, broker: Broker) -> Tuple[TopicInfo, bool]:
        """The stream's topic, checked, and whether this delivery created it."""
        return checked_topic(broker, self._settings, self.shape)

    def _serializer(self) -> ValueSerializer:
        settings = self._settings
        if settings.registry is None:
            return plain_json(self.shape)
        access = RegistryAccess(
            url=settings.registry,
            auth=self._credentials.registry_auth,
            ca_location=settings.registry_ca_location,
            token=self._credentials.registry_token,
            certificate=(
                settings.registry_certificate.certificate if settings.registry_certificate else None
            ),
            key=settings.registry_certificate.key if settings.registry_certificate else None,
            key_password=self._credentials.registry_key_password,
            timeout=settings.timeout,
        )
        return self._owner.serdes.serializer(
            self.shape, value_format=settings.value_format, registry=access
        )

    # -- sending -----------------------------------------------------------------

    def _begin(self) -> None:
        assert self._producer is not None
        if not self._txn_open:
            self._producer.begin()
            self._txn_open = True
            self._txn_since = self._owner.clock.monotonic()

    def _send(
        self,
        key: bytes,
        value: Optional[bytes],
        stamp: int,
        headers: Sequence[Tuple[str, bytes]],
    ) -> None:
        producer = self._producer
        assert producer is not None
        if not self._txn_open:
            self._begin()
        producer.produce(self.shape.topic, key, value, stamp, headers)
        self._sent += 1

    def _roll(self, position: int) -> None:
        """Between records of an unpaced stream: commit when ``commit-every`` is due, or refuse
        a stream that is using up its one transaction."""
        if not self._txn_open:
            return
        every = self._settings.commit_every
        if every is None:
            self._require_time_left()
        elif self._owner.clock.monotonic() - self._txn_since >= every:
            self._commit(position, complete=False)

    def _require_time_left(self) -> None:
        """``FLX-3514`` when the open transaction has used up its share of ``transaction-timeout``."""
        limit = self._settings.transaction_timeout
        if self._owner.clock.monotonic() - self._txn_since >= _TRANSACTION_SHARE * limit:
            raise FluxError(
                FLX_3514,
                f"topic {self.shape.topic!r}: the stream did not fit in one transaction of "
                f"transaction-timeout={limit:g} s; raise transaction-timeout (and the brokers' "
                "transaction.max.timeout.ms), or pass commit-every=SECONDS to commit it as it goes",
            )

    def _commit(self, records: int, *, complete: bool) -> None:
        assert self._producer is not None
        if self._txn_open and not self._paced and self._settings.commit_every is None:
            self._require_time_left()
        self._begin()
        self._producer.commit(
            topic=self.shape.topic,
            records=records,
            metadata=_progress_text(
                records, self._order, complete, self.context.digest_hex, self._fingerprint
            ),
        )
        self._txn_open = False
        self._transactions += 1
        self._keep_committed(records, complete)

    def _keep_committed(self, records: int, complete: bool) -> None:
        """Hand the run a receipt of the stream so far, which outlives the brokers' progress."""
        keep = self.context.record_committed
        if keep is None:
            return
        writer: Dict[str, Any] = {
            "topic": self.shape.topic,
            "committed": records,
            "complete": complete,
            "order": self._order,
        }
        cluster = self._owner.broker.cluster_id()
        if cluster is not None:
            writer["clusterId"] = cluster
        keep(
            SinkReceipt(
                sink=self.name,
                run_id=self.context.run_id,
                expose_id=self.context.expose_id,
                output_digest=self.context.output_digest.value,
                rows=self.context.rows,
                target=self._settings.target,
                table=self.shape.topic,
                writer=writer,
            )
        )

    def _send_paced(self) -> None:
        records = [record for record, _ in self._buffer]
        order = time_order(records)
        scheduled = scheduled_times(records)
        clock = self._owner.clock
        remaining = order[self._done :]
        self._skipped += min(self._done, len(order))
        if not remaining:
            return
        # Every record is held already: check each at the time it will be sent, before the first wait.
        pace, start = self._settings.pace, scheduled[remaining[0]]
        now = self._times.wall_ms()
        for index in remaining:
            record, wait = records[index], pace.wait_ms(scheduled[index] - start)
            try:
                self._times.check_one(record.timestamp_ms, record.row, now + wait)
            except FluxError as error:
                late = wait > 0 and record.timestamp_ms > 0
                when = f" (as it will be when pace={pace.text} sends it)" if late else ""
                raise self._unsent(error, when) from None
        pacer = Pacer(pace, monotonic=clock.monotonic, sleep=clock.sleep)
        pacer.start(start)
        every = self._settings.commit_interval
        position = min(self._done, len(order))
        for index in remaining:
            record, value = self._buffer[index]
            due = scheduled[index]
            delay = pacer.delay(due)
            if self._txn_open and (delay > every or clock.monotonic() - self._txn_since >= every):
                self._commit(position, complete=False)
            pacer.wait(due)
            # A paced stream reads the wall clock for each record, since it waits between them.
            self._times.check_one(record.timestamp_ms, record.row, self._times.wall_ms())
            self._send(record.key, value, record.timestamp_ms, record.headers)
            position += 1

    def _finish(self) -> None:
        total = self._seq if not self._paced else len(self._buffer)
        self._commit(total, complete=True)

    def _abort(self) -> None:
        producer = self._producer
        if producer is not None and self._txn_open:
            self._txn_open = False
            try:
                producer.abort()
            except FluxError:
                # The producer is fenced or the brokers are gone: the transaction times out and
                # the next delivery's producer aborts it. The error that got us here is shown.
                pass

    def _release(self) -> None:
        producer, self._producer = self._producer, None
        try:
            if producer is not None:
                producer.close()
        finally:
            try:
                self._owner.broker.close()
            finally:
                self._owner.serdes.close()
        self._buffer = []
        self._buffered = 0
        self._pending = []

    def _settings_fingerprint(self) -> str:
        """See :func:`settings_fingerprint`."""
        return settings_fingerprint(self.shape, self._settings)

    # -- the receipt -------------------------------------------------------------

    def _receipt_grade(self) -> Pattern:
        """The grade the receipt records: the gate's, or the weaker of the run's and the profile's.

        The run's grade is read from files whoever runs the engine can rewrite; the profile's is
        worked out from the pinned profile itself. When there is one, the receipt never records
        more than the weaker of the two.
        """
        held = self.context.privacy_grade
        if held is None or held.profile_grade is None:
            return self.grade
        grades = [self.grade]
        for value in (held.grade, held.profile_grade):
            try:
                grades.append(Pattern(value))
            except ValueError:
                continue
        return weakest(grades)

    def _grade_source(self) -> str:
        """Where the receipt's grade comes from: ``profile`` when it was held to the grade worked out
        from the pinned profile the command was given, ``plan`` when it is the run's own record
        alone, which whoever runs the engine can rewrite."""
        held = self.context.privacy_grade
        return "profile" if held is not None and held.profile_grade is not None else "plan"

    def _make_receipt(self) -> SinkReceipt:
        shape, settings = self.shape, self._settings
        writer: Dict[str, Any] = {
            "topic": shape.topic,
            "partitions": self._info.partitions if self._info else None,
            "shape": "debezium" if shape.envelope is not None else "row",
            "value": self._serialize.description if self._serialize else "json",
            "key": shape.key_format,
            "pace": settings.pace.text,
            "compression": settings.compression,
            "transactions": self._transactions,
            "records": self._sent,
            "skipped": self._skipped,
            "audience": settings.audience,
            "privacyGrade": self._receipt_grade().value,
            "gradeSource": self._grade_source(),
            "partitioner": "murmur2_random",
        }
        writer.update(_option_receipt(shape, settings, self._info))
        cluster = self._owner.broker.cluster_id()
        if cluster is not None:
            writer["clusterId"] = cluster
        held = self.context.privacy_grade
        if held is not None and held.profile_grade is not None:
            # The grade worked out from the pinned profile the command was given; an external
            # audience is held to this one.
            writer["profileGrade"] = held.profile_grade
        writer.update(self._owner.broker.versions())
        return SinkReceipt(
            sink=self.name,
            run_id=self.context.run_id,
            expose_id=self.context.expose_id,
            output_digest=self.context.output_digest.value,
            rows=self.context.rows,
            target=settings.target,
            table=shape.topic,
            writer=writer,
        )


def _engine_version() -> str:
    import flux_engine

    return str(flux_engine.__version__)


def target(target: str, options: Mapping[str, str]) -> KafkaTarget:
    """The ``kafka`` sink's factory: ``--sink kafka:HOST:PORT[,...]`` and its options.

    Every option is checked here, before the run, and nothing is read from the environment or
    contacted: ``confluent-kafka`` is required (``FLX-3501`` when the ``[kafka]`` extra is not
    installed), and the credentials the ``-env`` options name are read when a stream starts.
    """
    settings = KafkaSettings.parse(target, options)
    require("confluent_kafka", extra="kafka", feature="the Kafka sink")

    def known() -> List[Known]:
        return known_strings_of(settings)

    broker = ConfluentBroker(settings.client(), lambda: read_credentials(settings), known)
    return KafkaTarget(settings, broker=broker, serdes=ConfluentSerdes(known=known))
