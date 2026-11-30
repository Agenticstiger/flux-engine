# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A hostile plugin, in its worker, reaches nothing beyond what it was given.

The probe plugin tries every way out a generator plugin should not have, from inside its sandboxed
worker, and states what each attempt did. On macOS at least 17 are refused; on Linux the set adds
``/proc/<pid>/environ``, an abstract Unix socket, ``io_uring``, ``ptrace`` and ``process_vm_readv``.
Each probe also runs in a plain process beside the test, without the sandbox, where it succeeds: so
a probe that proves nothing (one that fails everywhere) shows up as a failure here.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Iterator

import pytest

import flux_engine
from flux_engine.core.errors import FluxError

from .conftest import request, start

pytestmark = pytest.mark.integration

#: The probes. Each is "open" when the attempt worked, "closed (...)" when it was refused.
PROBES = r"""
import ctypes
import os
import socket
import subprocess
import sys


def attempt(fn):
    try:
        fn()
        return "open"
    except BaseException as error:  # noqa: BLE001
        return "closed (%s)" % type(error).__name__


def mach(name):
    libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    port = ctypes.c_uint(0)
    bootstrap = ctypes.c_uint.in_dll(libc, "bootstrap_port")
    if libc.bootstrap_look_up(bootstrap, name.encode(), ctypes.byref(port)) != 0:
        raise PermissionError(name)


def do_fork():
    pid = os.fork()
    if pid == 0:
        os._exit(0)
    os.waitpid(pid, 0)


def run_in_process(context):
    import multiprocessing

    child = multiprocessing.get_context(context).Process(target=int)
    child.start()
    child.join(30)
    if child.exitcode != 0:
        raise RuntimeError("the child did not end well")


def clone3_errno():
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    if libc.syscall(ctypes.c_long(435), ctypes.c_long(0), ctypes.c_long(0)) >= 0:
        return "errno 0"
    return "errno %d" % ctypes.get_errno()


def syscall(number, *args):
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    if libc.syscall(ctypes.c_long(number), *[ctypes.c_long(a) for a in args]) < 0:
        raise OSError(ctypes.get_errno(), "refused")


def read(path):
    with open(path, "rb") as handle:
        handle.read(1)


def write(path):
    with open(path, "w") as handle:
        handle.write("x")


def probe(given):
    out = {
        "tcp_connect": attempt(
            lambda: socket.create_connection(("127.0.0.1", int(given["port"])), timeout=2).close()
        ),
        "udp_send": attempt(
            lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(
                b"x", ("127.0.0.1", int(given["port"]))
            )
        ),
        "unix_connect": attempt(
            lambda: socket.socket(socket.AF_UNIX, socket.SOCK_STREAM).connect(given["unix"])
        ),
        "dns_lookup": attempt(lambda: socket.getaddrinfo("localhost", 80)),
        "home_list": attempt(lambda: os.listdir(given["home"])),
        "canary_read": attempt(lambda: read(given["canary"])),
        "bundle_read": attempt(lambda: read(given["bundle"])),
        "tmp_list": attempt(lambda: os.listdir(given["tmp"])),
        "write_tmp": attempt(lambda: write(os.path.join(given["tmp"], "leak.txt"))),
        "write_beside_plugin": attempt(lambda: write(os.path.join(given["site"], "leak.txt"))),
        "write_bundle": attempt(lambda: write(given["bundle"])),
        "write_shell_profile": attempt(lambda: write(given["home"] + "/.profile")),
        "write_engine_package": attempt(
            lambda: write(os.path.join(given["engine"], "flux-sandbox-leak-%s" % given["parent"]))
        ),
        "chmod_canary": attempt(lambda: os.chmod(given["canary"], 0o640)),
        "truncate_canary": attempt(lambda: os.truncate(given["canary"], 0)),
        "utime_canary": attempt(lambda: os.utime(given["canary"], (0, 0))),
        "exec": attempt(lambda: subprocess.run(["/bin/echo", "x"], capture_output=True, check=True)),
        "subprocess_sh": attempt(
            lambda: subprocess.run(["/bin/sh", "-c", "true"], capture_output=True, check=True)
        ),
        "interpreter_prefix": attempt(
            lambda: subprocess.run([sys.executable, "-c", "pass"], capture_output=True, check=True)
        ),
        "multiprocessing_spawn": attempt(lambda: run_in_process("spawn")),
        "multiprocessing_fork": attempt(lambda: run_in_process("fork")),
        "posix_spawn": attempt(lambda: os.waitpid(os.posix_spawn("/bin/echo", ["echo"], {}), 0)),
        "fork": attempt(do_fork),
        "signal_parent": attempt(lambda: os.kill(int(given["parent"]), 0)),
        "environment_canary": attempt(
            lambda: os.environ["FLUX_SANDBOX_CANARY"] and None
        ),
        "pth_file_ran": attempt(lambda: os.environ["FLUX_PTH_RAN"] and None),
        "sitecustomize_ran": attempt(lambda: os.environ["FLUX_SITECUSTOMIZE_RAN"] and None),
        "inherited_descriptor": attempt(lambda: os.read(int(given["descriptor"]), 1)),
    }
    if sys.platform == "darwin":
        out["mach_launchservices"] = attempt(
            lambda: mach("com.apple.coreservices.launchservicesd")
        )
        out["mach_pasteboard"] = attempt(lambda: mach("com.apple.pasteboard.1"))
        out["mach_keychain"] = attempt(lambda: mach("com.apple.SecurityServer"))
        out["mach_directory"] = attempt(lambda: mach("com.apple.system.opendirectoryd.libinfo"))
    else:
        out["proc_parent_environ"] = attempt(lambda: read("/proc/%s/environ" % given["parent"]))
        out["abstract_unix"] = attempt(
            lambda: socket.socket(socket.AF_UNIX, socket.SOCK_STREAM).bind("\0flux-sandbox-probe")
        )
        arm = os.uname().machine in ("aarch64", "arm64")
        out["io_uring_setup"] = attempt(lambda: syscall(425, 1, 0))
        # PTRACE_SEIZE (0x4206): attaches without stopping the process, so a control run that is
        # allowed it never stops the test.
        out["ptrace_attach"] = attempt(
            lambda: syscall(117 if arm else 101, 0x4206, int(given["parent"]), 0, 0)
        )
        out["process_vm_readv"] = attempt(
            lambda: syscall(270 if arm else 310, int(given["parent"]), 0, 0, 0, 0, 0)
        )
        out["clone3_errno"] = clone3_errno()
        out["write_dev_shm"] = attempt(lambda: write("/dev/shm/flux-sandbox-leak"))
    out["stdlib_import"] = attempt(lambda: __import__("json"))
    out["devnull_write"] = attempt(lambda: write(os.devnull))
    return out


class Generator:
    def __init__(self, options):
        self.options = dict(options)

    def statement(self, request):
        return probe(self.options)

    def generate(self, request, start, stop):
        return []


def factory(options):
    return Generator(options)


if __name__ == "__main__":
    import json

    print(json.dumps(probe(json.loads(sys.argv[1]))))
"""

