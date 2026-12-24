# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The outcome store of a model-assisted clone (ADR 0044 sections 4 and 5).

Every model call ends in one outcome, and an outcome is written before any row rests on it. Two
things hold it:

* ``outcomes/`` in the clone directory is an artefact store of ADR 0040. Each outcome is one blob
  of its JSON record type: the bytes a server returned as received, or the typed record of a call
  that got no answer (a timeout, a transport error, a budget refusal). The store's own reader
  checks size and then digest, so a blob that changed on disk is refused.
* ``outcomes.ndjson`` maps each call's key to its outcome's descriptor, the model identity the
  server reported and the tokens requested and used. One canonical JSON object per line, in the
  order the calls were made.

The order is the guarantee. :meth:`OutcomeStore.record` writes the blob, syncs it, and only then
appends the index line and syncs that through the drive's cache: an index line exists only when its
blob does. A crash between the two leaves a blob no line names, which nothing reads and nothing
deletes. A crash inside the line leaves a part of a line, which a writer cuts when it opens the
index; a last line that reads as whole but lacks its line feed is refused, never cut, because a
committed leaf may bind its outcome. The rule is the entries log's (ADR 0043 section 6).

A key never becomes a path. Its identity is the SHA-256 of its canonical JSON, the index holds the
members and the digest, and the reader checks that they agree; blobs are named by their own
digest by the store.

The index is read under caps (:data:`MAX_INDEX_BYTES`, :data:`MAX_LINE_BYTES`), every line is held to
a closed set of members and to its canonical form, and a key that appears twice is refused: nothing
is asked again in this version, so an index that records a second answer for a key does not hold.
The index is not a bound document. Its trust rests on the head, which binds each outcome's digest
in its tick's leaf (ADR 0044 section 5).

The caller holds the clone directory's writer lock, as it does for every other write there.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple, Union

from flux_engine import safeio
from flux_engine.api.agentic import FLX_4119
from flux_engine.clone.calls import OUTCOMES_DIR as CORE_OUTCOMES_DIR
from flux_engine.clone.calls import OUTCOMES_INDEX
from flux_engine.clone.entries import append_line, cut_partial_line
from flux_engine.core.canonical import canonical_bytes, sha256_hex
from flux_engine.core.digest import DIGEST_PATTERN
from flux_engine.core.errors import FluxError
from flux_engine.store.blobs import read_blob, write_blob
from flux_engine.store.descriptor import Descriptor, parse_descriptor
from flux_engine.store.media import RECORD_JSON
from flux_engine_agentic.chat import _no_repeated_key
from flux_engine_agentic.client import KIND_TIMEOUT, KIND_TRANSPORT_ERROR
from flux_stats.privacy_statement import jcs_bytes

__all__ = [
    "INDEX_FILE",
    "KIND_ANSWER",
    "KIND_BUDGET_REFUSAL",
    "MAX_INDEX_BYTES",
    "MAX_LINE_BYTES",
    "MAX_OUTCOME_BYTES",
    "BUDGET_REASONS",
    "OUTCOMES_DIR",
    "CallKey",
    "OutcomeStore",
    "StoredOutcome",
    "budget_refusal_record",
    "parse_index",
]

#: The store of outcomes, a directory of the clone directory, and the index, a file there: the
#: core names both (:mod:`flux_engine.clone.calls`), since their presence marks the clone.
OUTCOMES_DIR = CORE_OUTCOMES_DIR
INDEX_FILE = OUTCOMES_INDEX

#: The kinds of outcome. The server's bytes are ``answer``; the next two are the client's typed
#: non-answers (:data:`flux_engine_agentic.client.KIND_TIMEOUT` and ``KIND_TRANSPORT_ERROR``); a
#: ``budgetRefusal`` is the runner's own record, made before a request exists.
KIND_ANSWER = "answer"
KIND_BUDGET_REFUSAL = "budgetRefusal"
_KINDS = (KIND_ANSWER, KIND_TIMEOUT, KIND_TRANSPORT_ERROR, KIND_BUDGET_REFUSAL)

