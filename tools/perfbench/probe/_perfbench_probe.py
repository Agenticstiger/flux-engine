# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The probe perfbench loads into every Python process of a probe run (see sitecustomize.py).

It counts work, never time: Philox blocks drawn, parent rows looked up, and the per-run
tables built (counted layouts, period layouts, history rows, history chains, projection sources), and it
notes CPU time per ``--timings`` phase of the run's own process, per slice and per worker.
Each process writes one JSON file into ``PERFBENCH_PROBE_DIR`` as it ends. No plan, receipt,
digest or run file sees any of it, and perfbench checks that a probed run's bytes equal an
unprobed run's, so the counters stay outside every digest.

How it reaches the workers. A forkserver worker is an ``os.fork()`` of the server, a fresh
interpreter, so this module runs once there and every worker inherits what it set up;
``os.register_at_fork`` marks each new worker and clears what it inherited. Functions are
wrapped when their module is first imported, by a meta path finder whose loader runs the
real ``exec_module`` and then the hooks (the post-import hooks of wrapt, BSD-2-Clause,
adapted), and every name another engine module imported is bound to the wrapper. A worker
leaves through ``os._exit``, which skips ``atexit``, so ``os._exit`` writes first (the
``patch = _exit`` of coverage.py, Apache-2.0, adapted).

