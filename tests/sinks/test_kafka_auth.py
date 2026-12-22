# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""How the Kafka sink proves who it is: OAUTHBEARER, mutual TLS and the registry's bearer token.

Every secret is the value of an environment variable an option names, and goes only over TLS. These
tests cover the options (what is accepted and what is refused, each refusal ``FLX-3504``), the
settings handed to librdkafka and to the registry client, what an error shows of a secret, and the
addresses a login that must stay on this machine is given. The live tests, against a real broker
that wants a token or a client certificate, are in ``test_kafka_auth_integration.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Mapping, Tuple

import pytest

pytest.importorskip("confluent_kafka")

from flux_engine.core.credentials import credential_option  # noqa: E402
from flux_engine.core.errors import FluxError  # noqa: E402
from flux_engine.sinks import _kafka_broker  # noqa: E402
from flux_engine.sinks._kafka_auth import AUTH_OPTIONS  # noqa: E402
from flux_engine.sinks._kafka_broker import ConfluentBroker, Credentials  # noqa: E402
from flux_engine.sinks._kafka_serdes import ConfluentSerdes, RegistryAccess  # noqa: E402
from flux_engine.sinks.kafka import (  # noqa: E402
    OPTIONS,
    KafkaSettings,
    known_strings_of,
    read_credentials,
)

from ._kafka_auth_cluster import TlsRegistry  # noqa: E402
from ._kafka_cluster import Authority, issue_certificate  # noqa: E402

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _no_proxies(monkeypatch: pytest.MonkeyPatch) -> None:
    """The registry client follows the environment's proxies; a test of this machine's server does not."""
    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")


TARGET = "broker.example.org:9093"
ISSUER = "https://issuer.example.org/oauth2/token"
OIDC: Dict[str, str] = {
    "audience": "internal",
    "sasl-mechanism": "OAUTHBEARER",
    "oauth-client-id-env": "LIB_ID",
    "oauth-client-secret-env": "LIB_SECRET",
    "oauth-endpoint": ISSUER,
}
REGISTRY = {"audience": "internal", "registry": "https://registry.example.org"}
MTLS: Dict[str, str] = {
    "audience": "internal",
    "mtls-certificate-location": "/etc/lib/client.pem",
    "mtls-key-location": "/etc/lib/client-key.pem",
}


def _parse(options: Mapping[str, str], target: str = TARGET) -> KafkaSettings:
    return KafkaSettings.parse(target, options)


def _refused(options: Mapping[str, str], needle: str, target: str = TARGET) -> None:
    with pytest.raises(FluxError) as caught:
        _parse(options, target)
    assert caught.value.code.code == "FLX-3504", caught.value
    assert needle in str(caught.value), str(caught.value)


# -- the option names ---------------------------------------------------------------------------


def test_the_options_are_not_named_like_credentials() -> None:
    """A name a sink refuses for sounding like a secret (FLX-3508) would make the option unusable."""
    flagged = [name for name in AUTH_OPTIONS if credential_option(name)]
    assert flagged == []
    assert set(AUTH_OPTIONS) <= set(OPTIONS)


def _without(options: Mapping[str, str], *names: str) -> Dict[str, str]:
    return {key: value for key, value in options.items() if key not in names}


