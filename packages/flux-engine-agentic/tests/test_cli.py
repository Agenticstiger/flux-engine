# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim models`` as the package runs it: the two sections, the steps, the exit statuses."""

from __future__ import annotations

from argparse import Namespace
from typing import Callable

import pytest
from stub_server import LLAMA_CPP_LIST, OLLAMA_LIST, Script, Stub, json_script

from flux_engine_agentic.cli import INSTALL_STEPS, run_models

pytestmark = pytest.mark.unit

Make = Callable[[Script], Stub]

SERVERS = "Servers on this machine (what each reported; unchecked)"


def run(
    capsys: pytest.CaptureFixture[str],
    *,
    port: object = None,
    endpoint: object = None,
    **kwargs: object,
) -> tuple[int, str, str]:
    kwargs.setdefault("environment", {})
    status = run_models(Namespace(port=port, endpoint=endpoint), timeout=10.0, **kwargs)  # type: ignore[arg-type]
    captured = capsys.readouterr()
    return status, captured.out, captured.err


def test_a_server_that_answers_is_listed_with_its_claims_and_exit_is_zero(
    stub: Make, capsys: pytest.CaptureFixture[str]
) -> None:
    server = stub(json_script(LLAMA_CPP_LIST))
    status, out, err = run(capsys, port=[str(server.port)], environment={})
    assert status == 0
    assert err == ""
    assert out.splitlines()[0] == SERVERS
    assert f"127.0.0.1:{server.port}" in out
    assert "answered with 1 model" in out
    assert "the server's claim" in out
    assert "olmo-2-1b-instruct-q8_0.gguf" in out
    assert "size 1580000000 bytes" in out
    assert "parameters 1485000000" in out
    assert "No model server answered" not in out


def test_an_ollama_server_is_listed_without_sizes(
    stub: Make, capsys: pytest.CaptureFixture[str]
) -> None:
    server = stub(json_script(OLLAMA_LIST))
    status, out, _ = run(capsys, port=[server.port], environment={})
    assert status == 0
    assert "olmo2" in out
    assert "size" not in out
    assert "parameters" not in out


def test_a_server_model_is_never_printed_as_locked_and_a_lock_is_the_only_way_to_use_one(
    stub: Make, capsys: pytest.CaptureFixture[str]
) -> None:
    server = stub(json_script(OLLAMA_LIST))
    _, out, _ = run(capsys, port=[server.port], environment={})
    sections = out.split("\n\n")
    assert sections[0].startswith(SERVERS)
    locked = next(section for section in sections if section.startswith("Models in a model lock"))
    assert "olmo2" not in locked
    assert "used only through a model lock" in locked
    assert "olmo2" in sections[0]


def test_when_no_server_answers_the_steps_are_printed_and_the_exit_is_zero(
    unused_port: int, capsys: pytest.CaptureFixture[str]
) -> None:
    status, out, err = run(capsys, port=[unused_port], environment={})
    assert status == 0
    assert err == ""
    assert "No model server answered" in out
    assert "normal state" in out
    for line in INSTALL_STEPS:
        assert line in out
    assert "llama-server --offline --host 127.0.0.1 --port <port> -m <file>" in out
    assert "ollama create <name> -f Modelfile" in out
    assert "FROM" in out
    assert "allenai/OLMo-2-0425-1B-Instruct" in out