A hook whose target is missing is recorded as missing, never guessed: perfbench refuses a
probe run in which a required hook was not installed.
"""

from __future__ import annotations

import atexit
import functools
import importlib.abc
import json
import os
import resource
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

COUNTS: Dict[str, int] = {}
BUILDS: Dict[str, int] = {}
SLICES: List[List[Any]] = []
PHASES: Dict[str, List[float]] = {}
HOOKED: Dict[str, bool] = {}
_STATE: Dict[str, Any] = {"dir": "", "role": "helper", "dumped": False, "started": time.time()}
_MARK: Dict[str, float] = {}
_LRU_BASE: Dict[str, int] = {}
#: id(original) -> (original, wrapper), so a name bound by ``from x import f`` is rebound too.
_WRAPPERS: Dict[int, Tuple[Any, Any]] = {}

Size = Callable[[Sequence[Any], Dict[str, Any]], int]


def _add(table: Dict[str, int], key: str, n: int) -> None:
    table[key] = table.get(key, 0) + n


def _rows_of_first(args: Sequence[Any], kwargs: Dict[str, Any]) -> int:
    first = args[0] if args else next(iter(kwargs.values()))
    return int(first.shape[0])


def _size_of_first(args: Sequence[Any], kwargs: Dict[str, Any]) -> int:
    return int((args[0] if args else next(iter(kwargs.values()))).size)


def _one(args: Sequence[Any], kwargs: Dict[str, Any]) -> int:
    return 1


def _rows_argument(args: Sequence[Any], kwargs: Dict[str, Any]) -> int:
    return len(args[3] if len(args) > 3 else kwargs["rows"])


Make = Callable[[Callable[..., Any], Any], Callable[..., Any]]


def _counting(key: str, size: Size) -> Make:
    def make(real: Callable[..., Any], module: Any) -> Callable[..., Any]:
        @functools.wraps(real)
        def counted(*args: Any, **kwargs: Any) -> Any:
            try:
                n = size(args, kwargs)
            except Exception:  # noqa: BLE001  a counter must never change what the call does
                n = 0
                _add(COUNTS, "probe_errors", 1)
            _add(COUNTS, key, n)
            return real(*args, **kwargs)

        return counted

    return make


def _building(label: str) -> Make:
    def make(real: Callable[..., Any], module: Any) -> Callable[..., Any]:
        @functools.wraps(real)
        def built(*args: Any, **kwargs: Any) -> Any:
            out = real(*args, **kwargs)
            _add(BUILDS, label, 1)
            return out

        return built

    return make


_HISTORY_READERS = (
    "flux_engine.generator.periods",
    "flux_engine.generator.events",
    "flux_engine.generator.projections",
)


def _history_rows(key: str) -> Make:
    """Count the rows a projected emit's own module asks the history to make, per call.

    Only a call from the periods, events or projection module counts: those regenerate the
    history rows their slice spans, while the rest of the run asks for rows of its own emits.
    """

    def make(real: Callable[..., Any], module: Any) -> Callable[..., Any]:
        @functools.wraps(real)
        def counted(*args: Any, **kwargs: Any) -> Any:
            counting = False
            drawn = COUNTS.get("philox_blocks", 0)
            try:
                caller = sys._getframe(1).f_globals.get("__name__", "")
                if caller in _HISTORY_READERS:
                    low = args[1] if len(args) > 1 else kwargs["start"]
                    high = args[2] if len(args) > 2 else kwargs["stop"]
                    _add(COUNTS, key, int(high) - int(low))
                    _add(COUNTS, f"{key}_{caller.rsplit('.', 1)[-1]}", int(high) - int(low))
                    counting = True
            except Exception:  # noqa: BLE001  a counter must never change what the call does
                _add(COUNTS, "probe_errors", 1)
            try:
                return real(*args, **kwargs)
            finally:
                if counting:
                    _add(COUNTS, f"{key}_philox", COUNTS.get("philox_blocks", 0) - drawn)

        return counted

    return make


def _worked_out(label: str) -> Optional[int]:
    """How many tables of *label* this process worked out itself, when the engine counts them.

    A process that is handed a table holds it in its own store too, so a new entry in the store no
    longer says the process built it. An engine without the hand-over does not count them.
    """
    handover = sys.modules.get("flux_engine.generator.handover")
    counted = getattr(handover, "builds", None)
    return int(counted().get(label, 0)) if callable(counted) else None


def _kept(label: str, memo: str) -> Make:
    """A build counted as a new entry in the module's own memo, for a function that keeps one.

    Where the engine counts the tables a process worked out (:func:`_worked_out`), that count
    decides: a table handed over is no build.
    """

    def make(real: Callable[..., Any], module: Any) -> Callable[..., Any]:
        @functools.wraps(real)
        def kept(*args: Any, **kwargs: Any) -> Any:
            held = getattr(module, memo, None)
            before = len(held) if isinstance(held, dict) else None
            worked = _worked_out(label)
            out = real(*args, **kwargs)
            held = getattr(module, memo, None)
            after = _worked_out(label)
            if after is not None:
                if after > (worked or 0):
                    _add(BUILDS, label, 1)
            elif before is not None and isinstance(held, dict) and len(held) != before:
                _add(BUILDS, label, 1)
            return out

        return kept

    return make


def _slicing(real: Callable[..., Any], module: Any) -> Callable[..., Any]:
    @functools.wraps(real)
    def sliced(task: Any, *args: Any, **kwargs: Any) -> Any:
        cpu, wall = time.process_time(), time.perf_counter()
        try:
            return real(task, *args, **kwargs)
        finally:
            try:
                SLICES.append(
                    [
                        str(task[0]),
                        int(task[1]),
                        int(task[2]),
                        round(time.process_time() - cpu, 6),
                        round(time.perf_counter() - wall, 6),
                    ]
                )
            except Exception:  # noqa: BLE001
                _add(COUNTS, "probe_errors", 1)

    return sliced


#: The functions each module's hooks wrap: ``(attribute, make)``, where ``make(real, module)``
#: returns the wrapper. An attribute may name a method as ``Class.method``.
HOOKS: Dict[str, List[Tuple[str, Make]]] = {
    "flux_engine.core.kernel2": [
        ("philox_arrays", _counting("philox_blocks", _rows_of_first)),
        ("philox_word0", _counting("philox_blocks", _rows_of_first)),
        ("_block", _counting("philox_blocks", _one)),
        ("_mulhilo", _counting("mulhilo_elements", _size_of_first)),
    ],
    "flux_engine.generator.relations": [
        ("RelationReader._view_batch", _counting("lookups", _rows_argument)),
    ],
    "flux_engine.generator.rows": [("generate_row_slice", _history_rows("history_rows"))],
    "flux_engine.generator.counts": [("counted_layout", _building("counted layouts"))],
    "flux_engine.generator.periods": [
        ("_build", _building("period layouts")),
        ("history_rows", _kept("history rows", "_HISTORY_ROWS")),
    ],
    "flux_engine.generator.history": [("_chain", _building("history chains"))],
    "flux_engine.generator.projections": [
        ("sources_of", _kept("projection sources", "_SOURCES")),
    ],
    "flux_engine.stages._parallel": [
        ("_run_slice", _slicing),
        # A pool the run's process starts: its workers must each write their figures.
        ("FramedPool.__init__", _counting("pools", _one)),
    ],
}


def _install(module: Any) -> None:
    for attribute, make in HOOKS.get(module.__name__, ()):
        label = f"{module.__name__}.{attribute}"
        owner: Any = module
        name = attribute
        if "." in attribute:
            owner_name, name = attribute.split(".", 1)
            owner = getattr(module, owner_name, None)
        real = getattr(owner, name, None) if owner is not None else None
        if real is None or not callable(real):
            HOOKED[label] = False
            continue
        wrapper = make(real, module)
        setattr(owner, name, wrapper)
        _WRAPPERS[id(real)] = (real, wrapper)
        HOOKED[label] = True
    if module.__name__ == "flux_engine.stages.timings":
        HOOKED[f"{module.__name__}.Timings"] = _install_timings(module)


def _phase(timings: Any, name: str, wall: float) -> None:
    now = time.process_time()
    cpu = now - getattr(timings, "_perfbench_cpu", now)
    timings._perfbench_cpu = now
    entry = PHASES.setdefault(name, [0.0, 0.0, 0])
    entry[0] += cpu
    entry[1] += wall
    entry[2] += 1
    _MARK["last"] = now


def _install_timings(module: Any) -> bool:
    """CPU time per ``--timings`` phase: read at every boundary a span or a lap marks."""
    cls = getattr(module, "Timings", None)
    lap = getattr(module, "lap", None)
    if cls is None or lap is None or not all(hasattr(cls, n) for n in ("__init__", "add", "lap")):
        return False
    real_init, real_add, real_lap = cls.__init__, cls.add, cls.lap

    def init(self: Any, *args: Any, **kwargs: Any) -> None:
        real_init(self, *args, **kwargs)
        _MARK.setdefault("startup", time.process_time())
        self._perfbench_cpu = time.process_time()

    def add(self: Any, name: str, seconds: float, *args: Any, **kwargs: Any) -> Any:
        _phase(self, name, seconds)
        return real_add(self, name, seconds, *args, **kwargs)

    def lap_method(self: Any, name: str, *args: Any, **kwargs: Any) -> Any:
        before = getattr(self, "_last", None)
        out = real_lap(self, name, *args, **kwargs)
        after = getattr(self, "_last", None)
        _phase(self, name, (after - before) if before is not None and after is not None else 0.0)
        return out

    @functools.wraps(lap)
    def lap_function(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "start":  # resets the wall mark without a lap, so the CPU mark goes with it
            current = getattr(module, "_CURRENT", None)
            timings = current.get() if current is not None else None
            if timings is not None:
                timings._perfbench_cpu = time.process_time()
        return lap(name, *args, **kwargs)

    cls.__init__, cls.add, cls.lap = init, add, lap_method
    module.lap = lap_function
    _WRAPPERS[id(lap)] = (lap, lap_function)
    return True


def _rebind(module: Any) -> None:
    if not _WRAPPERS:
        return
    space = getattr(module, "__dict__", {})
    for key, value in list(space.items()):
        pair = _WRAPPERS.get(id(value))
        if pair is not None and pair[0] is value:
            space[key] = pair[1]


def _after_import(module: Any) -> None:
    if module.__name__ in HOOKS or module.__name__ == "flux_engine.stages.timings":
        _install(module)
        for name, other in list(sys.modules.items()):
            if name.startswith("flux_engine") and other is not None:
                _rebind(other)
    else:
        _rebind(module)


class _Loader(importlib.abc.Loader):
    """Runs the real loader, then the hooks for the module it loaded."""

    def __init__(self, real: Any) -> None:
        self.real = real

    def create_module(self, spec: Any) -> Any:
        return self.real.create_module(spec)

    def exec_module(self, module: Any) -> None:
        module.__loader__ = self.real
        if getattr(module, "__spec__", None) is not None:
            module.__spec__.loader = self.real
        self.real.exec_module(module)
        _after_import(module)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.real, name)


class _Finder(importlib.abc.MetaPathFinder):
    """Finds an engine module with the other finders and gives it the hooks' loader."""

    def find_spec(self, name: str, path: Any = None, target: Any = None) -> Any:
        if not name.startswith("flux_engine"):
            return None
        for finder in sys.meta_path:
            find = getattr(finder, "find_spec", None)
            if finder is self or find is None:
                continue
            spec = find(name, path, target)
            if spec is not None:
                break
        else:
            return None
        if spec.loader is not None and hasattr(spec.loader, "exec_module"):
            spec.loader = _Loader(spec.loader)
        return spec