#: Each combination the options refuse: what it is, the options, the target, and a word the reason holds.
REFUSED: Dict[str, Tuple[Mapping[str, str], str, str]] = {
    "no client id": (_without(OIDC, "oauth-client-id-env"), TARGET, "oauth-client-id-env"),
    "no client secret": (
        _without(OIDC, "oauth-client-secret-env"),
        TARGET,
        "oauth-client-secret-env",
    ),
    "no endpoint": (_without(OIDC, "oauth-endpoint"), TARGET, "oauth-endpoint"),
    "the mechanism alone": (
        {"audience": "internal", "sasl-mechanism": "OAUTHBEARER"},
        TARGET,
        "oauth-client-id-env",
    ),
    "the oauth options alone": (
        _without(OIDC, "sasl-mechanism"),
        TARGET,
        "sasl-mechanism=OAUTHBEARER",
    ),
    "a token and a password": (
        {**OIDC, "sasl-username-env": "U", "sasl-password-env": "P"},
        TARGET,
        "not sasl-username-env",
    ),
    "an empty option": (
        {**OIDC, "oauth-client-id-env": ""},
        TARGET,
        "oauth-client-id-env is empty",
    ),
    "an empty registry token option": (
        {**REGISTRY, "registry-token-env": ""},
        TARGET,
        "registry-token-env is empty",
    ),
    "a certificate with no key": ({**MTLS, "mtls-key-location": ""}, TARGET, "empty"),
    "a key with no certificate": (_without(MTLS, "mtls-certificate-location"), TARGET, "together"),
    "a passphrase alone": (
        {"audience": "internal", "mtls-key-password-env": "LIB_PASS"},
        TARGET,
        "together",
    ),
    "a certificate over plaintext": ({**MTLS, "security-protocol": "PLAINTEXT"}, TARGET, "TLS"),
    "a registry token with no registry": (
        {"audience": "internal", "registry-token-env": "LIB_TOKEN"},
        TARGET,
        "registry=URL",
    ),
    "a registry token and a login": (
        {**REGISTRY, "registry-token-env": "T", "registry-auth-env": "A"},
        TARGET,
        "two ways in",
    ),
    "a registry certificate with no key": (
        {**REGISTRY, "registry-certificate-location": "/a"},
        TARGET,
        "together",
    ),
}
for _protocol in ("SASL_PLAINTEXT", "SSL", "PLAINTEXT"):
    for _target in (TARGET, "127.0.0.1:9092"):
        REFUSED[f"a token over {_protocol} to {_target}"] = (
            {**OIDC, "security-protocol": _protocol},
            _target,
            "SASL_SSL",
        )
for _endpoint in (
    "http://issuer.example.org/token",
    "https://user:pass@issuer.example.org/token",
    "https://issuer.example.org/token?scope=a",
    "https://issuer.example.org/token#a",
    "https://issuer.example.org:99999/token",
    "issuer.example.org/token",
    "https://",
    "https://issuer.example.org/to ken",
):
    REFUSED[f"the endpoint {_endpoint!r}"] = (
        {**OIDC, "oauth-endpoint": _endpoint},
        TARGET,
        "https URL",
    )
for _scope in (
    "",
    "  ",
    'a"b',
    "a  b",
    "a\\b",
    "a\nb",
    " a",
    "a ",
    "a&client_id=x",
    "a=b",
    "a%20b",
    "a+b",
):
    REFUSED[f"the scope {_scope!r}"] = ({**OIDC, "oauth-scope": _scope}, TARGET, "oauth-scope")
for _registry in ("http://registry.example.org", "https://a.example.org,http://b.example.org"):
    REFUSED[f"a registry token to {_registry}"] = (
        {"audience": "internal", "registry": _registry, "registry-token-env": "LIB_TOKEN"},
        TARGET,
        "every registry URL to be https",
    )
    REFUSED[f"a registry certificate to {_registry}"] = (
        {
            "audience": "internal",
            "registry": _registry,
            "registry-certificate-location": "/a",
            "registry-key-location": "/b",
        },
        TARGET,
        "every registry URL to be https",
    )
REFUSED["a certificate over SASL_PLAINTEXT"] = (
    {
        **MTLS,
        "security-protocol": "SASL_PLAINTEXT",
        "sasl-username-env": "U",
        "sasl-password-env": "P",
        "sasl-mechanism": "SCRAM-SHA-256",
    },
    "127.0.0.1:9092",
    "TLS",
)


