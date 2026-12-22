# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""How the Kafka sink says who it is to the brokers and the registry (ADR 0038 section 12).

Four ways in, and a credential never an option: every secret is read from an environment
variable the option *names*, when a stream starts.

* SASL ``PLAIN`` and ``SCRAM-*`` with a user and a password (``sasl-username-env``,
  ``sasl-password-env``).
* SASL ``OAUTHBEARER``: librdkafka's own OIDC login (``sasl.oauthbearer.method=oidc``), the OAuth 2.0
  client-credentials grant against the issuer's token endpoint (``oauth-*``). The client library
  fetches the token, refreshes it before it expires and sends it to the brokers.
* Mutual TLS to the brokers (``mtls-certificate-location``, ``mtls-key-location``,
  ``mtls-key-password-env``).
* A bearer token (``registry-token-env``) and a client certificate (``registry-certificate-location``,
  ``registry-key-location``, ``registry-key-password-env``) for the schema registry.

Where each is allowed follows one rule: a secret goes only over TLS. A bearer token is worse than
a password, since anyone who sees it can replay it, so ``OAUTHBEARER`` has no exception for this
machine, and the issuer's endpoint and a registry that gets a token are ``https`` URLs.

The settings are checked here, without the network or the files (a file is looked at when a stream
starts, :func:`require_files`); :func:`auth_conf` turns them into the settings librdkafka takes.

Prior art: librdkafka's CONFIGURATION.md (``sasl.oauthbearer.*``, ``https.ca.location``,
``ssl.certificate.location``, ``ssl.key.*``; BSD-2-Clause) and KIP-768 (the OIDC login the Java
client and the brokers share; Apache-2.0), KIP-887's ``EnvVarConfigProvider`` for secrets that come
from the environment.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from flux_engine.core.errors import FluxError
from flux_engine.sinks._options import text_option
from flux_engine.sinks.errors import FLX_3504

if TYPE_CHECKING:
    from flux_engine.sinks._kafka_broker import ClientSettings, Credentials

__all__ = [
    "AUTH_OPTIONS",
    "OAUTHBEARER",
    "SASL_MECHANISMS",
    "SCRAM_MECHANISMS",
    "SECURITY_PROTOCOLS",
    "ClientCertificate",
    "Connection",
    "OAuth",
    "RegistryAuth",
    "auth_conf",
    "bearer_token",
    "check_private_key",
    "clean_url",
    "parse_connection",
    "parse_registry_auth",
    "require_files",
]

OAUTHBEARER = "OAUTHBEARER"
SCRAM_MECHANISMS: Tuple[str, ...] = ("SCRAM-SHA-256", "SCRAM-SHA-512")
SASL_MECHANISMS: Tuple[str, ...] = ("PLAIN", *SCRAM_MECHANISMS, OAUTHBEARER)
SECURITY_PROTOCOLS: Tuple[str, ...] = ("PLAINTEXT", "SSL", "SASL_PLAINTEXT", "SASL_SSL")

#: The options this module reads, besides the ones of the user and the password.
AUTH_OPTIONS: Tuple[str, ...] = (
    "mtls-certificate-location",
    "mtls-key-location",
    "mtls-key-password-env",
    "oauth-ca-location",
    "oauth-client-id-env",
    "oauth-client-secret-env",
    "oauth-endpoint",
    "oauth-scope",
    "registry-certificate-location",
    "registry-key-location",
    "registry-key-password-env",
    "registry-token-env",
)
_OAUTH_OPTIONS = tuple(name for name in AUTH_OPTIONS if name.startswith("oauth-"))

#: An OAuth scope: names of letters, digits and ``. _ : / -`` joined by single spaces. The client
#: library puts the scope into the form of the token request as it is given, so a character that a
#: form gives a meaning (``&``, ``=``, ``%``, ``+``) is not allowed in a name, and a space is sent
#: as ``%20``.
_SCOPE = re.compile(r"[A-Za-z0-9._:/-]+( [A-Za-z0-9._:/-]+)*")
#: A bearer token's characters (RFC 6750 2.1): a JWT and an opaque token both fit.
_BEARER = re.compile(r"[A-Za-z0-9\-._~+/]+=*")


@dataclass(frozen=True)
class OAuth:
    """The issuer's side of ``OAUTHBEARER``: what the client asks, and where. No secret: the two
    environment variables the client's id and secret come from are named."""

    client_id_env: str
    client_secret_env: str
    endpoint: str
    scope: Optional[str] = None
    ca_location: Optional[str] = None


