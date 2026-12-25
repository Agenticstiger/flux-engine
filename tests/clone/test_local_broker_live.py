# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim clone up --local`` against a real Docker container (ADR 0045 section 2).

The container runs the digest-pinned Apache Kafka image and is named ``flux-test-*`` (or the prefix in
``FLUX_TEST_CONTAINER_PREFIX``, so a machine that sweeps its test containers by name finds them). The
tests remove only what they started, by container id, and check that nothing of theirs is left:

* the broker answers on the loopback interface, on a port Docker picked, and takes a clone's ticks;
* the broker is on a network of its own: a container on Docker's default network or on another network
  cannot reach its unpublished controller listener, one on its network can, and the network is gone
  with the container;
* ``clone up --local`` end to end leaves the clone and no container and no network;
* a container whose start script never arrives ends by itself.

Skipped without confluent-kafka or a working Docker.
"""

from __future__ import annotations

import functools
import json
import os
import socket
import subprocess
import time
import uuid
from pathlib import Path
from typing import Iterator, List

import pytest

pytest.importorskip("confluent_kafka")

from flux_engine.clone import _local_broker as lb  # noqa: E402
from flux_engine.sinks.receipts import RecordedGrade  # noqa: E402
from tests.clone._recorded import Recorded, build  # noqa: E402
from tests.clone.test_kafka_target_live import (  # noqa: E402
    Cluster,
    progress_of,
    run_clone,
    target_of,
)
from tests.docker_leftovers import labels  # noqa: E402
from tests.sinks.test_kafka_integration import _docker_works  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.slow]

PREFIX = os.environ.get("FLUX_TEST_CONTAINER_PREFIX", "flux-test-")


def _docker(*args: str, timeout: int = 120) -> str:
    done = subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=timeout, check=False
    )
    return done.stdout.strip()


def _ids(run: str) -> List[str]:
    """The containers of this test's own run, by its label."""
    return _docker("ps", "-a", "-q", "--filter", f"label={lb.LABEL}={run}").split()


def _networks(run: str) -> List[str]:
    """The networks of this test's own run, by its label."""
    return _docker("network", "ls", "-q", "--filter", f"label={lb.LABEL}={run}").split()


def _reaches(container_ip: str, port: int, *network: str) -> bool:
    """Whether a throwaway container (on *network*, else the default one) connects to the port."""
    name = f"{PREFIX}probe-{uuid.uuid4().hex[:8]}"
    try:
        answer = _docker(
            "run", "--rm", *labels(), "--name", name, *network, "--entrypoint", "sh", lb.IMAGE, "-c",
            f"nc -w 3 {container_ip} {port} < /dev/null; echo rc=$?",
            timeout=60,
        )  # fmt: skip
    finally:
        _docker("rm", "-f", name)  # its own exact name: the probe ends by itself with --rm
    return answer.endswith("rc=0")


@pytest.fixture
def run_id() -> Iterator[str]:
    if not _docker_works():
        pytest.skip("needs Docker to start Kafka")
    run = uuid.uuid4().hex[:12]
    try:
        yield run
    finally:
        # Only what this test started: the containers, then the networks, that carry its run's
        # label, by id.
        for container in _ids(run):
            _docker("rm", "-f", "-v", container)
        for network in _networks(run):
            _docker("network", "rm", network)


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"))


@pytest.fixture(autouse=True)
def grade(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "flux_engine.stages.deliver.privacy_grade_of",
        lambda *args, **kwargs: RecordedGrade(grade="P1"),
    )


def _refuses(address: str) -> bool:
    host, port = address.rsplit(":", 1)
    with socket.socket() as probe:
        probe.settimeout(2)
        return probe.connect_ex((host, int(port))) != 0


def test_the_broker_answers_on_the_loopback_takes_a_clones_ticks_and_is_gone_after(
    run_id: str, recorded: Recorded, tmp_path: Path
) -> None:
    broker = lb.LocalBroker(run=run_id, name_prefix=PREFIX)
    with broker:
        address = broker.start(broker.prepare())
        container = broker.container
        assert container is not None and _ids(run_id) == [container[:12]]
        published = _docker("port", container, "9092/tcp").splitlines()
        assert published and all(line.startswith("127.0.0.1:") for line in published)
        assert _docker("inspect", "--format", "{{.Name}}", container) == f"/{PREFIX}{run_id}"
        (network,) = _networks(run_id)
        assert broker.network is not None and broker.network.startswith(network)
        networks = _docker("inspect", "--format", "{{json .NetworkSettings.Networks}}", container)
        assert list(json.loads(networks)) == [f"{PREFIX}{run_id}"], "on its own network only"
        ip = _docker(
            "inspect", "--format", f'{{{{(index .NetworkSettings.Networks "{PREFIX}{run_id}").IPAddress}}}}',
            container,
        )  # fmt: skip
        # The controller listener is not published: only the broker's own network reaches it. (The
        # published client port, 9092, stays reachable by container address from other networks.)
        assert _reaches(ip, 9093, "--network", f"{PREFIX}{run_id}"), "the check can see the broker"
        assert not _reaches(ip, 9093), "a container on the default network cannot reach it"
        other = f"{PREFIX}other-{run_id}"
        _docker("network", "create", *labels(), other)
        try:
            assert not _reaches(ip, 9093, "--network", other), "nor can one on another network"
        finally:
            _docker("network", "rm", other)
        target = target_of(Cluster(bootstrap=address), "local.")
        run_clone(recorded, tmp_path, target, 2)
        assert [record["tick"] for record in progress_of(Cluster(bootstrap=address), target)] == [
            1,
            2,
        ]
    assert _ids(run_id) == [], "the container is removed when the block ends"
    assert _networks(run_id) == [], "and so is its network"
    assert _refuses(address), "and nothing listens on its port"


def test_clone_up_local_runs_a_clone_into_a_broker_and_leaves_no_container(
    run_id: str, recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone import stages

    monkeypatch.setattr(
        "flux_engine.clone._local_broker.LocalBroker",
        functools.partial(lb.LocalBroker, run=run_id, name_prefix=PREFIX),
    )
    shown: List[str] = []
    result = stages.up_stage(
        recorded.bundle,
        ticks=2,
        clone_dir=tmp_path / "clone",
        state_dir=tmp_path / "state",
        to_options={"audience": "internal", "timeout": "60"},
        local=True,
        confirm_local=lambda text: shown.append(text) or True,
    )
    assert result.success, result.stderr
    assert len(shown) == 1 and "docker run" in shown[0] and lb.IMAGE in shown[0]
    assert (tmp_path / "clone" / "clone.json").exists()
    assert _ids(run_id) == [], "the broker is removed when the run ends"
    assert _networks(run_id) == [], "and so is its network"


def test_a_container_whose_start_script_never_arrives_ends_by_itself(run_id: str) -> None:
    _docker(*lb.argv_for_network(run_id, prefix=PREFIX)[1:])
    argv = lb.argv_for_run(run_id, prefix=PREFIX, wait_seconds=3)
    container = _docker(*argv[1:])
    assert container, "the container started"
    start = time.monotonic()
    code = _docker("wait", container, timeout=60)
    assert code == "3", "it ends with the code of its own deadline"
    assert time.monotonic() - start < 30
    _docker("rm", "-f", "-v", container)
    (network,) = _networks(run_id)
    _docker("network", "rm", network)
    assert _ids(run_id) == [] and _networks(run_id) == []