def test_every_combination_the_options_refuse_is_refused_with_its_reason() -> None:
    """Each is ``FLX-3504``, says why, and names no value that was given."""
    for case, (options, target, needle) in REFUSED.items():
        try:
            _parse(options, target)
        except FluxError as error:
            assert error.code.code == "FLX-3504", case
            assert needle in str(error), (case, str(error))
        else:
            raise AssertionError(f"{case} was accepted")


# -- OAUTHBEARER ---------------------------------------------------------------------------------


def test_oauthbearer_logs_in_with_the_client_credentials_over_tls() -> None:
    settings = _parse({**OIDC, "oauth-scope": "kafka.write kafka.read", "oauth-ca-location": "/ca"})
    assert settings.security_protocol == "SASL_SSL"
    assert settings.sasl_mechanism == "OAUTHBEARER"
    assert settings.oauth is not None
    assert settings.oauth.endpoint == ISSUER
    assert settings.oauth.scope == "kafka.write kafka.read"
    assert not settings.uses_sasl  # no password goes anywhere
    assert settings.client().loopback_only is False


# -- mutual TLS ----------------------------------------------------------------------------------


def test_a_client_certificate_makes_the_default_protocol_tls() -> None:
    settings = _parse({**MTLS, "mtls-key-password-env": "LIB_PASS"})
    assert settings.security_protocol == "SSL"
    assert settings.mtls is not None and settings.mtls.key_password_env == "LIB_PASS"
    assert settings.sasl_mechanism is None


def test_a_client_certificate_goes_with_a_password_login_over_tls() -> None:
    settings = _parse(
        {
            **MTLS,
            "sasl-username-env": "U",
            "sasl-password-env": "P",
            "sasl-mechanism": "SCRAM-SHA-512",
        }
    )
    assert settings.security_protocol == "SASL_SSL" and settings.mtls is not None


def test_a_client_certificate_goes_with_oauthbearer() -> None:
    settings = _parse({**OIDC, **MTLS})
    assert settings.security_protocol == "SASL_SSL"
    assert settings.mtls is not None and settings.oauth is not None


# -- the registry's token and certificate --------------------------------------------------------


def test_a_registry_token_and_certificate_are_accepted_over_https() -> None:
    settings = _parse(
        {
            **REGISTRY,
            "registry-token-env": "LIB_TOKEN",
            "registry-certificate-location": "/etc/lib/r.pem",
            "registry-key-location": "/etc/lib/r-key.pem",
            "registry-key-password-env": "LIB_RPASS",
        }
    )
    assert settings.registry_token_env == "LIB_TOKEN"
    assert settings.registry_certificate is not None
    assert settings.registry_certificate.key_password_env == "LIB_RPASS"


# -- reading what the options name ---------------------------------------------------------------


