# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A single Kafka broker in Docker that lives for one clone run (``fluxsim clone up --local``).

ADR 0045 section 2. The broker is for trying a clone's Kafka target on one machine: it is started
for the run, its client port is published on the loopback interface only, it is on a network of its
own that no other container is on, and it is removed, with that network, when the run ends. It takes
plaintext with no login. Docker keeps a published port reachable by container address from other
networks, so a container on another network can still connect to the client port; the controller
and inter-broker listeners are not published and are not reachable from other networks.

What it does and why:

* Docker is driven through its command line as a list of arguments, never a shell string, and the
  image is pinned by digest (:data:`IMAGE`), so a moved tag cannot change what runs.
* Docker picks the host port (``-p 127.0.0.1::9092``), so nothing collides with a port another
  stack uses. A broker advertises its own address to the clients it talks to, and that address has
  the port in it, which is known only after the container is up. So the container starts with a
  command that waits for a start script, the mapped port is read with ``docker port``, the script
  is written into the container with ``docker exec -i`` (its text goes through standard input and
  is made of integers and constants), and the script starts the broker through the image's own
  entrypoint. The wait has a deadline of its own, so a container whose script never arrives ends by
  itself even when this process is killed and cannot remove it.
* Nothing is mounted, the container may not gain privileges, and its memory is limited. It runs on a
  user-defined bridge network made for the run (``docker network create``, removed by id after the
  container), so no other container is on its network and its unpublished listeners are not
  reachable from other networks.
* The container and then its network are removed by the ids Docker returned for them (by their own
  exact names when the call that made them was cut short), on the ways out a process can take: the run ending, a refusal, an error, an
  interrupt, a termination or hang-up signal. The first such signal ends the run as an exit; later
  ones, and any that arrive while the removal runs, are ignored, so the removal is not cut short.
  A process that is killed outright cannot remove it.

