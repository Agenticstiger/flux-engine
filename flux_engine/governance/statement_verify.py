# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Read a signed privacy statement and check it (PRIVACY-STATEMENT-SPEC.md section 5).

A statement travels signed: a DSSE envelope (the DSSE specification, v1.0.2), bare or inside a
Sigstore bundle of media type ``application/vnd.dev.sigstore.bundle.v0.3+json``. :func:`open_signed`
verifies the one signature over the envelope's pre-authentication encoding with a public key the
reader trusts (PEM: Ed25519, or ECDSA over P-256 or P-384, the key cosign generates), offline, and
returns the payload bytes exactly as signed; the envelope is never read again after it verified,
as DSSE asks. A bundle that carries a certificate in place of a key hint is a keyless signature,
which needs a trust root and a transparency log this reader does not hold, so it is refused as
unverifiable, by name. The signature check uses ``cryptography``, already the engine's for the
fidelity record; sigstore-python, whose path is keyless, is not depended on.

:func:`check_statement` then runs flux-stats's checker, the one implementation of section 5
(:func:`flux_stats.privacy_statement.check`), with the ledger's reader and composition
(:mod:`flux_engine.governance.ledger`), and compares the statement's ledger with the run's privacy
receipt. Every finding is kept: a ``*-unchecked`` finding is a check that could not be made, and
unverifiable is refused, never passed.
"""

from __future__ import annotations

import base64
import binascii
import json
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from flux_engine.core.errors import FluxError
from flux_engine.governance import ledger as L
from flux_engine.governance.ledger_errors import FLX_4011

__all__ = [
    "BUNDLE_MEDIA_TYPE",
    "IN_TOTO_PAYLOAD_TYPE",
    "MOST_KEY_BYTES",
    "MOST_SIGNED_BYTES",
    "check_statement",
    "open_signed",
    "pae",
]

#: The payload type of an in-toto Statement in a DSSE envelope.
IN_TOTO_PAYLOAD_TYPE = "application/vnd.in-toto+json"
#: The Sigstore bundle media type this reader reads.
BUNDLE_MEDIA_TYPE = "application/vnd.dev.sigstore.bundle.v0.3+json"
#: A statement is at most 1 MiB (section 1); the envelope around it adds its base64.
MOST_SIGNED_BYTES = 2 * 1024 * 1024
#: A PEM public key is a few hundred bytes.
MOST_KEY_BYTES = 64 * 1024


def pae(payload_type: bytes, payload: bytes) -> bytes:
    """DSSE's pre-authentication encoding: ``"DSSEv1" SP LEN(type) SP type SP LEN(body) SP body``."""
    return b" ".join(
        [
            b"DSSEv1",
            str(len(payload_type)).encode(),
            payload_type,
            str(len(payload)).encode(),
            payload,
        ]
    )


def _refuse(detail: str) -> FluxError:
    return FluxError(FLX_4011, detail)


def _b64(value: Any, where: str) -> bytes:
    """Standard or URL-safe base64, which DSSE's verifier must both accept."""
    if not isinstance(value, str) or not value:
        raise _refuse(f"{where} is a base64 string")
    text = value.strip()
    padded = text + "=" * (-len(text) % 4)
    try:
        if "-" in text or "_" in text:
            return base64.urlsafe_b64decode(padded.encode("ascii"))
        return base64.b64decode(padded.encode("ascii"), validate=True)
    except (binascii.Error, ValueError, UnicodeEncodeError):
        raise _refuse(f"{where} is not base64") from None


def _envelope(document: Any) -> Mapping[str, Any]:
    """The DSSE envelope a document is or carries; a keyless bundle is refused."""
    if not isinstance(document, Mapping):
        raise _refuse("the signed statement is a JSON object")
    if "mediaType" not in document:
        return document
    if document.get("mediaType") != BUNDLE_MEDIA_TYPE:
        raise _refuse(f"the bundle's mediaType is not {BUNDLE_MEDIA_TYPE}")
    material = document.get("verificationMaterial")
    if not isinstance(material, Mapping) or "publicKey" not in material:
        raise _refuse(
            "the bundle carries a certificate, a keyless signature, which needs a trust root and a "
            "transparency log this reader does not hold: sign with a key and verify with its "
            "public key"
        )
    envelope = document.get("dsseEnvelope")
    if not isinstance(envelope, Mapping):
        raise _refuse("the bundle carries no dsseEnvelope")
    signatures = envelope.get("signatures")
    if not isinstance(signatures, list) or len(signatures) != 1:
        raise _refuse("a bundle's envelope holds exactly one signature")
    return envelope


def _public_key(pem: bytes) -> Any:
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives.asymmetric import ec, ed25519
    from cryptography.hazmat.primitives.serialization import load_pem_public_key

    if len(pem) > MOST_KEY_BYTES:
        raise _refuse("the trusted key is larger than a PEM public key")
    try:
        key = load_pem_public_key(pem)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise _refuse("the trusted key is not a PEM public key this reader reads") from None
    if isinstance(key, ed25519.Ed25519PublicKey):
        return key
    if isinstance(key, ec.EllipticCurvePublicKey) and key.curve.name in ("secp256r1", "secp384r1"):
        return key
    raise _refuse("the trusted key is Ed25519 or ECDSA over P-256 or P-384")


