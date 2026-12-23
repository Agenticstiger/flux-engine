# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim boundary commit``: write what leaves the owner's side of the fidelity check.

The stage is tested through the command, on the fidelity bundle the suite ships. The pins are the
ones a person relies on: the document is the state ``verify`` and ``ship`` form over the same slice
and state directory, a name that exists is never replaced, the slice is opened as a regular file
only, nothing of a record or of the blinding value reaches the output or a refusal, and the
``--json`` envelope says what it holds. The document is format 1-1-0: the slice is named by a keyed
digest and never by its path, and a signing key makes the owner's signature part of it.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.cli import main
from flux_engine.concordance.boundary.consumer import check_owner_signature
from flux_engine.concordance.boundary.state_document import (
    DEFAULT_MAX_SLICE_BYTES,
    SLICE_DIGEST_FUNCTION,
    STATE_DOCUMENT_SCHEMA_URL,
    owner_key_id,
    read_state_document,
)
from flux_engine.concordance.boundary.vault import BlindingVault
from flux_engine.concordance.record import Ed25519Signer
from flux_engine.core.errors import FluxError

pytestmark = pytest.mark.unit

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "telco-fidelity-small"
EXPOSE = "payment_recovery_moment"
SECRET = "zz-secret-value-91"
#: Test key material, made for this module and never a key anything ships with.
OWNER_SEED = bytes(range(1, 33))
OTHER_SEED = bytes(range(33, 65))

ROWS = [
    {
        "subscriber_id": "s-1",
        "aborted_at": "2026-07-05T10:00:00Z",
        "amount": "40.5",
        "market": "IE",
    },
    {"subscriber_id": "s-2", "aborted_at": "2026-07-09T10:00:00Z", "amount": "55", "market": "GB"},
    {
        "subscriber_id": "s-3",
        "aborted_at": "2026-08-05T10:00:00Z",
        "amount": "61.25",
        "market": "FR",
    },
    {"subscriber_id": "s-4", "aborted_at": "2026-08-15T10:00:00Z", "amount": "47", "market": "DE"},
    {"subscriber_id": "s-5", "aborted_at": "2026-09-01T10:00:00Z", "amount": "52", "market": "IE"},
]


@pytest.fixture()
def bundle(tmp_path: Path) -> Path:
    target = tmp_path / "bundle"
    shutil.copytree(FIXTURE, target)
    return target


def _slice(tmp_path: Path, rows: List[Dict[str, Any]] = ROWS, name: str = "slice.ndjson") -> Path:
    path = tmp_path / name
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def _commit(
    capsys: pytest.CaptureFixture[str], bundle: Path, *arguments: str
) -> Tuple[int, str, str]:
    code = main(["boundary", "commit", str(bundle), *arguments])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _args(tmp_path: Path, slice_path: Path, out: str = "state.json") -> List[str]:
    return [
        "--committed-slice",
        f"{EXPOSE}=file://{slice_path}",
        "-o",
        str(tmp_path / out),
        "--state-dir",
        str(tmp_path / "state"),
    ]


