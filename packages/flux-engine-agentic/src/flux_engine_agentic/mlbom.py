# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The CycloneDX 1.7 ML-BOM entry built from a model lock (``MODEL-LOCK-SPEC.md`` section 5).

Planned and in no release. :func:`build_bom` makes the BOM of the models a person lets a clone
use and of the servers the lock names, from the lock alone: no clock, no call to a server and
nothing a server reported. The same lock and models give the same bytes. :func:`bom_bytes`
writes them as RFC 8785 canonical JSON, and :func:`write_bom` puts them on disk atomically.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence

from flux_engine import safeio
from flux_engine.api.agentic import FLX_4112
from flux_engine.core.errors import FluxError
from flux_engine_agentic import lock as model_lock
from flux_engine_agentic.lock import LockedModel, ModelLock
from flux_stats.privacy_statement import jcs_bytes

__all__ = ["bom_bytes", "build_bom", "write_bom"]

SPEC_VERSION = "1.7"
_FREE_BITS = 122
_MASK_62 = (1 << 62) - 1


def _property(name: str, value: str) -> Dict[str, str]:
    return {"name": name, "value": value}


def _licence(model: LockedModel) -> Dict[str, Any]:
    if model.spdx is not None:
        licence: Dict[str, Any] = {"id": model.spdx}
        if model.terms == "custom" and model.licence_uri is not None:
            licence["url"] = model.licence_uri
    else:
        licence = {"name": model.licence_name}
        if model.licence_uri is not None:
            licence["url"] = model.licence_uri
    return {"license": licence}


def _component(model: LockedModel, *, runtime: bool) -> Dict[str, Any]:
    version = model.version if runtime else model.revision
    reference = (
        f"runtime:{model.name}@{model.version}"
        if runtime
        else (f"model:{model.name}@{model.digest}")
    )
    component: Dict[str, Any] = {
        "type": "application" if runtime else "machine-learning-model",
        "bom-ref": reference,
        "name": model.name,
    }
    if version is not None:
        component["version"] = version
    if not runtime:
        component["supplier"] = {"name": model.provider}
    component["hashes"] = [{"alg": "SHA-256", "content": item.sha256} for item in model.files]
    component["licenses"] = [_licence(model)]
    references = [{"type": "distribution", "url": model.source_uri}]
    if not runtime and model.training_data_uri is not None:
        references.append({"type": "model-card", "url": model.training_data_uri})
    component["externalReferences"] = references
    if not runtime:
        component["modelCard"] = {
            "properties": [
                _property("flux:digest", str(model.digest)),
                _property("flux:trainingDataDisclosure", str(model.disclosure)),
                _property("flux:trainedOnRecords", "false"),
                _property("flux:format", str(model.format)),
                _property("flux:signed", "true" if model.signature is not None else "false"),
            ]
        }
    return component


def _serial_number(digest: bytes) -> str:
    """``urn:uuid:`` and a version 8 UUID (RFC 9562) holding the first 122 bits of *digest*."""
    free = int.from_bytes(digest[:16], "big") >> (128 - _FREE_BITS)
    custom_a = free >> 74
    custom_b = (free >> 62) & 0xFFF
    custom_c = free & _MASK_62
    value = (custom_a << 80) | (0x8 << 76) | (custom_b << 64) | (0b10 << 62) | custom_c
    text = f"{value:032x}"
    return f"urn:uuid:{text[:8]}-{text[8:12]}-{text[12:16]}-{text[16:20]}-{text[20:]}"


def build_bom(lock: ModelLock, allowed: Sequence[str]) -> Dict[str, Any]:
    """The BOM of the models *allowed* (``local/<name>@<digest>``) and the lock's runtimes.

    A reference the lock lacks is refused with ``FLX-4111``. A model named twice is one
    component. Components are in code point order of ``bom-ref``.
    """
    chosen: Dict[str, LockedModel] = {}
    for reference in allowed:
        model = model_lock.resolve(lock, reference)
        chosen[model.name] = model
    components: List[Dict[str, Any]] = [_component(m, runtime=False) for m in chosen.values()]
    components.extend(_component(runtime, runtime=True) for runtime in lock.runtimes)
    components.sort(key=lambda item: item["bom-ref"])
    bom: Dict[str, Any] = {
        "bomFormat": "CycloneDX",
        "specVersion": SPEC_VERSION,
        "version": 1,
        "components": components,
    }
    try:
        digest = hashlib.sha256(jcs_bytes(bom)).digest()
    except (ValueError, UnicodeError) as error:
        raise FluxError(FLX_4112, f"the BOM cannot be written as JSON: {error}") from error
    bom["serialNumber"] = _serial_number(digest)
    return bom


def bom_bytes(bom: Mapping[str, Any]) -> bytes:
    """*bom* as RFC 8785 canonical JSON, with no trailing newline."""
    return jcs_bytes(dict(bom))


def write_bom(path: "os.PathLike[str] | str", bom: Mapping[str, Any], *, replace: bool) -> Path:
    """Write *bom* atomically to *path*; an existing file is refused unless *replace*."""
    target = Path(os.path.abspath(path))
    if os.path.lexists(target) and not replace:
        raise FluxError(FLX_4112, f"{target}: already exists; give --replace to replace it")
    try:
        data = bom_bytes(bom)
    except (ValueError, UnicodeError) as error:
        raise FluxError(
            FLX_4112, f"{target}: the BOM cannot be written as JSON: {error}"
        ) from error
    try:
        return safeio.write_bytes_atomic(target, data)
    except OSError as error:
        raise FluxError(
            FLX_4112, f"{target}: cannot be written: {error.strerror or error}"
        ) from error
