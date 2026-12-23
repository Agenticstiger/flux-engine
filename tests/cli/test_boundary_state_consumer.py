# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``verify`` and ``ship --boundary-state``: the owner's document in place of the owner's records.

Two state directories, as two parties have: the owner's, where ``fluxsim boundary commit`` forms
the state from the records and writes the document, signed with a test key made for this module;
and the consumer's, which applied the same bundle and holds only the document. The consumer
verifies and ships against the document, and the record names the document it was checked against.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

import flux_engine
from flux_engine.cli import main
from flux_engine.concordance.boundary.state_document import owner_key_id
from flux_engine.concordance.record import Ed25519Signer
from flux_engine.stages.apply import apply
from flux_engine.stages.layout import RunLayout

from .conftest import FIXTURE_BUNDLE

pytestmark = pytest.mark.integration

EXPOSE_ID = "payment_recovery_moment"
#: The columns the fixture's fidelity block declares; any other column is not part of the statistic.
DECLARED_COLUMNS = {"amount", "market", "aborted_at"}
#: Test key material, made for this module and never a key anything ships with.
OWNER_SEED = bytes(range(1, 33))
OTHER_SEED = bytes(range(33, 65))


def _public(seed: bytes) -> bytes:
    return Ed25519Signer(private_key=seed, key_id="_").public_key


def _instant(delta: timedelta = timedelta(0)) -> str:
    moment = datetime.now(timezone.utc) + delta
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _main(capsys: pytest.CaptureFixture[str], argv: List[str]) -> Tuple[int, str, str]:
    capsys.readouterr()
    code = main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@pytest.fixture(scope="module")
def parties(tmp_path_factory: pytest.TempPathFactory) -> Dict[str, Any]:
    """The owner's slice and keys, and a consumer run of the same bundle."""
    root = tmp_path_factory.mktemp("consumer")
    owner = root / "owner"
    applied = apply(FIXTURE_BUNDLE, state_dir=owner)
    assert applied.success, applied.stderr
    layout = RunLayout.for_state_dir(owner, str(applied.artifacts["run_id"]))
    columns = json.loads(layout.seam_attestation_path(EXPOSE_ID).read_text())["columns"]
    rows = [
        dict(zip(columns, json.loads(line), strict=True))
        for line in layout.emit_path(EXPOSE_ID).read_text(encoding="utf-8").splitlines()
        if line
    ]
    slice_path = root / "slice.ndjson"
    slice_path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    seed = root / "owner.seed"
    seed.write_text(OWNER_SEED.hex(), encoding="utf-8")
    owner_key = root / "owner.pub"
    owner_key.write_text(_public(OWNER_SEED).hex(), encoding="utf-8")
    other_key = root / "other.pub"
    other_key.write_text(_public(OTHER_SEED).hex(), encoding="utf-8")
    return {
        "root": root,
        "owner": owner,
        "rows": rows,
        "slice": slice_path,
        "seed": seed,
        "owner_key": owner_key,
        "other_key": other_key,
    }


def _commit(
    capsys: pytest.CaptureFixture[str],
    parties: Dict[str, Any],
    out: Path,
    *,
    slice_path: Path | None = None,
    committed_at: str | None = None,
    signed: bool = True,
) -> None:
    argv = [
        "boundary",
        "commit",
        str(FIXTURE_BUNDLE),
        "--committed-slice",
        f"{EXPOSE_ID}=file://{slice_path or parties['slice']}",
        "-o",
        str(out),
        # One owner directory per test, beside the document: a record set committed again in one
        # directory keeps the time it was first given.
        "--state-dir",
        str(out.parent / "owner-state"),
    ]
    if committed_at is not None:
        argv += ["--committed-at", committed_at]
    if signed:
        argv += ["--signing-key", str(parties["seed"])]
    code, _, err = _main(capsys, argv)
    assert code == 0, err


def _consumer(tmp_path: Path) -> Tuple[Path, str]:
    state = tmp_path / "consumer"
    applied = apply(FIXTURE_BUNDLE, state_dir=state)
    assert applied.success, applied.stderr
    return state, str(applied.artifacts["run_id"])


