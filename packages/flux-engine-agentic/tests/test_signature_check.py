# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim models check --verify-signatures``: a model-signing bundle checked offline.

The tests that sign a model need the optional ``model-signing`` library. They skip where it is
not installed, and fail rather than skip under ``FLUX_MODEL_SIGNING_REQUIRED=1``, which
``make test-agentic`` and the CI job set: a run meant to cover the signature check cannot pass
by skipping it.
"""

from __future__ import annotations

import datetime
import os
import socket
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Tuple

import lockkit
import pytest

from flux_engine.cli import build_parser
from flux_engine.core.errors import FluxError
from flux_engine_agentic import lock as model_lock
from flux_engine_agentic import signing
from flux_engine_agentic.cli import run_models

pytestmark = pytest.mark.unit

REQUIRED = os.environ.get("FLUX_MODEL_SIGNING_REQUIRED") == "1"

try:
    import model_signing  # noqa: F401
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    from model_signing import hashing
    from model_signing import signing as model_signing_signing

    AVAILABLE = True
except ImportError:
    AVAILABLE = False

needs_library = pytest.mark.skipif(
    not AVAILABLE and not REQUIRED, reason="the optional model-signing library is not installed"
)


def test_the_library_is_installed_where_the_signature_tests_are_required() -> None:
    assert AVAILABLE or not REQUIRED, "FLUX_MODEL_SIGNING_REQUIRED=1 and model-signing is missing"


# ------------------------------------------------------------------------------ fixtures


def _pem_private(key: Any) -> bytes:
    return bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )


def _pem_public(key: Any) -> bytes:
    return bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )


class Kit:
    """A lock below a directory with one signed model, and the keys that signed it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.keys = root.parent / (root.name + "-keys")
        self.keys.mkdir()
        self.private = ec.generate_private_key(ec.SECP256R1())
        (self.keys / "signer.pem").write_bytes(_pem_private(self.private))
        self.public_path = self.keys / "signer.pub.pem"
        self.public_path.write_bytes(_pem_public(self.private))

    def model_path(self, files: Mapping[str, bytes]) -> Path:
        paths = sorted(files)
        if len(paths) == 1:
            return self.root / paths[0]
        return self.root / os.path.commonpath([os.path.dirname(path) for path in paths])

    def signed_model(
        self, name: str, files: Mapping[str, bytes], *, method: str = "key", sign: bool = True
    ) -> Dict[str, Any]:
        entry = lockkit.entry(self.root, name, files, signed=True)
        entry["signature"]["method"] = method
        if sign:
            self.sign(self.model_path(files), self.root / entry["signature"]["bundle"])
        return entry

    def sign(self, target: Path, bundle: Path, **config: Any) -> None:
        bundle.parent.mkdir(parents=True, exist_ok=True)
        signer = model_signing_signing.Config().use_elliptic_key_signer(
            private_key=self.keys / "signer.pem"
        )
        if "hashing" in config:
            signer = signer.set_hashing_config(config["hashing"])
        signer.sign(target, bundle)

    def lock(self, *models: Dict[str, Any]) -> model_lock.ModelLock:
        lockkit.write(self.root, lockkit.document(*models))
        return model_lock.read_lock(self.root / "flux-model-lock.json")


@pytest.fixture
def kit(tmp_path: Path) -> Kit:
    root = tmp_path / "kit"
    root.mkdir()
    return Kit(root)


ALPHA = {"models/alpha.gguf": b"alpha-weights"}
BETA = {
    "models/beta/config.json": b"{}",
    "models/beta/model.safetensors": b"tensors",
}


def refusal(call: Any) -> str:
    with pytest.raises(FluxError) as raised:
        call()
    assert raised.value.code.code == "FLX-4113"
    return str(raised.value)


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> Tuple[int, str, str]:
    args = build_parser().parse_args(["models", *argv])
    status = run_models(args)
    captured = capsys.readouterr()
    return status, captured.out, captured.err


# -------------------------------------------------------------------- the check itself


