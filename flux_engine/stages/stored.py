# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Whether a run's plugin bytes are stored is decided by the bundle, never by ``plan.json``.

ADR 0032 section 6. The state directory can cross a trust boundary (ADR 0015), and ``plan.json``
sits in it: its ``planDigest`` is an unkeyed hash and the run id derives from it, so a person who can
write the directory can rewrite its ``generators`` member, digest it again and rename the run. What
the bundle declares is different: ``apply`` and ``ship`` check the bundle's bytes against the plan's
``inputDigest``, and the declaration is among them. So the stages ask this module what the bundle
declares, and the plan's record may only agree with it. A record that is missing, or differs, is
refused (``FLX-3123``) by a message that quotes no value, so a forged record can make a command refuse
and can never make one skip a check.

Nothing here imports a plugin.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from flux_engine.core.errors import FluxError
from flux_engine.core.kernels import Kernel
from flux_engine.evidence.report import StoredGenerator
from flux_engine.generators.errors import FLX_3123
from flux_engine.generators.registry import normalize_distribution
from flux_engine.seam.generators import GeneratorDeclaration, model_document
from flux_engine.seam.resolve import declared_generators, load_bundle, require_one_emit_per_expose
from flux_engine.stages import pipeline as _pipeline
from flux_engine.stages.errors import InputDigestMoved
from flux_engine.stages.plan import GENERATORS_PLAN_KEY

__all__ = [
    "REPRODUCIBILITY_KINDS",
    "SANDBOX_KINDS",
    "declared_for_run",
    "require_record",
    "stored_generators",
]

#: The reproducibility a declaration, and so a record, may state (ADR 0032 section 6).
REPRODUCIBILITY_KINDS = ("bytes", "environment", "none")

#: The mechanisms a plan may record a worker ran under: a sandbox's name, or ``none`` for a worker
#: with no sandbox around it. A plan made before the worker existed records none of them.
SANDBOX_KINDS = ("seatbelt", "bubblewrap", "landlock", "none")

#: The members of a recorded sandbox's ``limits``, each a whole number (``memoryBytes`` may be null).
_LIMITS = ("wallSeconds", "cpuSeconds", "memoryBytes")

_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def declared_for_run(
    directory: Path,
    plan_document: Mapping[str, Any],
    kernel: Kernel,
    simulation_id: Optional[str],
) -> Optional[Tuple[GeneratorDeclaration, ...]]:
    """The generator plugins the bundle at *directory* declares, read from the bundle itself.

    ``()`` when it declares none. ``None`` when the bundle cannot be read, so the stage that goes on
    reports it as it always did. A bundle that declares a plugin (or a plan that records one) whose
    ``inputDigest`` is not the plan's is the moved bundle ``FLX-2101`` names: its declaration is not
    the one the plan was made from, and nothing is decided from it. The plan's own bundle is refused
    when it gives an ``exposeId`` twice (``FLX-3105``), before a stage is committed or a run is kept:
    a plan made before that was refused holds one of the emits only.
    """
    from flux_engine.runtime import resolve_cast

    try:
        loaded = load_bundle(Path(directory))
        cast = resolve_cast(loaded.flux_documents, simulation_id=simulation_id)
        declared = declared_generators(cast.simulation, where=cast.simulation_id)
        current = _pipeline.input_digest_of(loaded, kernel=kernel).ref.value
    except FluxError:
        return None
    planned = plan_document.get("inputDigest")
    if current != planned and (declared or GENERATORS_PLAN_KEY in plan_document):
        raise InputDigestMoved(planned=str(planned), current=current)
    if current == planned:
        require_one_emit_per_expose(cast.simulation, where=cast.simulation_id)
    return declared


def _mismatch() -> FluxError:
    return FluxError(
        FLX_3123,
        "the generator plugins this run's plan.json records are not the ones its bundle "
        "declares (the plugin, its distribution and version, the grade, the privacy account or "
        "the model), or it records none for a bundle that declares them, or records "
        "some for one that does not; a plan.json that was changed is not trusted, and its "
        "plugin bytes are stored, never decided from it; plan the run again",
    )


def _model_of(declaration: GeneratorDeclaration) -> Optional[Dict[str, Any]]:
    """The model descriptor a plan records for *declaration*, ``None`` when it names none."""
    return None if declaration.model is None else model_document(declaration.model)


