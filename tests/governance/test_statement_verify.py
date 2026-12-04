# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim verify --statement``: a signed privacy statement, checked offline against its run.

The signature is a DSSE envelope's, bare or in a Sigstore bundle, verified with the key the reader
trusts; the statement is then held to every rule of PRIVACY-STATEMENT-SPEC.md section 5 by
flux-stats's checker and its ledger to the run's privacy receipt. Unverifiable is refused.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from flux_engine.core.errors import FluxError
from flux_engine.governance.statement_verify import (
    BUNDLE_MEDIA_TYPE,
    IN_TOTO_PAYLOAD_TYPE,
    open_signed,
    pae,
)

STATEMENT = b'{"_type": "https://in-toto.io/Statement/v1"}'


def _pem(key: Any) -> bytes:
    return key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )


def _envelope(key: Any, payload: bytes = STATEMENT, *, raw: bool = False) -> Dict[str, Any]:
    message = pae(IN_TOTO_PAYLOAD_TYPE.encode(), payload)
    if isinstance(key, ed25519.Ed25519PrivateKey):
        signature = key.sign(message)
    else:
        signature = key.sign(message, ec.ECDSA(hashes.SHA256()))
        if raw:
            r, s = decode_dss_signature(signature)
            signature = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return {
        "payload": base64.b64encode(payload).decode(),
        "payloadType": IN_TOTO_PAYLOAD_TYPE,
        "signatures": [{"keyid": "", "sig": base64.b64encode(signature).decode()}],
    }


def _bundle(envelope: Dict[str, Any], material: Any = None) -> Dict[str, Any]:
    return {
        "mediaType": BUNDLE_MEDIA_TYPE,
        "verificationMaterial": material or {"publicKey": {"hint": "a garden key"}},
        "dsseEnvelope": envelope,
    }


def _bytes(document: Dict[str, Any]) -> bytes:
    return json.dumps(document).encode()


def test_the_pre_authentication_encoding_is_dsse_v1s() -> None:
    assert (
        pae(b"http://example.com/HelloWorld", b"hello world")
        == b"DSSEv1 29 http://example.com/HelloWorld 11 hello world"
    )


@pytest.mark.parametrize("form", ["ed25519", "p256 der", "p256 raw"])
def test_a_signed_statement_opens_with_its_key(form: str) -> None:
    key: Any = (
        ed25519.Ed25519PrivateKey.generate()
        if form == "ed25519"
        else ec.generate_private_key(ec.SECP256R1())
    )
    envelope = _envelope(key, raw=form == "p256 raw")
    assert open_signed(_bytes(envelope), _pem(key)) == STATEMENT
    assert open_signed(_bytes(_bundle(envelope)), _pem(key)) == STATEMENT


def test_a_url_safe_payload_is_read() -> None:
    key = ed25519.Ed25519PrivateKey.generate()
    envelope = _envelope(key, b"\xfb\xff statement")
    envelope["payload"] = base64.urlsafe_b64encode(b"\xfb\xff statement").decode().rstrip("=")
    assert open_signed(_bytes(envelope), _pem(key)) == b"\xfb\xff statement"


def _refused(signed: bytes, key_pem: bytes) -> str:
    with pytest.raises(FluxError) as caught:
        open_signed(signed, key_pem)
    assert caught.value.code.code == "FLX-4011"
    return caught.value.detail


def test_another_key_or_another_payload_does_not_verify() -> None:
    key = ed25519.Ed25519PrivateKey.generate()
    other = ed25519.Ed25519PrivateKey.generate()
    envelope = _envelope(key)
    assert "no signature" in _refused(_bytes(envelope), _pem(other))
    envelope["payload"] = base64.b64encode(b'{"_type": "x"}').decode()
    assert "no signature" in _refused(_bytes(envelope), _pem(key))


def test_a_keyless_bundle_is_refused_as_unverifiable_here() -> None:
    key = ed25519.Ed25519PrivateKey.generate()
    keyless = _bundle(_envelope(key), {"certificate": {"rawBytes": "AA=="}})
    assert "keyless" in _refused(_bytes(keyless), _pem(key))


def test_a_bundle_with_two_signatures_is_refused() -> None:
    key = ed25519.Ed25519PrivateKey.generate()
    envelope = _envelope(key)
    envelope["signatures"] = envelope["signatures"] * 2
    assert "exactly one signature" in _refused(_bytes(_bundle(envelope)), _pem(key))


def test_a_payload_that_is_no_in_toto_statement_is_refused() -> None:
    key = ed25519.Ed25519PrivateKey.generate()
    envelope = _envelope(key)
    envelope["payloadType"] = "text/plain"
    assert "payloadType" in _refused(_bytes(envelope), _pem(key))


# -- against a run --------------------------------------------------------------------------------

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "private-telco"


