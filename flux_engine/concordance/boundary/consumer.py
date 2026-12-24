# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The consumer's side of the fidelity check: a published state document, checked before use.

A consumer that holds the owner's state document (ADR 0048, format 1-1-0) and not the owner's
records compares its synthetic rows with the document's ``S``. Before anything is compared, the
document is read strictly (:func:`~flux_engine.concordance.boundary.state_document.read_state_document`)
and then checked against the consumer's own declarations, here:

* format 1-1-0, the one that carries ``C1`` (a 1-0-0 document cannot fill a record);
* the table is the one the consumer's emit declares, and ``G`` is the one it recomputes from its
  own contract and fidelity block (``FLX-5011`` otherwise: the statistic was formed under other
  declarations);
* the record count is inside ``records``; ``S`` holds exactly the block's properties, each of its
  kind, each group spelled as its one definition spells it and holding at least the records the
  block asks of a group; ``C1`` names exactly the block's columns, each over ``records.max``
  leaves.

What it cannot check it does not pretend to: ``C2`` commits to ``S`` under a blinding value that
never leaves the owner, so whether ``S`` is the statistic of real records is the owner's word, and
the document's time is the owner's claim. The owner's signature, checked against a key the
consumer was handed (never one the document names), attributes the document to that key;
:class:`ConsumerLedger` then remembers, per owner key and table, the latest state seen, so an
older document of the same owner is refused, and two documents for one state are refused. The
step that accepted a document remembers it: ``verify`` once its verdict passed, ``ship`` once it
accepted every emit and every grade check passed.

Every refusal is ``FLX-5046`` (``FLX-5011`` for ``G``) and names the document and the place,
never a value.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Dict, FrozenSet, Iterator, List, Mapping, Optional, Sequence, Tuple, Union

try:  # pragma: no cover - the POSIX branch is the one CI and every target run take
    import fcntl
except ImportError:  # pragma: no cover - Windows has no advisory file lock here
    fcntl = None  # type: ignore[assignment]

from flux_engine.concordance.boundary.state_document import (
    STATE_DOCUMENT_SCHEMA_URL,
    StateDocument,
    owner_key_id,
    shown_text,
)
from flux_engine.concordance.boundary.statistic import DerivedStatistic, PropertyStatistic
from flux_engine.concordance.boundary.vault import BOUNDARY_DIRNAME
from flux_engine.concordance.compiler import CompiledFidelity
from flux_engine.concordance.errors import FLX_5011, FLX_5046
from flux_engine.concordance.predicate import ColumnKind, PropertyKind
from flux_engine.core.clock import parse_rfc3339_ms
from flux_engine.core.errors import FluxError
from flux_engine.safeio import read_bytes_nofollow, require_real_directory, write_bytes_atomic
from flux_stats.fidelity import definition_for_property
from flux_stats.registry import read_group

__all__ = [
    "CLOCK_SKEW_ALLOWANCE_MS",
    "CONSUMER_LEDGER_FILENAME",
    "ConsumerLedger",
    "DocumentState",
    "OwnerAttestation",
    "check_owner_signature",
    "state_from_document",
]

#: Where a consumer keeps what it has seen, beside the owner's vault under ``<state_dir>/boundary/``.
CONSUMER_LEDGER_FILENAME = "consumer.json"
_LEDGER_LOCK_FILENAME = ".consumer.lock"
_LEDGER_VERSION = 1
#: The most a ledger file may hold: it grows by one short entry per owner key and table.
_LEDGER_MAX_BYTES = 16 * 1024 * 1024
#: The largest ``stateOrdinal`` a document holds (2**53 - 1): a ledger that names a larger one was
#: not written here.
_MOST_ORDINAL = 9_007_199_254_740_991

#: How far ahead of this host's clock a document's time may be before the document is refused as
#: dated in the future: the owner's clock and the consumer's are two clocks, and five minutes
#: covers the drift of hosts that keep time at all without letting a document be dated a day ahead.
CLOCK_SKEW_ALLOWANCE_MS = 5 * 60 * 1000

