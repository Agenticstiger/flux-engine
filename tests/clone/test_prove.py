# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Proofs about a clone's tree head, and the head as a signed C2SP checkpoint (``clone/prove.py``).

Every proof is also checked by ``tests/clone/_rfc9162.py``, a checker written from the RFC's
definitions that imports nothing of ``clone/tree.py``. The signed-note rules are checked against the
known-answer note of the C2SP signed-note specification, and a note made here is read back by a
parser written inline in this file, so the format is not only what the writer says it is.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
from typing import Any, Dict, List

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from flux_engine.clone import leaf, prove, tree
from tests.clone import _rfc9162 as rfc
from tests.clone.test_directory import DIGEST, tick_leaf_for, tick_parts

CLONE_ID = "sha256:" + "ab" * 32
SEED = bytes(range(32))
DASH = "\u2014"


def leaves_of(count: int) -> List[bytes]:
    """The leaves of a clone with *count* leaves: genesis, then ticks 1 to ``count - 1``."""
    made = [leaf.genesis_leaf(DIGEST)]
    for k in range(1, count):
        made.append(tick_leaf_for(k, tick_parts(k)))
    return made


def raw(digest: str) -> bytes:
    assert digest.startswith("sha256:")
    return bytes.fromhex(digest[len("sha256:") :])


# -- the independent checker is itself right ----------------------------------------------------


def test_the_independent_checker_agrees_with_tree_py_on_every_root_and_proof_up_to_33_leaves() -> (
    None
):
    entries = [b"leaf %d" % i for i in range(33)]
    for size in range(0, 34):
        assert rfc.mth(entries[:size]) == tree.root(entries[:size])
    for size in range(1, 34):
        head = tree.root(entries[:size])
        for index in range(size):
            path = tree.inclusion_proof(entries[:size], index)
            assert rfc.inclusion_holds(entries[index], index, size, path, head)
    for new in range(1, 34):
        for old in range(0, new + 1):
            proof = tree.consistency_proof(entries[:new], old)
            assert rfc.consistency_holds(
                old, new, tree.root(entries[:old]), tree.root(entries[:new]), proof
            )


def test_the_independent_checker_refuses_what_is_not_a_proof() -> None:
    entries = [b"leaf %d" % i for i in range(11)]
    head = tree.root(entries)
    path = tree.inclusion_proof(entries, 6)
    assert rfc.inclusion_holds(entries[6], 6, 11, path, head)
    assert not rfc.inclusion_holds(entries[5], 6, 11, path, head)  # another leaf
    assert not rfc.inclusion_holds(entries[6], 5, 11, path, head)  # another place
    assert not rfc.inclusion_holds(entries[6], 6, 17, path, head)  # a size with another shape
    assert not rfc.inclusion_holds(entries[6], 6, 11, path[:-1], head)  # a short path
    assert not rfc.inclusion_holds(entries[6], 6, 11, path + [head], head)  # a long one
    for i in range(len(path)):
        bent = list(path)
        bent[i] = bytes([bent[i][0] ^ 1]) + bent[i][1:]
        assert not rfc.inclusion_holds(entries[6], 6, 11, bent, head)
    old_head = tree.root(entries[:5])
    proof = tree.consistency_proof(entries, 5)
    assert rfc.consistency_holds(5, 11, old_head, head, proof)
    assert not rfc.consistency_holds(5, 11, old_head, head, proof[:-1])
    assert not rfc.consistency_holds(5, 11, old_head, head, proof + [head])
    assert not rfc.consistency_holds(4, 11, old_head, head, proof)
    assert not rfc.consistency_holds(5, 11, tree.root(entries[:4]), head, proof)
    assert not rfc.consistency_holds(5, 11, old_head, tree.root(entries[:10]), proof)
    for i in range(len(proof)):
        bent = list(proof)
        bent[i] = bytes([bent[i][0] ^ 1]) + bent[i][1:]
        assert not rfc.consistency_holds(5, 11, old_head, head, bent)


