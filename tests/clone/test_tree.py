# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The RFC 9162 Merkle tree: pinned vectors, proofs of inclusion and consistency, the edge."""

from __future__ import annotations

from typing import List

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from flux_engine.clone.tree import (
    EMPTY_ROOT,
    consistency_proof,
    edge_append,
    edge_of,
    edge_root,
    inclusion_proof,
    leaf_hash,
    node_hash,
    root,
    verify_consistency,
    verify_inclusion,
)

# Vectors: transparency-dev/merkle testonly/constants.go at commit ff0af9a8d545, Apache-2.0.
LEAF_INPUTS = [
    bytes.fromhex(h)
    for h in (
        "",
        "00",
        "10",
        "2021",
        "3031",
        "40414243",
        "5051525354555657",
        "606162636465666768696a6b6c6d6e6f",
    )
]

ROOT_HASHES = [
    bytes.fromhex(h)
    for h in (
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        "6e340b9cffb37a989ca544e6bb780a2c78901d3fb33738768511a30617afa01d",
        "fac54203e7cc696cf0dfcb42c92a1d9dbaf70ad9e621f4bd8d98662f00e3c125",
        "aeb6bcfe274b70a14fb067a5e5578264db0fa9b51af5e0ba159158f329e06e77",
        "d37ee418976dd95753c1c73862b9398fa2a2cf9b4ff0fdfe8b30cd95209614b7",
        "4e3bbb1f7b478dcfe71fb631631519a3bca12c9aefca1612bfce4c13a86264d4",
        "76e67dadbcdf1e10e1b74ddc608abd2f98dfb16fbce75277b5232a127f2087ef",
        "ddb89be403809e325750d3d263cd78929c2942b7942a34b77e122c9594a74c8c",
        "5dc9da79a70659a9ad559cb701ded9a2ab9d823aad2f4960cfe370eff4604328",
    )
]

NH0 = [
    bytes.fromhex(h)
    for h in (
        "6e340b9cffb37a989ca544e6bb780a2c78901d3fb33738768511a30617afa01d",
        "96a296d224f285c67bee93c30f8a309157f0daa35dc5b87e410b78630a09cfc7",
        "0298d122906dcfc10892cb53a73992fc5b9f493ea4c9badb27b791b4127a7fe7",
        "07506a85fd9dd2f120eb694f86011e5bb4662e5c415a62917033d4a9624487e7",
        "bc1a0643b12e4d2d7c77918f44e0f4f79a838b6cf9ec5b5c283e1f4d88599e6b",
        "4271a26be0d8a84f0bd54c8c302e7cb3a3b5d1fa6780a40bcce2873477dab658",
        "b08693ec2e721597130641e8211e7eedccb4c26413963eee6c1e2ed16ffb1a5f",
        "46f6ffadd3d06a09ff3c5860d2755c8b9819db7df44251788c7d8e3180de8eb1",
    )
]
NH1 = [
    bytes.fromhex(h)
    for h in (
        "fac54203e7cc696cf0dfcb42c92a1d9dbaf70ad9e621f4bd8d98662f00e3c125",
        "5f083f0a1a33ca076a95279832580db3e0ef4584bdff1f54c8a360f50de3031e",
        "0ebc5d3437fbe2db158b9f126a1d118e308181031d0a949f8dededebc558ef6a",
        "ca854ea128ed050b41b35ffc1b87b8eb2bde461e9e3b5596ece6b9d5975a0ae0",
    )
]
NH2 = [
    bytes.fromhex(h)
    for h in (
        "d37ee418976dd95753c1c73862b9398fa2a2cf9b4ff0fdfe8b30cd95209614b7",
        "6b47aaf29ee3c2af9af889bc1fb9254dabd31177f16232dd6aab035ca39bf6e4",
    )
]
NH3 = [bytes.fromhex("5dc9da79a70659a9ad559cb701ded9a2ab9d823aad2f4960cfe370eff4604328")]

EDGES = [
    (),
    (NH0[0],),
    (NH1[0],),
    (NH1[0], NH0[2]),
    (NH2[0],),
    (NH2[0], NH0[4]),
    (NH2[0], NH1[2]),
    (NH2[0], NH1[2], NH0[6]),
    (NH3[0],),
]


def _flip(data: bytes) -> bytes:
    return bytes([data[0] ^ 1]) + data[1:]


def test_empty_root_is_sha256_of_nothing() -> None:
    assert EMPTY_ROOT == ROOT_HASHES[0]
    assert root([]) == EMPTY_ROOT


def test_hash_prefixes() -> None:
    assert leaf_hash(b"") == NH0[0]
    assert node_hash(NH0[0], NH0[1]) == NH1[0]


@pytest.mark.parametrize("n", range(9))
def test_root_matches_pinned(n: int) -> None:
    assert root(LEAF_INPUTS[:n]) == ROOT_HASHES[n]


def test_leaf_hashes_match_pinned() -> None:
    assert [leaf_hash(x) for x in LEAF_INPUTS] == NH0


def test_interior_levels_match_pinned() -> None:
    assert [node_hash(NH0[2 * i], NH0[2 * i + 1]) for i in range(4)] == NH1
    assert [node_hash(NH1[2 * i], NH1[2 * i + 1]) for i in range(2)] == NH2
    assert node_hash(NH2[0], NH2[1]) == NH3[0]


@pytest.mark.parametrize("n", range(9))
def test_edge_matches_pinned(n: int) -> None:
    assert edge_of(LEAF_INPUTS[:n]) == EDGES[n]


