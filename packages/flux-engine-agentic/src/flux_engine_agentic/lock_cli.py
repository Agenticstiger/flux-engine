# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim models lock``, ``claim``, ``check`` and ``bom``: the commands over the model lock.

All are planned and in no release. ``lock`` hashes the files it is given, below the lock's
directory and through no link, and adds an entry for them to the lock (a new one when there is
none). ``check`` reads a lock and runs steps 1 to 4 of ``MODEL-LOCK-SPEC.md`` section 3.3: the
lock's own rules, each model's digest, each file's size and sha256, and, when a model is
named, ``local/<name>@<digest>``. It prints the models in the order of section 4 with their
terms, which are labelled when they are ``custom``, their training data disclosure, their
digest and whether they name a signature. A signature is reported and not checked unless
``--verify-signatures`` is given, which checks each one offline with the key or certificate the
person gives (:mod:`flux_engine_agentic.signing`, which needs the optional ``model-signing``
library). ``--claim`` with ``--claim-key`` checks the owner's signed training claim
(:mod:`flux_engine_agentic.claim`) against the lock and prints it beside the models it covers.
``claim`` runs steps 1 to 4 on the lock and writes that claim, signed with the person's
ed25519 key.

A refusal prints its ``FLX`` code and message, names the model and the path, and exits 1 (2
for input of ``lock`` that is refused, ``FLX-4112``). Nothing is fetched and nothing is written
unless the command is ``lock`` and every check passed.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from flux_engine.api.agentic import FLX_4108, FLX_4112, FLX_4113, FLX_4114
from flux_engine.concordance.record import Ed25519Signer
from flux_engine.core.errors import FluxError
from flux_engine.seam.coverage import printable
from flux_engine_agentic import claim as training_claim
from flux_engine_agentic import lock as model_lock
from flux_engine_agentic import mlbom, signing
from flux_engine_agentic.lock import LockedModel, ModelLock

__all__ = ["run_models_bom", "run_models_check", "run_models_claim", "run_models_lock"]


def _os_refusal(code: Any, path: object, error: OSError) -> FluxError:
    """An ``OSError`` no lower layer mapped, as the command's refusal naming *path*."""
    named = getattr(error, "filename", None) or path
    return FluxError(code, f"{named}: {error.strerror or error}")


def _relative(lock_directory: Path, name: str) -> str:
    """*name* as a path below *lock_directory*, or ``FLX-4112`` when it is not below it."""
    absolute = Path(os.path.abspath(name))
    try:
        parts = absolute.relative_to(lock_directory).parts
    except ValueError:
        raise FluxError(
            FLX_4112, f"{name}: lies outside the lock's directory, {lock_directory}"
        ) from None
    if not parts:
        raise FluxError(FLX_4112, f"{name}: is the lock's directory, not a file below it")
    return "/".join(parts)


def _refuse_unwritable_arguments(args: Any) -> None:
    """``FLX-4112`` for an argument holding a lone surrogate, which no encoding can write.

    A byte of a command line that is not valid text reaches Python as one, and would otherwise
    fail only when the lock is written.
    """
    for name, value in sorted(vars(args).items()):
        values = value if isinstance(value, list) else [value]
        if any(isinstance(item, str) and model_lock.has_surrogate(item) for item in values):
            flag = "FILE" if name == "files" else "--" + name.replace("_", "-")
            raise FluxError(
                FLX_4112,
                f"{flag}: holds a byte that is not valid text, which a lock cannot hold",
            )