# -- an inclusion proof -----------------------------------------------------------------------------


@pytest.mark.parametrize("count", list(range(1, 18)))
def test_every_inclusion_proof_of_every_size_verifies_under_both_checkers(count: int) -> None:
    leaves = leaves_of(count)
    head = "sha256:" + tree.root(leaves).hex()
    for tick in range(count):
        document = prove.inclusion_document(leaves, CLONE_ID, tick)
        assert document["format"] == "flux-clone-inclusion-proof/1"
        assert document["cloneId"] == CLONE_ID
        assert (document["tick"], document["throughTick"], document["head"]) == (
            tick,
            count - 1,
            head,
        )
        checked = prove.verify_inclusion_document(document)
        assert (checked.head, checked.anchored) == (head, False)
        # the same document, read by code that shares nothing with tree.py
        assert rfc.inclusion_holds(
            document["leaf"].encode("utf-8"),
            document["tick"],
            document["throughTick"] + 1,
            [raw(node) for node in document["path"]],
            raw(document["head"]),
        )
        assert leaves[tick] == document["leaf"].encode("utf-8")
        assert prove.verify_inclusion_document(document, head=head).anchored


def test_an_inclusion_proof_names_a_tick_the_clone_has() -> None:
    leaves = leaves_of(4)
    for tick in (-1, 4, 99):
        with pytest.raises(prove.ProofUsageError):
            prove.inclusion_document(leaves, CLONE_ID, tick)


def _altered(document: Dict[str, Any], **changes: Any) -> Dict[str, Any]:
    made = copy.deepcopy(document)
    made.update(changes)
    return made


def _flip(digest: str) -> str:
    first = "0" if digest[len("sha256:")] != "0" else "1"
    return "sha256:" + first + digest[len("sha256:") + 1 :]


def test_a_tampered_inclusion_proof_fails_on_every_part() -> None:
    leaves = leaves_of(9)
    document = prove.inclusion_document(leaves, CLONE_ID, 5)
    prove.verify_inclusion_document(document)
    other = leaves_of(10)[7].decode("utf-8")  # a leaf of another tick, well formed

    cases = {
        "the leaf": _altered(document, leaf=document["leaf"].replace("5", "6", 1)),
        "another leaf": _altered(document, leaf=other),
        "the head": _altered(document, head=_flip(document["head"])),
        "the tick": _altered(document, tick=4),
        "the size": _altered(document, throughTick=16),
        "a node": _altered(document, path=[_flip(document["path"][0])] + document["path"][1:]),
        "a short path": _altered(document, path=document["path"][:-1]),
        "a long path": _altered(document, path=document["path"] + [document["head"]]),
        "no path": _altered(document, path=[]),
    }
    for bad in cases.values():
        with pytest.raises(prove.ProofError):
            prove.verify_inclusion_document(bad)


@pytest.mark.parametrize(
    "name",
    ["the leaf", "another leaf", "the head", "the tick", "the size", "a node", "a short path"],
)
def test_a_tampered_inclusion_proof_is_also_refused_by_the_independent_checker(name: str) -> None:
    leaves = leaves_of(9)
    document = prove.inclusion_document(leaves, CLONE_ID, 5)
    bad = {
        "the leaf": _altered(document, leaf=document["leaf"].replace("5", "6", 1)),
        "another leaf": _altered(document, leaf=leaves_of(10)[7].decode("utf-8")),
        "the head": _altered(document, head=_flip(document["head"])),
        "the tick": _altered(document, tick=4),
        "the size": _altered(document, throughTick=16),
        "a node": _altered(document, path=[_flip(document["path"][0])] + document["path"][1:]),
        "a short path": _altered(document, path=document["path"][:-1]),
    }[name]
    assert not rfc.inclusion_holds(
        bad["leaf"].encode("utf-8"),
        bad["tick"],
        bad["throughTick"] + 1,
        [raw(node) for node in bad["path"]],
        raw(bad["head"]),
    )