def _misses_of(name: str, module: Any) -> Dict[str, int]:
    """The misses of each ``functools.lru_cache`` function *module* defines."""
    found: Dict[str, int] = {}
    for key, value in list(getattr(module, "__dict__", {}).items()):
        info = getattr(value, "cache_info", None)
        if not callable(info) or getattr(value, "__module__", None) != name:
            continue
        try:
            misses = int(info().misses)
        except Exception:  # noqa: BLE001
            continue
        if misses:
            found[f"{name}.{key}"] = misses
    return found


def _lru_misses() -> Dict[str, int]:
    found: Dict[str, int] = {}
    for name, module in list(sys.modules.items()):
        if name.startswith("flux_engine") and module is not None:
            found.update(_misses_of(name, module))
    return found


def _footprint_peak() -> Optional[int]:
    """macOS: this process's lifetime peak footprint. Linux keeps no peak PSS, so ``None`` there
    (its peak resident size is ``max_rss_bytes``)."""
    try:
        if sys.platform == "darwin":
            sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            try:
                from perfbench_system import _mac
            finally:
                sys.path.pop(0)
            mac = _mac()
            got = mac.usage(os.getpid()) if mac is not None else None
            return None if got is None else int(got[2])
    except Exception:  # noqa: BLE001
        return None
    return None