@needs_library
def test_a_model_of_one_file_signed_with_a_key_verifies(kit: Kit) -> None:
    lock = kit.lock(kit.signed_model("alpha", ALPHA))
    assert signing.verify_signatures(lock, key=str(kit.public_path)) == {
        "alpha": "signature verified (key)"
    }


@needs_library
def test_a_model_of_several_files_verifies_over_its_directory(kit: Kit) -> None:
    lock = kit.lock(kit.signed_model("beta", BETA))
    assert signing.model_path_of(lock.models[0]) == (
        "models/beta",
        frozenset({"config.json", "model.safetensors"}),
        True,
    )
    assert signing.verify_signatures(lock, key=str(kit.public_path)) == {
        "beta": "signature verified (key)"
    }


@needs_library
def test_an_unsigned_model_is_reported_as_unsigned_beside_a_verified_one(kit: Kit) -> None:
    lock = kit.lock(
        kit.signed_model("alpha", ALPHA),
        lockkit.entry(kit.root, "zeta", {"models/zeta.gguf": b"zeta"}),
    )
    assert signing.verify_signatures(lock, key=str(kit.public_path)) == {
        "alpha": "signature verified (key)",
        "zeta": "unsigned",
    }


@needs_library
def test_a_file_that_changed_after_signing_is_refused(kit: Kit) -> None:
    lock = kit.lock(kit.signed_model("alpha", ALPHA))
    (kit.root / "models" / "alpha.gguf").write_bytes(b"alpha-weights-changed")
    message = refusal(lambda: signing.verify_signatures(lock, key=str(kit.public_path)))
    assert "model 'alpha'" in message and "does not verify" in message


@needs_library
def test_a_file_added_to_the_model_directory_is_refused_naming_it(kit: Kit) -> None:
    lock = kit.lock(kit.signed_model("beta", BETA))
    (kit.root / "models" / "beta" / "extra.bin").write_bytes(b"not in the lock")
    message = refusal(lambda: signing.verify_signatures(lock, key=str(kit.public_path)))
    assert "model 'beta'" in message and "extra.bin" in message
    assert "does not pin" in message


@needs_library
def test_a_link_in_the_model_directory_is_refused(kit: Kit) -> None:
    lock = kit.lock(kit.signed_model("beta", BETA))
    (kit.root / "models" / "beta" / "alias").symlink_to(
        kit.root / "models" / "beta" / "config.json"
    )
    message = refusal(lambda: signing.verify_signatures(lock, key=str(kit.public_path)))
    assert "alias" in message and "link" in message


@needs_library
def test_a_bundle_inside_the_model_directory_is_refused(kit: Kit) -> None:
    files = {"signatures/m/config.json": b"{}", "signatures/m/weights.bin": b"weights"}
    entry = kit.signed_model("gamma", files, sign=False)
    entry["signature"]["bundle"] = "signatures/m/gamma.sig"
    kit.sign(kit.model_path(files), kit.root / "signatures" / "m" / "gamma.sig")
    lock = kit.lock(entry)
    message = refusal(lambda: signing.verify_signatures(lock, key=str(kit.public_path)))
    assert "model 'gamma'" in message and "signatures/m/gamma.sig" in message
    assert "cover itself" in message


@needs_library
def test_the_wrong_key_is_refused(kit: Kit) -> None:
    lock = kit.lock(kit.signed_model("alpha", ALPHA))
    other = ec.generate_private_key(ec.SECP256R1())
    wrong = kit.keys / "other.pub.pem"
    wrong.write_bytes(_pem_public(other))
    message = refusal(lambda: signing.verify_signatures(lock, key=str(wrong)))
    assert "model 'alpha'" in message and "does not verify" in message


@needs_library
def test_a_missing_key_file_is_refused(kit: Kit) -> None:
    lock = kit.lock(kit.signed_model("alpha", ALPHA))
    refusal(lambda: signing.verify_signatures(lock, key=str(kit.keys / "absent.pem")))


