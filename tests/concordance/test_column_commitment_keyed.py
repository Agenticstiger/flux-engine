# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The per-column commitment ``C1``: it hides a column's values and binds them.

Every leaf is hashed with a mask that is a function of a secret of the state and the column and of the
leaf's own position, so a root is a function of the values and of secrets that never leave the boundary. The secret is derived
from the state's blinding value, so it is stable for a record set and exactly as secret as that value.

The tests pin four things.

* **The exact bytes.** A reference implementation written out in this file with ``hmac`` and
  ``hashlib`` alone, and the published vector of ``tests/vectors/column-commitment-vectors.json``,
  give the roots ``commit_column`` gives, so another implementation can check itself.
* **What a root depends on.** The values, their order, their positions, the column and the state's
  blinding value, and nothing else: no clock, no draw.
* **No way round the secret.** A leaf cannot be formed without one, and a secret of the wrong length
  is refused.
* **What does not leave.** No blinding value and no derived secret is in a document, a record or a
  ``repr``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import unicodedata
from pathlib import Path
from typing import Any, List, Optional, Sequence

import pytest

from flux_engine.concordance.boundary.merkle import (
    EMPTY_NODE,
    LEAF_MASK_LABEL,
    LEAF_PREFIX,
    LEAF_SECRET_BYTES,
    LEAF_SECRET_LABEL,
    NODE_PREFIX,
    LeafStatus,
    Sha256Leaf,
    commit_column,
    fold_with_padding,
    leaf_mask,
    leaf_preimage,
    leaf_secret,
    padding_mask,
    padding_node,
)
from flux_engine.core.errors import FluxError

pytestmark = pytest.mark.unit

VECTORS = Path(__file__).resolve().parents[1] / "vectors" / "column-commitment-vectors.json"
BLINDING = bytes(range(32))
OTHER_BLINDING = bytes(range(1, 33))


# ---------------------------------------------------------------------------
# A reference implementation, with nothing from the engine in it
# ---------------------------------------------------------------------------


def _reference_secret(blinding: bytes, column: str) -> bytes:
    name = unicodedata.normalize("NFC", column).encode("utf-8")
    message = b"flux-fidelity-leaf-secret/2\x00" + len(name).to_bytes(4, "big") + name
    return hmac.new(blinding, message, hashlib.sha256).digest()


