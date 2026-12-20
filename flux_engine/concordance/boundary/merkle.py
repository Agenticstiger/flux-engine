# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``C1``: the per-column commitment -- SEAM-FIDELITY-SPEC §4.

    **C1**: per-column Merkle root (sha256 in v0.1; the leaf function is a
    port so it can become circuit-friendly later) over fixed-point-encoded
    values padded to ``records.max`` with the reserved padding encoding;
    nulls carry the null encoding; a validity flag per position.

Seven choices, each made because the alternative is a way for the
commitment to say less than it appears to.

**Padding to ``records.max``, always.** The tree's shape is a function of
the declaration, not of the data, so the commitment's shape leaks nothing
about how many records the state holds. The count travels separately, as
§4's "record count (or declared range)", where the owner can choose.

**Three leaf statuses, not two.** ``present``, ``null`` and ``padding``
are distinct reserved encodings, and each carries its own validity flag.
If padding reused the null encoding, a state could be extended with nulls
and keep its root; if null reused the zero value, a null would be
indistinguishable from a real zero.

**A fixed body width per column.** Every leaf of one column has the same
length, so no leaf's preimage can be a prefix of another's. A ``RANGE``
column's body is its grid value in two's-complement big-endian at a width
derived from the declared range; a ``SUPPORT`` column's body is the
sha256 of its NFC bytes, which is fixed-width by construction and is what
lets a categorical column be committed in the same tree as a numeric one.

**A mask of the state, the column and the position in every record leaf.** A leaf is
hashed together with a mask that is a function of a secret of the state and
the column and of the leaf's own position (:func:`leaf_mask`), so a root is a
function of the column's values and of secrets that never leave the boundary:
it hides the values and still binds them, two positions that hold one value
have two different leaves, and a record leaf that is opened discloses its own
mask and no other. The column secret is derived from the state's blinding value
(:func:`leaf_secret`), so it is exactly as secret as that value, is stable for
a record set and needs nothing more in the store.

**Padding is derived from the secret and the position.** A position at or past
the record count carries the padding encoding, and its mask is derived from the
column's secret and the position (:func:`padding_mask`). A run of ``2 ** k``
aligned padding positions, the range of one node, is one node of its own,
:func:`padding_node`, derived from the secret, the level and the node's place
and not hashed up from the level below, so no padding node can be computed from
another and no two of them are equal. The fold (:func:`fold_with_padding`)
takes only the largest such nodes that lie beside the records, so a commitment
costs time and memory in the records it holds and the depth of the tree, not in
``records.max``. The root shows nothing about the record count, and the path of
one opened record leaf shows no padding node that relates to another; two
openings hold the same padding node only where it stands beside both paths.

**Domain-separated node hashing.** A leaf is hashed under a different
prefix from an internal node, so no internal node's preimage can be
mistaken for a leaf's -- the standard second-preimage separation.

**No duplicate promotion at an odd level.** The leaf count is fixed at
``records.max`` and committed, and the tree is padded up to a power of two
with a reserved empty-node constant rather than by duplicating the last
node, so two different leaf lists cannot produce one root.

Nothing here reads a clock, draws randomness, or holds state.
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Protocol, Sequence, Tuple, runtime_checkable

from flux_engine.concordance.errors import FLX_5035
from flux_engine.core.canonical import nfc, sha256_hex
from flux_engine.core.errors import FluxError
from flux_stats.fixedpoint import Grid, Interval

__all__ = [
    "CATEGORY_BODY_BYTES",
    "ColumnCommitment",
    "EMPTY_NODE",
    "LEAF_MASK_LABEL",
    "LEAF_PREFIX",
    "LEAF_PAD_LABEL",
    "LEAF_SECRET_BYTES",
    "LEAF_SECRET_LABEL",
    "MAX_LEVEL",
    "NODE_PAD_LABEL",
    "PAD_NODE_PREFIX",
    "LeafFunction",
    "LeafStatus",
    "NODE_PREFIX",
    "Sha256Leaf",
    "category_body",
    "commit_column",
    "fold_with_padding",
    "leaf_mask",
    "leaf_preimage",
    "leaf_secret",
    "merkle_root",
    "padding_mask",
    "padding_node",
    "order_commitments",
    "units_body",
    "units_body_width",
]