The start-script handshake is the pattern of testcontainers-python (Apache-2.0, the community
Kafka module): it is adapted here and the library is not a dependency, because it pins an image by
tag, drives Docker through its SDK, and the ADR asks for the command line and a digest.
"""

from __future__ import annotations

import contextlib
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

from flux_engine.clone.run import CloneError, CloneUsageError

__all__ = [
    "IMAGE",
    "LABEL",
    "LocalBroker",
    "LocalBrokerPlan",
    "argv_for_network",
    "argv_for_pull",
    "argv_for_run",
    "start_script",
    "terminate_as_exit",
]

#: The image, by digest: the one the sink's live tests run, Apache Kafka 4.4.0.
IMAGE = "apache/kafka:4.4.0@sha256:833b867a9585a141da455dc2b57431c65cbccb27f11c91f694444cca9f777e0f"
#: The label every container of this module carries, with the run's id as its value.
LABEL = "flux.local-broker"
#: The container's name starts with this; the rest is the run's id.
NAME_PREFIX = "flux-local-broker-"
#: The port the broker listens on for clients, inside the container.
CONTAINER_PORT = 9092
#: Where the start script is written inside the container (a file of the container's own).
SCRIPT_PATH = "/tmp/flux-start"
#: How long, in seconds, the container waits for its start script before it ends by itself.
SCRIPT_WAIT_SECONDS = 60.0
#: The memory limit of the container.
MEMORY = "1g"
#: How long the broker has to answer after its script is written, in seconds.
READY_SECONDS = 90.0
#: The time a quick Docker call may take, in seconds, and a pull.
_CALL_SECONDS = 60.0
_PULL_SECONDS = 600.0
#: The most characters of the container's log a refusal quotes.
_LOG_TAIL = 800

#: An image reference pinned by digest: a name, an optional tag and the digest; never a flag.
_IMAGE = re.compile(r"[a-z0-9][a-z0-9._/-]*(:[A-Za-z0-9_.-]+)?@sha256:[0-9a-f]{64}")
#: The refusal of a Docker endpoint that is not a local unix socket (the scheme only is named).
_NOT_LOCAL = (
    "--local starts a broker on this machine and needs a Docker daemon on a local unix socket "
    "(Linux or macOS), and {what} is {host}: set it right, or start a Kafka broker yourself and "
    "give --to kafka:HOST:PORT"
)
#: What a run id and a container name are made of: what Docker takes in a name, and nothing else.
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}")
_PORT_LINE = re.compile(r"127\.0\.0\.1:([0-9]{1,5})")
_ID = re.compile(r"[0-9a-f]{12,64}")
_NETWORK_ID = re.compile(r"[0-9a-f]{12,64}")

#: ``runner(argv, stdin, timeout)``: one Docker call; a finished process, text in and out.
Runner = Callable[[Sequence[str], Optional[str], float], "subprocess.CompletedProcess[str]"]
#: ``probe(address)``: whether a broker answers at ``HOST:PORT``.
Probe = Callable[[str], bool]


def _run_docker(
    argv: Sequence[str], stdin: Optional[str], timeout: float
) -> "subprocess.CompletedProcess[str]":
    """One Docker call as a list of arguments (no shell); the answer is data, not a command."""
    return subprocess.run(  # noqa: S603 - a list of arguments, no shell
        list(argv),
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


#: The one line of the start script; the port is the only part that is not a constant.
_SCRIPT = (
    "export KAFKA_ADVERTISED_LISTENERS=INTERNAL://localhost:19092,EXTERNAL://127.0.0.1:{port}\n"
)


def start_script(port: int) -> str:
    """The text of the start script for a broker that clients reach on host port *port*.

    It sets the one setting that depends on the port; the image's entrypoint does the rest. Only an
    integer in the range of ports goes into it.
    """
    if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
        raise CloneError(f"Docker gave a port that is no port: {port!r}")
    return _SCRIPT.format(port=port)


def _wait_command(seconds: float) -> str:
    """The container's command: wait for the script (with a deadline), then start the broker."""
    tenths = max(1, int(seconds * 10))
    return (
        f"i=0; while [ ! -f {SCRIPT_PATH} ]; do i=$((i+1)); "
        f"[ $i -gt {tenths} ] && exit 3; sleep 0.1; done; "
        f". {SCRIPT_PATH}; exec /__cacert_entrypoint.sh /etc/kafka/docker/run"
    )


#: A single node that is its own controller: the settings the sink's live tests use.
_SETTINGS = (
    ("KAFKA_NODE_ID", "1"),
    ("KAFKA_PROCESS_ROLES", "broker,controller"),
    ("KAFKA_LISTENERS", "INTERNAL://:19092,EXTERNAL://:9092,CONTROLLER://:9093"),
    (
        "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP",
        "INTERNAL:PLAINTEXT,EXTERNAL:PLAINTEXT,CONTROLLER:PLAINTEXT",
    ),
    ("KAFKA_INTER_BROKER_LISTENER_NAME", "INTERNAL"),
    ("KAFKA_CONTROLLER_LISTENER_NAMES", "CONTROLLER"),
    ("KAFKA_CONTROLLER_QUORUM_VOTERS", "1@localhost:9093"),
    ("KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR", "1"),
    ("KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR", "1"),
    ("KAFKA_TRANSACTION_STATE_LOG_MIN_ISR", "1"),
    ("KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS", "0"),
    ("KAFKA_AUTO_CREATE_TOPICS_ENABLE", "false"),
    # Below the container's memory limit: the image's default heap is the whole of it.
    ("KAFKA_HEAP_OPTS", "-Xms128m -Xmx512m"),
)


def _require_name(run: str, prefix: str) -> None:
    if _NAME.fullmatch(prefix + run) is None or _NAME.fullmatch(run) is None:
        raise CloneError("the broker's name is made of letters, digits, '.', '_' and '-'")