def _sha(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def _pair(left: bytes, right: bytes) -> bytes:
    return _sha(b"flux-fidelity-node/1\x00" + left + right)


def _reference_padding_at(secret: bytes, width: int) -> Any:
    def at(level: int, index: int) -> bytes:
        if level == 0:
            mask = hmac.new(
                secret, b"flux-fidelity-leaf-pad/2\x00" + index.to_bytes(8, "big"), hashlib.sha256
            ).digest()
            return _sha(b"flux-fidelity-leaf/2\x00" + mask + bytes([2]) + b"\x00" + bytes(width))
        key = hmac.new(
            secret,
            b"flux-fidelity-node-pad-key/2\x00"
            + level.to_bytes(4, "big")
            + index.to_bytes(8, "big"),
            hashlib.sha256,
        ).digest()
        return _sha(b"flux-fidelity-node-pad/2\x00" + key)

    return at


def _naive_node(
    level: int, index: int, given: Sequence[bytes], padded_to: int, padding_at: Any
) -> bytes:
    """One node of the tree over *padded_to* positions, written out from its definition."""
    low = index << level
    if low >= padded_to:
        node = _sha(b"flux-fidelity-empty/1")
        for _ in range(level):
            node = _pair(node, node)
        return node
    if low >= len(given) and low + (1 << level) <= padded_to:
        return padding_at(level, index)
    if level == 0:
        return given[index]
    return _pair(
        _naive_node(level - 1, 2 * index, given, padded_to, padding_at),
        _naive_node(level - 1, 2 * index + 1, given, padded_to, padding_at),
    )


def _naive_depth(padded_to: int) -> int:
    depth = 0
    while (1 << depth) < padded_to:
        depth += 1
    return depth


def _reference_root(
    blinding: bytes, column: str, bodies: Sequence[Optional[bytes]], padded_to: int, width: int
) -> str:
    secret = _reference_secret(blinding, column)
    given: List[bytes] = []
    for index, body in enumerate(bodies):
        mask = hmac.new(
            secret, b"flux-fidelity-leaf-mask/2\x00" + index.to_bytes(8, "big"), hashlib.sha256
        ).digest()
        if body is None:
            tail = bytes([1]) + b"\x00" + bytes(width)
        else:
            tail = bytes([0]) + b"\x01" + body
        given.append(_sha(b"flux-fidelity-leaf/2\x00" + mask + tail))
    padding_at = _reference_padding_at(secret, width)
    return _naive_node(_naive_depth(padded_to), 0, given, padded_to, padding_at).hex()


def _commit(
    bodies: Sequence[Optional[bytes]],
    *,
    blinding: bytes = BLINDING,
    column: str = "c",
    padded_to: int = 8,
    width: int = 2,
) -> Any:
    return commit_column(
        column=column,
        bodies=list(bodies),
        padded_to=padded_to,
        width=width,
        secret=leaf_secret(blinding, column),
    )


BODIES: List[Optional[bytes]] = [b"\x00\x01", None, b"\x00\x03", b"\x00\x01"]


def test_the_root_is_what_the_reference_implementation_computes() -> None:
    for padded_to in (4, 5, 8, 16):
        commitment = _commit(BODIES, padded_to=padded_to)
        assert commitment.root == _reference_root(BLINDING, "c", BODIES, padded_to, 2)


def test_the_secret_is_what_the_reference_implementation_computes() -> None:
    for column in ("c", "amount", "café", "x" * 300):
        assert leaf_secret(BLINDING, column) == _reference_secret(BLINDING, column)
    assert len(leaf_secret(BLINDING, "c")) == LEAF_SECRET_BYTES == 32


def test_a_column_name_is_read_in_unicode_normal_form_c() -> None:
    assert leaf_secret(BLINDING, "café") == leaf_secret(BLINDING, "café")


def test_the_tags_and_the_function_name_are_the_published_ones() -> None:
    assert LEAF_PREFIX == b"flux-fidelity-leaf/2\x00"
    assert LEAF_SECRET_LABEL == b"flux-fidelity-leaf-secret/2\x00"
    assert LEAF_MASK_LABEL == b"flux-fidelity-leaf-mask/2\x00"
    assert NODE_PREFIX == b"flux-fidelity-node/1\x00"
    assert Sha256Leaf().name == "sha256-keyed/2"
    assert _commit(BODIES).leaf_function == "sha256-keyed/2"
    assert EMPTY_NODE == hashlib.sha256(b"flux-fidelity-empty/1").hexdigest()


@pytest.mark.parametrize("case", range(4))
def test_the_published_vector_is_what_the_code_gives(case: int) -> None:
    vector = json.loads(VECTORS.read_text(encoding="utf-8"))["cases"][case]
    bodies = [bytes.fromhex(item) if item is not None else None for item in vector["bodies"]]
    blinding = bytes.fromhex(vector["blindingHex"])
    secret = leaf_secret(blinding, vector["column"])
    assert secret.hex() == vector["leafSecretHex"]
    commitment = commit_column(
        column=vector["column"],
        bodies=bodies,
        padded_to=vector["paddedTo"],
        width=vector["width"],
        secret=secret,
    )
    assert commitment.root == vector["root"].removeprefix("sha256:")
    assert commitment.leaf_function == vector["leafFunction"]
    assert vector["root"] == "sha256:" + _reference_root(
        blinding, vector["column"], bodies, vector["paddedTo"], vector["width"]
    )
    for index, expected in enumerate(vector["leafMasksHex"]):
        mask = leaf_mask(secret, index) if index < len(bodies) else padding_mask(secret, index)
        assert mask.hex() == expected
    for node in vector["paddingNodes"]:
        assert (
            padding_node(secret, node["level"], node["index"], vector["width"], Sha256Leaf())
            == node["hex"]
        )
    for index in range(vector["paddedTo"]):
        if index >= len(bodies):
            status, body = LeafStatus.PADDING, None
        elif bodies[index] is None:
            status, body = LeafStatus.NULL, None
        else:
            status, body = LeafStatus.PRESENT, bodies[index]
        preimage = leaf_preimage(status, body, vector["width"], secret=secret, index=index)
        assert hashlib.sha256(preimage).hexdigest() == vector["leaves"][index]


def test_the_vector_covers_a_run_of_padding_that_is_not_a_power_of_two_and_a_decomposed_name() -> (
    None
):
    cases = json.loads(VECTORS.read_text(encoding="utf-8"))["cases"]
    assert any(case["paddedTo"] & (case["paddedTo"] - 1) for case in cases)
    assert any(unicodedata.normalize("NFC", case["column"]) != case["column"] for case in cases)


# ---------------------------------------------------------------------------
# What a root depends on
# ---------------------------------------------------------------------------


def test_the_same_values_under_another_blinding_value_give_another_root() -> None:
    assert _commit(BODIES).root != _commit(BODIES, blinding=OTHER_BLINDING).root


def test_the_same_state_gives_the_same_root_every_time() -> None:
    assert _commit(BODIES) == _commit(list(BODIES))


def test_two_columns_that_hold_equal_values_have_different_roots() -> None:
    assert _commit(BODIES, column="a").root != _commit(BODIES, column="b").root


def test_a_root_depends_on_every_value_and_on_the_order() -> None:
    base = _commit(BODIES).root
    assert _commit([BODIES[0], BODIES[1], b"\x00\x04", BODIES[3]]).root != base
    assert _commit(list(reversed(BODIES))).root != base
    assert _commit(BODIES + [None]).root != base


def test_a_value_repeated_at_two_positions_gives_two_different_leaves() -> None:
    secret = leaf_secret(BLINDING, "c")
    one = leaf_preimage(LeafStatus.PRESENT, b"\x00\x01", 2, secret=secret, index=0)
    two = leaf_preimage(LeafStatus.PRESENT, b"\x00\x01", 2, secret=secret, index=1)
    assert one != two
    assert hashlib.sha256(one).digest() != hashlib.sha256(two).digest()


def test_a_root_does_not_equal_the_one_formed_without_the_secret_or_with_another_state_s() -> None:
    wrong = commit_column(
        column="c",
        bodies=BODIES,
        padded_to=8,
        width=2,
        secret=leaf_secret(OTHER_BLINDING, "c"),
    )
    assert wrong.root != _commit(BODIES).root
    assert wrong.root != _reference_root(b"\x00" * 32, "c", BODIES, 8, 2)


# ---------------------------------------------------------------------------
# No way round the secret
# ---------------------------------------------------------------------------


def test_a_leaf_cannot_be_formed_without_a_secret_or_a_position() -> None:
    with pytest.raises(TypeError):
        leaf_preimage(LeafStatus.PRESENT, b"\x00\x01", 2)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        leaf_preimage(LeafStatus.PRESENT, b"\x00\x01", 2, secret=bytes(32))  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        commit_column(column="c", bodies=[b"\x01"], padded_to=2, width=1)  # type: ignore[call-arg]


@pytest.mark.parametrize("secret", [b"", bytes(31), bytes(33)])
def test_a_secret_of_the_wrong_length_is_refused(secret: bytes) -> None:
    with pytest.raises(FluxError) as caught:
        leaf_preimage(LeafStatus.PRESENT, b"\x00\x01", 2, secret=secret, index=0)
    assert caught.value.code.code == "FLX-5035"


@pytest.mark.parametrize("index", [-1, 1 << 64])
def test_a_position_outside_eight_bytes_is_refused(index: int) -> None:
    with pytest.raises(FluxError) as caught:
        leaf_preimage(
            LeafStatus.PRESENT, b"\x00\x01", 2, secret=leaf_secret(BLINDING, "c"), index=index
        )
    assert caught.value.code.code == "FLX-5035"


def test_a_column_name_that_is_not_unicode_is_refused() -> None:
    with pytest.raises(FluxError) as caught:
        leaf_secret(BLINDING, "a\ud800b")
    assert caught.value.code.code == "FLX-5035"


# ---------------------------------------------------------------------------
# The state forms its commitments from its own blinding value
# ---------------------------------------------------------------------------


def _state(blinding: bytes) -> Any:
    from flux_engine.concordance.boundary.slice import SliceReference, commit_state
    from tests.concordance.conftest import build_compiled, published_block

    block = published_block()
    return commit_state(
        rows=block["committedSlice"],
        compiled=build_compiled(block),
        ordinal=1,
        committed_at=block["committedAt"],
        blinding=blinding,
        slice_reference=SliceReference(uri="file:///x.ndjson", first_line=1, last_line=8),
    )


def test_a_state_has_one_root_per_column_for_one_blinding_value_and_others_for_another() -> None:
    first, again, other = _state(BLINDING), _state(BLINDING), _state(OTHER_BLINDING)
    assert [entry.root for entry in first.c1] == [entry.root for entry in again.c1]
    assert all(a.root != b.root for a, b in zip(first.c1, other.c1, strict=True))
    assert {entry.leaf_function for entry in first.c1} == {"sha256-keyed/2"}
    # the commitment to the statistic is a function of the statistic and the blinding value alone
    assert first.c2 == again.c2


def test_a_blinding_value_that_is_a_constant_is_refused_before_any_leaf_is_formed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import flux_engine.concordance.boundary.slice as slice_module

    def never(**_kwargs: Any) -> None:
        raise AssertionError("a column was committed under a constant secret")

    monkeypatch.setattr(slice_module, "commit_column", never)
    with pytest.raises(FluxError) as caught:
        _state(bytes(32))
    assert caught.value.code.code == "FLX-5035"


def test_two_columns_of_one_state_that_hold_equal_values_have_different_roots() -> None:
    state = _state(BLINDING)
    roots = [entry.root for entry in state.c1]
    assert len(set(roots)) == len(roots)


def test_no_blinding_value_and_no_leaf_secret_is_in_the_state_document_or_a_repr() -> None:
    state = _state(BLINDING)
    text = json.dumps(state.to_document(), sort_keys=True) + repr(state) + repr(state.c1)
    assert BLINDING.hex() not in text
    for entry in state.c1:
        assert leaf_secret(BLINDING, entry.column).hex() not in text


def test_the_mask_of_a_leaf_is_what_the_reference_implementation_computes() -> None:
    secret = leaf_secret(BLINDING, "c")
    for index in (0, 1, 7, 2**40):
        expected = hmac.new(
            secret, b"flux-fidelity-leaf-mask/2\x00" + index.to_bytes(8, "big"), hashlib.sha256
        ).digest()
        assert leaf_mask(secret, index) == expected


def test_the_masks_of_two_positions_differ_and_neither_is_the_column_secret() -> None:
    secret = leaf_secret(BLINDING, "c")
    masks = [leaf_mask(secret, index) for index in range(16)]
    assert len(set(masks)) == 16 and secret not in masks


def test_a_leaf_preimage_discloses_its_own_mask_and_not_the_column_secret() -> None:
    secret = leaf_secret(BLINDING, "c")
    preimage = leaf_preimage(LeafStatus.PRESENT, b"\x00\x01", 2, secret=secret, index=3)
    assert leaf_mask(secret, 3) in preimage
    assert secret not in preimage
    assert leaf_mask(secret, 4) not in preimage


@pytest.mark.parametrize("key", [b"", bytes(31), bytes(32), b"\x07" * 40])
def test_a_secret_is_not_derived_from_a_short_or_constant_key(key: bytes) -> None:
    with pytest.raises(FluxError) as caught:
        leaf_secret(key, "c")
    assert caught.value.code.code == "FLX-5035"


def test_a_mask_needs_a_secret_of_the_right_length_and_a_position_in_range() -> None:
    with pytest.raises(FluxError):
        leaf_mask(bytes(31), 0)
    with pytest.raises(FluxError):
        leaf_mask(bytes(32), -1)
    with pytest.raises(FluxError):
        leaf_mask(bytes(32), 1 << 64)


def test_a_padding_leaf_has_a_mask_of_its_own_position_and_column_and_state() -> None:
    def preimage(blinding: bytes, column: str, index: int) -> bytes:
        return leaf_preimage(
            LeafStatus.PADDING, None, 2, secret=leaf_secret(blinding, column), index=index
        )

    seen = {
        preimage(blinding, column, index)
        for blinding in (BLINDING, OTHER_BLINDING)
        for column in ("a", "b")
        for index in (0, 1, 5, 2**40)
    }
    assert len(seen) == 2 * 2 * 4


def test_a_padding_mask_is_not_the_mask_of_any_position_and_is_not_zero() -> None:
    secret = leaf_secret(BLINDING, "c")
    masks = {leaf_mask(secret, index) for index in range(64)}
    pads = {padding_mask(secret, index) for index in range(64)}
    assert not masks & pads
    assert len(pads) == 64
    assert bytes(32) not in pads


def test_a_root_cannot_be_recomputed_by_someone_who_lacks_the_column_secret() -> None:
    bodies: List[Optional[bytes]] = [b"\x00\x01", None]
    right = _reference_root(BLINDING, "c", bodies, 8, 2)
    wrong = _reference_root(OTHER_BLINDING, "c", bodies, 8, 2)
    assert right != wrong
    committed = commit_column(
        column="c", bodies=bodies, padded_to=8, width=2, secret=leaf_secret(BLINDING, "c")
    )
    assert committed.root == right


def test_an_all_padding_subtree_is_not_computable_without_the_column_secret() -> None:
    function = Sha256Leaf()

    def padding_subtree(secret: bytes) -> str:
        leaf = function(leaf_preimage(LeafStatus.PADDING, None, 2, secret=secret, index=0))
        node = leaf
        for _ in range(3):
            node = function(NODE_PREFIX + bytes.fromhex(node) + bytes.fromhex(node))
        return node

    real = padding_subtree(leaf_secret(BLINDING, "c"))
    assert padding_subtree(leaf_secret(OTHER_BLINDING, "c")) != real
    assert padding_subtree(leaf_secret(BLINDING, "d")) != real


def test_a_null_position_keeps_its_own_mask_because_it_is_data() -> None:
    secret = leaf_secret(BLINDING, "c")
    nulls = {
        leaf_preimage(LeafStatus.NULL, None, 2, secret=secret, index=index) for index in range(4)
    }
    assert len(nulls) == 4


class _Counting:
    name = "counting/2"

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, data: bytes) -> str:
        self.calls += 1
        return hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize("padded_to", [16, 1000, 1_000_000])