def _verify(
    capsys: pytest.CaptureFixture[str], state: Path, run_id: str, document: Path, *extra: str
) -> Tuple[int, str, str]:
    return _main(
        capsys,
        [
            "verify",
            str(FIXTURE_BUNDLE),
            "--run-id",
            run_id,
            "--state-dir",
            str(state),
            "--boundary-state",
            f"{EXPOSE_ID}={document}",
            "--json",
            *extra,
        ],
    )


def _ship(
    capsys: pytest.CaptureFixture[str],
    state: Path,
    run_id: str,
    document: Path,
    out: Path,
    *extra: str,
) -> Tuple[int, str, str]:
    return _main(
        capsys,
        [
            "ship",
            str(FIXTURE_BUNDLE),
            "--run-id",
            run_id,
            "--state-dir",
            str(state),
            "-o",
            str(out),
            "--boundary-state",
            f"{EXPOSE_ID}={document}",
            *extra,
        ],
    )


def _ledger_path(state: Path) -> Path:
    return state / "boundary" / "consumer.json"


def _ledger_entries(state: Path) -> List[Dict[str, Any]]:
    owners: List[Dict[str, Any]] = json.loads(_ledger_path(state).read_text(encoding="utf-8"))[
        "owners"
    ]
    return owners


def _exit(capsys: pytest.CaptureFixture[str], argv: List[str]) -> Tuple[int, str]:
    """The exit code and everything printed, for a command that may stop in the argument parser."""
    capsys.readouterr()
    try:
        code = main(argv)
    except SystemExit as exited:
        code = int(exited.code or 0)
    captured = capsys.readouterr()
    return code, captured.out + captured.err


def _fidelity(out: str) -> Dict[str, Any]:
    fidelity: Dict[str, Any] = json.loads(out)["artifacts"]["fidelity"][EXPOSE_ID]
    return fidelity