def argv_for_network(run: str, *, prefix: str = NAME_PREFIX) -> List[str]:
    """The ``docker network create`` of the broker's own network: a bridge only it is on."""
    _require_name(run, prefix)
    return ["docker", "network", "create", "--label", f"{LABEL}={run}", prefix + run]


def argv_for_run(
    run: str,
    image: str = IMAGE,
    *,
    prefix: str = NAME_PREFIX,
    wait_seconds: float = SCRIPT_WAIT_SECONDS,
) -> List[str]:
    """The ``docker run`` that starts the broker of run *run*: one list, nothing shell-quoted."""
    if _IMAGE.fullmatch(image) is None:
        raise CloneError(f"the broker's image is pinned by digest, and {image!r} is not")
    _require_name(run, prefix)
    argv = [
        "docker",
        "run",
        "-d",
        "--name",
        prefix + run,
        "--label",
        f"{LABEL}={run}",
        "--security-opt",
        "no-new-privileges",
        "--cap-drop",
        "ALL",
        "--memory",
        MEMORY,
        "--network",
        prefix + run,
        "-p",
        f"127.0.0.1::{CONTAINER_PORT}",
    ]
    for name, value in _SETTINGS:
        argv += ["-e", f"{name}={value}"]
    argv += ["--entrypoint", "sh", image, "-c", _wait_command(wait_seconds)]
    return argv


def argv_for_pull(image: str = IMAGE) -> List[str]:
    """The ``docker pull`` of the image, used only when the image is not on this machine."""
    return ["docker", "pull", image]


def _exec_argv(container: str) -> List[str]:
    """The ``docker exec`` that writes the start script, whole or not at all, from standard input."""
    return [
        "docker",
        "exec",
        "-i",
        container,
        "sh",
        "-c",
        f"cat > {SCRIPT_PATH}.tmp && mv {SCRIPT_PATH}.tmp {SCRIPT_PATH}",
    ]


def _shown(command: Sequence[str]) -> str:
    """A command as a person reads it: quoted as a shell would, with ``<id>`` as it is."""
    return shlex.join(command).replace("'<id>'", "<id>").replace("'<network-id>'", "<network-id>")


def _tail(text: str) -> str:
    """The end of a container's log, bounded, each line made printable and indented."""
    from flux_engine.seam.coverage import printable

    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    kept: List[str] = []
    used = 0
    for line in reversed(lines):
        line = printable(line)[-_LOG_TAIL:]
        if used + len(line) > _LOG_TAIL and kept:
            break
        kept.append(line)
        used += len(line)
    return "\n".join(f"  {line}" for line in reversed(kept))


@dataclass(frozen=True)
class LocalBrokerPlan:
    """What starting the broker will do, said before it is done."""

    #: Whether the image is not on this machine, so the start pulls it first.
    pull: bool
    #: The commands, in order, as the argument lists that will run (the container id is ``<id>``).
    commands: Sequence[Sequence[str]]
    #: The text a person confirms.
    text: str


