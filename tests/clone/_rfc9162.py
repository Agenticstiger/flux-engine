# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A checker of RFC 9162 proofs that shares nothing with ``flux_engine.clone.tree``.

It is written from the RFC's own definitions, section 2.1.1 (the tree head), 2.1.3 (the audit path)
and 2.1.4 (the consistency proof), and it checks a proof by the recursion that builds it, not by the
bit arithmetic of the verification algorithms of sections 2.1.3.2 and 2.1.4.2 that ``tree.py``
follows. It takes plain bytes and the standard library's SHA-256, and imports nothing of the engine,
so a proof that passes here and in ``tree.py`` was checked twice by code that cannot share a fault.
"""

from __future__ import annotations

import hashlib
from typing import List, Optional, Sequence, Tuple


def _sha(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def mth(entries: Sequence[bytes]) -> bytes:
    """MTH(D[n]) of section 2.1.1, from raw entries."""
    if not entries:
        return _sha(b"")
    if len(entries) == 1:
        return _sha(b"\x00" + entries[0])
    k = 1
    while k * 2 < len(entries):
        k *= 2
    return _sha(b"\x01" + mth(entries[:k]) + mth(entries[k:]))


def _climb(index: int, size: int, leaf_hash: bytes, path: List[bytes]) -> Optional[bytes]:
    """The root of the tree of *size* leaves, rebuilt from the leaf at *index* and the audit *path*.

    The path of section 2.1.3.1 is PATH(m, D[n]) = PATH(m, D[0:k]) + [MTH(D[k:n])] when m < k, and
    PATH(m - k, D[k:n]) + [MTH(D[0:k])] otherwise, so its last element is the sibling of the
    outermost split. This takes it from the end and recurses into the half the leaf is in.
    """
    if size == 1:
        return leaf_hash if not path else None
    if not path:
        return None
    k = 1
    while k * 2 < size:
        k *= 2
    sibling = path[-1]
    if index < k:
        inner = _climb(index, k, leaf_hash, path[:-1])
        return None if inner is None else _sha(b"\x01" + inner + sibling)
    inner = _climb(index - k, size - k, leaf_hash, path[:-1])
    return None if inner is None else _sha(b"\x01" + sibling + inner)


def inclusion_holds(
    leaf_input: bytes, index: int, size: int, path: Sequence[bytes], root: bytes
) -> bool:
    """Whether *leaf_input* is leaf *index* of the tree of *size* leaves whose head is *root*."""
    if not 0 <= index < size:
        return False
    rebuilt = _climb(index, size, _sha(b"\x00" + leaf_input), list(path))
    return rebuilt is not None and rebuilt == root


def _both(
    old_size: int, new_size: int, proof: List[bytes], old_root: bytes, whole: bool
) -> Optional[Tuple[bytes, bytes]]:
    """The old and the new root that SUBPROOF(m, D[n], b) of section 2.1.4.1 rebuilds from *proof*.

    ``whole`` is the RFC's ``b``: true while the old tree is still the left edge of the whole tree,
    where its root is known and not in the proof.
    """
    if old_size == new_size:
        if whole:
            return (old_root, old_root) if not proof else None
        return (proof[0], proof[0]) if len(proof) == 1 else None
    if not proof:
        return None
    k = 1
    while k * 2 < new_size:
        k *= 2
    sibling = proof[-1]
    rest = proof[:-1]
    if old_size <= k:
        inner = _both(old_size, k, rest, old_root, whole)
        if inner is None:
            return None
        return inner[0], _sha(b"\x01" + inner[1] + sibling)
    inner = _both(old_size - k, new_size - k, rest, old_root, False)
    if inner is None:
        return None
    return _sha(b"\x01" + sibling + inner[0]), _sha(b"\x01" + sibling + inner[1])


def _consumed(old_size: int, new_size: int, whole: bool) -> int:
    """How many nodes SUBPROOF(m, D[n], b) holds: it is what *proof* must have, no more and no fewer."""
    if old_size == new_size:
        return 0 if whole else 1
    k = 1
    while k * 2 < new_size:
        k *= 2
    if old_size <= k:
        return _consumed(old_size, k, whole) + 1
    return _consumed(old_size - k, new_size - k, False) + 1


def consistency_holds(
    old_size: int, new_size: int, old_root: bytes, new_root: bytes, proof: Sequence[bytes]
) -> bool:
    """Whether the tree of *old_size* leaves and head *old_root* is a prefix of the new tree."""
    if not 0 <= old_size <= new_size:
        return False
    if old_size == new_size:
        return not proof and old_root == new_root
    if old_size == 0:
        return not proof
    if len(proof) != _consumed(old_size, new_size, True):
        return False
    both = _both(old_size, new_size, list(proof), old_root, True)
    return both is not None and both == (old_root, new_root)