#: The most bytes the index holds, and the most in one line. Past either it is refused.
MAX_INDEX_BYTES = 64 * 1024 * 1024
MAX_LINE_BYTES = 8192
#: The most bytes of one outcome: ADR 0040 section 5's cap on its record type, and the cap on what
#: the client reads of a reply.
MAX_OUTCOME_BYTES = 16 * 1024 * 1024

_MAX_SEED_PARTS = 16
_MAX_PART_CHARACTERS = 256
_MAX_PIN_CHARACTERS = 600
_MAX_MODEL_CHARACTERS = 512
_SAFE_INTEGER = 2**53

_LINE_KEYS = frozenset({"key", "keyDigest", "kind", "model", "outcome", "tokens"})
_KEY_KEYS = frozenset({"modelPin", "policyDigest", "promptDigest", "seedPath"})
_OUTCOME_KEYS = frozenset({"digest", "mediaType", "size"})
_TOKEN_KEYS = frozenset({"requested", "used"})

SeedPart = Union[str, int]


def _refuse(why: str) -> FluxError:
    return FluxError(FLX_4119, why)


def _is_int(value: object) -> bool:
    return type(value) is int and 0 <= value < _SAFE_INTEGER


def _printable(text: str, limit: int) -> bool:
    return 0 < len(text) <= limit and text.isprintable()


def _digest(value: object, what: str) -> str:
    if not isinstance(value, str) or DIGEST_PATTERN.fullmatch(value) is None:
        raise _refuse(f"{what} is sha256: and 64 lowercase hex digits")
    return value


@dataclass(frozen=True)
class CallKey:
    """What makes a call repeatable: ADR 0004's key, as ADR 0044 section 4 states it.

    ``seed_path`` is the call's seed path, strings and whole numbers; ``model_pin`` is the model
    the call asks for, ``local/<name>@<digest>`` of the model lock; ``prompt_digest`` is the
    digest of the chat request's bytes, which carry the state, the template, the schema, the model name,
    the token budget and the seed; ``policy_digest`` is the digest of the governing policy. A change
    to any is another key.
    """

    seed_path: Tuple[SeedPart, ...]
    model_pin: str
    prompt_digest: str
    policy_digest: str

    def __post_init__(self) -> None:
        path = self.seed_path
        if not isinstance(path, tuple) or not 1 <= len(path) <= _MAX_SEED_PARTS:
            raise _refuse(f"a seed path is 1 to {_MAX_SEED_PARTS} parts")
        for part in path:
            if isinstance(part, str):
                if not _printable(part, _MAX_PART_CHARACTERS):
                    raise _refuse(
                        f"a seed path part is printable text of 1 to {_MAX_PART_CHARACTERS} "
                        "characters"
                    )
            elif not _is_int(part):
                raise _refuse("a seed path part is text or a whole number below 2^53")
        if not isinstance(self.model_pin, str) or not (
            self.model_pin.isascii() and _printable(self.model_pin, _MAX_PIN_CHARACTERS)
        ):
            raise _refuse("a model pin is printable ASCII of 1 to 600 characters")
        _digest(self.prompt_digest, "a prompt digest")
        _digest(self.policy_digest, "a policy digest")

    def document(self) -> Dict[str, Any]:
        """The key as a JSON object, the members the leaf binds."""
        return {
            "modelPin": self.model_pin,
            "policyDigest": self.policy_digest,
            "promptDigest": self.prompt_digest,
            "seedPath": list(self.seed_path),
        }

    def digest(self) -> str:
        """The key's identity: ``sha256:`` and the hex of its canonical JSON."""
        return "sha256:" + sha256_hex(canonical_bytes(self.document()))

    @classmethod
    def from_document(cls, document: Any) -> "CallKey":
        """The key a document states, or ``FLX-4119`` when it is not a key."""
        if not isinstance(document, dict) or frozenset(document) != _KEY_KEYS:
            raise _refuse("a key holds exactly modelPin, policyDigest, promptDigest and seedPath")
        path = document["seedPath"]
        if not isinstance(path, list):
            raise _refuse("a key's seedPath is a list")
        return cls(
            seed_path=tuple(path),
            model_pin=document["modelPin"],
            prompt_digest=document["promptDigest"],
            policy_digest=document["policyDigest"],
        )


