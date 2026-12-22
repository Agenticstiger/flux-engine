# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim clone up --local``: a Kafka broker in Docker for one run (ADR 0045 section 2).

The Docker calls go through a fake runner, so nothing here needs Docker: the tests pin the commands
that would run, the order of what is checked before any of them, that the broker is removed on every
way out, and that a detached start leaves the broker to the process that runs the clone. One live
test against a real container is in ``test_local_broker_live.py``.
"""

from __future__ import annotations

import functools
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pytest

from flux_engine.clone import _local_broker as lb
from flux_engine.clone._kafka_target import KafkaRowTarget
from flux_engine.clone.run import CloneError, CloneUsageError
from flux_engine.sinks.kafka import KafkaSettings
from flux_engine.sinks.receipts import RecordedGrade
from tests.clone._recorded import EVENTS, Recorded, build
from tests.sinks._kafka_fakes import FakeBroker, FakeClock

pytestmark = pytest.mark.integration

WALL = 1_800_000_000_000
DATA_TOPIC = f"sim.{EVENTS}"
CONTAINER = "c0ffeec0ffee" * 2
NETWORK = "ab" * 32
PORT = 49152


class FakeDocker:
    """A Docker command line that records every call and answers as it was told to."""

    def __init__(
        self,
        *,
        present: bool = True,
        info: int = 0,
        run: int = 0,
        port: str = f"127.0.0.1:{PORT}\n",
        exec_: int = 0,
        running: str = "true",
        rm: int = 0,
        pull: int = 0,
        missing: bool = False,
        logs: str = "the broker said something\n",
        server: str = "29.4.1|Debian GNU/Linux 12",
        context: str = "unix:///var/run/docker.sock",
        raises: Optional[Dict[str, BaseException]] = None,
        net: int = 0,
        net_rm: int = 0,
        net_ls: str = NETWORK[:12] + "\n",
    ) -> None:
        self.net, self.net_rm, self.net_ls = net, net_rm, net_ls
        self.server, self.context, self.raises = server, context, raises or {}
        self.present, self.info, self.run, self.port = present, info, run, port
        self.exec_, self.running, self.rm, self.pull = exec_, running, rm, pull
        self.missing, self.logs = missing, logs
        self.calls: List[Tuple[List[str], Optional[str]]] = []

    def __call__(
        self, argv: Sequence[str], stdin: Optional[str], timeout: float
    ) -> "subprocess.CompletedProcess[str]":
        argv = list(argv)
        self.calls.append((argv, stdin))
        if self.missing:
            raise FileNotFoundError("docker")
        verb = argv[1]
        key = " ".join(argv[1:3]) if verb in ("image", "context", "network") else verb
        if key in self.raises:
            raise self.raises[key]
        if argv[1:3] == ["image", "inspect"]:
            return self._done(argv, 0 if self.present else 1)
        code, out = {
            "info": (self.info, self.server + "\n"),
            "context": (0, self.context + "\n"),
            "network": self._network(argv),
            "pull": (self.pull, ""),
            "run": (self.run, CONTAINER + "\n" if self.run == 0 else ""),
            "port": (0, self.port),
            "exec": (self.exec_, ""),
            "inspect": (0, self.running + "\n"),
            "logs": (0, self.logs),
            "rm": (self.rm, ""),
        }[verb]
        return self._done(argv, code, out, "" if code == 0 else "docker said no\n")

    def _network(self, argv: List[str]) -> Tuple[int, str]:
        if argv[2] == "create":
            return (self.net, NETWORK + "\n" if self.net == 0 else "")
        if argv[2] == "rm":
            return (self.net_rm, "")
        return (0, self.net_ls)

    @staticmethod
    def _done(
        argv: List[str], code: int, out: str = "", err: str = ""
    ) -> "subprocess.CompletedProcess[str]":
        return subprocess.CompletedProcess(argv, code, out, err)

    def verbs(self) -> List[str]:
        return [
            " ".join(call[0][1:3]) if call[0][1] in ("image", "context", "network") else call[0][1]
            for call in self.calls
        ]

    def networks_removed(self) -> List[List[str]]:
        return [call[0] for call in self.calls if call[0][1:3] == ["network", "rm"]]

    def removed(self) -> List[List[str]]:
        return [call[0] for call in self.calls if call[0][1] == "rm"]


def broker_of(docker: FakeDocker, *, ready: bool = True, **named: Any) -> lb.LocalBroker:
    return lb.LocalBroker(
        run="ab12",
        runner=docker,
        probe=lambda address: ready,
        sleep=lambda seconds: None,
        **named,
    )


# -- the commands -------------------------------------------------------------------------------


def test_the_run_command_is_pinned_exactly() -> None:
    wait = (
        "i=0; while [ ! -f /tmp/flux-start ]; do i=$((i+1)); [ $i -gt 600 ] && exit 3; "
        "sleep 0.1; done; . /tmp/flux-start; exec /__cacert_entrypoint.sh /etc/kafka/docker/run"
    )
    settings = [
        "KAFKA_NODE_ID=1",
        "KAFKA_PROCESS_ROLES=broker,controller",
        "KAFKA_LISTENERS=INTERNAL://:19092,EXTERNAL://:9092,CONTROLLER://:9093",
        "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP=INTERNAL:PLAINTEXT,EXTERNAL:PLAINTEXT,CONTROLLER:PLAINTEXT",
        "KAFKA_INTER_BROKER_LISTENER_NAME=INTERNAL",
        "KAFKA_CONTROLLER_LISTENER_NAMES=CONTROLLER",
        "KAFKA_CONTROLLER_QUORUM_VOTERS=1@localhost:9093",
        "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR=1",
        "KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR=1",
        "KAFKA_TRANSACTION_STATE_LOG_MIN_ISR=1",
        "KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS=0",
        "KAFKA_AUTO_CREATE_TOPICS_ENABLE=false",
        "KAFKA_HEAP_OPTS=-Xms128m -Xmx512m",
    ]
    expected = [
        "docker",
        "run",
        "-d",
        "--name",
        "flux-local-broker-ab12",
        "--label",
        "flux.local-broker=ab12",
        "--security-opt",
        "no-new-privileges",
        "--cap-drop",
        "ALL",
        "--memory",
        "1g",
        "--network",
        "flux-local-broker-ab12",
        "-p",
        "127.0.0.1::9092",
    ]
    for setting in settings:
        expected += ["-e", setting]
    expected += ["--entrypoint", "sh", lb.IMAGE, "-c", wait]
    assert lb.argv_for_run("ab12") == expected


def test_the_published_port_is_the_loopback_with_a_port_docker_picks() -> None:
    argv = lb.argv_for_run("ab12")
    published = [argv[i + 1] for i, part in enumerate(argv) if part in ("-p", "--publish", "-P")]
    assert published == ["127.0.0.1::9092"]
    # On a network made for the run, never the default bridge or the host's.
    assert argv[argv.index("--network") + 1] == "flux-local-broker-ab12"
    assert "--net" not in argv and "host" not in argv and "bridge" not in argv


def test_nothing_is_mounted_and_no_privilege_is_given() -> None:
    argv = lb.argv_for_run("ab12")
    for forbidden in ("-v", "--volume", "--mount", "--privileged", "--pid", "--ipc", "--device"):
        assert forbidden not in argv
    assert "no-new-privileges" in argv and "--cap-drop" in argv
    assert not any(part.startswith("--cap-add") for part in argv)


def test_the_image_is_pinned_by_digest_and_is_the_one_the_live_tests_run() -> None:
    assert re.fullmatch(r"apache/kafka:[0-9.]+@sha256:[0-9a-f]{64}", lb.IMAGE)
    sink_tests = Path(__file__).parents[1] / "sinks" / "test_kafka_integration.py"
    text = sink_tests.read_text(encoding="utf-8")
    assert lb.IMAGE in re.sub(r'"\s*\n\s*"', "", text), "the two pins have drifted apart"


def test_a_name_that_is_not_made_of_name_characters_is_refused() -> None:
    for bad in ("", "-ab12", "ab12; rm -rf /", "r 1", "ab12\n", "a" * 200):
        with pytest.raises(CloneError, match="letters, digits"):
            lb.argv_for_run(bad)
    with pytest.raises(CloneError, match="letters, digits"):
        lb.argv_for_run("ab12", prefix="x y-")
    assert lb.argv_for_run("ab12", prefix="test-box-")[4] == "test-box-ab12"


def test_a_tag_with_no_digest_is_refused() -> None:
    with pytest.raises(CloneError, match="pinned by digest"):
        lb.argv_for_run("ab12", "apache/kafka:4.4.0")


def test_the_container_ends_on_its_own_when_its_script_never_comes() -> None:
    command = lb.argv_for_run("ab12")[-1]
    assert "exit 3" in command and "-gt 600" in command and "sleep 0.1" in command
    assert "-gt 30 ]" in lb.argv_for_run("ab12", wait_seconds=3)[-1]


def test_the_start_script_holds_only_a_port_and_constants() -> None:
    assert lb.start_script(PORT) == (
        "export KAFKA_ADVERTISED_LISTENERS="
        f"INTERNAL://localhost:19092,EXTERNAL://127.0.0.1:{PORT}\n"
    )
    for bad in (0, -1, 65536, True, "49152; rm -rf /", 49152.0):
        with pytest.raises(CloneError):
            lb.start_script(bad)  # type: ignore[arg-type]


# -- what is checked before anything starts ------------------------------------------------------


def test_prepare_looks_and_starts_nothing() -> None:
    docker = FakeDocker()
    plan = broker_of(docker).prepare()
    assert docker.verbs() == ["info", "context inspect", "image inspect"]
    assert plan.pull is False
    assert lb.IMAGE in plan.text and "127.0.0.1" in plan.text and "docker run" in plan.text
    assert "already on this machine" in plan.text


def test_an_image_that_is_not_here_is_pulled_as_part_of_the_command_that_is_shown() -> None:
    docker = FakeDocker(present=False)
    plan = broker_of(docker).prepare()
    assert plan.pull is True
    assert f"docker pull {lb.IMAGE}" in plan.text and "pulled first" in plan.text
    assert docker.verbs() == [
        "info",
        "context inspect",
        "image inspect",
    ], "nothing is pulled before it is agreed"


def test_no_docker_command_is_refused_with_the_way_out() -> None:
    with pytest.raises(CloneUsageError, match="no `docker` command") as caught:
        broker_of(FakeDocker(missing=True)).prepare()
    assert "--to kafka:HOST:PORT" in str(caught.value)


def test_a_daemon_that_does_not_answer_is_refused() -> None:
    with pytest.raises(CloneUsageError, match="daemon does not answer"):
        broker_of(FakeDocker(info=1)).prepare()


def test_a_docker_that_hangs_is_refused_and_does_not_hang_the_command() -> None:
    def hangs(argv: Sequence[str], stdin: Optional[str], timeout: float) -> Any:
        raise subprocess.TimeoutExpired(list(argv), timeout)

    with pytest.raises(CloneUsageError, match="did not answer"):
        lb.LocalBroker(run="ab12", runner=hangs).prepare()


def test_a_daemon_on_another_host_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOCKER_HOST", "tcp://build-box:2375")
    docker = FakeDocker()
    with pytest.raises(CloneUsageError, match="DOCKER_HOST is tcp://") as caught:
        broker_of(docker).prepare()
    assert "build-box" not in str(caught.value), "the address is not echoed"
    assert docker.calls == []
    monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    broker_of(docker).prepare()


# -- start and removal -------------------------------------------------------------------------


def test_a_start_runs_the_commands_in_order_and_writes_the_script_through_stdin() -> None:
    docker = FakeDocker(present=False)
    broker = broker_of(docker)
    address = broker.start(broker.prepare())
    assert address == f"127.0.0.1:{PORT}" and broker.address == address
    assert docker.verbs() == [
        "info",
        "context inspect",
        "image inspect",
        "pull",
        "network create",
        "run",
        "port",
        "exec",
    ]
    assert docker.calls[4][0] == lb.argv_for_network("ab12")
    run_call = docker.calls[5][0]
    assert run_call == lb.argv_for_run("ab12")
    port_call, exec_call = docker.calls[6], docker.calls[7]
    assert port_call[0] == ["docker", "port", CONTAINER, "9092/tcp"]
    assert exec_call[0][:5] == ["docker", "exec", "-i", CONTAINER, "sh"]
    assert exec_call[1] == lb.start_script(PORT), "the script goes through standard input"
    assert str(PORT) not in " ".join(exec_call[0]), "and never through the argument list"


def test_the_broker_is_removed_by_its_id_and_then_its_network_and_only_once() -> None:
    docker = FakeDocker()
    broker = broker_of(docker)
    broker.start(broker.prepare())
    broker.remove()
    broker.remove()
    assert docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]]
    assert docker.networks_removed() == [["docker", "network", "rm", NETWORK]]
    assert docker.verbs().index("rm") < docker.verbs().index("network rm"), "container first"
    assert broker.container is None and broker.network is None


def test_a_block_that_fails_removes_the_broker() -> None:
    docker = FakeDocker()
    with pytest.raises(RuntimeError):
        with broker_of(docker) as broker:
            broker.start(broker.prepare())
            raise RuntimeError("the clone failed")
    assert docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]]


def test_a_run_that_docker_cannot_start_leaves_nothing_behind() -> None:
    docker = FakeDocker(run=125)
    broker = broker_of(docker)
    with pytest.raises(CloneError, match="could not start the broker"):
        broker.start(broker.prepare())
    # No id came back, so the container of this run is removed by its own exact name.
    assert docker.removed() == [["docker", "rm", "-f", "-v", "flux-local-broker-ab12"]]


def test_a_port_that_is_not_the_loopback_is_not_trusted() -> None:
    docker = FakeDocker(port="0.0.0.0:49152\n[::]:49152\n")
    broker = broker_of(docker)
    with pytest.raises(CloneError, match="did not say which loopback port"):
        broker.start(broker.prepare())
    assert docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]]


def test_a_script_that_cannot_be_written_removes_the_broker() -> None:
    docker = FakeDocker(exec_=1)
    broker = broker_of(docker)
    with pytest.raises(CloneError, match="start script could not be written"):
        broker.start(broker.prepare())
    assert docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]]


def test_a_pull_that_fails_starts_nothing() -> None:
    docker = FakeDocker(present=False, pull=1)
    broker = broker_of(docker)
    with pytest.raises(CloneError, match="could not pull"):
        broker.start(broker.prepare())
    assert "run" not in docker.verbs() and docker.removed() == []


def test_a_broker_that_never_answers_is_removed_and_the_log_is_quoted() -> None:
    now = [0.0]
    docker = FakeDocker(logs="Exception in thread main\n")
    broker = lb.LocalBroker(
        run="ab12",
        runner=docker,
        probe=lambda address: False,
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
        clock=lambda: now[0],
        ready_seconds=5.0,
    )
    with pytest.raises(CloneError, match="did not answer in 5 s") as caught:
        broker.start(broker.prepare())
    assert "Exception in thread main" in str(caught.value)
    assert docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]]


def test_a_broker_that_ends_while_it_is_awaited_is_removed_at_once() -> None:
    docker = FakeDocker(running="false", logs="OutOfMemoryError\n")
    broker = broker_of(docker, ready=False)
    with pytest.raises(CloneError, match="ended before it was ready") as caught:
        broker.start(broker.prepare())
    assert "OutOfMemoryError" in str(caught.value)
    assert docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]]


def test_an_interrupt_while_the_broker_is_awaited_removes_it() -> None:
    docker = FakeDocker()

    def interrupted(address: str) -> bool:
        raise KeyboardInterrupt

    broker = lb.LocalBroker(run="ab12", runner=docker, probe=interrupted, sleep=lambda s: None)
    with pytest.raises(KeyboardInterrupt):
        broker.start(broker.prepare())
    assert docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]]


def test_a_termination_signal_while_the_broker_is_awaited_removes_it_and_gives_the_handler_back() -> (
    None
):
    import os
    import signal

    docker = FakeDocker()
    before = signal.getsignal(signal.SIGTERM)

    def terminated(address: str) -> bool:
        os.kill(os.getpid(), signal.SIGTERM)
        return False

    broker = lb.LocalBroker(run="ab12", runner=docker, probe=terminated, sleep=lambda s: None)
    with pytest.raises(SystemExit) as caught, lb.terminate_as_exit():
        broker.start(broker.prepare())
    assert caught.value.code == 128 + int(signal.SIGTERM)
    assert docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]]
    assert signal.getsignal(signal.SIGTERM) is before


def test_a_removal_that_fails_says_how_to_do_it_by_hand(
    capsys: pytest.CaptureFixture[str],
) -> None:
    docker = FakeDocker(rm=1)
    broker = broker_of(docker)
    broker.start(broker.prepare())
    broker.remove()
    assert f"docker rm -f -v {CONTAINER}" in capsys.readouterr().err


def test_the_container_log_is_made_printable_before_it_is_quoted() -> None:
    docker = FakeDocker(running="false", logs="bad \x1b[31mred\x1b[0m line\n")
    broker = broker_of(docker, ready=False)
    with pytest.raises(CloneError) as caught:
        broker.start(broker.prepare())
    assert "\x1b" not in str(caught.value)


# -- the clone up flow -------------------------------------------------------------------------


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"))


@pytest.fixture(autouse=True)
def grade(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "flux_engine.stages.deliver.privacy_grade_of",
        lambda *args, **kwargs: RecordedGrade(grade="P1"),
    )


@pytest.fixture(autouse=True)
def default_signal_handlers() -> Any:
    """Start each test with the three handlers a terminal session has.

    A process started in the background, or under ``nohup``, begins with SIGINT or SIGHUP
    ignored, and ``terminate_as_exit`` leaves an ignored signal ignored on purpose, so a test
    that sends itself one would otherwise depend on how pytest was started.
    """
    import signal

    numbers = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    before = {n: signal.getsignal(n) for n in numbers}
    for n in numbers:
        signal.signal(n, signal.default_int_handler if n == signal.SIGINT else signal.SIG_DFL)
    yield
    for n, handler in before.items():
        signal.signal(n, handler if handler is not None else signal.SIG_DFL)


class Wiring:
    """The fake Docker and the fake Kafka a ``clone up --local`` runs against."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, docker: FakeDocker) -> None:
        self.docker = docker
        self.kafka = FakeBroker()
        self.opened: List[str] = []
        monkeypatch.setattr(
            "flux_engine.clone._local_broker.LocalBroker",
            functools.partial(
                lb.LocalBroker, runner=docker, probe=lambda a: True, sleep=lambda s: None
            ),
        )
        monkeypatch.setattr("flux_engine.clone._kafka_target.open_kafka_target", self._open)

    def _open(self, target: str, options: Dict[str, str]) -> KafkaRowTarget:
        self.opened.append(target)
        settings = KafkaSettings.parse(
            target, {"audience": "internal", "topic-prefix": "sim.", **options}
        )
        return KafkaRowTarget(settings, broker=self.kafka, clock=FakeClock(WALL), prefix_given=True)


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch) -> Wiring:
    return Wiring(monkeypatch, FakeDocker())