def test_the_work_of_a_commitment_does_not_grow_with_records_max_past_its_records(
    padded_to: int,
) -> None:
    counting = _Counting()
    bodies: List[Optional[bytes]] = [b"\x00\x01"] * 10
    commit_column(
        column="c",
        bodies=bodies,
        padded_to=padded_to,
        width=2,
        secret=leaf_secret(BLINDING, "c"),
        leaf_function=counting,
    )
    depth = max(padded_to - 1, 1).bit_length()
    assert counting.calls <= 2 * len(bodies) + 5 * depth + 16


def test_the_fold_with_padding_is_the_root_the_definition_gives_for_every_shape() -> None:
    function = Sha256Leaf()

    def padding_at(level: int, index: int) -> bytes:
        return _sha(b"padding" + bytes([level]) + index.to_bytes(8, "big"))

    for padded_to in range(1, 41):
        for records in range(0, padded_to + 1):
            given = [_sha(bytes([index])) for index in range(records)]
            expected = _naive_node(_naive_depth(padded_to), 0, given, padded_to, padding_at)
            actual = fold_with_padding(
                [item.hex() for item in given],
                padded_to,
                lambda level, index: padding_at(level, index).hex(),
                function,
            )
            assert actual == expected.hex(), (padded_to, records)


def test_an_empty_commitment_has_the_reserved_empty_root() -> None:
    assert fold_with_padding([], 0, lambda level, index: "00" * 32, Sha256Leaf()) == EMPTY_NODE


