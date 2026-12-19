# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim clone prove`` and ``fluxsim clone head`` end to end, through the CLI's own ``main``.

Each test reads a clone made leaf by leaf with the directory's own writer (``tests/clone/
test_directory.py``), which is all the two commands need: they read the clone's leaves and its
id, and nothing about the bundle it came from.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict

import pytest

from flux_engine.cli import main
from flux_engine.clone import prove
from flux_engine.clone.directory import CloneDirectory
from tests.clone import _rfc9162 as rfc
from tests.clone.test_directory import commit, make, tick_leaf_for, tick_parts

TICKS = 9
SEED = bytes(range(32))


@pytest.fixture(scope="module")
def clone(tmp_path_factory: pytest.TempPathFactory) -> Path:
    where = tmp_path_factory.mktemp("clones") / "clone"
    with make(where) as directory:
        for k in range(1, TICKS + 1):
            commit(directory, k)
    return where


@pytest.fixture()
def seed_file(tmp_path: Path) -> Path:
    path = tmp_path / "seed.key"
    path.write_bytes(SEED)
    return path


def _out(capsys: pytest.CaptureFixture[str]) -> str:
    return capsys.readouterr().out


def _json(capsys: pytest.CaptureFixture[str]) -> Dict[str, Any]:
    document: Dict[str, Any] = json.loads(capsys.readouterr().out)
    return document


def _prove(clone: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], *more: str) -> Path:
    """Run ``clone prove`` and save the document it prints."""
    assert main(["clone", "prove", str(clone), *more]) == 0
    saved = tmp_path / f"proof-{len(list(tmp_path.iterdir()))}.json"
    saved.write_text(_out(capsys), encoding="utf-8")
    return saved


def _signed(
    clone: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], seed: Path, name: str = "head"
) -> Dict[str, Path]:
    assert main(["clone", "head", str(clone), "--signing-key", str(seed), "--json"]) == 0
    facts = _json(capsys)["artifacts"]
    note = tmp_path / f"{name}.note"
    note.write_bytes(facts["note"].encode("utf-8"))
    public = tmp_path / f"{name}.public.key"
    public.write_text(facts["publicKey"], encoding="utf-8")
    return {"note": note, "public": public}


def _clone_of(path: Path, ticks: int, *, other_from: int = 0) -> Path:
    """A clone of *ticks* ticks; from tick *other_from* on (when set) its streams hold other bytes."""
    with make(path) as directory:
        for k in range(1, ticks + 1):
            if other_from and k >= other_from:
                parts = {name: data + b'{"other":true}\n' for name, data in tick_parts(k).items()}
                directory.write_tick(k, parts, tick_leaf_for(k, parts))
            else:
                commit(directory, k)
    return path


# -- clone prove ------------------------------------------------------------------------------------