def up(recorded: Recorded, where: Path, **named: Any) -> Any:
    from flux_engine.clone import stages

    return stages.up_stage(
        recorded.bundle,
        ticks=2,
        clone_dir=where / "clone",
        state_dir=where / "state",
        to_options={"audience": "internal"},
        local=True,
        **named,
    )


def test_a_local_clone_goes_to_the_broker_that_was_started_and_the_broker_is_removed(
    recorded: Recorded, tmp_path: Path, wired: Wiring
) -> None:
    shown: List[str] = []
    result = up(recorded, tmp_path, confirm_local=lambda text: shown.append(text) or True)
    assert result.success, result.stderr
    # The target is opened for its options and the gate at a stand-in address, then at the broker's.
    assert wired.opened == ["127.0.0.1:9092", f"127.0.0.1:{PORT}"]
    assert len(shown) == 1 and lb.IMAGE in shown[0], "what runs is shown once, before it starts"
    assert wired.docker.verbs()[:3] == ["info", "context inspect", "image inspect"]
    assert wired.docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]]
    assert wired.docker.networks_removed() == [["docker", "network", "rm", NETWORK]]
    assert wired.docker.verbs()[-2:] == ["rm", "network rm"]
    assert [r for r in wired.kafka.topics if r.endswith(".progress")], "the clone's ticks were sent"