def test_a_custom_leaf_function_gets_the_keyed_leaves_and_names_itself() -> None:
    counting = _Counting()
    commitment = commit_column(
        column="c",
        bodies=[b"\x00\x01"],
        padded_to=4,
        width=2,
        secret=leaf_secret(BLINDING, "c"),
        leaf_function=counting,
    )
    assert commitment.leaf_function == "counting/2"
    assert counting.calls >= 4


def test_a_custom_leaf_function_reaches_the_commitments_of_a_state() -> None:
    from flux_engine.concordance.boundary.slice import SliceReference, commit_state
    from tests.concordance.conftest import build_compiled, published_block

    counting = _Counting()
    block = published_block()
    state = commit_state(
        rows=block["committedSlice"],
        compiled=build_compiled(block),
        ordinal=1,
        committed_at=block["committedAt"],
        blinding=BLINDING,
        slice_reference=SliceReference(uri="file:///x.ndjson", first_line=1, last_line=8),
        leaf_function=counting,
    )
    assert {entry.leaf_function for entry in state.c1} == {"counting/2"}
    assert counting.calls > 0


def test_the_name_of_the_first_version_s_function_is_not_taken_for_this_layout() -> None:
    class Named(_Counting):
        name = "sha256"

    with pytest.raises(FluxError) as caught:
        commit_column(
            column="c",
            bodies=[b"\x00\x01"],
            padded_to=4,
            width=2,
            secret=leaf_secret(BLINDING, "c"),
            leaf_function=Named(),
        )
    assert caught.value.code.code == "FLX-5035"