def test_the_steps_are_text_only_and_nothing_is_run_or_downloaded(
    unused_port: int, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("a command was started")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    status, out, _ = run(capsys, port=[unused_port], environment={})
    assert status == 0
    assert "fluxsim never runs them and never downloads a model" in out


def test_a_port_with_something_that_gave_no_list_is_named_with_why(
    stub: Make, unused_port: int, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = stub(Script(status=500))
    status, out, _ = run(capsys, port=[broken.port, unused_port], environment={})
    assert status == 0
    assert f"127.0.0.1:{broken.port}" in out
    assert "something is listening but gave no model list" in out
    assert "HTTP status 500" in out
    assert f"no server on 127.0.0.1:{unused_port}" in out
    assert "No model server answered" in out


def test_a_server_among_ports_with_nothing_is_listed_and_no_steps_are_printed(
    stub: Make, unused_port: int, capsys: pytest.CaptureFixture[str]
) -> None:
    server = stub(json_script(LLAMA_CPP_LIST))
    status, out, _ = run(capsys, port=[unused_port, server.port], environment={})
    assert status == 0
    assert f"no server on 127.0.0.1:{unused_port}" in out
    assert "No model server answered" not in out


def test_an_endpoint_alone_is_probed(stub: Make, capsys: pytest.CaptureFixture[str]) -> None:
    server = stub(json_script(OLLAMA_LIST))
    status, out, _ = run(capsys, endpoint=f"http://127.0.0.1:{server.port}/", environment={})
    assert status == 0
    assert "olmo2" in out
    assert len(server.requests) == 1


def test_an_endpoint_with_a_port_option_is_a_usage_error_naming_both(
    stub: Make, capsys: pytest.CaptureFixture[str]
) -> None:
    server = stub(json_script(OLLAMA_LIST))
    status, out, err = run(
        capsys, port=["1"], endpoint=f"http://127.0.0.1:{server.port}", environment={}
    )
    assert status == 2
    assert out == ""
    assert "--endpoint" in err
    assert "--port" in err
    assert server.requests == []


def test_an_endpoint_with_the_port_variable_set_is_a_usage_error_naming_both(
    stub: Make, capsys: pytest.CaptureFixture[str]
) -> None:
    server = stub(json_script(OLLAMA_LIST))
    status, out, err = run(
        capsys,
        endpoint=f"http://127.0.0.1:{server.port}",
        environment={"FLUX_MODEL_PROBE_PORTS": "9931"},
    )
    assert status == 2
    assert out == ""
    assert "--endpoint" in err
    assert "FLUX_MODEL_PROBE_PORTS" in err
    assert server.requests == []


def test_an_empty_port_variable_does_not_conflict_with_an_endpoint(
    stub: Make, capsys: pytest.CaptureFixture[str]
) -> None:
    server = stub(json_script(OLLAMA_LIST))
    status, _, _ = run(
        capsys,
        endpoint=f"http://127.0.0.1:{server.port}",
        environment={"FLUX_MODEL_PROBE_PORTS": ""},
    )
    assert status == 0


def test_a_refused_endpoint_exits_two_with_its_code_and_sends_nothing(
    stub: Make, capsys: pytest.CaptureFixture[str]
) -> None:
    server = stub(json_script(OLLAMA_LIST))
    status, out, err = run(capsys, endpoint=f"http://localhost:{server.port}")
    assert status == 2
    assert out == ""
    assert "FLX-4106" in err
    assert server.requests == []


def test_a_refused_port_list_exits_two_with_its_code(capsys: pytest.CaptureFixture[str]) -> None:
    status, out, err = run(capsys, port=["080"])
    assert status == 2
    assert out == ""
    assert "FLX-4107" in err


def test_a_refused_variable_exits_two_with_its_code(capsys: pytest.CaptureFixture[str]) -> None:
    status, out, err = run(capsys, environment={"FLUX_MODEL_PROBE_PORTS": "1, 2"})
    assert status == 2
    assert out == ""
    assert "FLX-4107" in err
    assert "FLUX_MODEL_PROBE_PORTS" in err


def test_the_variable_sets_the_ports_probed(stub: Make, capsys: pytest.CaptureFixture[str]) -> None:
    server = stub(json_script(OLLAMA_LIST))
    status, out, _ = run(capsys, environment={"FLUX_MODEL_PROBE_PORTS": str(server.port)})
    assert status == 0
    assert "olmo2" in out


def test_a_hostile_model_id_is_escaped_before_it_is_printed(
    stub: Make, capsys: pytest.CaptureFixture[str]
) -> None:
    server = stub(json_script({"data": [{"id": "x\x1b]0;owned\x07\nFLX-0000: forged"}]}))
    status, out, _ = run(capsys, port=[server.port], environment={})
    assert status == 0
    assert "\x1b" not in out
    assert "\x07" not in out
    assert "\nFLX-0000" not in out