def test_a_proof_that_holds_for_a_head_nobody_trusts_is_refused_when_a_head_is_given() -> None:
    leaves = leaves_of(6)
    document = prove.inclusion_document(leaves, CLONE_ID, 2)
    trusted = "sha256:" + tree.root(leaves).hex()
    assert prove.verify_inclusion_document(document, head=trusted).anchored
    with pytest.raises(prove.ProofError, match="not the head"):
        prove.verify_inclusion_document(document, head=_flip(trusted))


def test_the_size_of_a_tree_is_a_claim_of_the_document_until_a_trusted_tick_is_given() -> None:
    # a leaf of the left subtree proves the same under a root for each size that splits the same
    # way, so the tick the head ends at is held to the checkpoint's by the reader, not by the path
    leaves = leaves_of(9)
    document = prove.inclusion_document(leaves, CLONE_ID, 5)
    claimed = _altered(document, throughTick=9)
    assert prove.verify_inclusion_document(claimed).ticks_fixed is False
    with pytest.raises(prove.ProofError, match="ends at tick 9"):
        prove.verify_inclusion_document(claimed, through=8)
    fixed = prove.verify_inclusion_document(document, through=8)
    assert fixed.ticks_fixed and not fixed.anchored  # the tick is settled, the head is not


def test_a_leaf_that_is_not_the_leaf_of_its_tick_is_refused() -> None:
    # the tree accepts any bytes as a leaf; a proof document says the leaf of tick 3, so it must be
    entries = leaves_of(6)
    entries[3] = b'{"not":"a leaf"}'
    document = prove.inclusion_document(entries, CLONE_ID, 3)
    with pytest.raises(prove.ProofError, match="leaf"):
        prove.verify_inclusion_document(document)


@pytest.mark.parametrize(
    "change",
    [
        {"format": "flux-clone-inclusion-proof/2"},
        {"format": None},
        {"cloneId": 5},
        {"cloneId": "not a digest"},
        {"cloneId": "sha256:" + "AB" * 32},
        {"tick": "3"},
        {"tick": True},
        {"tick": -1},
        {"throughTick": 1.5},
        {"head": "md5:" + "00" * 16},
        {"head": "sha256:" + "AB" * 32},
        {"head": "sha256:" + "ab" * 31},
        {"leaf": 7},
        {"path": "x"},
        {"path": ["sha256:" + "zz" * 32]},
        {"path": [7]},
        {"extra": 1},
    ],
)
def test_a_document_of_the_wrong_shape_is_refused_not_crashed_on(change: Dict[str, Any]) -> None:
    document = prove.inclusion_document(leaves_of(5), CLONE_ID, 2)
    bad = _altered(document, **change)
    with pytest.raises(prove.ProofError):
        prove.verify_inclusion_document(bad)


def test_a_leaf_the_reader_cannot_take_is_a_refusal_and_not_a_crash() -> None:
    document = prove.inclusion_document(leaves_of(5), CLONE_ID, 2)
    huge = (
        '{"entries":[],"leaf":"flux-clone-leaf/1","streams":{"a":{"digest":"x","rows":' + "9" * 400
    )
    for text in ("\ud800", huge + '}},"tick":2}', "\x00"):
        with pytest.raises(prove.ProofError, match="not a clone leaf"):
            prove.verify_inclusion_document(_altered(document, leaf=text))


def test_a_document_of_an_unknown_kind_is_named_so() -> None:
    assert prove.kind_of(prove.inclusion_document(leaves_of(3), CLONE_ID, 1)) == "inclusion"
    assert prove.kind_of(prove.consistency_document(leaves_of(3), CLONE_ID, 1)) == "consistency"
    for other in ({"format": "x/1"}, {}, [], None, {"format": 3}):
        with pytest.raises(prove.ProofError, match="format"):
            prove.kind_of(other)