def run_models_lock(args: Any) -> int:
    """Run ``fluxsim models lock`` for the parsed arguments; return the exit status."""
    lock_path = Path(os.path.abspath(args.lock or model_lock.DEFAULT_LOCK_NAME))
    try:
        _refuse_unwritable_arguments(args)
        if args.revision is None and not args.no_revision:
            raise FluxError(FLX_4112, "give --revision, or --no-revision when there is none")
        paths = [_relative(lock_path.parent, name) for name in args.files]
        entry = model_lock.build_entry(
            lock_directory=lock_path.parent,
            paths=paths,
            name=args.name,
            file_format=args.format,
            source_uri=args.source_uri,
            revision=None if args.no_revision else args.revision,
            provider=args.provider,
            terms=args.licence,
            spdx=args.spdx,
            licence_uri=args.licence_uri,
            disclosure=args.disclosure,
            training_data_uri=args.training_data_uri,
            not_trained_on_records=args.not_trained_on_records,
            parameters=args.parameters,
            quantization=args.quantization,
        )
        written = model_lock.write_lock(lock_path, entry, replace=args.replace)
    except FluxError as refused:
        print(str(refused), file=sys.stderr)
        return 2 if refused.code is FLX_4112 else 1
    except OSError as error:
        print(str(_os_refusal(FLX_4112, lock_path, error)), file=sys.stderr)
        return 2
    print(f"{entry['name']}  {entry['digest']}")
    print(f"written to {written}")
    return 0


def _licence_text(model: LockedModel) -> str:
    named = printable(model.spdx or model.licence_name)
    if model.terms == "open":
        return f"open ({named})"
    return (
        f"custom, labelled so and never the default ({printable(model.licence_name)}; "
        f"terms at {printable(model.licence_uri or '')})"
    )


def _status_of(model: LockedModel, statuses: Optional[Mapping[str, str]]) -> str:
    if statuses is not None and model.name in statuses:
        return statuses[model.name]
    return model_lock.signature_status(model)


def _model_line(position: int, model: LockedModel, status: str) -> str:
    return (
        f"  {position}. {printable(model.name)}  terms {_licence_text(model)}  "
        f"training data disclosure {model.disclosure}  digest {model.digest}  {status}"
    )


def _model_document(model: LockedModel, status: str) -> Dict[str, Any]:
    document: Dict[str, Any] = {
        "name": model.name,
        "digest": model.digest,
        "format": model.format,
        "terms": model.terms,
        "spdx": model.spdx,
        "licenceName": model.licence_name,
        "licenceUri": model.licence_uri,
        "disclosure": model.disclosure,
        "trainedOnRecords": False,
        "totalSize": model.total_size,
        "files": len(model.files),
        "signature": status,
    }
    return document


def _claim_lines(claim: training_claim.VerifiedClaim) -> List[str]:
    lines = [
        f"training claim {claim.path}: its signature verified against a trusted key",
        f"  owner {printable(claim.owner)}",
        f"  records {printable(claim.records)}",
        f"  stated at {claim.stated_at}, with the key id {printable(claim.key_id)}, as its signer "
        "states it",
        f"  verified with the trusted key {claim.verifier_fingerprint}",
        "  covers:",
    ]
    lines.extend(f"    local/{name}@{digest}" for name, digest in claim.models)
    lines.append(
        "  this is the owner's declaration that none of these models was trained or tuned on the "
        "records; a signature shows who declared it, not that it is true, and it can be checked "
        "only against a published training data list"
    )
    return lines


def _text(
    lock: ModelLock,
    resolved: Optional[LockedModel],
    statuses: Optional[Mapping[str, str]] = None,
    claim: Optional[training_claim.VerifiedClaim] = None,
) -> str:
    lines: List[str] = [
        f"model lock {lock.path}",
        "  every check passed: the lock is valid, each digest is the digest of its files, and "
        "each file's size and sha256 are the lock's",
    ]
    shown = [resolved] if resolved is not None else model_lock.order(lock.models)
    if resolved is not None:
        lines.append(f"  resolved local/{resolved.name}@{resolved.digest}")
        lines.append("model:")
    else:
        lines.append("models, in the order the engine would choose among them:")
    lines.extend(
        _model_line(position, model, _status_of(model, statuses))
        for position, model in enumerate(shown, start=1)
    )
    if resolved is None:
        default = model_lock.default_model(lock)
        lines.append(
            f"default: {printable(default.name)}"
            if default is not None
            else "default: none; a model with custom terms is never the default"
        )
    if lock.runtimes:
        lines.append("runtimes:")
        for runtime in lock.runtimes:
            lines.append(
                f"  {printable(runtime.name)} {printable(runtime.version or '')}  "
                f"terms {_licence_text(runtime)}"
            )
    if statuses is None:
        lines.append("signatures are reported, not checked; a signature is checked only on request")
    else:
        lines.append(
            "signatures were checked offline with the key or certificate given; no transparency "
            "log was consulted and nothing was fetched"
        )
    if claim is not None:
        lines.extend(_claim_lines(claim))
    return "\n".join(lines)