#: The encodings of the points of edwards25519 whose order divides 8, the sign bit cleared, two of
#: them (p and p + 1) in a second spelling a decoder may take. No owner has such a key.
_SMALL_ORDER_KEYS = frozenset(
    bytes.fromhex(encoding)
    for encoding in (
        "0000000000000000000000000000000000000000000000000000000000000000",
        "0100000000000000000000000000000000000000000000000000000000000000",
        "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05",
        "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a",
        "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
        "edffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
        "eeffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
    )
)


def _has_small_order(public_key: bytes) -> bool:
    """Whether the 32 raw bytes of an ed25519 public key encode a point of small order."""
    return public_key[:31] + bytes([public_key[31] & 0x7F]) in _SMALL_ORDER_KEYS


def _refuse(where: str, why: str) -> FluxError:
    return FluxError(FLX_5046, f"{where} {why}")


@dataclass(frozen=True)
class OwnerAttestation:
    """Who the consumer found the document was signed by, or that it was not checked.

    ``key_id`` names the trusted key the signature verified against; ``None`` means no key was
    given, so the document is attributed to nobody, whether or not it carries a signature.
    ``signed`` is whether it carries one, which only the sentences for a person say.
    """

    key_id: Optional[str] = None
    public_key: Optional[bytes] = None
    signed: bool = False

    def to_document(self) -> Union[str, Dict[str, str]]:
        """``"none"``, or the key the signature verified against (its name and its public half)."""
        if self.key_id is None or self.public_key is None:
            return "none"
        return {"keyId": self.key_id, "publicKey": self.public_key.hex()}

    def describe(self) -> str:
        """The document in a sentence for a person: the owner's only when a trusted key signed it."""
        if self.key_id is not None:
            return f"the owner's state document, signed by the trusted owner key {self.key_id}"
        why = (
            "its signature was not checked, because no owner key was given"
            if self.signed
            else "it carries no signature"
        )
        return f"a state document attributed to nobody: {why}"

    def whose_word(self) -> str:
        """Whose word the document's statistic and time are, which no check here can go behind."""
        return "the owner's word" if self.key_id is not None else "the word of whoever wrote it"


@dataclass(frozen=True)
class DocumentState:
    """A state document a consumer read and checked: what the verifier and the gate read of it.

    It carries what :class:`~flux_engine.concordance.boundary.slice.CommittedState` carries for
    the verifier and the gate (``exposeId``, ordinal, ``G``, ``C2``, ``S``, the record count and the
    time), plus what binds the record to the bytes checked. It holds no record and no blinding
    value, because the document has none.
    """

    expose_id: str
    ordinal: int
    g: str
    c2: str
    statistic: DerivedStatistic
    record_count: int
    committed_at: str
    committed_at_ms: int
    c1: Tuple[Mapping[str, Any], ...]
    slice_digest: str
    document_digest: str
    attestation: OwnerAttestation

    def c1_documents(self) -> List[Dict[str, Any]]:
        """``C1`` as the document wrote it, a fresh copy."""
        return [dict(entry) for entry in self.c1]


def _refuse_old_format(document: StateDocument, where: str) -> None:
    """Refuse a document of format 1-0-0: it carries no ``C1``, so it cannot fill a record."""
    if document.schema_url != STATE_DOCUMENT_SCHEMA_URL or not document.carries_c1:
        raise _refuse(
            where,
            "is of format 1-0-0, which carries no column commitments; write it again with this "
            "version's fluxsim boundary commit",
        )


