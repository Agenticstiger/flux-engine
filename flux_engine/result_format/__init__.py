# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The versioned result document every command prints under ``--json``.

One document shape, built in one place, so the command line and the library
facade cannot drift apart: ``fluxsim <stage> --json`` prints
``json.dumps(envelope(result), indent=2, sort_keys=True)``, and
:func:`flux_engine.engine.envelope` hands an in-process host the same object.

**The format version.** :data:`FORMAT_VERSION` is a ``major.minor`` string,
the model ``terraform show -json`` uses for its ``format_version`` (and
``cargo metadata`` for ``--format-version``). A minor increment only adds:
a new optional key, a new stage schema, a new value where the schema leaves
the set open. A major increment removes or renames a key, changes a type,
or narrows a value. A consumer rejects a document whose major version it
does not know, and ignores keys it does not recognise, so it keeps working
across every minor version of its major. docs/spec/RESULT-SPEC.md states
the rules in full.

**The schemas.** One JSON Schema (Draft 2020-12) per facade stage, shipped
inside the package so a host reads them offline and at the version it runs
(:func:`result_schema`), and copied to ``docs/spec/`` by
``scripts/gen_docs.py``. Each schema is the whole document: the envelope
and the artifacts the stage guarantees on success. A failed result
guarantees the envelope and its ``error``, not the artifacts.

The module imports nothing beyond the standard library at module scope, so
the cold path of every command stays as it was.
"""

from __future__ import annotations

import dataclasses
import json
from typing import Any, Dict, Tuple

__all__ = [
    "FORMAT_VERSION",
    "PROGRESS_EVENT_VERSION",
    "SCHEMA_STAGES",
    "envelope",
    "progress_event_schema",
    "progress_event_schema_id",
    "result_schema",
    "schema_id",
    "schema_ids",
]

#: The version of the ``--json`` result document. See the module docstring.
FORMAT_VERSION = "1.2"

#: The stages the facade :mod:`flux_engine.engine` exposes, each with a schema of its own.
#: Every other command prints the same envelope, with artifacts of its own that no schema
#: here pins.
SCHEMA_STAGES: Tuple[str, ...] = (
    "validate",
    "plan",
    "apply",
    "run",
    "verify",
    "ship",
    "replay",
    "sample",
)

#: Where the published copy of each schema lives: the address scheme of the engine's other
#: schemas (``.../spec/<document>/<format>/<Name>.json``), with the major version as the
#: format, because a schema covers every minor version of its major.
_ID_BASE = "https://agenticstiger.github.io/flux/engine/spec/result"


def _major() -> str:
    return FORMAT_VERSION.split(".", 1)[0]


def schema_id(stage: str) -> str:
    """The ``$id`` of the schema of *stage*'s result. Raises ``KeyError`` for another stage."""
    if stage not in SCHEMA_STAGES:
        raise KeyError(stage)
    return f"{_ID_BASE}/{_major()}/Flux{stage.capitalize()}Result.json"


def schema_ids() -> Dict[str, str]:
    """``{stage: $id}`` for every stage with a schema, in loop order."""
    return {stage: schema_id(stage) for stage in SCHEMA_STAGES}


def schema_file_name(stage: str) -> str:
    """The file name of *stage*'s schema, in the package and in ``docs/spec/``."""
    if stage not in SCHEMA_STAGES:
        raise KeyError(stage)
    return f"result-{stage}-{_major()}.schema.json"


def result_schema(stage: str) -> Dict[str, Any]:
    """The JSON Schema of *stage*'s result, read from the installed package.

    A fresh object on every call, so a caller may edit what it gets. Raises
    ``KeyError`` for a stage with no schema.
    """
    from importlib.resources import files

    name = schema_file_name(stage)
    text = files(__name__).joinpath("schemas", name).read_text(encoding="utf-8")
    document: Dict[str, Any] = json.loads(text)
    return document


#: The version of the progress event (``--events``, ``on_event``), a document of its own: it is not
#: a result, so it does not move :data:`FORMAT_VERSION`. Its schema is
#: ``progress-event-<version>.schema.json``.
PROGRESS_EVENT_VERSION = "1"


def progress_event_schema_id() -> str:
    """The ``$id`` of the JSON Schema of one progress event."""
    return (
        "https://agenticstiger.github.io/flux/engine/spec/progress-event/"
        f"{PROGRESS_EVENT_VERSION}/FluxProgressEvent.json"
    )


def progress_event_schema() -> Dict[str, Any]:
    """The JSON Schema of one progress event, read from the installed package (a fresh object)."""
    from importlib.resources import files

    name = f"progress-event-{PROGRESS_EVENT_VERSION}.schema.json"
    text = files(__name__).joinpath("schemas", name).read_text(encoding="utf-8")
    document: Dict[str, Any] = json.loads(text)
    return document


def _json_safe(value: Any) -> Any:
    """Drop the one artifact value that is not data (a live ``PipelineResult``).

    A governed clone record (:mod:`flux_engine.api.clone`) is data too, in the one camelCase form
    :func:`flux_engine.clone.documents.clone_document` gives it, for every surface.
    """
    if dataclasses.is_dataclass(value) and type(value).__module__ == "flux_engine.api.clone":
        from flux_engine.clone.documents import clone_document

        return _json_safe(clone_document(value))
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items() if k != "pipeline"}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def _raw_envelope(result: Any) -> Dict[str, Any]:
    """The envelope of *result* before it is made JSON: values :func:`envelope` renders with ``str``."""
    error = None
    if not result.success:
        # `result.error_code`, never `artifacts["code"]`: artifacts are a stage's OUTPUT, and
        # `fluxsim explain <unregistered code>` puts it in artifacts. Scraping that reported
        # the asked-about code as the reason the command failed. A failure with no catalogued
        # code reports null rather than borrowing an unrelated value.
        error = {
            "code": getattr(result, "error_code", None),
            "message": (result.stderr or "").strip() or None,
        }
    return {
        "formatVersion": FORMAT_VERSION,
        "stage": result.stage,
        "exitCode": result.exit_code,
        "ok": result.success,
        "artifacts": _json_safe(dict(result.artifacts)),
        "error": error,
    }


def envelope(result: Any) -> Dict[str, Any]:
    """The ``--json`` document of *result*, as the command line prints it.

    Plain JSON values only (``dict``, ``list``, ``str``, ``int``, ``float``,
    ``bool``, ``None``), every key a string: a value JSON has no type for (a
    path, a decimal) is its ``str``. The command line prints
    ``json.dumps(envelope(r), indent=2, sort_keys=True)``, so a host that dumps
    it the same way holds what ``fluxsim <stage> --json`` prints for *r*, byte
    for byte.
    """
    rendered: Dict[str, Any] = json.loads(json.dumps(_raw_envelope(result), default=str))
    return rendered