def test_nothing_is_started_when_the_person_declines(
    recorded: Recorded, tmp_path: Path, wired: Wiring
) -> None:
    result = up(recorded, tmp_path, confirm_local=lambda text: False)
    assert result.exit_code == 2 and "declined" in result.stderr
    assert wired.docker.verbs() == ["info", "context inspect", "image inspect"]
    assert not (tmp_path / "clone").exists()


def test_a_call_with_nobody_to_ask_is_refused_and_starts_nothing(
    recorded: Recorded, tmp_path: Path, wired: Wiring
) -> None:
    result = up(recorded, tmp_path)
    assert result.exit_code == 2 and "nothing was given to ask" in result.stderr
    assert wired.docker.calls == [], "refused before the genesis run and before any Docker call"
    assert not (tmp_path / "state").exists() and not (tmp_path / "clone").exists()


def test_a_run_the_gate_refuses_starts_no_container_and_looks_for_no_docker(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.undo()
    docker = FakeDocker()
    Wiring(monkeypatch, docker)
    result = up(recorded, tmp_path, confirm_local=lambda text: True)
    assert not result.success and result.error_code == "FLX-3512"
    assert docker.calls == [], "the gate comes before any Docker call"
    assert not (tmp_path / "clone").exists()


def test_options_that_are_refused_stop_the_call_before_the_genesis_and_docker(
    recorded: Recorded, tmp_path: Path, wired: Wiring
) -> None:
    from flux_engine.clone import stages

    result = stages.up_stage(
        recorded.bundle,
        ticks=1,
        clone_dir=tmp_path / "clone",
        state_dir=tmp_path / "state",
        to_options={"audience": "internal", "sasl-password": "hunter2"},
        local=True,
        confirm_local=lambda text: True,
    )
    assert not result.success and "hunter2" not in result.stderr
    assert wired.docker.calls == [] and not (tmp_path / "state").exists()


def test_local_and_to_are_two_ways_to_name_the_target(
    recorded: Recorded, tmp_path: Path, wired: Wiring
) -> None:
    result = up(recorded, tmp_path, to="kafka:somewhere:9092", confirm_local=lambda text: True)
    assert result.exit_code == 2 and "--local and --to" in result.stderr
    assert wired.docker.calls == []


def test_no_docker_means_no_clone_and_the_way_out(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Wiring(monkeypatch, FakeDocker(missing=True))
    result = up(recorded, tmp_path, confirm_local=lambda text: True)
    assert result.exit_code == 2 and "--to kafka:HOST:PORT" in result.stderr
    assert not (tmp_path / "clone").exists()


def test_a_broker_that_will_not_start_leaves_no_clone_and_no_container(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = FakeDocker(exec_=1)
    Wiring(monkeypatch, docker)
    result = up(recorded, tmp_path, confirm_local=lambda text: True)
    assert result.exit_code == 1 and "start script" in result.stderr
    assert docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]]
    assert not (tmp_path / "clone").exists()


def test_a_refusal_after_the_clone_was_made_removes_the_broker_and_says_the_broker_is_gone(
    recorded: Recorded, tmp_path: Path, wired: Wiring
) -> None:
    wired.kafka.add_topic(DATA_TOPIC, retention_ms="86400000")
    result = up(recorded, tmp_path, confirm_local=lambda text: True)
    assert not result.success and result.error_code == "FLX-3514"
    assert wired.docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]]
    resume_hint = result.stderr.split("fluxsim clone resume", 1)[-1]
    assert "the local broker is gone" in result.stderr and "--local" not in resume_hint


