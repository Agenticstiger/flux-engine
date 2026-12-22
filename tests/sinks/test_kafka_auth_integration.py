# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A run delivered to a broker that wants a token or a client certificate (ADR 0038 section 12).

One Apache Kafka node with two client listeners, started in Docker: one that wants a client
certificate, one that is SASL_SSL with OAUTHBEARER and takes the tokens of a small issuer that runs
in this process. Each test delivers the sample run through the sink's own options, reads the topics
back, and looks at what the broker, and the issuer, were given. The options and the settings they
make are tested without Docker in ``test_kafka_auth.py``.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Dict, Iterator

import pytest

pytest.importorskip("confluent_kafka")

from confluent_kafka.admin import AdminClient  # noqa: E402

from flux_engine.core.errors import FluxError  # noqa: E402
from flux_engine.stages.deliver import deliver_run  # noqa: E402

from ._kafka_auth_cluster import CLIENT_ID, KEY_PASSPHRASE, AuthBroker, Issuer  # noqa: E402
from ._kafka_cluster import Authority, docker_works  # noqa: E402
from .test_kafka_failures import _options, _target, delivered_whole  # noqa: E402
from .test_kafka_integration import Kept, kept  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.slow]

__all__ = ["kept"]  # the sample run, a fixture of the module the tests above come from

SCOPE = "kafka.write kafka.read"


@pytest.fixture(scope="module")
def authority(tmp_path_factory: pytest.TempPathFactory) -> Authority:
    return Authority(tmp_path_factory.mktemp("kafka-auth"))


@pytest.fixture(scope="module")
def issuer(authority: Authority) -> Iterator[Issuer]:
    with Issuer(authority) as running:
        yield running


@pytest.fixture(scope="module")
def broker(authority: Authority, issuer: Issuer) -> Iterator[AuthBroker]:
    node = AuthBroker(authority, issuer)
    if docker_works():
        with node:
            yield node
    else:
        pytest.skip("needs Docker to start a Kafka broker")


def _oauth_options(broker: AuthBroker, issuer: Issuer, **more: str) -> Dict[str, str]:
    return {
        "sasl-mechanism": "OAUTHBEARER",
        "oauth-client-id-env": "FLUX_TEST_OAUTH_ID",
        "oauth-client-secret-env": "FLUX_TEST_OAUTH_SECRET",
        "oauth-endpoint": issuer.endpoint,
        "oauth-scope": SCOPE,
        "oauth-ca-location": str(broker.ca),
        "ssl-ca-location": str(broker.ca),
        **more,
    }


def _topics(broker: AuthBroker, prefix: str) -> list[str]:
    names = AdminClient(broker.mtls_conf()).list_topics(timeout=20).topics
    return [name for name in names if name.startswith(prefix)]


