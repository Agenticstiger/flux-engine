# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim models lock`` and ``fluxsim models check``: the commands over the model lock.

Both are planned and in no release. ``lock`` hashes the files it is given, below the lock's
directory and through no link, and adds an entry for them to the lock (a new one when there is
none). ``check`` reads a lock and runs steps 1 to 4 of ``MODEL-LOCK-SPEC.md`` section 3.3: the
lock's own rules, each model's digest, each file's size and sha256, and, when a model is
named, ``local/<name>@<digest>``. It prints the models in the order of section 4 with their
terms, which are labelled when they are ``custom``, their training data disclosure, their
digest and whether they name a signature. A signature is reported and never verified here.

A refusal prints its ``FLX`` code and message, names the model and the path, and exits 1 (2
for input of ``lock`` that is refused, ``FLX-4112``). Nothing is fetched and nothing is written
unless the command is ``lock`` and every check passed.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from flux_engine.api.agentic import FLX_4112
from flux_engine.core.errors import FluxError
from flux_engine.seam.coverage import printable
from flux_engine_agentic import lock as model_lock
from flux_engine_agentic.lock import LockedModel, ModelLock

__all__ = ["run_models_check", "run_models_lock"]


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


def run_models_lock(args: Any) -> int:
    """Run ``fluxsim models lock`` for the parsed arguments; return the exit status."""
    lock_path = Path(os.path.abspath(args.lock or model_lock.DEFAULT_LOCK_NAME))
    try:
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


def _model_line(position: int, model: LockedModel) -> str:
    return (
        f"  {position}. {printable(model.name)}  terms {_licence_text(model)}  "
        f"training data disclosure {model.disclosure}  digest {model.digest}  "
        f"{model_lock.signature_status(model)}"
    )


def _model_document(model: LockedModel) -> Dict[str, Any]:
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
        "signature": model_lock.signature_status(model),
    }
    return document


def _text(lock: ModelLock, resolved: Optional[LockedModel]) -> str:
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
    lines.extend(_model_line(position, model) for position, model in enumerate(shown, start=1))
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
    lines.append("signatures are reported, not checked; a signature is checked only on request")
    return "\n".join(lines)


def run_models_check(args: Any) -> int:
    """Run ``fluxsim models check`` for the parsed arguments; return the exit status."""
    as_json = bool(getattr(args, "json", False))
    lock_path = args.lock or model_lock.DEFAULT_LOCK_NAME
    try:
        lock = model_lock.read_lock(lock_path)
        model_lock.check_files(lock)
        resolved = model_lock.resolve(lock, args.model) if args.model else None
    except FluxError as refused:
        if as_json:
            document = {"ok": False, "error": {"code": refused.code.code, "message": str(refused)}}
            print(json.dumps(document, indent=2))
        else:
            print(str(refused), file=sys.stderr)
        return 1
    if as_json:
        default = model_lock.default_model(lock)
        shown = [resolved] if resolved is not None else model_lock.order(lock.models)
        print(
            json.dumps(
                {
                    "ok": True,
                    "lock": str(lock.path),
                    "resolved": None if resolved is None else resolved.name,
                    "default": None if default is None else default.name,
                    "models": [_model_document(model) for model in shown],
                    "runtimes": [runtime.name for runtime in lock.runtimes],
                    "signatures": "not checked",
                },
                indent=2,
            )
        )
        return 0
    print(_text(lock, resolved))
    return 0
