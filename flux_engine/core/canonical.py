# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The one canonicaliser: NFC -> key coercion -> JCS -> sha256.

Implements KERNEL-SPEC §2.1-§2.2 and the masking rule of §2.4. This
module is the ONLY place in flux_engine allowed to import ``rfc8785``
(import-linter contract "only core.canonical may import rfc8785" in
pyproject.toml) and, by the same rule of one-place-to-get-right, the only
place that imports ``hashlib`` -- KERNEL-SPEC §2's heading names this
module for both. Every digest in the engine routes through
:func:`sha256_hex` or :func:`sha256_hex_chunks`, over the bytes
:func:`canonical_bytes` gives when it is a document's, so a FLUX bundle and
its engine agree on one digest, not two. Two kinds of hash are not digests in
this sense: a keyed one (HMAC-SHA-256), formed where it is used with the
standard library's ``hmac``, and the one a signature check takes inside its
own library.

The pipeline, in order (KERNEL-SPEC §2.1):

1. recursive NFC normalisation of every ``str`` value **and every key**;
2. coercion of non-``str`` mapping keys to ``str`` (``True`` -> ``"true"``,
   ``1`` -> ``"1"``), because PyYAML yields bool/int keys;
3. rejection (``FLX-1001``) of any ``float`` anywhere in the object --
   values that carry numbers are ``int`` or ``Decimal``; ``Decimal`` is
   serialised as a **string** with its declared scale (``"42.0000"``),
   never as a JSON number;
4. RFC 8785 (JCS) serialisation via ``rfc8785.dumps``.

Steps 1 to 3 are :mod:`flux_stats.canonical`'s, which this module re-exports:
they moved there so that a reader without the engine, such as forge-cli's
profiler, forms the very structure the engine hashes. Step 4 and the digest
stay here.

