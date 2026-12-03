# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The package contacts a loopback address and nothing else, and is built to be unable to.

Two checks. One runs the command with the socket calls recorded and asserts every connection
went to ``127.0.0.1`` on a probed port and that no name was ever resolved. The other reads the
source of every module and asserts it imports the standard library and the engine alone, and
none of the modules that fetch, serve, mail or resolve for a program.
"""

from __future__ import annotations

import ast
import importlib
import ipaddress
import pkgutil
import socket
import sys
from argparse import Namespace
from pathlib import Path
from typing import Any, Callable, List, Tuple

import pytest
from stub_server import OLLAMA_LIST, Script, Stub, json_script

import flux_engine_agentic
from flux_engine_agentic.cli import run_models
from flux_engine_agentic.probe import default_ports

pytestmark = pytest.mark.unit

Make = Callable[[Script], Stub]

#: Modules a program uses to reach beyond the machine, to serve, or to mail. The package
#: imports none of them; `http.server` is what the tests' own stub server uses.
FORBIDDEN = (
    "urllib.request",
    "urllib.robotparser",
    "http.server",
    "http.cookiejar",
    "requests",
    "httpx",
    "aiohttp",
    "urllib3",
    "ftplib",
    "smtplib",
    "poplib",
    "imaplib",
    "telnetlib",
    "xmlrpc",
    "socketserver",
    "ssl",
    "webbrowser",
    "subprocess",
    "ctypes",
    "pickle",
)


def _modules() -> List[Any]:
    """Every module of the package, imported."""
    found = [flux_engine_agentic]
    for info in pkgutil.walk_packages(flux_engine_agentic.__path__, "flux_engine_agentic."):
        found.append(importlib.import_module(info.name))
    return found


class Recorder:
    """What the socket module was asked to do while it was watched."""

    def __init__(self) -> None:
        self.connects: List[Tuple[Any, ...]] = []
        self.created: List[Any] = []
        self.lookups: List[Tuple[Any, ...]] = []


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    record = Recorder()
    real_connect = socket.socket.connect
    real_create = socket.create_connection
    real_lookup = socket.getaddrinfo

    def connect(self: socket.socket, address: Any) -> None:
        record.connects.append(address)
        real_connect(self, address)

    def create_connection(address: Any, *args: Any, **kwargs: Any) -> socket.socket:
        record.created.append(address)
        return real_create(address, *args, **kwargs)

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        record.lookups.append((host, *args))
        return real_lookup(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "create_connection", create_connection)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return record


def _assert_only_loopback(record: Recorder, ports: Tuple[int, ...]) -> None:
    assert record.connects, "the command opened no connection at all"
    for address in record.connects:
        host, port = address[0], address[1]
        assert host == "127.0.0.1", address
        assert port in ports, address
    assert record.created == []
    for lookup in record.lookups:
        ipaddress.ip_address(lookup[0])  # a literal address; a name raises ValueError


def test_importing_every_module_opens_no_connection_and_resolves_nothing(
    recorder: Recorder,
) -> None:
    _modules()
    assert recorder.connects == []
    assert recorder.created == []
    assert recorder.lookups == []


def test_the_default_ports_are_probed_on_loopback_and_nothing_else_is_contacted(
    recorder: Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    _modules()
    status = run_models(Namespace(port=None, endpoint=None), environment={}, timeout=10.0)
    assert status == 0
    capsys.readouterr()
    _assert_only_loopback(recorder, default_ports())
    assert sorted({address[1] for address in recorder.connects}) == sorted(default_ports())


def test_a_probe_of_a_server_connects_to_its_loopback_port_only(
    recorder: Recorder, stub: Make, capsys: pytest.CaptureFixture[str]
) -> None:
    server = stub(json_script(OLLAMA_LIST))
    recorder.connects.clear()  # the stub's own listener is not the package's doing
    status = run_models(Namespace(port=[server.port], endpoint=None), environment={}, timeout=10.0)
    assert status == 0
    capsys.readouterr()
    _assert_only_loopback(recorder, (server.port,))
    assert [address[1] for address in recorder.connects] == [server.port]


def test_a_refused_endpoint_opens_no_connection(
    recorder: Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    for endpoint in ("http://localhost:9931", "http://example.com:80", "http://127.0.0.2:9931"):
        assert run_models(Namespace(port=None, endpoint=endpoint), environment={}) == 2
    capsys.readouterr()
    assert recorder.connects == []
    assert recorder.created == []
    assert recorder.lookups == []


def _package_sources() -> List[Path]:
    root = Path(flux_engine_agentic.__file__).resolve().parent
    return sorted(root.rglob("*.py"))


def _imported(tree: ast.AST) -> List[str]:
    """Every module name an import statement of *tree* names, with `from a import b` as a.b too."""
    names: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.append(node.module)
            names.extend(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def test_the_package_has_the_modules_this_test_reads() -> None:
    names = {path.name for path in _package_sources()}
    assert {
        "__init__.py",
        "cli.py",
        "endpoint.py",
        "lock.py",
        "lock_cli.py",
        "probe.py",
    } <= names


@pytest.mark.parametrize("path", _package_sources(), ids=lambda path: path.name)
def test_a_module_imports_only_the_standard_library_and_the_engine(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for name in _imported(tree):
        top = name.split(".")[0]
        assert top in sys.stdlib_module_names or top in (
            "flux_engine",
            "flux_engine_agentic",
        ), f"{path.name} imports {name}"


@pytest.mark.parametrize("path", _package_sources(), ids=lambda path: path.name)
def test_a_module_imports_nothing_that_fetches_serves_or_mails(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for name in _imported(tree):
        for forbidden in FORBIDDEN:
            assert name != forbidden and not name.startswith(
                forbidden + "."
            ), f"{path.name} imports {name}"


@pytest.mark.parametrize("path", _package_sources(), ids=lambda path: path.name)
def test_a_module_reaches_for_no_import_by_name_at_run_time(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            function = node.func
            name = (
                function.attr
                if isinstance(function, ast.Attribute)
                else getattr(function, "id", "")
            )
            assert name not in (
                "__import__",
                "import_module",
                "exec",
                "eval",
            ), f"{path.name} calls {name}"