def _signature_arguments(args: Any) -> Dict[str, Any]:
    """The signature flags of ``models check``, or ``FLX-4113`` when they do not agree."""
    verify = bool(getattr(args, "verify_signatures", False))
    key = getattr(args, "signature_key", None)
    certificate = getattr(args, "signature_certificate", None)
    chain = list(getattr(args, "certificate_chain", None) or [])
    if not verify:
        given = [
            flag
            for flag, value in (
                ("--signature-key", key),
                ("--signature-certificate", certificate),
                ("--certificate-chain", chain),
            )
            if value
        ]
        if given:
            raise FluxError(FLX_4113, f"{', '.join(given)} is for --verify-signatures; give it too")
        return {"verify": False}
    if (key is None) == (certificate is None):
        raise FluxError(
            FLX_4113,
            "--verify-signatures needs exactly one of --signature-key (a PEM public key) and "
            "--signature-certificate (a PEM certificate)",
        )
    if chain and certificate is None:
        raise FluxError(FLX_4113, "--certificate-chain is for --signature-certificate")
    return {"verify": True, "key": key, "certificate": certificate, "chain": chain}


def _key_bytes(path: str, kind: str) -> bytes:
    """The key file at *path*, read as the engine's other commands read one, or ``FLX-4114``.

    *kind* is ``seed`` for the owner's signing key and ``public`` for a trusted public key.
    Both are 32 bytes, raw or as hex; the engine's own parsers of those flags do the reading, so
    that key loading is written once.
    """
    import argparse

    from flux_engine.cli._args import _signing_key_type, _trust_key_type

    reader = _signing_key_type if kind == "seed" else _trust_key_type
    try:
        return bytes(reader(path))
    except argparse.ArgumentTypeError as error:
        raise FluxError(FLX_4114, str(error)) from None


def _claim_arguments(args: Any) -> Optional[Tuple[str, List[bytes]]]:
    claim = getattr(args, "claim", None)
    paths = list(getattr(args, "claim_key", None) or [])
    keys = [_key_bytes(path, "public") for path in paths]
    if claim is None and paths:
        raise FluxError(FLX_4114, "--claim-key is for --claim; give it too")
    if claim is not None and not paths:
        raise FluxError(
            FLX_4114,
            "--claim needs --claim-key, the ed25519 public key the claim's signature is checked "
            "against",
        )
    return None if claim is None else (claim, keys)


def _check_artifacts(
    lock: ModelLock,
    resolved: Optional[LockedModel],
    statuses: Optional[Mapping[str, str]],
    claim: Optional[training_claim.VerifiedClaim],
) -> Dict[str, Any]:
    """What ``models check --json`` reports of a passing check, as the envelope's artifacts."""
    default = model_lock.default_model(lock)
    shown = [resolved] if resolved is not None else model_lock.order(lock.models)
    return {
        "lock": str(lock.path),
        "resolved": None if resolved is None else resolved.name,
        "default": None if default is None else default.name,
        "models": [_model_document(model, _status_of(model, statuses)) for model in shown],
        "runtimes": [runtime.name for runtime in lock.runtimes],
        "signatures": "not checked" if statuses is None else "checked offline",
        "claim": (
            None
            if claim is None
            else {
                "owner": claim.owner,
                "records": claim.records,
                "statedAt": claim.stated_at,
                "keyIdAsStated": claim.key_id,
                "trustedKey": claim.verifier_fingerprint,
                "models": [f"local/{name}@{digest}" for name, digest in claim.models],
                "trainedOnRecords": False,
                "declaredBy": "the owner; not checkable by the engine",
            }
        ),
    }


def _print_json_result(result: Any) -> int:
    """Print *result* as every command does: the CLI-wide envelope, and a refusal on stderr too."""
    from flux_engine.cli._output import _print_result

    return _print_result(result, as_json=True)


