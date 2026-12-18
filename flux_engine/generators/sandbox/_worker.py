# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The worker a generator plugin runs in (started by :mod:`flux_engine.generators.sandbox._host`).

Run as ``python -I -S -B <this file>`` under the platform's sandbox: isolated mode, so no environment
variable, user site or current directory reaches it; no ``site``, so no ``.pth`` file runs; no
bytecode written. It speaks the frames of :mod:`flux_engine.consumers._frames` on its two pipes and
nothing else, in this order:

1. Load the engine's package from beside this file (nothing else is on the path yet), move the two
   pipes to descriptors of their own and put ``/dev/null`` on 0 and 1, so a plugin that prints or reads
   its standard streams cannot touch the frames.
2. Read ``init``: the protocol, the token, the limits, the directories it may read and the plugin: its
   plugin directory, its distribution, the top-level names that directory may serve, and the module
   and attribute its entry point names.
3. Lower the resource limits, and on Linux confine itself (:mod:`._linux`), before any code that is not
   the engine's or the standard library's is imported.
4. Install the plugin finder (:mod:`flux_engine.generators._finder`, after the standard library's own),
   import the entry point's module and call ``factory(options)``. The plugin directory is never on
   ``sys.path``, so nothing in it is found except by the names the engine sent.
5. Answer ``ready`` (the protocol, the token, the interpreter, what was applied, the keys of its
   environment and never a value, the loaded module's file), or ``failed`` naming the phase
   (``confine``, ``import``, ``factory``): that is its first and only first reply. The engine checks
   the file it reports against the ``RECORD`` it read before the worker started.
6. Answer ``statement``, ``model`` and ``generate`` until ``stop`` or the end of the pipe. A
   ``model`` request names the size of the one payload frame that follows it, which holds the
   plugin's model as the engine read it from its store (ADR 0042 section 4 step 3); the frame is read
   within that size, and must hold exactly it, before the plugin's ``load_model(data)`` takes it. The
   worker takes one model at most and never opens a store or a path for it.

What the plugin returns is sent as it is (:mod:`._wire`); the engine checks every value. A plugin's
exception crosses as its class name, and an import or factory failure as its class, its message and
the module a ``ModuleNotFoundError`` names: the engine scrubs and quotes them as it does in its own
process.
"""

from __future__ import annotations

import os
import sys


def _load_engine() -> None:
    """Make ``flux_engine`` importable from the package this file belongs to, and from nowhere else."""
    import importlib.util

    here = os.path.dirname(os.path.realpath(__file__))
    engine = os.path.dirname(os.path.dirname(here))
    spec = importlib.util.spec_from_file_location(
        "flux_engine", os.path.join(engine, "__init__.py"), submodule_search_locations=[engine]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["flux_engine"] = module
    spec.loader.exec_module(module)


_load_engine()

import importlib  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import IO, Any, Dict, List, Optional  # noqa: E402

from flux_engine.consumers import _frames  # noqa: E402
from flux_engine.generators import _finder  # noqa: E402
from flux_engine.generators.request import ColumnRequest, Request  # noqa: E402
from flux_engine.generators.sandbox import _limits, _wire  # noqa: E402

#: The most of a failure's message the worker sends. The engine scrubs the whole of it before it
#: picks the first line and cuts that, so a secret that straddles the cut is still found.
_TEXT_LIMIT = 4096


def _streams() -> "tuple[IO[bytes], IO[bytes]]":
    reader = os.fdopen(os.dup(0), "rb")
    writer = os.fdopen(os.dup(1), "wb")
    null = os.open(os.devnull, os.O_RDWR)
    os.dup2(null, 0)
    os.dup2(null, 1)
    os.close(null)
    sys.stdin = open(os.devnull, encoding="utf-8")  # noqa: SIM115 (for the life of the process)
    sys.stdout = open(os.devnull, "a", encoding="utf-8")  # noqa: SIM115
    return reader, writer


def _send(writer: IO[bytes], document: Dict[str, Any]) -> None:
    _frames.write_frame(writer, _frames.encode_header(document), _limits.REPLY_LIMIT)


def _failure(error: BaseException) -> Dict[str, Any]:
    text = str(error)[:_TEXT_LIMIT]
    missing = getattr(error, "name", None) if isinstance(error, ModuleNotFoundError) else None
    return {
        "class": type(error).__name__,
        "text": text,
        "missing": missing if isinstance(missing, str) else None,
    }


def _module_file(loaded: Any) -> Optional[str]:
    import types

    module = loaded if isinstance(loaded, types.ModuleType) else None
    if module is None:
        module = sys.modules.get(str(getattr(loaded, "__module__", "")))
    file = getattr(module, "__file__", None)
    return os.path.realpath(file) if isinstance(file, str) else None


def _plugin_spec(init: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The plugin part of ``init`` when it is shaped as the engine sends it, else ``None``."""
    spec = init.get("plugin")
    if not isinstance(spec, dict):
        return None
    names = spec.get("names")
    texts = ("module", "attr", "directory", "plugin")
    if not all(isinstance(spec.get(key), str) for key in texts):
        return None
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        return None
    return spec


def _load(spec: Dict[str, Any]) -> Any:
    """Import the entry point's module through the plugin finder, then walk to its attribute."""
    _finder.admit(Path(spec["directory"]), spec["plugin"], frozenset(spec["names"]))
    loaded: Any = importlib.import_module(spec["module"])
    for part in filter(None, spec["attr"].split(".")):
        loaded = getattr(loaded, part)
    return loaded


def _columns(writer: IO[bytes], returned: Any, wanted: int, rows: int) -> None:
    """Send what ``generate`` returned: its shape, then the values of every column of the right length."""
    if not isinstance(returned, (list, tuple)):
        _send(writer, {"op": "returned", "outer": {"class": _wire_name(returned)}})
        return
    outer = {"class": "list" if isinstance(returned, list) else "tuple", "length": len(returned)}
    if len(returned) != wanted:
        _send(writer, {"op": "returned", "outer": outer})
        return
    shapes: List[Dict[str, Any]] = []
    for values in returned:
        if not isinstance(values, (list, tuple)):
            shapes.append({"class": _wire_name(values)})
        else:
            kind = "list" if isinstance(values, list) else "tuple"
            shapes.append({"class": kind, "length": len(values)})
    _send(writer, {"op": "returned", "outer": outer, "columns": shapes})
    for index, (values, shape) in enumerate(zip(returned, shapes, strict=True)):
        if shape.get("length") != rows:
            continue
        for offset in range(0, rows, _wire.CHUNK_ROWS):
            _chunk(writer, index, offset, list(values[offset : offset + _wire.CHUNK_ROWS]))
    _send(writer, {"op": "done"})


def _chunk(writer: IO[bytes], column: int, offset: int, values: List[Any]) -> None:
    """One frame of a column's values, split in two until it fits the bound, or one value too large."""
    kind, items = _wire.encode_chunk(values)
    try:
        frame: Optional[bytes] = _frames.encode_header(
            {"op": "chunk", "column": column, "offset": offset, "kind": kind, "values": items}
        )
    except ValueError:  # an int past the digit limit, text that is not Unicode
        frame = None
    if frame is not None and len(frame) <= _limits.REPLY_LIMIT:
        _frames.write_frame(writer, frame, _limits.REPLY_LIMIT)
        return
    if len(values) == 1:
        problem = "tooLarge" if frame is not None else "unreadable"
        _send(writer, {"op": problem, "column": column, "row": offset})
        raise _Stop()
    half = len(values) // 2
    _chunk(writer, column, offset, values[:half])
    _chunk(writer, column, offset + half, values[half:])


def _wire_name(value: Any) -> str:
    return type(value).__name__


class _Stop(Exception):
    pass


def _model(reader: IO[bytes], writer: IO[bytes], plugin: Any, message: Dict[str, Any]) -> bool:
    """Read the model frame *message* announces and hand it to the plugin; ``False`` ends the worker."""
    size = message.get("size")
    if type(size) is not int or not 0 <= size <= _limits.MODEL_LIMIT:
        return False
    try:
        data = _frames.read_frame(reader, size)
    except (EOFError, _frames.FrameError):
        return False
    if len(data) != size:
        return False
    take = getattr(plugin, "load_model", None)
    if not callable(take):
        _send(writer, {"op": "noLoadModel"})
        return True
    try:
        returned = take(data)
    except BaseException as error:  # noqa: BLE001 (a plugin's failure is reported by class)
        _send(writer, {"op": "raised", "class": type(error).__name__})
        return True
    if hasattr(returned, "__await__"):
        # An ``async def load_model`` returns a coroutine that never ran: nothing was loaded.
        close = getattr(returned, "close", None)
        if callable(close):
            close()
        _send(writer, {"op": "raised", "class": "TypeError"})
        return True
    _send(writer, {"op": "loaded"})
    return True


def _state(writer: IO[bytes], plugin: Any, request: Any) -> None:
    """Answer one ``statement`` request: the plugin's value, or the class of what it raised."""
    try:
        stated = plugin.statement(request)
    except BaseException as error:  # noqa: BLE001 (a plugin's failure is reported by class)
        _send(writer, {"op": "raised", "class": type(error).__name__})
        return
    try:
        value = _wire.encode_value(stated, exact=True)
        _frames.encode_header({"op": "stated", "value": value})
    except Exception:  # noqa: BLE001 (nested too deep, or a value JSON cannot carry)
        value = ["o", "value that does not cross"]
    _send(writer, {"op": "stated", "value": value})


def _generate(writer: IO[bytes], plugin: Any, request: Any, message: Dict[str, Any]) -> bool:
    """Answer one ``generate`` request. False when the request itself is malformed: the worker ends."""
    start, stop = message.get("start"), message.get("stop")
    if type(start) is not int or type(stop) is not int or not 0 <= start <= stop:
        return False
    try:
        returned = plugin.generate(request, start, stop)
    except BaseException as error:  # noqa: BLE001
        _send(writer, {"op": "raised", "class": type(error).__name__})
        return True
    try:
        _columns(writer, returned, len(request.columns), stop - start)
    except _Stop:
        pass
    return True


def _serve(reader: IO[bytes], writer: IO[bytes], plugin: Any) -> None:
    taken = False
    while True:
        try:
            message = _frames.read_header(reader, _limits.REQUEST_LIMIT)
        except EOFError:
            return
        op = message.get("op")
        if op == "stop":
            return
        if op == "model":
            if taken or not _model(reader, writer, plugin, message):
                return
            taken = True
            continue
        if op not in ("statement", "generate"):
            return
        request = _wire.decode_request(message.get("request"), Request, ColumnRequest)
        if op == "statement":
            _state(writer, plugin, request)
        elif not _generate(writer, plugin, request, message):
            return


def main() -> int:
    reader, writer = _streams()
    try:
        init = _frames.read_header(reader, _limits.REQUEST_LIMIT)
    except (EOFError, _frames.FrameError):
        return 2
    if init.get("op") != "init" or init.get("protocol") != _limits.PROTOCOL:
        return 2
    try:
        applied = _limits.apply(init.get("limits") or {})
        if init.get("mechanism") in ("landlock", "bubblewrap"):
            from flux_engine.generators.sandbox import _linux

            applied.update(
                _linux.confine(
                    [str(path) for path in init.get("read", [])],
                    require_landlock=init.get("mechanism") == "landlock",
                )
            )
    except Exception as error:  # noqa: BLE001 (it is reported, and no plugin code runs)
        _send(writer, {"op": "failed", "phase": "confine", "error": _failure(error)})
        return 3
    token = init.get("token")
    spec = _plugin_spec(init)
    if spec is None:
        return 2
    try:
        loaded = _load(spec)
    except BaseException as error:  # noqa: BLE001
        failure = {"op": "failed", "token": token, "phase": "import", "error": _failure(error)}
        _send(writer, failure)
        return 5
    try:
        plugin = loaded(_wire.decode_value(init.get("options")))
    except BaseException as error:  # noqa: BLE001
        failure = {"op": "failed", "token": token, "phase": "factory", "error": _failure(error)}
        _send(writer, failure)
        return 6
    _send(
        writer,
        {
            "op": "ready",
            "protocol": _limits.PROTOCOL,
            "token": token,
            "python": ".".join(str(part) for part in sys.version_info[:3]),
            "applied": applied,
            "environment": sorted(os.environ),
            "file": _module_file(loaded),
        },
    )
    _serve(reader, writer, plugin)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