def test_a_constant_blinding_value_is_refused_before_a_record_set_the_statistic_would_refuse() -> (
    None
):
    """Both inputs are wrong: the blinding value is named first, as FLX-5035, not FLX-5005."""
    from flux_engine.concordance.boundary.slice import SliceReference, commit_state
    from tests.concordance.conftest import build_compiled, published_block

    block = published_block()
    thin = block["committedSlice"][:1]  # below records.min
    with pytest.raises(FluxError) as caught:
        commit_state(
            rows=thin,
            compiled=build_compiled(block),
            ordinal=1,
            committed_at=block["committedAt"],
            blinding=bytes(32),
            slice_reference=SliceReference(uri="file:///x.ndjson", first_line=1, last_line=1),
        )
    assert caught.value.code.code == "FLX-5035"
    with pytest.raises(FluxError) as thin_only:
        commit_state(
            rows=thin,
            compiled=build_compiled(block),
            ordinal=1,
            committed_at=block["committedAt"],
            blinding=BLINDING,
            slice_reference=SliceReference(uri="file:///x.ndjson", first_line=1, last_line=1),
        )
    assert thin_only.value.code.code == "FLX-5005"


@pytest.mark.parametrize("padded_to", [2.0, 2.5, True, "4"])
def test_a_leaf_count_that_is_not_a_whole_number_is_refused(padded_to: Any) -> None:
    with pytest.raises(FluxError) as caught:
        commit_column(
            column="c",
            bodies=[b"\x00\x01"],
            padded_to=padded_to,
            width=2,
            secret=leaf_secret(BLINDING, "c"),
        )
    assert caught.value.code.code == "FLX-5035"


