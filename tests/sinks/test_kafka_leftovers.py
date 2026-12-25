# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A Kafka test run that is stopped leaves no container, volume or network behind.

A process of its own makes what the Kafka fixtures make, a network and containers of the broker's
image, and is stopped by a signal. Everything that carries its label goes; what this test made with
its own label stays. The containers are created and not started, which is enough to leave them and
their volumes behind. Skipped without Docker.
"""

from __future__ import annotations

import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Iterator, List, Tuple

import pytest

pytest.importorskip("confluent_kafka")

from tests.docker_leftovers import LABEL, labels  # noqa: E402

from ._kafka_cluster import KAFKA_IMAGE, docker, docker_remove, docker_works  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.slow]

ROOT = Path(__file__).resolve().parents[2]
_CHILD = """
import sys, time
from tests.docker_leftovers import labels
from tests.sinks._kafka_cluster import KAFKA_IMAGE, docker
tag = sys.argv[1]
docker("network", "create", *labels(), f"flux-sink-left-net-{tag}")
for number in (1, 2):
    name = f"flux-sink-left-{number}-{tag}"
    docker("create", *labels(), "--name", name, "--network", f"flux-sink-left-net-{tag}", KAFKA_IMAGE)
print(labels()[1], flush=True)
time.sleep(300)
"""


def _found(label: str) -> List[str]:
    """The containers and networks with this label."""
    mine = ("-q", "--filter", f"label={label}")
    return docker("ps", "-a", *mine).split() + docker("network", "ls", *mine).split()


def _volumes(container: str) -> List[str]:
    return docker("inspect", "-f", "{{range .Mounts}}{{.Name}} {{end}}", container).split()


@pytest.fixture
def other_run() -> Iterator[Tuple[str, str]]:
    """A container and a network of another run: this process's own."""
    if not docker_works():
        pytest.skip("needs Docker to create containers")
    tag = uuid.uuid4().hex[:10]
    container, network = f"flux-sink-left-other-{tag}", f"flux-sink-left-other-net-{tag}"
    try:
        docker("network", "create", *labels(), network)
        docker("create", *labels(), "--name", container, "--network", network, KAFKA_IMAGE)
        yield container, network
    finally:
        docker_remove([container], network)


@pytest.mark.parametrize("name", ["SIGTERM", "SIGKILL"])
def test_a_stopped_run_leaves_nothing_and_another_runs_containers_stay(
    other_run: Tuple[str, str], name: str
) -> None:
    container, network = other_run
    tag, number = uuid.uuid4().hex[:10], getattr(signal, name)
    child = subprocess.Popen(
        [sys.executable, "-c", _CHILD, tag], cwd=ROOT, stdout=subprocess.PIPE, text=True
    )
    try:
        assert child.stdout is not None
        label = child.stdout.readline().strip()
        assert label.startswith(f"{LABEL}=") and label != labels()[1]
        assert len(_found(label)) == 3, "two containers and a network"
        volumes = _volumes(f"flux-sink-left-1-{tag}") + _volumes(f"flux-sink-left-2-{tag}")
        assert volumes, "the broker's image keeps its data in volumes"
        child.send_signal(number)
        assert child.wait(timeout=30) == -number
        deadline = time.monotonic() + 60
        while _found(label) and time.monotonic() < deadline:
            time.sleep(1)
        assert _found(label) == []
        assert not set(volumes) & set(docker("volume", "ls", "-q").split())
        assert docker("inspect", "-f", "{{.Name}}", container).strip() == f"/{container}"
        assert docker("network", "inspect", "-f", "{{.Name}}", network).strip() == network
    finally:
        child.kill()
        child.communicate(timeout=30)
        docker_remove(
            [f"flux-sink-left-1-{tag}", f"flux-sink-left-2-{tag}"], f"flux-sink-left-net-{tag}"
        )
