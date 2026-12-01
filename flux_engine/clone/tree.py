# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The Merkle tree behind a clone's tree head (RFC 9162 section 2.1, Certificate Transparency v2).

This is the tree head of ADR 0043 section 3 and RFC-11. It is not RFC-09's file tree: that tree's
leaf holds a path, and its empty root differs. Here a leaf is the hash of raw leaf input behind a
``0x00`` byte, an interior node is the hash of its two children behind a ``0x01`` byte, and the
empty tree has the hash of the empty string as its root. A tree of ``n`` leaves splits at ``k``, the
largest power of two strictly less than ``n``.

The module gives the root of a list of leaves, inclusion proofs (section 2.1.3) and consistency
proofs (section 2.1.4) with their verifiers, and a compact right edge. The edge holds one node hash
for each set bit of the tree's size, highest subtree first, so a writer can append a leaf and read
the new root without keeping the leaves. It follows transparency-dev/merkle's compact range
(Apache-2.0) at the tree's left end; no code is copied.

Every function is pure and uses only the standard library.
"""

from __future__ import annotations

from typing import List, Sequence, Tuple

from flux_engine.core.canonical import sha256_hex

__all__ = [
    "EMPTY_ROOT",
    "consistency_proof",
    "edge_append",
    "edge_of",
    "edge_root",
    "inclusion_proof",
    "leaf_hash",
    "node_hash",
    "root",
    "verify_consistency",
    "verify_inclusion",
]

#: The root of a tree with no leaves: the hash of the empty string.
EMPTY_ROOT: bytes = bytes.fromhex(sha256_hex(b""))


def leaf_hash(data: bytes) -> bytes:
    """Hash one raw leaf input, behind the leaf prefix byte."""
    return bytes.fromhex(sha256_hex(b"\x00" + data))


def node_hash(left: bytes, right: bytes) -> bytes:
    """Hash two child hashes into their parent, behind the node prefix byte."""
    return bytes.fromhex(sha256_hex(b"\x01" + left + right))


def _split(n: int) -> int:
    """The largest power of two strictly less than ``n`` (``n`` is at least 2)."""
    return 1 << ((n - 1).bit_length() - 1)


def root(leaves: Sequence[bytes]) -> bytes:
    """The Merkle Tree Hash of raw leaf inputs; the empty tree gives ``EMPTY_ROOT``."""
    if not leaves:
        return EMPTY_ROOT
    return _mth(leaves, 0, len(leaves))


def _mth(leaves: Sequence[bytes], lo: int, hi: int) -> bytes:
    """The Merkle Tree Hash of ``leaves[lo:hi]``, which is not empty."""
    n = hi - lo
    if n == 1:
        return leaf_hash(leaves[lo])
    k = _split(n)
    return node_hash(_mth(leaves, lo, lo + k), _mth(leaves, lo + k, hi))


# The compact right edge.


def _popcount(n: int) -> int:
    return bin(n).count("1")


def _check_edge(edge: Sequence[bytes], size: int) -> None:
    if size < 0:
        raise ValueError("a tree size cannot be negative")
    if len(edge) != _popcount(size):
        raise ValueError("an edge holds one hash for each set bit of the tree size")


def edge_append(
    edge: Sequence[bytes], size: int, leaf_input: bytes
) -> Tuple[Tuple[bytes, ...], int]:
    """Add one leaf to a tree of ``size`` leaves; give the new edge and the new size."""
    _check_edge(edge, size)
    kept = list(edge)
    carry = leaf_hash(leaf_input)
    n = size
    while n & 1:
        carry = node_hash(kept.pop(), carry)
        n >>= 1
    kept.append(carry)
    return tuple(kept), size + 1


def edge_root(edge: Sequence[bytes], size: int) -> bytes:
    """The root of a tree from its edge; ``EMPTY_ROOT`` for size zero."""
    _check_edge(edge, size)
    if size == 0:
        return EMPTY_ROOT
    acc = edge[-1]
    for h in reversed(edge[:-1]):
        acc = node_hash(h, acc)
    return acc


def edge_of(leaves: Sequence[bytes]) -> Tuple[bytes, ...]:
    """The edge of a tree built from raw leaf inputs."""
    edge: Tuple[bytes, ...] = ()
    size = 0
    for leaf in leaves:
        edge, size = edge_append(edge, size, leaf)
    return edge


# Inclusion proofs (RFC 9162 sections 2.1.3.1 and 2.1.3.2).


def inclusion_proof(leaves: Sequence[bytes], index: int) -> List[bytes]:
    """The audit path of the leaf at ``index``, from the leaf upward."""
    if not 0 <= index < len(leaves):
        raise ValueError("the leaf index is outside the tree")
    return _path(leaves, index, 0, len(leaves))


def _path(leaves: Sequence[bytes], m: int, lo: int, hi: int) -> List[bytes]:
    n = hi - lo
    if n == 1:
        return []
    k = _split(n)
    if m < k:
        return _path(leaves, m, lo, lo + k) + [_mth(leaves, lo + k, hi)]
    return _path(leaves, m - k, lo + k, hi) + [_mth(leaves, lo, lo + k)]


def verify_inclusion(
    leaf_input: bytes, index: int, size: int, proof: Sequence[bytes], root: bytes
) -> bool:
    """Check that ``leaf_input`` sits at ``index`` in the tree of ``size`` leaves with ``root``."""
    if index < 0 or index >= size:
        return False
    fn = index
    sn = size - 1
    r = leaf_hash(leaf_input)
    for p in proof:
        if sn == 0:
            return False
        if fn & 1 or fn == sn:
            r = node_hash(p, r)
            if not fn & 1:
                while not fn & 1 and fn != 0:
                    fn >>= 1
                    sn >>= 1
        else:
            r = node_hash(r, p)
        fn >>= 1
        sn >>= 1
    return sn == 0 and r == root


# Consistency proofs (RFC 9162 sections 2.1.4.1 and 2.1.4.2).


def consistency_proof(leaves: Sequence[bytes], old_size: int) -> List[bytes]:
    """The proof that the first ``old_size`` leaves are a prefix of ``leaves``.

    A proof for an empty old tree, or for an old tree as large as the new one, is empty.
    """
    n = len(leaves)
    if old_size < 0 or old_size > n:
        raise ValueError("the old size must lie between zero and the tree size")
    if old_size == 0 or old_size == n:
        return []
    return _subproof(leaves, old_size, 0, n, True)


def _subproof(leaves: Sequence[bytes], m: int, lo: int, hi: int, whole: bool) -> List[bytes]:
    n = hi - lo
    if m == n:
        return [] if whole else [_mth(leaves, lo, hi)]
    k = _split(n)
    if m <= k:
        return _subproof(leaves, m, lo, lo + k, whole) + [_mth(leaves, lo + k, hi)]
    return _subproof(leaves, m - k, lo + k, hi, False) + [_mth(leaves, lo, lo + k)]


def verify_consistency(
    old_size: int, new_size: int, old_root: bytes, new_root: bytes, proof: Sequence[bytes]
) -> bool:
    """Check that the tree of ``old_size`` leaves and ``old_root`` is a prefix of the new tree."""
    if old_size < 0 or old_size > new_size:
        return False
    if old_size == new_size:
        return len(proof) == 0 and old_root == new_root
    if old_size == 0:
        return len(proof) == 0
    path = list(proof)
    if old_size & (old_size - 1) == 0:
        path.insert(0, old_root)
    if not path:
        return False
    fn = old_size - 1
    sn = new_size - 1
    while fn & 1:
        fn >>= 1
        sn >>= 1
    fr = sr = path[0]
    for c in path[1:]:
        if sn == 0:
            return False
        if fn & 1 or fn == sn:
            fr = node_hash(c, fr)
            sr = node_hash(c, sr)
            if not fn & 1:
                while not fn & 1 and fn != 0:
                    fn >>= 1
                    sn >>= 1
        else:
            sr = node_hash(sr, c)
        fn >>= 1
        sn >>= 1
    return fr == old_root and sr == new_root and sn == 0