def test_a_secret_of_the_wrong_length_is_refused_even_when_no_record_uses_it() -> None:
    for secret in (b"", bytes(31), bytes(33)):
        with pytest.raises(FluxError) as caught:
            commit_column(column="c", bodies=[], padded_to=4, width=2, secret=secret)
        assert caught.value.code.code == "FLX-5035"


@pytest.mark.parametrize("padded_to, records", [(0, 2), (-3, 0), (3, 4)])
def test_the_fold_refuses_leaves_that_do_not_fit(padded_to: int, records: int) -> None:
    function = Sha256Leaf()
    with pytest.raises(FluxError) as caught:
        fold_with_padding(
            [function(b"x")] * records, padded_to, lambda level, index: function(b"p"), function
        )
    assert caught.value.code.code == "FLX-5035"


def test_a_padding_node_is_not_the_hash_of_two_nodes_below_it() -> None:
    function = Sha256Leaf()
    secret = leaf_secret(BLINDING, "c")
    for level in range(1, 8):
        for index in range(4):
            left = padding_node(secret, level - 1, 2 * index, 2, function)
            right = padding_node(secret, level - 1, 2 * index + 1, 2, function)
            assert padding_node(secret, level, index, 2, function) != function(
                NODE_PREFIX + bytes.fromhex(left) + bytes.fromhex(right)
            )