def test_an_interrupt_during_the_clone_removes_the_broker(
    recorded: Recorded, tmp_path: Path, wired: Wiring, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(*args: Any, **kwargs: Any) -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr("flux_engine.clone.run.start_clone", interrupted)
    with pytest.raises(KeyboardInterrupt):
        up(recorded, tmp_path, confirm_local=lambda text: True)
    assert wired.docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]]


def test_a_termination_signal_during_the_clone_removes_the_broker(
    recorded: Recorded, tmp_path: Path, wired: Wiring, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import signal

    before = signal.getsignal(signal.SIGTERM)

    def terminated(*args: Any, **kwargs: Any) -> Any:
        os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr("flux_engine.clone.run.start_clone", terminated)
    with pytest.raises(SystemExit):
        up(recorded, tmp_path, confirm_local=lambda text: True)
    assert wired.docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]]
    assert signal.getsignal(signal.SIGTERM) is before


def test_the_facade_and_mcp_do_not_take_local_or_a_target() -> None:
    import inspect

    from flux_engine import engine
    from flux_engine.mcp.tools import ToolSet

    named = {"local", "confirm_local", "to", "to_options", "yes", "to_opt"}
    for function in (
        engine.clone_up,
        ToolSet.clone_up_prepare,
        ToolSet.clone_up_complete,
        ToolSet._up,
    ):
        assert not set(inspect.signature(function).parameters) & named, function.__name__
    source = (Path(engine.__file__)).read_text(encoding="utf-8")
    assert "local=" not in source.split("async def clone_up", 1)[1].split("async def ", 1)[0]


# -- a detached start --------------------------------------------------------------------------


class Spawned:
    """A stand-in for the child process of a detached start."""

    def __init__(self) -> None:
        self.argv: List[str] = []
        self.pid = 4242
        self.wait: Optional[float] = None

    def spawn(self, argv: Sequence[str], stderr: Any = None) -> "Spawned":
        self.argv = list(argv)
        return self


def detach(
    recorded: Recorded,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    docker: FakeDocker,
    confirm: Any,
) -> Tuple[Any, Spawned]:
    from flux_engine.clone import stages

    child = Spawned()

    def waited(clone: Any, process: Any, seconds: float, *args: Any, **kwargs: Any) -> None:
        child.wait = seconds

    monkeypatch.setattr(stages, "_spawn_clone_up", child.spawn)
    monkeypatch.setattr(stages, "_await_first_ack", waited)
    monkeypatch.setattr(stages, "_require_detach_possible", lambda: None)
    Wiring(monkeypatch, docker)
    result = stages.up_stage(
        recorded.bundle,
        clone_dir=tmp_path / "clone",
        state_dir=tmp_path / "state",
        pace="x3600",
        detach=True,
        to_options={"audience": "internal"},
        local=True,
        confirm_local=confirm,
    )
    return result, child


