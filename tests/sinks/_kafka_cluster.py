# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Real Kafka clusters in Docker for the failure tests of the sink (ADR 0038).

Two fixtures for ``test_kafka_failures.py``, both started on a Docker network of their own and
removed with it when the ``with`` block ends or fails:

* :class:`BrokerCluster`, three Apache Kafka nodes (KRaft, each a broker and a controller) with
  every topic, the offsets and the transaction log at replication factor 3 and two in-sync
  replicas, and a Toxiproxy in front of each node's client listener, so the clients reach the
  cluster only through proxies a test can break. The nodes talk to each other on a listener of
  their own, which no fault touches. The layout follows Strimzi's multi-node KRaft test
  containers (Apache-2.0) and Toxiproxy's HTTP interface (MIT).
* :class:`SecureBroker`, one node whose client listener is SASL_SSL with SCRAM-SHA-512, and the
  certificate authority and server certificate it presents.

Images are pinned by digest. Nothing here touches a container, volume or network it did not start.
A run that is stopped before its ``with`` block ends is cleaned up after by
:mod:`tests.docker_leftovers`.
"""

from __future__ import annotations

import base64
import datetime as dt
import ipaddress
import json
import socket
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Type

from confluent_kafka import Consumer, TopicPartition
from confluent_kafka.admin import AdminClient

from tests.docker_leftovers import labels

KAFKA_IMAGE = (
    "apache/kafka:4.4.0@sha256:833b867a9585a141da455dc2b57431c65cbccb27f11c91f694444cca9f777e0f"
)
TOXIPROXY_IMAGE = (
    "ghcr.io/shopify/toxiproxy:2.13.0"
    "@sha256:5d3dae09bc185dcc5ff6cf43abf6062a4a720aff0c4306a471e773acdcd107aa"
)
#: The port each node serves its clients on inside its container; the proxy reaches it there.
CLIENT_PORT = 29092
#: Where the nodes and a tool run inside the cluster reach one another.
INTERNAL_PORT = 19092
CONTROLLER_PORT = 9093
HEAP = "-Xms128m -Xmx512m"


def docker_works() -> bool:
    """Whether a Docker daemon answers."""
    import shutil

    if shutil.which("docker") is None:
        return False
    try:
        probe = subprocess.run(["docker", "info"], capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return False
    return probe.returncode == 0


def free_port() -> int:
    with socket.socket() as handle:
        handle.bind(("127.0.0.1", 0))
        return int(handle.getsockname()[1])


def docker_remove(containers: Sequence[str], network: str) -> None:
    """Remove *containers* with their volumes, then *network*; what is not there is ignored."""
    for command in (["rm", "-f", "-v", *containers], ["network", "rm", network]):
        subprocess.run(["docker", *command], capture_output=True, timeout=120)


def docker(*args: str, timeout: int = 300) -> str:
    done = subprocess.run(
        ["docker", *args], check=True, capture_output=True, text=True, timeout=timeout
    )
    return done.stdout


def wait_for(what: str, ready: Callable[[], bool], seconds: float) -> None:
    """Poll *ready* once a second until it is true; a service that is starting refuses or resets."""
    deadline = time.monotonic() + seconds
    last: Optional[BaseException] = None
    while time.monotonic() < deadline:
        try:
            if ready():
                return
        except Exception as error:  # noqa: BLE001
            last = error
        time.sleep(1)
    raise AssertionError(f"{what} did not become ready in {seconds:.0f} s (last error: {last!r})")


def _cluster_id() -> str:
    """A KRaft cluster id: a UUID as 22 characters of URL-safe base64."""
    return base64.urlsafe_b64encode(uuid.uuid4().bytes).decode("ascii").rstrip("=")


def group_coordinator_answers(conf: Mapping[str, Any]) -> bool:
    """Whether the offsets of a consumer group can be read.

    A new cluster builds its offsets topic when the first group asks, and until a coordinator is
    elected an offset read fails with ``NOT_COORDINATOR``. A fixture waits for the first answer, so
    a test starts on a cluster that behaves like one that has been up for a while.
    """
    consumer = Consumer({**conf, "group.id": "ready-probe", "enable.auto.commit": False})
    try:
        found = consumer.committed([TopicPartition("ready-probe", 0)], timeout=10)
    finally:
        consumer.close()
    return bool(found) and found[0].error is None


def coordinators(container: str, internal: str) -> Dict[str, int]:
    """The node that coordinates each transactional id the brokers know, by id.

    Asked with Kafka's own command in *container*, whose brokers answer at *internal*. An id the
    brokers have forgotten is not in it.
    """
    listing = docker(
        "exec", container, "/opt/kafka/bin/kafka-transactions.sh",
        "--bootstrap-server", internal, "list", timeout=60,
    )  # fmt: skip
    lines = [line.split() for line in listing.splitlines() if line.strip()]
    assert lines and lines[0][:2] == ["TransactionalId", "Coordinator"], listing
    return {line[0]: int(line[1]) for line in lines[1:]}


# -- Toxiproxy -------------------------------------------------------------------------------


@dataclass
class Toxiproxy:
    """The HTTP interface of one Toxiproxy: proxies, and the toxics on them."""

    api: str

    def _call(self, method: str, path: str, body: Optional[Mapping[str, Any]] = None) -> Any:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(
            f"{self.api}{path}",
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as reply:
                text = reply.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            raise AssertionError(
                f"toxiproxy {method} {path}: {error.code} {error.read()!r}"
            ) from None
        return json.loads(text) if text else None

    def version(self) -> str:
        with urllib.request.urlopen(f"{self.api}/version", timeout=3) as reply:
            return str(reply.read().decode("utf-8"))

    def proxy(self, name: str, listen: str, upstream: str) -> None:
        self._call("POST", "/proxies", {"name": name, "listen": listen, "upstream": upstream})

    def toxic(
        self,
        proxy: str,
        kind: str,
        *,
        stream: str = "downstream",
        attributes: Optional[Mapping[str, Any]] = None,
        name: Optional[str] = None,
    ) -> str:
        """Add a toxic of *kind* to *proxy*; the name it can be removed by."""
        name = name or f"{kind}-{stream}"
        self._call(
            "POST",
            f"/proxies/{proxy}/toxics",
            {
                "name": name,
                "type": kind,
                "stream": stream,
                "toxicity": 1.0,
                "attributes": dict(attributes or {}),
            },
        )
        return name

    def untoxic(self, proxy: str, name: str) -> None:
        self._call("DELETE", f"/proxies/{proxy}/toxics/{name}")

    def enable(self, proxy: str, enabled: bool) -> None:
        self._call("POST", f"/proxies/{proxy}", {"enabled": enabled})


# -- three brokers behind three proxies --------------------------------------------------------


class BrokerCluster:
    """Three KRaft nodes at replication factor 3 and two in-sync replicas, behind Toxiproxy."""

    def __init__(self, nodes: int = 3) -> None:
        tag = uuid.uuid4().hex[:10]
        self.nodes = nodes
        self.network = f"flux-sink-fail-net-{tag}"
        self.toxiproxy_name = f"flux-sink-fail-toxi-{tag}"
        self.names = {number: f"flux-sink-fail-k{number}-{tag}" for number in range(1, nodes + 1)}
        #: The port each node's proxy listens on, on this machine and in the Toxiproxy container.
        self.ports = {number: free_port() for number in self.names}
        self.api_port = free_port()
        self.toxiproxy: Optional[Toxiproxy] = None
        self._admin: Optional[AdminClient] = None
        self._uuid = _cluster_id()

    @property
    def bootstrap(self) -> str:
        return ",".join(f"127.0.0.1:{port}" for port in self.ports.values())

    @staticmethod
    def proxy_of(node: int) -> str:
        return f"node{node}"

    def __enter__(self) -> "BrokerCluster":
        try:
            docker("network", "create", *labels(), self.network)
            self._start_toxiproxy()
            for number in self.names:
                self._start_node(number)
            self.toxiproxy = Toxiproxy(f"http://127.0.0.1:{self.api_port}")
            wait_for("Toxiproxy", lambda: bool(self.toxiproxy and self.toxiproxy.version()), 60)
            for number, name in self.names.items():
                self.toxiproxy.proxy(
                    self.proxy_of(number),
                    f"0.0.0.0:{self.ports[number]}",
                    f"{name}:{CLIENT_PORT}",
                )
            self._admin = AdminClient({"bootstrap.servers": self.bootstrap, "log_level": 0})
            wait_for("the brokers", self._all_brokers_known, 180)
            wait_for(
                "the group coordinator",
                lambda: group_coordinator_answers(
                    {"bootstrap.servers": self.bootstrap, "log_level": 0}
                ),
                120,
            )
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(
        self,
        kind: Optional[Type[BaseException]],
        error: Optional[BaseException],
        trace: Optional[TracebackType],
    ) -> None:
        subprocess.run(
            ["docker", "rm", "-f", "-v", self.toxiproxy_name, *self.names.values()],
            capture_output=True,
        )
        subprocess.run(["docker", "network", "rm", self.network], capture_output=True)

    # -- start-up

    def _start_toxiproxy(self) -> None:
        publish: List[str] = []
        for port in self.ports.values():
            publish += ["-p", f"127.0.0.1:{port}:{port}"]
        docker(
            "run", "-d", *labels(), "--name", self.toxiproxy_name, "--network", self.network,
            "-p", f"127.0.0.1:{self.api_port}:8474", *publish, TOXIPROXY_IMAGE,
        )  # fmt: skip

    def _start_node(self, number: int) -> None:
        name = self.names[number]
        voters = ",".join(
            f"{other}@{other_name}:{CONTROLLER_PORT}" for other, other_name in self.names.items()
        )
        settings = {
            "KAFKA_NODE_ID": str(number),
            "KAFKA_PROCESS_ROLES": "broker,controller",
            "CLUSTER_ID": self._uuid,
            "KAFKA_LISTENERS": (
                f"INTERNAL://:{INTERNAL_PORT},CLIENT://:{CLIENT_PORT},CONTROLLER://:{CONTROLLER_PORT}"
            ),
            "KAFKA_ADVERTISED_LISTENERS": (
                f"INTERNAL://{name}:{INTERNAL_PORT},CLIENT://127.0.0.1:{self.ports[number]}"
            ),
            "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP": (
                "INTERNAL:PLAINTEXT,CLIENT:PLAINTEXT,CONTROLLER:PLAINTEXT"
            ),
            "KAFKA_INTER_BROKER_LISTENER_NAME": "INTERNAL",
            "KAFKA_CONTROLLER_LISTENER_NAMES": "CONTROLLER",
            "KAFKA_CONTROLLER_QUORUM_VOTERS": voters,
            "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR": str(self.nodes),
            "KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR": str(self.nodes),
            "KAFKA_TRANSACTION_STATE_LOG_MIN_ISR": "2",
            "KAFKA_DEFAULT_REPLICATION_FACTOR": str(self.nodes),
            "KAFKA_MIN_INSYNC_REPLICAS": "2",
            "KAFKA_NUM_PARTITIONS": "3",
            "KAFKA_AUTO_CREATE_TOPICS_ENABLE": "false",
            "KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS": "0",
            "KAFKA_HEAP_OPTS": HEAP,
        }
        flags: List[str] = []
        for key, value in settings.items():
            flags += ["-e", f"{key}={value}"]
        docker(
            "run", "-d", *labels(), "--name", name, "--network", self.network, *flags, KAFKA_IMAGE
        )

    def _all_brokers_known(self) -> bool:
        assert self._admin is not None
        metadata = self._admin.list_topics(timeout=3)
        return len(metadata.brokers) == self.nodes

    # -- what a test asks of the cluster

    def metadata(self, topic: str) -> Any:
        assert self._admin is not None
        return self._admin.list_topics(topic, timeout=10).topics[topic]

    def leaders(self, topic: str) -> Dict[int, int]:
        """The node that leads each partition of *topic*, by partition."""
        found = self.metadata(topic)
        return {number: partition.leader for number, partition in found.partitions.items()}

    def coordinator(self, transactional_id: str, *, asking: int) -> Optional[int]:
        """The node that coordinates *transactional_id*, as the node *asking* sees it."""
        name = self.names[asking]
        return coordinators(name, f"{name}:{INTERNAL_PORT}").get(transactional_id)

    def kill(self, node: int) -> None:
        """SIGKILL the node: its connections drop at once and it says nothing to the others."""
        docker("kill", self.names[node])

    def start(self, node: int) -> None:
        docker("start", self.names[node])

    def in_sync(self, topics: Sequence[str]) -> bool:
        """Whether every partition of *topics* has a leader and all its replicas in sync."""
        for topic in topics:
            found = self.metadata(topic)
            for partition in found.partitions.values():
                if partition.leader < 0 or len(partition.isrs) < self.nodes:
                    return False
        return True

    def heal(self, topics: Sequence[str], seconds: float = 180) -> None:
        """Start every stopped node and wait until *topics* are fully replicated again."""
        for number, name in self.names.items():
            state = docker("inspect", "-f", "{{.State.Running}}", name).strip()
            if state != "true":
                self.start(number)
        wait_for("the replicas to catch up", lambda: self.in_sync(topics), seconds)


# -- one broker with TLS and SCRAM -------------------------------------------------------------


def _authority_usage() -> Any:
    """The key usage of a certificate authority: it signs certificates."""
    from cryptography import x509

    return x509.KeyUsage(
        digital_signature=True,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=True,
        crl_sign=True,
        encipher_only=False,
        decipher_only=False,
    )


@dataclass
class Authority:
    """A throw-away certificate authority and the server certificate it signed."""

    directory: Path
    ca: Path = field(init=False)
    keystore: Path = field(init=False)
    _ca_key: Any = field(init=False, repr=False)
    _ca_cert: Any = field(init=False, repr=False)

    def __post_init__(self) -> None:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID

        self.directory.mkdir(parents=True, exist_ok=True)
        self.directory.chmod(0o755)  # the broker's user reads the mount
        now = dt.datetime.now(dt.timezone.utc)
        ca_key = ec.generate_private_key(ec.SECP256R1())
        ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "flux sink test authority")])
        ca_cert = (
            x509.CertificateBuilder()
            .subject_name(ca_name)
            .issuer_name(ca_name)
            .public_key(ca_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=2))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(_authority_usage(), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), False)
            .sign(ca_key, hashes.SHA256())
        )
        key = ec.generate_private_key(ec.SECP256R1())
        cert = (
            x509.CertificateBuilder()
            .subject_name(
                x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "flux sink test broker")])
            )
            .issuer_name(ca_name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=2))
            .add_extension(
                x509.SubjectAlternativeName(
                    [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
                ),
                critical=False,
            )
            .sign(ca_key, hashes.SHA256())
        )
        self._ca_key, self._ca_cert = ca_key, ca_cert
        pem = serialization.Encoding.PEM
        self.ca = self.directory / "ca.pem"
        self.ca.write_bytes(ca_cert.public_bytes(pem))
        # Kafka's PEM keystore: the PKCS#8 private key, then the certificate chain, in one file.
        self.keystore = self.directory / "server.pem"
        self.keystore.write_bytes(
            key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
            + cert.public_bytes(pem)
            + ca_cert.public_bytes(pem)
        )
        self.keystore.chmod(0o644)  # the broker's user reads it from a read-only mount


def issue_certificate(
    authority: "Authority", stem: str, *, client: bool = False, passphrase: Optional[str] = None
) -> Tuple[Path, Path]:
    """A certificate and its private key, signed by this authority, as ``STEM.pem`` and ``STEM-key.pem``.

    A client's is for client authentication, a server's for ``localhost`` and ``127.0.0.1``. The
    key is encrypted under *passphrase* when one is given.
    """
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = dt.datetime.now(dt.timezone.utc)
    key = ec.generate_private_key(ec.SECP256R1())
    builder = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"flux sink {stem}")]))
        .issuer_name(authority._ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=2))
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(authority._ca_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.ExtendedKeyUsage(
                [ExtendedKeyUsageOID.CLIENT_AUTH if client else ExtendedKeyUsageOID.SERVER_AUTH]
            ),
            critical=False,
        )
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
    )
    cert = builder.sign(authority._ca_key, hashes.SHA256())
    encryption: Any = (
        serialization.BestAvailableEncryption(passphrase.encode("utf-8"))
        if passphrase
        else serialization.NoEncryption()
    )
    pem = serialization.Encoding.PEM
    certificate_file = authority.directory / f"{stem}.pem"
    key_file = authority.directory / f"{stem}-key.pem"
    certificate_file.write_bytes(cert.public_bytes(pem))
    key_file.write_bytes(key.private_bytes(pem, serialization.PrivateFormat.PKCS8, encryption))
    for written in (certificate_file, key_file):
        written.chmod(0o644)  # a container's user reads a mounted file, a client reads its own
    return certificate_file, key_file


class SingleNode:
    """One KRaft node in Docker, on a network of its own that is removed with it."""

    def __init__(self, kind: str) -> None:
        tag = uuid.uuid4().hex[:10]
        self.network = f"flux-sink-{kind}-net-{tag}"
        self.name = f"flux-sink-{kind}-k-{tag}"

    def _start(self, settings: Mapping[str, str], ports: Sequence[int], mount: Path) -> None:
        """Start the node with *settings* as its environment, the *ports* published on the loopback
        and *mount* read-only at ``/certs``, and wait until the node answers."""
        flags: List[str] = []
        for key, value in settings.items():
            flags += ["-e", f"{key}={value}"]
        for port in ports:
            flags += ["-p", f"127.0.0.1:{port}:{port}"]
        docker("network", "create", *labels(), self.network)
        docker(
            "run", "-d", *labels(), "--name", self.name, "--network", self.network,
            "-v", f"{mount}:/certs:ro", *flags, KAFKA_IMAGE,
        )  # fmt: skip
        wait_for("the broker", self._ready, 180)

    def _ready(self) -> bool:
        probe = subprocess.run(
            [
                "docker", "exec", self.name, "/opt/kafka/bin/kafka-broker-api-versions.sh",
                "--bootstrap-server", f"{self.name}:{INTERNAL_PORT}",
            ],
            capture_output=True,
            timeout=60,
        )  # fmt: skip
        return probe.returncode == 0

    def __exit__(self, *_: object) -> None:
        docker_remove([self.name], self.network)

    def _base_conf(self, bootstrap: str, protocol: str, ca: Path) -> Dict[str, Any]:
        """The librdkafka settings every client of this node's TLS listeners has."""
        return {
            "bootstrap.servers": bootstrap,
            "security.protocol": protocol,
            "ssl.ca.location": str(ca),
            "log_level": 0,
        }