@needs_library
def test_a_method_that_does_not_match_the_flag_is_refused_both_ways(kit: Kit) -> None:
    lock = kit.lock(kit.signed_model("alpha", ALPHA))
    message = refusal(lambda: signing.verify_signatures(lock, certificate=str(kit.public_path)))
    assert "method" in message or "key" in message
    assert "--signature-certificate" in message
    certificate_lock = kit.lock(kit.signed_model("alpha", ALPHA, method="certificate"))
    message = refusal(lambda: signing.verify_signatures(certificate_lock, key=str(kit.public_path)))
    assert "--signature-key" in message and "certificate" in message


@needs_library
def test_a_bundle_that_is_a_link_is_refused(kit: Kit) -> None:
    lock = kit.lock(kit.signed_model("alpha", ALPHA))
    bundle = kit.root / "signatures" / "alpha.sig"
    real = kit.root / "signatures" / "real.sig"
    bundle.rename(real)
    bundle.symlink_to(real)
    message = refusal(lambda: signing.verify_signatures(lock, key=str(kit.public_path)))
    assert "alpha.sig" in message and "link" in message


@needs_library
def test_a_missing_bundle_is_refused(kit: Kit) -> None:
    lock = kit.lock(kit.signed_model("alpha", ALPHA, sign=False))
    message = refusal(lambda: signing.verify_signatures(lock, key=str(kit.public_path)))
    assert "alpha.sig" in message and "missing" in message


@needs_library
def test_a_bundle_that_is_not_a_bundle_is_refused(kit: Kit) -> None:
    lock = kit.lock(kit.signed_model("alpha", ALPHA, sign=False))
    (kit.root / "signatures").mkdir()
    (kit.root / "signatures" / "alpha.sig").write_text("not a bundle", encoding="utf-8")
    refusal(lambda: signing.verify_signatures(lock, key=str(kit.public_path)))


@needs_library
def test_a_signature_that_leaves_a_pinned_file_out_is_refused(kit: Kit) -> None:
    entry = kit.signed_model("beta", BETA, sign=False)
    leaving_out = hashing.Config().use_file_serialization(ignore_paths=[Path("config.json")])
    kit.sign(kit.model_path(BETA), kit.root / entry["signature"]["bundle"], hashing=leaving_out)
    lock = kit.lock(entry)
    message = refusal(lambda: signing.verify_signatures(lock, key=str(kit.public_path)))
    assert "model 'beta'" in message and "config.json" in message