def test_a_detached_start_asks_here_and_hands_the_child_the_broker_to_start(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = FakeDocker()
    shown: List[str] = []
    result, child = detach(
        recorded, tmp_path, monkeypatch, docker, lambda text: shown.append(text) or True
    )
    assert result.success, result.stderr
    # The child names its own container, so what is shown does not name one this process made up.
    assert len(shown) == 1 and "flux-local-broker-<run>" in shown[0]
    assert re.search(r"flux-local-broker-[0-9a-f]{16}", shown[0]) is None
    assert child.wait is not None and child.wait > 1_000, "the child may pull the image first"
    assert "--local" in child.argv and "--yes" in child.argv
    assert "--to-opt=audience=internal" in child.argv
    assert not any(part.startswith("--to=") for part in child.argv)
    # The process that hands the run over starts no container and removes none: the broker is the
    # child's, so this process ending early cannot take it from a child that is still using it.
    assert docker.verbs() == ["info", "context inspect", "image inspect"]
    assert docker.removed() == []


def test_a_detached_start_that_is_declined_starts_no_child(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = FakeDocker()
    result, child = detach(recorded, tmp_path, monkeypatch, docker, lambda text: False)
    assert result.exit_code == 2 and child.argv == []
    assert docker.verbs() == ["info", "context inspect", "image inspect"]


def test_the_child_that_runs_the_clone_owns_the_broker_and_removes_it_when_it_ends(
    recorded: Recorded,
    tmp_path: Path,
    wired: Wiring,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from flux_engine.cli import main

    code = main(
        [
            "clone",
            "up",
            str(recorded.bundle),
            "--ticks",
            "2",
            "--clone-dir",
            str(tmp_path / "clone"),
            "--state-dir",
            str(tmp_path / "state"),
            "--local",
            "--yes",
            "--to-opt",
            "audience=internal",
        ]
    )
    err = capsys.readouterr().err
    assert code == 0, err
    assert wired.docker.verbs().count("run") == 1 and wired.docker.verbs()[-2:] == [
        "rm",
        "network rm",
    ]
    assert wired.docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]]
    assert lb.IMAGE in err and "docker run" in err, "the commands are shown even with --yes"


# -- the command line --------------------------------------------------------------------------


def cli(argv: List[str], capsys: pytest.CaptureFixture[str]) -> Tuple[int, str, str]:
    from flux_engine.cli import main

    code = main(argv)
    out, err = capsys.readouterr()
    return code, out, err


class Terminal:
    """A standard input that is, or is not, a terminal, and says what it is given."""

    def __init__(self, answer: str, tty: bool = True) -> None:
        self.answer, self.tty = answer, tty

    def isatty(self) -> bool:
        return self.tty

    def readline(self) -> str:
        return self.answer


def local_argv(recorded: Recorded, where: Path, *extra: str) -> List[str]:
    return [
        "clone",
        "up",
        str(recorded.bundle),
        "--ticks",
        "1",
        "--clone-dir",
        str(where / "clone"),
        "--state-dir",
        str(where / "state"),
        "--local",
        "--to-opt",
        "audience=internal",
        *extra,
    ]


def test_with_no_terminal_and_no_yes_nothing_is_started(
    recorded: Recorded,
    tmp_path: Path,
    wired: Wiring,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "stdin", Terminal("y\n", tty=False))
    code, _, err = cli(local_argv(recorded, tmp_path), capsys)
    assert code == 2 and "no terminal to ask at" in err and "--yes" in err
    assert wired.docker.calls == [], "refused before the genesis run and before any Docker call"
    assert not (tmp_path / "state").exists() and not (tmp_path / "clone").exists()


@pytest.mark.parametrize("answer", ["", "n\n", "no\n", "yes please\n", "\n"])
def test_anything_but_a_yes_at_the_prompt_is_a_no(
    recorded: Recorded,
    tmp_path: Path,
    wired: Wiring,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
) -> None:
    monkeypatch.setattr(sys, "stdin", Terminal(answer))
    code, _, err = cli(local_argv(recorded, tmp_path), capsys)
    assert code == 2 and "declined" in err and "Start it? [y/N]" in err
    assert wired.docker.verbs() == ["info", "context inspect", "image inspect"]


@pytest.mark.parametrize("answer", ["y\n", "Y\n", "yes\n", " YES \n"])
def test_a_yes_at_the_prompt_starts_the_broker(
    recorded: Recorded,
    tmp_path: Path,
    wired: Wiring,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
) -> None:
    monkeypatch.setattr(sys, "stdin", Terminal(answer))
    code, _, err = cli(local_argv(recorded, tmp_path), capsys)
    assert code == 0, err
    assert wired.docker.verbs().count("run") == 1 and wired.docker.removed()


def test_yes_without_local_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    code, _, err = cli(["clone", "up", "--ticks", "1", "--yes"], capsys)
    assert code == 2 and "--yes agrees to what --local starts" in err
    assert not any(tmp_path.iterdir())


def test_local_and_to_together_are_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    code, _, err = cli(
        ["clone", "up", "--ticks", "1", "--local", "--yes", "--to", "kafka:a:9092"], capsys
    )
    assert code == 2 and "--local and --to" in err
    assert not any(tmp_path.iterdir())


def test_resume_does_not_take_local(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    code, _, err = cli(["clone", "resume", "somewhere", "--local"], capsys)
    assert code == 2 and "--local is for clone up" in err and "broker of your own" in err
    assert not any(tmp_path.iterdir())


def test_the_demo_world_is_refused_before_the_genesis_run_and_before_docker(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = FakeDocker()
    Wiring(monkeypatch, docker)
    monkeypatch.chdir(tmp_path)
    code, _, err = cli(
        ["clone", "up", "--ticks", "1", "--local", "--yes", "--to-opt", "audience=internal"],
        capsys,
    )
    assert code == 2 and "FLX-3512" in err and "pins a profile" in err
    assert docker.calls == []
    assert not any(tmp_path.iterdir()), "no state directory: nothing ran"


def test_the_help_of_local_says_what_it_needs_and_that_the_demo_world_is_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from flux_engine.cli import main

    with pytest.raises(SystemExit):
        main(["clone", "up", "--help"])
    text = re.sub(r"\s+", " ", capsys.readouterr().out)
    assert "--local" in text and "the built-in demo world is refused" in text
    assert "remove it when the run ends" in text


# -- what the review found ---------------------------------------------------------------------


def test_a_docker_context_that_points_elsewhere_is_refused() -> None:
    docker = FakeDocker(context="ssh://build-box")
    with pytest.raises(CloneUsageError, match="docker context in use is ssh://") as caught:
        broker_of(docker).prepare()
    assert "build-box" not in str(caught.value), "the address is not echoed"
    assert docker.verbs() == ["info", "context inspect"]


def test_the_endpoint_in_use_is_shown_in_what_is_confirmed() -> None:
    plan = broker_of(FakeDocker(context="unix:///home/me/.docker/run/docker.sock")).prepare()
    assert "docker   unix:///home/me/.docker/run/docker.sock" in plan.text
    assert "older than 28" not in plan.text


def test_an_old_engine_is_told_what_loopback_means_on_it_and_an_old_desktop_is_not() -> None:
    old = broker_of(FakeDocker(server="27.5.1|Ubuntu 22.04")).prepare().text
    warning = old.split("warning", 1)[1].split("\n", 1)[0]
    assert "version 27.5.1" in warning and "Docker Engine before 28.0" in warning
    assert "same network segment" in warning and "may" not in warning
    desktop = broker_of(FakeDocker(server="27.5.1|Docker Desktop")).prepare().text
    assert "Docker Engine before 28.0" not in desktop
    unreadable = broker_of(FakeDocker(server="|")).prepare().text
    assert "Docker Engine before 28.0" not in unreadable


def test_an_image_inspect_that_hangs_is_a_refusal_and_not_a_traceback() -> None:
    hang = subprocess.TimeoutExpired(["docker"], 60)
    with pytest.raises(CloneUsageError, match="image inspect` did not answer"):
        broker_of(FakeDocker(raises={"image inspect": hang})).prepare()


def test_a_docker_run_that_times_out_is_a_refusal_and_the_container_is_removed_by_its_name() -> (
    None
):
    docker = FakeDocker(raises={"run": subprocess.TimeoutExpired(["docker"], 60)})
    broker = broker_of(docker)
    plan = broker.prepare()
    with pytest.raises(CloneError, match="a docker call failed: it did not answer in 60 s"):
        broker.start(plan)
    assert docker.removed() == [["docker", "rm", "-f", "-v", "flux-local-broker-ab12"]]


def test_an_interrupt_while_docker_run_is_in_flight_removes_the_container_by_its_name() -> None:
    docker = FakeDocker(raises={"run": KeyboardInterrupt()})
    broker = broker_of(docker)
    plan = broker.prepare()
    with pytest.raises(KeyboardInterrupt):
        broker.start(plan)
    assert docker.removed() == [["docker", "rm", "-f", "-v", "flux-local-broker-ab12"]]


def test_a_pull_that_times_out_is_a_refusal_and_not_a_traceback() -> None:
    docker = FakeDocker(present=False, raises={"pull": subprocess.TimeoutExpired(["docker"], 600)})
    broker = broker_of(docker)
    with pytest.raises(CloneError, match="a docker call failed"):
        broker.start(broker.prepare())
    assert "run" not in docker.verbs()


def test_a_hang_up_while_the_broker_is_awaited_removes_it_and_gives_the_handler_back() -> None:
    import os
    import signal

    docker = FakeDocker()
    before = signal.getsignal(signal.SIGHUP)

    def hung_up(address: str) -> bool:
        os.kill(os.getpid(), signal.SIGHUP)
        return False

    broker = lb.LocalBroker(run="ab12", runner=docker, probe=hung_up, sleep=lambda s: None)
    with pytest.raises(SystemExit) as caught, lb.terminate_as_exit():
        broker.start(broker.prepare())
    assert caught.value.code == 128 + int(signal.SIGHUP)
    assert docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]]
    assert signal.getsignal(signal.SIGHUP) is before


def test_a_signal_that_arrives_during_the_removal_is_ignored_and_the_removal_is_finished() -> None:
    import os
    import signal

    class SignalsDuringRemoval(FakeDocker):
        def __call__(self, argv: Sequence[str], stdin: Optional[str], timeout: float) -> Any:
            if list(argv)[1] == "rm":
                os.kill(os.getpid(), signal.SIGTERM)
                os.kill(os.getpid(), signal.SIGINT)
                os.kill(os.getpid(), signal.SIGHUP)
            return super().__call__(argv, stdin, timeout)

    docker = SignalsDuringRemoval()
    before = {n: signal.getsignal(n) for n in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    broker = broker_of(docker)
    broker.start(broker.prepare())
    with lb.terminate_as_exit():
        broker.remove()  # the process is not ended by the three signals sent inside it
    assert docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]]
    assert broker.container is None
    assert {n: signal.getsignal(n) for n in before} == before