def check_owner_signature(
    document: StateDocument, trusted_key: bytes, *, where: str
) -> OwnerAttestation:
    """The attestation of *document* by *trusted_key*, or ``FLX-5046``.

    *trusted_key* is the owner's 32-byte raw ed25519 public key as the consumer was handed it; one
    of small order identifies no owner and is refused. The
    document must be of format 1-1-0 and carry a signature that names this key
    (:func:`~flux_engine.concordance.boundary.state_document.owner_key_id`) and verifies against it
    over :func:`~flux_engine.concordance.boundary.state_document.state_signing_payload`. The
    signature member is not part of what it signs, so it is held to one form: this key's name here,
    canonical base64 when the document is read. A copy that named another key, or spelled the
    signature another way, would verify as well and be another document by its digest. The key the
    document names is never used to check anything.
    """
    if len(trusted_key) != 32:
        raise _refuse(where, "was to be checked against an owner key that is not 32 raw bytes")
    if _has_small_order(trusted_key):
        raise _refuse(
            where,
            "was to be checked against an owner key of small order, which identifies no owner",
        )
    _refuse_old_format(document, where)
    signature = document.signature
    if signature is None:
        raise _refuse(where, "carries no owner signature, and an owner key was given to check it")
    expected = owner_key_id(trusted_key)
    if signature["keyId"] != expected:
        raise _refuse(where, "is signed by another key than the owner key given")
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    failure: Optional[str] = None
    try:
        raw = base64.b64decode(signature["sig"], validate=True)
        Ed25519PublicKey.from_public_bytes(trusted_key).verify(raw, document.signed_payload)
    except (InvalidSignature, ValueError):
        failure = "carries an owner signature that does not verify against the owner key given"
    if failure is not None:
        raise _refuse(where, failure)
    return OwnerAttestation(key_id=expected, public_key=bytes(trusted_key), signed=True)


def state_from_document(
    document: StateDocument,
    compiled: CompiledFidelity,
    *,
    where: str,
    attestation: OwnerAttestation = OwnerAttestation(),
) -> DocumentState:
    """Check *document* against the consumer's own *compiled* block, or refuse it.

    ``FLX-5011`` when ``G`` is not the recomputed one; ``FLX-5046`` for everything else this
    module's docstring lists. The checks run before any comparison, so a document that fails one
    never reaches the verifier.
    """
    _refuse_old_format(document, where)
    block = compiled.block
    if document.expose_id != block.expose_id:
        raise _refuse(where, "answers for another table at state.exposeId")
    if document.g != compiled.g.value:
        raise FluxError(
            FLX_5011,
            f"{where} was formed under other declarations than this run's (state.G); "
            "ask the owner for a state formed under the declarations this run was planned with",
        )
    count = document.record_count
    if not block.records.minimum <= count <= block.records.maximum:
        raise _refuse(
            where, "holds a record count outside the declared records at state.recordCount"
        )
    listed = document.to_document()
    statistic = _statistic(listed["S"], compiled, count, where)
    c1 = _column_commitments(listed["C1"], compiled, where)
    if document.slice_digest is None:
        raise _refuse(where, "has no slice digest at state.slice.digest")
    return DocumentState(
        expose_id=document.expose_id,
        ordinal=document.ordinal,
        g=document.g,
        c2=document.c2,
        statistic=statistic,
        record_count=count,
        committed_at=document.committed_at,
        committed_at_ms=parse_rfc3339_ms(document.committed_at),
        c1=c1,
        slice_digest=document.slice_digest,
        document_digest=document.document_digest,
        attestation=attestation,
    )


