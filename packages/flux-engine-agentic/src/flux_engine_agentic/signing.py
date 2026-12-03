# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Check a model-signing bundle offline: step 5 of ``MODEL-LOCK-SPEC.md`` section 3.3.

A lock entry may name a bundle under ``signatures/``, made by the ``model-signing`` library
over the model's files. :func:`verify_signatures` checks each such bundle only when asked, with
the public key or the certificate the person gives. It never uses Sigstore's keyless method, a
transparency log or the network: the key verifier and the certificate verifier of the library
read local files only, and the keyless verifier is never configured.

``model_signing`` is an optional extra and is imported here, inside a function, and nowhere
else in the package. Without it a request to check a signature is refused with the step that
installs it, and is never a silent pass.

What a signature must cover is stricter than what the library checks. The path handed to the
library is the entry's single file, or the deepest directory that holds all its files. The
library hashes everything it finds there, so the check first walks that directory without
following a link and refuses a file the entry does not name, and the bundle itself: a signature
can never cover a file the lock does not pin. After the library has verified the bundle, the
files the signed statement lists are compared with the entry's, so a signature that leaves a
pinned file out through an ignored path is refused too. The lock's own file checks
(``lock.check_files``) are run by the caller first.
"""

from __future__ import annotations

import base64
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

from flux_engine.api.agentic import FLX_4113
from flux_engine.core.errors import FluxError
from flux_engine.seam.coverage import printable
from flux_engine_agentic.lock import LockedModel, ModelLock, is_reparse_point, read_below

__all__ = [
    "INSTALL_STEP",
    "model_path_of",
    "verify_model_signature",
    "verify_signatures",
]

#: The step that installs the optional library, in the refusal that asks for it.
INSTALL_STEP = "pip install './packages/flux-engine-agentic[model-signing]'"

#: A bundle larger than this is refused unread.
MAX_BUNDLE_BYTES = 4 * 1024 * 1024

#: A model directory with more entries than this is refused, so a walk is bounded.
MAX_ENTRIES = 100_000

#: The predicate type of a model-signing statement; any other is refused.
PREDICATE_TYPE = "https://model_signing/signature/v1.0"

_NAME_LIMIT = 5


def _refuse(model: LockedModel, why: str) -> FluxError:
    return FluxError(FLX_4113, f"model {printable(model.name)!r}: {why}")


def _one_line(error: BaseException) -> str:
    text = " ".join(str(error).split())
    return printable(f"{type(error).__name__}: {text}"[:300])


def model_path_of(model: LockedModel) -> Tuple[str, FrozenSet[str], bool]:
    """Where the verifier is pointed, below the lock's directory, and what it covers.

    Returns the path, the file names the signature must list (relative to that path; ``.`` for
    a model of one file, which is the path itself) and whether the path is a directory. A model
    of one file is that file. Otherwise it is the deepest directory that holds all the files,
    which is the lock's directory itself when they have no directory in common.
    """
    paths = [item.path for item in model.files]
    if len(paths) == 1:
        return paths[0], frozenset({"."}), False
    common: List[str] = paths[0].split("/")[:-1]
    for path in paths[1:]:
        parts = path.split("/")[:-1]
        shared = 0
        for left, right in zip(common, parts, strict=False):
            if left != right:
                break
            shared += 1
        common = common[:shared]
    prefix = "/".join(common)
    cut = len(prefix) + 1 if prefix else 0
    return prefix, frozenset(path[cut:] for path in paths), True


def expected_digests(model: LockedModel) -> Dict[str, str]:
    """The sha256 the lock pins for each name :func:`model_path_of` says a signature must list."""
    path, names, is_directory = model_path_of(model)
    if not is_directory:
        return {".": model.files[0].sha256}
    cut = len(path) + 1 if path else 0
    return {item.path[cut:]: item.sha256 for item in model.files}


def _walk(root: Path, model: LockedModel) -> Set[str]:
    """Every file below *root*, as paths relative to it, never following a link."""
    found: Set[str] = set()
    stack: List[Tuple[Path, str]] = [(root, "")]
    seen = 0
    while stack:
        directory, prefix = stack.pop()
        try:
            with os.scandir(directory) as entries:
                for item in entries:
                    seen += 1
                    if seen > MAX_ENTRIES:
                        raise _refuse(model, f"its directory holds more than {MAX_ENTRIES} entries")
                    relative = prefix + item.name
                    if item.is_symlink() or is_reparse_point(item.stat(follow_symlinks=False)):
                        raise _refuse(model, f"its directory holds a link, {printable(relative)}")
                    if item.is_dir(follow_symlinks=False):
                        stack.append((Path(item.path), relative + "/"))
                    elif item.is_file(follow_symlinks=False):
                        found.add(relative)
                    else:
                        raise _refuse(
                            model, f"its directory holds {printable(relative)}, not a regular file"
                        )
        except OSError as error:
            raise _refuse(
                model, f"its directory cannot be read: {error.strerror or error}"
            ) from error
    return found


def _check_directory(lock: ModelLock, model: LockedModel, path: str, names: FrozenSet[str]) -> None:
    root = lock.directory / path if path else lock.directory
    found = _walk(root, model)
    bundle = (model.signature or {}).get("bundle", "")
    prefix = path + "/" if path else ""
    if bundle.startswith(prefix) and bundle[len(prefix) :] in found:
        raise _refuse(
            model,
            f"its directory holds the signature bundle {bundle}, so the signature would cover "
            "itself; keep bundles under signatures/, apart from the model's files",
        )
    extra = sorted(found - names)
    if extra:
        shown = ", ".join(printable(name) for name in extra[:_NAME_LIMIT])
        more = f" and {len(extra) - _NAME_LIMIT} more" if len(extra) > _NAME_LIMIT else ""
        raise _refuse(
            model,
            f"its directory holds files the lock does not name ({shown}{more}); a signature "
            "must not cover files the lock does not pin",
        )


def _pem_to_der(data: bytes) -> bytes:
    """The DER bytes of the first certificate of PEM text, or ``ValueError``."""
    text = data.decode("ascii", errors="strict")
    begin, end = "-----BEGIN CERTIFICATE-----", "-----END CERTIFICATE-----"
    start = text.index(begin) + len(begin)
    return base64.b64decode("".join(text[start : text.index(end, start)].split()), validate=True)


def _read_capped(path: str, limit: int) -> bytes:
    with open(path, "rb") as stream:
        return stream.read(limit)


def _signed_statement(bundle: bytes, model: LockedModel) -> Tuple[Dict[str, str], Optional[bytes]]:
    """The signed file names with their sha256, and the signing certificate, in the bundle.

    Called only after the library verified the bundle, so the statement is the signed one. A
    statement that is not file-serialized with sha256 is refused: the digests it holds could not
    be compared with the lock's.
    """
    try:
        document = json.loads(bundle.decode("utf-8"))
        payload = json.loads(base64.b64decode(document["dsseEnvelope"]["payload"], validate=True))
        predicate_type = payload["predicateType"]
        predicate = payload["predicate"]
        serialization = predicate["serialization"]
        method, hash_type = serialization["method"], serialization["hash_type"]
        resources = {}
        for item in predicate["resources"]:
            if str(item["algorithm"]).lower() != "sha256":
                hash_type = str(item["algorithm"])
            name = str(item["name"])
            if name in resources:
                raise ValueError("a name is listed twice")
            resources[name] = str(item["digest"]).lower()
        chain = document["verificationMaterial"].get("x509CertificateChain")
        certificate = (
            None
            if chain is None
            else base64.b64decode(chain["certificates"][0]["rawBytes"], validate=True)
        )
    except (KeyError, IndexError, TypeError, AttributeError, ValueError, RecursionError):
        raise _refuse(
            model, "the bundle is not a model-signing bundle whose signed statement can be read"
        ) from None
    if predicate_type != PREDICATE_TYPE:
        raise _refuse(
            model,
            f"the signed statement's predicateType is not {PREDICATE_TYPE}; "
            "this check reads model-signing statements only",
        )
    if method != "files" or str(hash_type).lower() != "sha256":
        raise _refuse(
            model, "this check supports file-serialized bundles with sha256 only; the bundle is not"
        )
    return resources, certificate


def _library(model: LockedModel) -> Any:
    try:
        from model_signing import verifying
    except ImportError as why:
        raise _refuse(
            model,
            f"the signature cannot be checked: the optional model-signing library is not "
            f"installed ({why}); install it with: {INSTALL_STEP}",
        ) from None
    return verifying


def verify_model_signature(
    lock: ModelLock,
    model: LockedModel,
    *,
    key: Optional[str] = None,
    certificate: Optional[str] = None,
    chain: Sequence[str] = (),
) -> str:
    """Verify *model*'s bundle offline; return ``key`` or ``certificate``, or raise ``FLX-4113``.

    *key* is the path of a PEM public key and *certificate* the path of the PEM signing
    certificate: exactly one is given, and it must be the lock's ``method`` for this model. With
    a certificate, *chain* names the PEM files of the roots to trust; with none, the certificate
    itself is the only root, so only a self-signed one verifies. The certificate must also be
    the one the bundle carries. No transparency log and no network is used.
    """
    signature = model.signature
    if signature is None:
        raise _refuse(model, "the lock names no signature for it")
    if (key is None) == (certificate is None):
        raise _refuse(
            model, "give exactly one of --signature-key and --signature-certificate to check it"
        )
    given = "key" if key is not None else "certificate"
    method = signature["method"]
    if method != given:
        flag = "--signature-key" if key is not None else "--signature-certificate"
        raise _refuse(
            model,
            f"the lock says its signature is made with a {method}, and {flag} was given; "
            "a signature is checked with the method the lock names",
        )
    if chain and certificate is None:
        raise _refuse(model, "--certificate-chain is for a signature made with a certificate")
    verifying = _library(model)
    bundle_name = signature["bundle"]
    try:
        bundle = read_below(lock.directory, bundle_name, MAX_BUNDLE_BYTES + 1)
    except ValueError as why:
        raise _refuse(model, f"the bundle {bundle_name}: {why}") from None
    if len(bundle) > MAX_BUNDLE_BYTES:
        raise _refuse(model, f"the bundle {bundle_name} is larger than {MAX_BUNDLE_BYTES} bytes")
    path, names, is_directory = model_path_of(model)
    if is_directory:
        _check_directory(lock, model, path, names)
    target = lock.directory / path if path else lock.directory
    pinned: Optional[bytes] = None
    # The library reads its bundle by path, so it is handed a private copy of the bytes read
    # and parsed here: what was read is what is verified, and a swap of the file cannot differ.
    try:
        handle, copy_name = tempfile.mkstemp(prefix="flux-bundle-", suffix=".json")
    except OSError as error:
        raise _refuse(
            model, f"a private copy of the bundle cannot be made: {_one_line(error)}"
        ) from None
    try:
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(bundle)
        except OSError as error:
            raise _refuse(
                model, f"a private copy of the bundle cannot be written: {_one_line(error)}"
            ) from None
        try:
            config = verifying.Config()
            if key is not None:
                config = config.use_elliptic_key_verifier(public_key=Path(key))
            else:
                assert certificate is not None
                try:
                    pinned = _pem_to_der(_read_capped(certificate, MAX_BUNDLE_BYTES))
                except (OSError, ValueError) as error:
                    raise _refuse(
                        model, f"the certificate {certificate} cannot be read: {_one_line(error)}"
                    ) from None
                roots = [Path(item) for item in chain] or [Path(certificate)]
                config = config.use_certificate_verifier(certificate_chain=roots)
            config.verify(target, Path(copy_name))
        except FluxError:
            raise
        except Exception as error:
            raise _refuse(model, f"the signature does not verify: {_one_line(error)}") from None
    finally:
        try:
            os.unlink(copy_name)
        except OSError:
            pass
    signed, carried = _signed_statement(bundle, model)
    if set(signed) != names:
        raise _refuse(
            model,
            "the signature covers other files than the lock names for it: it lists "
            f"{sorted(map(printable, signed))} and the lock names {sorted(map(printable, names))}",
        )
    for name, digest in sorted(expected_digests(model).items()):
        if signed[name] != digest:
            raise _refuse(
                model,
                f"the signature covers {printable(name)} with the sha256 {signed[name]}, and "
                f"the lock pins {digest}; the signed bytes are not the pinned bytes",
            )
    if pinned is not None and carried != pinned:
        raise _refuse(
            model, "the signing certificate in the bundle is not the certificate that was given"
        )
    return given


def verify_signatures(
    lock: ModelLock,
    *,
    key: Optional[str] = None,
    certificate: Optional[str] = None,
    chain: Sequence[str] = (),
) -> Dict[str, str]:
    """Check every signed model of *lock*; the status of each model by name.

    A model with no signature is ``unsigned``; one that verified is ``signature verified (key)``
    or ``signature verified (certificate)``. The first that cannot be checked raises
    ``FLX-4113``. With no model signed, nothing is asked of the library and no key is needed.
    """
    statuses: Dict[str, str] = {}
    for model in lock.models:
        if model.signature is None:
            statuses[model.name] = "unsigned"
            continue
        method = verify_model_signature(lock, model, key=key, certificate=certificate, chain=chain)
        statuses[model.name] = f"signature verified ({method})"
    return statuses