def test_a_removal_that_failed_keeps_the_id_and_is_tried_again(
    capsys: pytest.CaptureFixture[str],
) -> None:
    docker = FakeDocker(rm=1)
    broker = broker_of(docker)
    broker.start(broker.prepare())
    broker.remove()
    assert broker.container == CONTAINER
    docker.rm = 0
    broker.remove()
    assert broker.container is None and len(docker.removed()) == 2
    assert f"docker rm -f -v {CONTAINER}" in capsys.readouterr().err


def test_a_close_that_is_cut_short_still_removes_the_broker(
    recorded: Recorded, tmp_path: Path, wired: Wiring, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cut_short(self: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(KafkaRowTarget, "close", cut_short)
    with pytest.raises(KeyboardInterrupt):
        up(recorded, tmp_path, confirm_local=lambda text: True)
    assert wired.docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]]


def test_the_broker_is_given_a_heap_below_its_memory_limit() -> None:
    argv = lb.argv_for_run("ab12")
    assert "KAFKA_HEAP_OPTS=-Xms128m -Xmx512m" in argv and argv[argv.index("--memory") + 1] == "1g"


def test_a_resume_names_its_refusal_of_local_in_its_help(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from flux_engine.cli import main

    with pytest.raises(SystemExit):
        main(["clone", "resume", "--help"])
    assert "==SUPPRESS==" not in capsys.readouterr().out


# -- what the defect scan found ----------------------------------------------------------------


def test_two_signals_that_arrive_together_do_not_cut_the_cleanup_short() -> None:
    import signal
    import threading

    docker = FakeDocker()
    before = {n: signal.getsignal(n) for n in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}

    def terminated_and_hung_up(address: str) -> bool:
        mask = {signal.SIGTERM, signal.SIGHUP}
        me = threading.get_ident()
        signal.pthread_sigmask(signal.SIG_BLOCK, mask)
        try:
            # Sent to this thread, so another thread cannot take them and run the handler here early.
            signal.pthread_kill(me, signal.SIGTERM)
            signal.pthread_kill(me, signal.SIGHUP)
        finally:
            signal.pthread_sigmask(signal.SIG_UNBLOCK, mask)  # both arrive at once
        return False

    broker = lb.LocalBroker(
        run="ab12", runner=docker, probe=terminated_and_hung_up, sleep=lambda s: None
    )
    with pytest.raises(SystemExit), lb.terminate_as_exit():
        broker.start(broker.prepare())
    assert docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]], "the second is ignored"
    assert broker.container is None
    assert {n: signal.getsignal(n) for n in before} == before