def test_a_consumer_verifies_and_ships_against_a_signed_document_and_the_record_names_it(
    parties: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = tmp_path / "state.json"
    _commit(capsys, parties, document)
    state, run_id = _consumer(tmp_path)
    key = str(parties["owner_key"])
    code, out, err = _verify(capsys, state, run_id, document, "--trust-owner-key", key)
    assert code == 0, err
    fidelity = _fidelity(out)
    assert fidelity["status"] == "passed"
    assert fidelity["stateDocument"]["ownerAttestation"]["publicKey"] == _public(OWNER_SEED).hex()
    code, _, err = _ship(
        capsys, state, run_id, document, tmp_path / "out", "--trust-owner-key", key
    )
    assert code == 0, err
    record = json.loads(
        RunLayout.for_state_dir(state, run_id).fidelity_record_path(EXPOSE_ID).read_text()
    )
    assert record["recordVersion"] == 2
    written = json.loads(document.read_text())
    held = record["committedState"]
    assert held["ordinal"] == written["state"]["stateOrdinal"]
    assert held["C1"] == written["state"]["C1"]
    assert held["C2"] == written["state"]["C2"]
    assert held["sliceDigest"] == written["state"]["slice"]["digest"]
    assert held["checkOrdinal"] == 1
    assert held["documentDigest"] == fidelity["stateDocument"]["documentDigest"]
    assert str(parties["slice"]) not in json.dumps(record)


def test_two_ships_of_one_document_write_the_same_record(
    parties: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = tmp_path / "state.json"
    _commit(capsys, parties, document)
    state, run_id = _consumer(tmp_path)
    record = RunLayout.for_state_dir(state, run_id).fidelity_record_path(EXPOSE_ID)
    texts = []
    for name in ("a", "b"):
        code, _, err = _ship(
            capsys, state, run_id, document, tmp_path / name, "--signing-key", str(parties["seed"])
        )
        assert code == 0, err
        texts.append(record.read_text())
    assert texts[0] == texts[1]


def test_without_an_owner_key_the_record_says_nobody_attested_the_document(
    parties: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = tmp_path / "state.json"
    _commit(capsys, parties, document, signed=False)
    state, run_id = _consumer(tmp_path)
    code, _, err = _ship(capsys, state, run_id, document, tmp_path / "out")
    assert code == 0, err
    record = json.loads(
        RunLayout.for_state_dir(state, run_id).fidelity_record_path(EXPOSE_ID).read_text()
    )
    assert record["committedState"]["ownerAttestation"] == "none"
    assert not (state / "boundary" / "consumer.json").exists()


@pytest.mark.parametrize("command", ["verify", "ship"])
def test_a_document_signed_by_another_key_or_not_signed_is_refused_with_a_key_given(
    parties: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    signed = tmp_path / "signed.json"
    unsigned = tmp_path / "unsigned.json"
    _commit(capsys, parties, signed)
    _commit(capsys, parties, unsigned, signed=False)
    state, run_id = _consumer(tmp_path)
    for document, key in ((signed, parties["other_key"]), (unsigned, parties["owner_key"])):
        if command == "verify":
            code, out, err = _verify(capsys, state, run_id, document, "--trust-owner-key", str(key))
        else:
            code, out, err = _ship(
                capsys, state, run_id, document, tmp_path / "out", "--trust-owner-key", str(key)
            )
        assert code == 1
        assert "FLX-5046" in out + err
        assert not (tmp_path / "out").exists()


def test_an_older_state_is_refused_once_a_later_one_passed(
    parties: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = tmp_path / "first.json"
    _commit(capsys, parties, first)
    # One record changed in a column the block does not declare: a new record set, so the next
    # ordinal, with the statistic the run's emit still agrees with.
    column = next(name for name in parties["rows"][0] if name not in DECLARED_COLUMNS)
    changed = [dict(row) for row in parties["rows"]]
    changed[0][column] = f"{changed[0][column]}-again"
    later = tmp_path / "later.ndjson"
    later.write_text("\n".join(json.dumps(row) for row in changed) + "\n", encoding="utf-8")
    second = tmp_path / "second.json"
    _commit(capsys, parties, second, slice_path=later)
    ordinals = [json.loads(p.read_text())["state"]["stateOrdinal"] for p in (first, second)]
    assert ordinals[1] > ordinals[0]
    state, run_id = _consumer(tmp_path)
    key = str(parties["owner_key"])
    code, out, err = _verify(capsys, state, run_id, second, "--trust-owner-key", key)
    assert code == 0 and "FLX-5046" not in out + err, out + err
    assert _fidelity(out)["status"] == "passed"
    assert [entry["stateOrdinal"] for entry in _ledger_entries(state)] == [ordinals[1]]
    code, out, err = _verify(capsys, state, run_id, first, "--trust-owner-key", key)
    assert code == 1 and "FLX-5046" in out + err
    assert "already seen state" in out + err


@pytest.mark.parametrize(
    ("ahead", "passes"),
    [(timedelta(minutes=4, seconds=50), True), (timedelta(minutes=6), False)],
    ids=["inside-the-allowance", "past-the-allowance"],
)
def test_a_document_dated_ahead_of_this_clock_passes_only_inside_the_skew_allowance(
    parties: Dict[str, Any],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    ahead: timedelta,
    passes: bool,
) -> None:
    document = tmp_path / "state.json"
    _commit(capsys, parties, document, committed_at=_instant(ahead))
    state, run_id = _consumer(tmp_path)
    code, out, err = _verify(capsys, state, run_id, document)
    fidelity = _fidelity(out)
    assert (fidelity["status"] == "passed") is passes, fidelity
    if not passes:
        assert "dated after" in fidelity["detail"]
    code, _, err = _ship(capsys, state, run_id, document, tmp_path / "out")
    assert (code == 0) is passes, err


def test_a_slice_and_a_document_for_one_table_is_a_usage_error(
    parties: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = tmp_path / "state.json"
    _commit(capsys, parties, document)
    state, run_id = _consumer(tmp_path)
    both = ["--committed-slice", f"{EXPOSE_ID}=file://{parties['slice']}"]
    code, out, err = _verify(capsys, state, run_id, document, *both)
    assert code == 2 and "FLX-5046" in out + err
    code, out, err = _ship(capsys, state, run_id, document, tmp_path / "out", *both)
    assert code == 2 and "FLX-5046" in out + err


def test_a_document_for_a_table_the_run_does_not_emit_is_a_usage_error(
    parties: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = tmp_path / "state.json"
    _commit(capsys, parties, document)
    state, run_id = _consumer(tmp_path)
    code, out, err = _main(
        capsys,
        [
            "verify",
            str(FIXTURE_BUNDLE),
            "--run-id",
            run_id,
            "--state-dir",
            str(state),
            "--boundary-state",
            f"not_a_table={document}",
        ],
    )
    assert code == 2 and "FLX-2111" in out + err and "--boundary-state" in out + err


def test_a_passing_verify_with_a_trusted_key_remembers_the_document(
    parties: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = tmp_path / "state.json"
    _commit(capsys, parties, document)
    state, run_id = _consumer(tmp_path)
    assert not _ledger_path(state).exists()
    code, _, err = _verify(
        capsys, state, run_id, document, "--trust-owner-key", str(parties["owner_key"])
    )
    assert code == 0, err
    held = _ledger_entries(state)
    assert len(held) == 1
    assert held[0]["ownerKey"] == owner_key_id(_public(OWNER_SEED))
    assert held[0]["stateOrdinal"] == json.loads(document.read_text())["state"]["stateOrdinal"]


@pytest.mark.parametrize("command", ["verify", "ship"])
def test_a_signed_document_dated_too_far_ahead_fails_and_remembers_nothing(
    parties: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    document = tmp_path / "state.json"
    _commit(capsys, parties, document, committed_at=_instant(timedelta(minutes=6)))
    state, run_id = _consumer(tmp_path)
    key = str(parties["owner_key"])
    out_dir = tmp_path / "out"
    if command == "verify":
        code, out, err = _verify(capsys, state, run_id, document, "--trust-owner-key", key)
    else:
        code, out, err = _ship(capsys, state, run_id, document, out_dir, "--trust-owner-key", key)
    assert code == 1, out + err
    assert not _ledger_path(state).exists()
    assert not out_dir.exists()


def test_a_verify_whose_document_leg_passes_but_whose_verdict_fails_remembers_nothing(
    parties: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The record on disk is signed by a key nobody trusts, so the verdict fails after the document passed."""
    document = tmp_path / "state.json"
    _commit(capsys, parties, document)
    state, run_id = _consumer(tmp_path)
    code, _, err = _ship(capsys, state, run_id, document, tmp_path / "out")
    assert code == 0, err
    assert not _ledger_path(state).exists()
    unrelated = tmp_path / "unrelated.pub"
    unrelated.write_text(_public(bytes(range(100, 132))).hex(), encoding="utf-8")
    code, out, err = _verify(
        capsys,
        state,
        run_id,
        document,
        "--trust-owner-key",
        str(parties["owner_key"]),
        "--trust-key",
        str(unrelated),
    )
    assert code != 0, out + err
    fidelity = _fidelity(out)
    # The document's own leg ran to its comparison; the record the ship left is what failed.
    assert "stateDocument" in fidelity and "FLX-5046" not in err
    assert fidelity["record"]["status"] == "not trusted"
    assert not _ledger_path(state).exists()


def test_a_ship_the_gate_withholds_remembers_nothing_and_writes_nothing(
    parties: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Every amount is moved far from the run's, so the document is well formed and the comparison fails."""
    amounts = [float(row["amount"]) for row in parties["rows"] if row["amount"] is not None]
    target = 1 if sum(amounts) / len(amounts) > 5000 else 10000
    far = [dict(row) for row in parties["rows"]]
    for row in far:
        if row["amount"] is not None:
            row["amount"] = (
                str(target) if isinstance(row["amount"], str) else type(row["amount"])(target)
            )
    moved = tmp_path / "moved.ndjson"
    moved.write_text("\n".join(json.dumps(row) for row in far) + "\n", encoding="utf-8")
    document = tmp_path / "state.json"
    _commit(capsys, parties, document, slice_path=moved)
    state, run_id = _consumer(tmp_path)
    out_dir = tmp_path / "out"
    code, out, err = _ship(
        capsys, state, run_id, document, out_dir, "--trust-owner-key", str(parties["owner_key"])
    )
    assert code == 1, out + err
    assert "FLX-5046" not in out + err
    assert not out_dir.exists() or not any(out_dir.iterdir())
    assert not _ledger_path(state).exists()


def test_a_ship_whose_pack_is_refused_has_remembered_the_document_and_a_second_ship_passes(
    parties: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The document's checks passed and only the pack failed: the output folder is another run's."""
    document = tmp_path / "state.json"
    _commit(capsys, parties, document)
    state, run_id = _consumer(tmp_path)
    key = ("--trust-owner-key", str(parties["owner_key"]))
    taken = tmp_path / "taken"
    taken.mkdir()
    (taken / f"{FIXTURE_BUNDLE.name}.runtime-evidence.json").write_text("{}", encoding="utf-8")
    code, out, err = _ship(capsys, state, run_id, document, taken, *key)
    assert code == 1, out + err
    assert not list(taken.glob("*.flux.tgz"))
    remembered = _ledger_entries(state)
    assert len(remembered) == 1
    code, _, err = _ship(capsys, state, run_id, document, tmp_path / "free", *key)
    assert code == 0, err
    assert _ledger_entries(state) == remembered


@pytest.mark.parametrize(
    "steps", [("--verify", "--ship"), ("--ship",)], ids=["verify", "no-verify"]
)
def test_a_run_whose_ship_withholds_has_remembered_the_document_only_if_its_verify_passed(
    parties: Dict[str, Any],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    steps: Tuple[str, ...],
) -> None:
    """The record is signed by another key than the one trusted for it, so the ship withholds."""
    document = tmp_path / "state.json"
    _commit(capsys, parties, document)
    state, out_dir = tmp_path / "consumer", tmp_path / "out"
    argv = ["run", str(FIXTURE_BUNDLE), *steps, "-o", str(out_dir), "--state-dir", str(state)]
    argv += ["--boundary-state", f"{EXPOSE_ID}={document}"]
    argv += ["--trust-owner-key", str(parties["owner_key"])]
    argv += ["--signing-key", str(parties["seed"]), "--trust-key", str(parties["other_key"])]
    code, out, err = _main(capsys, argv)
    assert code == 1, out + err
    assert "FLX-8001" in out + err
    assert not list(tmp_path.glob("out/*.flux.tgz"))
    if "--verify" in steps:
        assert len(_ledger_entries(state)) == 1
    else:
        assert not _ledger_path(state).exists()


def test_two_ships_of_one_signed_document_in_two_invocations_agree_and_keep_one_entry(
    parties: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = tmp_path / "state.json"
    _commit(capsys, parties, document)
    state, run_id = _consumer(tmp_path)
    record = RunLayout.for_state_dir(state, run_id).fidelity_record_path(EXPOSE_ID)
    texts = []
    for name in ("a", "b"):
        code, _, err = _ship(
            capsys,
            state,
            run_id,
            document,
            tmp_path / name,
            "--signing-key",
            str(parties["seed"]),
            "--trust-owner-key",
            str(parties["owner_key"]),
        )
        assert code == 0, err
        texts.append(record.read_text())
    assert texts[0] == texts[1]
    assert len(_ledger_entries(state)) == 1


def _whose_document(signed: bool, with_key: bool) -> Tuple[str, str]:
    """How a person is told whose document it was, and whose word its statistic is."""
    if with_key:
        key = owner_key_id(_public(OWNER_SEED))
        return (
            f"the owner's state document, signed by the trusted owner key {key}",
            "the owner's word",
        )
    why = (
        "its signature was not checked, because no owner key was given"
        if signed
        else "it carries no signature"
    )
    return f"a state document attributed to nobody: {why}", "the word of whoever wrote it"


@pytest.mark.parametrize(
    ("signed", "with_key"),
    [(True, True), (True, False), (False, False)],
    ids=["signed", "signed-no-key", "unsigned"],
)
@pytest.mark.parametrize("command", ["verify", "ship", "run"])
def test_a_note_under_the_fidelity_line_says_whose_document_it_was(
    parties: Dict[str, Any],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    command: str,
    signed: bool,
    with_key: bool,
) -> None:
    document = tmp_path / "state.json"
    _commit(capsys, parties, document, signed=signed)
    state, run_id = _consumer(tmp_path)
    argv = [command, str(FIXTURE_BUNDLE), "--state-dir", str(state)]
    argv += ["--verify"] if command == "run" else ["--run-id", run_id]
    argv += ["-o", str(tmp_path / "out")] if command == "ship" else []
    argv += ["--boundary-state", f"{EXPOSE_ID}={document}"]
    argv += ["--trust-owner-key", str(parties["owner_key"])] if with_key else []
    code, out, err = _main(capsys, argv)
    assert code == 0, err
    lines = out.splitlines()
    at = lines.index(f"  fidelity {EXPOSE_ID}: passed")
    whose, _ = _whose_document(signed, with_key)
    assert lines[at + 1] == f"    note: checked against {whose}"
    assert out.count("note: checked against") == 1


@pytest.mark.parametrize(
    ("signed", "with_key"),
    [(True, True), (True, False), (False, False)],
    ids=["signed", "signed-no-key", "unsigned"],
)
def test_the_json_of_verify_keeps_its_members(
    parties: Dict[str, Any],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    signed: bool,
    with_key: bool,
) -> None:
    document = tmp_path / "state.json"
    _commit(capsys, parties, document, signed=signed)
    state, run_id = _consumer(tmp_path)
    key = ["--trust-owner-key", str(parties["owner_key"])] if with_key else []
    code, out, err = _verify(capsys, state, run_id, document, *key)
    assert code == 0, err
    assert "checked against a state document" not in out and "trusted owner key" not in out
    fidelity = _fidelity(out)
    assert set(fidelity) == {"status", "refusals", "outside", "stateDocument"}
    named = fidelity["stateDocument"]
    assert set(named) == {"stateOrdinal", "documentDigest", "ownerAttestation", "age"}
    public = _public(OWNER_SEED)
    assert named["ownerAttestation"] == (
        {"keyId": owner_key_id(public), "publicKey": public.hex()} if with_key else "none"
    )


def test_a_golden_update_says_whose_document_it_was_and_remembers_it(
    parties: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = tmp_path / "state.json"
    _commit(capsys, parties, document)
    state, run_id = _consumer(tmp_path)
    argv = ["verify", str(FIXTURE_BUNDLE), "--run-id", run_id, "--state-dir", str(state)]
    argv += ["--boundary-state", f"{EXPOSE_ID}={document}"]
    argv += ["--trust-owner-key", str(parties["owner_key"])]
    argv += ["--update-golden", "--reason", "first baseline"]
    code, out, err = _main(capsys, argv)
    assert code == 0, err
    whose, _ = _whose_document(True, True)
    assert out.splitlines()[:2] == [
        "golden baseline updated",
        f"  note: fidelity {EXPOSE_ID} checked against {whose}",
    ]
    assert len(_ledger_entries(state)) == 1


@pytest.mark.parametrize(
    ("signed", "with_key"),
    [(True, True), (True, False), (False, False)],
    ids=["signed", "signed-no-key", "unsigned"],
)
def test_evidence_says_which_emit_was_checked_against_the_owners_document_and_who_signed_it(
    parties: Dict[str, Any],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    signed: bool,
    with_key: bool,
) -> None:
    """Without the owner's key a signature is not checked, so a signed document has no signer either."""
    document = tmp_path / "state.json"
    _commit(capsys, parties, document, signed=signed)
    state, run_id = _consumer(tmp_path)
    assert ("signature" in json.loads(document.read_text(encoding="utf-8"))) is signed
    extra = ["--trust-owner-key", str(parties["owner_key"])] if with_key else []
    code, _, err = _ship(capsys, state, run_id, document, tmp_path / "out", *extra)
    assert code == 0, err
    report = (state / "runs" / run_id / "EVIDENCE.md").read_text(encoding="utf-8")
    whose, word = _whose_document(signed, with_key)
    pattern = (
        re.escape(
            f"- `{EXPOSE_ID}`: fidelity checked against {whose} (its statistic and its time are {word}), "
        )
        + r"\d+ declared propert(?:y|ies) within tolerance"
    )
    assert re.search(pattern, report), report
    (line,) = [
        line for line in report.splitlines() if line.startswith(f"- `{EXPOSE_ID}`: fidelity")
    ]
    assert ("the owner's" in line) is with_key


@pytest.mark.parametrize("command", ["verify", "ship", "run"])
@pytest.mark.parametrize("with_slice", [False, True], ids=["no-source", "committed-slice"])
def test_an_owner_key_with_no_document_is_a_usage_error(
    parties: Dict[str, Any],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    command: str,
    with_slice: bool,
) -> None:
    key = ["--trust-owner-key", str(parties["owner_key"])]
    slices = ["--committed-slice", f"{EXPOSE_ID}=file://{parties['slice']}"] if with_slice else []
    out_dir = tmp_path / "out"
    if command == "run":
        state = tmp_path / "fresh"
        argv = ["run", str(FIXTURE_BUNDLE), "--state-dir", str(state), *key, *slices]
    else:
        state, run_id = _consumer(tmp_path)
        argv = [command, str(FIXTURE_BUNDLE), "--run-id", run_id, "--state-dir", str(state)]
        argv += ["-o", str(out_dir)] if command == "ship" else []
        argv += [*key, *slices]
    code, out, err = _main(capsys, argv)
    assert code == 2 and "FLX-5046" in out + err
    assert not out_dir.exists()
    if command == "run":
        assert not (state / "runs").exists()


def test_a_run_given_a_slice_and_a_document_for_one_table_plans_nothing(
    parties: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = tmp_path / "state.json"
    _commit(capsys, parties, document)
    state = tmp_path / "fresh"
    argv = [
        "run",
        str(FIXTURE_BUNDLE),
        "--state-dir",
        str(state),
        "--committed-slice",
        f"{EXPOSE_ID}=file://{parties['slice']}",
        "--boundary-state",
        f"{EXPOSE_ID}={document}",
    ]
    code, out, err = _main(capsys, argv)
    assert code == 2 and "FLX-5046" in out + err
    assert not (state / "runs").exists()


@pytest.mark.parametrize(
    "content",
    [bytes(range(1, 32)), bytes(range(1, 34)), b"a" * 63, b"zz" * 32],
    ids=["31-bytes", "33-bytes", "odd-hex", "not-hex"],
)
def test_an_owner_key_file_that_is_not_32_bytes_raw_or_hex_is_a_usage_error(
    parties: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str], content: bytes
) -> None:
    key = tmp_path / "bad.pub"
    key.write_bytes(content)
    argv = [
        "verify",
        str(FIXTURE_BUNDLE),
        "--run-id",
        "r",
        "--state-dir",
        str(tmp_path / "state"),
        "--boundary-state",
        f"{EXPOSE_ID}={tmp_path / 'state.json'}",
        "--trust-owner-key",
        str(key),
    ]
    code, text = _exit(capsys, argv)
    assert code == 2
    assert "--trust-owner-key" in text


def test_an_owner_key_file_of_32_raw_bytes_is_accepted(
    parties: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = tmp_path / "state.json"
    _commit(capsys, parties, document)
    state, run_id = _consumer(tmp_path)
    raw = tmp_path / "owner.raw.pub"
    raw.write_bytes(_public(OWNER_SEED))
    code, out, err = _verify(capsys, state, run_id, document, "--trust-owner-key", str(raw))
    assert code == 0, out + err
    assert (
        _fidelity(out)["stateDocument"]["ownerAttestation"]["publicKey"]
        == _public(OWNER_SEED).hex()
    )


#: A bundle whose one table declares no fidelity block.
UNDECLARED_BUNDLE = Path(flux_engine.__file__).parent / "starter" / "bundle"


@pytest.mark.parametrize("with_key", [True, False], ids=["key", "no-key"])
@pytest.mark.parametrize("command", ["verify", "ship", "run"])
def test_a_document_for_a_table_with_no_fidelity_block_is_a_usage_error(
    parties: Dict[str, Any],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    command: str,
    with_key: bool,
) -> None:
    """The file does not exist: a command that never opens it must not pass."""
    state, out_dir = tmp_path / "state", tmp_path / "out"
    argv = [command, str(UNDECLARED_BUNDLE), "--state-dir", str(state)]
    argv += ["--boundary-state", f"{EXPOSE_ID}={tmp_path / 'missing.json'}"]
    argv += ["--trust-owner-key", str(parties["owner_key"])] if with_key else []
    if command == "run":
        argv += ["--verify", "--ship", "-o", str(out_dir)]
    else:
        applied = apply(UNDECLARED_BUNDLE, state_dir=state)
        assert applied.success, applied.stderr
        argv += ["--run-id", str(applied.artifacts["run_id"])]
        argv += ["-o", str(out_dir)] if command == "ship" else []
    code, out, err = _main(capsys, argv)
    assert code == 2 and "FLX-5046" in err, out + err
    assert f"names {EXPOSE_ID}, which declares no fidelity block" in err
    assert not out_dir.exists()
    if command == "run":
        assert not state.exists()


def test_a_run_that_neither_verifies_nor_ships_takes_no_document(
    parties: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "state"
    argv = ["run", str(FIXTURE_BUNDLE), "--state-dir", str(state)]
    argv += ["--boundary-state", f"{EXPOSE_ID}={tmp_path / 'missing.json'}"]
    code, out, err = _main(capsys, argv)
    assert code == 2 and "FLX-5046" in err and "--verify or --ship" in err, out + err
    assert not state.exists()


def test_a_run_given_a_document_for_a_table_it_does_not_emit_plans_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "state"
    argv = ["run", str(FIXTURE_BUNDLE), "--verify", "--state-dir", str(state)]
    argv += ["--boundary-state", f"not_a_table={tmp_path / 'missing.json'}"]
    code, out, err = _main(capsys, argv)
    assert code == 2 and "FLX-2111" in err and "--boundary-state" in err, out + err
    assert not state.exists()


def test_a_run_of_a_bundle_that_does_not_resolve_is_refused_by_plan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = ["--state-dir", str(tmp_path / "state"), "--verify"]
    argv = ["run", str(tmp_path / "nowhere"), *missing]
    code, out, err = _main(capsys, argv)
    with_document = [*argv, "--boundary-state", f"{EXPOSE_ID}={tmp_path / 'missing.json'}"]
    assert _main(capsys, with_document) == (code, out, err)
    assert code != 0


def test_a_run_directory_that_lost_the_fidelity_block_fails_a_document(
    parties: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = tmp_path / "state.json"
    _commit(capsys, parties, document)
    state, run_id = _consumer(tmp_path)
    RunLayout.for_state_dir(state, run_id).fidelity_input_path(EXPOSE_ID).unlink()
    code, out, err = _verify(capsys, state, run_id, document)
    assert code == 1, out + err
    fidelity = _fidelity(out)
    assert fidelity["status"] == "failed"
    assert "so the state document was not checked" in fidelity["detail"]


@pytest.mark.parametrize("path", ["", None])
def test_the_python_api_refuses_a_document_with_no_path(tmp_path: Path, path: Any) -> None:
    from flux_engine.stages.verify import verify

    state, run_id = _consumer(tmp_path)
    result = verify(
        FIXTURE_BUNDLE, run_id=run_id, state_dir=state, boundary_state={EXPOSE_ID: path}
    )
    assert result.exit_code == 2 and result.error_code == "FLX-5046", result.stderr