def _verifies(key: Any, signature: bytes, message: bytes) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, ed25519
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

    try:
        if isinstance(key, ed25519.Ed25519PublicKey):
            key.verify(signature, message)
            return True
        digest = hashes.SHA256() if key.curve.name == "secp256r1" else hashes.SHA384()
        size = (key.curve.key_size + 7) // 8
        forms = [signature]
        if len(signature) == 2 * size:  # raw r || s, as DSSE's test vector writes it
            r = int.from_bytes(signature[:size], "big")
            s = int.from_bytes(signature[size:], "big")
            forms.append(encode_dss_signature(r, s))
        for form in forms:
            try:
                key.verify(form, message, ec.ECDSA(digest))
                return True
            except InvalidSignature:
                continue
        return False
    except (InvalidSignature, ValueError):
        return False


def open_signed(signed: bytes, trusted_key_pem: bytes) -> bytes:
    """The statement's bytes, once its signature verifies with *trusted_key_pem* (rule 1).

    Refuses (``FLX-4011``) a document that is no DSSE envelope or v0.3 Sigstore bundle, a keyless
    bundle, a payload type other than an in-toto Statement's, or a signature the key does not
    verify. The ``keyid`` hint is never used to decide anything.
    """
    if len(signed) > MOST_SIGNED_BYTES:
        raise _refuse("the signed statement is larger than an envelope of a 1 MiB statement")
    try:
        document = json.loads(signed.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _refuse("the signed statement is not JSON in UTF-8") from None
    envelope = _envelope(document)
    payload_type = envelope.get("payloadType")
    if payload_type != IN_TOTO_PAYLOAD_TYPE:
        raise _refuse(f"the envelope's payloadType is not {IN_TOTO_PAYLOAD_TYPE}")
    payload = _b64(envelope.get("payload"), "the envelope's payload")
    signatures = envelope.get("signatures")
    if not isinstance(signatures, list) or not signatures:
        raise _refuse("the envelope holds no signature")
    key = _public_key(trusted_key_pem)
    message = pae(payload_type.encode("utf-8"), payload)
    for index, item in enumerate(signatures):
        if not isinstance(item, Mapping):
            raise _refuse(f"the envelope's signatures[{index}] is an object")
        if _verifies(
            key, _b64(item.get("sig"), f"the envelope's signatures[{index}].sig"), message
        ):
            return payload
    raise _refuse("no signature of the envelope verifies with the trusted key")


def _hooks() -> Any:
    from flux_stats.privacy_statement import LedgerHooks

    def unit_of(value: Mapping[str, Any]) -> L.Unit:
        return L.Unit(str(value["expose"]), tuple(str(name) for name in value["relationships"]))

    def compose(
        entries: Sequence[Mapping[str, Any]], delta: str, unit: Mapping[str, Any]
    ) -> Tuple[Any, Any]:
        read = [
            L.Entry(
                str(entry["release"]),
                L.parse_event(entry["event"]),
                str(entry["covers"]),
                unit_of(entry["unit"]),
                leaves_out=tuple(entry.get("leavesOut", ())),
                group_size=entry.get("groupSize"),
            )
            for entry in entries
        ]
        total = L.compose(read, delta, unit_of(unit))
        return total.epsilon, total.delta_c

    return LedgerHooks(L.parse_event, compose)


def _receipt_ledger(receipt: Mapping[str, Any], release: str) -> Optional[Mapping[str, Any]]:
    for item in receipt.get("ledgers", ()):
        ledger = item.get("ledger") if isinstance(item, Mapping) else None
        if isinstance(ledger, Mapping) and any(
            isinstance(entry, Mapping) and entry.get("release") == release
            for entry in ledger.get("entries", ())
        ):
            return ledger
    return None


def check_statement(
    statement: bytes,
    *,
    profile: Optional[bytes],
    release_record: Optional[bytes] = None,
    bundle_digest: Optional[str] = None,
    plan_digest: Optional[str] = None,
    pinned_profile_digest: Optional[str] = None,
    receipt: Optional[Mapping[str, Any]] = None,
) -> Tuple[str, ...]:
    """The names of every rule *statement* breaks; empty when it passes.

    flux-stats's checker gives the findings of section 5; to them is added ``receipt-ledger`` when a
    statement's ledger is not, after canonicalisation, the ledger the run's privacy receipt holds
    for the same release, or when the run holds no receipt to compare it with. Each name appears
    once, in the order found.
    """
    from flux_stats.privacy_statement import check

    findings = check(
        statement,
        profile=profile,
        release_record=release_record,
        bundle_digest=bundle_digest,
        plan_digest=plan_digest,
        pinned_profile_digest=pinned_profile_digest,
        ledger=_hooks(),
    )
    names: List[str] = [finding.name for finding in findings]
    if bundle_digest is not None and not findings:
        document: Dict[str, Any] = json.loads(statement.decode("utf-8"))
        predicate = document["predicate"]
        if "ledger" in predicate:
            from flux_engine.core.canonical import canonical_bytes

            held = _receipt_ledger(receipt or {}, predicate["release"]["digest"])
            if held is None or canonical_bytes(held) != canonical_bytes(predicate["ledger"]):
                names.append("receipt-ledger")
    return tuple(dict.fromkeys(names))