def _agrees(declaration: GeneratorDeclaration, entry: Mapping[str, Any]) -> bool:
    distribution = entry.get("distribution")
    if (
        entry.get("plugin") != declaration.plugin
        or not isinstance(distribution, str)
        or normalize_distribution(distribution) != normalize_distribution(declaration.distribution)
        or entry.get("version") != declaration.version
        or entry.get("grade") != declaration.grade.value
        or entry.get("modelDigest") != declaration.model_digest
        or entry.get("model") != _model_of(declaration)
    ):
        return False
    account = declaration.privacy.to_document() if declaration.privacy is not None else None
    return bool(entry.get("privacy") == account)


def require_record(
    declared: Sequence[GeneratorDeclaration], plan_document: Mapping[str, Any]
) -> None:
    """Refuse (``FLX-3123``) a ``plan.json`` whose ``generators`` member is not what the bundle declares.

    The same exposes, and for each the plugin, the distribution (as PEP 503 normalizes it), the
    version, the grade, the privacy account, the model digest and the model's descriptor. A plan that records nothing for a
    bundle that declares nothing agrees. The message quotes no value.
    """
    recorded = plan_document.get(GENERATORS_PLAN_KEY)
    if not declared:
        if recorded is None:
            return
        raise _mismatch()
    wanted = {item.expose_id: item for item in declared}
    if not isinstance(recorded, Mapping) or set(recorded) != set(wanted):
        raise _mismatch()
    for expose_id, declaration in wanted.items():
        entry = recorded[expose_id]
        if not isinstance(entry, Mapping) or not _agrees(declaration, entry):
            raise _mismatch()


def _whole(value: Any) -> bool:
    return type(value) is int and value >= 0


def _sandbox_well_formed(record: Any) -> bool:
    """``{"mechanism", "policyDigest", "limits"}``, with a known mechanism, a digest and whole limits."""
    if not isinstance(record, dict) or set(record) != {"mechanism", "policyDigest", "limits"}:
        return False
    limits = record["limits"]
    return (
        record["mechanism"] in SANDBOX_KINDS
        and isinstance(record["policyDigest"], str)
        and bool(_DIGEST.fullmatch(record["policyDigest"]))
        and isinstance(limits, dict)
        and set(limits) == set(_LIMITS)
        and _whole(limits["wallSeconds"])
        and _whole(limits["cpuSeconds"])
        and (limits["memoryBytes"] is None or _whole(limits["memoryBytes"]))
    )


def stored_generators(
    declared: Sequence[GeneratorDeclaration], plan_document: Mapping[str, Any]
) -> Tuple[StoredGenerator, ...]:
    """The exposes ``EVIDENCE.md`` says were stored, in expose order; empty when the bundle declares none.

    The record is the bundle's declaration (:func:`require_record` refuses a plan that disagrees)
    plus what only the plan holds: whether the install was editable, which makes the run ``none``,
    the environment digest the engine measured and how the worker ran (mechanism, policy digest and
    limits). Those must be well formed: a boolean, one of
    :data:`REPRODUCIBILITY_KINDS` that is the declared one (or ``none`` for an editable install), and
    ``sha256:`` with 64 lowercase hex digits. Anything else is ``FLX-3123``.
    """
    require_record(declared, plan_document)
    if not declared:
        return ()
    recorded = plan_document[GENERATORS_PLAN_KEY]
    found: List[StoredGenerator] = []
    for declaration in sorted(declared, key=lambda item: item.expose_id):
        entry = recorded[declaration.expose_id]
        editable = entry.get("editable")
        kind = entry.get("reproducibility")
        digest = entry.get("environmentDigest")
        sandbox = entry.get("sandbox")
        expected = "none" if editable is True else declaration.reproducibility
        if (
            not isinstance(editable, bool)
            or kind not in REPRODUCIBILITY_KINDS
            or kind != expected
            or not isinstance(digest, str)
            or not _DIGEST.fullmatch(digest)
            or (sandbox is not None and not _sandbox_well_formed(sandbox))
        ):
            raise FluxError(
                FLX_3123,
                "the reproducibility or the environment digest this run's plan.json records for "
                "a generator plugin is not well formed, or is not the one its bundle declares; "
                "a plan.json that was changed is not trusted; plan the run again",
            )
        found.append(
            StoredGenerator(
                expose_id=declaration.expose_id,
                plugin=declaration.plugin,
                distribution=declaration.distribution,
                version=declaration.version,
                editable=editable,
                reproducibility=expected,
                environment_digest=digest,
                sandbox=None if sandbox is None else sandbox["mechanism"],
                sandbox_policy=None if sandbox is None else sandbox["policyDigest"],
                sandbox_limits=None if sandbox is None else dict(sandbox["limits"]),
                model=_model_of(declaration),
            )
        )
    return tuple(found)
