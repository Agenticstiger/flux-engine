# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The cold path of ``fluxsim mcp``, its missing-extra refusal and one real stdio session."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import List

import pytest

pytestmark = pytest.mark.unit

_PROBE = (
    "import sys\n"
    "import flux_engine.cli\n"
    "import flux_engine.mcp\n"
    "import flux_engine.mcp.tools\n"
    "import flux_engine.mcp.server\n"
    "print(sorted(name for name in sys.modules if name == 'mcp' or name.startswith('mcp.')"
    " or name == 'mcp_types'))"
)


def test_importing_the_cli_and_the_server_modules_loads_no_mcp_sdk() -> None:
    result = subprocess.run(
        [sys.executable, "-c", _PROBE], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]", result.stdout + result.stderr


def test_printing_the_help_of_every_command_loads_no_mcp_sdk() -> None:
    probe = (
        "import contextlib, io, sys\n"
        "from flux_engine.cli import main\n"
        "for argv in (['--help'], ['mcp', '--help']):\n"
        "    with contextlib.redirect_stdout(io.StringIO()):\n"
        "        try:\n"
        "            main(argv)\n"
        "        except SystemExit:\n"
        "            pass\n"
        "print([name for name in ('mcp', 'mcp_types') if name in sys.modules])"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]", result.stdout + result.stderr


def test_a_missing_extra_is_a_usage_error_that_names_the_install_step(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import importlib.util

    from flux_engine.cli import main

    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a, **k: None if name == "mcp" else real(name, *a, **k),
    )
    code = main(["mcp", "--root", "."])
    captured = capsys.readouterr()
    assert code == 2
    assert "pip install 'flux-sim-engine[mcp]'" in captured.err
    assert captured.out == ""


def test_an_old_mcp_package_is_a_usage_error_that_names_the_install_step_and_the_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import importlib

    from flux_engine.cli import main

    (tmp_path / "mcp").mkdir()
    (tmp_path / "mcp" / "__init__.py").write_text("")

    def theirs(name: str) -> bool:
        return name == "mcp" or name.startswith(("mcp.", "mcp_"))

    held = {name: module for name, module in sys.modules.items() if theirs(name)}
    for name in held:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    project = tmp_path / "project"
    project.mkdir()
    try:
        code = main(["mcp", "--root", str(project)])
    finally:
        for name in [name for name in sys.modules if theirs(name)]:
            del sys.modules[name]
        sys.modules.update(held)
    captured = capsys.readouterr()
    assert code == 2
    assert "pip install 'flux-sim-engine[mcp]'" in captured.err and ">=2.3" in captured.err
    assert "Traceback" not in captured.err and captured.out == ""


def test_the_install_hint_names_the_distribution_the_project_publishes() -> None:
    import tomllib

    root = Path(__file__).resolve().parents[2]
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    from flux_engine.mcp.server import INSTALL_HINT

    assert INSTALL_HINT == f"pip install '{project['name']}[mcp]'"
    assert "mcp" in project["optional-dependencies"]


def test_a_root_that_is_not_a_directory_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("mcp")
    from flux_engine.cli import main

    assert main(["mcp", "--root", str(tmp_path / "missing")]) == 2
    captured = capsys.readouterr()
    assert "not a directory" in captured.err and captured.out == ""


def test_a_root_that_is_the_top_of_the_file_system_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("mcp")
    from flux_engine.cli import main

    assert main(["mcp", "--root", tmp_path.anchor]) == 2
    captured = capsys.readouterr()
    assert "pass the project directory" in captured.err and captured.out == ""


@pytest.mark.skipif(sys.platform == "win32", reason="the control file is POSIX only")
def test_a_stdio_session_lists_the_tools_and_keeps_standard_output_for_the_protocol(
    tmp_path: Path,
) -> None:
    pytest.importorskip("mcp")
    from mcp.client import Client
    from mcp.client.stdio import StdioServerParameters, stdio_client

    fluxsim = Path(sys.executable).parent / "fluxsim"

    async def go() -> None:
        parameters = StdioServerParameters(
            command=str(fluxsim), args=["mcp", "--root", str(tmp_path)]
        )
        with open(os.devnull, "w") as quiet:
            transport = stdio_client(parameters, errlog=quiet)
            async with Client(transport) as client:
                await session(client)

    async def session(client: Client) -> None:
        names = sorted(tool.name for tool in (await client.list_tools()).tools)
        assert names == ["clone_list", "clone_peek", "clone_status", "clone_try"]
        listed = await client.call_tool("clone_list", {})
        assert listed.structured_content["result"] == {
            "root": ".",
            "clones": [],
            "truncated": False,
            "reasons": [],
        }
        refused = await client.call_tool("clone_status", {"clone_dir": "/etc"})
        assert refused.is_error and "leaves the project root" in refused.content[0].text
        tried = await client.call_tool("clone_try", {"ticks": 1, "rows": 1})
        assert not tried.is_error and tried.structured_content["result"]["kind"] == "try"

    asyncio.run(go())


@pytest.mark.skipif(sys.platform == "win32", reason="the control file is POSIX only")
def test_a_try_over_stdio_writes_nothing_but_protocol_lines_to_standard_output(
    tmp_path: Path,
) -> None:
    import json

    pytest.importorskip("mcp")
    fluxsim = Path(sys.executable).parent / "fluxsim"
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "probe", "version": "0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "clone_try", "arguments": {"ticks": 1, "rows": 1}},
        },
    ]
    server = subprocess.Popen(
        [str(fluxsim), "mcp", "--root", str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    watchdog = threading.Timer(120, server.kill)
    watchdog.start()
    lines: List[str] = []
    try:
        assert server.stdin is not None and server.stdout is not None
        server.stdin.write("".join(json.dumps(request) + "\n" for request in requests))
        server.stdin.flush()
        while True:
            line = server.stdout.readline()
            if not line:
                break
            lines.append(line)
            if json.loads(line).get("id") == 2:
                break
        server.stdin.close()
        server.wait(timeout=30)
    finally:
        watchdog.cancel()
        server.kill()
        server.wait()
    messages = [json.loads(line) for line in lines]
    assert all(message.get("jsonrpc") == "2.0" for message in messages), lines
    answered = {message["id"]: message for message in messages if "id" in message}
    assert set(answered) == {1, 2} and "error" not in answered[2], lines
    assert answered[2]["result"]["isError"] is False