#: Domain tag on the preimage of every leaf. Carries the commitment's
#: version so a later leaf function is a different tag, not a silent
#: reinterpretation of the same bytes.
LEAF_PREFIX = b"flux-fidelity-leaf/2\x00"

#: Domain tag of the derivation of a column's leaf secret from the state's blinding value.
LEAF_SECRET_LABEL = b"flux-fidelity-leaf-secret/2\x00"

#: Domain tag of the derivation of one leaf's mask from the column's secret.
LEAF_MASK_LABEL = b"flux-fidelity-leaf-mask/2\x00"

#: The length of a leaf secret and of a leaf mask: one HMAC-SHA256 output.
LEAF_SECRET_BYTES = 32

#: Domain tag of the derivation of a column's one padding mask from the column's secret.
LEAF_PAD_LABEL = b"flux-fidelity-leaf-pad/2\x00"

#: Domain tag of the derivation of the node that stands for a run of padding at one level.
NODE_PAD_LABEL = b"flux-fidelity-node-pad-key/2\x00"

#: The deepest tree a commitment folds: ``records.max`` is far below ``2 ** 64``.
MAX_LEVEL = 64

#: Prefix a padding node is hashed under, so it is no leaf and no ordinary internal node.
PAD_NODE_PREFIX = b"flux-fidelity-node-pad/2\x00"

#: The shortest blinding value a leaf secret is derived from: the length ``commit_state`` already
#: holds every blinding value to.
LEAF_KEY_MINIMUM_BYTES = 32

#: Domain tag on the preimage of every internal node.
NODE_PREFIX = b"flux-fidelity-node/1\x00"

#: The reserved digest of a node with no leaves beneath it, used to pad a
#: level up to a power of two. A fixed constant rather than a duplicated
#: sibling, so the tree shape is determined by the leaf count alone.
EMPTY_NODE = sha256_hex(b"flux-fidelity-empty/1")

#: The body width of a ``SUPPORT`` column's leaf: one sha256 digest.
CATEGORY_BODY_BYTES = 32


class LeafStatus(Enum):
    """What one position of a committed column holds.

    The byte value is part of the leaf preimage, so the three statuses are
    three different commitments to the same position and none can be
    substituted for another.
    """

    PRESENT = 0
    NULL = 1
    PADDING = 2


@runtime_checkable
class LeafFunction(Protocol):
    """The hash a leaf and an internal node are taken under.

    §4 keeps this a port "so it can become circuit-friendly later". The
    v0.1 implementation is :class:`Sha256Leaf`; anything else is a
    different commitment and says so through :attr:`name`, which travels
    in the committed state.
    """

    @property
    def name(self) -> str:
        """The function's wire name, recorded with every commitment."""

    def __call__(self, data: bytes) -> str:
        """Return the hex digest of *data*."""


@dataclass(frozen=True)
class Sha256Leaf:
    """The leaf function: sha256 of its input, hex-encoded.

    Hashes a leaf preimage (which holds a mask derived from a secret and a position), an internal
    node and a padding node alike; what tells them apart is the prefix of the input.
    """

    name: str = "sha256-keyed/2"

    def __call__(self, data: bytes) -> str:
        return sha256_hex(data)