def test_the_origin_a_document_names_is_its_clones() -> None:
    document = prove.inclusion_document(leaves_of(3), CLONE_ID, 1)
    assert prove.document_origin(document) == prove.origin_of(CLONE_ID)
    with pytest.raises(prove.ProofError):
        prove.document_origin({"cloneId": "x"})


def test_a_document_that_is_missing_a_member_or_is_not_an_object_is_refused() -> None:
    document = prove.inclusion_document(leaves_of(5), CLONE_ID, 2)
    for key in document:
        short = {name: value for name, value in document.items() if name != key}
        with pytest.raises(prove.ProofError):
            prove.verify_inclusion_document(short)
    for not_an_object in (None, [], "x", 3):
        with pytest.raises(prove.ProofError):
            prove.verify_inclusion_document(not_an_object)  # type: ignore[arg-type]


# -- a consistency proof ----------------------------------------------------------------------------


@pytest.mark.parametrize("count", list(range(1, 18)))
def test_every_consistency_proof_verifies_under_both_checkers(count: int) -> None:
    leaves = leaves_of(count)
    for old_tick in range(count):
        document = prove.consistency_document(leaves, CLONE_ID, old_tick)
        assert document["format"] == "flux-clone-consistency-proof/1"
        assert (document["oldTick"], document["newTick"]) == (old_tick, count - 1)
        assert document["oldHead"] == "sha256:" + tree.root(leaves[: old_tick + 1]).hex()
        assert document["newHead"] == "sha256:" + tree.root(leaves).hex()
        checked = prove.verify_consistency_document(document)
        assert not checked.anchored
        assert rfc.consistency_holds(
            document["oldTick"] + 1,
            document["newTick"] + 1,
            raw(document["oldHead"]),
            raw(document["newHead"]),
            [raw(node) for node in document["path"]],
        )


def test_a_consistency_proof_names_an_old_tick_the_clone_has() -> None:
    leaves = leaves_of(4)
    for old in (-1, 4, 7):
        with pytest.raises(prove.ProofUsageError):
            prove.consistency_document(leaves, CLONE_ID, old)


def test_a_tampered_consistency_proof_fails_on_every_part() -> None:
    leaves = leaves_of(11)
    document = prove.consistency_document(leaves, CLONE_ID, 4)
    prove.verify_consistency_document(document)
    bad = [
        _altered(document, oldHead=_flip(document["oldHead"])),
        _altered(document, newHead=_flip(document["newHead"])),
        _altered(document, oldTick=3),
        _altered(document, newTick=16),
        _altered(document, path=[_flip(document["path"][0])] + document["path"][1:]),
        _altered(document, path=document["path"][:-1]),
        _altered(document, path=document["path"] + [document["newHead"]]),
        _altered(document, path=[]),
        _altered(document, oldTick=11),
    ]
    for each in bad:
        with pytest.raises(prove.ProofError):
            prove.verify_consistency_document(each)
        assert not rfc.consistency_holds(
            each["oldTick"] + 1,
            each["newTick"] + 1,
            raw(each["oldHead"]),
            raw(each["newHead"]),
            [raw(node) for node in each["path"]],
        )


