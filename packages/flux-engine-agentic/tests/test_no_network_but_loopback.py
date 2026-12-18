# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The package contacts a loopback address and nothing else, and is built to be unable to.

Two checks. One runs the command with the socket calls recorded and asserts every connection
went to ``127.0.0.1`` on a probed port and that no name was ever resolved. The other reads the
source of every module and asserts it imports the standard library, the engine and flux-stats (a
dependency of the engine) alone, and none of the modules that fetch, serve, mail or resolve for a program.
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


def test_a_call_and_the_conformance_check_connect_to_the_servers_loopback_port_only(
    recorder: Recorder, stub: Make
) -> None:
    from chat_stub import MODEL, honouring

    from flux_engine_agentic.client import ModelClient
    from flux_engine_agentic.conformance import check_conformance
    from flux_engine_agentic.endpoint import Endpoint

    server = stub(honouring())
    recorder.connects.clear()  # the stub's own listener is not the package's doing
    check_conformance(ModelClient(Endpoint.on_port(server.port)), MODEL, deadline=5.0)
    assert len(recorder.connects) == 2  # one connection per call, none for the check itself
    _assert_only_loopback(recorder, (server.port,))
    assert recorder.created == []
    assert recorder.lookups == []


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
        "chat.py",
        "claim.py",
        "cli.py",
        "client.py",
        "conformance.py",
        "endpoint.py",
        "kit.py",
        "kit_check.py",
        "lock.py",
        "lock_cli.py",
        "mlbom.py",
        "probe.py",
        "signing.py",
    } <= names


#: The one module that imports the optional signature library, and only inside a function.
SIGNATURE_LIBRARY = "model_signing"
SIGNATURE_MODULE = "signing.py"


def _imports_inside_functions(tree: ast.AST) -> List[Tuple[str, bool]]:
    """Every imported module name of *tree*, with whether the import sits in a function body."""
    found: List[Tuple[str, bool]] = []

    def visit(node: ast.AST, inside: bool) -> None:
        for child in ast.iter_child_nodes(node):
            deeper = inside or isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            if isinstance(child, ast.Import):
                found.extend((alias.name, deeper) for alias in child.names)
            elif isinstance(child, ast.ImportFrom) and child.level == 0 and child.module:
                found.append((child.module, deeper))
            visit(child, deeper)

    visit(tree, False)
    return found


@pytest.mark.parametrize("path", _package_sources(), ids=lambda path: path.name)
def test_a_module_imports_only_the_standard_library_and_the_engine(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for name, inside_function in _imports_inside_functions(tree):
        top = name.split(".")[0]
        if top == SIGNATURE_LIBRARY:
            assert (
                path.name == SIGNATURE_MODULE and inside_function
            ), f"{path.name} imports {name}, which only {SIGNATURE_MODULE} may, inside a function"
            continue
        assert top in sys.stdlib_module_names or top in (
            "flux_engine",
            "flux_engine_agentic",
            "flux_stats",
        ), f"{path.name} imports {name}"


def test_the_signature_library_is_imported_in_one_module_and_not_at_module_level() -> None:
    importers = {
        path.name
        for path in _package_sources()
        for name, _ in _imports_inside_functions(ast.parse(path.read_text(encoding="utf-8")))
        if name.split(".")[0] == SIGNATURE_LIBRARY
    }
    assert importers == {SIGNATURE_MODULE}
    tree = ast.parse((_package_sources()[0].parent / SIGNATURE_MODULE).read_text(encoding="utf-8"))
    assert all(
        inside
        for name, inside in _imports_inside_functions(tree)
        if name.startswith("model_signing")
    )


#: The one module that runs a program, and only the one ``pip download`` of an offline kit's
#: wheelhouse, from a list argv with no shell. No other module imports ``subprocess``.
SUBPROCESS_MODULE = "kit.py"


def test_subprocess_is_imported_by_the_kit_builder_alone() -> None:
    importers = {
        path.name
        for path in _package_sources()
        for name in _imported(ast.parse(path.read_text(encoding="utf-8")))
        if name == "subprocess" or name.startswith("subprocess.")
    }
    assert importers == {SUBPROCESS_MODULE}


def test_the_kit_builder_runs_pip_with_a_list_and_never_a_shell() -> None:
    tree = ast.parse((_package_sources()[0].parent / SUBPROCESS_MODULE).read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "subprocess"
        and node.func.attr not in ("TimeoutExpired", "DEVNULL")
    ]
    assert [call.func.attr for call in calls] == ["run"]  # type: ignore[attr-defined]
    assert not any(keyword.arg == "shell" for keyword in calls[0].keywords)


def test_the_standalone_checker_imports_no_part_of_the_engine_or_this_package() -> None:
    tree = ast.parse((_package_sources()[0].parent / "kit_check.py").read_text(encoding="utf-8"))
    for name in _imported(tree):
        assert name.split(".")[0] in sys.stdlib_module_names, name


@pytest.mark.parametrize("path", _package_sources(), ids=lambda path: path.name)
def test_a_module_imports_nothing_that_fetches_serves_or_mails(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for name in _imported(tree):
        for forbidden in FORBIDDEN:
            if forbidden == "subprocess" and path.name == SUBPROCESS_MODULE:
                continue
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
