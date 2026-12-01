# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The ``flux-clone-leaf/1`` documents: their bytes, their reader and the tree head."""

from __future__ import annotations

import hashlib
import json

import pytest

from flux_engine.clone import leaf, tree

RUN = "sha256:" + "ab" * 32
EMPTY = "sha256:" + hashlib.sha256(b"").hexdigest()


def test_genesis_leaf_is_canonical() -> None:
    assert leaf.genesis_leaf(RUN) == (
        b'{"genesis":"' + RUN.encode() + b'","leaf":"flux-clone-leaf/1","tick":0}'
    )
    assert leaf.read_leaf(leaf.genesis_leaf(RUN))["tick"] == 0


def test_tick_leaf_is_canonical_with_null_entries() -> None:
    part = leaf.StreamTick.of(b'{"a":1}\n{"a":2}\n')
    data = leaf.tick_leaf(3, {"events": part})
    assert data.startswith(b'{"entries":null,"leaf":"flux-clone-leaf/1","streams":{"events":')
    assert data.endswith(b'"tick":3}')
    assert json.loads(data)["streams"]["events"] == {"digest": part.digest, "rows": 2}
    assert leaf.read_leaf(data)["entries"] is None


def test_stream_tick_of_empty_and_bad_bytes() -> None:
    assert leaf.StreamTick.of(b"") == leaf.StreamTick(EMPTY, 0)
    with pytest.raises(leaf.LeafError):
        leaf.StreamTick.of(b'{"a":1}')


def test_stream_tick_digest_is_of_the_bytes_as_written() -> None:
    data = b'{"b": 1}\n'
    assert leaf.StreamTick.of(data).digest == "sha256:" + hashlib.sha256(data).hexdigest()


def test_entries_digest_is_kept() -> None:
    data = leaf.tick_leaf(1, {}, entries=RUN)
    assert leaf.read_leaf(data)["entries"] == RUN


@pytest.mark.parametrize(
    "document",
    [
        {"genesis": RUN, "leaf": "flux-clone-leaf/1", "tick": 0, "extra": 1},
        {"genesis": "sha256:ABC", "leaf": "flux-clone-leaf/1", "tick": 0},
        {"genesis": RUN, "leaf": "flux-clone-leaf/2", "tick": 0},
        {"genesis": RUN, "leaf": "flux-clone-leaf/1", "tick": -1},
        {"genesis": RUN, "leaf": "flux-clone-leaf/1", "tick": True},
        {"entries": None, "leaf": "flux-clone-leaf/1", "streams": {}, "tick": 0},
        {"genesis": RUN, "leaf": "flux-clone-leaf/1", "tick": 2},
        {"entries": "nope", "leaf": "flux-clone-leaf/1", "streams": {}, "tick": 1},
        {
            "entries": None,
            "leaf": "flux-clone-leaf/1",
            "streams": {"s": {"digest": EMPTY}},
            "tick": 1,
        },
        {
            "entries": None,
            "leaf": "flux-clone-leaf/1",
            "streams": {"s": {"digest": EMPTY, "rows": -1}},
            "tick": 1,
        },
    ],
)
def test_read_leaf_refuses(document: object) -> None:
    with pytest.raises(leaf.LeafError):
        leaf.read_leaf(json.dumps(document, sort_keys=True, separators=(",", ":")).encode())


def test_read_leaf_refuses_non_canonical_and_junk() -> None:
    good = leaf.genesis_leaf(RUN)
    with pytest.raises(leaf.LeafError):
        leaf.read_leaf(good.replace(b",", b", "))
    with pytest.raises(leaf.LeafError):
        leaf.read_leaf(b"\xff")
    with pytest.raises(leaf.LeafError):
        leaf.read_leaf(b"[1]")


def test_tick_leaf_refuses_tick_zero() -> None:
    with pytest.raises(leaf.LeafError):
        leaf.tick_leaf(0, {})


def test_head_is_the_tree_root() -> None:
    leaves = [leaf.genesis_leaf(RUN), leaf.tick_leaf(1, {}), leaf.tick_leaf(2, {})]
    assert leaf.head(leaves) == "sha256:" + tree.root(leaves).hex()
    assert leaf.head([]) == EMPTY
