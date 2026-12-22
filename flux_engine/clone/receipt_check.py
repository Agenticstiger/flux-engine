# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The privacy receipt chain of a clone's run (ADR 0043, amendment on the receipt; ADR 0045 section 7).

A clone's genesis leaf holds the digest of its run's ``run-digest.json``, and a leaf's format has no
room for a receipt. The receipt is bound through the run instead, one link at a time, and
:func:`check_receipt` re-checks each link from the files the clone's ``source.json`` names:

1. ``run-digest.json`` hashes to the clone's genesis digest (``clone.json``, leaf 0);
2. ``plan.json`` hashes to its own ``planDigest``, and that is the plan the run digest names;
3. when the plan names a receipt (``privacyReceipt``), the run digest names the same one, and
   ``privacy-receipt.json`` hashes to it.

Every file is read through a cap and no link is followed, because a clone directory only names the
state directory it is read from. The check recomputes no ledger: that is what a run's ``plan`` did,
and a receipt that was swapped or edited after it breaks a link above. A reader sees one of five
results, none of which is a better one than what was checked:

* ``pass``: every link holds and the run records a receipt;
* ``fail``: a link does not hold, with the link named;
* ``not-recorded``: the plan pins a profile and names no receipt;
* ``not-applicable``: the plan pins no profile, so its numbers come from no records;
* ``not-checked``: a file could not be read (missing, a link, above the cap, not JSON).
"""

from __future__ import annotations

import contextlib
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Dict, NamedTuple, Optional, Tuple

from flux_engine.clone._capped import TooLarge, read_capped
from flux_engine.core.canonical import sha256_hex
from flux_engine.core.digest import build_plan_digest, digest_of_document
from flux_engine.core.errors import FluxError
from flux_engine.stages.layout import RunLayout

__all__ = [
    "FAIL",
    "NOT_APPLICABLE",
    "NOT_CHECKED",
    "NOT_RECORDED",
    "PASS",
    "RECEIPT_LIMIT",
    "ChainUnreadable",
    "ReceiptLine",
    "check_receipt",
    "read_genesis",
]

PASS = "pass"
FAIL = "fail"
NOT_RECORDED = "not-recorded"
NOT_APPLICABLE = "not-applicable"
NOT_CHECKED = "not-checked"

#: The most bytes read of ``plan.json``, ``run-digest.json``, ``privacy-receipt.json`` or ``clone.json``.
RECEIPT_LIMIT = 16 * 1024 * 1024

#: What hashing a file's bytes gave, by the file's kind and the sha256 of its bytes. A file is read
#: whole on every check, and only its canonical hash, the costly part, is kept: the same bytes give
#: the same facts, and a changed byte is a new key. Emptied when it grows past :data:`_MEMO_LIMIT`.
_MEMO: Dict[Tuple[str, str], Any] = {}
_MEMO_LIMIT = 256
_MISSING = object()


@dataclass(frozen=True)
class ReceiptLine:
    """What the receipt chain of a clone's run came to: a status, a sentence, and the receipt's digest.

    :attr:`digest` is the receipt's, set only when the run records one and every link holds, so a
    surface never shows the digest of a receipt that did not check.
    """

    status: str
    detail: str
    digest: Optional[str] = None

    def as_document(self) -> Dict[str, str]:
        return {name: value for name, value in asdict(self).items() if value is not None}


class ChainUnreadable(ValueError):
    """A file of the chain that could not be read; the message is the reason."""


class _Run(NamedTuple):
    digest: Optional[str]
    plan_digest: Optional[str]
    has_receipt: bool
    receipt: Optional[str]


class _Plan(NamedTuple):
    held: Optional[str]
    named: Optional[str]
    pinned: bool
    receipt: Optional[str]


def _read(path: Path, what: str) -> bytes:
    """The bytes of the regular file at *path*, through the cap with no link followed."""
    try:
        return read_capped(path, RECEIPT_LIMIT)
    except TooLarge:
        raise ChainUnreadable(f"{what} is above {RECEIPT_LIMIT // (1024 * 1024)} MiB") from None
    except (OSError, FluxError, ValueError):  # a path with a NUL or a lone surrogate is no file
        raise ChainUnreadable(f"{what} is not there") from None


def _parse(data: bytes, what: str) -> Dict[str, Any]:
    """The JSON object in *data*; a key written twice, as ``apply`` refuses it, is no object."""
    from flux_engine.stages.apply import _unique_keys

    try:
        document = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError):
        document = None
    if not isinstance(document, dict):
        raise ChainUnreadable(f"{what} is not a readable JSON object")
    return document


def _facts(kind: str, data: bytes, what: str, compute: Callable[[Dict[str, Any]], Any]) -> Any:
    """What *compute* gives for the object in *data*, kept by the sha256 of the bytes."""
    key = (kind, sha256_hex(data))
    held = _MEMO.get(key, _MISSING)
    if held is not _MISSING:
        return held
    found = compute(_parse(data, what))
    if len(_MEMO) >= _MEMO_LIMIT:
        _MEMO.clear()
    _MEMO[key] = found
    return found


def _hash(document: Dict[str, Any], digest: Callable[[Dict[str, Any]], str]) -> Optional[str]:
    """What *digest* gives for *document*, or ``None`` for a value the canonical form cannot hold."""
    with contextlib.suppress(FluxError, ValueError, TypeError, RecursionError):
        return digest(document)
    return None


def _name(value: Any) -> Optional[str]:
    """A digest a document names: the string, ``None`` for none, and a marker no digest equals for any other value."""
    return value if value is None or isinstance(value, str) else "not a digest"


def _run_facts(document: Dict[str, Any]) -> _Run:
    held = _hash(document, lambda doc: digest_of_document(doc, subject="runDigest").value)
    named, receipt = document.get("planDigest"), document.get("privacyReceipt")
    return _Run(held, _name(named), "privacyReceipt" in document, _name(receipt))


def _plan_facts(document: Dict[str, Any]) -> _Plan:
    from flux_engine.stages.plan import PROFILE_PIN_KEY

    held = _hash(document, lambda doc: build_plan_digest(doc).ref.value)
    named, receipt = document.get("planDigest"), document.get("privacyReceipt")
    return _Plan(held, _name(named), PROFILE_PIN_KEY in document, _name(receipt))


def _receipt_facts(document: Dict[str, Any]) -> Optional[str]:
    from flux_engine.governance.ledger_receipt import receipt_digest

    return _hash(document, receipt_digest)


def read_genesis(clone_dir: Path) -> str:
    """The genesis digest ``clone.json`` of the clone directory at *clone_dir* records.

    Read through the same cap as the rest of the chain, with no link followed; the digest is a
    string of the form ``sha256:<hex>`` or the clone is not read.
    """
    what = "the clone's manifest"
    genesis = _parse(_read(Path(clone_dir) / "clone.json", what), what).get("genesis")
    if not isinstance(genesis, str) or not genesis.startswith("sha256:"):
        raise ChainUnreadable("the clone's manifest names no genesis digest")
    return genesis


def check_receipt(state_dir: Path, run_id: str, genesis: str) -> ReceiptLine:
    """The receipt chain of run *run_id* in *state_dir*, against the clone's *genesis* digest."""
    try:
        return _chain(RunLayout.for_state_dir(Path(state_dir), run_id), genesis)
    except ChainUnreadable as problem:
        return ReceiptLine(NOT_CHECKED, f"{problem}")
    except FluxError:
        return ReceiptLine(NOT_CHECKED, "the clone does not name a run this engine can read")