Everything here is a pure function of its argument: no clock, no
randomness, no environment, and mappings are rebuilt in sorted-key order
so an intermediate structure is as order-stable as the bytes it becomes.
"""

from __future__ import annotations

import hashlib
import json
import reprlib
import sys
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, Sequence, Tuple, Union

import rfc8785

from flux_engine.core.errors import FluxError
from flux_stats.canonical import (
    FLX_1001,
    FLX_1003,
    FLX_1004,
    FLX_1005,
    FLX_1006,
    FLX_1007,
    JCS_MAX_SAFE_INTEGER,
    canonicalise,
    coerce_key,
)
from flux_stats.reading import nfc

__all__ = [
    "FLX_1001",
    "FLX_1003",
    "FLX_1004",
    "FLX_1005",
    "FLX_1006",
    "FLX_1007",
    "FieldPartition",
    "JCS_MAX_SAFE_INTEGER",
    "NON_DIGEST_FIELDS",
    "SELF_REFERENTIAL_FIELDS",
    "canonical_array_bytes",
    "canonical_bytes",
    "canonicalise",
    "coerce_key",
    "field_paths",
    "mask_document",
    "nfc",
    "partition_fields",
    "sha256_hex",
    "sha256_hex_chunks",
    "shown_int",
]

#: KERNEL-SPEC §2.4. Wall-clock and identity fields that are written into
#: an artifact but never hashed: two runs over identical inputs must
#: produce one digest, and these five legitimately differ between them.
#: ``flux_engine.core.artifact.ENVELOPE_NON_DIGEST_FIELDS`` is the envelope-only
#: subset of this set; a test pins the subset relation so the two cannot
#: drift apart.
NON_DIGEST_FIELDS: FrozenSet[str] = frozenset(
    {"generated_at", "generated_by", "engineVersion", "hostname", "durationMs"}
)

#: KERNEL-SPEC §2.4, second half: the fields that are themselves a digest
#: *of the document that carries them*. Hashing a document that contains
#: its own hash has no fixed point, so these are masked as well -- the
#: same rule forge-cli's ``plan_digest`` module applies to ``planDigest``.
SELF_REFERENTIAL_FIELDS: FrozenSet[str] = frozenset(
    {"planDigest", "baselineDigest", "outputDigest"}
)


def canonical_bytes(value: Any, *, decimals_as_numbers: bool = False) -> bytes:
    """Return the RFC 8785 canonical bytes of *value* (KERNEL-SPEC §2.1).

    *decimals_as_numbers* writes each ``Decimal`` as the JSON number the specification's own
    reader gives for it, instead of as a string: the form a contract is digested in
    (:func:`flux_engine.core.digest.digest_of_contract`).
    """
    canonical = canonicalise(value, decimals_as_numbers=decimals_as_numbers)
    if not decimals_as_numbers:
        plain = _ascii_json_bytes(canonical)
        if plain is not None:
            return plain
    return _jcs_bytes(canonical)


def _ascii_json_bytes(canonical: Any) -> "bytes | None":
    """The JCS bytes of *canonical* when the standard library's encoder writes them, else ``None``.

    The shortcut is taken only where JCS (RFC 8785) and :func:`json.dumps` agree, and it checks that
    itself, whatever its caller did to *canonical*:

    * every value is exactly a ``str``, an ``int``, a ``bool``, ``None``, a ``list`` or a ``dict``
      (no float, ``Decimal``, bytes, tuple, set or subclass of these), and every key is a ``str``:
      JCS writes ``1.0`` as ``1`` and ``1e21`` its own way, and the encoder turns a key that is
      not a string into one;
    * every integer lies within the JCS domain, ``+-(2**53 - 1)``;
    * the text is ASCII, where code point order and UTF-16 code unit order are one, so the keys
      are in JCS order; the encoder is asked to sort them anyway, and no character needs the
      surrogate or non-BMP rules;
    * no ``NaN`` or infinity (``allow_nan=False``, and a float is refused above);
    * no whitespace (separators ``,`` and ``:``), and the same escapes: both write the quote, the
      backslash, ``\\b \\f \\n \\r \\t`` and any other control character as ``\\u00xx``, and write
      nothing else as an escape in ASCII.

    Anything else, or any error the encoder raises (a cycle, a depth, a type it cannot write), gives
    ``None`` and the caller's bytes are ``rfc8785``'s, with its refusals.
    """
    try:
        text = json.dumps(
            canonical,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError, RecursionError):
        return None
    if not text.isascii() or not _plain_json_types(canonical):
        return None
    return text.encode("ascii")


def _plain_json_types(value: Any) -> bool:
    """Whether *value* holds only the exact types :func:`_ascii_json_bytes` agrees with JCS on."""
    pending = [value]
    while pending:
        node = pending.pop()
        kind = type(node)
        if kind is str or kind is bool or node is None:
            continue
        if kind is int:
            if abs(node) > JCS_MAX_SAFE_INTEGER:
                return False
        elif kind is list:
            pending.extend(node)
        elif kind is dict:
            for key, item in node.items():
                if type(key) is not str:
                    return False
                pending.append(item)
        else:
            return False
    return True


def _jcs_bytes(canonical: Any) -> bytes:
    """``rfc8785``'s bytes of a canonicalised structure, with its refusals as the engine's."""
    try:
        return rfc8785.dumps(canonical)
    except rfc8785.FloatDomainError as exc:  # pragma: no cover - canonicalise rejects floats
        raise FluxError(FLX_1001, str(exc)) from exc
    except rfc8785.IntegerDomainError as exc:  # pragma: no cover - guarded above
        raise FluxError(FLX_1003, str(exc)) from exc
    except rfc8785.CanonicalizationError as exc:  # pragma: no cover - guarded above
        raise FluxError(FLX_1005, str(exc)) from exc


def canonical_array_bytes(values: Sequence[Any]) -> bytes:
    """``canonical_bytes(list(values))``, quicker for a flat array of JSON scalars.

    A row the seam renders (KERNEL-SPEC §9) is a flat array of strings,
    integers, booleans and nulls. For such an array JCS writes exactly what
    the standard library's JSON encoder writes with ``ensure_ascii=False``
    and no whitespace: ``null``, ``true``/``false``, an integer's decimal
    digits, and a string escaped by one rule -- the quote, the backslash,
    ``\\b \\f \\n \\r \\t``, and any other control character as
    ``\\u00XX``. ``rfc8785``'s escape table is the encoder's own table, and
    the two agree on every code point outside the surrogates. Each string is
    NFC'd first, as :func:`canonicalise` does.

    Anything else -- a nested value, a ``Decimal``, an integer outside the
    JCS domain, a subclass of ``str`` or ``int``, a string that is not valid
    UTF-8 -- goes through :func:`canonical_bytes`, so those bytes and every
    refusal are that function's own.
    """
    if not isinstance(values, (list, tuple)):
        # Read once, so an iterator is not half spent when the fallback reads it.
        values = list(values)
    scalars: List[Any] = []
    for value in values:
        kind = type(value)
        if kind is str:
            scalars.append(nfc(value))
        elif kind is int:
            if abs(value) > JCS_MAX_SAFE_INTEGER:
                return canonical_bytes(list(values))
            scalars.append(value)
        elif kind is bool or value is None:
            scalars.append(value)
        else:
            return canonical_bytes(list(values))
    try:
        return json.dumps(scalars, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except UnicodeEncodeError:
        # A lone surrogate: JCS refuses it, and the refusal is canonical_bytes's to make.
        return canonical_bytes(list(values))


def sha256_hex(data: bytes) -> str:
    """Return the lowercase hex sha256 of *data*.

    The one hashing primitive in the engine; :mod:`flux_engine.core.digest`
    wraps it into the labelled :class:`~flux_engine.core.digest.DigestRef`
    domains of KERNEL-SPEC §2.3.
    """
    return hashlib.sha256(data).hexdigest()


def sha256_hex_chunks(chunks: Iterable[Union[bytes, memoryview]]) -> str:
    """Return the lowercase hex sha256 of the concatenation of *chunks*.

    :func:`sha256_hex` for data too large to hold at once, such as a file
    an output sink wrote, read back in fixed-size pieces. Equal to
    ``sha256_hex(b"".join(chunks))`` without building the joined bytes.
    """
    digest = hashlib.sha256()
    for chunk in chunks:
        digest.update(chunk)
    return digest.hexdigest()


def mask_document(
    document: Mapping[str, Any],
    *,
    self_referential: Iterable[str] = SELF_REFERENTIAL_FIELDS,
) -> Dict[str, Any]:
    """Return *document* with every non-digested field removed.

    KERNEL-SPEC §2.4: the mask is :data:`NON_DIGEST_FIELDS` plus the
    self-referential digest fields of the document being hashed. Masking
    is recursive -- a nested block's ``generated_at`` is as volatile as a
    top-level one -- and the result is canonicalised, so the return value
    is ready to hand to :func:`canonical_bytes`.
    """
    masked = NON_DIGEST_FIELDS | frozenset(self_referential)
    result = _mask(canonicalise(document), masked)
    if not isinstance(result, dict):  # pragma: no cover - canonicalise keeps mappings mappings
        raise FluxError(FLX_1005, f"masked document class {type(result).__name__!r}")
    return result


def _mask(value: Any, masked: FrozenSet[str]) -> Any:
    if isinstance(value, dict):
        return {key: _mask(item, masked) for key, item in value.items() if key not in masked}
    if isinstance(value, list):
        return [_mask(item, masked) for item in value]
    return value


def field_paths(value: Any, *, prefix: str = "") -> Tuple[str, ...]:
    """Return every leaf field path in *value*, sorted.

    Paths are dotted; a list contributes one path per distinct leaf below
    it with ``[]`` standing for the index, so ``properties[].tolerance``
    is one path however many properties there are. An empty mapping or
    list is itself a leaf -- it is a field with a value, and a totality
    check that skipped it would under-report.
    """
    canonical = canonicalise(value)
    return tuple(sorted(set(_leaf_paths(canonical, prefix))))


def _leaf_paths(value: Any, prefix: str) -> List[str]:
    if isinstance(value, dict) and value:
        paths: List[str] = []
        for key, item in value.items():
            child = f"{prefix}.{key}" if prefix else key
            paths.extend(_leaf_paths(item, child))
        return paths
    if isinstance(value, list) and value:
        paths = []
        for item in value:
            paths.extend(_leaf_paths(item, f"{prefix}[]"))
        return paths
    return [prefix] if prefix else []


@dataclass(frozen=True)
class FieldPartition:
    """Every field of a document, split into what is hashed and what is not.

    KERNEL-SPEC §2.4 requires a totality test: "enumerates every receipt
    field and asserts it is either digested or listed". This is the shape
    that test asserts on -- ``digested`` and ``masked`` are disjoint and
    their union is every leaf path in the document, by construction, so a
    field added to a receipt tomorrow lands in exactly one of them and a
    reviewer can see which.
    """

    digested: Tuple[str, ...]
    masked: Tuple[str, ...]

    @property
    def all_fields(self) -> Tuple[str, ...]:
        """Every leaf path in the document, sorted."""
        return tuple(sorted(self.digested + self.masked))


def partition_fields(
    document: Mapping[str, Any],
    *,
    self_referential: Iterable[str] = SELF_REFERENTIAL_FIELDS,
) -> FieldPartition:
    """Split *document*'s leaf fields into digested and masked (KERNEL-SPEC §2.4).

    A path is masked when any segment of it names a field in
    :data:`NON_DIGEST_FIELDS` or in *self_referential*; masking a block
    masks everything under it. Every other leaf path is digested.
    """
    masked_names = NON_DIGEST_FIELDS | frozenset(self_referential)
    digested: List[str] = []
    masked: List[str] = []
    for path in field_paths(document):
        segments = [segment.removesuffix("[]") for segment in path.split(".")]
        if any(segment in masked_names for segment in segments):
            masked.append(path)
        else:
            digested.append(path)
    return FieldPartition(digested=tuple(sorted(digested)), masked=tuple(sorted(masked)))


# ----------------------------------------------------------------------
# A whole number as a message may quote it
# ----------------------------------------------------------------------
#
# A whole number as a message may quote it: all of it when it is short, else its start, its end and its length.
#
# A loader reads an integer of any length, so a seed or a ceiling written with hundreds of digits reaches a
# refusal. A message that quoted every digit would run to a page, and a reader needs the range it must fall in
# more than the digits it overshot by. :func:`shown_int` keeps the first and the last digits, which is the rule of
# the standard library's :class:`reprlib.Repr` for an integer (``maxlong``, "digits are dropped from the middle"),
# and adds the digit count.
#
# ``reprlib`` raises ``ValueError`` on Python 3.11 and 3.12, and quotes an object address on 3.13.6 and later,
# for an integer with more digits than ``sys.get_int_max_str_digits()`` allows as text. A message must never raise
# or carry an address, so that case is named here instead.

#: Longer than this many characters, a number is shortened to this many (``reprlib``'s own default).
_MOST_CHARS = 40

#: ``Repr`` takes no keyword arguments before Python 3.12.
_SHORTENER = reprlib.Repr()
_SHORTENER.maxlong = _MOST_CHARS


def shown_int(value: int) -> str:
    """*value* as one short piece of text: whole to 40 characters, else its ends and its digit count.

    ``1234`` is ``1234``; a number of 400 digits is its first 18 digits, ``...``, its last 19 and
    ``(400 digits)``. A number past the interpreter's limit on integer text is named by that limit.
    """
    try:
        text = str(value)
    except ValueError:
        return f"a whole number of more than {sys.get_int_max_str_digits()} digits"
    if len(text) <= _MOST_CHARS:
        return text
    return f"{_SHORTENER.repr(value)} ({len(text.lstrip('-'))} digits)"