def dump() -> None:
    """Write this process's figures, once, to ``<dir>/<role>-<pid>.json``."""
    if _STATE["dumped"] or _STATE["role"] == "helper":
        return
    _STATE["dumped"] = True
    pid = os.getpid()
    try:
        usage = resource.getrusage(resource.RUSAGE_SELF)
        lru = {k: v - _LRU_BASE.get(k, 0) for k, v in _lru_misses().items()}
        doc = {
            "role": _STATE["role"],
            "pid": pid,
            "ppid": os.getppid(),
            "cpu": round(usage.ru_utime + usage.ru_stime, 6),
            "cpu_user": round(usage.ru_utime, 6),
            "cpu_system": round(usage.ru_stime, 6),
            "max_rss_bytes": usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024),
            "footprint_peak_bytes": _footprint_peak(),
            "alive_s": round(time.time() - _STATE["started"], 4),
            "counts": dict(COUNTS),
            "builds": dict(BUILDS),
            "lru_misses": {k: v for k, v in lru.items() if v},
            "slices": list(SLICES),
            "phases": {k: [round(v[0], 6), round(v[1], 6), int(v[2])] for k, v in PHASES.items()},
            "startup_cpu": _MARK.get("startup"),
            "last_boundary_cpu": _MARK.get("last"),
            "hooks": dict(HOOKED),
        }
        path = os.path.join(_STATE["dir"], f"{_STATE['role']}-{pid}.json")
        with open(path + ".part", "w", encoding="utf-8") as handle:
            json.dump(doc, handle)
        os.replace(path + ".part", path)
    except Exception as error:  # noqa: BLE001  the run itself must not fail for the probe
        try:
            with open(os.path.join(_STATE["dir"], f"error-{pid}.txt"), "w") as handle:
                handle.write(repr(error))
        except OSError:
            pass


def _forked() -> None:
    _STATE.update(role="worker", dumped=False, started=time.time())
    COUNTS.clear()
    BUILDS.clear()
    SLICES.clear()
    PHASES.clear()
    _MARK.clear()
    _LRU_BASE.clear()
    _LRU_BASE.update(_lru_misses())


_REAL_EXIT = os._exit


def _exit(code: int) -> None:
    dump()
    _REAL_EXIT(code)


def start() -> None:
    """Install the hooks in this process; ``PERFBENCH_PROBE_ROLE=main`` marks the run's own."""
    _STATE["dir"] = os.environ["PERFBENCH_PROBE_DIR"]
    role = os.environ.pop("PERFBENCH_PROBE_ROLE", "")  # popped: the run's children are not it
    argv = " ".join(getattr(sys, "orig_argv", sys.argv))
    _STATE["role"] = role or ("worker" if "spawn_main" in argv else "helper")
    sys.meta_path.insert(0, _Finder())
    for name, module in list(sys.modules.items()):
        if name.startswith("flux_engine") and module is not None:
            _after_import(module)
    os.register_at_fork(after_in_child=_forked)
    os._exit = _exit  # type: ignore[assignment]  # it still never returns
    atexit.register(dump)