def _statistic(
    listed: Mapping[str, Any], compiled: CompiledFidelity, count: int, where: str
) -> DerivedStatistic:
    """``S`` read back into the verifier's form, property by property, against the block."""
    block = compiled.block
    expected = {
        entry.property_id: entry
        for entry in compiled.properties
        # A committed state does not hold a rank correlation (ADR 0035 decision 7).
        if entry.declaration.kind is not PropertyKind.RANK_CORRELATION
    }
    properties: Dict[str, PropertyStatistic] = {}
    entries = listed["properties"]
    for index, entry in enumerate(entries):
        place = f"state.S.properties[{index}]"
        if not isinstance(entry, dict) or set(entry) != {"propertyId", "property", "n", "groups"}:
            raise _refuse(where, f"has a property that is not spelled as a statistic at {place}")
        property_id = entry["propertyId"]
        compiled_property = expected.get(property_id) if isinstance(property_id, str) else None
        if compiled_property is None or property_id in properties:
            raise _refuse(
                where, f"has a property the declarations do not name, or one twice, at {place}"
            )
        declaration = compiled_property.declaration
        if entry["property"] != declaration.kind.value:
            raise _refuse(where, f"has a property of another kind than the declared one at {place}")
        if entry["n"] != count or isinstance(entry["n"], bool):
            raise _refuse(where, f"has a property over another record count at {place}.n")
        groups = entry["groups"]
        if not isinstance(groups, list) or not groups:
            raise _refuse(where, f"has a property with no group at {place}.groups")
        definition = definition_for_property(declaration)
        floor = block.records.minimum if declaration.grouped else 1
        read: List[Any] = []
        for number, group in enumerate(groups):
            group_place = f"{place}.groups[{number}]"
            failure: Optional[str] = None
            try:
                group_statistic = read_group(definition, group, group_place)
            except FluxError:
                failure = f"has a group not spelled as its statistic spells it at {group_place}"
            if failure is not None:
                raise _refuse(where, failure)
            if not floor <= group_statistic.k <= count:
                raise _refuse(
                    where, f"has a group outside the records a group may hold at {group_place}.k"
                )
            read.append(group_statistic)
        keys = [group.group for group in read]
        if len(set(keys)) != len(keys):
            raise _refuse(where, f"has a group twice at {place}.groups")
        _refuse_undeclared_levels(declaration, read, block, where, place)
        if not declaration.grouped and len(read) != 1:
            raise _refuse(where, f"has more than one group for an ungrouped property at {place}")
        properties[property_id] = PropertyStatistic(
            property_id=property_id,
            kind=declaration.kind,
            n=count,
            groups=tuple(read),
            binned=definition.binned,
        )
    missing = sorted(set(expected) - set(properties))
    if missing:
        raise _refuse(where, f"has no statistic for {len(missing)} declared properties at state.S")
    statistic = DerivedStatistic(
        expose_id=block.expose_id,
        record_count=count,
        properties=MappingProxyType(dict(sorted(properties.items()))),
    )
    # The statistic read back spells the statistic the owner wrote, member for member.
    if statistic.to_document() != dict(listed):
        raise _refuse(where, "has a statistic that is not in its one canonical spelling at state.S")
    return statistic


def _refuse_undeclared_levels(
    declaration: Any, groups: Sequence[Any], block: Any, where: str, place: str
) -> None:
    """Refuse a level that a column with a declared support does not declare, as the owner's side does.

    The owner's records hold only the declared levels of such a column (a record that holds another
    is refused before a state is formed from it), so a document whose groups, or whose support,
    name another level was not formed from them. The refusal names the place, never the level.
    """
    by_group = _declared_levels(block.columns.get(declaration.group_by))
    if by_group is not None and any(group.group not in by_group for group in groups):
        raise _refuse(where, f"has a group the declarations do not name at {place}.groups")
    if declaration.kind is PropertyKind.SUPPORT and declaration.columns:
        levels = _declared_levels(block.columns.get(declaration.columns[0]))
        if levels is not None and any(not set(group.support) <= levels for group in groups):
            raise _refuse(where, f"has a level the declarations do not name at {place}.groups")


def _declared_levels(column: Any) -> Optional[FrozenSet[str]]:
    """The levels a column declares, or ``None`` for a column that declares none (read as it is)."""
    if column is None or column.kind is not ColumnKind.SUPPORT or not column.support_values:
        return None
    return frozenset(column.support_values)


def _column_commitments(
    listed: Any, compiled: CompiledFidelity, where: str
) -> Tuple[Mapping[str, Any], ...]:
    """``C1`` as written, once it names exactly the block's columns, each over ``records.max``."""
    block = compiled.block
    columns = [entry["column"] for entry in listed]
    if columns != sorted(block.columns):
        raise _refuse(where, "commits to other columns than the declared ones at state.C1")
    for index, entry in enumerate(listed):
        if entry["leafCount"] != block.records.maximum:
            raise _refuse(
                where,
                f"commits to a column over another leaf count than records.max at state.C1[{index}]",
            )
    return tuple(MappingProxyType(dict(entry)) for entry in listed)