def test_a_consistency_proof_checked_against_the_heads_a_reader_trusts() -> None:
    leaves = leaves_of(8)
    document = prove.consistency_document(leaves, CLONE_ID, 2)
    old = "sha256:" + tree.root(leaves[:3]).hex()
    new = "sha256:" + tree.root(leaves).hex()
    both = prove.verify_consistency_document(document, old_head=old, new_head=new)
    assert both.anchored and both.old_anchored
    only_new = prove.verify_consistency_document(document, new_head=new)
    assert only_new.anchored and not only_new.old_anchored
    only_old = prove.verify_consistency_document(document, old_head=old)
    assert only_old.old_anchored and not only_old.anchored  # the head it reaches is still its own
    ticks = prove.verify_consistency_document(document, old_tick=2, new_tick=7)
    assert ticks.ticks_fixed and not ticks.anchored and not ticks.old_anchored
    with pytest.raises(prove.ProofError, match="at tick"):
        prove.verify_consistency_document(document, new_tick=6)
    with pytest.raises(prove.ProofError, match="at tick"):
        prove.verify_consistency_document(document, old_tick=3)
    with pytest.raises(prove.ProofError, match="not the old head"):
        prove.verify_consistency_document(document, old_head=_flip(old))
    with pytest.raises(prove.ProofError, match="not the head"):
        prove.verify_consistency_document(document, new_head=_flip(new))


def test_a_document_is_read_from_bytes_that_are_json_of_the_right_kind() -> None:
    document = prove.inclusion_document(leaves_of(5), CLONE_ID, 1)
    text = prove.document_text(document)
    assert json.loads(text) == document
    assert prove.read_document(text.encode("utf-8")) == document
    for bad in (b"", b"not json", b"[1]", b"\xff\xfe", b'{"a":1,"a":2}', b"NaN"):
        with pytest.raises(prove.ProofError):
            prove.read_document(bad)


# -- the signed note of the C2SP specification ------------------------------------------------------

# The example of the signed-note specification (https://c2sp.org/signed-note): its verifier key, and the
# note it signed.
EXAMPLE_VKEY = "example.com/foo+530d903a+AekyeRrm56hApGFkyQR4ZCbV54Id2LKaANYcrnKv3U2k"
EXAMPLE_SIGNATURE = (
    "Uw2QOkn8srV1yJGh2VYRlL1Tnagv1YEq6TfXppzi2ONncAlTgK7Ztg1ERYNZXsYjOBH3mFXmRKuwHjG1Yu72IneyaQM="
)
EXAMPLE_TEXT = b"This is an example message.\n"
EXAMPLE_NOTE = EXAMPLE_TEXT + b"\n" + (f"{DASH} example.com/foo {EXAMPLE_SIGNATURE}\n").encode()


def _example_public() -> bytes:
    name, key_hash, encoded = EXAMPLE_VKEY.split("+")
    blob = base64.b64decode(encoded)
    assert blob[0] == 1 and len(blob) == 33 and name == "example.com/foo"
    return blob[1:]


def test_the_example_signature_of_the_specification_verifies_with_cryptography_alone() -> None:
    blob = base64.b64decode(EXAMPLE_SIGNATURE)
    assert blob[:4].hex() == "530d903a"
    # raises InvalidSignature if the example, or this transcription of it, is wrong
    Ed25519PublicKey.from_public_bytes(_example_public()).verify(blob[4:], EXAMPLE_TEXT)


def test_the_key_id_of_the_example_is_the_one_the_specification_gives() -> None:
    assert prove.key_id("example.com/foo", _example_public()).hex() == "530d903a"
    assert prove.verifier_key("example.com/foo", _example_public()) == EXAMPLE_VKEY


def test_the_example_note_verifies_and_a_changed_byte_does_not() -> None:
    public = _example_public()
    assert prove.verify_note(EXAMPLE_NOTE, "example.com/foo", public) == EXAMPLE_TEXT.decode()
    for position in range(len(EXAMPLE_NOTE)):
        changed = bytearray(EXAMPLE_NOTE)
        changed[position] ^= 0x01
        with pytest.raises(prove.ProofError):
            prove.verify_note(bytes(changed), "example.com/foo", public)


