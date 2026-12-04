# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The cold path of ``fluxsim mcp``, its missing-extra refusal and one real stdio session."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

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

    asyncio.run(go())
