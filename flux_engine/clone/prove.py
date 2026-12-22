# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Proofs about a clone's tree head, and the head signed as a C2SP checkpoint.

The tree head of a clone is the RFC 9162 root over its leaves (:mod:`flux_engine.clone.tree`, ADR
0043 section 3). This module turns the proofs that tree can give into documents a reader checks
without the clone, and the head into a note a reader checks against a public key.

**An inclusion document** says that the leaf of tick ``tick`` is in the tree that ends at tick
``throughTick``, whose head is ``head``: it carries the leaf's own text and the audit path.
Leaf ``k`` is the leaf of tick ``k``, and leaf 0 is genesis. **A consistency document** says that
the head at tick ``oldTick`` is a prefix of the head at tick ``newTick``: a log that only grows
shows the second head extends the first. A document is canonical JSON with a ``format`` and a
closed set of members; it is checked from itself, and against a head the reader trusts when one is
given. Without one the check says only that the document agrees with itself, and the result says
so (``anchored`` is false).

**A signed head** is the C2SP ``tlog-checkpoint`` of the tree (origin, size, root) inside a C2SP
``signed-note``, signed with Ed25519 (https://c2sp.org/tlog-checkpoint, https://c2sp.org/signed-note).
The size is the number of leaves, the committed tick plus one. The origin names the clone and is
the name of the key. A reader checks the note against the public key it trusts, not against a key
the note names; the note names the key only by its short id.

Nothing here reads a file or a clock. The command line reads the files and hands bytes over.

The note rules follow the C2SP specifications and the behaviour of Go's ``golang.org/x/mod/sumdb/note``
(BSD-3-Clause), the reference for them; no code is copied. The proofs come from :mod:`flux_engine.clone.tree`.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from flux_engine.clone import leaf as leaf_mod
from flux_engine.clone import tree
from flux_engine.core.canonical import canonical_bytes, sha256_hex
from flux_engine.core.errors import FluxError

__all__ = [
    "CONSISTENCY_FORMAT",
    "Checkpoint",
    "INCLUSION_FORMAT",
    "MAX_BYTES",
    "ProofError",
    "ProofUsageError",
    "SignedHead",
    "Verified",
    "checkpoint_of",
    "consistency_document",
    "document_origin",
    "document_text",
    "inclusion_document",
    "key_id",
    "kind_of",
    "origin_of",
    "read_document",
    "signed_head",
    "verifier_key",
    "verify_consistency_document",
    "verify_inclusion_document",
    "verify_note",
    "verify_signed_head",
]

INCLUSION_FORMAT = "flux-clone-inclusion-proof/1"
CONSISTENCY_FORMAT = "flux-clone-consistency-proof/1"

#: The most a document or a note may weigh; a proof of a clone of 2**40 ticks is a few KiB.
MAX_BYTES = 1 << 20

_DASH = "\u2014 "  # a signature line starts with an em dash and a space
_ED25519 = b"\x01"  # the signature type byte of an Ed25519 signed-note key
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_SIZE = re.compile(r"0|[1-9][0-9]*")
_ORIGIN_PREFIX = "flux-clone/"


class ProofError(ValueError):
    """A document or a note that does not hold; the message says which part and why."""


class ProofUsageError(ValueError):
    """A request that no clone can answer: a tick it does not have, a name that is not a key name."""


@dataclass(frozen=True)
class Verified:
    """What a checked document reached, and which of its claims a trusted fact settled.

    ``anchored``: the head the document ends at was compared with a head the reader trusts.
    ``ticks_fixed``: the tick it ends at was compared with a trusted tick. A path does not fix
    that tick, so without it the tick is the document's claim. ``old_anchored`` is the same for
    the head a consistency proof starts from, and ``None`` for an inclusion proof.
    """

    head: str
    anchored: bool
    ticks_fixed: bool = False
    old_anchored: Optional[bool] = None


@dataclass(frozen=True)
class Checkpoint:
    """The body of a ``tlog-checkpoint``: the origin, the number of leaves and the root."""

    origin: str
    size: int
    root: bytes
    extensions: Tuple[str, ...] = ()

    @property
    def head(self) -> str:
        return "sha256:" + self.root.hex()

    @property
    def tick(self) -> int:
        """The tick of the last leaf: the size is the leaves, genesis and the ticks."""
        return self.size - 1


@dataclass(frozen=True)
class SignedHead:
    """A head as a signed note, with what a reader needs to trust it."""

    note: bytes
    origin: str
    size: int
    head: str
    public_key: bytes
    verifier_key: str


def _digest(raw: bytes) -> str:
    return "sha256:" + raw.hex()


def _raw(value: Any, what: str) -> bytes:
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise ProofError(f"{what} is sha256: and 64 lowercase hex digits")
    return bytes.fromhex(value[len("sha256:") :])


def _whole(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ProofError(f"{what} is a whole number, 0 or more")
    return value


# -- the documents ------------------------------------------------------------------------------------


def document_text(document: Mapping[str, Any]) -> str:
    """The canonical JSON of *document*, as text: the form a document is saved and sent in."""
    return canonical_bytes(dict(document)).decode("utf-8")


def read_document(data: bytes) -> Dict[str, Any]:
    """The JSON object in *data*; a ``ProofError`` for bytes that are not one."""
    if len(data) > MAX_BYTES:
        raise ProofError(f"a proof document is at most {MAX_BYTES} bytes")

    def refuse_pairs(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
        names = [name for name, _ in pairs]
        if len(set(names)) != len(names):
            raise ProofError("a member is given twice")
        return dict(pairs)

    def refuse_constant(name: str) -> Any:
        raise ProofError(f"{name} is not JSON")

    try:
        document = json.loads(
            data.decode("utf-8"), object_pairs_hook=refuse_pairs, parse_constant=refuse_constant
        )
    except (UnicodeDecodeError, ValueError, RecursionError) as error:
        if isinstance(error, ProofError):
            raise
        raise ProofError(f"the document is not JSON: {error}") from error
    if not isinstance(document, dict):
        raise ProofError("the document is a JSON object")
    return document


def _through(leaves: Sequence[bytes], tick: int, what: str) -> None:
    if isinstance(tick, bool) or not isinstance(tick, int) or not 0 <= tick < len(leaves):
        raise ProofUsageError(
            f"{what} {tick} is not a tick of this clone: it holds ticks 0 to {len(leaves) - 1}"
        )


def inclusion_document(leaves: Sequence[bytes], clone_id: str, tick: int) -> Dict[str, Any]:
    """The proof that the leaf of *tick* is in the tree over all of *leaves*."""
    _through(leaves, tick, "tick")
    return {
        "format": INCLUSION_FORMAT,
        "cloneId": clone_id,
        "tick": tick,
        "throughTick": len(leaves) - 1,
        "head": _digest(tree.root(leaves)),
        "leaf": leaves[tick].decode("utf-8"),
        "path": [_digest(node) for node in tree.inclusion_proof(leaves, tick)],
    }


def consistency_document(leaves: Sequence[bytes], clone_id: str, old_tick: int) -> Dict[str, Any]:
    """The proof that the head at *old_tick* is a prefix of the head over all of *leaves*."""
    _through(leaves, old_tick, "tick")
    return {
        "format": CONSISTENCY_FORMAT,
        "cloneId": clone_id,
        "oldTick": old_tick,
        "newTick": len(leaves) - 1,
        "oldHead": _digest(tree.root(leaves[: old_tick + 1])),
        "newHead": _digest(tree.root(leaves)),
        "path": [_digest(node) for node in tree.consistency_proof(leaves, old_tick + 1)],
    }


def _closed(document: Any, format_name: str, members: Sequence[str]) -> Mapping[str, Any]:
    if not isinstance(document, Mapping):
        raise ProofError("the document is a JSON object")
    if document.get("format") != format_name:
        raise ProofError(f"the document says format: {format_name!r}")
    names = set(members) | {"format"}
    if set(document) != names:
        extra = sorted(set(document) - names)
        missing = sorted(names - set(document))
        raise ProofError(
            "the document holds exactly "
            + ", ".join(sorted(names))
            + (f"; it also has {', '.join(extra)}" if extra else "")
            + (f"; it lacks {', '.join(missing)}" if missing else "")
        )
    if not isinstance(document["cloneId"], str) or not _DIGEST.fullmatch(document["cloneId"]):
        raise ProofError("cloneId is sha256: and 64 lowercase hex digits")
    return document


def kind_of(document: Any) -> str:
    """``inclusion`` or ``consistency``, by the document's format; a ``ProofError`` for any other."""
    kinds = {INCLUSION_FORMAT: "inclusion", CONSISTENCY_FORMAT: "consistency"}
    named = document.get("format") if isinstance(document, Mapping) else None
    if not isinstance(named, str) or named not in kinds:
        raise ProofError(
            f"the document's format is not one of {INCLUSION_FORMAT} and {CONSISTENCY_FORMAT}"
        )
    return kinds[named]


def document_origin(document: Mapping[str, Any]) -> str:
    """The origin a checkpoint of the clone the document names would carry."""
    clone_id = document.get("cloneId")
    if not isinstance(clone_id, str) or not _DIGEST.fullmatch(clone_id):
        raise ProofError("cloneId is sha256: and 64 lowercase hex digits")
    return origin_of(clone_id)


def _path(document: Mapping[str, Any]) -> List[bytes]:
    path = document["path"]
    if not isinstance(path, list):
        raise ProofError("path is a list of digests")
    return [_raw(node, "a node of the path") for node in path]


def verify_inclusion_document(
    document: Mapping[str, Any], *, head: Optional[str] = None, through: Optional[int] = None
) -> Verified:
    """Check an inclusion document; with *head* and *through*, check that it ends where they say.

    The leaf is the leaf of the tick the document says, in the form a leaf is written in, and it
    sits at that place in the tree of ``throughTick + 1`` leaves whose root is ``head``. A path
    does not fix the size of the tree it is in: the leaves of a left subtree prove the same under
    a root whatever the right side holds, so ``throughTick`` is a claim until *through*, the tick
    a trusted head ends at (a checkpoint's size less one), is given and equal to it.
    """
    document = _closed(
        document,
        INCLUSION_FORMAT,
        ("cloneId", "tick", "throughTick", "head", "leaf", "path"),
    )
    tick = _whole(document["tick"], "tick")
    reached = _whole(document["throughTick"], "throughTick")
    root = _raw(document["head"], "head")
    path = _path(document)
    if tick > reached:
        raise ProofError("the tick is after the tick the head ends at")
    text = document["leaf"]
    if not isinstance(text, str):
        raise ProofError("leaf is the text of the leaf")
    try:
        data = text.encode("utf-8")
        found = leaf_mod.read_leaf(data)
    except (UnicodeEncodeError, leaf_mod.LeafError, FluxError) as error:
        raise ProofError(f"the leaf is not a clone leaf: {error}") from error
    if found["tick"] != tick:
        raise ProofError(f"the leaf is the leaf of tick {found['tick']}, not of tick {tick}")
    if not tree.verify_inclusion(data, tick, reached + 1, path, root):
        raise ProofError("the leaf is not in the tree with this head: the path does not reach it")
    if head is not None and head != document["head"]:
        raise ProofError(f"the head the proof reaches, {document['head']}, is not the head {head}")
    if through is not None and through != reached:
        raise ProofError(f"the proof ends at tick {reached}, not at tick {through}")
    return Verified(document["head"], head is not None, through is not None)


def verify_consistency_document(
    document: Mapping[str, Any],
    *,
    old_head: Optional[str] = None,
    new_head: Optional[str] = None,
    old_tick: Optional[int] = None,
    new_tick: Optional[int] = None,
) -> Verified:
    """Check a consistency document; with the heads and ticks of a reader's own, check each end.

    The ticks matter for the reason they do for an inclusion document: the sizes a proof is
    checked under are the document's own claim until a trusted tick is given for each end.
    """
    document = _closed(
        document,
        CONSISTENCY_FORMAT,
        ("cloneId", "oldTick", "newTick", "oldHead", "newHead", "path"),
    )
    first = _whole(document["oldTick"], "oldTick")
    last = _whole(document["newTick"], "newTick")
    old_root = _raw(document["oldHead"], "oldHead")
    new_root = _raw(document["newHead"], "newHead")
    path = _path(document)
    if first > last:
        raise ProofError("the old tick is after the new tick")
    if not tree.verify_consistency(first + 1, last + 1, old_root, new_root, path):
        raise ProofError(
            "the old head is not a prefix of the new head: the path does not join them"
        )
    if old_head is not None and old_head != document["oldHead"]:
        raise ProofError(f"{document['oldHead']} is not the old head {old_head}")
    if new_head is not None and new_head != document["newHead"]:
        raise ProofError(
            f"the head the proof reaches, {document['newHead']}, is not the head {new_head}"
        )
    if old_tick is not None and old_tick != first:
        raise ProofError(f"the old head is at tick {first}, not at tick {old_tick}")
    if new_tick is not None and new_tick != last:
        raise ProofError(f"the new head is at tick {last}, not at tick {new_tick}")
    return Verified(
        document["newHead"], new_head is not None, new_tick is not None, old_head is not None
    )


# -- the signed head ----------------------------------------------------------------------------------


def origin_of(clone_id: str) -> str:
    """The origin line and key name of a clone's checkpoints: its id, as a name without spaces."""
    if not _DIGEST.fullmatch(clone_id):
        raise ProofUsageError(
            f"{clone_id!r} is not a clone id (sha256: and 64 lowercase hex digits)"
        )
    return _ORIGIN_PREFIX + clone_id[len("sha256:") :]


def _check_name(name: str) -> str:
    """A key name of the signed-note format: not empty, no space of any kind, no plus sign."""
    if (
        not name
        or "+" in name
        or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in name)
    ):
        raise ProofUsageError(
            "a key name is not empty and holds no space, control character or plus sign"
        )
    return name


def key_id(name: str, public_key: bytes) -> bytes:
    """The 4 bytes that tell a signed note which key signed a line: SHA-256 of name, newline, type, key."""
    return bytes.fromhex(sha256_hex(name.encode("utf-8") + b"\n" + _ED25519 + public_key))[:4]


def verifier_key(name: str, public_key: bytes) -> str:
    """The note format's text for a public key: ``name+id+base64(type byte and key)``."""
    return f"{name}+{key_id(name, public_key).hex()}+" + base64.b64encode(
        _ED25519 + public_key
    ).decode("ascii")


def checkpoint_of(text: str) -> Checkpoint:
    """Read the body of a ``tlog-checkpoint``: origin, size, root and any extension lines."""
    if not text.endswith("\n"):
        raise ProofError("a checkpoint ends with a newline")
    lines = text[:-1].split("\n")
    if len(lines) < 3 or any(not line for line in lines):
        raise ProofError(
            "a checkpoint holds an origin, a size and a root, each on a line of its own"
        )
    origin, size, encoded = lines[0], lines[1], lines[2]
    if not _SIZE.fullmatch(size) or not size.isascii() or len(size) > 20:
        raise ProofError(
            "the size of a checkpoint is a whole number in digits, with no leading zero, below 2**64"
        )
    try:
        root = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ProofError("the root of a checkpoint is base64") from error
    if len(root) != 32 or base64.b64encode(root).decode("ascii") != encoded:
        raise ProofError("the root of a checkpoint is 32 bytes in padded base64")
    return Checkpoint(origin, int(size), root, tuple(lines[3:]))


def _note_text(text: str) -> bytes:
    for ch in text:
        if (ord(ch) < 0x20 and ch != "\n") or ord(ch) == 0x7F:
            raise ProofError("the text of a note has no control character but the newline")
    return text.encode("utf-8")


def signed_head(
    leaves: Sequence[bytes], clone_id: str, seed: bytes, *, origin: Optional[str] = None
) -> SignedHead:
    """The head over *leaves* as a checkpoint, signed with the Ed25519 key of *seed*.

    The origin is :func:`origin_of` the clone unless *origin* names another, and is the name the
    key signs under.
    """
    from flux_engine.concordance.record import Ed25519Signer

    name = _check_name(origin if origin is not None else origin_of(clone_id))
    root = tree.root(leaves)
    text = f"{name}\n{len(leaves)}\n{base64.b64encode(root).decode('ascii')}\n"
    signer = Ed25519Signer(private_key=seed, key_id=name)
    signature = base64.b64decode(signer.sign(text.encode("utf-8")))
    public = signer.public_key
    line = base64.b64encode(key_id(name, public) + signature).decode("ascii")
    note = f"{text}\n{_DASH}{name} {line}\n".encode("utf-8")
    return SignedHead(note, name, len(leaves), _digest(root), public, verifier_key(name, public))


def verify_note(note: bytes, name: str, public_key: bytes) -> str:
    """The text of *note*, when a line of it signed under *name* verifies with *public_key*.

    Lines of other keys are ignored, as the format says; a line of this name and key id whose
    signature does not verify refuses the note, and so does a note with no line of this key.
    """
    from flux_engine.api.agentic import ed25519_verifies

    if len(note) > MAX_BYTES:
        raise ProofError(f"a note is at most {MAX_BYTES} bytes")
    cut = note.rfind(b"\n\n")
    if cut < 0:
        raise ProofError("a note is its text, a blank line and its signature lines")
    try:
        text = _note_text(note[: cut + 1].decode("utf-8"))
        block = note[cut + 2 :].decode("utf-8")
    except UnicodeDecodeError as error:
        raise ProofError("a note is UTF-8") from error
    if not text.strip() or not block.endswith("\n"):
        raise ProofError("a note has text, and each signature line ends with a newline")
    expected = key_id(name, public_key)
    verified = False
    for line in block[:-1].split("\n"):
        if not line.startswith(_DASH):
            raise ProofError("a signature line starts with an em dash and a space")
        parts = line[len(_DASH) :].split(" ")
        if len(parts) != 2 or not parts[0]:
            raise ProofError("a signature line is a name and a signature, with one space between")
        try:
            blob = base64.b64decode(parts[1], validate=True)
        except (binascii.Error, ValueError) as error:
            raise ProofError("the signature of a line is base64") from error
        if len(blob) < 5 or base64.b64encode(blob).decode("ascii") != parts[1]:
            raise ProofError(
                "the signature of a line is a key id and a signature, in canonical base64"
            )
        if parts[0] != name or blob[:4] != expected:
            continue
        if verified:
            raise ProofError(
                f"the note has two signature lines of {name} with the key that was given"
            )
        if not ed25519_verifies([public_key], blob[4:], text):
            raise ProofError(f"the signature of {name} does not verify the text of the note")
        verified = True
    if not verified:
        raise ProofError(f"no line of the note is signed by {name} with the key that was given")
    return text.decode("utf-8")


def verify_signed_head(note: bytes, public_key: bytes, *, name: Optional[str] = None) -> Checkpoint:
    """The checkpoint a note holds, when the key signed it under its origin, or under *name* when given.

    With *name* the origin line of the checkpoint must be *name* too, so a reader who knows which log
    it is reading names the origin, and a checkpoint of another log, signed by the same key, is refused.
    Without it the note says for itself which origin it is, and the caller reports that origin.
    """
    first = note.split(b"\n", 1)[0].decode("utf-8", errors="replace")
    wanted = name if name is not None else first
    checkpoint = checkpoint_of(verify_note(note, wanted, public_key))
    if checkpoint.origin != wanted:
        raise ProofError(f"the checkpoint is of {checkpoint.origin}, not of {wanted}")
    return checkpoint