# ---------------------------------------------------------------------------
# What a consumer has seen
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConsumerLedger:
    """What one consumer's state directory remembers of the documents it checked.

    Per owner key and table: the latest ``stateOrdinal`` seen and the digest of the document that
    carried it. A document of a lower ordinal is refused (a replay of an older state), and a
    document of the same ordinal with another digest is refused (two documents for one state).
    Only a document whose signature verified against a trusted key is remembered: one checked
    against no key is attributed to nobody, and an ordinal in it attests to nothing.

    The owner's ``maxChecksPerState`` does not apply to a consumer: the document discloses ``S`` in
    full, so a check asks the owner nothing, and no count is kept here.

    The file is ``0600`` in the ``0700`` boundary directory, read and rewritten whole under an
    exclusive lock, and moved into place, as the owner's vault is.
    """

    directory: Path

    @classmethod
    def for_state_dir(cls, state_dir: Union[str, Path]) -> "ConsumerLedger":
        """The ledger of the state directory a stage was given."""
        return cls(directory=Path(state_dir) / BOUNDARY_DIRNAME)

    @property
    def path(self) -> Path:
        """The file the ledger lives in."""
        return self.directory / CONSUMER_LEDGER_FILENAME

    def __repr__(self) -> str:
        """Name the directory, never what it holds."""
        return f"ConsumerLedger(directory={str(self.directory)!r})"

    def refuse_stale(self, state: DocumentState, *, where: str) -> None:
        """Refuse *state* if this directory saw a later state of its owner, or another document for it.

        Reads only: what was seen is remembered by :meth:`remember`, once the ``verify`` or ``ship`` that
        checked the document accepted it. A document attributed to nobody is never refused here.
        """
        key = state.attestation.key_id
        if key is None:
            return
        for entry in self._read()["owners"]:
            if entry["ownerKey"] == key and entry["exposeId"] == state.expose_id:
                _refuse_against(entry, state, where)

    def remember(self, state: DocumentState, *, where: str) -> None:
        """Remember *state* as the latest of its owner and table, once a ``verify`` or ``ship`` accepted it.

        Checked again under the lock, so a later state remembered by a concurrent check in the
        meantime still refuses this one. A document attributed to nobody is not remembered: an
        ordinal whose signature nobody checked attests to nothing.
        """
        key = state.attestation.key_id
        if key is None:
            return
        with self._exclusive():
            ledger = self._read()
            for entry in ledger["owners"]:
                if entry["ownerKey"] != key or entry["exposeId"] != state.expose_id:
                    continue
                _refuse_against(entry, state, where)
                seen = (entry["stateOrdinal"], entry["G"], entry["documentDigest"])
                if seen == (state.ordinal, state.g, state.document_digest):
                    return
                entry["stateOrdinal"] = state.ordinal
                entry["G"] = state.g
                entry["documentDigest"] = state.document_digest
                self._write(ledger)
                return
            ledger["owners"].append(
                {
                    "ownerKey": key,
                    "exposeId": state.expose_id,
                    "stateOrdinal": state.ordinal,
                    "G": state.g,
                    "documentDigest": state.document_digest,
                }
            )
            self._write(ledger)

    def _read(self) -> Dict[str, Any]:
        require_real_directory(self.directory)
        if not os.path.lexists(self.path):
            return {"ledgerVersion": _LEDGER_VERSION, "owners": []}
        failure: Optional[str] = None
        document: Any = None
        try:
            data = read_bytes_nofollow(self.path, limit=_LEDGER_MAX_BYTES + 1)
            if len(data) > _LEDGER_MAX_BYTES:
                failure = f"is larger than {_LEDGER_MAX_BYTES} bytes"
            else:
                document = json.loads(data.decode("utf-8"))
        except OSError as error:
            failure = f"could not be read: {error.strerror or 'an error'}"
        except (ValueError, RecursionError):
            # Not JSON, not UTF-8 (both ValueErrors), nested past the interpreter's stack, or an
            # integer longer than the interpreter reads.
            failure = "is not JSON"
        if failure is None and not _ledger_shape(document):
            failure = "is not a consumer ledger of the version this build reads"
        if failure is not None:
            raise _refuse(f"the consumer ledger at {shown_text(str(self.path))}", failure)
        ledger: Dict[str, Any] = document
        return ledger

    def _write(self, ledger: Mapping[str, Any]) -> None:
        body = json.dumps(ledger, indent=2, sort_keys=True) + "\n"
        self._ensure_directory()
        failure: Optional[str] = None
        try:
            # Staged beside it and moved into place, readable by the owner of the state directory
            # only, and flushed through the drive's cache: what a later check is held to.
            write_bytes_atomic(self.path, body.encode("utf-8"), to_drive=True, mode=0o600)
        except OSError as error:
            failure = f"could not be written: {error.strerror or 'an error'}"
        if failure is not None:
            raise _refuse(f"the consumer ledger at {shown_text(str(self.path))}", failure)

    def _ensure_directory(self) -> None:
        failure: Optional[str] = None
        try:
            require_real_directory(self.directory, create=True)
            os.chmod(self.directory, 0o700)
        except OSError as error:
            failure = f"could not be opened: {error.strerror or 'an error'}"
        if failure is not None:
            raise _refuse(f"the boundary directory at {shown_text(str(self.directory))}", failure)

    @contextlib.contextmanager
    def _exclusive(self) -> Iterator[None]:
        """An exclusive advisory lock, so two checks at once never lose each other's entries."""
        if fcntl is None:  # pragma: no cover - no POSIX advisory lock available
            yield
            return
        self._ensure_directory()
        lock = self.directory / _LEDGER_LOCK_FILENAME
        try:
            descriptor = os.open(
                str(lock), os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600
            )
        except OSError as error:
            raise _refuse(
                f"the consumer ledger lock at {shown_text(str(lock))}",
                f"could not be opened ({error.strerror}); a link at that name is refused",
            ) from None
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise _refuse(
                    f"the consumer ledger lock at {shown_text(str(lock))}", "is not a regular file"
                )
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            os.close(descriptor)