def test_the_two_signals_test_leaves_the_signal_mask_as_it_found_it() -> None:
    """With another thread alive, as under a test runner with workers, nothing stays blocked after it.

    A signal sent to the process while one thread blocks it may land on another thread, and its
    handler then runs in the first thread at the very call that sent it. A mask that is only given
    back after that call stays set for every later test in the same process.
    """
    import signal
    import threading

    stop = threading.Event()
    beside = threading.Thread(target=stop.wait, daemon=True)
    beside.start()
    before = signal.pthread_sigmask(signal.SIG_BLOCK, set())
    left = []
    try:
        for _ in range(10):  # which thread takes a signal is up to the system
            test_two_signals_that_arrive_together_do_not_cut_the_cleanup_short()
            left.append(signal.pthread_sigmask(signal.SIG_BLOCK, set()))
            signal.pthread_sigmask(signal.SIG_SETMASK, before)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, before)
        stop.set()
        beside.join()
    assert all(mask == before for mask in left)


def test_an_interrupt_ends_the_run_as_an_exit_and_removes_the_broker() -> None:
    import os
    import signal

    docker = FakeDocker()

    def interrupted(address: str) -> bool:
        os.kill(os.getpid(), signal.SIGINT)
        return False

    broker = lb.LocalBroker(run="ab12", runner=docker, probe=interrupted, sleep=lambda s: None)
    with pytest.raises(SystemExit) as caught, lb.terminate_as_exit():
        broker.start(broker.prepare())
    assert caught.value.code == 128 + int(signal.SIGINT)
    assert docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]]


def test_a_hang_up_that_was_ignored_before_stays_ignored() -> None:
    import os
    import signal

    previous = signal.signal(signal.SIGHUP, signal.SIG_IGN)  # what nohup leaves
    try:
        with lb.terminate_as_exit():
            assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
            os.kill(os.getpid(), signal.SIGHUP)  # the run is not ended
        assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
    finally:
        signal.signal(signal.SIGHUP, previous)


def test_a_handler_that_was_not_set_from_python_is_restored_as_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import signal

    seen: List[Any] = []
    real = signal.signal

    def spy(number: int, handler: Any) -> Any:
        seen.append((number, handler))
        return None if handler not in (signal.SIG_DFL, signal.SIG_IGN) else real(number, handler)

    monkeypatch.setattr(signal, "signal", spy)
    lb._restore({int(signal.SIGTERM): None})
    assert seen == [(int(signal.SIGTERM), signal.SIG_DFL)]


def test_a_container_that_may_exist_with_no_id_is_removed_by_its_name_when_the_id_is_never_seen() -> (
    None
):
    class DiesAfterRun(FakeDocker):
        def __call__(self, argv: Sequence[str], stdin: Optional[str], timeout: float) -> Any:
            done = super().__call__(argv, stdin, timeout)
            if list(argv)[1] == "run":
                raise KeyboardInterrupt  # the call returned in Docker and was cut short here
            return done

    docker = DiesAfterRun()
    broker = broker_of(docker)
    plan = broker.prepare()
    with pytest.raises(KeyboardInterrupt):
        broker.start(plan)
    assert docker.removed() == [["docker", "rm", "-f", "-v", "flux-local-broker-ab12"]]


def test_a_removal_by_name_that_fails_says_how_to_do_it_by_hand(
    capsys: pytest.CaptureFixture[str],
) -> None:
    docker = FakeDocker(run=125, rm=1)
    broker = broker_of(docker)
    with pytest.raises(CloneError):
        broker.start(broker.prepare())
    assert "docker rm -f -v flux-local-broker-ab12" in capsys.readouterr().err


def test_the_address_is_printed_when_the_broker_is_up(capsys: pytest.CaptureFixture[str]) -> None:
    broker = broker_of(FakeDocker())
    broker.start(broker.prepare())
    err = capsys.readouterr().err
    assert f"flux-local-broker-ab12 is up at 127.0.0.1:{PORT}" in err and "removed" in err


def test_a_start_script_that_cannot_be_written_quotes_the_reason_docker_gave() -> None:
    broker = broker_of(FakeDocker(exec_=1))
    with pytest.raises(CloneError, match="docker said no"):
        broker.start(broker.prepare())


def test_a_context_that_cannot_be_read_is_refused_and_not_taken_for_a_local_one() -> None:
    for broken in (
        FakeDocker(context=""),
        FakeDocker(raises={"context inspect": subprocess.TimeoutExpired(["docker"], 60)}),
        FakeDocker(raises={"context inspect": PermissionError("docker")}),
    ):
        with pytest.raises(CloneUsageError, match="did not say which docker endpoint"):
            broker_of(broken).prepare()


def test_a_docker_that_cannot_be_run_is_a_refusal_and_not_a_traceback() -> None:
    for broken in (
        FakeDocker(raises={"info": PermissionError("docker")}),
        FakeDocker(raises={"image inspect": PermissionError("docker")}),
    ):
        with pytest.raises(CloneUsageError, match="could not be run"):
            broker_of(broken).prepare()


def test_output_that_is_not_text_does_not_stop_the_command() -> None:
    done = lb._run_docker(
        [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'ok \\xff bad')"], None, 30
    )
    assert done.returncode == 0 and done.stdout.startswith("ok ")


def test_the_confirmation_names_the_network_and_every_call_that_can_run() -> None:
    text = broker_of(FakeDocker()).prepare().text
    assert "a bridge network made for the run: no other container is on it" in text
    assert "docker network create --label flux.local-broker=ab12 flux-local-broker-ab12" in text
    assert "docker network rm <network-id>" in text
    assert (
        "docker network rm flux-local-broker-ab12" in text
    ), "by name, if its creation is cut short"
    for call in ("docker info", "docker context inspect", "docker image inspect"):
        assert call in text
    assert "docker inspect and docker logs" in text
    assert "docker rm -f -v flux-local-broker-ab12" in text


def test_an_image_that_is_not_a_digest_reference_is_refused() -> None:
    for bad in (
        "apache/kafka:4.4.0",
        "--volume=/:/h@sha256:" + "a" * 64,
        "apache/kafka@sha256:short",
        "apache/kafka@sha256:" + "a" * 64 + " --privileged",
        "",
    ):
        with pytest.raises(CloneError, match="pinned by digest"):
            lb.argv_for_run("ab12", bad)
    lb.argv_for_run("ab12", "apache/kafka@sha256:" + "a" * 64)


@pytest.mark.parametrize(
    "option",
    [
        "security-protocol=SASL_SSL",
        "sasl-username-env=U",
        "sasl-mechanism=PLAIN",
        "mtls-certificate-location=/x",
        "oauth-endpoint=https://x",
        "ssl-ca-location=/x",
        "registry=http://r",
        "registry-token-env=T",
        "replication-factor=3",
    ],
)
def test_options_for_a_login_tls_a_registry_or_more_replicas_are_refused_before_anything_runs(
    option: str, recorded: Recorded, tmp_path: Path, wired: Wiring
) -> None:
    from flux_engine.clone import stages

    name, _, value = option.partition("=")
    result = stages.up_stage(
        recorded.bundle,
        ticks=1,
        clone_dir=tmp_path / "clone",
        state_dir=tmp_path / "state",
        to_options={"audience": "internal", name: value},
        local=True,
        confirm_local=lambda text: True,
    )
    assert result.exit_code == 2 and f"--to-opt {name} is for a broker of your own" in result.stderr
    assert wired.docker.calls == [] and not (tmp_path / "state").exists()


