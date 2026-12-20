# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A real broker that wants a token or a client certificate, for ``test_kafka_auth_integration.py``.

* :class:`Issuer`, a small OAuth 2.0 issuer in this process: an ``https`` token endpoint for the
  client credentials grant, and the JWKS file the broker checks a token's signature against.
* :class:`AuthBroker`, one Apache Kafka node (KRaft) with two client listeners: ``MTLS``, which
  wants a client certificate, and ``OIDC``, which is SASL_SSL with OAUTHBEARER (the broker side
  of KIP-768: ``OAuthBearerValidatorCallbackHandler`` and a JWKS file).
* :class:`TlsRegistry`, an ``https`` stand-in for a schema registry that answers only a request that
  carries the bearer token and a certificate the test authority signed.

The image is pinned by digest and everything runs on a Docker network of its own that is removed with
it. Nothing here touches a container, volume or network it did not start.
"""

from __future__ import annotations

import base64
import json
import socket
import ssl
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Tuple
from urllib.parse import parse_qs

from ._kafka_cluster import (
    CONTROLLER_PORT,
    HEAP,
    INTERNAL_PORT,
    Authority,
    SingleNode,
    _cluster_id,
    free_port,
    group_coordinator_answers,
    issue_certificate,
    wait_for,
)

AUDIENCE = "flux-sink-test"
#: The name the brokers expect in a token's ``iss`` claim; it is a name, never fetched.
ISSUER_NAME = "https://issuer.example.org"
CLIENT_ID = "flux-sink-client"
KEY_PASSPHRASE = "pass-" + uuid.uuid4().hex[:12]


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


class _Handler(BaseHTTPRequestHandler):
    server: "_Server"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the base class's name
        return

    def do_POST(self) -> None:  # noqa: N802 - the base class's name
        issuer = self.server.issuer
        length = int(self.headers.get("Content-Length", "0"))
        form = parse_qs(self.rfile.read(length).decode("utf-8"))
        client_id = secret = ""
        header = self.headers.get("Authorization", "")
        if header.startswith("Basic "):
            from urllib.parse import unquote_plus

            decoded = base64.b64decode(header[6:]).decode("utf-8")
            client_id, _, secret = (unquote_plus(part) for part in decoded.partition(":"))
        scope = " ".join(form.get("scope", []))
        grant = (form.get("grant_type") or [""])[0]
        accepted = (
            self.path == "/token"
            and grant == "client_credentials"
            and client_id == issuer.client_id
            and secret == issuer.client_secret
        )
        issuer.requests.append({"client_id": client_id, "scope": scope, "accepted": accepted})
        if accepted:
            body = {
                "access_token": issuer.mint(client_id, scope),
                "token_type": "Bearer",
                "expires_in": issuer.lifetime,
            }
            status = 200
        else:
            body, status = {"error": "invalid_client"}, 401
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class _TlsServer(ThreadingHTTPServer):
    """An HTTP server that wraps each connection it accepts, one thread to a connection.

    The handshake is the handler thread's first read, so a client that connects and says nothing
    holds up its own thread and not the accept loop or the shutdown.
    """

    daemon_threads = True
    context: ssl.SSLContext

    def get_request(self) -> Tuple[Any, Any]:
        raw, address = super().get_request()
        raw.settimeout(15)
        return (
            self.context.wrap_socket(raw, server_side=True, do_handshake_on_connect=False),
            address,
        )


class _Server(_TlsServer):
    def __init__(self, address: Tuple[str, int], handler: Any, issuer: "Issuer") -> None:
        super().__init__(address, handler)
        self.issuer = issuer


def distinct_ports(count: int) -> List[int]:
    """*count* free loopback ports, none the same: every socket stays open until all are drawn."""
    sockets = [socket.socket() for _ in range(count)]
    try:
        for held in sockets:
            held.bind(("127.0.0.1", 0))
        return [int(held.getsockname()[1]) for held in sockets]
    finally:
        for held in sockets:
            held.close()


class Issuer:
    """An OAuth 2.0 issuer that signs RS256 tokens; its public key is a JWKS file for the brokers."""

    def __init__(self, authority: Authority, *, lifetime: int = 300) -> None:
        from cryptography.hazmat.primitives.asymmetric import rsa

        self.authority = authority
        self.lifetime = lifetime
        self.client_id = CLIENT_ID
        self.client_secret = "secret-" + uuid.uuid4().hex
        self.requests: List[Dict[str, Any]] = []
        self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        numbers = self._key.public_key().public_numbers()
        jwks = {
            "keys": [
                {
                    "kty": "RSA",
                    "kid": "k1",
                    "use": "sig",
                    "alg": "RS256",
                    "n": _b64url(numbers.n.to_bytes((numbers.n.bit_length() + 7) // 8, "big")),
                    "e": _b64url(numbers.e.to_bytes((numbers.e.bit_length() + 7) // 8, "big")),
                }
            ]
        }
        self.jwks_file = authority.directory / f"jwks-{uuid.uuid4().hex[:6]}.json"
        self.jwks_file.write_text(json.dumps(jwks), encoding="utf-8")
        self.jwks_file.chmod(0o644)
        self.port = free_port()
        self.endpoint = f"https://127.0.0.1:{self.port}/token"
        certificate, key = issue_certificate(authority, f"issuer-{uuid.uuid4().hex[:6]}")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(certificate), str(key))
        self._server = _Server(("127.0.0.1", self.port), _Handler, self)
        self._server.context = context
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def mint(self, subject: str, scope: str) -> str:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding

        now = int(time.time())
        header = {"alg": "RS256", "typ": "JWT", "kid": "k1"}
        claims = {
            "iss": ISSUER_NAME,
            "sub": subject,
            "aud": AUDIENCE,
            "iat": now,
            "exp": now + self.lifetime,
            "scope": scope,
        }
        signing_input = ".".join(
            _b64url(json.dumps(part, separators=(",", ":")).encode("utf-8"))
            for part in (header, claims)
        )
        signature = self._key.sign(
            signing_input.encode("ascii"), padding.PKCS1v15(), hashes.SHA256()
        )
        return f"{signing_input}.{_b64url(signature)}"

    def __enter__(self) -> "Issuer":
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._server.server_close()


class AuthBroker(SingleNode):
    """One KRaft node with a client-certificate listener and an OAUTHBEARER one."""

    def __init__(self, authority: Authority, issuer: Issuer) -> None:
        super().__init__("auth")
        self.authority = authority
        self.issuer = issuer
        self.mtls_port, self.oidc_port = distinct_ports(2)
        self.client_certificate, self.client_key = issue_certificate(
            authority, "client", client=True, passphrase=KEY_PASSPHRASE
        )

    @property
    def mtls_bootstrap(self) -> str:
        return f"127.0.0.1:{self.mtls_port}"

    @property
    def oidc_bootstrap(self) -> str:
        return f"127.0.0.1:{self.oidc_port}"

    @property
    def ca(self) -> Path:
        return self.authority.ca

    def mtls_conf(self) -> Dict[str, Any]:
        """librdkafka settings for a client of the client-certificate listener."""
        conf = self._base_conf(self.mtls_bootstrap, "SSL", self.ca)
        conf["ssl.certificate.location"] = str(self.client_certificate)
        conf["ssl.key.location"] = str(self.client_key)
        conf["ssl.key.password"] = KEY_PASSPHRASE
        return conf

    def __enter__(self) -> "AuthBroker":
        directory = self.authority.directory
        settings = {
            "KAFKA_NODE_ID": "1",
            "KAFKA_PROCESS_ROLES": "broker,controller",
            "CLUSTER_ID": _cluster_id(),
            "KAFKA_LISTENERS": (
                f"INTERNAL://:{INTERNAL_PORT},MTLS://:{self.mtls_port},"
                f"OIDC://:{self.oidc_port},CONTROLLER://:{CONTROLLER_PORT}"
            ),
            "KAFKA_ADVERTISED_LISTENERS": (
                f"INTERNAL://{self.name}:{INTERNAL_PORT},MTLS://127.0.0.1:{self.mtls_port},"
                f"OIDC://127.0.0.1:{self.oidc_port}"
            ),
            "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP": (
                "INTERNAL:PLAINTEXT,MTLS:SSL,OIDC:SASL_SSL,CONTROLLER:PLAINTEXT"
            ),
            "KAFKA_INTER_BROKER_LISTENER_NAME": "INTERNAL",
            "KAFKA_CONTROLLER_LISTENER_NAMES": "CONTROLLER",
            "KAFKA_CONTROLLER_QUORUM_VOTERS": f"1@{self.name}:{CONTROLLER_PORT}",
            "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR": "1",
            "KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR": "1",
            "KAFKA_TRANSACTION_STATE_LOG_MIN_ISR": "1",
            "KAFKA_NUM_PARTITIONS": "1",
            "KAFKA_AUTO_CREATE_TOPICS_ENABLE": "false",
            "KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS": "0",
            "KAFKA_SSL_KEYSTORE_TYPE": "PEM",
            "KAFKA_SSL_KEYSTORE_LOCATION": "/certs/server.pem",
            "KAFKA_SSL_TRUSTSTORE_TYPE": "PEM",
            "KAFKA_SSL_TRUSTSTORE_LOCATION": "/certs/ca.pem",
            "KAFKA_SSL_CLIENT_AUTH": "none",
            "KAFKA_LISTENER_NAME_MTLS_SSL_CLIENT_AUTH": "required",
            "KAFKA_LISTENER_NAME_OIDC_SASL_ENABLED_MECHANISMS": "OAUTHBEARER",
            "KAFKA_LISTENER_NAME_OIDC_OAUTHBEARER_SASL_JAAS_CONFIG": (
                "org.apache.kafka.common.security.oauthbearer.OAuthBearerLoginModule required;"
            ),
            "KAFKA_LISTENER_NAME_OIDC_OAUTHBEARER_SASL_SERVER_CALLBACK_HANDLER_CLASS": (
                "org.apache.kafka.common.security.oauthbearer.OAuthBearerValidatorCallbackHandler"
            ),
            "KAFKA_SASL_OAUTHBEARER_JWKS_ENDPOINT_URL": f"file:///certs/{self.issuer.jwks_file.name}",
            "KAFKA_SASL_OAUTHBEARER_EXPECTED_AUDIENCE": AUDIENCE,
            "KAFKA_SASL_OAUTHBEARER_EXPECTED_ISSUER": ISSUER_NAME,
            "KAFKA_OPTS": (
                "-Dorg.apache.kafka.sasl.oauthbearer.allowed.urls="
                f"file:///certs/{self.issuer.jwks_file.name}"
            ),
            "KAFKA_HEAP_OPTS": HEAP,
        }
        try:
            self._start(settings, [self.mtls_port, self.oidc_port], directory)
            wait_for(
                "the group coordinator", lambda: group_coordinator_answers(self.mtls_conf()), 120
            )
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self


class _RegistryHandler(BaseHTTPRequestHandler):
    server: "TlsRegistry"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the base class's name
        return

    def do_GET(self) -> None:  # noqa: N802 - the base class's name
        registry = self.server
        header = self.headers.get("Authorization", "")
        peer = self.connection.getpeercert() if hasattr(self.connection, "getpeercert") else None
        registry.seen.append(
            {"authorization": header, "certificate": bool(peer), "path": self.path}
        )
        if header != f"Bearer {registry.token}" or not peer:
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        payload = b"[]" if self.path.startswith("/subjects") else b"{}"
        self.send_response(200)
        self.send_header("Content-Type", "application/vnd.schemaregistry.v1+json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class TlsRegistry(_TlsServer):
    """An ``https`` registry that answers only a request with the token and a client certificate."""

    daemon_threads = True

    def __init__(self, authority: Authority, token: str) -> None:
        self.token = token
        self.seen: List[Dict[str, Any]] = []
        self.port = free_port()
        certificate, key = issue_certificate(authority, f"registry-{uuid.uuid4().hex[:6]}")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(certificate), str(key))
        context.verify_mode = ssl.CERT_OPTIONAL  # a request without a certificate is answered 401
        context.load_verify_locations(str(authority.ca))
        super().__init__(("127.0.0.1", self.port), _RegistryHandler)
        self.context = context
        self._thread = threading.Thread(target=self.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"https://127.0.0.1:{self.port}"

    def __enter__(self) -> "TlsRegistry":
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.shutdown()
        self.server_close()


__all__ = ("AuthBroker", "Issuer", "TlsRegistry", "KEY_PASSPHRASE")