def test_a_signature_in_a_non_canonical_base64_is_refused() -> None:
    # the last character of the example's signature carries two unused bits; the spec makes a decoder
    # refuse a spelling that decodes to the same bytes as the canonical one
    spelled = EXAMPLE_SIGNATURE[:-2] + "N="
    assert base64.b64decode(spelled) == base64.b64decode(EXAMPLE_SIGNATURE)
    note = EXAMPLE_NOTE.replace(EXAMPLE_SIGNATURE.encode(), spelled.encode())
    assert note != EXAMPLE_NOTE
    with pytest.raises(prove.ProofError, match="canonical"):
        prove.verify_note(note, "example.com/foo", _example_public())


def test_two_lines_of_one_key_are_refused() -> None:
    line = EXAMPLE_NOTE[len(EXAMPLE_TEXT) + 1 :]
    with pytest.raises(prove.ProofError, match="two signature lines"):
        prove.verify_note(EXAMPLE_NOTE + line, "example.com/foo", _example_public())


def test_a_note_is_refused_for_another_key_another_name_or_no_signature() -> None:
    public = _example_public()
    stranger = Ed25519PrivateKey.from_private_bytes(SEED).public_key()
    other = stranger.public_bytes_raw()
    with pytest.raises(prove.ProofError):
        prove.verify_note(EXAMPLE_NOTE, "example.com/foo", other)
    with pytest.raises(prove.ProofError):
        prove.verify_note(EXAMPLE_NOTE, "example.com/bar", public)
    with pytest.raises(prove.ProofError):
        prove.verify_note(EXAMPLE_TEXT, "example.com/foo", public)
    with pytest.raises(prove.ProofError):
        prove.verify_note(EXAMPLE_TEXT + b"\n", "example.com/foo", public)


def test_a_line_of_an_unknown_key_is_ignored_and_a_known_key_that_does_not_verify_is_not() -> None:
    public = _example_public()
    stranger = f"{DASH} someone.else {base64.b64encode(b'abcd' + bytes(64)).decode()}\n".encode()
    assert prove.verify_note(EXAMPLE_NOTE + stranger, "example.com/foo", public)
    # the same key id and name with a signature that is wrong: the note is refused, however many
    # good lines follow it
    broken = base64.b64decode(EXAMPLE_SIGNATURE)
    broken = broken[:-1] + bytes([broken[-1] ^ 1])
    bad_line = f"{DASH} example.com/foo {base64.b64encode(broken).decode()}\n".encode()
    note = EXAMPLE_TEXT + b"\n" + bad_line + EXAMPLE_NOTE[len(EXAMPLE_TEXT) + 1 :]
    with pytest.raises(prove.ProofError):
        prove.verify_note(note, "example.com/foo", public)


@pytest.mark.parametrize(
    "tail",
    [
        b"",  # no signature line
        b"- example.com/foo AAAA\n",  # a hyphen, not the em dash
        (f"{DASH}example.com/foo AAAA\n").encode(),  # no space after the dash
        (f"{DASH} example.com/foo\n").encode(),  # no signature
        (f"{DASH} example.com/foo AAAA extra\n").encode(),  # a fourth field
        (f"{DASH} example.com/foo not*base64\n").encode(),
        (f"{DASH} example.com/foo AAAA").encode(),  # no final newline
        (f"{DASH} example.com/foo AAAA\n\n").encode(),  # a blank line among the signatures
    ],
)
def test_a_signature_block_that_does_not_follow_the_format_is_refused(tail: bytes) -> None:
    with pytest.raises(prove.ProofError):
        prove.verify_note(EXAMPLE_TEXT + b"\n" + tail, "example.com/foo", _example_public())


def test_the_text_of_a_note_is_utf8_without_control_characters() -> None:
    public = _example_public()
    line = EXAMPLE_NOTE[len(EXAMPLE_TEXT) + 1 :]
    for text in (b"", b"no final newline", b"bell \x07\n", b"nul \x00\n", b"bad \xff\n", b"\n"):
        with pytest.raises(prove.ProofError):
            prove.verify_note(text + b"\n" + line, "example.com/foo", public)


# -- a signed head ---------------------------------------------------------------------------------