BUDGET_REASONS = ("TOKEN_BUDGET_EXCEEDED", "WINDOW_BUDGET_EXCEEDED")


def budget_refusal_record(reason: str) -> bytes:
    """The typed record of a call a budget refused: its kind and the gate's reason code, no more."""
    if reason not in BUDGET_REASONS:
        raise _refuse(f"a budget refusal's reason is one of {', '.join(BUDGET_REASONS)}")
    return jcs_bytes({"kind": KIND_BUDGET_REFUSAL, "reason": reason})


@dataclass(frozen=True)
class StoredOutcome:
    """One line of the index: a call's key, the kind of its outcome and where its bytes are.

    ``model`` is the identity the server reported, the server's own claim, or ``None`` for an
    outcome that holds no answer. ``requested`` is the call's token budget; ``used`` the
    completion tokens the server reported, or ``None``.
    """

    key: CallKey
    kind: str
    descriptor: Descriptor
    model: Optional[str]
    requested: int
    used: Optional[int]

    def __post_init__(self) -> None:
        if self.kind not in _KINDS:
            raise _refuse(f"an outcome's kind is one of {', '.join(_KINDS)}")
        if self.descriptor.media_type != RECORD_JSON:
            raise _refuse("an outcome is a blob of the JSON record type")
        if not 0 <= self.descriptor.size <= MAX_OUTCOME_BYTES:
            raise _refuse(f"an outcome is at most {MAX_OUTCOME_BYTES} bytes")
        if self.model is not None and (
            not isinstance(self.model, str) or not _printable(self.model, _MAX_MODEL_CHARACTERS)
        ):
            raise _refuse("a reported model identity is printable text of 1 to 512 characters")
        if (self.kind == KIND_ANSWER) != (self.model is not None):
            raise _refuse("a model identity is held by an answer and by nothing else")
        if not _is_int(self.requested) or not 1 <= self.requested <= 65536:
            raise _refuse("the tokens requested are a whole number from 1 to 65536")
        if self.used is not None and not _is_int(self.used):
            raise _refuse("the tokens used are a whole number or none")

    @property
    def key_digest(self) -> str:
        return self.key.digest()

    @property
    def charged(self) -> int:
        """The tokens this call counts against its window: what it requested, 0 when it never ran."""
        return 0 if self.kind == KIND_BUDGET_REFUSAL else self.requested

    def document(self) -> Dict[str, Any]:
        return {
            "key": self.key.document(),
            "keyDigest": self.key_digest,
            "kind": self.kind,
            "model": self.model,
            "outcome": {
                "digest": self.descriptor.digest,
                "mediaType": self.descriptor.media_type,
                "size": self.descriptor.size,
            },
            "tokens": {"requested": self.requested, "used": self.used},
        }

    def line(self) -> bytes:
        """The line, canonical JSON without its line feed."""
        return jcs_bytes(self.document())

    @classmethod
    def from_line(cls, line: bytes) -> "StoredOutcome":
        """The outcome a line states, or ``FLX-4119``: closed members, canonical form, agreeing digests."""
        if len(line) > MAX_LINE_BYTES:
            raise _refuse(f"a line of the outcome index is above {MAX_LINE_BYTES} bytes")
        document = _load(line)
        if not isinstance(document, dict) or frozenset(document) != _LINE_KEYS:
            raise _refuse(
                "a line of the outcome index holds exactly the members its format defines"
            )
        outcome, tokens = document["outcome"], document["tokens"]
        if not isinstance(outcome, dict) or frozenset(outcome) != _OUTCOME_KEYS:
            raise _refuse("an outcome's descriptor holds exactly digest, mediaType and size")
        if not isinstance(tokens, dict) or frozenset(tokens) != _TOKEN_KEYS:
            raise _refuse("tokens holds exactly requested and used")
        size = outcome["size"]
        if not _is_int(size):
            raise _refuse("an outcome's size is a whole number")
        try:
            descriptor = parse_descriptor(
                {"mediaType": outcome["mediaType"], "digest": outcome["digest"], "size": size}
            )
        except FluxError:
            raise _refuse("an outcome's descriptor is not one the store reads") from None
        stored = cls(
            key=CallKey.from_document(document["key"]),
            kind=document["kind"],
            descriptor=descriptor,
            model=document["model"],
            requested=tokens["requested"],
            used=tokens["used"],
        )
        if document["keyDigest"] != stored.key_digest:
            raise _refuse("a line's key digest is not the digest of its key")
        if stored.line() != line:
            raise _refuse("a line of the outcome index is not in canonical form")
        return stored