@dataclass
class LocalBroker:
    """One broker container: :meth:`prepare` says what it will do, :meth:`start` does it.

    Use it as a context manager, and the container is removed when the block ends, however it
    ends. The container is removed by the id Docker returned for it.
    """

    run: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    image: str = IMAGE
    #: The container's name is this and the run's id (a test names its own so it is easy to find).
    name_prefix: str = NAME_PREFIX
    #: How long the container waits for its start script before it ends by itself.
    script_wait_seconds: float = SCRIPT_WAIT_SECONDS
    runner: Runner = _run_docker
    probe: Optional[Probe] = None
    ready_seconds: float = READY_SECONDS
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    container: Optional[str] = None
    #: The id of the broker's network, once Docker has made it.
    network: Optional[str] = None
    address: Optional[str] = None
    #: Whether ``docker run`` was called, so a container may exist that no id was given for.
    _attempted: bool = field(default=False, init=False, repr=False)
    #: Whether ``docker network create`` was called, so a network may exist that no id was given for.
    _network_attempted: bool = field(default=False, init=False, repr=False)

    # -- before anything starts ---------------------------------------------------------------

    def prepare(self) -> LocalBrokerPlan:
        """Check that Docker is there and say what the start will do. Nothing is started or pulled."""
        host = os.environ.get("DOCKER_HOST", "")
        if host and not host.startswith("unix://"):
            raise CloneUsageError(_NOT_LOCAL.format(what="DOCKER_HOST", host=_scheme_of(host)))
        version, system = self._require_docker()
        endpoint = self._require_local_endpoint()
        present = self._image_present()
        run = self._run_argv()
        commands: List[Sequence[str]] = []
        if not present:
            commands.append(argv_for_pull(self.image))
        commands += [
            self._network_argv(),
            run,
            ["docker", "port", "<id>", f"{CONTAINER_PORT}/tcp"],
            _exec_argv("<id>"),
            ["docker", "rm", "-f", "-v", "<id>"],
            ["docker", "network", "rm", "<network-id>"],
        ]
        lines = [
            "--local starts one Apache Kafka broker in Docker for this run, and removes it when "
            "the run ends.",
            f"  image    {self.image}",
            "           "
            + (
                "not on this machine: it is pulled first"
                if not present
                else "already on this machine"
            ),
            "  address  127.0.0.1 and a port Docker picks (the only port published on this machine)",
            "  network  a bridge network made for the run: no other container is on it, and the "
            "listeners that are not published cannot be reached from other networks. The client "
            "port is published on 127.0.0.1, and Docker lets a container on another network "
            "connect to it by the broker's container address; the broker takes plaintext with "
            "no login",
            f"  docker   {endpoint or 'the default socket'}",
        ]
        if _older_than_28(version) and "Docker Desktop" not in system:
            lines.append(
                f"  warning  this engine reports version {version}. Docker Engine before 28.0 "
                "had a flaw that let a host on the same network segment connect to a port "
                "published on 127.0.0.1 (on Linux); update it if that is what this is, or decline"
            )
        lines.append(
            "  Do not use --local for data that must not be seen by other containers on this machine."
        )
        lines.append("  commands")
        lines += ["    " + _shown(command) for command in commands]
        lines.append(
            "  the input of the exec command is one line, with the port Docker picked: "
            + _SCRIPT.strip().format(port="<port>")
        )
        lines.append(
            "  also run: docker info, docker context inspect and docker image inspect (before you "
            "are asked), docker inspect and docker logs on the container, and, if the container's "
            f"creation is cut short, docker rm -f -v {self.name_prefix}{self.run} and docker "
            f"network rm {self.name_prefix}{self.run}"
        )
        return LocalBrokerPlan(pull=not present, commands=commands, text="\n".join(lines))

    def _network_argv(self) -> List[str]:
        return argv_for_network(self.run, prefix=self.name_prefix)

    def _run_argv(self) -> List[str]:
        return argv_for_run(
            self.run, self.image, prefix=self.name_prefix, wait_seconds=self.script_wait_seconds
        )

    def _require_docker(self) -> Tuple[str, str]:
        """Docker's server version and operating system; a refusal when it is not there."""
        try:
            probed = self.runner(
                ["docker", "info", "--format", "{{.ServerVersion}}|{{.OperatingSystem}}"],
                None,
                _CALL_SECONDS,
            )
        except FileNotFoundError:
            raise CloneUsageError(
                "--local needs Docker, and there is no `docker` command here: install Docker, or "
                "start a Kafka broker yourself and give --to kafka:HOST:PORT"
            ) from None
        except subprocess.TimeoutExpired:
            raise CloneUsageError(
                "--local needs Docker, and `docker info` did not answer in "
                f"{int(_CALL_SECONDS)} s: start Docker and try again"
            ) from None
        except OSError as error:
            raise CloneUsageError(
                f"--local needs Docker, and `docker` could not be run ({type(error).__name__}): "
                "fix the command, or give --to kafka:HOST:PORT"
            ) from None
        if probed.returncode != 0:
            raise CloneUsageError(
                "--local needs Docker, and its daemon does not answer: start Docker and try "
                "again, or give --to kafka:HOST:PORT"
            )
        version, _, system = (probed.stdout or "").strip().partition("|")
        return version, system

    def _require_local_endpoint(self) -> str:
        """The endpoint of the docker context in use; a refusal when it is not on this machine."""
        unknown = CloneUsageError(
            "--local starts a broker on this machine, and `docker context inspect` did not say "
            "which docker endpoint is in use: check it, or start a Kafka broker yourself and "
            "give --to kafka:HOST:PORT"
        )
        try:
            found = self.runner(
                ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
                None,
                _CALL_SECONDS,
            )
        except (OSError, subprocess.SubprocessError):
            raise unknown from None
        host = (found.stdout or "").strip() if found.returncode == 0 else ""
        if not host:
            raise unknown
        if not host.startswith("unix://"):
            raise CloneUsageError(
                _NOT_LOCAL.format(what="the docker context in use", host=_scheme_of(host))
            )
        return host

    def _image_present(self) -> bool:
        try:
            found = self.runner(["docker", "image", "inspect", self.image], None, _CALL_SECONDS)
        except subprocess.TimeoutExpired:
            raise CloneUsageError(
                f"`docker image inspect` did not answer in {int(_CALL_SECONDS)} s: check that "
                "Docker is running and try again"
            ) from None
        except OSError as error:
            raise CloneUsageError(
                f"`docker image inspect` could not be run ({type(error).__name__})"
            ) from None
        return found.returncode == 0

    # -- start --------------------------------------------------------------------------------

    def start(self, plan: LocalBrokerPlan) -> str:
        """Start the broker, wait until it answers and return its address, ``127.0.0.1:PORT``.

        A broker that does not come up is removed, and the refusal quotes the end of its log.
        """
        self._attempted = False
        self._network_attempted = False
        try:
            if plan.pull:
                pulled = self.runner(argv_for_pull(self.image), None, _PULL_SECONDS)
                if pulled.returncode != 0:
                    raise CloneError(
                        "docker could not pull the broker's image: " + _tail(pulled.stderr or "")
                    )
            self._create_network()
            self._create()
            port = self._mapped_port()
            self._write_script(port)
            address = f"127.0.0.1:{port}"
            self._wait_ready(address)
        except BaseException as error:
            had_id = self.container is not None
            had_network = self.network is not None
            if not had_id and self._attempted:
                # The call that made the container was cut short or gave no id: no id to remove it
                # by, and this run's own name is the only handle. It goes before the network, which
                # cannot be removed while the container is on it.
                self._remove_by_name()
            self.remove()
            if not had_network and self._network_attempted:
                self._remove_network_by_name()
            if isinstance(error, (subprocess.SubprocessError, OSError)):
                raise CloneError(f"a docker call failed: {_what(error)}") from None
            raise
        self.address = address
        print(
            f"clone: local broker {self.name_prefix}{self.run} is up at {address}; it is removed "
            "when the run ends",
            file=sys.stderr,
        )
        return address

    def _create_network(self) -> None:
        # From here Docker may make the network at any moment; ``start`` removes it by name when
        # no id comes back.
        self._network_attempted = True
        made = self.runner(self._network_argv(), None, _CALL_SECONDS)
        found = (made.stdout or "").strip()
        if made.returncode != 0 or _NETWORK_ID.fullmatch(found) is None:
            raise CloneError(
                "docker could not make the broker's network: "
                + _tail(made.stderr or made.stdout or "")
            )
        self.network = found

    def _create(self) -> None:
        # From here Docker may make the container at any moment, and ``start`` removes it by name
        # when no id comes back: the call can be cut short, or fail after the container exists.
        self._attempted = True
        created = self.runner(self._run_argv(), None, _CALL_SECONDS)
        found = (created.stdout or "").strip()
        if created.returncode != 0 or _ID.fullmatch(found) is None:
            raise CloneError(
                "docker could not start the broker: "
                + _tail(created.stderr or created.stdout or "")
            )
        self.container = found

    def _mapped_port(self) -> int:
        answer = self.runner(
            ["docker", "port", self._id(), f"{CONTAINER_PORT}/tcp"], None, _CALL_SECONDS
        )
        for line in (answer.stdout or "").splitlines():
            found = _PORT_LINE.search(line)
            if found is not None:
                return int(found.group(1))
        raise CloneError("docker did not say which loopback port it gave the broker")

    def _write_script(self, port: int) -> None:
        written = self.runner(_exec_argv(self._id()), start_script(port), _CALL_SECONDS)
        if written.returncode != 0:
            raise CloneError(
                "the broker's start script could not be written: "
                + (_tail(written.stderr or "") or self._log_tail(""))
            )

    def _wait_ready(self, address: str) -> None:
        probe = self.probe or _kafka_answers
        deadline = self.clock() + self.ready_seconds
        while True:
            if probe(address):
                return
            if not self._running():
                raise CloneError("the broker ended before it was ready:\n" + self._log_tail(""))
            if self.clock() >= deadline:
                raise CloneError(
                    f"the broker did not answer in {int(self.ready_seconds)} s:\n"
                    + self._log_tail("")
                )
            self.sleep(0.5)

    def _running(self) -> bool:
        state = self.runner(
            ["docker", "inspect", "--format", "{{.State.Running}}", self._id()],
            None,
            _CALL_SECONDS,
        )
        return state.returncode == 0 and (state.stdout or "").strip() == "true"

    def _log_tail(self, fallback: Optional[str]) -> str:
        if self.container is not None:
            try:
                logs = self.runner(
                    ["docker", "logs", "--tail", "20", self.container], None, _CALL_SECONDS
                )
                if logs.returncode == 0:
                    return _tail((logs.stdout or "") + (logs.stderr or ""))
            except (OSError, subprocess.SubprocessError):
                pass
        return _tail(fallback or "")

    def _id(self) -> str:
        if self.container is None:
            raise CloneError("the broker is not started")
        return self.container

    # -- removal ------------------------------------------------------------------------------

    def remove(self) -> None:
        """Remove the container by its id, volumes with it, and then its network. Safe to call twice.

        A network that still has the container on it cannot go, so it is removed only once the
        container is.
        """
        container = self.container
        if container is not None and self._rm(["docker", "rm", "-f", "-v", container]):
            self.container = None
        elif container is not None:
            print(
                f"clone: the local broker was not removed: run `docker rm -f -v {container}`",
                file=sys.stderr,
            )
        network = self.network
        if network is None:
            return
        if self.container is not None:
            print(
                f"clone: its network stays until it is: then run `docker network rm {network}`",
                file=sys.stderr,
            )
        elif self._rm(["docker", "network", "rm", network]):
            self.network = None
        else:
            print(
                f"clone: the local broker's network was not removed: run `docker network rm {network}`",
                file=sys.stderr,
            )

    def _rm(self, argv: Sequence[str]) -> bool:
        """Whether the removal *argv* worked; a signal that arrives now is ignored."""
        try:
            with _signals_ignored():
                return self.runner(argv, None, _CALL_SECONDS).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def _remove_by_name(self) -> None:
        name = self.name_prefix + self.run
        # ``rm -f`` of a container that is not there is a success, so a failure is a real one.
        if not self._rm(["docker", "rm", "-f", "-v", name]):
            print(
                f"clone: the local broker may not have been removed: run `docker rm -f -v {name}`",
                file=sys.stderr,
            )

    def _remove_network_by_name(self) -> None:
        name = self.name_prefix + self.run
        # The network may not exist (its creation failed); ``docker network rm`` says so with a
        # failure that is not worth a message, so look for it first.
        try:
            found = self.runner(
                ["docker", "network", "ls", "-q", "--filter", f"name=^{name}$"], None, _CALL_SECONDS
            )
        except (OSError, subprocess.SubprocessError):
            found = None
        if found is not None and found.returncode == 0 and not (found.stdout or "").strip():
            return
        if not self._rm(["docker", "network", "rm", name]):
            print(
                f"clone: the local broker's network may not have been removed: run "
                f"`docker network rm {name}`",
                file=sys.stderr,
            )

    def __enter__(self) -> "LocalBroker":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.remove()