def _parse_note(note: bytes) -> "tuple[bytes, List[tuple[str, bytes]]]":
    """A reader of the signed-note format written for this test, apart from ``prove.py``'s."""
    text, _, signatures = note.rpartition(b"\n\n")
    text += b"\n"
    lines = signatures.decode("utf-8").split("\n")
    assert lines.pop() == ""
    found = []
    for line in lines:
        assert line.startswith(DASH + " ")
        name, encoded = line[2:].split(" ")
        found.append((name, base64.b64decode(encoded, validate=True)))
    return text, found


def test_a_signed_head_is_a_checkpoint_in_a_signed_note_that_a_second_reader_checks() -> None:
    leaves = leaves_of(6)
    signed = prove.signed_head(leaves, CLONE_ID, SEED)
    origin = "flux-clone/" + "ab" * 32
    assert signed.origin == origin and signed.size == 6
    assert signed.head == "sha256:" + tree.root(leaves).hex()
    public = Ed25519PrivateKey.from_private_bytes(SEED).public_key().public_bytes_raw()
    assert signed.public_key == public
    assert signed.verifier_key == prove.verifier_key(origin, public)

    text, found = _parse_note(signed.note)
    root = tree.root(leaves)
    assert text == f"{origin}\n6\n{base64.b64encode(root).decode()}\n".encode()
    assert len(found) == 1 and found[0][0] == origin
    blob = found[0][1]
    expected_id = hashlib.sha256(origin.encode() + b"\n\x01" + public).digest()[:4]
    assert blob[:4] == expected_id and len(blob) == 4 + 64
    Ed25519PublicKey.from_public_bytes(public).verify(blob[4:], text)  # raises if wrong

    checkpoint = prove.verify_signed_head(signed.note, public)
    assert (checkpoint.origin, checkpoint.size, checkpoint.root) == (origin, 6, root)
    assert checkpoint.head == signed.head and checkpoint.tick == 5


def test_a_size_beyond_64_bits_is_a_refusal_and_not_a_crash() -> None:
    root = base64.b64encode(tree.root(leaves_of(3))).decode()
    assert prove.checkpoint_of(f"o\n{2**64 - 1}\n{root}\n").size == 2**64 - 1
    for digits in (21, 4301, 100_000):
        with pytest.raises(prove.ProofError, match="below 2"):
            prove.checkpoint_of(f"o\n{'9' * digits}\n{root}\n")


def test_a_signed_head_does_not_verify_after_a_change_or_under_another_key() -> None:
    leaves = leaves_of(5)
    signed = prove.signed_head(leaves, CLONE_ID, SEED)
    public = signed.public_key
    for position in range(len(signed.note)):
        changed = bytearray(signed.note)
        changed[position] ^= 0x01
        with pytest.raises(prove.ProofError):
            prove.verify_signed_head(bytes(changed), public)
    stranger = Ed25519PrivateKey.from_private_bytes(bytes(32)).public_key().public_bytes_raw()
    with pytest.raises(prove.ProofError):
        prove.verify_signed_head(signed.note, stranger)


def test_a_head_is_signed_under_an_origin_the_caller_names_when_it_is_a_valid_name() -> None:
    leaves = leaves_of(3)
    signed = prove.signed_head(leaves, CLONE_ID, SEED, origin="library.example/clone-1")
    assert signed.origin == "library.example/clone-1"
    assert prove.verify_signed_head(signed.note, signed.public_key).origin == signed.origin
    for bad in ("", "has space", "plus+sign", "new\nline", "tab\there", "no break"):
        with pytest.raises(prove.ProofUsageError):
            prove.signed_head(leaves, CLONE_ID, SEED, origin=bad)


def test_a_signed_head_of_a_clone_with_a_foreign_id_is_refused_for_the_derived_origin() -> None:
    with pytest.raises(prove.ProofUsageError):
        prove.signed_head(leaves_of(2), "not a digest", SEED)