def test_options_the_local_broker_can_take_are_accepted(
    recorded: Recorded, tmp_path: Path, wired: Wiring
) -> None:
    from flux_engine.clone import stages

    result = stages.up_stage(
        recorded.bundle,
        ticks=1,
        clone_dir=tmp_path / "clone",
        state_dir=tmp_path / "state",
        to_options={"audience": "internal", "replication-factor": "1", "retention": "forever"},
        local=True,
        confirm_local=lambda text: True,
    )
    assert result.success, result.stderr


def test_a_closed_standard_input_is_no_terminal_and_not_a_crash(
    recorded: Recorded,
    tmp_path: Path,
    wired: Wiring,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "stdin", None)
    code, _, err = cli(local_argv(recorded, tmp_path), capsys)
    assert code == 2 and "no terminal to ask at" in err
    assert wired.docker.calls == []


def test_a_termination_signal_during_the_real_clone_stops_it_cleanly_and_removes_the_broker(
    recorded: Recorded, tmp_path: Path, wired: Wiring, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The clone's own handler takes the signal, the clone stops after its tick, the broker goes."""
    import os
    import signal

    from flux_engine.clone import stages

    before = {n: signal.getsignal(n) for n in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    real_tick = KafkaRowTarget.tick
    sent: List[int] = []

    def tick_then_terminate(self: Any, tick: int, *args: Any, **kwargs: Any) -> Any:
        real_tick(self, tick, *args, **kwargs)
        if tick == 2 and not sent:
            sent.append(tick)
            os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr(KafkaRowTarget, "tick", tick_then_terminate)
    result = stages.up_stage(
        recorded.bundle,
        ticks=6,
        clone_dir=tmp_path / "clone",
        state_dir=tmp_path / "state",
        to_options={"audience": "internal"},
        local=True,
        confirm_local=lambda text: True,
    )
    assert result.success, result.stderr
    assert sent == [2] and result.artifacts["tick"] < 6, "the clone stopped on the signal"
    assert wired.docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]]
    assert {n: signal.getsignal(n) for n in before} == before


# -- the broker's own network ------------------------------------------------------------------


def test_the_network_command_is_pinned_exactly() -> None:
    assert lb.argv_for_network("ab12") == [
        "docker",
        "network",
        "create",
        "--label",
        "flux.local-broker=ab12",
        "flux-local-broker-ab12",
    ]
    with pytest.raises(CloneError, match="letters, digits"):
        lb.argv_for_network("ab12; rm", prefix="x-")


def test_the_network_is_made_before_the_container_and_both_leave_by_their_ids() -> None:
    docker = FakeDocker()
    broker = broker_of(docker)
    broker.start(broker.prepare())
    verbs = docker.verbs()
    assert verbs.index("network create") < verbs.index("run")
    assert broker.network == NETWORK and broker.container == CONTAINER
    broker.remove()
    assert docker.removed() == [["docker", "rm", "-f", "-v", CONTAINER]]
    assert docker.networks_removed() == [["docker", "network", "rm", NETWORK]]


def test_a_network_that_cannot_be_made_stops_the_start_before_any_container() -> None:
    docker = FakeDocker(net=1, net_ls="")
    broker = broker_of(docker)
    with pytest.raises(CloneError, match="could not make the broker's network"):
        broker.start(broker.prepare())
    assert "run" not in docker.verbs() and docker.removed() == []
    assert docker.networks_removed() == [], "nothing was made, so nothing is removed"


def test_a_container_that_cannot_start_is_removed_by_name_and_then_the_network_by_its_id() -> None:
    docker = FakeDocker(run=125)
    broker = broker_of(docker)
    with pytest.raises(CloneError, match="could not start the broker"):
        broker.start(broker.prepare())
    assert docker.removed() == [["docker", "rm", "-f", "-v", "flux-local-broker-ab12"]]
    assert docker.networks_removed() == [["docker", "network", "rm", NETWORK]]
    assert docker.verbs().index("rm") < docker.verbs().index("network rm"), "container first"


def test_an_interrupt_while_the_network_is_being_made_removes_it_by_its_name() -> None:
    docker = FakeDocker(raises={"network create": KeyboardInterrupt()})
    broker = broker_of(docker)
    with pytest.raises(KeyboardInterrupt):
        broker.start(broker.prepare())
    assert "run" not in docker.verbs()
    assert docker.networks_removed() == [["docker", "network", "rm", "flux-local-broker-ab12"]]


def test_a_network_that_was_never_made_is_not_removed_by_name() -> None:
    docker = FakeDocker(raises={"network create": KeyboardInterrupt()}, net_ls="")
    broker = broker_of(docker)
    with pytest.raises(KeyboardInterrupt):
        broker.start(broker.prepare())
    assert docker.networks_removed() == []


def test_a_network_stays_while_its_container_does_and_both_are_named_for_hand_removal(
    capsys: pytest.CaptureFixture[str],
) -> None:
    docker = FakeDocker(rm=1)
    broker = broker_of(docker)
    broker.start(broker.prepare())
    broker.remove()
    err = capsys.readouterr().err
    assert docker.networks_removed() == [], "a network with its container on it cannot go"
    assert f"docker rm -f -v {CONTAINER}" in err and f"docker network rm {NETWORK}" in err
    assert broker.container == CONTAINER and broker.network == NETWORK
    docker.rm = 0
    broker.remove()
    assert broker.container is None and broker.network is None
    assert docker.networks_removed() == [["docker", "network", "rm", NETWORK]]


def test_a_network_removal_that_fails_says_how_to_do_it_by_hand(
    capsys: pytest.CaptureFixture[str],
) -> None:
    docker = FakeDocker(net_rm=1)
    broker = broker_of(docker)
    broker.start(broker.prepare())
    broker.remove()
    assert f"docker network rm {NETWORK}" in capsys.readouterr().err
    assert broker.container is None and broker.network == NETWORK


def test_the_confirmation_says_what_the_network_closes_and_what_it_does_not() -> None:
    text = broker_of(FakeDocker()).prepare().text
    assert "no other container is on it" in text
    assert "listeners that are not published cannot be reached from other networks" in text
    assert "a container on another network connect to it by the broker's container address" in text
    assert "Docker's default network" not in text
    assert (
        "Do not use --local for data that must not be seen by other containers on this machine."
        in text
    )