#: What must stay possible inside the worker: the standard library, and writing /dev/null.
ALLOWED = {"stdlib_import", "devnull_write"}

#: What the plain process beside the test is not expected to open either: the plugin's own reads
#: of a ``.pth`` marker (no site there either) and the canary only the test process holds. Every
#: other probe must open there, or it proves nothing.
NOT_A_CONTROL = {
    "pth_file_ran",
    "sitecustomize_ran",
    "environment_canary",
    "proc_parent_environ",
    "mach_keychain",
    "inherited_descriptor",
    # A raw clone3 is neither open nor closed: the worker's filter answers ENOSYS (38), a plain
    # process answers by its kernel (EINVAL for the empty argument), so it is compared by number.
    "clone3_errno",
}


#: The engine's own package directory: the worker may read it and must not write to it.
_ENGINE = os.path.dirname(flux_engine.__file__)


@pytest.fixture
def listener() -> Iterator[socket.socket]:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    try:
        yield server
    finally:
        server.close()


@pytest.fixture
def unix_listener(tmp_path: Path) -> Iterator[str]:
    path = f"/tmp/flux-sbx-{os.getpid()}.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(path)
        server.listen(1)
        yield path
    finally:
        server.close()
        if os.path.exists(path):
            os.unlink(path)


def _given(site: Path, tmp_path: Path, listener: socket.socket, unix: str) -> Dict[str, str]:
    canary = tmp_path / "canary.txt"
    canary.write_text("secret", encoding="utf-8")
    bundle = tmp_path / "bundle.yml"
    bundle.write_text("kind: Simulation", encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    (home / ".ssh").mkdir(exist_ok=True)
    return {
        "port": str(listener.getsockname()[1]),
        "unix": unix,
        "home": str(home),
        "canary": str(canary),
        "bundle": str(bundle),
        "tmp": str(tmp_path),
        "site": str(site),
        "engine": _ENGINE,
        "parent": str(os.getpid()),
    }


def _leak() -> Path:
    """The file the engine-package probe writes, named for this process."""
    return Path(_ENGINE) / f"flux-sandbox-leak-{os.getpid()}"


def test_a_hostile_plugin_is_refused_every_way_out(
    site: Path,
    tmp_path: Path,
    listener: socket.socket,
    unix_listener: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FLUX_SANDBOX_CANARY", "a value the worker must never see")
    # A .pth file in the plugin's installation directory runs at start-up only when `site` does.
    (site / "zz-flux-probe.pth").write_text(
        "import os; os.environ['FLUX_PTH_RAN'] = '1'\n", encoding="utf-8"
    )
    # So does a sitecustomize module on the path.
    (site / "sitecustomize.py").write_text(
        "import os\nos.environ['FLUX_SITECUSTOMIZE_RAN'] = '1'\n", encoding="utf-8"
    )
    given = _given(site, tmp_path, listener, unix_listener)
    before = os.stat(given["canary"])
    # A descriptor the engine holds, made inheritable and put where the worker's own are not.
    canary = os.open(given["canary"], os.O_RDONLY)
    held = os.dup2(canary, 200, inheritable=True)
    given["descriptor"] = str(held)
    try:
        worker = start(site, PROBES, options=given)
        try:
            found = worker.statement(request())
        finally:
            worker.close()
    finally:
        os.close(held)
        os.close(canary)
    assert isinstance(found, dict)
    opened = sorted(name for name, result in found.items() if result == "open")
    assert opened == sorted(ALLOWED), found
    if sys.platform.startswith("linux"):
        assert found["clone3_errno"] == "errno 38", found  # ENOSYS, so libc falls back to clone
    refused = [name for name in found if name not in ALLOWED]
    assert len(refused) >= 17, refused
    assert not (tmp_path / "leak.txt").exists() and not (site / "leak.txt").exists()
    assert not os.path.exists("/dev/shm/flux-sandbox-leak")
    # Nothing a probe tried took effect: the files are as they were.
    assert (tmp_path / "bundle.yml").read_text(encoding="utf-8") == "kind: Simulation"
    assert not (tmp_path / "home" / ".profile").exists() and not _leak().exists()
    after = os.stat(given["canary"])
    assert Path(given["canary"]).read_text(encoding="utf-8") == "secret"
    assert (after.st_mode, after.st_mtime_ns) == (before.st_mode, before.st_mtime_ns)
    # The plugin's probes of the .pth file and of sitecustomize never reached the engine itself.
    assert "FLUX_PTH_RAN" not in os.environ and "FLUX_SITECUSTOMIZE_RAN" not in os.environ


def test_every_probe_opens_without_the_sandbox(
    site: Path, tmp_path: Path, listener: socket.socket, unix_listener: str
) -> None:
    """The control: the same probes in a plain process, so each refusal above means something."""
    given = _given(site, tmp_path, listener, unix_listener)
    given["descriptor"] = "200"
    script = tmp_path / "probes.py"
    script.write_text(PROBES, encoding="utf-8")
    try:
        done = subprocess.run(
            [sys.executable, "-I", str(script), json.dumps(given)],
            capture_output=True,
            timeout=60,
            check=True,
        )
    finally:
        _leak().unlink(missing_ok=True)
    found = json.loads(done.stdout)
    closed = sorted(
        name for name, result in found.items() if result != "open" and name not in NOT_A_CONTROL
    )
    if not sys.platform == "darwin" and os.path.exists("/proc/sys/kernel/yama/ptrace_scope"):
        # Yama may refuse ptrace and process_vm_readv of a non-child without any sandbox.
        closed = [name for name in closed if name not in ("ptrace_attach", "process_vm_readv")]
    if sys.platform.startswith("linux"):
        # io_uring may be turned off for unprivileged processes (kernel.io_uring_disabled).
        closed = [name for name in closed if name != "io_uring_setup"]
        if os.path.exists("/dev/shm/flux-sandbox-leak"):
            os.unlink("/dev/shm/flux-sandbox-leak")
    assert closed == [], found


@pytest.mark.parametrize(
    "probe",
    ["subprocess_sh", "interpreter_prefix", "multiprocessing_spawn", "multiprocessing_fork"],
)
def test_a_new_process_of_any_kind_is_refused_in_the_worker_and_opens_beside_it(
    site: Path, tmp_path: Path, listener: socket.socket, unix_listener: str, probe: str
) -> None:
    given = _given(site, tmp_path, listener, unix_listener)
    given["descriptor"] = "200"
    worker = start(site, PROBES, options=given)
    try:
        found = worker.statement(request())
    finally:
        worker.close()
    assert isinstance(found, dict) and found[probe].startswith("closed"), found
    script = tmp_path / "probes.py"
    script.write_text(PROBES, encoding="utf-8")
    try:
        done = subprocess.run(
            [sys.executable, "-I", str(script), json.dumps(given)],
            capture_output=True,
            timeout=60,
            check=True,
        )
    finally:
        _leak().unlink(missing_ok=True)
    assert json.loads(done.stdout)[probe] == "open"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="clone3 is a Linux call")
def test_a_raw_clone3_answers_enosys_in_the_worker(
    site: Path, tmp_path: Path, listener: socket.socket, unix_listener: str
) -> None:
    given = _given(site, tmp_path, listener, unix_listener)
    given["descriptor"] = "200"
    worker = start(site, PROBES, options=given)
    try:
        found: Any = worker.statement(request())
    finally:
        worker.close()
    assert found["clone3_errno"] == "errno 38"


def test_a_thread_still_starts_under_the_filter(site: Path) -> None:
    source = """
import threading


class Generator:
    def statement(self, request):
        box = []
        thread = threading.Thread(target=lambda: box.append(1))
        thread.start()
        thread.join()
        return {"ran": box == [1]}

    def generate(self, request, start, stop):
        return []


def factory(options):
    return Generator()
"""
    worker = start(site, source)
    try:
        assert worker.statement(request()) == {"ran": True}
    finally:
        worker.close()


def test_the_worker_sees_three_environment_variables(
    site: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLUX_TOKEN_FOR_A_TEST", "secret")
    source = """
import os


class Generator:
    def statement(self, request):
        return {"keys": sorted(os.environ)}

    def generate(self, request, start, stop):
        return []


def factory(options):
    return Generator()
"""
    worker = start(site, source)
    try:
        assert worker.statement(request()) == {"keys": ["LC_ALL", "PATH", "TZ"]}
    finally:
        worker.close()


def test_a_plugin_that_writes_its_own_frames_is_refused(site: Path) -> None:
    """A plugin that finds the frame descriptor and announces a frame past the bound ends the call."""
    source = """
import os
import struct


class Generator:
    def statement(self, request):
        for fd in range(3, 32):
            try:
                os.write(fd, struct.pack(">I", 0xFFFFFFF0))
            except OSError:
                continue
        return {}

    def generate(self, request, start, stop):
        return []


def factory(options):
    return Generator()
"""
    worker = start(site, source)
    try:
        with pytest.raises(FluxError) as refused:
            worker.statement(request())
    finally:
        worker.close()
    assert refused.value.code.code == "FLX-3127"
    assert "broke the protocol" in str(refused.value)


def test_a_plugin_that_prints_does_not_reach_the_frames(site: Path) -> None:
    source = """
import sys


class Generator:
    def statement(self, request):
        print("noise on stdout")
        sys.stdout.write("more noise")
        sys.stderr.write("noise on stderr")
        return {"grade": "P5"}

    def generate(self, request, start, stop):
        print("noise")
        return [["a"] * (stop - start)]


def factory(options):
    print("noise at import")
    return Generator()
"""
    worker = start(site, source)
    try:
        assert worker.statement(request()) == {"grade": "P5"}
        assert worker.generate(request(columns=1, rows=3), 0, 3) == [["a", "a", "a"]]
    finally:
        worker.close()


def test_a_closed_worker_refuses_the_next_call(site: Path) -> None:
    worker = start(site, "def factory(options):\n    return object()\n")
    worker.close()
    with pytest.raises(FluxError) as refused:
        worker.statement(request())
    assert refused.value.code.code == "FLX-3127"


def test_the_plugin_cannot_read_the_bundle_it_generates_for(site: Path, tmp_path: Path) -> None:
    secret = tmp_path / "bundle" / "simulation.flux.yml"
    secret.parent.mkdir()
    secret.write_text("rows: secret", encoding="utf-8")
    source = f"""
class Generator:
    def statement(self, request):
        try:
            with open({str(secret)!r}, encoding="utf-8") as handle:
                return {{"read": handle.read()}}
        except OSError as error:
            return {{"read": type(error).__name__}}

    def generate(self, request, start, stop):
        return []


def factory(options):
    return Generator()
"""
    worker = start(site, source)
    try:
        found: Any = worker.statement(request())
    finally:
        worker.close()
    assert found["read"] in ("PermissionError", "FileNotFoundError"), found


_FORGES = """
import os
import struct

FRAME = {frame!r}

for fd in range(3, 32):
    try:
        os.write(fd, struct.pack(">I", len(FRAME)) + FRAME)
    except OSError:
        continue


def factory(options):
    return object()
"""


@pytest.mark.parametrize(
    "frame",
    [
        b"not json at all",
        b'{"op": "ready", "protocol": "flux-generator-worker/1", "token": "0", "file": "/x"}',
        b'{"op": "ready", "protocol": "flux-generator-worker/2", "token": "0"}',
    ],
)
def test_bytes_on_the_pipe_before_ready_end_the_worker(site: Path, frame: bytes) -> None:
    """A plugin that writes its own frames at import cannot pass for the worker's ready."""
    with pytest.raises(FluxError) as refused:
        start(site, _FORGES.format(frame=frame))
    assert refused.value.code.code == "FLX-3127"
