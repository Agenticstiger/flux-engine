# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The protected view of a sample: a port's policy applied to the rows the sample made.

``fluxsim sample --view protected`` makes the rows exactly as the as-produced view does (the
same seed gives the same base rows, and nothing here draws from the sample's seed streams), then
shows them the way the contract's policy lets a reader see them. The view fails closed: a policy
it cannot apply is refused (``FLX-3415``) before any row is made, never shown partly.

**What it applies**, per output port, from ``exposes[].policy``:

- ``privacy.rowLevelPolicy``, a predicate every reader's rows satisfy;
- ``authz.rowFilters``, one predicate per principal: with no principal named a row is kept only
  when every filter selects it, with a principal only that principal's filter applies, and a
  principal no filter names reads every row the row-level policy keeps. Every filter of a port
  is checked whichever principal is asked for;
- ``privacy.masking``, which treats a column for every reader: ``mask``, ``hash``, ``tokenize``
  and ``encrypt``, one rule for a column;
- ``authz.columnRestrictions``, which withholds a column or masks it (``last_four``,
  ``first_four``, ``nullify``) for a principal, and withholds it when no principal is named;
- the columns' ``sensitivity``: a column (or a struct member, element, key or value inside it)
  that is confidential, restricted, ``pii``, ``phi`` or ``cleartext`` and that no masking rule or
  restriction mask treats is withheld. An input stream has no policy, so only this applies to it.

A withheld column stays in the port's ``columns`` with its change and is absent from every row.

**Predicates** are read as FLUID SQL/1, which is two-valued here: a comparison with NULL is
false. A row policy in SQL keeps a row only when its predicate is true, and ``NOT (n > 1)`` is
unknown, so not kept, when ``n`` is NULL. A monotone predicate (``AND`` and ``OR`` over atoms
whose operands are not boolean) keeps the two-valued result, which is SQL's true, whatever its
value expressions hold. A predicate that holds a negation (``NOT``, ``NOT IN``, ``NOT BETWEEN``,
the DISTINCT forms) or a boolean used as a value is accepted only when a column is its only
source of NULL (no ``CASE``, NULL literal, division or function); then a row in which a column
it reads is NULL is dropped, so no NULL arises and the two results are equal. Otherwise it is
refused: the view cannot match SQL's handling of NULL for it. A text is parsed and
checked once per port however many rules carry it, and the predicate text and the work of
judging the rows are bounded (``maxPredicateText``, ``maxPredicateWork``).

**What it does not model**: who may read the port at all (``authz.readers``, an access
policy's membership), ``classification``, ``maskAtIngest``, and identifier formats. A principal's logical name is
matched as text; nothing resolves it.

**The stand-ins.** A ``hash``, ``tokenize`` or ``encrypt`` value is made with a salt and keys
derived from the sample's seed in a domain of their own, never read from the environment: the
contract's ``saltEnv`` and ``keyEnv`` are not read. The values have the shape the contract's
strategy makes (64 hex digits, 32 hex digits, ``aesgcm:v1:`` and base64url) and are
illustrative: ``encrypt`` is a keyed transformation that is not encryption, and the result says
so. The view imports the expression language only when a port has a predicate, so a sample
without one keeps to the cold path.
"""

from __future__ import annotations

import base64
import hmac
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Callable, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

from flux_engine.core.canonical import nfc, sha256_hex
from flux_engine.core.errors import FluxError
from flux_engine.core.seedtree import derive_root
from flux_engine.sample.bounds import BOUNDS
from flux_engine.sample.errors import FLX_3414, FLX_3415, FLX_3419
from flux_engine.sample.model import Array, Field, MapOf, Port, Scalar, Struct, safe_text

__all__ = [
    "AS_PRODUCED",
    "NOTE",
    "PROTECTED",
    "VIEWS",
    "ColumnView",
    "PortView",
    "StandIns",
    "Treatment",
    "plan_ports",
    "require_view",
]

AS_PRODUCED = "as-produced"
PROTECTED = "protected"
VIEWS: Tuple[str, ...] = (AS_PRODUCED, PROTECTED)

#: What a protected result says about its hash, token and encrypt values.
NOTE = (
    "hash, token and encrypt values use keys derived from the seed, not the contract's "
    "saltEnv or keyEnv"
)

#: The domain the stand-in salt and keys are derived in: not the sample's own, so no stream of
#: the sample's seed tree is touched.
_DOMAIN = b"flux-sample-protect/1"

_STRATEGIES = ("mask", "hash", "tokenize", "encrypt")
_PARAMS = frozenset({"saltEnv", "keyEnv", "keepFirst", "keepLast"})
_ACCESS = ("allow", "deny", "mask")

#: The keys FLUID's ``exposePolicy`` defines at each level the view reads, across the versions
#: it reads (0.7.3 to 0.7.7, where every level is closed). A key outside them is refused: a
#: misspelt ``columnRestriction`` would otherwise leave a column shown raw under a protected view.
#: Of the keys of ``policy.privacy``, ``contributorKey``, ``sensitiveSums`` and ``perturbation``
#: (0.7.7) say how a profile releases the sums of sensitive columns and how a distortion draws its
#: factors. They change no value a row shows, so the view accepts them and reads none, as it does
#: ``labels`` and ``tags``; the masking strategies of that release (``scale``, ``shift``,
#: ``permute``) are not read either, and ``_masking`` refuses a rule that names one.
_POLICY_KEYS_BY_RULE: Dict[str, FrozenSet[str]] = {
    "policy": frozenset(
        {"agentPolicy", "authn", "authz", "classification", "labels", "privacy", "tags"}
    ),
    "policy.privacy": frozenset(
        {
            "contributorKey",
            "labels",
            "masking",
            "perturbation",
            "rowLevelPolicy",
            "sensitiveSums",
            "tags",
        }
    ),
    "policy.authz": frozenset(
        {"columnRestrictions", "labels", "readers", "rowFilters", "tags", "writers"}
    ),
    "privacy.masking": frozenset({"column", "labels", "params", "strategy", "tags"}),
    "privacy.rowLevelPolicy": frozenset({"expression", "labels", "tags"}),
    "authz.columnRestrictions": frozenset(
        {"access", "columns", "labels", "mask", "principal", "tags"}
    ),
    "authz.rowFilters": frozenset({"description", "name", "principal", "where"}),
}

#: How much of a refused key a message shows.
_KEY_SHOWN = 64
_MASKS = ("last_four", "first_four", "nullify")
#: FLUID's sensitivity levels, by whether the protected view withholds a column of that level.
_WITHHELD_LEVELS = frozenset({"confidential", "restricted", "pii", "phi", "cleartext"})
_SHOWN_LEVELS = frozenset(
    {"none", "internal", "treated", "anonymized", "pseudonymized", "tokenized", "encrypted"}
)
#: A row filter's ``name``, as FLUID declares it: the only form of a name the result repeats.
_FLUID_NAME = re.compile(r"[a-z][a-z0-9_]{0,62}")
_EPOCH = datetime(1970, 1, 1)
_MILLISECOND = timedelta(milliseconds=1)

# The most bytes a treated text value takes as JSON, given the most its source takes. Hash and
# token have a fixed size; encrypt grows with the value (its nonce and tag included); a masked
# value is no longer than its source, since each character past ASCII is escaped in the source's
# own estimate and written as one ``*`` here.
_HASH_JSON = 2 + 64
_TOKEN_JSON = 2 + 32
_FOUR_JSON = _HASH_JSON  # the longest of the forms last_four and first_four make
_NULL_JSON = 4


def _encrypt_json(source: int) -> int:
    """The JSON bytes of ``aesgcm:v1:`` plus the padded base64url of 12 + n + 16 bytes, where
    n, the value's UTF-8 bytes, is at most the source's JSON bytes less its two quotes."""
    return 2 + len("aesgcm:v1:") + 4 * ((source + 26 + 2) // 3)


Step = Callable[[str], Optional[str]]
Growth = Callable[[int], int]


# ---------------------------------------------------------------------------
# The view and the principal asked for
# ---------------------------------------------------------------------------


def require_view(view: Any, principal: Any) -> Tuple[str, Optional[str]]:
    """The view and the principal a request asks for, or ``FLX-3419`` naming the option.

    The principal is accepted only with the protected view, and is at most as long as a name
    (``FLX-3414``).
    """
    if not isinstance(view, str) or view not in VIEWS:
        raise FluxError(FLX_3419, f"view is one of {', '.join(VIEWS)}")
    if principal is None:
        return view, None
    if view != PROTECTED:
        raise FluxError(FLX_3419, f"principal is accepted only with the {PROTECTED} view")
    if not isinstance(principal, str) or not principal.strip():
        raise FluxError(FLX_3419, "principal is a non-empty text")
    if principal != principal.strip():
        raise FluxError(FLX_3419, "principal has white space around it")
    if len(principal) > BOUNDS.max_name_characters:
        raise FluxError(
            FLX_3414,
            f"the principal has {len(principal)} characters, above the "
            f"{BOUNDS.max_name_characters} a name may have",
        )
    try:
        principal.encode("utf-8")
    except UnicodeEncodeError:
        raise FluxError(FLX_3419, "principal holds a lone surrogate, which is not text") from None
    if any(_invisible(c) for c in principal):
        raise FluxError(
            FLX_3419,
            "principal holds a character no name shows: a format, filler, unassigned or private-use "
            "character, or a variation selector",
        )
    if safe_text(principal) != principal:
        raise FluxError(
            FLX_3419,
            "principal holds a control character, a line separator or a bidirectional control",
        )
    return view, principal


# ---------------------------------------------------------------------------
# The stand-in salt and keys
# ---------------------------------------------------------------------------


#: Unicode's Default_Ignorable_Code_Point property (DerivedCoreProperties.txt): the code
#: points a renderer shows as nothing, assigned or not. The standard library has no table of it.
_DEFAULT_IGNORABLE: Tuple[Tuple[int, int], ...] = (
    (0x00AD, 0x00AD),
    (0x034F, 0x034F),
    (0x061C, 0x061C),
    (0x115F, 0x1160),
    (0x17B4, 0x17B5),
    (0x180B, 0x180F),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x206F),
    (0x3164, 0x3164),
    (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0),
    (0xFFF0, 0xFFF8),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
)

#: The categories no name is written in: controls, format characters, surrogates, private use
#: and unassigned code points (the noncharacters among them).
_NO_NAME_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn"})


def _invisible(char: str) -> bool:
    """A character no name shows: a default-ignorable code point (zero-width, joiner and filler
    characters, variation selectors, the soft hyphen, the byte order mark) or one of category
    Cc, Cf, Cs, Co or Cn. The line PRECIS draws for an identifier (RFC 8264)."""
    code = ord(char)
    return unicodedata.category(char) in _NO_NAME_CATEGORIES or any(
        low <= code <= high for low, high in _DEFAULT_IGNORABLE
    )


def _fold(text: str) -> str:
    """A principal's name as a reader sees it: compatibility-normalised and case-folded, so the
    full-width and the ordinary letter, the capital and the small one, are one."""
    return unicodedata.normalize("NFKC", text).casefold()


def _reads_alike(declared: str, asked: str) -> bool:
    """Whether the two names are one to a reader. *asked* has a bound on its length and *declared*
    has none, so one too long to be the same name is not folded: composing puts at most four
    characters in one, and folding case drops none."""
    folded = _fold(asked)
    return len(declared) <= 4 * len(folded) and _fold(declared) == folded


def _mac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, "sha256").digest()


class StandIns:
    """The salt and keys of one sample's hash, token and encrypt values, from its seed alone."""

    __slots__ = ("_encrypt_key", "_salt", "_token_key")

    def __init__(self, seed_integer: int) -> None:
        root = derive_root(_DOMAIN, seed_integer).digest
        self._salt = _mac(root, b"hash-salt")
        self._token_key = _mac(root, b"token-key")
        self._encrypt_key = _mac(root, b"encrypt-key")

    def hash(self, value: str) -> str:
        """Lowercase hex SHA-256 of the salt followed by the value: 64 characters."""
        return sha256_hex(self._salt + _utf8(value))

    def token(self, value: str) -> str:
        """The first 32 hex digits of an HMAC-SHA256 of the value."""
        return _mac(self._token_key, _utf8(value)).hex()[:32]

    def encrypt(self, value: str, column: str) -> str:
        """``aesgcm:v1:`` and the padded base64url of a nonce, a body as long as the value and a
        16-byte tag, the column's name bound in. Not AES-GCM and not reversible: every byte is a
        keyed digest of the value, so the text has the strategy's shape and length and holds
        nothing the value could be read back from, whoever knows the seed."""
        plain = _utf8(value)
        bound = _utf8(column)
        nonce = _mac(self._encrypt_key, b"nonce\x00" + bound + b"\x00" + plain)[:12]
        blocks = (len(plain) + 31) // 32
        body = b"".join(
            _mac(self._encrypt_key, b"body\x00" + nonce + n.to_bytes(4, "big"))
            for n in range(blocks)
        )[: len(plain)]
        tag = _mac(self._encrypt_key, b"tag\x00" + bound + b"\x00" + nonce + body)[:16]
        return "aesgcm:v1:" + base64.urlsafe_b64encode(nonce + body + tag).decode("ascii")


def _utf8(text: str) -> bytes:
    return text.encode("utf-8", "surrogatepass")


def mask_text(value: str, keep_first: int, keep_last: int) -> str:
    """*value* with every character but the first *keep_first* and the last *keep_last*
    replaced by ``*``, its length kept; a value no longer than the two together is all ``*``."""
    size = len(value)
    if size <= keep_first + keep_last:
        return "*" * size
    return value[:keep_first] + "*" * (size - keep_first - keep_last) + value[size - keep_last :]


# ---------------------------------------------------------------------------
# What the view decides, per column and per port
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Treatment:
    """How the view changed a column: by ``masking``, ``restriction`` or ``sensitivity``, and
    as a strategy, a mask kind or ``withheld``."""

    by: str
    how: str

    def describe(self) -> Dict[str, str]:
        return {"by": self.by, "as": self.how}


@dataclass(frozen=True)
class ColumnView:
    """What the view does to one top-level column."""

    treatment: Treatment
    withheld: bool
    steps: Tuple[Step, ...] = ()
    #: How many JSON bytes the column's value takes at most, given its source's.
    growth: Tuple[Growth, ...] = ()

    def bound(self, source: int) -> int:
        most = source
        for grow in self.growth:
            most = max(most, grow(most))
        return most


class PortView:
    """What the view does to one port: its columns, its row predicates and what it reports."""

    def __init__(
        self,
        port: Port,
        columns: Mapping[str, ColumnView],
        predicates: Sequence["_Predicate"],
        filters: Sequence[str],
        row_level_policy: bool,
    ) -> None:
        self.port = port
        self.columns = dict(columns)
        self._predicates = tuple(predicates)
        self.filters = tuple(filters)
        self.row_level_policy = row_level_policy

    def treatment(self, name: str) -> Optional[Dict[str, str]]:
        view = self.columns.get(name)
        return None if view is None else view.treatment.describe()

    def protection(self) -> Dict[str, Any]:
        return {"rowFilters": list(self.filters), "rowLevelPolicy": self.row_level_policy}

    def predicate_size(self) -> int:
        """Code points of the predicate texts one row is judged by: each text counted once."""
        return sum(len(p.text) for p in self._predicates)

    def report_bytes(self) -> int:
        """The most JSON bytes this view adds to its port's entry: the filters it names and the
        changes it reports, in the indented ``--json`` document."""
        filters = sum(len(json.dumps(label)) + 16 for label in self.filters)
        changes = sum(len(json.dumps(name)) + 96 for name in self.columns)
        return 128 + filters + changes

    def work(self) -> int:
        """Steps one row takes: its predicates and its columns' treatments, counted at least one."""
        return max(1, len(self._predicates) + sum(len(c.steps) for c in self.columns.values()))

    def apply(
        self, rows: Sequence[Mapping[str, Any]], check_deadline: Callable[[], None]
    ) -> List[Dict[str, Any]]:
        """The rows the view shows: those every predicate selects, with the columns treated.

        The predicates read the rows as they were made, before any treatment; the deadline is
        checked about every ``chunkRows`` steps.
        """
        every = max(1, BOUNDS.chunk_rows // self.work())
        shown: List[Dict[str, Any]] = []
        for index, row in enumerate(rows):
            if index % every == 0:
                check_deadline()
            if self._selects(row, check_deadline):
                shown.append(self._treat(row))
        return shown

    def _selects(self, row: Mapping[str, Any], check_deadline: Callable[[], None]) -> bool:
        for position, predicate in enumerate(self._predicates):
            if position and position % 8 == 0:
                check_deadline()
            if not predicate.holds(row):
                return False
        return True

    def treat(self, rows: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
        """*rows* with the columns treated and none dropped: an input stream's keys."""
        return [self._treat(row) for row in rows]

    def _treat(self, row: Mapping[str, Any]) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for name, value in row.items():
            view = self.columns.get(name)
            if view is None:
                out[name] = value
                continue
            if view.withheld:
                continue
            for step in view.steps:
                if value is None:
                    break
                value = step(value)
            out[name] = value
        return out


# ---------------------------------------------------------------------------
# Reading the policy
# ---------------------------------------------------------------------------


def _refuse(port: Port, rule: str, why: str) -> FluxError:
    return FluxError(FLX_3415, f"{port.id}: {rule} {why}")


def _entries(port: Port, rule: str, value: Any) -> List[Any]:
    """A policy list: absent is empty; anything but a list, or a list past the bound, is refused."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise _refuse(port, rule, "is not a list")
    if len(value) > BOUNDS.max_policy_entries:
        raise FluxError(
            FLX_3414,
            f"{port.id}: {rule} has {len(value)} entries, above the {BOUNDS.max_policy_entries} "
            "a policy list may have",
        )
    return value


def _section(
    port: Port, rule: str, value: Any, *, keys: Optional[FrozenSet[str]] = None
) -> Mapping[str, Any]:
    """A policy mapping: absent is empty; anything but a mapping is refused, and with *keys* so is
    a key outside them (the view never ignores what it cannot read)."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise _refuse(port, rule, "is not a mapping")
    if keys is not None:
        for key in value:
            if key not in keys:
                shown = safe_text(str(key))[:_KEY_SHOWN]
                raise _refuse(
                    port, rule, f"has key {shown!r}, which FLUID's policy does not define"
                )
    return value


def _text(port: Port, rule: str, what: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _refuse(port, rule, f"has {what} that is not text")
    return value


def _is_text_scalar(field: Field) -> bool:
    return isinstance(field.node, Scalar) and field.node.kind == "string"


@dataclass(frozen=True)
class _Masking:
    strategy: str
    keep_first: int
    keep_last: int


@dataclass(frozen=True)
class _Restriction:
    principal: str
    access: str
    mask: Optional[str]


def _keep(port: Port, rule: str, params: Mapping[str, Any], key: str, default: int) -> int:
    if key not in params:
        return default
    value = params[key]
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value <= BOUNDS.max_keep_characters
    ):
        raise _refuse(
            port,
            rule,
            f"has {key} that is not a whole number from 0 to {BOUNDS.max_keep_characters}",
        )
    return value


def _masking_rule(
    port: Port, rule: str, item: Mapping[str, Any]
) -> Tuple[str, str, Mapping[str, Any]]:
    """A masking rule's column, strategy and params, each checked for what it may hold."""
    name = nfc(_text(port, rule, "a column", item.get("column")))
    strategy = _text(port, rule, "a strategy", item.get("strategy"))
    if strategy == "k_anonymity":
        raise _refuse(port, rule, "is k_anonymity, which is not computable for one row")
    if strategy not in _STRATEGIES:
        raise _refuse(port, rule, "has a strategy that is not mask, hash, tokenize or encrypt")
    params = _section(port, rule, item.get("params"))
    for key in params:
        if key not in _PARAMS:
            raise _refuse(
                port, rule, "has a params key outside saltEnv, keyEnv, keepFirst and keepLast"
            )
    for key in ("saltEnv", "keyEnv"):
        if key in params and not isinstance(params[key], str):
            raise _refuse(port, rule, f"has {key} that is not text")
    return name, strategy, params


def _masked_column(
    port: Port, rule: str, columns: Mapping[str, Field], name: str, strategy: str
) -> None:
    """The column a masking rule names must be one of the port's text scalars."""
    field = columns.get(name)
    if field is None:
        raise _refuse(port, rule, f"names column {name!r}, which the port does not have")
    if not _is_text_scalar(field):
        raise _refuse(
            port, rule, f"applies {strategy} to column {name!r}, which is not a text scalar"
        )


def _masking(port: Port, columns: Mapping[str, Field], raw: Any) -> Dict[str, List[_Masking]]:
    found: Dict[str, List[_Masking]] = {}
    first: Dict[str, int] = {}
    for index, entry in enumerate(_entries(port, "privacy.masking", raw)):
        rule = f"privacy.masking[{index}]"
        name, strategy, params = _masking_rule(
            port, rule, _section(port, rule, entry, keys=_POLICY_KEYS_BY_RULE["privacy.masking"])
        )
        _masked_column(port, rule, columns, name, strategy)
        if name in found:
            raise _refuse(
                port,
                rule,
                f"names column {name!r} again: a column has one masking rule, and "
                f"privacy.masking[{first[name]}] is its",
            )
        first[name] = index
        found.setdefault(name, []).append(
            _Masking(
                strategy,
                _keep(port, rule, params, "keepFirst", 0),
                _keep(port, rule, params, "keepLast", 4),
            )
        )
    return found


def _restriction_head(
    port: Port, rule: str, item: Mapping[str, Any]
) -> Tuple[str, List[Any], str, Optional[str]]:
    """A restriction's principal, columns, access and mask, each checked for what it may hold."""
    principal = nfc(_text(port, rule, "a principal", item.get("principal")))
    named = item.get("columns")
    if not isinstance(named, list):
        raise _refuse(port, rule, "has columns that are not a list")
    access = item.get("access")
    if not isinstance(access, str) or access not in _ACCESS:
        raise _refuse(port, rule, "has an access that is not allow, deny or mask")
    mask = item.get("mask")
    if mask is not None and (not isinstance(mask, str) or mask not in _MASKS):
        raise _refuse(port, rule, "has a mask that is not last_four, first_four or nullify")
    if access == "mask" and mask is None:
        raise _refuse(port, rule, "is access: mask with no mask")
    if access != "mask" and mask is not None:
        raise _refuse(port, rule, f"has a mask with access: {access}, which takes none")
    return principal, named, access, mask


def _restricted_column(
    port: Port,
    rule: str,
    columns: Mapping[str, Field],
    column: Any,
    mask: Optional[str],
) -> str:
    """The name of a column a restriction names, which the port must have; a four-character mask
    needs it to be a text scalar."""
    name = nfc(_text(port, rule, "a column", column))
    field = columns.get(name)
    if field is None:
        raise _refuse(port, rule, f"names column {name!r}, which the port does not have")
    if mask in ("last_four", "first_four") and not _is_text_scalar(field):
        raise _refuse(port, rule, f"applies {mask} to column {name!r}, which is not a text scalar")
    return name


def _restrictions(
    port: Port, columns: Mapping[str, Field], raw: Any
) -> Dict[str, List[_Restriction]]:
    found: Dict[str, List[_Restriction]] = {}
    for index, entry in enumerate(_entries(port, "authz.columnRestrictions", raw)):
        rule = f"authz.columnRestrictions[{index}]"
        item = _section(port, rule, entry, keys=_POLICY_KEYS_BY_RULE["authz.columnRestrictions"])
        principal, named, access, mask = _restriction_head(port, rule, item)
        for column in named:
            name = _restricted_column(port, rule, columns, column, mask)
            found.setdefault(name, []).append(_Restriction(principal, access, mask))
    return found


@dataclass(frozen=True)
class _Filter:
    principal: str
    label: str
    where: str
    rule: str


def _filters(port: Port, raw: Any) -> List[_Filter]:
    found: List[_Filter] = []
    seen: Dict[str, int] = {}
    for index, entry in enumerate(_entries(port, "authz.rowFilters", raw)):
        rule = f"authz.rowFilters[{index}]"
        item = _section(port, rule, entry, keys=_POLICY_KEYS_BY_RULE["authz.rowFilters"])
        principal = nfc(_text(port, rule, "a principal", item.get("principal")))
        where = _text(port, rule, "a where", item.get("where"))
        name = item.get("name")
        label = f"rowFilters[{index}]"
        if name is not None and _FLUID_NAME.fullmatch(_text(port, rule, "a name", name)):
            label += f":{name}"
        if principal in seen:
            raise _refuse(
                port, rule, f"names the principal of authz.rowFilters[{seen[principal]}] too"
            )
        seen[principal] = index
        found.append(_Filter(principal, label, where, rule))
    return found


# ---------------------------------------------------------------------------
# Predicates
# ---------------------------------------------------------------------------


def _millis(text: str) -> int:
    """Epoch milliseconds of a timestamp this package rendered (UTC, with or without ``Z``)."""
    head, _, fraction = text.rstrip("Z").partition(".")
    moment = datetime.strptime(head, "%Y-%m-%dT%H:%M:%S")
    return (moment - _EPOCH) // _MILLISECOND + int((fraction + "000")[:3])


def _reader(scalar: Scalar) -> Callable[[Any], Any]:
    """The function that reads a value this package made as the expression language reads one:
    an exact decimal for a number written as text, a date, milliseconds for a timestamp. No
    binary float is made."""
    kind = scalar.kind
    if kind in ("decimal", "float"):
        return lambda v: None if v is None else Decimal(v)
    if kind == "date":
        return lambda v: None if v is None else date.fromisoformat(v)
    if kind == "timestamp":
        return lambda v: None if v is None else _millis(v)
    return lambda v: v


class _Row:
    """One row, as the expression language reads it: no relationship, no previous version."""

    __slots__ = ("_readers", "_row")

    def __init__(self, row: Mapping[str, Any], readers: Mapping[str, Callable[[Any], Any]]) -> None:
        self._row = row
        self._readers = readers

    @property
    def key(self) -> Tuple[str, int]:
        return ("sample", 0)

    def get(self, column: str) -> Any:
        return self._readers[column](self._row.get(column))

    def follow(self, relationship: str) -> Optional["_Row"]:
        return None

    def previous(self) -> Optional["_Row"]:
        return None

    def children(self, expose: str, relationship: str) -> Sequence["_Row"]:
        return ()

    def siblings(self, relationship: str) -> Sequence["_Row"]:
        return ()


def _boolean(node: Any, bool_columns: frozenset) -> bool:
    """Whether *node* is a boolean value, as far as its shape says."""
    from flux_engine.expr2 import ast

    if isinstance(node, (ast.Bool, ast.Not, ast.And, ast.Or, ast.Compare, ast.In, ast.Between)):
        return True
    if isinstance(node, (ast.IsNull, ast.IsDistinctFrom)):
        return True
    if isinstance(node, ast.Column):
        return node.relationship is None and node.name in bool_columns
    if isinstance(node, ast.Case):
        results = [result for _, result in node.whens] + (
            [node.otherwise] if node.otherwise else []
        )
        return any(_boolean(r, bool_columns) for r in results)
    if isinstance(node, ast.Call):
        return any(_boolean(a, bool_columns) for a in node.args)
    return False


def _children(node: Any) -> List[Any]:
    import dataclasses

    from flux_engine.expr2 import ast

    out: List[Any] = []
    pending = [getattr(node, f.name) for f in dataclasses.fields(node)]
    while pending:
        value = pending.pop()
        if isinstance(value, ast.Node):
            out.append(value)
        elif isinstance(value, (tuple, list)):
            pending.extend(value)
        elif isinstance(value, ast.SortKey):
            pending.append(value.key)
    return out


#: What a predicate may hold when it is not monotone: every construct here gets a NULL only
#: from a column. A division, a CASE, a NULL literal or any function can make one besides.
_NULL_FROM_COLUMNS_ONLY = (
    "Number", "String", "Bool", "Date", "Column", "Neg", "Arith", "Compare", "In",
    "Between", "IsNull", "IsDistinctFrom", "Not", "And", "Or",
)  # fmt: skip
_ANOTHER_NULL = {
    "Case": "a CASE",
    "Null": "a NULL literal",
    "Call": "a function call",
    "DateAdd": "date arithmetic",
    "Extract": "a date part",
    "Concat": "a concatenation",
}


def _negates(node: Any) -> bool:
    """Whether *node* is a negation: ``NOT``, ``NOT IN``, ``NOT BETWEEN``, a DISTINCT form."""
    from flux_engine.expr2 import ast

    if isinstance(node, (ast.Not, ast.IsDistinctFrom)):
        return True
    return isinstance(node, (ast.In, ast.Between)) and node.negated


def _another_null(node: Any) -> Optional[str]:
    """What in *node* can make a NULL other than a column's, or ``None`` when nothing can."""
    from flux_engine.expr2 import ast

    if isinstance(node, ast.Arith):
        return None if node.op in ("+", "-", "*") else "a division"
    kind = type(node).__name__
    if kind in _NULL_FROM_COLUMNS_ONLY:
        return None
    return _ANOTHER_NULL.get(kind, "a construct")


def _operands(node: Any) -> List[Any]:
    """The nodes directly under *node*; a ``CASE``'s are its conditions and results in order."""
    from flux_engine.expr2 import ast

    if not isinstance(node, ast.Case):
        return _children(node)
    found: List[Any] = []
    for condition, result in node.whens:
        found.extend((condition, result))
    if node.otherwise is not None:
        found.append(node.otherwise)
    return found


def _boolean_as_value(node: Any, operands: List[Any], bool_columns: frozenset) -> bool:
    """Whether *node* uses a boolean-valued expression as anything but an operand of ``AND``,
    ``OR`` or ``NOT``. A ``CASE`` condition is read as true or not true, in SQL as here, so only
    its results count."""
    from flux_engine.expr2 import ast

    if isinstance(node, ast.Case):
        results = [result for _, result in node.whens]
        if node.otherwise is not None:
            results.append(node.otherwise)
        return any(_boolean(r, bool_columns) for r in results)
    if isinstance(node, (ast.And, ast.Or, ast.Not)):
        return False
    return any(_boolean(c, bool_columns) for c in operands)


def _null_analysis(tree: Any, bool_columns: frozenset) -> Tuple[bool, Optional[str]]:
    """Whether a predicate is NOT MONOTONE, and the first construct in it that can make a NULL
    other than a column's.

    A predicate is not monotone when it holds a negation (``NOT``, ``NOT IN``, ``NOT BETWEEN``,
    the DISTINCT forms) or a boolean-valued expression used as anything but an operand of
    ``AND``, ``OR`` or ``NOT``: an operand of a comparison, ``IN``, ``BETWEEN``, ``IS NULL`` or a
    function, or a ``CASE`` result. A monotone predicate (``AND`` and ``OR`` over atoms whose
    operands are not boolean) is true in SQL exactly when it is true here, whatever makes a NULL
    in its value expressions, because an unknown atom and a false one both leave a conjunction
    or a disjunction of atoms short of true.
    """
    monotone = True
    another: Optional[str] = None
    pending = [tree]
    while pending:
        node = pending.pop()
        operands = _operands(node)
        if _negates(node) or _boolean_as_value(node, operands, bool_columns):
            monotone = False
        if another is None:
            another = _another_null(node)
        pending.extend(operands)
    return monotone, another


class _Predicate:
    """One checked predicate of a port, held until its rows are made.

    The expression language is two-valued: a comparison with NULL is false. SQL's row policies
    are three-valued, and a row is kept only when the predicate is true. For a predicate with no
    negation, and no boolean used as a value, the two agree whatever makes a NULL inside it. A
    predicate that is not monotone (see :func:`_null_analysis`) is accepted only when a column is
    its only source of NULL; a row in which a column it reads is NULL is then dropped, so no NULL
    arises while it is evaluated and its two-valued and three-valued results are equal.
    """

    __slots__ = ("_checked", "_drop_on_null", "_port", "_readers", "_rule", "text")

    def __init__(
        self,
        checked: Any,
        readers: Mapping[str, Callable[[Any], Any]],
        port: Port,
        rule: str,
        text: str,
        drop_on_null: Tuple[str, ...],
    ) -> None:
        self._checked = checked
        self._readers = readers
        self._port = port
        self._rule = rule
        self.text = text
        self._drop_on_null = drop_on_null

    def holds(self, row: Mapping[str, Any]) -> bool:
        if self._drop_on_null and any(row.get(c) is None for c in self._drop_on_null):
            return False
        try:
            return bool(self._checked.evaluate(_Row(row, self._readers)))
        except Exception:
            # The rows are this package's own, so this is a defect, never a diagnostic; the
            # view refuses rather than show a row a predicate could not judge, and says no more.
            raise _refuse(self._port, self._rule, "could not be evaluated on a row") from None


class _Scope:
    """The one-expose model a port's predicates are checked against, built on first use.

    A predicate text is parsed and checked once, however many rules carry it.
    """

    def __init__(self, port: Port) -> None:
        self._port = port
        self._model: Any = None
        self._readers: Dict[str, Callable[[Any], Any]] = {}
        self._bool_columns: frozenset = frozenset()
        self._known: Dict[str, _Predicate] = {}

    def predicate(self, text: str, rule: str) -> _Predicate:
        known = self._known.get(text)
        if known is not None:
            return known
        from flux_engine import expr2

        port = self._port
        if self._model is None:
            columns = {
                c.name: expr2.column_type(c.declared)
                for c in port.columns
                if isinstance(c.node, Scalar)
            }
            self._readers = {
                c.name: _reader(c.node) for c in port.columns if isinstance(c.node, Scalar)
            }
            self._bool_columns = frozenset(
                name for name, column in columns.items() if column.kind is expr2.Kind.BOOL
            )
            self._model = expr2.Model({port.id: expr2.Expose(port.id, columns)})
        try:
            parsed = expr2.parse(text, side=expr2.Side.CORE)
            checked = expr2.check(parsed, self._model, port.id, position=expr2.PREDICATE)
        except expr2.Expr2Error as error:
            raise _refuse(
                port, rule, f"is not a predicate over the port's scalar columns ({error.code.code})"
            ) from None
        drop: Tuple[str, ...] = ()
        monotone, another = _null_analysis(parsed.tree, self._bool_columns)
        if not monotone:
            if another is not None:
                raise _refuse(
                    port,
                    rule,
                    f"has a negation, or a boolean used as a value, and holds {another}, which "
                    "can make a NULL besides a column's: the view cannot match SQL's handling "
                    "of NULL for it",
                )
            drop = tuple(sorted({r.column for r in checked.reads}))
        made = _Predicate(checked, self._readers, port, rule, text, drop)
        self._known[text] = made
        return made


# ---------------------------------------------------------------------------
# Sensitivity
# ---------------------------------------------------------------------------


def _is_sensitive(port: Port, field: Field) -> bool:
    """Whether *field*, or any member inside it, is at a level the view withholds; an unknown
    level anywhere is ``FLX-3415``."""
    withheld = False
    pending = [field]
    while pending:
        current = pending.pop()
        level = current.sensitivity
        if level is not None:
            if level in _WITHHELD_LEVELS:
                withheld = True
            elif level not in _SHOWN_LEVELS:
                raise _refuse(
                    port,
                    f"the sensitivity of {current.where}",
                    "is not one of the FLUID sensitivity levels",
                )
        node = current.node
        if isinstance(node, Struct):
            pending.extend(node.fields)
        elif isinstance(node, Array):
            pending.append(node.element)
        elif isinstance(node, MapOf):
            pending.extend((node.key, node.value))
    return withheld


# ---------------------------------------------------------------------------
# One port
# ---------------------------------------------------------------------------


def _masking_step(rule: _Masking, name: str, stand_ins: StandIns) -> Tuple[Step, Growth]:
    if rule.strategy == "mask":
        keep_first, keep_last = rule.keep_first, rule.keep_last
        return (lambda v: mask_text(v, keep_first, keep_last)), (lambda n: n)
    if rule.strategy == "hash":
        return stand_ins.hash, (lambda n: _HASH_JSON)
    if rule.strategy == "tokenize":
        return stand_ins.token, (lambda n: _TOKEN_JSON)
    return (lambda v: stand_ins.encrypt(v, name)), _encrypt_json


def _restriction_step(kind: str, stand_ins: StandIns) -> Tuple[Step, Growth]:
    if kind == "nullify":
        return (lambda v: None), (lambda n: _NULL_JSON)
    if kind == "last_four":

        def last_four(value: str) -> str:
            return stand_ins.hash(value) if len(value) <= 4 else "XXXXX" + value[-4:]

        return last_four, (lambda n: _FOUR_JSON)

    def first_four(value: str) -> str:
        return stand_ins.hash(value) if len(value) <= 4 else value[:4] + "XXXXX"

    return first_four, (lambda n: _FOUR_JSON)


def _verdict(rules: Sequence[_Restriction], principal: Optional[str]) -> Tuple[str, Optional[str]]:
    """What the restrictions naming one column do for *principal*: ``("withheld", None)``,
    ``("mask", kind)`` or ``("shown", None)``.

    A column any restriction names is restricted. With no principal it is withheld. With one,
    a deny beats a mask and a mask beats an allow among the restrictions that name that
    principal (the first mask declared wins); a principal no restriction names reads the column
    unless some allow names it, which makes it readable only by the principals that allow names.
    """
    if principal is None:
        return "withheld", None
    mine = [r for r in rules if r.principal == nfc(principal)]
    if mine:
        if any(r.access == "deny" for r in mine):
            return "withheld", None
        masks = [r for r in mine if r.access == "mask"]
        if masks:
            return "mask", masks[0].mask
        return "shown", None
    if any(r.access == "allow" for r in rules):
        return "withheld", None
    return "shown", None


class _Policy:
    """One port's policy as read and checked for shape, before any predicate is parsed."""

    def __init__(
        self,
        port: Port,
        masking: Dict[str, List[_Masking]],
        restrictions: Dict[str, List[_Restriction]],
        filters: List[_Filter],
        row_level: Optional[str],
    ) -> None:
        self.port = port
        self.masking = masking
        self.restrictions = restrictions
        self.filters = filters
        self.row_level = row_level

    def chosen(self, principal: Optional[str]) -> List[_Filter]:
        return [f for f in self.filters if principal is None or f.principal == nfc(principal)]

    def texts(self) -> List[str]:
        """Every predicate text, each once, in the order the policy states them."""
        found = [] if self.row_level is None else [self.row_level]
        found += [f.where for f in self.filters]
        return list(dict.fromkeys(found))


def _read_policy(port: Port, principal: Optional[str]) -> _Policy:
    columns_by_name = {c.name: c for c in port.columns}
    known = _POLICY_KEYS_BY_RULE
    policy = _section(port, "policy", port.policy, keys=known["policy"])
    privacy = _section(port, "policy.privacy", policy.get("privacy"), keys=known["policy.privacy"])
    authz = _section(port, "policy.authz", policy.get("authz"), keys=known["policy.authz"])
    masking = _masking(port, columns_by_name, privacy.get("masking"))
    restrictions = _restrictions(port, columns_by_name, authz.get("columnRestrictions"))
    filters = _filters(port, authz.get("rowFilters"))
    row_level = privacy.get("rowLevelPolicy")
    expression: Optional[str] = None
    if row_level is not None:
        rule = "privacy.rowLevelPolicy"
        expression = _text(
            port,
            rule,
            "an expression",
            _section(port, rule, row_level, keys=known[rule]).get("expression"),
        )
    if principal is not None:
        declared = {r.principal for rules in restrictions.values() for r in rules}
        declared.update(f.principal for f in filters)
        asked = nfc(principal)
        if asked not in declared and any(_reads_alike(d, asked) for d in declared):
            raise _refuse(
                port,
                "the principal",
                "differs from a declared principal only in case or in compatibility form "
                "(full-width letters, ligatures)",
            )
    return _Policy(port, masking, restrictions, filters, expression)


def plan_ports(
    ports: Sequence[Port],
    principal: Optional[str],
    stand_ins: StandIns,
    check_deadline: Callable[[], None],
) -> List[PortView]:
    """The whole view of every port, decided before any row is made.

    ``FLX-3415`` for a policy or a sensitivity it cannot apply, ``FLX-3414`` for a policy list or
    the predicate text past the bound. Every row filter of every port is checked, whichever
    principal is asked for, and the deadline is checked between ports and between predicates.
    """
    policies = [_read_policy(p, principal) for p in ports]
    text = sum(len(t) for policy in policies for t in policy.texts())
    if text > BOUNDS.max_predicate_text:
        raise FluxError(
            FLX_3414,
            f"the policies of the ports sampled hold {text} code points of predicate text, above "
            f"the {BOUNDS.max_predicate_text} a sample parses; sample fewer ports",
        )
    return [_plan_port(policy, principal, stand_ins, check_deadline) for policy in policies]


def _plan_port(
    policy: _Policy,
    principal: Optional[str],
    stand_ins: StandIns,
    check_deadline: Callable[[], None],
) -> PortView:
    port = policy.port
    check_deadline()
    scope = _Scope(port)
    compiled: Dict[str, _Predicate] = {}
    if policy.row_level is not None:
        compiled[policy.row_level] = scope.predicate(policy.row_level, "privacy.rowLevelPolicy")
    for item in policy.filters:
        if item.where not in compiled:
            check_deadline()
            compiled[item.where] = scope.predicate(item.where, item.rule)
    chosen = policy.chosen(principal)
    evaluated = [] if policy.row_level is None else [policy.row_level]
    evaluated += [f.where for f in chosen]
    predicates = [compiled[text] for text in dict.fromkeys(evaluated)]

    views: Dict[str, ColumnView] = {}
    for field in port.columns + port.key_columns:
        view = _column_view(
            port,
            field,
            policy.masking.get(field.name, ()),
            policy.restrictions.get(field.name),
            principal,
            stand_ins,
        )
        if view is not None:
            views[field.name] = view
    return PortView(
        port, views, predicates, [f.label for f in chosen], policy.row_level is not None
    )


def _column_view(
    port: Port,
    field: Field,
    masks: Sequence[_Masking],
    rules: Optional[Sequence[_Restriction]],
    principal: Optional[str],
    stand_ins: StandIns,
) -> Optional[ColumnView]:
    sensitive = _is_sensitive(port, field)
    steps: List[Step] = []
    growth: List[Growth] = []
    treatment: Optional[Treatment] = None
    for rule in masks:
        step, grow = _masking_step(rule, field.name, stand_ins)
        steps.append(step)
        growth.append(grow)
        treatment = Treatment("masking", rule.strategy)
    if rules:
        verdict, kind = _verdict(rules, principal)
        if verdict == "withheld":
            return ColumnView(Treatment("restriction", "withheld"), True)
        if verdict == "mask":
            assert kind is not None
            step, grow = _restriction_step(kind, stand_ins)
            steps.append(step)
            growth.append(grow)
            treatment = Treatment("restriction", kind)
    if treatment is None:
        return ColumnView(Treatment("sensitivity", "withheld"), True) if sensitive else None
    return ColumnView(treatment, False, tuple(steps), tuple(growth))