def _pem_key() -> str:
    """An unencrypted PEM private key: what a file named as a key or a certificate holds in these tests."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")


def _files(tmp_path: Path, *names: str) -> List[str]:
    paths = []
    for name in names:
        path = tmp_path / name
        path.write_text(_pem_key(), encoding="utf-8")
        paths.append(str(path))
    return paths


def test_the_credentials_are_read_from_the_variables_the_options_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cert, key, ca = _files(tmp_path, "c.pem", "k.pem", "ca.pem")
    monkeypatch.setenv("LIB_ID", "client-one")
    monkeypatch.setenv("LIB_SECRET", "s3cr3t-value-one")
    monkeypatch.setenv("LIB_PASS", "passphrase-one")
    settings = _parse(
        {
            **OIDC,
            "oauth-ca-location": ca,
            "mtls-certificate-location": cert,
            "mtls-key-location": key,
            "mtls-key-password-env": "LIB_PASS",
        }
    )
    credentials = read_credentials(settings)
    assert credentials.oauth_client_id == "client-one"
    assert credentials.oauth_client_secret == "s3cr3t-value-one"
    assert credentials.mtls_key_password == "passphrase-one"
    assert credentials.sasl_password is None
    for secret in ("s3cr3t-value-one", "passphrase-one"):
        assert secret not in repr(credentials)


def test_an_option_that_names_no_variable_is_refused_when_the_credentials_are_read() -> None:
    """An empty ``-env`` option (an unset shell variable written into it) is a missing variable."""
    for options in (
        {**REGISTRY, "registry-auth-env": ""},
        {"audience": "internal", "sasl-username-env": "", "sasl-password-env": "LIB_PASSWORD"},
    ):
        try:
            read_credentials(_parse(options))
        except FluxError as error:
            assert error.code.code == "FLX-3504" and "is not set" in str(error), options
        else:
            raise AssertionError(f"{options} read no credential and raised nothing")


def test_a_missing_variable_is_reported_before_a_missing_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LIB_PASS", raising=False)
    settings = _parse(
        {
            **MTLS,
            "mtls-certificate-location": "/nowhere/client.pem",
            "mtls-key-location": "/nowhere/client-key.pem",
            "mtls-key-password-env": "LIB_PASS",
        }
    )
    try:
        read_credentials(settings)
    except FluxError as error:
        assert "LIB_PASS" in str(error) and "nowhere" not in str(error)
    else:
        raise AssertionError("a missing variable and a missing file raised nothing")


def test_the_issuers_authorities_may_be_a_directory_and_a_certificate_may_not(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LIB_ID", "client-one")
    monkeypatch.setenv("LIB_SECRET", "s3cr3t-value-one")
    (directory,) = (tmp_path / "authorities",)
    directory.mkdir()
    assert read_credentials(_parse({**OIDC, "oauth-ca-location": str(directory)})).oauth_client_id
    cert, key = _files(tmp_path, "c.pem", "k.pem")
    with pytest.raises(FluxError) as caught:
        read_credentials(
            _parse({**MTLS, "mtls-certificate-location": str(directory), "mtls-key-location": key})
        )
    assert "mtls-certificate-location" in str(caught.value)
    assert cert


def test_a_key_that_cannot_be_opened_is_told_before_a_client_is_built(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An encrypted key with no passphrase, a wrong one, and a file that is no key."""
    authority = Authority(tmp_path)
    certificate, key = issue_certificate(authority, "locked", client=True, passphrase="open-sesame")
    (junk,) = _files(tmp_path, "junk.pem")
    Path(junk).write_text("not a key", encoding="utf-8")
    options = {**MTLS, "mtls-certificate-location": str(certificate), "mtls-key-location": str(key)}
    reasons = {}
    for case, (given, variable) in {
        "no passphrase": (options, None),
        "wrong passphrase": ({**options, "mtls-key-password-env": "LIB_PASS"}, "wrong-one"),
        "not a key": ({**options, "mtls-key-location": junk}, None),
    }.items():
        if variable is not None:
            monkeypatch.setenv("LIB_PASS", variable)
        try:
            read_credentials(_parse(given))
        except FluxError as error:
            reasons[case] = str(error)
    assert set(reasons) == {"no passphrase", "wrong passphrase", "not a key"}
    assert "mtls-key-password-env" in reasons["no passphrase"]
    assert all("mtls-key-location" in text for text in reasons.values())
    assert all("wrong-one" not in text and "open-sesame" not in text for text in reasons.values())
    monkeypatch.setenv("LIB_PASS", "open-sesame")
    assert read_credentials(_parse({**options, "mtls-key-password-env": "LIB_PASS"}))