def _refuse_number(text: str) -> Any:
    raise ValueError("a number that is not a whole number")


def _load(line: bytes) -> Any:
    try:
        return json.loads(
            line.decode("utf-8"),
            object_pairs_hook=_no_repeated_key,
            parse_float=_refuse_number,
            parse_constant=_refuse_number,
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _refuse("a line of the outcome index is not JSON this format reads") from None


class OutcomeStore:
    """The outcomes of one clone: the index in memory, the blobs on disk.

    Open one with :meth:`open`. A reader (``writer=False``) never writes; a writer cuts a part of a
    line a crash left and may :meth:`record`. The caller holds the clone directory's writer lock.
    """

    def __init__(self, clone_dir: Path, outcomes: List[StoredOutcome], writer: bool) -> None:
        self._dir = clone_dir
        self._outcomes = outcomes
        self._by_key: Dict[str, StoredOutcome] = {item.key_digest: item for item in outcomes}
        self._writer = writer

    @property
    def root(self) -> Path:
        """The artefact store of the outcomes' blobs."""
        return self._dir / OUTCOMES_DIR

    @property
    def index_path(self) -> Path:
        return self._dir / INDEX_FILE

    @classmethod
    def open(cls, clone_dir: Union[str, "os.PathLike[str]"], *, writer: bool) -> "OutcomeStore":
        """The store of *clone_dir*, with its index read; empty when the clone has none yet."""
        directory = Path(clone_dir)
        index = directory / INDEX_FILE
        if writer:
            _trim_partial_line(index)
        outcomes = _read_index(index)
        return cls(directory, outcomes, writer)

    def __len__(self) -> int:
        return len(self._outcomes)

    def outcomes(self) -> Tuple[StoredOutcome, ...]:
        """Every outcome, in the order the index holds them."""
        return tuple(self._outcomes)

    def __iter__(self) -> Iterator[StoredOutcome]:
        return iter(self._outcomes)

    def get(self, key: CallKey) -> Optional[StoredOutcome]:
        """The outcome stored for *key*, or ``None``."""
        return self._by_key.get(key.digest())

    def read(self, stored: StoredOutcome) -> bytes:
        """The bytes of *stored*, read by the store's reader: size, then digest."""
        return read_blob(self.root, stored.descriptor)

    def retain(self, keys: Sequence[str]) -> None:
        """Keep only the outcomes whose key digests are *keys*, in the index's order; the rest are cut.

        The index is rewritten whole, atomically and synced. A digest the index does not hold is
        refused. The blobs stay: the store deletes nothing.
        """
        if not self._writer:
            raise _refuse("an outcome index is cut through a writer handle")
        wanted = set(keys)
        if not wanted <= self._by_key.keys():
            raise _refuse("the index does not hold an outcome that is to be kept")
        kept = [item for item in self._outcomes if item.key_digest in wanted]
        if len(kept) == len(self._outcomes):
            return
        safeio.write_bytes_atomic(
            self.index_path, b"".join(item.line() + b"\n" for item in kept), to_drive=True
        )
        self._outcomes = kept
        self._by_key = {item.key_digest: item for item in kept}

    def record(
        self,
        key: CallKey,
        kind: str,
        body: bytes,
        *,
        model: Optional[str],
        requested: int,
        used: Optional[int],
    ) -> StoredOutcome:
        """Store *body* as the outcome of *key*, synced to the drive, and return its index line's record.

        The blob is written and synced, then the line is appended and synced. A key already stored
        is refused: nothing is asked twice. Nothing is returned before both are on the drive.
        """
        if not self._writer:
            raise _refuse("an outcome is recorded through a writer handle")
        if key.digest() in self._by_key:
            raise _refuse("an outcome is already stored for this call, and nothing is asked twice")
        if not isinstance(body, (bytes, bytearray)) or len(body) > MAX_OUTCOME_BYTES:
            raise _refuse(f"an outcome is bytes, at most {MAX_OUTCOME_BYTES}")
        try:
            held = self.index_path.stat().st_size
        except FileNotFoundError:
            held = 0
        if held + MAX_LINE_BYTES > MAX_INDEX_BYTES:
            raise _refuse(f"the outcome index would pass {MAX_INDEX_BYTES} bytes")
        descriptor = write_blob(self.root, RECORD_JSON, bytes(body))
        stored = StoredOutcome(key, kind, descriptor, model, requested, used)
        line = stored.line()
        if len(line) > MAX_LINE_BYTES:
            raise _refuse(f"a line of the outcome index is above {MAX_LINE_BYTES} bytes")
        append_line(self.index_path, line)
        self._outcomes.append(stored)
        self._by_key[stored.key_digest] = stored
        return stored


def _read_index(path: Path) -> List[StoredOutcome]:
    try:
        data = safeio.read_bytes_nofollow(path, MAX_INDEX_BYTES + 1)
    except FileNotFoundError:
        return []
    except OSError as error:
        raise _refuse(f"the outcome index cannot be read: {type(error).__name__}") from None
    return parse_index(data)


def parse_index(data: bytes) -> List[StoredOutcome]:
    """The outcomes the bytes of an index hold, in its order, or ``FLX-4119``."""
    if len(data) > MAX_INDEX_BYTES:
        raise _refuse(f"the outcome index is above {MAX_INDEX_BYTES} bytes")
    lines = data.split(b"\n")
    tail = lines.pop()  # a part of a line after the last line feed is not a line ...
    if tail and _reads_whole(tail):
        # ... but one that reads whole is an outcome a leaf may bind: refused, as a writer refuses it.
        raise _refuse("the last outcome of the index has no line feed after it")
    found: List[StoredOutcome] = []
    seen: Dict[str, int] = {}
    for number, line in enumerate(lines, start=1):
        stored = StoredOutcome.from_line(line)
        if stored.key_digest in seen:
            raise _refuse(
                f"line {number} of the outcome index records a call that line "
                f"{seen[stored.key_digest]} records: nothing is asked twice"
            )
        seen[stored.key_digest] = number
        found.append(stored)
    return found


def _reads_whole(line: bytes) -> bool:
    try:
        StoredOutcome.from_line(line)
    except FluxError:
        return False
    return True


_TRIM_REFUSALS = {
    "size": f"the outcome index is above {MAX_INDEX_BYTES} bytes",
    "unterminated": "the last outcome of the index has no line feed after it",
    "irregular": "the outcome index is not a regular file",
}


def _trim_partial_line(path: Path) -> bool:
    """Cut a part of a line a crash left at the end of the index; whether it cut.

    The entries log's rule (:func:`flux_engine.clone.entries.cut_partial_line`): only a part that is
    not a whole outcome line is cut, and a last line that reads whole but lacks its line feed is
    refused, since a leaf may bind it.
    """
    try:
        return cut_partial_line(
            path,
            limit=MAX_INDEX_BYTES,
            reads_whole=_reads_whole,
            refuse=lambda why: _refuse(_TRIM_REFUSALS[why]),
        )
    except OSError as error:  # a link, a pipe or a directory too: the unsafe-file refusal is one
        raise _refuse(f"the outcome index cannot be read: {type(error).__name__}") from None