def _refuse_against(entry: Mapping[str, Any], state: DocumentState, where: str) -> None:
    """Refuse *state* against what was seen of its owner and table: an older state, or a second document.

    A second document for one state is one under the same declarations (``G``). The owner's vault
    gives one record set one ordinal whatever it is declared under, so the same records written
    again under changed declarations are the same state under another ``G``: a new statistic, not
    a second word on the old one.
    """
    if state.ordinal < entry["stateOrdinal"]:
        raise _refuse(
            where,
            f"is state {state.ordinal}, and this state directory has already seen state "
            f"{entry['stateOrdinal']} of the same table signed by the same key",
        )
    if (
        state.ordinal == entry["stateOrdinal"]
        and state.g == entry["G"]
        and entry["documentDigest"] != state.document_digest
    ):
        raise _refuse(
            where,
            f"is another document for state {state.ordinal}, which this state directory has "
            "already seen signed by the same key",
        )


def _ledger_shape(document: Any) -> bool:
    """Whether *document* is a ledger of this version, every entry of the expected shape."""
    if not isinstance(document, dict) or document.get("ledgerVersion") != _LEDGER_VERSION:
        return False
    if set(document) != {"ledgerVersion", "owners"}:
        return False
    owners = document["owners"]
    if not isinstance(owners, list):
        return False
    for entry in owners:
        if not isinstance(entry, dict) or set(entry) != {
            "ownerKey",
            "exposeId",
            "stateOrdinal",
            "G",
            "documentDigest",
        }:
            return False
        ordinal = entry["stateOrdinal"]
        if not isinstance(ordinal, int) or isinstance(ordinal, bool):
            return False
        if not 1 <= ordinal <= _MOST_ORDINAL:
            return False
        if not all(
            isinstance(entry[key], str) for key in ("ownerKey", "exposeId", "G", "documentDigest")
        ):
            return False
    return True