@dataclass(frozen=True)
class ClientCertificate:
    """A certificate and its private key, as files, and the variable the key's passphrase is in."""

    certificate: str
    key: str
    key_password_env: Optional[str] = None


@dataclass(frozen=True)
class Connection:
    """How the sink reaches the brokers: the protocol, the mechanism and what each needs."""

    security_protocol: str
    sasl_mechanism: Optional[str]
    sasl_username_env: Optional[str]
    sasl_password_env: Optional[str]
    ssl_ca_location: Optional[str]
    oauth: Optional[OAuth]
    mtls: Optional[ClientCertificate]


@dataclass(frozen=True)
class RegistryAuth:
    """How the sink reaches a registry with more than the basic credential."""

    token_env: Optional[str] = None
    certificate: Optional[ClientCertificate] = None


def _refuse(message: str) -> FluxError:
    return FluxError(FLX_3504, message)


def _named(options: Mapping[str, str], name: str) -> Optional[str]:
    """The option's text; an option that is there and empty is refused, so it is never ignored."""
    value = text_option(options, name)
    if value is not None and not value.strip():
        raise _refuse(f"the option {name} is empty")
    return value


def clean_url(value: str, schemes: Sequence[str]) -> bool:
    """Whether *value* is a URL of one of *schemes* that names a host and holds no user information,
    query, fragment or space, and a port in range."""
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme in schemes
        and bool(parts.hostname)
        and parts.username is None
        and parts.password is None
        and not parts.query
        and not parts.fragment
        and "?" not in value
        and "#" not in value
        and not any(char.isspace() or not char.isprintable() for char in value)
        and (port is None or 1 <= port <= 65535)
    )


def _https_url(name: str, value: str) -> str:
    if clean_url(value, ("https",)):
        return value
    raise _refuse(
        f"the option {name} is an https URL with no user information, query or fragment: the "
        "client's id and secret go to it, and they come from the environment"
    )


def parse_oauth(options: Mapping[str, str]) -> Optional[OAuth]:
    """The ``oauth-*`` options as :class:`OAuth`; ``None`` when none is given."""
    given = {name: _named(options, name) for name in _OAUTH_OPTIONS}
    if all(value is None for value in given.values()):
        return None
    missing = [
        name
        for name in ("oauth-client-id-env", "oauth-client-secret-env", "oauth-endpoint")
        if given[name] is None
    ]
    if missing:
        raise _refuse(
            "the oauth-* options are given together, with sasl-mechanism=OAUTHBEARER; "
            f"{', '.join(missing)} is not given"
        )
    scope = given["oauth-scope"]
    if scope is not None and not _SCOPE.fullmatch(scope):
        raise _refuse(
            "the option oauth-scope is scope names separated by single spaces, each of letters, "
            "digits and . _ : / -"
        )
    endpoint = given["oauth-endpoint"]
    client_id, client_secret = given["oauth-client-id-env"], given["oauth-client-secret-env"]
    assert endpoint is not None and client_id is not None and client_secret is not None
    return OAuth(
        client_id_env=client_id,
        client_secret_env=client_secret,
        endpoint=_https_url("oauth-endpoint", endpoint),
        scope=scope,
        ca_location=given["oauth-ca-location"],
    )


def _certificate(options: Mapping[str, str], prefix: str) -> Optional[ClientCertificate]:
    """The ``PREFIX-certificate-location``, ``PREFIX-key-location`` and ``PREFIX-key-password-env``."""
    names = (
        f"{prefix}-certificate-location",
        f"{prefix}-key-location",
        f"{prefix}-key-password-env",
    )
    certificate, key, password_env = (_named(options, name) for name in names)
    if certificate is None and key is None and password_env is None:
        return None
    if certificate is None or key is None:
        raise _refuse(f"the options {names[0]} and {names[1]} are given together or not at all")
    return ClientCertificate(certificate=certificate, key=key, key_password_env=password_env)