def test_a_delivery_with_a_token_from_the_issuer_reads_back_whole(
    broker: AuthBroker, issuer: Issuer, kept: Kept, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLUX_TEST_OAUTH_ID", issuer.client_id)
    monkeypatch.setenv("FLUX_TEST_OAUTH_SECRET", issuer.client_secret)
    delivered_whole(
        kept, broker.oidc_bootstrap, broker.mtls_conf(), "oidc.", **_oauth_options(broker, issuer)
    )
    # the library, not the sink, asked the issuer: the client credentials grant, with the scope
    accepted = [request for request in issuer.requests if request["accepted"]]
    assert accepted and {request["client_id"] for request in accepted} == {CLIENT_ID}
    assert {request["scope"] for request in accepted} == {SCOPE}


def test_a_wrong_client_secret_stops_the_run_before_any_topic_exists_and_is_not_repeated(
    broker: AuthBroker, issuer: Issuer, kept: Kept, monkeypatch: pytest.MonkeyPatch
) -> None:
    wrong = f"wrong-{uuid.uuid4().hex}"
    monkeypatch.setenv("FLUX_TEST_OAUTH_ID", issuer.client_id)
    monkeypatch.setenv("FLUX_TEST_OAUTH_SECRET", wrong)
    prefix = "badsecret."
    options = _options(prefix, **_oauth_options(broker, issuer), **{"replication-factor": "1"})
    with pytest.raises(FluxError) as caught:
        deliver_run(
            kept.layout,
            kept.bundle,
            target=_target(broker.oidc_bootstrap, {**options, "timeout": "20"}),
        )
    assert caught.value.code.code.startswith("FLX-35")
    for secret in (wrong, issuer.client_secret):
        assert secret not in str(caught.value)
    assert any(not request["accepted"] for request in issuer.requests)  # the issuer refused it
    assert "could not describe the topic" in str(caught.value)  # the first broker request failed
    assert _topics(broker, prefix) == []


def test_a_token_signed_by_another_issuer_is_refused_by_the_broker(
    broker: AuthBroker, authority: Authority, kept: Kept, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The client's login works, the broker does not trust the signature: nothing is written."""
    with Issuer(authority) as stranger:
        monkeypatch.setenv("FLUX_TEST_OAUTH_ID", stranger.client_id)
        monkeypatch.setenv("FLUX_TEST_OAUTH_SECRET", stranger.client_secret)
        prefix = "stranger."
        options = _options(
            prefix,
            **_oauth_options(broker, stranger),
            **{"replication-factor": "1", "timeout": "20"},
        )
        with pytest.raises(FluxError) as caught:
            deliver_run(kept.layout, kept.bundle, target=_target(broker.oidc_bootstrap, options))
        assert caught.value.code.code.startswith("FLX-35")
        assert "could not describe the topic" in str(
            caught.value
        )  # the first broker request failed
        assert any(request["accepted"] for request in stranger.requests)
    assert _topics(broker, prefix) == []


def test_a_delivery_over_mutual_tls_reads_back_whole(
    broker: AuthBroker, kept: Kept, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLUX_TEST_KEY_PASSPHRASE", KEY_PASSPHRASE)
    delivered_whole(
        kept,
        broker.mtls_bootstrap,
        broker.mtls_conf(),
        "mtls.",
        **{
            "ssl-ca-location": str(broker.ca),
            "mtls-certificate-location": str(broker.client_certificate),
            "mtls-key-location": str(broker.client_key),
            "mtls-key-password-env": "FLUX_TEST_KEY_PASSPHRASE",
        },
    )


def test_a_wrong_key_passphrase_stops_the_run_and_is_not_shown(
    broker: AuthBroker, kept: Kept, monkeypatch: pytest.MonkeyPatch
) -> None:
    wrong = f"wrong-{uuid.uuid4().hex}"
    monkeypatch.setenv("FLUX_TEST_KEY_PASSPHRASE", wrong)
    prefix = "badpass."
    options = _options(
        prefix,
        **{
            "replication-factor": "1",
            "timeout": "20",
            "ssl-ca-location": str(broker.ca),
            "mtls-certificate-location": str(broker.client_certificate),
            "mtls-key-location": str(broker.client_key),
            "mtls-key-password-env": "FLUX_TEST_KEY_PASSPHRASE",
        },
    )
    with pytest.raises(FluxError) as caught:
        deliver_run(kept.layout, kept.bundle, target=_target(broker.mtls_bootstrap, options))
    assert caught.value.code.code.startswith("FLX-35")
    assert wrong not in str(caught.value) and KEY_PASSPHRASE not in str(caught.value)
    assert _topics(broker, prefix) == []


def test_a_client_without_a_certificate_is_refused_by_a_listener_that_wants_one(
    broker: AuthBroker, kept: Kept
) -> None:
    prefix = "nocert."
    options = _options(
        prefix,
        **{"replication-factor": "1", "timeout": "15", "ssl-ca-location": str(broker.ca)},
        **{"security-protocol": "SSL"},
    )
    with pytest.raises(FluxError) as caught:
        deliver_run(kept.layout, kept.bundle, target=_target(broker.mtls_bootstrap, options))
    assert caught.value.code.code.startswith("FLX-35")
    assert _topics(broker, prefix) == []


def test_a_missing_certificate_file_is_named_by_its_option_before_a_client_is_built(
    broker: AuthBroker, kept: Kept, tmp_path: Path
) -> None:
    prefix = "nofile."
    options = _options(
        prefix,
        **{
            "replication-factor": "1",
            "ssl-ca-location": str(broker.ca),
            "mtls-certificate-location": str(tmp_path / "gone.pem"),
            "mtls-key-location": str(broker.client_key),
        },
    )
    with pytest.raises(FluxError) as caught:
        deliver_run(kept.layout, kept.bundle, target=_target(broker.mtls_bootstrap, options))
    assert caught.value.code.code == "FLX-3504"
    assert "mtls-certificate-location" in str(caught.value) and "gone.pem" not in str(caught.value)
    assert _topics(broker, prefix) == []