def _run(tmp_path: Path) -> Tuple[Path, Path, Dict[str, Any], Dict[str, Any], Path]:
    """A 1-6-0 private profile, its bundle, a planned and applied run."""
    from flux_engine.cli._init import run_init
    from flux_engine.stages.apply import apply
    from flux_engine.stages.plan import plan
    from flux_stats.profile import SCHEMA_URL_1_6_0

    profile: Dict[str, Any] = json.loads((FIXTURE / "telco.profile.json").read_text("utf-8"))
    profile["_schemaURL"] = SCHEMA_URL_1_6_0
    profile["privacy"].update(records="telco/2026", covers="full")
    path = tmp_path / "telco.profile.json"
    path.write_text(json.dumps(profile), encoding="utf-8")
    bundle = tmp_path / "bundle"
    made = run_init(str(bundle), contract=str(FIXTURE / "telco.fluid.yaml"), profile=str(path))
    assert made.exit_code == 0, made.stderr
    state = tmp_path / "state"
    planned = plan(bundle, state_dir=state, profile=path)
    assert planned.exit_code == 0, planned.stderr
    run_id = planned.artifacts["run_id"]
    assert apply(bundle, run_id=run_id, state_dir=state).exit_code == 0
    run_dir = Path(planned.artifacts["run_dir"])
    document = json.loads((run_dir / "plan.json").read_text("utf-8"))
    receipt = json.loads((run_dir / "privacy-receipt.json").read_text("utf-8"))
    return bundle, path, document, receipt, state


def _bundle_statement(profile: Path, document: Dict[str, Any], receipt: Dict[str, Any]) -> bytes:
    from flux_stats import privacy_statement as ps

    made = ps.build_release_statement(
        profile=profile.read_bytes(),
        release_record=b'{"a garden record": 1}',
        producer=("fluxsim", "0"),
        issued_at="2026-12-03T00:00:00Z",
        formal_dp=True,
    )
    statement = json.loads(ps.statement_bytes(made))
    statement["subject"] = [
        {"name": "bundle", "digest": {"sha256": document["inputDigest"].split(":")[1]}},
        {"name": "plan", "digest": {"sha256": document["planDigest"].split(":")[1]}},
    ]
    predicate = statement["predicate"]
    predicate["statementOf"] = "bundle"
    predicate["ledger"] = receipt["ledgers"][0]["ledger"]
    total = predicate["ledger"]["total"]
    predicate["conversion"] = {
        "method": "flux-ledger/1",
        "epsilon": total["epsilon"],
        "delta": total["delta"],
    }
    return ps.statement_bytes(statement)


def _verify(tmp_path: Path, statement: bytes, **change: Any) -> Any:
    from flux_engine.stages.verify import verify

    bundle, profile, document, _, state = change.pop("run")
    key = ed25519.Ed25519PrivateKey.generate()
    signed = tmp_path / "statement.sigstore.json"
    signed.write_bytes(_bytes(_bundle(_envelope(key, statement))))
    pem = tmp_path / "statement.pub"
    pem.write_bytes(_pem(change.pop("trusted", key)))
    return verify(
        bundle,
        run_id=_run_id(state),
        state_dir=state,
        profile=change.pop("profile", profile),
        statement=signed,
        statement_key=pem,
    )


def _run_id(state: Path) -> str:
    (run,) = [path.name for path in (state / "runs").iterdir() if path.is_dir()]
    return run


@pytest.mark.integration
def test_a_bundle_statement_of_the_run_verifies(tmp_path: Path) -> None:
    run = _run(tmp_path)
    _, profile, document, receipt, _ = run
    verified = _verify(tmp_path, _bundle_statement(profile, document, receipt), run=run)
    assert verified.exit_code == 0, verified.stderr
    assert verified.artifacts["statement"]["verified"] is True
    assert isinstance(verified.artifacts["statement"]["notes"], list)


@pytest.mark.integration
def test_a_statement_whose_ledger_is_not_the_receipts_is_refused(tmp_path: Path) -> None:
    run = _run(tmp_path)
    _, profile, document, receipt, _ = run
    statement = json.loads(_bundle_statement(profile, document, receipt))
    # A larger total passes section 5 (a statement may overstate); the run's receipt says otherwise.
    statement["predicate"]["ledger"]["total"]["epsilon"] = "9.999999"
    statement["predicate"]["conversion"]["epsilon"] = "9.999999"
    from flux_stats import privacy_statement as ps

    refused = _verify(tmp_path, ps.statement_bytes(statement), run=run)
    assert refused.error_code == "FLX-4011", refused.stderr
    assert "receipt-ledger" in refused.stderr


@pytest.mark.integration
def test_a_statement_checked_without_its_profile_is_refused_by_name(tmp_path: Path) -> None:
    run = _run(tmp_path)
    _, profile, document, receipt, _ = run
    refused = _verify(
        tmp_path, _bundle_statement(profile, document, receipt), run=run, profile=None
    )
    assert refused.error_code == "FLX-4011", refused.stderr
    assert "profile-unchecked" in refused.stderr


@pytest.mark.integration
def test_a_statement_signed_by_another_key_is_refused(tmp_path: Path) -> None:
    run = _run(tmp_path)
    _, profile, document, receipt, _ = run
    refused = _verify(
        tmp_path,
        _bundle_statement(profile, document, receipt),
        run=run,
        trusted=ed25519.Ed25519PrivateKey.generate(),
    )
    assert refused.error_code == "FLX-4011", refused.stderr
    assert "no signature" in refused.stderr