def test_a_failed_token_request_is_among_the_things_a_failure_says_and_is_scrubbed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The library reports a login that the issuer refused as a log line, not as an error."""
    monkeypatch.setenv("LIB_ID", "client-id-value-1")
    monkeypatch.setenv("LIB_SECRET", "client-secret-value-2")
    settings = _parse(OIDC)
    broker = ConfluentBroker(
        settings.client(),
        lambda: read_credentials(settings),
        lambda: known_strings_of(settings),
    )
    broker._conf()  # the broker joins the scrubbing of the library's log
    _kafka_broker.LOGGER.warning(
        "Failed to retrieve OIDC token from %s: HTTP 401, client client-secret-value-2 refused",
        ISSUER,
    )
    shown = str(broker._fail(RuntimeError("operation timed out"), "could not read the topic"))
    assert "OIDC" in shown and "operation timed out" in shown
    assert "client-secret-value-2" not in shown


def test_a_mechanism_written_in_lower_case_is_told_how_to_be_written() -> None:
    options = {**OIDC, "sasl-mechanism": "oauthbearer"}
    _refused(options, "written in capitals")


def test_a_missing_variable_is_named_and_a_missing_file_is_named_by_its_option(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("LIB_ID", raising=False)
    with pytest.raises(FluxError) as caught:
        read_credentials(_parse(OIDC))
    assert "LIB_ID" in str(caught.value)
    (key,) = _files(tmp_path, "k.pem")
    settings = _parse(
        {**MTLS, "mtls-certificate-location": str(tmp_path / "gone.pem"), "mtls-key-location": key}
    )
    with pytest.raises(FluxError) as caught:
        read_credentials(settings)
    assert "mtls-certificate-location" in str(caught.value)
    assert "gone.pem" not in str(caught.value)


@pytest.mark.parametrize("token", ["two words", "line\nbreak", "tab\there", 'quo"te', "é-token"])
def test_a_registry_token_is_one_run_of_token_characters(
    monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    """A space or a line break would end the header's value, or begin another header."""
    monkeypatch.setenv("LIB_TOKEN", token)
    settings = _parse({**REGISTRY, "registry-token-env": "LIB_TOKEN"})
    with pytest.raises(FluxError) as caught:
        read_credentials(settings)
    assert caught.value.code.code == "FLX-3504"
    assert "LIB_TOKEN" in str(caught.value) and token not in str(caught.value)


def test_a_jwt_is_a_bearer_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LIB_TOKEN", "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJhIn0.c2ln-_x~y+z/w==")
    settings = _parse({**REGISTRY, "registry-token-env": "LIB_TOKEN"})
    assert read_credentials(settings).registry_token is not None