def test_the_command_writes_the_document_and_says_what_it_wrote(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = _commit(capsys, bundle, *_args(tmp_path, _slice(tmp_path)))
    assert (code, err) == (0, "")
    document = read_state_document(tmp_path / "state.json")
    assert (document.expose_id, document.ordinal, document.record_count) == (EXPOSE, 1, 5)
    assert f"state 1 of {EXPOSE}: 5 records" in out
    assert document.c2 in out


def test_the_json_envelope_names_what_the_document_holds(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = _commit(capsys, bundle, "--json", *_args(tmp_path, _slice(tmp_path)))
    assert code == 0
    envelope = json.loads(out)
    assert (
        envelope["stage"] == "boundary-commit"
        and envelope["ok"] is True
        and envelope["exitCode"] == 0
    )
    assert envelope["error"] is None
    artifacts = envelope["artifacts"]
    document = read_state_document(tmp_path / "state.json")
    assert artifacts == {
        "path": str(tmp_path / "state.json"),
        "format": STATE_DOCUMENT_SCHEMA_URL,
        "exposeId": EXPOSE,
        "stateOrdinal": 1,
        "recordCount": 5,
        "committedAt": document.committed_at,
        "g": document.g,
        "c2": document.c2,
        "signed": False,
        "ownerKey": None,
    }


def test_the_document_is_of_format_1_1_0_and_names_the_slice_by_a_digest_and_never_by_its_path(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    slice_path = _slice(tmp_path)
    code, out, err = _commit(capsys, bundle, *_args(tmp_path, slice_path))
    assert (code, err) == (0, "")
    text = (tmp_path / "state.json").read_text(encoding="utf-8")
    written = json.loads(text)
    assert written["_schemaURL"] == STATE_DOCUMENT_SCHEMA_URL
    assert "signature" not in written
    reference = written["state"]["slice"]
    assert set(reference) == {"digest", "digestFunction", "firstLine", "lastLine"}
    assert reference["digest"].startswith("hmac-sha256:")
    assert reference["digestFunction"] == SLICE_DIGEST_FUNCTION
    assert (reference["firstLine"], reference["lastLine"]) == (1, 5)
    assert [entry["column"] for entry in written["state"]["C1"]]
    for seen in (text, out, err):
        assert str(slice_path) not in seen


def test_the_same_slice_is_the_same_document_to_the_byte(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    slice_path = _slice(tmp_path)
    assert _commit(capsys, bundle, *_args(tmp_path, slice_path, "a.json"))[0] == 0
    assert _commit(capsys, bundle, *_args(tmp_path, slice_path, "b.json"))[0] == 0
    assert (tmp_path / "a.json").read_bytes() == (tmp_path / "b.json").read_bytes()


def test_a_changed_slice_is_the_next_state_in_the_same_directory(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = _slice(tmp_path)
    moved = [dict(row) for row in ROWS]
    moved[0]["amount"] = "41.5"
    second = _slice(tmp_path, moved, "moved.ndjson")
    _commit(capsys, bundle, *_args(tmp_path, first, "a.json"))
    code, _, _ = _commit(capsys, bundle, *_args(tmp_path, second, "b.json"))
    assert code == 0
    assert read_state_document(tmp_path / "b.json").ordinal == 2
    assert read_state_document(tmp_path / "a.json").ordinal == 1


def test_a_name_that_exists_is_refused_and_left_as_it_was(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "state.json").write_text("the owner's own text", encoding="utf-8")
    code, out, err = _commit(capsys, bundle, "--json", *_args(tmp_path, _slice(tmp_path)))
    assert code == 1
    envelope = json.loads(out)
    assert envelope["ok"] is False and envelope["error"]["code"] == "FLX-5044"
    assert "FLX-5044" in err
    assert (tmp_path / "state.json").read_text(encoding="utf-8") == "the owner's own text"


def test_the_document_and_every_message_hold_no_record_value_and_no_blinding_value(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [dict(row, subscriber_id=f"{SECRET}-{row['subscriber_id']}") for row in ROWS]
    slice_path = _slice(tmp_path, rows)
    code, out, err = _commit(capsys, bundle, *_args(tmp_path, slice_path))
    text = (tmp_path / "state.json").read_text(encoding="utf-8")
    assert code == 0
    for seen in (text, out, err):
        assert SECRET not in seen
    states = (tmp_path / "state" / "boundary" / "states.json").read_text(encoding="utf-8")
    blinding = json.loads(states)
    assert blinding  # the vault holds the secret value; the document never does
    for hex_value in _hex_values(blinding):
        assert hex_value not in text and hex_value not in out


def _hex_values(node: Any) -> List[str]:
    found: List[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if "blind" in key.lower() and isinstance(value, str):
                found.append(value)
            found.extend(_hex_values(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_hex_values(value))
    return found


def test_the_check_budget_is_not_touched_however_often_it_is_written(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    slice_path = _slice(tmp_path)
    for index in range(25):  # the bundle's budget is 20 checks per state
        code, _, _ = _commit(capsys, bundle, *_args(tmp_path, slice_path, f"{index}.json"))
        assert code == 0


def test_a_slice_that_is_a_link_is_refused_and_the_message_names_it(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    real = _slice(tmp_path)
    link = tmp_path / "link.ndjson"
    link.symlink_to(real)
    code, _, err = _commit(capsys, bundle, *_args(tmp_path, link))
    assert code == 1
    assert "FLX-5035" in err and "link.ndjson" in err
    assert not (tmp_path / "state.json").exists()
    assert not (tmp_path / "state").exists()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_a_slice_that_is_a_pipe_is_refused_and_does_not_hang(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pipe = tmp_path / "pipe.ndjson"
    os.mkfifo(pipe)
    code, _, err = _commit(capsys, bundle, *_args(tmp_path, pipe))
    assert code == 1 and "FLX-5035" in err and "not a regular file" in err


def test_a_slice_larger_than_the_bound_is_refused(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    slice_path = _slice(tmp_path)
    size = slice_path.stat().st_size
    code, _, err = _commit(
        capsys, bundle, *_args(tmp_path, slice_path), "--max-slice-bytes", str(size - 1)
    )
    assert code == 1 and "FLX-5035" in err and "larger than" in err
    code, _, _ = _commit(
        capsys, bundle, *_args(tmp_path, slice_path), "--max-slice-bytes", str(size)
    )
    assert code == 0


def test_the_default_bound_is_the_one_the_help_states_and_the_command_applies(
    bundle: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import flux_engine.stages.boundary_state as stage
    from flux_engine.api.stages import StageResult

    with pytest.raises(SystemExit):
        main(["boundary", "commit", "--help"])
    assert str(DEFAULT_MAX_SLICE_BYTES) in capsys.readouterr().out.replace("\n", " ")
    seen: Dict[str, Any] = {}

    def spy(*_args: Any, **kwargs: Any) -> StageResult:
        seen.update(kwargs)
        return StageResult(stage="boundary-commit", exit_code=0)

    monkeypatch.setattr(stage, "boundary_state", spy)
    main(["boundary", "commit", str(bundle), *_args(tmp_path, _slice(tmp_path))])
    assert seen["max_slice_bytes"] == DEFAULT_MAX_SLICE_BYTES == 64 * 1024 * 1024
    main(
        [
            "boundary",
            "commit",
            str(bundle),
            *_args(tmp_path, _slice(tmp_path)),
            "--max-slice-bytes",
            "123",
        ]
    )
    assert seen["max_slice_bytes"] == 123


def test_a_table_the_bundle_does_not_declare_is_refused(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    arguments = _args(tmp_path, _slice(tmp_path))
    arguments[1] = arguments[1].replace(EXPOSE, "no_such_table")
    code, _, err = _commit(capsys, bundle, *arguments)
    assert code == 1 and "no_such_table" in err
    assert not (tmp_path / "state").exists()


def test_a_commitment_time_that_is_not_a_time_is_refused_before_the_state_directory_is_made(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = _commit(
        capsys, bundle, *_args(tmp_path, _slice(tmp_path)), "--committed-at", "yesterday"
    )
    assert code == 1 and "FLX-5022" in err
    assert not (tmp_path / "state").exists()


def test_a_later_declared_time_that_differs_is_refused_and_the_same_time_is_not(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    slice_path = _slice(tmp_path)
    first = "2026-08-01T12:00:00.000Z"
    _commit(capsys, bundle, *_args(tmp_path, slice_path, "a.json"), "--committed-at", first)
    code, _, _ = _commit(
        capsys, bundle, *_args(tmp_path, slice_path, "c.json"), "--committed-at", first
    )
    assert code == 0
    assert (tmp_path / "a.json").read_bytes() == (tmp_path / "c.json").read_bytes()
    code, _, err = _commit(
        capsys,
        bundle,
        *_args(tmp_path, slice_path, "b.json"),
        "--committed-at",
        "2020-01-01T00:00:00.000Z",
    )
    assert code == 1 and "FLX-5044" in err and "never re-dated" in err
    assert not (tmp_path / "b.json").exists()


def test_a_declared_commitment_time_dates_the_first_state(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    declared = "2026-08-01T12:00:00.000Z"
    code, _, _ = _commit(
        capsys, bundle, *_args(tmp_path, _slice(tmp_path)), "--committed-at", declared
    )
    assert code == 0
    assert read_state_document(tmp_path / "state.json").committed_at == declared


def test_a_slice_that_is_not_a_file_url_is_a_usage_error(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(
            [
                "boundary",
                "commit",
                str(bundle),
                "--committed-slice",
                f"{EXPOSE}=/tmp/x",
                "-o",
                "x.json",
            ]
        )
    assert stopped.value.code == 2


def test_two_slices_are_a_usage_error_because_one_document_is_one_table(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    slice_path = _slice(tmp_path)
    with pytest.raises(SystemExit) as stopped:
        main(
            [
                "boundary",
                "commit",
                str(bundle),
                *_args(tmp_path, slice_path),
                "--committed-slice",
                f"other=file://{slice_path}",
            ]
        )
    assert stopped.value.code == 2
    assert "once" in capsys.readouterr().err
    assert not (tmp_path / "state.json").exists()


def test_the_vault_is_the_one_ship_and_verify_use(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    slice_path = _slice(tmp_path)
    _commit(capsys, bundle, *_args(tmp_path, slice_path))
    vault = BlindingVault.for_state_dir(tmp_path / "state")
    assert [state.expose_id for state in vault.entries()] == [EXPOSE]


def _documented_artifact_keys() -> List[str]:
    page = Path(__file__).resolve().parents[2] / "docs" / "reference" / "boundary-state.md"
    section = page.read_text(encoding="utf-8").split("### `artifacts`", 1)[1].split("### ", 1)[0]
    return sorted(
        line.split("|")[1].strip().strip("`")
        for line in section.splitlines()
        if line.startswith("| `")
    )


def test_the_artifacts_the_reference_page_lists_are_the_ones_the_command_prints(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = _commit(capsys, bundle, "--json", *_args(tmp_path, _slice(tmp_path)))
    assert code == 0
    assert sorted(json.loads(out)["artifacts"]) == _documented_artifact_keys()


def test_the_error_codes_the_reference_page_lists_exist() -> None:
    import flux_engine.concordance.errors  # noqa: F401  (registers the 5000 band)
    from flux_stats.errors import catalog

    page = Path(__file__).resolve().parents[2] / "docs" / "reference" / "boundary-state.md"
    section = page.read_text(encoding="utf-8").split("### Error codes", 1)[1]
    listed = {part.split("]")[0] for part in section.split("| [FLX-")[1:]}
    assert listed
    known = {entry.code for entry in catalog()}
    assert {f"FLX-{code}" for code in listed} <= known


def test_the_state_the_command_writes_is_the_state_ship_signs_into_its_record(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Through the real commands, on one state directory: G, C2, the ordinal, the count and the time."""
    import tarfile

    state = tmp_path / "state"
    assert main(["plan", str(bundle), "--state-dir", str(state)]) == 0
    run_id = next((state / "runs").iterdir()).name
    assert main(["apply", str(bundle), "--run-id", run_id, "--state-dir", str(state)]) == 0
    mean = [
        {"subscriber_id": f"s-{i}", "aborted_at": at, "amount": amount, "market": market}
        for i, (at, amount, market) in enumerate(
            [
                ("2026-07-04T09:12:00Z", "4900.0000", "IE"),
                ("2026-07-04T11:40:00Z", "4950.0000", "GB"),
                ("2026-08-05T08:03:00Z", "5000.0000", "FR"),
                ("2026-09-05T16:55:00Z", "4960.0000", "DE"),
            ]
        )
    ]
    slice_path = _slice(tmp_path, mean)
    capsys.readouterr()
    code, _, err = _commit(
        capsys,
        bundle,
        *_args(tmp_path, slice_path),
        "--committed-at",
        "2026-08-01T12:00:00.000Z",
    )
    assert (code, err) == (0, "")
    document = read_state_document(tmp_path / "state.json")
    shipped = main(
        [
            "ship",
            str(bundle),
            "--run-id",
            run_id,
            "--state-dir",
            str(state),
            "-o",
            str(tmp_path / "out"),
            "--committed-slice",
            f"{EXPOSE}=file://{slice_path}",
        ]
    )
    capsys.readouterr()
    assert shipped == 0
    with tarfile.open(next((tmp_path / "out").glob("*.flux.tgz"))) as archive:
        member = next(
            name for name in archive.getnames() if name.endswith(f"fidelity-record-{EXPOSE}.json")
        )
        record = json.loads(archive.extractfile(member).read())  # type: ignore[union-attr]
    committed = record["committedState"]
    assert record["G"] == document.g
    assert committed["C2"] == document.c2
    assert committed["ordinal"] == document.ordinal == 1
    assert committed["recordCount"] == document.record_count == 4
    assert committed["committedAt"] == document.committed_at == "2026-08-01T12:00:00.000Z"
    assert committed["checkOrdinal"] == 1  # writing the document used no check


def test_a_level_the_bundle_does_not_declare_is_refused_and_nothing_is_written_or_kept(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stray = "ZQ-stray-level-17"
    rows = [dict(row) for row in ROWS]
    rows[2]["market"] = stray
    code, out, err = _commit(capsys, bundle, "--json", *_args(tmp_path, _slice(tmp_path, rows)))
    assert code == 1
    envelope = json.loads(out)
    assert envelope["error"]["code"] == "FLX-5005" and envelope["artifacts"] == {}
    assert "market" in err and "row 2" in err and "declared support" in err
    assert stray not in out and stray not in err
    assert not (tmp_path / "state.json").exists()
    assert not (tmp_path / "state").exists()


@pytest.mark.parametrize("marks, code", [(30, 0), (31, 1)])
def test_a_level_with_more_combining_marks_than_a_reader_takes_is_refused_and_not_written(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], marks: int, code: int
) -> None:
    level = "DE" + "\u0301" * marks
    declared = bundle / "simulation.flux.yml"
    text = declared.read_text(encoding="utf-8")
    assert text.count('"DE"') == 1
    declared.write_text(text.replace('"DE"', json.dumps(level)), encoding="utf-8")
    rows = [dict(row, market=level if row["market"] == "DE" else row["market"]) for row in ROWS]
    got, out, err = _commit(capsys, bundle, "--json", *_args(tmp_path, _slice(tmp_path, rows)))
    assert got == code, err
    assert (tmp_path / "state.json").exists() is (code == 0)
    if code == 0:
        assert read_state_document(tmp_path / "state.json").record_count == len(rows)
        return
    assert json.loads(out)["error"]["code"] == "FLX-5044"
    assert "more than 30 combining marks in a row" in err and "\u0301" not in err
    assert not (tmp_path / "state").exists()


def _seed_file(tmp_path: Path, seed: bytes = OWNER_SEED, *, raw: bool = False) -> Path:
    path = tmp_path / "owner.seed"
    if raw:
        path.write_bytes(seed)
    else:
        path.write_text(seed.hex() + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("raw", [False, True], ids=["hex seed file", "raw seed file"])
def test_a_signed_document_carries_a_signature_that_verifies_with_the_public_half(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], raw: bool
) -> None:
    seed = _seed_file(tmp_path, raw=raw)
    code, out, err = _commit(
        capsys,
        bundle,
        "--json",
        *_args(tmp_path, _slice(tmp_path)),
        "--signing-key",
        str(seed),
    )
    assert (code, err) == (0, "")
    public = Ed25519Signer(private_key=OWNER_SEED, key_id="_").public_key
    artifacts = json.loads(out)["artifacts"]
    assert artifacts["signed"] is True
    assert artifacts["ownerKey"] == {"keyId": owner_key_id(public), "publicKey": public.hex()}
    document = read_state_document(tmp_path / "state.json")
    assert document.signature is not None
    assert document.signature["alg"] == "ed25519"
    assert document.signature["keyId"] == owner_key_id(public)
    attested = check_owner_signature(document, public, where="the document")
    assert attested.public_key == public
    other = Ed25519Signer(private_key=OTHER_SEED, key_id="_").public_key
    with pytest.raises(FluxError) as refused:
        check_owner_signature(document, other, where="the document")
    assert refused.value.code.code == "FLX-5046"


def test_the_signature_does_not_change_what_else_the_document_holds(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    slice_path = _slice(tmp_path)
    arguments = _args(tmp_path, slice_path, "unsigned.json")
    assert _commit(capsys, bundle, *arguments)[0] == 0
    arguments = _args(tmp_path, slice_path, "signed.json")
    assert _commit(capsys, bundle, *arguments, "--signing-key", str(_seed_file(tmp_path)))[0] == 0
    unsigned = json.loads((tmp_path / "unsigned.json").read_text(encoding="utf-8"))
    signed = json.loads((tmp_path / "signed.json").read_text(encoding="utf-8"))
    assert set(signed) - set(unsigned) == {"signature"}
    assert {key: signed[key] for key in unsigned} == unsigned


@pytest.mark.parametrize(
    "content",
    [b"", b"\x01" * 31, b"\x01" * 33, b"not a key at all", b"zz" * 32, b"01" * 31],
    ids=["empty", "31 bytes", "33 bytes", "words", "not hex", "short hex"],
)
def test_a_signing_key_file_that_is_not_a_seed_is_refused_and_nothing_is_written(
    bundle: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    content: bytes,
) -> None:
    key = tmp_path / "bad.seed"
    key.write_bytes(content)
    with pytest.raises(SystemExit) as stopped:
        main(
            [
                "boundary",
                "commit",
                str(bundle),
                *_args(tmp_path, _slice(tmp_path)),
                "--signing-key",
                str(key),
            ]
        )
    assert stopped.value.code == 2
    err = capsys.readouterr().err
    assert "--signing-key" in err and "bad.seed" in err
    assert not (tmp_path / "state.json").exists()
    assert not (tmp_path / "state").exists()


def test_a_signing_key_file_that_is_missing_is_refused_and_nothing_is_written(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(
            [
                "boundary",
                "commit",
                str(bundle),
                *_args(tmp_path, _slice(tmp_path)),
                "--signing-key",
                str(tmp_path / "absent.seed"),
            ]
        )
    assert stopped.value.code == 2
    assert "absent.seed" in capsys.readouterr().err
    assert not (tmp_path / "state.json").exists()


def test_a_signed_commit_prints_the_public_half_the_consumer_is_handed(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = _commit(
        capsys,
        bundle,
        *_args(tmp_path, _slice(tmp_path)),
        "--signing-key",
        str(_seed_file(tmp_path)),
    )
    assert (code, err) == (0, "")
    public = Ed25519Signer(private_key=OWNER_SEED, key_id="_").public_key
    assert out.splitlines()[-1] == f"signed by {owner_key_id(public)}, public key {public.hex()}"
    assert OWNER_SEED.hex() not in out