def test_a_proof_given_for_a_leaf_checks_against_the_clone_and_under_the_independent_checker(
    clone: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    saved = _prove(clone, tmp_path, capsys, "--leaf", "4")
    document = json.loads(saved.read_text(encoding="utf-8"))
    assert document["format"] == "flux-clone-inclusion-proof/1"
    assert (document["tick"], document["throughTick"]) == (4, TICKS)
    assert rfc.inclusion_holds(
        document["leaf"].encode("utf-8"),
        4,
        TICKS + 1,
        [bytes.fromhex(node[7:]) for node in document["path"]],
        bytes.fromhex(document["head"][7:]),
    )
    assert main(["clone", "prove", "--check", str(saved)]) == 0
    out = _out(capsys)
    assert "inclusion proof holds" in out and "nothing trusted was given" in out
    assert "the document's claim" in out
    assert main(["clone", "prove", str(clone), "--check", str(saved), "--json"]) == 0
    artifacts = _json(capsys)["artifacts"]
    assert artifacts["ok"] is True and artifacts["anchored"] is True
    assert artifacts["ticksConfirmed"] is True and artifacts["anchors"] == ["the clone"]
    assert artifacts["head"] == document["head"]


def test_the_proof_document_is_in_the_json_envelope_under_json(
    clone: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["clone", "prove", str(clone), "--leaf", "0", "--json"]) == 0
    envelope = json.loads(_out(capsys))
    assert envelope["stage"] == "clone-prove" and envelope["ok"] is True
    assert envelope["artifacts"]["format"] == "flux-clone-inclusion-proof/1"
    assert envelope["artifacts"]["tick"] == 0


def test_a_consistency_proof_from_an_earlier_tick_checks_against_the_clone_and_a_given_head(
    clone: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    saved = _prove(clone, tmp_path, capsys, "--consistent-from", "3")
    document = json.loads(saved.read_text(encoding="utf-8"))
    assert (document["oldTick"], document["newTick"]) == (3, TICKS)
    assert rfc.consistency_holds(
        4,
        TICKS + 1,
        bytes.fromhex(document["oldHead"][7:]),
        bytes.fromhex(document["newHead"][7:]),
        [bytes.fromhex(node[7:]) for node in document["path"]],
    )
    assert main(["clone", "prove", str(clone), "--check", str(saved), "--json"]) == 0
    artifacts = _json(capsys)["artifacts"]
    assert artifacts["anchored"] and artifacts["oldAnchored"] and artifacts["ticksConfirmed"]
    anchored = ["--head", document["newHead"], "--old-head", document["oldHead"]]
    assert main(["clone", "prove", "--check", str(saved), *anchored, "--json"]) == 0
    artifacts = _json(capsys)["artifacts"]
    assert artifacts["anchors"] == ["--head"] and artifacts["ticksConfirmed"] is False
    # an old head alone settles the old end and nothing else
    assert (
        main(["clone", "prove", "--check", str(saved), "--old-head", document["oldHead"], "-j"])
        == 0
    )
    artifacts = _json(capsys)["artifacts"]
    assert artifacts["oldAnchored"] is True and artifacts["anchored"] is False
    assert artifacts["anchors"] == ["--old-head"]
    wrong = ["--old-head", "sha256:" + "00" * 32]
    assert main(["clone", "prove", "--check", str(saved), *wrong]) == 1
    assert "not the old head" in capsys.readouterr().err


def test_a_proof_with_one_leaf_changed_is_refused_with_the_reason(
    clone: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    saved = _prove(clone, tmp_path, capsys, "--leaf", "5")
    document = json.loads(saved.read_text(encoding="utf-8"))
    document["leaf"] = document["leaf"].replace(
        '"tick":5', '"tick":5 '
    )  # not the leaf that was hashed
    bad = tmp_path / "tampered.json"
    bad.write_text(json.dumps(document), encoding="utf-8")
    assert main(["clone", "prove", "--check", str(bad), "--json"]) == 1
    envelope = _json(capsys)
    assert envelope["ok"] is False and envelope["artifacts"]["ok"] is False
    assert "leaf" in envelope["artifacts"]["reason"]
    # and a node of the path
    document = json.loads(saved.read_text(encoding="utf-8"))
    document["path"][0] = "sha256:" + "00" * 32
    bad.write_text(json.dumps(document), encoding="utf-8")
    assert main(["clone", "prove", str(clone), "--check", str(bad)]) == 1
    assert "does not hold" in capsys.readouterr().err


def test_a_proof_for_another_clones_head_does_not_check_against_this_clone(
    clone: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    saved = _prove(clone, tmp_path, capsys, "--leaf", "2")
    # a clone of the same ticks but another identity is another clone: the document names its own
    same = _clone_of(tmp_path / "same", TICKS + 3)
    assert main(["clone", "prove", str(same), "--check", str(saved)]) == 1
    assert "is of clone" in capsys.readouterr().err
    # the same document under the other clone's id, as a counterparty could write it: the head is
    # what holds it to the clone
    document = json.loads(saved.read_text(encoding="utf-8"))
    for name, ticks, other_from, said in (
        ("different", TICKS, 4, "is not the head"),
        ("short", 5, 0, "has not reached tick"),
    ):
        built = _clone_of(tmp_path / name, ticks, other_from=other_from)
        with CloneDirectory.open(built) as directory:
            borrowed = tmp_path / f"{name}.json"
            borrowed.write_text(json.dumps({**document, "cloneId": directory.clone_id}), "utf-8")
        assert main(["clone", "prove", str(built), "--check", str(borrowed)]) == 1
        assert said in capsys.readouterr().err


def test_what_cannot_be_asked_is_a_usage_error_and_a_bad_file_is_not_read(
    clone: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["clone", "prove", str(clone), "--leaf", str(TICKS + 1)]) == 2
    assert main(["clone", "prove", str(clone), "--leaf", "-1"]) == 2
    assert main(["clone", "prove", str(clone), "--consistent-from", "99"]) == 2
    assert main(["clone", "prove", "--leaf", "1"]) == 2  # no clone
    assert main(["clone", "prove", str(clone), "--leaf", "1", "--head", "sha256:" + "00" * 32]) == 2
    assert main(["clone", "prove", "--check", str(tmp_path / "missing.json")]) == 2
    saved = _prove(clone, tmp_path, capsys, "--leaf", "1")
    with pytest.raises(SystemExit) as refused:  # a flag's own type refuses it, as argparse does
        main(["clone", "prove", "--check", str(saved), "--head", "nonsense"])
    assert refused.value.code == 2
    assert main(["clone", "prove", "--check", str(saved), "--old-head", "sha256:" + "00" * 32]) == 2
    assert main(["clone", "prove", "--check", str(saved), "--origin", "x"]) == 2
    key = tmp_path / "any.key"
    key.write_bytes(bytes(32))
    assert main(["clone", "head", str(clone), "--trust-key", str(key)]) == 2
    assert main(["clone", "prove", "--check", str(saved), "--checkpoint", str(saved)]) == 2
    both = ["--head", "sha256:" + "00" * 32, "--checkpoint", str(saved)]
    assert main(["clone", "prove", "--check", str(saved), *both]) == 2
    capsys.readouterr()
    for bad in (b"", b"{", b"[]", b"x" * (prove.MAX_BYTES + 1)):
        broken = tmp_path / "broken.json"
        broken.write_bytes(bad)
        assert main(["clone", "prove", "--check", str(broken)]) == 1
    capsys.readouterr()


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symbolic links")
def test_a_proof_file_that_is_a_link_is_not_followed(
    clone: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    saved = _prove(clone, tmp_path, capsys, "--leaf", "1")
    link = tmp_path / "link.json"
    link.symlink_to(saved)
    assert main(["clone", "prove", "--check", str(link)]) == 1
    assert "FLX-2117" in capsys.readouterr().err


# -- clone head -------------------------------------------------------------------------------------


def test_a_head_without_a_key_is_printed_with_its_tick(
    clone: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["clone", "head", str(clone), "--json"]) == 0
    artifacts = _json(capsys)["artifacts"]
    assert artifacts["tick"] == TICKS and artifacts["size"] == TICKS + 1
    assert artifacts["head"].startswith("sha256:") and artifacts["origin"].startswith("flux-clone/")
    assert "note" not in artifacts
    assert main(["clone", "head", str(clone)]) == 0
    assert f"through tick {TICKS}" in _out(capsys)


def test_a_signed_head_is_printed_as_the_note_and_checks_with_the_public_key(
    clone: Path, tmp_path: Path, seed_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["clone", "head", str(clone), "--signing-key", str(seed_file)]) == 0
    printed = _out(capsys)
    note = tmp_path / "head.note"
    note.write_text(printed, encoding="utf-8")  # exactly what was printed, nothing added
    assert printed.endswith("\n") and not printed.endswith("\n\n")
    assert printed.splitlines()[1] == str(TICKS + 1)
    keys = _signed(clone, tmp_path, capsys, seed_file)
    assert keys["note"].read_bytes() == printed.encode("utf-8")

    assert main(["clone", "head", "--check", str(note), "--trust-key", str(keys["public"])]) == 0
    assert "not compared with a clone" in _out(capsys)
    check = ["clone", "head", str(clone), "--check", str(note), "--trust-key", str(keys["public"])]
    assert main([*check, "--json"]) == 0
    artifacts = _json(capsys)["artifacts"]
    assert artifacts["matchesClone"] is True and artifacts["tick"] == TICKS


def test_a_signed_head_is_refused_for_another_key_a_change_or_another_clone(
    clone: Path, tmp_path: Path, seed_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    keys = _signed(clone, tmp_path, capsys, seed_file)
    stranger = tmp_path / "stranger.key"
    stranger.write_bytes(bytes(32))
    assert main(["clone", "head", "--check", str(keys["note"]), "--trust-key", str(stranger)]) == 1
    assert "does not hold" in capsys.readouterr().err

    changed = tmp_path / "changed.note"
    changed.write_bytes(keys["note"].read_bytes().replace(b"\n10\n", b"\n11\n", 1))
    assert changed.read_bytes() != keys["note"].read_bytes()
    assert main(["clone", "head", "--check", str(changed), "--trust-key", str(keys["public"])]) == 1
    capsys.readouterr()

    # another clone has another origin, so a note of this one is not a note of it, whatever it holds
    other = _clone_of(tmp_path / "other", TICKS)
    args = ["clone", "head", str(other), "--check", str(keys["note"])]
    assert main([*args, "--trust-key", str(keys["public"])]) == 1
    assert "no line of the note is signed by flux-clone/" in capsys.readouterr().err
    # told which origin to look for, a clone whose ticks differ does not have the head the note signed
    different = _clone_of(tmp_path / "different", TICKS, other_from=4)
    named = ["--trust-key", str(keys["public"]), "--origin", prove.origin_of(_id_of(clone))]
    assert main(["clone", "head", str(clone), "--check", str(keys["note"]), *named]) == 0
    assert f"the origin is {prove.origin_of(_id_of(clone))}" in capsys.readouterr().out
    assert main(["clone", "head", str(different), "--check", str(keys["note"]), *named]) == 1
    assert "is not the head the note signed" in capsys.readouterr().err


def test_a_note_of_another_log_signed_by_the_same_key_is_not_this_clones(
    clone: Path, tmp_path: Path, seed_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = _clone_of(tmp_path / "other", TICKS)
    foreign = _signed(other, tmp_path, capsys, seed_file, "foreign")
    check = ["clone", "head", str(clone), "--check", str(foreign["note"])]
    assert main([*check, "--trust-key", str(foreign["public"])]) == 1
    assert "is signed by flux-clone/" in capsys.readouterr().err
    # without the clone the note is checked for what it says it is, and the output says whose
    assert (
        main(
            [
                "clone",
                "head",
                "--check",
                str(foreign["note"]),
                "--trust-key",
                str(foreign["public"]),
                "-j",
            ]
        )
        == 0
    )
    facts = _json(capsys)["artifacts"]
    assert facts["matchesClone"] is False and facts["origin"].startswith("flux-clone/")


def test_a_signed_head_of_a_clone_is_checked_after_the_clone_has_gone_on(
    tmp_path: Path, seed_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    grown = tmp_path / "grown"
    with make(grown) as directory:
        for k in range(1, 6):
            commit(directory, k)
    early = _signed(grown, tmp_path, capsys, seed_file, "early")
    with CloneDirectory.open(grown, writer=True) as directory:
        for k in range(6, 9):
            commit(directory, k)
    check = ["clone", "head", str(grown), "--check", str(early["note"]), "--trust-key"]
    assert main([*check, str(early["public"]), "--json"]) == 0
    facts = _json(capsys)["artifacts"]
    assert facts["tick"] == 5 and facts["matchesClone"] is True
    # and it anchors a consistency proof from that tick to the head now, against the clone too
    saved = _prove(grown, tmp_path, capsys, "--consistent-from", "5")
    anchor = ["--checkpoint", str(early["note"]), "--trust-key", str(early["public"])]
    assert main(["clone", "prove", str(grown), "--check", str(saved), *anchor]) == 1
    assert "is not the head" in capsys.readouterr().err  # a head of tick 5 is not the head now


def test_an_origin_names_the_key_a_head_is_signed_under(
    clone: Path, tmp_path: Path, seed_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    named = ["--signing-key", str(seed_file), "--origin", "library.example/branch-1"]
    assert main(["clone", "head", str(clone), *named, "--json"]) == 0
    facts = _json(capsys)["artifacts"]
    assert facts["origin"] == "library.example/branch-1"
    assert facts["verifierKey"].startswith("library.example/branch-1+")
    note = tmp_path / "named.note"
    note.write_bytes(facts["note"].encode("utf-8"))
    public = tmp_path / "public.key"
    public.write_text(facts["publicKey"], encoding="utf-8")
    assert main(["clone", "head", "--check", str(note), "--trust-key", str(public)]) == 0
    capsys.readouterr()
    assert (
        main(
            ["clone", "head", str(clone), "--signing-key", str(seed_file), "--origin", "has space"]
        )
        == 2
    )
    assert main(["clone", "head", str(clone), "--origin", "library.example/branch-1"]) == 2
    capsys.readouterr()


def test_a_signed_head_anchors_a_proof_and_its_tick(
    clone: Path, tmp_path: Path, seed_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    keys = _signed(clone, tmp_path, capsys, seed_file)
    saved = _prove(clone, tmp_path, capsys, "--leaf", "6")
    anchor = ["--checkpoint", str(keys["note"]), "--trust-key", str(keys["public"])]
    assert main(["clone", "prove", "--check", str(saved), *anchor, "--json"]) == 0
    artifacts = _json(capsys)["artifacts"]
    assert artifacts["anchored"] is True and artifacts["ticksConfirmed"] is True
    assert artifacts["anchors"] == ["the checkpoint"]

    # the tick a path ends at is a claim: a document that says another tick, which its path fits
    # as well (a leaf of the left half proves the same for every size that splits that way)
    document = json.loads(saved.read_text(encoding="utf-8"))
    claimed = tmp_path / "claimed.json"
    claimed.write_text(json.dumps({**document, "throughTick": TICKS + 3}), encoding="utf-8")
    assert main(["clone", "prove", "--check", str(claimed), "--head", document["head"]]) == 0
    assert "the document's claim" in capsys.readouterr().out  # a head alone does not fix it
    assert main(["clone", "prove", "--check", str(claimed), *anchor]) == 1
    assert f"ends at tick {TICKS + 3}, not at tick {TICKS}" in capsys.readouterr().err

    # the head of an older tick, signed by the same key, anchors no proof of the head now
    young = _signed(_clone_of(tmp_path / "young", 5), tmp_path, capsys, seed_file, "young")
    older = ["--checkpoint", str(young["note"]), "--trust-key", str(young["public"])]
    assert main(["clone", "prove", "--check", str(saved), *older]) == 1
    assert "no line of the note is signed by" in capsys.readouterr().err  # not this clone's origin
    named = [*older, "--origin", prove.origin_of(_id_of(tmp_path / "young"))]
    assert main(["clone", "prove", "--check", str(saved), *named]) == 1
    assert "is not the head" in capsys.readouterr().err


def _id_of(path: Path) -> str:
    with CloneDirectory.open(path) as directory:
        return str(directory.clone_id)


def test_every_source_given_is_checked_and_none_replaces_another(
    clone: Path, tmp_path: Path, seed_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    keys = _signed(clone, tmp_path, capsys, seed_file)
    saved = _prove(clone, tmp_path, capsys, "--leaf", "3")
    wrong = "sha256:" + "00" * 32
    # a wrong head given with the clone is refused, as it is without it
    assert main(["clone", "prove", str(clone), "--check", str(saved), "--head", wrong]) == 1
    assert "--head: " in capsys.readouterr().err
    assert main(["clone", "prove", "--check", str(saved), "--head", wrong]) == 1
    capsys.readouterr()
    # and so is a checkpoint that is not the clone's head, given with the clone
    young = _signed(_clone_of(tmp_path / "young", 5), tmp_path, capsys, seed_file, "young")
    name = prove.origin_of(_id_of(tmp_path / "young"))
    older = [
        "--checkpoint",
        str(young["note"]),
        "--trust-key",
        str(young["public"]),
        "--origin",
        name,
    ]
    assert main(["clone", "prove", str(clone), "--check", str(saved), *older]) == 1
    assert "the checkpoint: " in capsys.readouterr().err
    # a consistency document with a wrong old head, given with the clone
    grew = _prove(clone, tmp_path, capsys, "--consistent-from", "4")
    assert main(["clone", "prove", str(clone), "--check", str(grew), "--old-head", wrong]) == 1
    assert "--old-head: " in capsys.readouterr().err
    # every one right: each is named, and the document is of the clone and of the origin
    right = ["--checkpoint", str(keys["note"]), "--trust-key", str(keys["public"])]
    args = ["clone", "prove", str(clone), "--check", str(saved), *right, "--json"]
    assert main(args) == 0
    assert _json(capsys)["artifacts"]["anchors"] == ["the checkpoint", "the clone"]


def test_a_document_that_is_not_a_proof_says_so_and_a_bad_note_is_the_notes_fault(
    clone: Path, tmp_path: Path, seed_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = tmp_path / "other.json"
    other.write_text('{"format":"x/1"}', encoding="utf-8")
    assert main(["clone", "prove", "--check", str(other)]) == 1
    assert "format is not one of" in capsys.readouterr().err
    assert main(["clone", "prove", str(clone), "--check", str(other)]) == 1
    assert "format is not one of" in capsys.readouterr().err
    saved = _prove(clone, tmp_path, capsys, "--leaf", "3")
    stranger = tmp_path / "stranger.key"
    stranger.write_bytes(bytes(32))
    keys = _signed(clone, tmp_path, capsys, seed_file)
    bad = ["--checkpoint", str(keys["note"]), "--trust-key", str(stranger)]
    assert main(["clone", "prove", "--check", str(saved), *bad]) == 1
    assert capsys.readouterr().err.startswith("the checkpoint does not hold")


def test_the_clone_group_lists_the_two_commands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["clone", "--help"])
    help_text = capsys.readouterr().out
    assert "prove" in help_text and "head" in help_text