def parse_connection(
    options: Mapping[str, str], hosts: Sequence[str], *, is_loopback: Callable[[str], bool]
) -> Connection:
    """The connection the options of the brokers name; ``FLX-3504`` for any that cannot be used.

    *is_loopback* judges a host of the target: a password goes over ``SASL_PLAINTEXT`` only to
    brokers on this machine.
    """
    user_env = text_option(options, "sasl-username-env")
    password_env = text_option(options, "sasl-password-env")
    if (user_env is None) != (password_env is None):
        raise _refuse("sasl-username-env and sasl-password-env are given together or not at all")
    protocol = text_option(options, "security-protocol")
    mechanism = text_option(options, "sasl-mechanism")
    ssl_ca = text_option(options, "ssl-ca-location")
    if protocol is not None and protocol not in SECURITY_PROTOCOLS:
        raise _refuse(f"the option security-protocol takes one of {', '.join(SECURITY_PROTOCOLS)}")
    oauth = parse_oauth(options)
    mtls = _certificate(options, "mtls")
    password_login = user_env is not None
    if mechanism == OAUTHBEARER:
        if password_login:
            raise _refuse(
                "OAUTHBEARER takes the oauth-* options, not sasl-username-env and sasl-password-env"
            )
        if oauth is None:
            raise _refuse(
                "sasl-mechanism=OAUTHBEARER needs oauth-client-id-env, oauth-client-secret-env "
                "and oauth-endpoint"
            )
    elif oauth is not None:
        raise _refuse("the oauth-* options need sasl-mechanism=OAUTHBEARER, written in capitals")
    sasl = password_login or mechanism == OAUTHBEARER
    if protocol is None:
        protocol = "SASL_SSL" if sasl else ("SSL" if mtls is not None else "PLAINTEXT")
    if mechanism == OAUTHBEARER and protocol != "SASL_SSL":
        raise _refuse(
            "OAUTHBEARER sends a bearer token that anyone who sees it can replay, so it needs "
            "security-protocol=SASL_SSL, on this machine too"
        )
    if sasl and not protocol.startswith("SASL_"):
        raise _refuse(
            "sasl credentials need security-protocol SASL_SSL (or SASL_PLAINTEXT on this machine)"
        )
    if not sasl and protocol.startswith("SASL_"):
        raise _refuse(
            f"security-protocol {protocol} needs sasl-username-env and sasl-password-env, or "
            "sasl-mechanism=OAUTHBEARER with the oauth-* options"
        )
    if password_login and protocol != "SASL_SSL" and not all(is_loopback(host) for host in hosts):
        raise _refuse(
            "a credential goes only over TLS: use security-protocol SASL_SSL, or point the "
            "target at this machine"
        )
    if (
        password_login
        and protocol == "SASL_PLAINTEXT"
        and (mechanism or "PLAIN") not in SCRAM_MECHANISMS
    ):
        raise _refuse(
            "PLAIN sends the password itself, so over SASL_PLAINTEXT use "
            "sasl-mechanism=SCRAM-SHA-256 or SCRAM-SHA-512, or security-protocol=SASL_SSL"
        )
    if mechanism is not None and not sasl:
        raise _refuse(
            "the option sasl-mechanism needs the sasl-*-env options or the oauth-* options"
        )
    if mechanism is not None and mechanism not in SASL_MECHANISMS:
        raise _refuse(f"the option sasl-mechanism takes one of {', '.join(SASL_MECHANISMS)}")
    if ssl_ca is not None and protocol not in ("SSL", "SASL_SSL"):
        raise _refuse("the option ssl-ca-location needs a TLS security-protocol")
    if mtls is not None and protocol not in ("SSL", "SASL_SSL"):
        raise _refuse("the mtls-* options need a TLS security-protocol (SSL or SASL_SSL)")
    return Connection(
        security_protocol=protocol,
        sasl_mechanism=(mechanism or "PLAIN") if sasl else None,
        sasl_username_env=user_env,
        sasl_password_env=password_env,
        ssl_ca_location=ssl_ca,
        oauth=oauth,
        mtls=mtls,
    )


def parse_registry_auth(
    options: Mapping[str, str], registry_urls: Sequence[str], *, has_basic: bool
) -> RegistryAuth:
    """The bearer token and the client certificate of the registry; ``FLX-3504`` for any misuse.

    Both need a registry, and each travels only to ``https`` ones: the registry client follows the
    environment's proxies (``HTTP_PROXY``, ``ALL_PROXY``), which would see a token in clear.
    """
    token_env = _named(options, "registry-token-env")
    certificate = _certificate(options, "registry")
    if token_env is None and certificate is None:
        return RegistryAuth()
    if not registry_urls:
        raise _refuse(
            "the options registry-token-env and registry-*-location need --sink-opt registry=URL"
        )
    if token_env is not None and has_basic:
        raise _refuse("registry-token-env and registry-auth-env are two ways in: give one")
    if not all(urlsplit(url).scheme == "https" for url in registry_urls):
        raise _refuse(
            "registry-token-env and the registry certificate need every registry URL to be https: "
            "a token is sent with every request, and through any proxy the environment names "
            "(HTTP_PROXY, ALL_PROXY), even for a registry on this machine"
        )
    return RegistryAuth(token_env=token_env, certificate=certificate)