def _chain(layout: RunLayout, genesis: str) -> ReceiptLine:
    what = "the run's digest file"
    run: _Run = _facts("run", _read(layout.run_digest_path, what), what, _run_facts)
    what = "the run's plan"
    plan: _Plan = _facts("plan", _read(layout.plan_path, what), what, _plan_facts)
    if run.digest is None or plan.held is None:
        return ReceiptLine(
            FAIL, "the run's digest file or plan holds a value that cannot be hashed"
        )
    if run.digest != genesis:
        return ReceiptLine(FAIL, "the run's digest file is not the one the clone's genesis records")
    if plan.held != plan.named or run.plan_digest != plan.named:
        return ReceiptLine(FAIL, "the run's plan is not the plan the run's digest file names")
    return _receipt(layout, plan, run)


def _receipt(layout: RunLayout, plan: _Plan, run: _Run) -> ReceiptLine:
    key = plan.receipt
    if key is None and os.path.lexists(layout.privacy_receipt_path):
        return ReceiptLine(FAIL, "a privacy receipt is beside a plan that names none")
    if key is None and run.has_receipt:
        return ReceiptLine(FAIL, "the run's digest file names a receipt the plan does not")
    if not plan.pinned and key is None:
        return ReceiptLine(
            NOT_APPLICABLE, "the run pins no profile: its numbers come from no records"
        )
    if key is None:
        return ReceiptLine(
            NOT_RECORDED, "none recorded: the run pins a profile and records no receipt"
        )
    if run.receipt != key:
        return ReceiptLine(FAIL, "the run's digest file does not name the receipt the plan names")
    what = "the privacy receipt"
    found = _facts("receipt", _read(layout.privacy_receipt_path, what), what, _receipt_facts)
    if found != key:
        return ReceiptLine(FAIL, "the privacy receipt does not hash to the digest the plan names")
    return ReceiptLine(PASS, f"the receipt is the one the run names: {key}", key)