@needs_library
def test_a_signed_statement_that_lists_other_files_than_the_lock_names_is_refused(
    kit: Kit, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The library compares the files it hashes; this compares the files the entry pins."""
    lock = kit.lock(kit.signed_model("beta", BETA))
    monkeypatch.setattr(
        signing, "_signed_statement", lambda bundle, model: ({"config.json": "0" * 64}, None)
    )
    message = refusal(lambda: signing.verify_signatures(lock, key=str(kit.public_path)))
    assert "other files than the lock names" in message


# ------------------------------------------------------------------ without the library


def test_without_the_library_a_request_to_check_is_refused_with_the_install_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "kit"
    root.mkdir()
    document = lockkit.document(lockkit.entry(root, "alpha", ALPHA, signed=True))
    lockkit.write(root, document)
    lock = model_lock.read_lock(root / "flux-model-lock.json")
    (root / "signatures").mkdir()
    (root / "signatures" / "alpha.sig").write_text("{}", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "model_signing", None)
    message = refusal(lambda: signing.verify_signatures(lock, key=str(root / "k.pem")))
    assert "model 'alpha'" in message
    assert "pip install './packages/flux-engine-agentic[model-signing]'" in message


def test_without_the_library_nothing_is_asked_of_it_when_no_model_is_signed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lockkit.one_model_lock(tmp_path)
    lock = model_lock.read_lock(tmp_path / "flux-model-lock.json")
    monkeypatch.setitem(sys.modules, "model_signing", None)
    assert signing.verify_signatures(lock, key="unused.pem") == {"alpha": "unsigned"}


# ---------------------------------------------------------------------- no network


@needs_library
def test_no_socket_is_opened_while_a_signature_is_checked(
    kit: Kit, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = kit.lock(kit.signed_model("alpha", ALPHA), kit.signed_model("beta", BETA))
    opened: List[Any] = []
    original = socket.socket.__init__

    def watching(self: socket.socket, *args: Any, **kwargs: Any) -> None:
        opened.append(("socket", args))
        original(self, *args, **kwargs)

    def watch(name: str) -> Any:
        def record(*args: Any, **kwargs: Any) -> Any:
            opened.append((name, args))
            raise AssertionError(f"{name} was called while a signature was checked")

        return record

    monkeypatch.setattr(socket.socket, "__init__", watching)
    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, watch(name))
    for name in ("getaddrinfo", "gethostbyname", "create_connection"):
        monkeypatch.setattr(socket, name, watch(name))
    statuses = signing.verify_signatures(lock, key=str(kit.public_path))
    assert set(statuses.values()) == {"signature verified (key)"}
    assert opened == []


# ------------------------------------------------------------- the command's output


@needs_library
def test_the_command_prints_each_model_as_verified_or_unsigned(
    kit: Kit, capsys: pytest.CaptureFixture[str]
) -> None:
    kit.lock(
        kit.signed_model("alpha", ALPHA),
        lockkit.entry(kit.root, "zeta", {"models/zeta.gguf": b"zeta"}),
    )
    status, out, err = run(
        capsys,
        "check",
        "--lock",
        str(kit.root / "flux-model-lock.json"),
        "--verify-signatures",
        "--signature-key",
        str(kit.public_path),
    )
    assert (status, err) == (0, "")
    assert "signature verified (key)" in out and "unsigned" in out
    assert "signed, signature not checked" not in out
    assert "no transparency log was consulted" in out


@needs_library
def test_the_command_json_names_the_status_of_each_model(
    kit: Kit, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    kit.lock(kit.signed_model("alpha", ALPHA))
    status, out, _ = run(
        capsys,
        "check",
        "--lock",
        str(kit.root / "flux-model-lock.json"),
        "--verify-signatures",
        "--signature-key",
        str(kit.public_path),
        "--json",
    )
    document = json.loads(out)["artifacts"]
    assert status == 0 and document["signatures"] == "checked offline"
    assert document["models"][0]["signature"] == "signature verified (key)"


@needs_library
def test_without_the_flag_a_signature_is_reported_and_not_checked(
    kit: Kit, capsys: pytest.CaptureFixture[str]
) -> None:
    kit.lock(kit.signed_model("alpha", ALPHA))
    status, out, err = run(capsys, "check", "--lock", str(kit.root / "flux-model-lock.json"))
    assert (status, err) == (0, "")
    assert "signed, signature not checked" in out


@needs_library
def test_the_command_refuses_a_bad_signature_with_the_code_and_exits_one(
    kit: Kit, capsys: pytest.CaptureFixture[str]
) -> None:
    kit.lock(kit.signed_model("alpha", ALPHA))
    other = ec.generate_private_key(ec.SECP256R1())
    wrong = kit.keys / "other.pub.pem"
    wrong.write_bytes(_pem_public(other))
    status, out, err = run(
        capsys,
        "check",
        "--lock",
        str(kit.root / "flux-model-lock.json"),
        "--verify-signatures",
        "--signature-key",
        str(wrong),
    )
    assert status == 1 and out == ""
    assert err.startswith("FLX-4113: ") and "model 'alpha'" in err


@needs_library
def test_the_lock_s_own_file_checks_run_before_a_signature_is_looked_at(
    kit: Kit, capsys: pytest.CaptureFixture[str]
) -> None:
    kit.lock(kit.signed_model("alpha", ALPHA))
    (kit.root / "models" / "alpha.gguf").write_bytes(b"alpha-weights-changed")
    status, _, err = run(
        capsys,
        "check",
        "--lock",
        str(kit.root / "flux-model-lock.json"),
        "--verify-signatures",
        "--signature-key",
        str(kit.public_path),
    )
    assert status == 1 and err.startswith("FLX-4109: ")


@pytest.mark.parametrize(
    "flags",
    [
        ["--verify-signatures"],
        ["--signature-key", "k.pem"],
        ["--signature-certificate", "c.pem"],
        ["--certificate-chain", "c.pem"],
        ["--verify-signatures", "--signature-key", "k.pem", "--certificate-chain", "c.pem"],
    ],
)
def test_the_signature_flags_have_to_agree_or_the_command_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], flags: List[str]
) -> None:
    lockkit.one_model_lock(tmp_path)
    status, out, err = run(
        capsys, "check", "--lock", str(tmp_path / "flux-model-lock.json"), *flags
    )
    assert status == 1 and out == "" and err.startswith("FLX-4113: ")


def test_a_key_and_a_certificate_together_are_a_usage_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as raised:
        build_parser().parse_args(
            [
                "models",
                "check",
                "--verify-signatures",
                "--signature-key",
                "k.pem",
                "--signature-certificate",
                "c.pem",
            ]
        )
    assert raised.value.code == 2
    assert "not allowed with" in capsys.readouterr().err


# ------------------------------------------------------------------------ certificate


def _certificates(directory: Path, key: Any) -> Tuple[Path, Path]:
    """A self-signed root and a leaf for *key* that it signed, as PEM files."""
    now = datetime.datetime.now(datetime.timezone.utc)
    root_key = ec.generate_private_key(ec.SECP256R1())
    root_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Example Garden Root")])
    root = (
        x509.CertificateBuilder()
        .subject_name(root_name)
        .issuer_name(root_name)
        .public_key(root_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(root_key, hashes.SHA256())
    )
    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Example Garden Signer")]))
        .issuer_name(root_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(hours=1))
        .not_valid_after(now + datetime.timedelta(days=10))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(root_key, hashes.SHA256())
    )
    root_path, leaf_path = directory / "root.pem", directory / "leaf.pem"
    root_path.write_bytes(root.public_bytes(serialization.Encoding.PEM))
    leaf_path.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    return root_path, leaf_path


@needs_library
def test_a_model_signed_with_a_certificate_verifies_against_the_roots_given(kit: Kit) -> None:
    root, leaf = _certificates(kit.keys, kit.private)
    entry = kit.signed_model("alpha", ALPHA, method="certificate", sign=False)
    (kit.root / "signatures").mkdir()
    model_signing_signing.Config().use_certificate_signer(
        private_key=kit.keys / "signer.pem", signing_certificate=leaf, certificate_chain=[root]
    ).sign(kit.model_path(ALPHA), kit.root / entry["signature"]["bundle"])
    lock = kit.lock(entry)
    assert signing.verify_signatures(lock, certificate=str(leaf), chain=[str(root)]) == {
        "alpha": "signature verified (certificate)"
    }
    # a certificate that is not the one the bundle carries is refused, even from the same root
    (kit.keys / "other").mkdir()
    other_root, other_leaf = _certificates(
        kit.keys / "other", ec.generate_private_key(ec.SECP256R1())
    )
    message = refusal(
        lambda: signing.verify_signatures(lock, certificate=str(other_leaf), chain=[str(root)])
    )
    assert "not the certificate that was given" in message
    # roots that do not vouch for the certificate refuse it
    refusal(lambda: signing.verify_signatures(lock, certificate=str(leaf), chain=[str(other_root)]))


@needs_library
def test_a_certificate_chain_goes_with_a_certificate_only(kit: Kit) -> None:
    lock = kit.lock(kit.signed_model("alpha", ALPHA))
    message = refusal(
        lambda: signing.verify_signatures(lock, key=str(kit.public_path), chain=["c.pem"])
    )
    assert "--certificate-chain" in message
