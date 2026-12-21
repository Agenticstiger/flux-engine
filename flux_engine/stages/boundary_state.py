# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The owner's side of the fidelity check: write what may leave for one fixed record set.

SEAM-FIDELITY-SPEC section 4 lists what leaves the boundary. This stage forms that list for one
exposed table from a bundle's declarations and a ``file://`` slice of the owner's records, and
writes it as one document that names its format (ADR 0048,
:mod:`flux_engine.concordance.boundary.state_document`).

It reads the bundle, never a run: the contract, the emit and the fidelity block are resolved the
way ``apply`` resolves them and recorded for a run, so the state formed here is the one ``verify``
and ``ship`` form over the same slice and state directory. It writes the document and the
boundary's own entry under the state directory (the blinding value, the ordinal and the commitment
time of a record set it has not seen), and nothing else. It asks the store no question, so the
check counter is not touched.

A failure is raised as the :class:`~flux_engine.core.errors.FluxError` it is, and the command
renders it.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional, Union

from flux_engine.api.stages import StageResult
from flux_engine.concordance.boundary.state_document import (
    DEFAULT_MAX_SLICE_BYTES,
    STATE_DOCUMENT_SCHEMA_URL,
    form_state,
    owner_key_id,
    write_state_document,
)
from flux_engine.concordance.compiler import EXTENSION_TRANSPORT_KEY
from flux_engine.core.canonical import canonicalise
from flux_engine.core.errors import FluxError
from flux_engine.runtime import resolve_cast
from flux_engine.seam.resolve import FLX_3105, load_bundle, resolve_all_emits

__all__ = ["STAGE", "boundary_state"]

#: What the result names itself.
STAGE = "boundary-commit"


def boundary_state(
    bundle: Union[str, Path],
    *,
    expose_id: str,
    slice_uri: str,
    out: Union[str, Path],
    state_dir: Union[str, Path, None] = None,
    simulation_id: Optional[str] = None,
    committed_at: Optional[str] = None,
    max_slice_bytes: int = DEFAULT_MAX_SLICE_BYTES,
    signing_key: Optional[bytes] = None,
) -> StageResult:
    """Write the state document of the slice at *slice_uri*, as the emit *expose_id* declares it.

    *out* is a name nobody holds. *state_dir* is where the boundary keeps its entry (default
    ``./.flux``, the directory ``ship`` and ``verify`` use). *committed_at* is the owner's
    statement of when the record set was fixed; a state the boundary already holds keeps the
    time it was given. *max_slice_bytes* bounds how much of the slice is read. *signing_key* is the
    owner's 32-byte ed25519 seed; given one, the document carries the owner's signature, which a
    consumer checks against the public half it was handed (``--trust-owner-key``).
    """
    loaded = load_bundle(Path(bundle))
    cast = resolve_cast(loaded.flux_documents, simulation_id=simulation_id)
    resolved = [
        entry
        for entry in resolve_all_emits(loaded, simulation_id=cast.simulation_id)
        if entry.expose_id == expose_id
    ]
    if not resolved:
        raise FluxError(
            FLX_3105,
            f"Simulation {cast.simulation_id!r} declares no emit for the exposeId {expose_id!r}",
        )
    emit = resolved[0]
    # What `apply` records for a run as the fidelity input, so one declaration gives one H and G.
    emit_entry = dict(canonicalise(emit.emit))
    emit_entry[EXTENSION_TRANSPORT_KEY] = canonicalise(dict(emit.extension or {}))
    state = form_state(
        contract_document=canonicalise(emit.contract_document),
        emit_entry=emit_entry,
        expose_id=expose_id,
        slice_uri=slice_uri,
        state_dir=Path(state_dir) if state_dir is not None else Path(".flux"),
        stamped_at=datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z"),
        committed_at=committed_at,
        max_slice_bytes=max_slice_bytes,
    )
    signer = None
    owner_key: Optional[Dict[str, str]] = None
    if signing_key is not None:
        from flux_engine.concordance.record import Ed25519Signer

        public_key = Ed25519Signer(private_key=signing_key, key_id="owner").public_key
        signer = Ed25519Signer(private_key=signing_key, key_id=owner_key_id(public_key))
        owner_key = {"keyId": signer.key_id, "publicKey": public_key.hex()}
    path = write_state_document(out, state, signer=signer)
    return StageResult(
        stage=STAGE,
        exit_code=0,
        _artifacts={
            "path": str(path),
            "format": STATE_DOCUMENT_SCHEMA_URL,
            "exposeId": state.expose_id,
            "stateOrdinal": state.ordinal,
            "recordCount": state.record_count,
            "committedAt": state.committed_at,
            "g": state.g,
            "c2": state.c2,
            "signed": signer is not None,
            "ownerKey": owner_key,
        },
        stdout=(
            f"wrote {path}\n"
            f"state {state.ordinal} of {state.expose_id}: {state.record_count} records, "
            f"committed {state.committed_at}\n"
            f"C2 {state.c2}"
            + (
                ""
                if owner_key is None
                else f"\nsigned by {owner_key['keyId']}, public key {owner_key['publicKey']}"
            )
        ),
    )