class SecureBroker(SingleNode):
    """One KRaft node whose client listener is SASL_SSL with SCRAM-SHA-512."""

    def __init__(self, directory: Path) -> None:
        super().__init__("tls")
        self.port = free_port()
        self.authority = Authority(directory)
        self.user = f"flux-{uuid.uuid4().hex[:8]}"
        self.password = uuid.uuid4().hex
        self._directory = directory

    @property
    def bootstrap(self) -> str:
        return f"127.0.0.1:{self.port}"

    @property
    def ca(self) -> Path:
        return self.authority.ca

    def __enter__(self) -> "SecureBroker":
        jaas = self._directory / "jaas.conf"
        jaas.write_text(
            "KafkaServer {\n  org.apache.kafka.common.security.scram.ScramLoginModule required;\n};\n",
            encoding="utf-8",
        )
        jaas.chmod(0o644)
        settings = {
            "KAFKA_NODE_ID": "1",
            "KAFKA_PROCESS_ROLES": "broker,controller",
            "CLUSTER_ID": _cluster_id(),
            "KAFKA_LISTENERS": (
                f"INTERNAL://:{INTERNAL_PORT},CLIENT://:{self.port},CONTROLLER://:{CONTROLLER_PORT}"
            ),
            "KAFKA_ADVERTISED_LISTENERS": (
                f"INTERNAL://{self.name}:{INTERNAL_PORT},CLIENT://127.0.0.1:{self.port}"
            ),
            "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP": (
                "INTERNAL:PLAINTEXT,CLIENT:SASL_SSL,CONTROLLER:PLAINTEXT"
            ),
            "KAFKA_INTER_BROKER_LISTENER_NAME": "INTERNAL",
            "KAFKA_CONTROLLER_LISTENER_NAMES": "CONTROLLER",
            "KAFKA_CONTROLLER_QUORUM_VOTERS": f"1@{self.name}:{CONTROLLER_PORT}",
            "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR": "1",
            "KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR": "1",
            "KAFKA_TRANSACTION_STATE_LOG_MIN_ISR": "1",
            "KAFKA_NUM_PARTITIONS": "3",
            "KAFKA_AUTO_CREATE_TOPICS_ENABLE": "false",
            "KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS": "0",
            "KAFKA_SASL_ENABLED_MECHANISMS": "SCRAM-SHA-512",
            "KAFKA_SSL_KEYSTORE_TYPE": "PEM",
            "KAFKA_SSL_KEYSTORE_LOCATION": "/certs/server.pem",
            "KAFKA_SSL_CLIENT_AUTH": "none",
            "KAFKA_OPTS": "-Djava.security.auth.login.config=/certs/jaas.conf",
            "KAFKA_HEAP_OPTS": HEAP,
        }
        try:
            self._start(settings, [self.port], self._directory)
            docker(
                "exec", self.name, "/opt/kafka/bin/kafka-configs.sh",
                "--bootstrap-server", f"{self.name}:{INTERNAL_PORT}", "--alter",
                "--add-config", f"SCRAM-SHA-512=[password={self.password}]",
                "--entity-type", "users", "--entity-name", self.user,
            )  # fmt: skip
            wait_for(
                "the group coordinator", lambda: group_coordinator_answers(self.client_conf()), 120
            )
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def client_conf(self, *, password: Optional[str] = None) -> Dict[str, Any]:
        """librdkafka settings for a client of the client listener."""
        return {
            **self._base_conf(self.bootstrap, "SASL_SSL", self.ca),
            "sasl.mechanism": "SCRAM-SHA-512",
            "sasl.username": self.user,
            "sasl.password": self.password if password is None else password,
        }

    def sink_options(self, user_env: str, password_env: str) -> Dict[str, str]:
        """The sink's own options for the same listener; the secrets come from the environment."""
        return {
            "security-protocol": "SASL_SSL",
            "sasl-mechanism": "SCRAM-SHA-512",
            "sasl-username-env": user_env,
            "sasl-password-env": password_env,
            "ssl-ca-location": str(self.ca),
        }


__all__: Tuple[str, ...] = (
    "Authority",
    "BrokerCluster",
    "SecureBroker",
    "SingleNode",
    "docker_remove",
    "issue_certificate",
    "Toxiproxy",
    "group_coordinator_answers",
    "docker",
    "docker_works",
    "free_port",
    "wait_for",
)