def run_models_check(args: Any) -> int:
    """Run ``fluxsim models check`` for the parsed arguments; return the exit status."""
    as_json = bool(getattr(args, "json", False))
    lock_path = args.lock or model_lock.DEFAULT_LOCK_NAME
    try:
        try:
            signature_arguments = _signature_arguments(args)
            claim_arguments = _claim_arguments(args)
            lock = model_lock.read_lock(lock_path)
            model_lock.check_files(lock)
            resolved = model_lock.resolve(lock, args.model) if args.model else None
            statuses: Optional[Dict[str, str]] = None
            if signature_arguments["verify"]:
                statuses = signing.verify_signatures(
                    lock,
                    key=signature_arguments["key"],
                    certificate=signature_arguments["certificate"],
                    chain=signature_arguments["chain"],
                )
            claim = (
                None
                if claim_arguments is None
                else training_claim.read_claim(claim_arguments[0], lock, claim_arguments[1])
            )
        except OSError as error:
            raise _os_refusal(FLX_4108, lock_path, error) from error
    except FluxError as refused:
        if as_json:
            from flux_engine.api.stages import StageResult

            return _print_json_result(
                StageResult(
                    stage="models-check",
                    exit_code=1,
                    stderr=str(refused),
                    error_code=refused.code.code,
                )
            )
        print(str(refused), file=sys.stderr)
        return 1
    if as_json:
        from flux_engine.api.stages import StageResult

        return _print_json_result(
            StageResult(
                stage="models-check",
                exit_code=0,
                _artifacts=_check_artifacts(lock, resolved, statuses, claim),
            )
        )
    print(_text(lock, resolved, statuses, claim))
    return 0


def run_models_claim(args: Any) -> int:
    """Run ``fluxsim models claim`` for the parsed arguments; return the exit status."""
    lock_path = args.lock or model_lock.DEFAULT_LOCK_NAME
    try:
        lock = model_lock.read_lock(lock_path)
        model_lock.check_files(lock)
        chosen: Dict[str, LockedModel] = {}
        for reference in args.model:
            model = model_lock.resolve(lock, reference)
            chosen[model.name] = model
        stated_at = args.stated_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        statement = training_claim.build_statement(
            list(chosen.values()), owner=args.owner, records=args.records, stated_at=stated_at
        )
        if not args.key_id.strip():
            raise FluxError(FLX_4114, "a signature names the key it was taken with: give a key id")
        envelope = training_claim.sign_statement(
            statement,
            Ed25519Signer(private_key=_key_bytes(args.signing_key, "seed"), key_id=args.key_id),
        )
        written = training_claim.write_claim(Path(os.path.abspath(args.out)), envelope)
    except FluxError as refused:
        print(str(refused), file=sys.stderr)
        return 1
    except OSError as error:
        print(str(_os_refusal(FLX_4114, args.out, error)), file=sys.stderr)
        return 1
    count = len(chosen)
    print(f"claim for {count} {'model' if count == 1 else 'models'}, stated at {stated_at}:")
    for model in sorted(chosen.values(), key=lambda item: item.name):
        print(f"  local/{model.name}@{model.digest}")
    print(f"written to {written}")
    print(
        "this is your declaration that these models were not trained or tuned on the records; "
        "the engine cannot check it, and a signature shows who made it, not that it is true"
    )
    return 0


def run_models_bom(args: Any) -> int:
    """Run ``fluxsim models bom`` for the parsed arguments; return the exit status."""
    lock_path = args.lock or model_lock.DEFAULT_LOCK_NAME
    try:
        lock = model_lock.read_lock(lock_path)
        model_lock.check_files(lock)
        bom = mlbom.build_bom(lock, list(args.model))
        written = mlbom.write_bom(args.out, bom, replace=args.replace)
    except FluxError as refused:
        print(str(refused), file=sys.stderr)
        return 1
    except OSError as error:
        print(str(_os_refusal(FLX_4112, args.out, error)), file=sys.stderr)
        return 1
    count = len(bom["components"])
    print(f"written to {written}")
    print(f"serial number {bom['serialNumber']}")
    print(f"{count} {'component' if count == 1 else 'components'}")
    return 0