def test_every_padding_node_of_every_column_and_state_differs_from_every_other() -> None:
    function = Sha256Leaf()
    seen = set()
    for blinding in (BLINDING, OTHER_BLINDING):
        for column in ("a", "b"):
            secret = leaf_secret(blinding, column)
            for level in range(6):
                for index in range(5):
                    seen.add(padding_node(secret, level, index, 2, function))
    assert len(seen) == 2 * 2 * 6 * 5


def _path_siblings(
    opened: int, given: Sequence[bytes], padded_to: int, padding_at: Any
) -> List[bytes]:
    return [
        _naive_node(level, (opened >> level) ^ 1, given, padded_to, padding_at)
        for level in range(_naive_depth(padded_to))
    ]


def test_a_single_opened_record_leaf_shows_no_relation_between_its_siblings() -> None:
    """No sibling on the path of one record leaf is a public function of the others."""
    secret = leaf_secret(BLINDING, "c")
    padding_at = _reference_padding_at(secret, 2)
    shapes = ((200, 64), (200, 100), (200, 129), (64, 8), (130, 63), (33, 1), (257, 8), (257, 100))
    for padded_to, records in shapes:
        given = [_sha(bytes([index % 251, index // 251])) for index in range(records)]
        for opened in sorted({0, records // 2, records - 1}):
            siblings = _path_siblings(opened, given, padded_to, padding_at)
            for first in range(len(siblings)):
                for second in range(first + 1, len(siblings)):
                    doubled = siblings[first]
                    for _ in range(second - first):
                        doubled = _pair(doubled, doubled)
                    assert doubled != siblings[second], (padded_to, records, opened)


def test_the_node_that_straddles_the_leaf_count_is_not_made_of_siblings_on_the_path() -> None:
    """With a leaf count that is not a power of two, one node holds padding and then nothing.

    Rebuilt from the padding nodes that stand beside the opened leaf, taking each level's
    sibling for the padding node of that level, it must not come out as the node the path holds.
    """
    secret = leaf_secret(BLINDING, "c")
    padding_at = _reference_padding_at(secret, 2)
    for padded_to, records in ((200, 8), (257, 8), (257, 100), (300, 20), (1000, 10), (130, 2)):
        given = [_sha(bytes([index % 251, index // 251])) for index in range(records)]
        depth = _naive_depth(padded_to)
        assert records <= 1 << (depth - 1)
        for opened in sorted({0, records - 1}):
            siblings = _path_siblings(opened, given, padded_to, padding_at)

            def observed(level: int, index: int, seen: List[bytes] = siblings) -> bytes:
                return seen[level]

            top = siblings[depth - 1]
            assert _naive_node(depth - 1, 1, given, padded_to, observed) != top, (
                padded_to,
                records,
                opened,
            )


def test_a_commitment_with_a_wrong_padding_node_has_another_root() -> None:
    from flux_engine.concordance.boundary import merkle

    real = _commit([b"\x00\x01"], padded_to=8).root
    original = merkle.padding_node
    try:
        merkle.padding_node = lambda secret, level, index, width, function: function(  # type: ignore[assignment]
            b"x" + bytes([level, index])
        )
        assert _commit([b"\x00\x01"], padded_to=8).root != real
    finally:
        merkle.padding_node = original


@pytest.mark.parametrize(
    "level, index, width",
    [(-1, 0, 2), (65, 0, 2), (True, 0, 2), (1.0, 0, 2), (1, -1, 2), (1, 1 << 64, 2), (0, 0, -1)],
)
def test_a_padding_node_of_an_impossible_place_is_refused(
    level: Any, index: Any, width: Any
) -> None:
    with pytest.raises(FluxError) as caught:
        padding_node(leaf_secret(BLINDING, "c"), level, index, width, Sha256Leaf())
    assert caught.value.code.code == "FLX-5035"


def test_a_secret_that_is_not_bytes_is_refused() -> None:
    with pytest.raises(FluxError) as caught:
        commit_column(column="c", bodies=[], padded_to=4, width=2, secret="x" * 32)  # type: ignore[arg-type]
    assert caught.value.code.code == "FLX-5035"


def test_the_fold_refuses_a_leaf_count_that_is_not_a_whole_number() -> None:
    with pytest.raises(FluxError) as caught:
        fold_with_padding([], 2.5, lambda level, index: "00" * 32, Sha256Leaf())  # type: ignore[arg-type]
    assert caught.value.code.code == "FLX-5035"


def test_a_column_width_that_is_too_large_is_refused_whether_or_not_there_is_padding() -> None:
    secret = leaf_secret(BLINDING, "c")
    for records in (1, 2):
        with pytest.raises(FluxError) as caught:
            commit_column(
                column="c",
                bodies=[bytes(1 << 16)] * records,
                padded_to=2,
                width=1 << 16,
                secret=secret,
            )
        assert caught.value.code.code == "FLX-5035"


@pytest.mark.parametrize("index", [True, -1, 1 << 64, 1.0])
def test_a_record_mask_of_an_impossible_position_is_refused(index: Any) -> None:
    with pytest.raises(FluxError) as caught:
        leaf_mask(leaf_secret(BLINDING, "c"), index)
    assert caught.value.code.code == "FLX-5035"


def test_two_columns_named_alike_once_normalised_are_refused(monkeypatch: Any) -> None:
    from flux_engine.concordance.boundary import slice as slice_module
    from tests.concordance.conftest import build_compiled, published_block

    block = published_block()
    real = slice_module._column_bodies(block["committedSlice"], build_compiled(block))
    name, value = next(iter(real.items()))
    doubled = dict(real)
    doubled[name + "e\u0301"] = value
    doubled[name + "\u00e9"] = value
    monkeypatch.setattr(slice_module, "_column_bodies", lambda rows, compiled: doubled)
    with pytest.raises(FluxError) as caught:
        slice_module.commit_state(
            rows=block["committedSlice"],
            compiled=build_compiled(block),
            ordinal=1,
            committed_at=block["committedAt"],
            blinding=BLINDING,
            slice_reference=slice_module.SliceReference(
                uri="file:///x.ndjson", first_line=1, last_line=8
            ),
        )
    assert caught.value.code.code == "FLX-5035"