def _restore(previous: Dict[int, Any]) -> None:
    for number, old in previous.items():
        # ``None`` is a handler that was not set from Python; the default is the nearest thing.
        signal.signal(number, signal.SIG_DFL if old is None else old)


@contextlib.contextmanager
def terminate_as_exit() -> Iterator[None]:
    """An interrupt, a termination or a hang-up ends the block as an exit, so what it started is removed.

    A process that is told to stop dies on the spot, and the broker it started would be left
    running. The first of these signals raises ``SystemExit``; any that follow while the block
    unwinds are ignored, so the cleanup is not cut short. A signal that was ignored when the block
    began (``nohup`` ignores a hang-up) stays ignored. The clone takes the interrupt and the
    termination itself while it runs, and puts this handler back after. Only the main thread can set
    a handler; elsewhere the block runs as it is.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    names = ("SIGINT", "SIGTERM", "SIGHUP")
    numbers = [getattr(signal, name) for name in names if hasattr(signal, name)]
    fired: List[int] = []

    def handler(number: int, _frame: Any) -> None:
        if fired:
            return
        fired.append(number)
        raise SystemExit(128 + int(number))

    previous: Dict[int, Any] = {}
    try:
        for number in numbers:
            if signal.getsignal(number) == signal.SIG_IGN:
                continue
            previous[number] = signal.signal(number, handler)
        yield
    finally:
        _restore(previous)


@contextlib.contextmanager
def _signals_ignored() -> Iterator[None]:
    """Ignore the interrupting signals for the block: the removal of a container is not cut short.

    A signal that arrives during the block is dropped, not held. Only the main thread can set a
    handler; elsewhere the block runs as it is.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    names = ("SIGINT", "SIGTERM", "SIGHUP")
    numbers = [getattr(signal, name) for name in names if hasattr(signal, name)]
    previous: Dict[int, Any] = {}
    try:
        for number in numbers:
            previous[number] = signal.signal(number, signal.SIG_IGN)
        yield
    finally:
        _restore(previous)


def _scheme_of(host: str) -> str:
    """Only the scheme of an endpoint, so an address is not echoed."""
    return host.split("://", 1)[0] + "://..."


def _what(error: BaseException) -> str:
    """What went wrong with a docker call, without the arguments it was given."""
    if isinstance(error, subprocess.TimeoutExpired):
        return f"it did not answer in {int(error.timeout)} s"
    return type(error).__name__


def _older_than_28(version: str) -> bool:
    try:
        return int(version.split(".", 1)[0]) < 28
    except ValueError:
        return False


def _kafka_answers(address: str) -> bool:
    """Whether a broker answers a metadata request at *address*.

    Asked through the Kafka sink's own client (``flux_engine.sinks._kafka_broker``), the only place
    the client library is imported.
    """
    from flux_engine.sinks._kafka_broker import ClientSettings, ConfluentBroker, Credentials

    broker = ConfluentBroker(ClientSettings(bootstrap=address, timeout=3.0), Credentials, list)
    try:
        # A topic that is not there answers ``None``; a broker that is not there raises.
        broker.describe("flux-local-broker-ready")
    except Exception:  # noqa: BLE001 - a broker that is still starting refuses or resets
        return False
    finally:
        broker.close()
    return True