def units_body_width(grid: Grid, interval: Interval) -> int:
    """The fixed byte width a ``RANGE`` column's grid values commit at.

    Derived from the declared range and the grid, with one extra bit
    reserved for the sign, and at least one byte so a degenerate range
    still commits to something.
    """
    magnitude = max(
        abs(grid.quantise(interval.lo, subject="range.min")),
        abs(grid.quantise(interval.hi, subject="range.max")),
    )
    return max(1, (magnitude.bit_length() + 8) // 8)


def units_body(units: int, width: int) -> bytes:
    """A grid value as a fixed-width two's-complement big-endian body."""
    try:
        return units.to_bytes(width, "big", signed=True)
    except OverflowError:
        raise FluxError(
            FLX_5035,
            f"an encoded value needs more than the column's committed width of {width} bytes",
        ) from None


def category_body(value: str) -> bytes:
    """A categorical value's fixed-width body: sha256 of its NFC bytes."""
    return bytes.fromhex(sha256_hex(nfc(value).encode("utf-8")))


def leaf_secret(blinding: bytes, column: str) -> bytes:
    """The secret one column's leaves are hashed with, derived from the state's blinding value.

    HMAC-SHA256 keyed by *blinding* over the label, the number of UTF-8 bytes of the column's NFC
    name as four big-endian bytes, and those bytes, so a column's secret is a function of the state
    and of the column and of nothing else, and two columns never share one. It is exactly as
    secret as the blinding value, which never leaves the boundary.
    """
    if len(blinding) < LEAF_KEY_MINIMUM_BYTES or len(set(blinding)) == 1:
        raise FluxError(
            FLX_5035,
            f"a leaf secret is derived from a blinding value of at least {LEAF_KEY_MINIMUM_BYTES} "
            "bytes that is not one repeated byte",
        )
    try:
        name = nfc(column).encode("utf-8")
    except UnicodeEncodeError:
        raise FluxError(FLX_5035, "a committed column name is not Unicode text") from None
    return hmac.digest(blinding, LEAF_SECRET_LABEL + len(name).to_bytes(4, "big") + name, "sha256")


def leaf_mask(secret: bytes, index: int) -> bytes:
    """The mask of the leaf at *index*: HMAC-SHA256 keyed by the column's *secret*.

    Over the label and the index as eight big-endian bytes. A leaf that is opened discloses its
    mask and nothing that is the mask of another position.
    """
    _check_secret(secret)
    _check_whole(index, "leaf position", 1 << 64)
    return hmac.digest(secret, LEAF_MASK_LABEL + index.to_bytes(8, "big"), "sha256")


def _check_secret(secret: bytes) -> None:
    if not isinstance(secret, bytes) or len(secret) != LEAF_SECRET_BYTES:
        raise FluxError(FLX_5035, f"a leaf secret is {LEAF_SECRET_BYTES} bytes")


def _check_whole(value: int, name: str, limit: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < limit:
        raise FluxError(FLX_5035, f"a {name} is a whole number from 0 below {limit}")


def padding_mask(secret: bytes, index: int) -> bytes:
    """The mask of the padding leaf at *index*: HMAC-SHA256 keyed by the column's *secret*.

    Over the label and the index as eight big-endian bytes, so no two padding positions of a
    column share a mask, and no padding mask is a mask of a position that holds a record
    (:func:`leaf_mask` uses another label and a longer input).
    """
    _check_secret(secret)
    _check_whole(index, "leaf position", 1 << 64)
    return hmac.digest(secret, LEAF_PAD_LABEL + index.to_bytes(8, "big"), "sha256")


def padding_node(
    secret: bytes, level: int, index: int, width: int, leaf_function: LeafFunction
) -> str:
    """The node that stands for the ``2 ** level`` padding positions that start at ``index << level``.

    At level 0 it is the padding leaf of position *index*. Above that it is not the hash of two
    lower nodes, which anyone could compute from one of them: it is the leaf function over
    :data:`PAD_NODE_PREFIX` and HMAC-SHA256 keyed by the column's *secret* over
    :data:`NODE_PAD_LABEL`, *level* as four big-endian bytes and *index* as eight. So each
    padding node of a column differs from every other and from any hash of them, for anyone who
    lacks the secret, and two openings that hold a padding node of the same place hold the same
    value only because it is the same node.
    """
    _check_secret(secret)
    _check_whole(level, "level", MAX_LEVEL + 1)
    _check_whole(index, "node position", 1 << 64)
    _check_whole(width, "column width", 1 << 16)
    if level == 0:
        return leaf_function(
            leaf_preimage(LeafStatus.PADDING, None, width, secret=secret, index=index)
        )
    key = hmac.digest(
        secret, NODE_PAD_LABEL + level.to_bytes(4, "big") + index.to_bytes(8, "big"), "sha256"
    )
    return leaf_function(PAD_NODE_PREFIX + key)


def leaf_preimage(
    status: LeafStatus, body: Optional[bytes], width: int, *, secret: bytes, index: int
) -> bytes:
    """The bytes one committed position is hashed over.

    ``LEAF_PREFIX || mask || status || validity || body``, the mask being
    :func:`leaf_mask` of the column's *secret* and the position's *index*, and
    :data:`LEAF_SECRET_BYTES` long, except at a ``padding`` position, whose mask is
    :func:`padding_mask` of the secret and the index. A ``null`` or ``padding`` position
    carries the reserved all-zero body together with its own status byte and a validity flag of
    zero, so its preimage differs from a present zero in two places rather than none.
    """
    if status is LeafStatus.PADDING:
        mask = padding_mask(secret, index)
    else:
        mask = leaf_mask(secret, index)
    head = LEAF_PREFIX + mask + bytes([status.value])
    if status is LeafStatus.PRESENT:
        if body is None:
            raise FluxError(FLX_5035, "a present position carries a value")
        if len(body) != width:
            raise FluxError(
                FLX_5035,
                f"a committed body is {len(body)} bytes where the column commits at {width}",
            )
        return head + b"\x01" + body
    if body is not None:
        raise FluxError(FLX_5035, f"a {status.name.lower()} position carries no value")
    return head + b"\x00" + bytes(width)


def merkle_root(leaves: Sequence[str], leaf_function: LeafFunction) -> str:
    """Fold *leaves* (already hashed) into one root.

    The level is padded up to a power of two with :data:`EMPTY_NODE`, then
    folded pairwise under :data:`NODE_PREFIX`. An empty list has the empty
    node as its root, which is the honest answer for a column with no
    committed positions -- and is refused earlier, by ``records.min``.
    """
    if not leaves:
        return EMPTY_NODE
    level: List[str] = list(leaves)
    width = 1
    while width < len(level):
        width *= 2
    level.extend([EMPTY_NODE] * (width - len(level)))
    while len(level) > 1:
        level = [
            leaf_function(NODE_PREFIX + bytes.fromhex(level[i]) + bytes.fromhex(level[i + 1]))
            for i in range(0, len(level), 2)
        ]
    return level[0]


def fold_with_padding(
    leaves: Sequence[str],
    padded_to: int,
    padding_at: Callable[[int, int], str],
    leaf_function: LeafFunction,
) -> str:
    """The root of *padded_to* positions, the first ``len(leaves)`` given and the rest padding.

    A node whose range holds a given leaf is the hash of its two children under
    :data:`NODE_PREFIX`. A node whose range holds only padding, and lies within *padded_to*, is
    ``padding_at(level, index)`` (see :func:`padding_node`); a node wholly beyond *padded_to* is
    :data:`EMPTY_NODE`, which fills the level up to a power of two. No list of every position is
    built, so the work is in ``len(leaves)`` and in the depth of the tree.
    """
    if isinstance(padded_to, bool) or not isinstance(padded_to, int):
        raise FluxError(FLX_5035, "the leaf count must be a whole number")
    if padded_to < 0 or len(leaves) > padded_to:
        raise FluxError(
            FLX_5035,
            f"{len(leaves)} leaves do not fit in {padded_to} positions",
        )
    if padded_to == 0:
        return EMPTY_NODE
    size = 1
    while size < padded_to:
        size *= 2
    depth = size.bit_length() - 1

    def pair(left: str, right: str) -> str:
        return leaf_function(NODE_PREFIX + bytes.fromhex(left) + bytes.fromhex(right))

    empty = [EMPTY_NODE]
    for _ in range(depth):
        empty.append(pair(empty[-1], empty[-1]))

    def blank(level: int, index: int) -> str:
        """The node of a range that holds no given leaf: padding, empty, or the two mixed."""
        low = index << level
        if low >= padded_to:
            return empty[level]
        if low + (1 << level) <= padded_to:
            return padding_at(level, index)
        return pair(blank(level - 1, 2 * index), blank(level - 1, 2 * index + 1))

    nodes: List[str] = list(leaves)
    for level in range(depth):
        following = (len(nodes) + 1) // 2
        folded: List[str] = []
        for index in range(following):
            left = nodes[2 * index]
            right = (
                nodes[2 * index + 1] if 2 * index + 1 < len(nodes) else blank(level, 2 * index + 1)
            )
            folded.append(pair(left, right))
        nodes = folded
    return nodes[0] if nodes else blank(depth, 0)


@dataclass(frozen=True)
class ColumnCommitment:
    """One column's ``C1`` and the shape it was taken over.

    ``present_count`` and ``null_count`` stay inside the boundary: they
    are not part of :meth:`to_document`, because §4's list of what leaves
    is closed and a per-column null count is not on it.
    """

    column: str
    root: str
    leaf_count: int
    present_count: int
    null_count: int
    leaf_function: str

    def to_document(self) -> Dict[str, Any]:
        """The canonical form that travels in the committed state."""
        return {
            "column": self.column,
            "root": f"sha256:{self.root}",
            "leafCount": self.leaf_count,
            "leafFunction": self.leaf_function,
        }


def commit_column(
    *,
    column: str,
    bodies: Sequence[Optional[bytes]],
    padded_to: int,
    width: int,
    secret: bytes,
    leaf_function: Optional[LeafFunction] = None,
) -> ColumnCommitment:
    """Take one column's ``C1`` over *bodies*, padded to *padded_to*.

    *bodies* carries one entry per committed record, in the committed
    order: the fixed-width body for a present value, ``None`` for a null.
    Positions beyond the record count up to *padded_to* carry the padding
    encoding, a mask of its own (:func:`padding_mask`); every position that holds a record
    is masked by *secret* (see :func:`leaf_secret`) and its own index.
    Refuses (``FLX-5035``) a record set larger than the declared
    ``records.max``, since committing more positions than declared would
    make the tree's shape a function of the data.
    """
    function: LeafFunction = leaf_function if leaf_function is not None else Sha256Leaf()
    if isinstance(padded_to, bool) or not isinstance(padded_to, int):
        raise FluxError(FLX_5035, f"column {column!r}: the leaf count must be a whole number")
    if not isinstance(secret, bytes) or len(secret) != LEAF_SECRET_BYTES:
        raise FluxError(
            FLX_5035, f"column {column!r}: the leaf secret must be {LEAF_SECRET_BYTES} bytes"
        )
    if function.name == "sha256":
        raise FluxError(
            FLX_5035,
            "a leaf function names itself: 'sha256' is the name of the leaf function of version 1 "
            "of the record, whose leaves have another layout",
        )
    _check_whole(width, "column width", 1 << 16)
    if len(bodies) > padded_to:
        raise FluxError(
            FLX_5035,
            f"column {column!r}: {len(bodies)} records exceed the declared records.max "
            f"of {padded_to}",
        )
    leaves: List[str] = []
    present = 0
    nulls = 0
    for index, body in enumerate(bodies):
        if body is None:
            nulls += 1
            status = LeafStatus.NULL
        else:
            present += 1
            status = LeafStatus.PRESENT
        leaves.append(function(leaf_preimage(status, body, width, secret=secret, index=index)))
    return ColumnCommitment(
        column=column,
        root=fold_with_padding(
            leaves,
            padded_to,
            lambda level, node_index: padding_node(secret, level, node_index, width, function),
            function,
        ),
        leaf_count=padded_to,
        present_count=present,
        null_count=nulls,
        leaf_function=function.name,
    )


def order_commitments(
    commitments: Sequence[ColumnCommitment],
) -> Tuple[ColumnCommitment, ...]:
    """Order per-column commitments by column name.

    Every artefact this package builds is iterated in one order, so two
    runs over one record set produce one committed state byte for byte.
    """
    return tuple(sorted(commitments, key=lambda entry: entry.column))