def test_what_an_error_may_echo_of_every_secret_is_scrubbed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cert, key = _files(tmp_path, "c.pem", "k.pem")
    values = {
        "LIB_ID": "client-id-value",
        "LIB_SECRET": "client-secret-value",
        "LIB_PASS": "key-passphrase-value",
        "LIB_TOKEN": "registry-token-value",
        "LIB_RPASS": "registry-passphrase-value",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    settings = _parse(
        {
            **OIDC,
            "mtls-certificate-location": cert,
            "mtls-key-location": key,
            "mtls-key-password-env": "LIB_PASS",
            "registry": "https://registry.example.org",
            "registry-token-env": "LIB_TOKEN",
            "registry-certificate-location": cert,
            "registry-key-location": key,
            "registry-key-password-env": "LIB_RPASS",
        }
    )
    known = dict(item for item in known_strings_of(settings) if isinstance(item, tuple))
    for name, value in values.items():
        assert known.get(value) == f"${name}", name


def test_an_error_a_library_raises_shows_none_of_the_secrets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The sink builds the strings an error is scrubbed of from the settings; every secret is among them."""
    cert, key = _files(tmp_path, "c.pem", "k.pem")
    secrets = {
        "LIB_ID": "client-id-value-1",
        "LIB_SECRET": "client-secret-value-2",
        "LIB_PASS": "key-passphrase-value-3",
        "LIB_TOKEN": "registry-token-value-4",
        "LIB_RPASS": "registry-passphrase-value-5",
    }
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)
    settings = _parse(
        {
            **OIDC,
            "mtls-certificate-location": cert,
            "mtls-key-location": key,
            "mtls-key-password-env": "LIB_PASS",
            "registry": "https://registry.example.org",
            "registry-token-env": "LIB_TOKEN",
            "registry-certificate-location": cert,
            "registry-key-location": key,
            "registry-key-password-env": "LIB_RPASS",
        }
    )
    credentials = read_credentials(settings)
    broker = ConfluentBroker(
        settings.client(), lambda: credentials, lambda: known_strings_of(settings)
    )
    echoed = RuntimeError("login failed for " + " and ".join(secrets.values()))
    shown = str(broker._fail(echoed, "could not read the topic"))
    assert [value for value in secrets.values() if value in shown] == []
    assert [value for value in secrets.values() if value in repr(credentials)] == []


# -- what librdkafka is given --------------------------------------------------------------------


def _conf(settings: KafkaSettings, credentials: Credentials) -> Dict[str, Any]:
    broker = ConfluentBroker(settings.client(), lambda: credentials, lambda: [])
    return broker._conf()


def test_oauthbearer_is_the_librdkafka_oidc_login_with_the_issuers_certificate_checked() -> None:
    settings = _parse(
        {**OIDC, "oauth-scope": "kafka.write kafka.read", "oauth-ca-location": "/etc/lib/ca.pem"}
    )
    conf = _conf(settings, Credentials(oauth_client_id="ident", oauth_client_secret="shh"))
    assert conf["security.protocol"] == "SASL_SSL"
    assert conf["sasl.mechanism"] == "OAUTHBEARER"
    assert conf["sasl.oauthbearer.method"] == "oidc"
    assert conf["sasl.oauthbearer.token.endpoint.url"] == ISSUER
    assert conf["sasl.oauthbearer.client.id"] == "ident"
    assert conf["sasl.oauthbearer.client.secret"] == "shh"
    # the library puts the scope into a form as it is given, so a space is written as the form does
    assert conf["sasl.oauthbearer.scope"] == "kafka.write%20kafka.read"
    assert conf["https.ca.location"] == "/etc/lib/ca.pem"
    # nothing turns a certificate check off
    assert not any("verification" in key or "identification" in key for key in conf)
    assert "sasl.username" not in conf and "sasl.password" not in conf


def test_a_login_with_no_scope_or_authority_of_its_own_sets_neither() -> None:
    conf = _conf(_parse(OIDC), Credentials(oauth_client_id="a", oauth_client_secret="b"))
    assert "sasl.oauthbearer.scope" not in conf and "https.ca.location" not in conf


def test_a_client_certificate_is_the_librdkafka_pair_and_its_passphrase() -> None:
    settings = _parse({**MTLS, "ssl-ca-location": "/etc/lib/ca.pem", "mtls-key-password-env": "P"})
    conf = _conf(settings, Credentials(mtls_key_password="open-sesame"))
    assert conf["security.protocol"] == "SSL"
    assert conf["ssl.certificate.location"] == "/etc/lib/client.pem"
    assert conf["ssl.key.location"] == "/etc/lib/client-key.pem"
    assert conf["ssl.key.password"] == "open-sesame"
    assert conf["ssl.ca.location"] == "/etc/lib/ca.pem"
    assert "sasl.mechanism" not in conf


def test_a_key_without_a_passphrase_sets_none() -> None:
    assert "ssl.key.password" not in _conf(_parse(MTLS), Credentials())


# -- the registry client -------------------------------------------------------------------------


class _Recorded:
    """A stand-in for the registry client that keeps what it was built with."""

    built: List[Dict[str, Any]] = []

    def __init__(self, conf: Dict[str, Any]) -> None:
        _Recorded.built.append(conf)
        self._rest_client = type("Rest", (), {"session": type("Session", (), {"headers": {}})()})()


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> List[Dict[str, Any]]:
    import confluent_kafka.schema_registry as module

    _Recorded.built = []
    monkeypatch.setattr(module, "SchemaRegistryClient", _Recorded)
    return _Recorded.built


def _new_client(access: RegistryAccess) -> Any:
    return ConfluentSerdes()._new_client(access)


def test_the_registry_client_carries_a_bearer_token_on_every_request(
    recorded: List[Dict[str, Any]],
) -> None:
    client = _new_client(RegistryAccess(url="https://registry.example.org", token="tok-123"))
    assert client._rest_client.session.headers == {"Authorization": "Bearer tok-123"}
    assert recorded[0] == {"url": "https://registry.example.org", "timeout": 30.0}


def test_the_registry_client_gets_the_certificate_pair_and_passphrase(
    recorded: List[Dict[str, Any]],
) -> None:
    _new_client(
        RegistryAccess(
            url="https://registry.example.org",
            certificate="/etc/lib/r.pem",
            key="/etc/lib/r-key.pem",
            key_password="open-sesame",
            ca_location="/etc/lib/ca.pem",
        )
    )
    assert recorded[0]["ssl.certificate.location"] == "/etc/lib/r.pem"
    assert recorded[0]["ssl.key.location"] == "/etc/lib/r-key.pem"
    assert recorded[0]["ssl.key.password"] == "open-sesame"
    assert recorded[0]["ssl.ca.location"] == "/etc/lib/ca.pem"


def test_the_registry_login_and_token_secrets_are_not_in_the_access_repr() -> None:
    access = RegistryAccess(
        url="https://registry.example.org", auth="u:p", token="tok-123", key_password="pass-123"
    )
    for secret in ("u:p", "tok-123", "pass-123"):
        assert secret not in repr(access)


def test_a_client_that_cannot_carry_a_token_is_refused_and_not_used_without_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import confluent_kafka.schema_registry as module

    class Bare:
        def __init__(self, conf: Dict[str, Any]) -> None:
            pass

    monkeypatch.setattr(module, "SchemaRegistryClient", Bare)
    with pytest.raises(FluxError) as caught:
        _new_client(RegistryAccess(url="https://registry.example.org", token="tok-123"))
    assert caught.value.code.code == "FLX-3504"
    assert "tok-123" not in str(caught.value)


# -- the registry client against an https registry ------------------------------------------------


def test_the_registry_client_sends_the_token_and_the_certificate_to_an_https_registry(
    tmp_path: Path,
) -> None:
    """The real client, a real TLS handshake: the token header and the client certificate arrive."""
    authority = Authority(tmp_path)
    certificate, key = issue_certificate(authority, "client", client=True, passphrase="open-sesame")
    with TlsRegistry(authority, "tok-123") as registry:
        access = RegistryAccess(
            url=registry.url,
            ca_location=str(authority.ca),
            token="tok-123",
            certificate=str(certificate),
            key=str(key),
            key_password="open-sesame",
            timeout=10.0,
        )
        assert _new_client(access).get_subjects() == []
        assert registry.seen[-1]["authorization"] == "Bearer tok-123"
        assert registry.seen[-1]["certificate"] is True


@pytest.mark.parametrize("leave_out", ["token", "certificate"])
def test_a_registry_that_wants_both_refuses_a_client_with_one(
    tmp_path: Path, leave_out: str
) -> None:
    from confluent_kafka.schema_registry.error import SchemaRegistryError

    authority = Authority(tmp_path)
    certificate, key = issue_certificate(authority, "client", client=True)
    with TlsRegistry(authority, "tok-123") as registry:
        access = RegistryAccess(
            url=registry.url,
            ca_location=str(authority.ca),
            token=None if leave_out == "token" else "tok-123",
            certificate=None if leave_out == "certificate" else str(certificate),
            key=None if leave_out == "certificate" else str(key),
            timeout=10.0,
        )
        with pytest.raises(SchemaRegistryError) as caught:
            _new_client(access).get_subjects()
        assert caught.value.http_status_code == 401