@pytest.mark.parametrize("n", range(9))
def test_edge_root_equals_root(n: int) -> None:
    assert edge_root(EDGES[n], n) == root(LEAF_INPUTS[:n])


def test_edge_append_returns_new_size() -> None:
    edge, size = edge_append(EDGES[3], 3, LEAF_INPUTS[3])
    assert size == 4
    assert edge == EDGES[4]


@pytest.mark.parametrize("n", range(1, 9))
def test_inclusion_proofs(n: int) -> None:
    leaves = LEAF_INPUTS[:n]
    r = root(leaves)
    for i in range(n):
        proof = inclusion_proof(leaves, i)
        assert verify_inclusion(leaves[i], i, n, proof, r)
        assert not verify_inclusion(b"changed", i, n, proof, r)
        assert not verify_inclusion(leaves[i], (i + 1) % n if n > 1 else 1, n, proof, r)
        for j in range(len(proof)):
            bad = list(proof)
            bad[j] = _flip(bad[j])
            assert not verify_inclusion(leaves[i], i, n, bad, r)
        assert not verify_inclusion(leaves[i], i, n, proof + [r], r)
        if proof:
            assert not verify_inclusion(leaves[i], i, n, proof[:-1], r)


@pytest.mark.parametrize("n", range(1, 9))
def test_consistency_proofs(n: int) -> None:
    leaves = LEAF_INPUTS[:n]
    new_root = root(leaves)
    for m in range(1, n + 1):
        old_root = root(leaves[:m])
        proof = consistency_proof(leaves, m)
        assert verify_consistency(m, n, old_root, new_root, proof)
        assert not verify_consistency(m, n, _flip(old_root), new_root, proof)
        assert not verify_consistency(m, n, old_root, _flip(new_root), proof)
        for j in range(len(proof)):
            bad = list(proof)
            bad[j] = _flip(bad[j])
            assert not verify_consistency(m, n, old_root, new_root, bad)
        if m == n:
            assert proof == []


def _seven() -> List[bytes]:
    return [bytes([ord(c)]) for c in "abcdefg"]


@pytest.mark.parametrize(("m", "length"), [(3, 4), (4, 1), (6, 3)])
def test_rfc_worked_consistency_lengths(m: int, length: int) -> None:
    assert len(consistency_proof(_seven(), m)) == length


@pytest.mark.parametrize(("index", "length"), [(1, 3), (3, 3), (6, 2)])
def test_rfc_worked_inclusion_lengths(index: int, length: int) -> None:
    assert len(inclusion_proof(_seven(), index)) == length


def test_old_size_zero_is_consistent_with_an_empty_proof_only() -> None:
    leaves = LEAF_INPUTS[:5]
    assert consistency_proof(leaves, 0) == []
    assert verify_consistency(0, 5, EMPTY_ROOT, root(leaves), [])
    assert not verify_consistency(0, 5, EMPTY_ROOT, root(leaves), [NH0[0]])


def test_equal_sizes_check_root_equality() -> None:
    r = root(LEAF_INPUTS[:3])
    assert verify_consistency(3, 3, r, r, [])
    assert not verify_consistency(3, 3, r, _flip(r), [])
    assert not verify_consistency(3, 3, r, r, [r])


def test_verifiers_refuse_bad_inputs() -> None:
    leaves = LEAF_INPUTS[:4]
    r = root(leaves)
    assert not verify_inclusion(leaves[0], 4, 4, [], r)
    assert not verify_inclusion(leaves[0], -1, 4, [], r)
    assert not verify_inclusion(leaves[0], 0, 0, [], EMPTY_ROOT)
    assert not verify_consistency(4, 2, r, r, [])
    assert not verify_consistency(-1, 2, r, r, [])
    assert not verify_consistency(2, 4, root(leaves[:2]), r, [])


def test_provers_raise_value_error() -> None:
    leaves = LEAF_INPUTS[:4]
    with pytest.raises(ValueError):
        inclusion_proof(leaves, 4)
    with pytest.raises(ValueError):
        inclusion_proof(leaves, -1)
    with pytest.raises(ValueError):
        inclusion_proof([], 0)
    with pytest.raises(ValueError):
        consistency_proof(leaves, 5)
    with pytest.raises(ValueError):
        consistency_proof(leaves, -1)


def test_edge_refuses_wrong_length() -> None:
    with pytest.raises(ValueError):
        edge_root((), 1)
    with pytest.raises(ValueError):
        edge_root(EDGES[3], 4)
    with pytest.raises(ValueError):
        edge_append(EDGES[1], 3, b"x")
    with pytest.raises(ValueError):
        edge_root((), -1)


@settings(max_examples=60, deadline=None)
@given(st.lists(st.binary(max_size=8), max_size=64), st.data())
def test_property_edge_and_consistency(leaves: List[bytes], data: st.DataObject) -> None:
    edge: tuple = ()
    size = 0
    for leaf in leaves:
        edge, size = edge_append(edge, size, leaf)
    assert size == len(leaves)
    assert edge_root(edge, size) == root(leaves)
    if not leaves:
        return
    n = len(leaves)
    m = data.draw(st.integers(min_value=1, max_value=n))
    proof = consistency_proof(leaves, m)
    assert verify_consistency(m, n, root(leaves[:m]), root(leaves), proof)
    i = data.draw(st.integers(min_value=0, max_value=n - 1))
    assert verify_inclusion(leaves[i], i, n, inclusion_proof(leaves, i), root(leaves))