def test_a_checkpoint_body_follows_the_specification() -> None:
    root = tree.root(leaves_of(3))
    good = f"o\n3\n{base64.b64encode(root).decode()}\n"
    assert prove.checkpoint_of(good).size == 3
    assert prove.checkpoint_of(good + "an extension line\n").extensions == ("an extension line",)
    for bad in (
        "",
        "o\n",
        "o\n3\n",
        f"\n3\n{base64.b64encode(root).decode()}\n",  # no origin
        f"o\n03\n{base64.b64encode(root).decode()}\n",  # a leading zero
        f"o\n-3\n{base64.b64encode(root).decode()}\n",
        f"o\n3.0\n{base64.b64encode(root).decode()}\n",
        f"o\n٣\n{base64.b64encode(root).decode()}\n",  # a non-ASCII digit
        f"o\n3\n{base64.b64encode(root[:31]).decode()}\n",  # a short root
        "o\n3\n" + base64.b64encode(root).decode().rstrip("=") + "\n",  # unpadded
        f"o\n3\n{base64.b64encode(root).decode()}",  # no final newline
        f"o\n3\n{base64.b64encode(root).decode()}\n\n",  # a blank extension line
    ):
        with pytest.raises(prove.ProofError):
            prove.checkpoint_of(bad)


def test_a_signed_head_is_refused_when_the_origin_is_not_the_one_a_reader_names() -> None:
    leaves = leaves_of(4)
    signed = prove.signed_head(leaves, CLONE_ID, SEED)
    other = prove.signed_head(leaves, CLONE_ID, SEED, origin="somewhere.example/else")
    # the same key, the same tree: a note of another log says so, and is refused by the name
    assert prove.verify_signed_head(other.note, other.public_key).origin == other.origin
    with pytest.raises(prove.ProofError):
        prove.verify_signed_head(other.note, other.public_key, name=signed.origin)
    assert prove.verify_signed_head(signed.note, signed.public_key, name=signed.origin)
    # a note whose signature line is under the wanted name but whose checkpoint is of another origin
    text = f"somewhere.example/else\n4\n{base64.b64encode(tree.root(leaves)).decode()}\n"
    private = Ed25519PrivateKey.from_private_bytes(SEED)
    public = private.public_key().public_bytes_raw()
    line = base64.b64encode(prove.key_id(signed.origin, public) + private.sign(text.encode()))
    forged = f"{text}\n{DASH} {signed.origin} {line.decode()}\n".encode()
    with pytest.raises(prove.ProofError, match="is of somewhere.example/else"):
        prove.verify_signed_head(forged, public, name=signed.origin)


def test_a_signed_head_anchors_a_proof_to_the_head_it_signed() -> None:
    leaves = leaves_of(9)
    signed = prove.signed_head(leaves, CLONE_ID, SEED)
    document = prove.inclusion_document(leaves, CLONE_ID, 4)
    checkpoint = prove.verify_signed_head(signed.note, signed.public_key)
    anchored = prove.verify_inclusion_document(
        document, head=checkpoint.head, through=checkpoint.tick
    )
    assert anchored.anchored and anchored.ticks_fixed
    older = prove.signed_head(leaves[:5], CLONE_ID, SEED)
    old = prove.verify_signed_head(older.note, older.public_key)
    consistency = prove.consistency_document(leaves, CLONE_ID, old.tick)
    assert prove.verify_consistency_document(
        consistency, old_head=old.head, new_head=checkpoint.head
    ).anchored
    # a head the clone never had, signed by the same key, anchors nothing
    forked = prove.signed_head(leaves_of(5)[:4] + [leaves[7]], CLONE_ID, SEED)
    forged = prove.verify_signed_head(forked.note, forked.public_key)
    with pytest.raises(prove.ProofError):
        prove.verify_consistency_document(consistency, old_head=old.head, new_head=forged.head)
