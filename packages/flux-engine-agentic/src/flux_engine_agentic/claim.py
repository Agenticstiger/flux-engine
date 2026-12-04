# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The owner's training claim: a signed statement that the locked models were not trained on the records.

``MODEL-LOCK-SPEC.md`` section 7 is the format. The claim is an in-toto Statement v1 whose
subjects are models of a lock and whose predicate holds the owner's declaration that none of
them was trained or tuned on the records a profile was made from, in a DSSE envelope signed
with ed25519 over the pre-authentication encoding of the payload.

It is the owner's declaration. A signature shows who made it, and the engine cannot check that
it is true: that can be done only against the training data list a model's publisher has
published (the lock's ``trainingData`` disclosure). :func:`read_claim` checks everything that
can be checked offline against the ed25519 public keys the person gives, and refuses with
``FLX-4114`` otherwise. A key the claim names about itself is never a trusted key.

Nothing here reads a clock or fetches anything. A claim is read with a byte cap and through no
link; its payload is parsed as a lock is, so a repeated key, ``NaN`` and a number with a
fraction are refused.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from flux_engine import safeio
from flux_engine.api.agentic import FLX_4114, ed25519_verifies, schema_error_messages
from flux_engine.concordance.record import Ed25519Signer
from flux_engine.core.canonical import canonical_bytes
from flux_engine.core.errors import FluxError
from flux_engine.seam.coverage import printable
from flux_engine_agentic.lock import (
    LockedModel,
    ModelLock,
    fraction_problems,
    has_surrogate,
    parse_strict,
    structure_problem,
)

__all__ = [
    "MAX_CLAIM_BYTES",
    "PAYLOAD_TYPE",
    "PREDICATE_TYPE",
    "STATEMENT_TYPE",
    "VerifiedClaim",
    "build_statement",
    "pae",
    "read_claim",
    "sign_statement",
    "write_claim",
]

PAYLOAD_TYPE = "application/vnd.in-toto+json"
STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
PREDICATE_TYPE = "https://agenticstiger.github.io/flux/engine/spec/model-training-claim/1-0-0"

#: A claim larger than this is refused unread.
MAX_CLAIM_BYTES = 1024 * 1024

_SCHEMA_NAME = "model-training-claim-1-0.schema.json"
_ENVELOPE_KEYS = {"payloadType", "payload", "signatures"}
_ED25519_SIGNATURE_BYTES = 64


@dataclass(frozen=True)
class VerifiedClaim:
    """A claim whose signature verified under a trusted key and whose statement the lock bears out."""

    path: Path
    owner: str
    records: str
    stated_at: str
    key_id: str  #: the id the signer wrote beside its signature; not covered by it
    verifier_fingerprint: str  #: ``sha256:`` of the raw bytes of the trusted key that verified
    models: Tuple[
        Tuple[str, str], ...
    ]  #: each covered model's name and digest, in the claim's order


def _refuse(message: str) -> FluxError:
    return FluxError(FLX_4114, message)


def _schema() -> Mapping[str, Any]:
    text = resources.files("flux_engine_agentic").joinpath(_SCHEMA_NAME).read_text("utf-8")
    loaded = json.loads(text)
    assert isinstance(loaded, dict)
    return loaded


def pae(payload_type: str, payload: bytes) -> bytes:
    """The DSSE pre-authentication encoding of *payload_type* and *payload*.

    ``DSSEv1``, the length of the type in bytes, the type, the length of the payload, and the
    payload, joined by single spaces, the lengths in ASCII decimal.
    """
    kind = payload_type.encode("utf-8")
    return b"DSSEv1 %d %s %d %s" % (len(kind), kind, len(payload), payload)


def _statement_problems(statement: Any) -> List[str]:
    """What is wrong with *statement* beyond its shape, and its shape: every problem found."""
    broken = structure_problem(statement)
    if broken is not None:
        return [f"the statement {broken}"]
    problems = fraction_problems(statement)
    if isinstance(statement, dict):
        if statement.get("_type") != STATEMENT_TYPE:
            problems.append(f"_type is not {STATEMENT_TYPE}")
        if statement.get("predicateType") != PREDICATE_TYPE:
            problems.append(f"predicateType is not {PREDICATE_TYPE}")
        predicate = statement.get("predicate")
        if isinstance(predicate, dict) and predicate.get("trainedOnRecords") is not False:
            problems.append(
                "trainedOnRecords is not false; a claim that the models were trained or tuned on "
                "the records is refused, and the only value is false"
            )
    if problems:
        return problems
    problems = schema_error_messages(statement, _schema())
    if problems:
        return problems
    names = [subject["name"] for subject in statement["subject"]]
    if names != sorted(set(names)):
        problems.append("subjects are not in code point order of name, or repeat a name")
    try:
        stamped = datetime.strptime(statement["predicate"]["statedAt"], "%Y-%m-%dT%H:%M:%SZ")
        if stamped.year < 1:
            raise ValueError
    except ValueError:
        problems.append("statedAt is not a date and time in UTC, to the second")
    return problems


def build_statement(
    models: Sequence[LockedModel], *, owner: str, records: str, stated_at: str
) -> Dict[str, Any]:
    """The statement for *models* (models of a lock, each with its digest).

    Raises ``FLX-4114`` when no model is given, a name is repeated, or the statement would not
    be valid (an empty or over-long owner or records text, a time that is not RFC 3339 UTC to the
    second).
    """
    if not models:
        raise _refuse("name at least one model the claim covers")
    subjects = [
        {
            "name": f"local/{model.name}",
            "digest": {"sha256": (model.digest or "")[len("sha256:") :]},
        }
        for model in sorted(models, key=lambda model: model.name)
    ]
    statement: Dict[str, Any] = {
        "_type": STATEMENT_TYPE,
        "subject": subjects,
        "predicateType": PREDICATE_TYPE,
        "predicate": {
            "trainedOnRecords": False,
            "owner": owner,
            "records": records,
            "statedAt": stated_at,
        },
    }
    problems = _statement_problems(statement)
    if problems:
        raise _refuse("the claim would not be valid: " + "; ".join(problems))
    return statement


def sign_statement(statement: Mapping[str, Any], signer: Ed25519Signer) -> Dict[str, Any]:
    """The DSSE envelope of *statement*, signed by *signer* over the pre-authentication encoding."""
    if not signer.key_id.strip():
        raise _refuse("a signature names the key it was taken with: give a key id")
    if has_surrogate(signer.key_id):
        raise _refuse("the key id holds a lone surrogate, which cannot be written as text")
    try:
        body = canonical_bytes(dict(statement))
    except (ValueError, UnicodeError, FluxError) as error:
        raise _refuse(f"the statement cannot be written as canonical JSON: {error}") from error
    return {
        "payloadType": PAYLOAD_TYPE,
        "payload": base64.b64encode(body).decode("ascii"),
        "signatures": [{"keyid": signer.key_id, "sig": signer.sign(pae(PAYLOAD_TYPE, body))}],
    }


def write_claim(path: "str | Path", envelope: Mapping[str, Any]) -> Path:
    """Write *envelope* to *path* atomically, as JSON with a final newline.

    Raises ``FLX-4114`` naming the path when it cannot be written.
    """
    try:
        return safeio.write_text_atomic(path, json.dumps(envelope, indent=2) + "\n")
    except (OSError, ValueError) as error:
        raise _refuse(
            f"{path}: cannot be written: {getattr(error, 'strerror', None) or error}"
        ) from error


def _envelope_of(path: Path) -> Dict[str, Any]:
    try:
        data = safeio.read_bytes_nofollow(path, MAX_CLAIM_BYTES + 1)
    except safeio.UnsafeFileError as error:
        raise _refuse(f"{path}: cannot be read: {error}") from error
    except OSError as error:
        raise _refuse(f"{path}: cannot be read: {error.strerror or error}") from error
    if len(data) > MAX_CLAIM_BYTES:
        raise _refuse(f"{path}: is larger than {MAX_CLAIM_BYTES} bytes")
    try:
        envelope = parse_strict(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as error:
        raise _refuse(f"{path}: is not valid JSON: {error}") from error
    broken = structure_problem(envelope)
    if broken is not None:
        raise _refuse(f"{path}: the envelope {broken}")
    problems = fraction_problems(envelope)
    if problems:
        raise _refuse(f"{path}: " + "; ".join(problems))
    if not isinstance(envelope, dict) or set(envelope) != _ENVELOPE_KEYS:
        raise _refuse(f"{path}: is not an envelope of payloadType, payload and signatures")
    signatures = envelope["signatures"]
    valid = (
        isinstance(envelope["payloadType"], str)
        and isinstance(envelope["payload"], str)
        and isinstance(signatures, list)
        and bool(signatures)
        and all(
            isinstance(item, dict)
            and set(item) == {"keyid", "sig"}
            and isinstance(item["keyid"], str)
            and isinstance(item["sig"], str)
            for item in signatures
        )
    )
    if not valid:
        raise _refuse(
            f"{path}: payloadType and payload are text and signatures is a list of keyid and sig"
        )
    return envelope


def _decoded(text: str) -> Optional[bytes]:
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        return None


def read_claim(path: "str | Path", lock: ModelLock, trusted_keys: Sequence[bytes]) -> VerifiedClaim:
    """Read and verify the claim at *path* against the lock and the trusted ed25519 keys.

    Raises ``FLX-4114`` naming what failed: the envelope, its ``payloadType``, a signature no
    trusted key verifies, a statement that is not valid, a ``trainedOnRecords`` that is not
    ``false``, or a subject the lock does not hold with that digest.
    """
    where = Path(path)
    if not trusted_keys:
        raise _refuse("no trusted key was given to check the claim's signature against")
    envelope = _envelope_of(where)
    if envelope["payloadType"] != PAYLOAD_TYPE:
        raise _refuse(f"{where}: the payloadType is not {PAYLOAD_TYPE}")
    body = _decoded(envelope["payload"])
    if body is None:
        raise _refuse(f"{where}: the payload is not base64")
    message = pae(PAYLOAD_TYPE, body)
    verified: Optional[Tuple[str, str]] = None
    for item in envelope["signatures"]:
        raw = _decoded(item["sig"])
        if raw is None or len(raw) != _ED25519_SIGNATURE_BYTES:
            continue
        for key in trusted_keys:
            if ed25519_verifies([key], raw, message):
                verified = (item["keyid"], "sha256:" + hashlib.sha256(bytes(key)).hexdigest())
                break
        if verified is not None:
            break
    if verified is None:
        raise _refuse(f"{where}: no signature verifies against a trusted key")
    try:
        statement = parse_strict(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as error:
        raise _refuse(f"{where}: the payload is not valid JSON: {error}") from error
    problems = _statement_problems(statement)
    if problems:
        raise _refuse(f"{where}: the statement is refused: " + "; ".join(problems))
    covered: List[Tuple[str, str]] = []
    for subject in statement["subject"]:
        name = subject["name"][len("local/") :]
        digest = "sha256:" + subject["digest"]["sha256"]
        if not any(model.name == name and model.digest == digest for model in lock.models):
            raise _refuse(
                f"{where}: the subject {printable(subject['name'])}@{digest} is not a model of "
                f"the lock {lock.path} with that digest"
            )
        covered.append((name, digest))
    predicate = statement["predicate"]
    return VerifiedClaim(
        path=where,
        owner=predicate["owner"],
        records=predicate["records"],
        stated_at=predicate["statedAt"],
        key_id=verified[0],
        verifier_fingerprint=verified[1],
        models=tuple(covered),
    )
