# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The engine's side of a sandboxed generator plugin: which sandbox, the worker, and the plugin's stand-in.

:func:`choose` picks the sandbox this machine can apply, or refuses (``FLX-3126``) before any plugin
code runs. :func:`start` starts one worker for one declared plugin, under that sandbox, and returns a
:class:`SandboxedGenerator`: an object with the plugin's two methods, ``statement`` and ``generate``,
that sends each call to the worker and rebuilds what the plugin returned, so the engine's checks
(:mod:`flux_engine.generator.plugin`, :func:`flux_engine.generators.loading.check_statement`) run on it
unchanged and refuse with the codes and words they always use.

**The worker's world.** Started with an environment of ``PATH``, ``LC_ALL`` and ``TZ`` alone, its two
pipes, a file the engine opened for its standard error, no other descriptor (``close_fds``) and ``/``
as its directory. Under macOS it
runs in ``sandbox-exec`` with :file:`seatbelt.sb` and a block that names, as parameters, the
interpreter it may execute and the directories it may read; under bubblewrap in new namespaces of every
kind, with those directories and the system's libraries bound read-only; under ``landlock`` it confines
itself (:mod:`._linux`). On Linux the worker applies its seccomp filter in both cases.

**Standard error.** A file the engine creates (owner only, never through a link) in a private temporary
directory it makes is the worker's standard error, handed over as a descriptor and never as a path. The
engine keeps a descriptor of its own to read it and removes the file and the directory as soon as the
worker runs; the file size limit holds it to :data:`._limits.STDERR_CAP`. The last 2 KiB of it, scrubbed and escaped, is quoted in a ``FLX-3127``
refusal and nowhere else.

**Limits.** The worker lowers its CPU time, open files and file size (and its address space on Linux)
before any plugin code runs. The engine watches it from a thread: past the wall clock, or past the
resident memory (``proc_pid_rusage`` on macOS, ``/proc`` on Linux, the worker and its children), it
ends the worker and the call in flight is refused (``FLX-3127``). The defaults are an hour of wall clock
and of CPU, and half of the machine's physical memory.

Standard library only.
"""

from __future__ import annotations

import ctypes
import functools
import math
import os
import secrets
import shutil
import signal
import struct
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
import weakref
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import flux_engine
from flux_engine.consumers import _frames
from flux_engine.core.digest import digest_of_document
from flux_engine.core.errors import FluxError
from flux_engine.generators import registry
from flux_engine.generators.errors import FLX_3121, FLX_3124, FLX_3126, FLX_3127
from flux_engine.generators.registry import ResolvedGenerator
from flux_engine.generators.sandbox import MECHANISMS, _limits, _policy, _wire
from flux_engine.seam.coverage import printable

__all__ = [
    "BUBBLEWRAP",
    "LANDLOCK",
    "MECHANISMS",
    "SEATBELT",
    "Limits",
    "NoModelHook",
    "PluginRaised",
    "SandboxedGenerator",
    "choose",
    "command",
    "default_limits",
    "physical_memory",
    "resident_bytes",
    "start",
]

SEATBELT, BUBBLEWRAP, LANDLOCK = MECHANISMS

_SANDBOX_EXEC = "/usr/bin/sandbox-exec"
#: The oldest bubblewrap used: older ones have a symlink escape (GHSA-pxhw-h44j-8pfx).
_BUBBLEWRAP_FLOOR = (0, 12, 0)
_ENVIRONMENT = {"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8", "TZ": "UTC"}
_PROBE_SECONDS = 20.0
_TICK = 0.05
_LEAVE_SECONDS = 2.0
#: The last bytes of the error file a refusal quotes, and the most characters of them after they
#: are scrubbed and escaped.
_TAIL_BYTES = 2048
_TAIL_SHOWN = 4096
_ADDRESS_SPARE = 4 << 30
_WORKER = Path(__file__).with_name("_worker.py")
_PROFILE = _policy.PROFILE


@dataclass(frozen=True)
class Limits:
    """What one worker may spend: seconds of wall clock and of CPU, resident bytes, open files."""

    wall_seconds: float = 3600.0
    cpu_seconds: int = 3600
    memory_bytes: Optional[int] = None
    nofile: int = 256


def physical_memory() -> Optional[int]:
    """The machine's physical memory in bytes, ``None`` where the platform does not say."""
    try:
        return int(os.sysconf("SC_PAGE_SIZE")) * int(os.sysconf("SC_PHYS_PAGES"))
    except (AttributeError, ValueError, OSError):
        return None