def require_files(files: Mapping[str, Optional[str]], *, directories: Sequence[str] = ()) -> None:
    """``FLX-3504`` naming the option of each file that is not a readable file; never a path.

    An option of *directories* may name a directory instead (a directory of authorities).
    """
    for option, path in files.items():
        if path is None:
            continue
        try:
            location = Path(path)
            if option in directories and location.is_dir():
                continue
            readable = location.is_file()
            if readable:
                with location.open("rb"):
                    pass
        except OSError:
            readable = False
        if not readable:
            raise _refuse(f"the option {option} names no readable file")


def check_private_key(
    option: str, path: str, passphrase: Optional[str], passphrase_option: str
) -> None:
    """``FLX-3504`` naming *option* when the private key at *path* cannot be loaded; never the path.

    The key is read here so that a missing or wrong passphrase is told as such before a client is
    built: the registry client would ask for it at the terminal, and librdkafka answers with a bare
    library error. A passphrase for a key that has none is accepted, as the libraries accept it.
    """
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    try:
        data = Path(path).read_bytes()
    except OSError:
        raise _refuse(f"the option {option} names no readable file") from None
    secret = None if passphrase is None else passphrase.encode("utf-8")
    for attempt in ([secret, None] if secret is not None else [None]):
        try:
            load_pem_private_key(data, attempt)
            return
        except TypeError:
            if secret is None:
                raise _refuse(
                    f"the key the option {option} names is encrypted: give {passphrase_option}"
                ) from None
        except ValueError:
            continue
    raise _refuse(
        f"the key the option {option} names cannot be loaded: it is not a PEM private key, or "
        f"the passphrase {passphrase_option} names does not open it"
    )


def bearer_token(value: str, *, variable: str) -> str:
    """*value* when it is a bearer token (RFC 6750); ``FLX-3504`` naming the variable, never the value."""
    if _BEARER.fullmatch(value):
        return value
    raise _refuse(
        f"the environment variable {variable} holds something that is not a bearer token (letters, "
        "digits and - . _ ~ + / only, with no space or line break)"
    )


def auth_conf(client: "ClientSettings", credentials: "Credentials") -> Dict[str, Any]:
    """librdkafka's settings for what *client* and *credentials* name.

    ``sasl.oauthbearer.method=oidc`` makes the library itself ask the issuer's endpoint for a token
    with the client credentials grant, keep it and ask again before it expires. The library checks the
    issuer's certificate against ``https.ca.location`` (the system's authorities when none is given),
    and the brokers' against ``ssl.ca.location``; both checks stay at the library's default (on).
    """
    conf: Dict[str, Any] = {}
    if client.security_protocol:
        conf["security.protocol"] = client.security_protocol
    if client.sasl_mechanism:
        conf["sasl.mechanism"] = client.sasl_mechanism
    if credentials.sasl_username is not None and credentials.sasl_password is not None:
        conf["sasl.username"] = credentials.sasl_username
        conf["sasl.password"] = credentials.sasl_password
    oauth = client.oauth
    if oauth is not None:
        conf["sasl.oauthbearer.method"] = "oidc"
        conf["sasl.oauthbearer.token.endpoint.url"] = oauth.endpoint
        conf["sasl.oauthbearer.client.id"] = credentials.oauth_client_id
        conf["sasl.oauthbearer.client.secret"] = credentials.oauth_client_secret
        if oauth.scope:
            conf["sasl.oauthbearer.scope"] = oauth.scope.replace(" ", "%20")
        if oauth.ca_location:
            conf["https.ca.location"] = oauth.ca_location
    if client.ssl_ca_location:
        conf["ssl.ca.location"] = client.ssl_ca_location
    if client.mtls is not None:
        conf["ssl.certificate.location"] = client.mtls.certificate
        conf["ssl.key.location"] = client.mtls.key
        if credentials.mtls_key_password is not None:
            conf["ssl.key.password"] = credentials.mtls_key_password
    return conf