def limits_document(limits: Limits) -> Dict[str, Any]:
    """The limits as a plan records them: whole numbers, the wall clock rounded up to a second."""
    return {
        "wallSeconds": int(math.ceil(limits.wall_seconds)),
        "cpuSeconds": int(limits.cpu_seconds),
        "memoryBytes": None if limits.memory_bytes is None else int(limits.memory_bytes),
    }


def policy_digest(mechanism: str) -> str:
    """The engine's digest of *mechanism*'s path-free policy document (:mod:`._policy`)."""
    return digest_of_document(_policy.document(mechanism), subject="generatorSandboxPolicy").value


def default_limits() -> Limits:
    """An hour of wall clock and of CPU, and half of this machine's physical memory."""
    memory = physical_memory()
    return Limits(memory_bytes=None if memory is None else memory // 2)


# ----------------------------------------------------------------------------- which sandbox


def _python() -> Tuple[str, str]:
    executable = sys.executable
    return executable, os.path.realpath(executable)


def _framework_binary() -> Optional[str]:
    """The binary a framework build's launcher executes, ``None`` for any other build.

    The python.org framework build's ``bin/python3`` re-executes the real interpreter that sits in
    ``Resources/Python.app`` under the base prefix; the sandbox must let it.
    """
    found = os.path.join(sys.base_prefix, "Resources", "Python.app", "Contents", "MacOS", "Python")
    return os.path.realpath(found) if os.path.isfile(found) else None


def _real(path: Any) -> Optional[str]:
    try:
        return os.path.realpath(str(path))
    except (OSError, ValueError):
        return None


def _interpreter_roots() -> List[str]:
    """What the interpreter needs to start: its prefixes, its directory and its standard library."""
    paths = sysconfig.get_paths()
    found = [
        sys.base_prefix,
        sys.prefix,
        sys.base_exec_prefix,
        sys.exec_prefix,
        os.path.dirname(_python()[1]),
        os.path.dirname(sys.executable),
        paths.get("stdlib", ""),
        paths.get("platstdlib", ""),
    ]
    return _unique(found)


def _unique(paths: Sequence[Any]) -> List[str]:
    out: List[str] = []
    for path in paths:
        if not path:
            continue
        real = _real(path)
        if real and real not in out:
            out.append(real)
    return out


def _bubblewrap_system() -> List[str]:
    """bubblewrap's arguments for the system's libraries: each bound read-only, or its symlink kept."""
    out: List[str] = []
    for path in ("/usr", "/lib", "/lib64", "/lib32", "/bin", "/sbin"):
        if os.path.islink(path):
            out += ["--symlink", os.readlink(path), path]
        elif os.path.isdir(path):
            out += ["--ro-bind", path, path]
    for path in ("/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d"):
        if os.path.exists(path):
            out += ["--ro-bind", path, path]
    return out


def _bubblewrap_command(bwrap: str, reads: Sequence[str], tail: Sequence[str]) -> List[str]:
    argv = [
        bwrap,
        *_policy.BUBBLEWRAP_FIXED,
        *_bubblewrap_system(),
    ]
    for path in reads:
        if os.path.exists(path):
            argv += ["--ro-bind", path, path]
    return [*argv, "--proc", "/proc", "--dev", "/dev", "--chdir", "/", "--", *tail]


def _probe(argv: Sequence[str]) -> Optional[str]:
    """``None`` when *argv* runs and exits 0, else why not."""
    try:
        done = subprocess.run(
            list(argv),
            env=dict(_ENVIRONMENT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            timeout=_PROBE_SECONDS,
            cwd="/",
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return f"it could not be started ({type(error).__name__})"
    return None if done.returncode == 0 else f"a probe run ended with {_describe(done.returncode)}"


@functools.lru_cache(maxsize=None)
def seatbelt_problem() -> Optional[str]:
    """``None`` when ``sandbox-exec`` runs here, else why it does not (Apple marks it deprecated)."""
    if not os.access(_SANDBOX_EXEC, os.X_OK):
        return f"{_SANDBOX_EXEC} is not on this machine"
    found = _probe([_SANDBOX_EXEC, "-p", "(version 1)(allow default)", "/usr/bin/true"])
    return None if found is None else f"{_SANDBOX_EXEC} does not run: {found}"


def _version_of(text: str) -> Optional[Tuple[int, ...]]:
    for word in text.split():
        parts = word.strip().split(".")
        if len(parts) >= 2 and all(part.isdigit() for part in parts):
            return tuple(int(part) for part in parts[:3])
    return None


@functools.lru_cache(maxsize=None)
def bubblewrap_problem() -> Optional[str]:
    """``None`` when bubblewrap 0.12.0 or later is installed and a probe run of the worker's shape works."""
    bwrap = shutil.which("bwrap")
    if bwrap is None:
        return "bubblewrap (bwrap) is not installed"
    try:
        shown = subprocess.run(
            [bwrap, "--version"],
            env=dict(_ENVIRONMENT),
            capture_output=True,
            timeout=_PROBE_SECONDS,
            check=False,
        ).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError) as error:
        return f"bubblewrap could not be asked its version ({type(error).__name__})"
    version = _version_of(shown)
    if version is None or version < _BUBBLEWRAP_FLOOR:
        return "bubblewrap is older than 0.12.0, which fixed a symlink escape, or says no version"
    executable = _python()[0]
    found = _probe(
        _bubblewrap_command(
            bwrap, _interpreter_roots(), [executable, "-I", "-S", "-B", "-c", "pass"]
        )
    )
    return None if found is None else f"bubblewrap does not run here: {found}"


@functools.lru_cache(maxsize=None)
def landlock_problem() -> Optional[str]:
    """``None`` when the kernel offers Landlock and the seccomp filter knows this architecture."""
    from flux_engine.generators.sandbox import _linux

    if _linux.architecture() is None:
        return f"the seccomp filter has no table for this machine ({printable(os.uname().machine)})"
    try:
        abi = _linux.landlock_abi()
    except (OSError, AttributeError) as error:
        return f"Landlock could not be asked its version ({type(error).__name__})"
    return None if abi >= 1 else "the kernel offers no Landlock (it is off or too old)"


def _refuse(names: Sequence[str], reason: str) -> FluxError:
    plugins = ", ".join(printable(name) for name in names)
    return FluxError(
        FLX_3126,
        f"the generator plugin(s) {plugins} run in a sandboxed worker, and {reason}, so no "
        "sandbox can be applied on this machine and nothing was imported; only the person running "
        "fluxsim may run a plugin unconfined, in a worker with no sandbox and with their rights, by "
        "adding --generator-sandbox none to their own command after reviewing it, and EVIDENCE.md "
        "then records the run as unsandboxed; an agent never adds it on its own judgement",
    )


def _problem(mechanism: str) -> Optional[str]:
    """``None`` when *mechanism* works on this machine, else why not."""
    darwin, linux = sys.platform == "darwin", sys.platform.startswith("linux")
    if mechanism == SEATBELT:
        return seatbelt_problem() if darwin else "Seatbelt exists only on macOS"
    if not linux:
        return f"{mechanism} exists only on Linux"
    return bubblewrap_problem() if mechanism == BUBBLEWRAP else landlock_problem()


def choose(names: Sequence[str], wanted: str = "auto") -> str:
    """The sandbox the workers of *names* run under here, or ``FLX-3126`` naming why there is none.

    *wanted* is ``auto``, the first of seatbelt (macOS), bubblewrap and landlock (Linux) that works
    here, or one of them by name, which is used only when it works.
    """
    if wanted in MECHANISMS:
        problem = _problem(wanted)
        if problem is None:
            return wanted
        raise _refuse(
            names, f"the {wanted} sandbox the command names cannot be used here: {problem}"
        )
    if sys.platform == "darwin":
        problem = seatbelt_problem()
        if problem is None:
            return SEATBELT
        raise _refuse(names, problem)
    if sys.platform.startswith("linux"):
        wrapped = bubblewrap_problem()
        if wrapped is None:
            return BUBBLEWRAP
        confined = landlock_problem()
        if confined is None:
            return LANDLOCK
        raise _refuse(names, f"{wrapped}, and {confined}")
    raise _refuse(
        names, f"this platform ({printable(sys.platform)}) has no sandbox the engine applies"
    )


# ----------------------------------------------------------------------------- the worker


def _describe(returncode: Optional[int]) -> str:
    if returncode is None:
        return "it was still running"
    if returncode < 0:
        try:
            return f"signal {signal.Signals(-returncode).name}"
        except ValueError:
            return f"signal {-returncode}"
    return f"exit status {returncode}"


def _resident_darwin(pid: int) -> Optional[int]:
    try:
        system = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    except OSError:
        return None
    buffer = ctypes.create_string_buffer(256)
    if system.proc_pid_rusage(ctypes.c_int(pid), ctypes.c_int(0), buffer) != 0:
        return None
    return int(struct.unpack_from("<Q", buffer.raw, 72)[0])  # rusage_info_v0.ri_phys_footprint


def _resident_linux(pid: int, depth: int = 0) -> Optional[int]:
    try:
        with open(f"/proc/{pid}/statm", "rb") as handle:
            resident = int(handle.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return None
    if depth < 4:
        try:
            tasks = os.listdir(f"/proc/{pid}/task")
        except OSError:
            tasks = []
        for task in tasks:
            try:
                with open(f"/proc/{pid}/task/{task}/children", "rb") as handle:
                    children = handle.read().split()
            except OSError:
                continue
            for child in children:
                more = _resident_linux(int(child), depth + 1)
                resident += more or 0
    return resident


def resident_bytes(pid: int) -> Optional[int]:
    """The resident memory of process *pid* and its children, ``None`` where it cannot be read."""
    if sys.platform == "darwin":
        return _resident_darwin(pid)
    if sys.platform.startswith("linux"):
        return _resident_linux(pid)
    return None


def _drive_root() -> str:
    """The directory a worker starts in: the root of the drive, ``/`` where there is one root."""
    return os.path.abspath(os.sep)


class _Gone(Exception):
    """The worker ended, closed its pipe or broke the protocol; the text says how."""


class RequestNotSent(Exception):
    """A request the engine built that no frame to the worker carries; the text says why."""


def unsent_text(error: Exception) -> str:
    """Why a request was never sent to the worker: the engine's own bound, not the worker's doing."""
    if isinstance(error, RequestNotSent):
        return f"its request {error.args[0]}, so it was not sent"
    return (
        f"its request nests deeper than {_wire.MAX_DEPTH} levels, the most a frame to the worker "
        "carries, so it was not sent"
    )


class _Worker:
    """One worker process, its two pipes, and the thread that holds it to its limits."""

    def __init__(self, argv: Sequence[str], limits: Limits) -> None:
        self.limits = limits
        self.reason: Optional[str] = None
        # A private directory (mode 0700) only the engine knows; the worker is handed the open
        # descriptor and never a path, and the engine keeps a descriptor of its own to read the
        # file. Once the worker runs, the file and the directory are removed, so nothing of them
        # stays on disk even when the engine is killed; where the system cannot remove an open
        # file, they go when the worker stops. They go here too when the start fails.
        self._owned: Optional[str] = tempfile.mkdtemp(prefix="flux-generator-errors-")
        self._reader: Optional[int] = None
        self._busy: Optional[float] = None
        path = os.path.join(self._owned, "worker.err")
        private = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        private |= getattr(os, "O_BINARY", 0)  # Windows: no newline or end-of-file translation
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | private, 0o600)
        except BaseException:
            self._remove()
            raise
        try:
            self._reader = os.open(path, os.O_RDONLY | private)
        except BaseException:
            os.close(descriptor)
            self._remove()
            raise
        try:
            self.process = subprocess.Popen(
                list(argv),
                env=dict(_ENVIRONMENT),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=descriptor,
                close_fds=True,
                cwd=_drive_root(),
            )
        except BaseException:
            self._close_reader()
            self._remove()
            raise
        finally:
            os.close(descriptor)
        self._remove()
        self._done = threading.Event()
        self._watch = threading.Thread(target=self._watchdog, name="generator-sandbox", daemon=True)
        try:
            self._watch.start()
        except BaseException:
            self.stop()
            raise

    def _watchdog(self) -> None:
        memory = self.limits.memory_bytes
        while not self._done.wait(_TICK):
            if self.process.poll() is not None:
                return
            busy = self._busy
            if busy is not None and time.monotonic() - busy > self.limits.wall_seconds:
                self._end(f"it ran past its wall-clock limit of {self.limits.wall_seconds:g} s")
                return
            if memory is not None:
                resident = resident_bytes(self.process.pid)
                if resident is not None and resident > memory:
                    self._end(f"it used more than its memory limit of {memory >> 20} MiB")
                    return

    def _remove(self) -> None:
        """Remove the private directory of the error file, once it can be removed."""
        owned = self._owned
        if owned is not None:
            shutil.rmtree(owned, ignore_errors=True)
            if not os.path.lexists(owned):
                self._owned = None

    def _close_reader(self) -> None:
        reader, self._reader = self._reader, None
        if reader is not None:
            os.close(reader)

    def idle(self) -> None:
        """The worker answered in full: the wall clock waits until the next request."""
        self._busy = None

    def error_tail(self) -> str:
        """The last 2 KiB of the error file as a refusal quotes it, or ``""`` when it holds nothing.

        Scrubbed whole (:func:`flux_engine.generators.registry.plugin_text`), then escaped when it is
        not plain text (:func:`printable`), then cut: the text appears in no other place.
        """
        reader = self._reader
        if reader is None:
            return ""
        try:
            size = os.fstat(reader).st_size
            os.lseek(reader, max(0, size - _TAIL_BYTES), os.SEEK_SET)
            raw = os.read(reader, _TAIL_BYTES)
        except OSError:
            return ""
        text = registry.plugin_text(raw.decode("utf-8", "replace")).strip()
        if not text:
            return ""
        shown = printable(text)
        if len(shown) > _TAIL_SHOWN:
            shown = shown[:_TAIL_SHOWN] + "..."
        return f"; its error output ended with {shown}"

    def _end(self, reason: str) -> None:
        if self.reason is None:
            self.reason = reason
        self.end()

    def put(self, document: Dict[str, Any]) -> None:
        """Send one request; the wall clock runs from here until :meth:`idle`."""
        stream = self.process.stdin
        assert stream is not None
        try:
            data = _frames.encode_header(document)
        except ValueError:  # a whole number past the digit limit, text that is not Unicode
            raise RequestNotSent(
                "holds a value a frame cannot carry (a whole number of more digits than the "
                "interpreter writes, or text that is not Unicode)"
            ) from None
        if len(data) > _limits.REQUEST_LIMIT:
            raise RequestNotSent(
                f"is larger than the {_limits.REQUEST_LIMIT >> 20} MiB one frame to the worker "
                "may carry"
            )
        if self._busy is None:
            self._busy = time.monotonic()
        try:
            _frames.write_frame(stream, data, _limits.REQUEST_LIMIT)
        except (OSError, ValueError) as error:
            raise _Gone(self.how_it_ended()) from error

    def put_payload(self, data: bytes) -> None:
        """Send one payload frame of raw bytes, the model a ``model`` request announced."""
        if len(data) > _limits.MODEL_LIMIT:
            raise RequestNotSent(
                f"is larger than the {_limits.MODEL_LIMIT >> 30} GiB a model sent to the worker "
                "may be"
            )
        stream = self.process.stdin
        assert stream is not None
        if self._busy is None:
            self._busy = time.monotonic()
        try:
            _frames.write_payload(stream, data, _limits.MODEL_LIMIT)
        except (OSError, ValueError) as error:
            raise _Gone(self.how_it_ended()) from error

    def take(self) -> Dict[str, Any]:
        stream = self.process.stdout
        assert stream is not None
        try:
            return _frames.read_header(stream, _limits.REPLY_LIMIT)
        except EOFError as error:
            raise _Gone(self.how_it_ended()) from error
        except _frames.FrameError as error:
            self.end()
            raise _Gone(f"it broke the protocol ({error})") from error
        except (OSError, ValueError) as error:
            raise _Gone(self.how_it_ended()) from error

    def how_it_ended(self) -> str:
        try:
            returncode: Optional[int] = self.process.wait(timeout=_LEAVE_SECONDS)
        except subprocess.TimeoutExpired:
            self.end()
            return "it closed its pipe and was ended"
        if self.reason is not None:
            return self.reason
        xcpu = getattr(signal, "SIGXCPU", None)
        # A signal ends the worker itself; bubblewrap reports its child's signal as 128 + signal.
        if xcpu is not None and returncode in (-xcpu, 128 + xcpu):
            return f"it ran past its CPU limit of {self.limits.cpu_seconds} s"
        return f"it ended with {_describe(returncode)}"

    def end(self) -> None:
        """Stop the process now: terminate, then kill. Safe from any thread, and twice."""
        process = self.process
        if process.poll() is not None:
            return
        try:
            process.terminate()
            try:
                process.wait(timeout=_LEAVE_SECONDS)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=_LEAVE_SECONDS)
        except (OSError, subprocess.TimeoutExpired):
            pass

    def stop(self) -> None:
        """Ask the worker to leave, end it if it does not, and close both pipes."""
        self._done.set()
        process = self.process
        try:
            if process.poll() is None:
                try:
                    self.put({"op": "stop"})
                    assert process.stdin is not None
                    process.stdin.close()
                    process.wait(timeout=_LEAVE_SECONDS)
                except (_Gone, OSError, subprocess.TimeoutExpired):
                    pass
            self.end()
        finally:
            for stream in (process.stdin, process.stdout):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            self._close_reader()
            self._remove()


class PluginRaised(Exception):
    """An exception the plugin raised in its worker; its class carries the plugin's class name."""


class NoModelHook(Exception):
    """The plugin was handed its model and has no ``load_model`` method to take it."""


_RAISED: Dict[str, type] = {}


def _raised(name: Any) -> Exception:
    shown = _wire.opaque(str(name)).__class__.__name__ if isinstance(name, str) else "Exception"
    found = _RAISED.get(shown)
    if found is None:
        found = type(shown, (PluginRaised,), {})
        if len(_RAISED) < 256:
            _RAISED[shown] = found
    return found()


def _rebuilt(report: Any) -> BaseException:
    """An exception that reads, to the engine's messages, as the one the worker reported."""
    if not isinstance(report, dict):
        return _raised("Exception")
    name = report.get("class") if isinstance(report.get("class"), str) else "Exception"
    text = report.get("text") if isinstance(report.get("text"), str) else ""
    missing = report.get("missing")
    if name == "ModuleNotFoundError":
        return ModuleNotFoundError(text, name=missing if isinstance(missing, str) else None)
    error = _raised(name)
    error.args = (text,) if text else ()
    return error


#: The longest list a worker may report, as :mod:`._wire` bounds it: ``len()`` must stay an index.
_LENGTH_LIMIT = 1 << 62


def _whole(value: Any) -> int:
    if type(value) is not int or not 0 <= value <= _LENGTH_LIMIT:
        raise _Gone("it sent a length that is not a whole number")
    return value


class SandboxedGenerator:
    """A plugin in its worker, with the plugin's two methods.

    ``statement(request)`` and ``generate(request, start, stop)`` return what the plugin returned,
    rebuilt (:mod:`._wire`), and raise an exception of the plugin's class name when the plugin
    raised. A worker that ends, breaks the protocol or passes a limit is ``FLX-3127``.
    """

    def __init__(self, worker: _Worker, label: str, mechanism: str) -> None:
        self._worker = worker
        self.label = label
        self.mechanism = mechanism
        self._finalizer = weakref.finalize(self, worker.stop)

    def close(self) -> None:
        """End the worker. The plugin's methods are refused after this."""
        self._finalizer()

    def _unsent(self, error: Exception) -> FluxError:
        self._finalizer()
        return FluxError(FLX_3127, f"{self.label}: {unsent_text(error)}")

    def _gone(self, error: _Gone) -> FluxError:
        quoted = self._worker.error_tail()
        self._finalizer()
        return FluxError(
            FLX_3127, f"{self.label}: the plugin's sandboxed worker failed: {error}{quoted}"
        )

    def statement(self, request: Any) -> Any:
        try:
            self._worker.put({"op": "statement", "request": _wire.encode_request(request)})
            reply = self._worker.take()
            if reply.get("op") == "raised":
                raise _raised(reply.get("class"))
            if reply.get("op") != "stated":
                raise _Gone("it answered a statement with something else")
            return _wire.decode_value(reply.get("value"))
        except _Gone as error:
            raise self._gone(error) from None
        except _wire.WireError as error:
            raise self._gone(_Gone(f"it sent a statement that does not read ({error})")) from None
        except (RequestNotSent, _wire.TooDeep) as error:
            raise self._unsent(error) from None
        finally:
            self._worker.idle()

    def load_model(self, descriptor: Any, data: bytes) -> None:
        """Hand the plugin its model: a ``model`` request naming it, then its bytes in one frame.

        The worker checks that the frame holds the size its ``model`` request names before the plugin's
        ``load_model(data)`` takes it. :class:`NoModelHook` when the plugin has no such method, an
        exception of the plugin's class name when it raised, and ``FLX-3127`` for a worker that
        ends or answers with anything else.
        """
        try:
            self._worker.put(
                {
                    "op": "model",
                    "mediaType": descriptor.media_type,
                    "digest": descriptor.digest,
                    "size": len(data),
                }
            )
            self._worker.put_payload(data)
            reply = self._worker.take()
            if reply.get("op") == "raised":
                raise _raised(reply.get("class"))
            if reply.get("op") == "noLoadModel":
                raise NoModelHook()
            if reply.get("op") != "loaded":
                raise _Gone("it answered a model with something else")
        except _Gone as error:
            raise self._gone(error) from None
        except RequestNotSent as error:
            raise self._unsent(error) from None
        finally:
            self._worker.idle()

    def generate(self, request: Any, start: int, stop: int) -> Any:
        try:
            self._worker.put(
                {
                    "op": "generate",
                    "request": _wire.encode_request(request),
                    "start": start,
                    "stop": stop,
                }
            )
            return self._returned(len(request.columns), start, stop, request)
        except _Gone as error:
            raise self._gone(error) from None
        except _wire.WireError as error:
            raise self._gone(_Gone(f"it sent values that do not read ({error})")) from None
        except (RequestNotSent, _wire.TooDeep) as error:
            raise self._unsent(error) from None
        finally:
            self._worker.idle()

    def _returned(self, wanted: int, start: int, stop: int, request: Any) -> Any:
        reply = self._worker.take()
        if reply.get("op") == "raised":
            raise _raised(reply.get("class"))
        if reply.get("op") != "returned" or not isinstance(reply.get("outer"), dict):
            raise _Gone("it answered generate with something else")
        outer = reply["outer"]
        if outer.get("class") not in ("list", "tuple"):
            return _wire.opaque(str(outer.get("class")))
        length = _whole(outer.get("length"))
        shapes = reply.get("columns")
        if shapes is None:
            if length == wanted:
                raise _Gone("it sent no columns for a list of the right length")
            return _wire.Counted(length)
        if length != wanted or not isinstance(shapes, list) or len(shapes) != wanted:
            raise _Gone("it sent a shape that is not the one asked for")
        rows = stop - start
        columns: List[Any] = []
        filling: Dict[int, List[Any]] = {}
        for index, shape in enumerate(shapes):
            kind = shape.get("class") if isinstance(shape, dict) else None
            if kind not in ("list", "tuple"):
                columns.append(_wire.opaque(str(kind)))
                continue
            size = _whole(shape.get("length"))
            if size != rows:
                columns.append(_wire.Counted(size))
                continue
            filling[index] = []
            columns.append(kind)
        while True:
            message = self._worker.take()
            op = message.get("op")
            if op == "done":
                break
            if op in ("tooLarge", "unreadable"):
                column, row = message.get("column"), message.get("row")
                name = (
                    request.columns[column].name
                    if type(column) is int and 0 <= column < wanted
                    else "?"
                )
                what = (
                    f"is larger than the {_limits.REPLY_LIMIT >> 20} MiB one frame of the worker "
                    "may carry"
                    if op == "tooLarge"
                    else "holds a value the worker's frames cannot carry (a whole number of "
                    "more digits than the interpreter writes, or text that is not Unicode)"
                )
                raise FluxError(
                    FLX_3121,
                    f"{self.label} for {request.expose_id!r}: column {name!r}, row "
                    f"{start + _whole(row)} {what}",
                )
            column = message.get("column")
            if op != "chunk" or type(column) is not int or column not in filling:
                raise _Gone("it sent a chunk of a column that was not asked for")
            items = filling[column]
            if message.get("offset") != len(items):
                raise _Gone("it sent a chunk out of order")
            values = _wire.decode_columns_value(message.get("kind"), message.get("values"))
            if len(items) + len(values) > rows:
                raise _Gone("it sent more values than the column has rows")
            items.extend(values)
        for index, items in filling.items():
            if len(items) != rows:
                raise _Gone("it sent fewer values than the column has rows")
            columns[index] = list(items) if columns[index] == "list" else tuple(items)
        return columns if outer["class"] == "list" else tuple(columns)


# ----------------------------------------------------------------------------- starting one


def _engine_root() -> str:
    return os.path.realpath(os.path.dirname(flux_engine.__file__))


def _installation_directories() -> List[str]:
    """The directories this environment installs packages into: where the engine's dependencies lie."""
    paths = sysconfig.get_paths()
    return _unique([paths.get("purelib", ""), paths.get("platlib", "")])


def _read_roots(resolved: ResolvedGenerator) -> List[str]:
    """Everything the worker may read: the interpreter, the engine and the environment it is
    installed into, and the plugin directory."""
    return _unique(
        [
            *_interpreter_roots(),
            _engine_root(),
            *_installation_directories(),
            resolved.install_root,
        ]
    )


def _seatbelt_command(reads: Sequence[str], tail: Sequence[str]) -> List[str]:
    executable, real = _python()
    block = [_policy.SEATBELT_EXEC_RULE, _policy.seatbelt_read_rule(len(reads))]
    profile = _PROFILE.read_text(encoding="utf-8") + "\n" + "\n".join(block) + "\n"
    launched = _framework_binary() or real
    argv = [
        _SANDBOX_EXEC,
        "-p",
        profile,
        "-D",
        f"EXEC0={executable}",
        "-D",
        f"EXEC1={real}",
        "-D",
        f"EXEC2={launched}",
    ]
    for index, path in enumerate(reads):
        argv += ["-D", f"READ{index}={path}"]
    return [*argv, *tail]


def command(mechanism: str, reads: Sequence[str]) -> List[str]:
    """The command that starts a worker under *mechanism*, reading only *reads*."""
    tail = [_python()[0], "-I", "-S", "-B", str(_WORKER)]
    if mechanism == SEATBELT:
        return _seatbelt_command(reads, tail)
    if mechanism == BUBBLEWRAP:
        bwrap = shutil.which("bwrap")
        if bwrap is None:  # pragma: no cover - chosen only after the probe found it
            raise FluxError(FLX_3126, "bubblewrap is no longer on PATH")
        return _bubblewrap_command(bwrap, reads, tail)
    return tail


def start(
    resolved: ResolvedGenerator,
    *,
    expose_id: str,
    options: Any,
    name: str,
    mechanism: str,
    limits: Optional[Limits] = None,
) -> SandboxedGenerator:
    """Start the worker for *resolved* under *mechanism*, import the plugin there, call its factory.

    Refusals, each before the plugin's code could run in the engine's process: the worker could not
    confine itself (``FLX-3126``), the loaded module's file is not inside the package the engine
    checked or not in its ``RECORD`` (``FLX-3118``, from :func:`flux_engine.generators.registry.check_origin`), importing it or calling its factory raised
    (``FLX-3124``), or the worker failed (``FLX-3127``). *name* is
    how a message names the plugin from here on. The worker's error file lives in a private
    temporary directory the engine makes and removes.
    """
    limits = limits or default_limits()
    reads = _read_roots(resolved)
    space = None if limits.memory_bytes is None else 2 * limits.memory_bytes + _ADDRESS_SPARE
    token = secrets.token_hex(32)
    label = registry.plugin_label(resolved, expose_id)
    try:
        worker = _Worker(command(mechanism, reads), limits)
    except (OSError, RuntimeError) as error:  # RuntimeError: no thread could be started
        raise FluxError(
            FLX_3127, f"{label}: the sandboxed worker could not be started ({type(error).__name__})"
        ) from error
    generator = SandboxedGenerator(worker, name, mechanism)
    module, attr = registry.entry_target(resolved)
    try:
        worker.put(
            {
                "op": "init",
                "protocol": _limits.PROTOCOL,
                "token": token,
                "mechanism": mechanism,
                "limits": {
                    "cpu": int(limits.cpu_seconds),
                    "nofile": int(limits.nofile),
                    "addressSpace": space,
                },
                "read": reads,
                "plugin": {
                    "module": module,
                    "attr": attr,
                    "directory": str(resolved.install_root),
                    "plugin": registry.normalize_distribution(resolved.distribution),
                    "names": sorted(resolved.import_names),
                },
                "options": _wire.encode_value(options),
            }
        )
        reply = worker.take()
        if reply.get("op") == "failed" and reply.get("phase") == "confine":
            cause = _rebuilt(reply.get("error"))
            raise FluxError(
                FLX_3126,
                f"{label}: the worker could not confine itself under {mechanism} "
                f"({registry.failure_text(cause)}), so nothing of the plugin was imported",
            )
        if reply.get("op") == "failed" and reply.get("token") == token:
            _refuse_failed(resolved, reply, label)
        if (
            reply.get("op") != "ready"
            or reply.get("protocol") != _limits.PROTOCOL
            or reply.get("token") != token
        ):
            raise _Gone("its first answer is not this protocol's ready, with this run's token")
        file = reply.get("file")
        registry.check_origin(resolved, Path(file) if isinstance(file, str) else None)
        worker.idle()
    except (RequestNotSent, _wire.TooDeep) as error:
        generator.close()
        raise FluxError(FLX_3127, f"{label}: {unsent_text(error)}") from None
    except _Gone as error:
        quoted = worker.error_tail()
        generator.close()
        raise FluxError(
            FLX_3127,
            f"{label}: the plugin's sandboxed worker failed before the plugin was loaded: {error}; "
            f"the {mechanism} sandbox may have refused to start the interpreter{quoted}",
        ) from None
    except BaseException:
        generator.close()
        raise
    return generator


def _refuse_failed(resolved: ResolvedGenerator, reply: Dict[str, Any], label: str) -> None:
    phase = reply.get("phase")
    if phase == "origin":
        file = reply.get("origin")
        registry.check_origin(resolved, Path(file) if isinstance(file, str) else None)
        raise _Gone("it reported a module file that is not the one it loaded")
    error = _rebuilt(reply.get("error"))
    if phase == "import":
        extra = (
            registry.missing_module_text(resolved, error)
            if isinstance(error, ModuleNotFoundError)
            else ""
        )
        raise FluxError(
            FLX_3124,
            f"{label}: importing the module {printable(resolved.value)} failed "
            f"({registry.failure_text(error)}){extra}",
        )
    raise FluxError(
        FLX_3124, f"{label}: calling the factory failed ({registry.failure_text(error)})"
    )
