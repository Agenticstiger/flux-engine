# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The owner's training claim: ``fluxsim models claim`` writes one, ``models check --claim`` checks it."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

import lockkit
import pytest

from flux_engine.cli import build_parser
from flux_engine.concordance.record import Ed25519Signer
from flux_engine.core.errors import FluxError
from flux_engine_agentic import claim as training_claim
from flux_engine_agentic import lock as model_lock
from flux_engine_agentic.cli import run_models

pytestmark = pytest.mark.unit

SEED = bytes(range(32))
OTHER_SEED = bytes(range(1, 33))
STATED_AT = "2026-12-03T09:00:00Z"


def signer(seed: bytes = SEED, key_id: str = "owner-2026") -> Ed25519Signer:
    return Ed25519Signer(private_key=seed, key_id=key_id)


def public(seed: bytes = SEED) -> bytes:
    return signer(seed).public_key


@pytest.fixture
def garden(tmp_path: Path) -> Path:
    """A lock of two models, alpha and beta, with their files, and the owner's key files."""
    doc = lockkit.document(
        lockkit.entry(tmp_path, "alpha", {"models/alpha.gguf": b"alpha-weights"}),
        lockkit.entry(tmp_path, "beta", {"models/beta.gguf": b"beta-weights"}),
    )
    lockkit.write(tmp_path, doc)
    (tmp_path / "owner.key").write_bytes(SEED)
    (tmp_path / "owner.pub").write_bytes(public())
    (tmp_path / "other.pub").write_bytes(public(OTHER_SEED))
    return tmp_path


def lock_of(root: Path) -> model_lock.ModelLock:
    return model_lock.read_lock(root / "flux-model-lock.json")


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> Tuple[int, str, str]:
    args = build_parser().parse_args(["models", *argv])
    status = run_models(args)
    captured = capsys.readouterr()
    return status, captured.out, captured.err


def reference(root: Path, name: str) -> str:
    model = lock_of(root).models[[m.name for m in lock_of(root).models].index(name)]
    return f"local/{name}@{model.digest}"


def claim_command(
    capsys: pytest.CaptureFixture[str], root: Path, *models: str, **overrides: str
) -> Tuple[int, str, str]:
    options: Dict[str, str] = {
        "--lock": str(root / "flux-model-lock.json"),
        "--owner": "Example Garden Society",
        "--records": "the lease and plot registers, 2018 to 2026",
        "--stated-at": STATED_AT,
        "--signing-key": str(root / "owner.key"),
        "--key-id": "owner-2026",
        "--out": str(root / "claim.json"),
    }
    options.update(overrides)
    flat: List[str] = [item for pair in options.items() for item in pair]
    named = [item for model in models for item in ("--model", reference(root, model))]
    return run(capsys, "claim", *named, *flat)


def check_command(
    capsys: pytest.CaptureFixture[str], root: Path, *extra: str, claim: str = "claim.json"
) -> Tuple[int, str, str]:
    return run(
        capsys,
        "check",
        "--lock",
        str(root / "flux-model-lock.json"),
        "--claim",
        str(root / claim),
        "--claim-key",
        str(root / "owner.pub"),
        *extra,
    )


# ----------------------------------------------------------------- the encoding


def test_the_pre_authentication_encoding_is_the_one_of_the_dsse_specifications_example() -> None:
    assert (
        training_claim.pae("http://example.com/HelloWorld", b"hello world")
        == b"DSSEv1 29 http://example.com/HelloWorld 11 hello world"
    )


def test_the_lengths_are_of_bytes_not_characters() -> None:
    assert training_claim.pae("t", "é".encode()) == b"DSSEv1 1 t 2 \xc3\xa9"


# --------------------------------------------------------------------- the command


def test_a_claim_is_written_and_then_checked_and_the_check_prints_what_it_says(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status, out, err = claim_command(capsys, garden, "beta", "alpha")
    assert (status, err) == (0, "")
    assert "claim for 2 models, stated at 2026-12-03T09:00:00Z" in out
    assert "cannot check it" in out
    status, out, err = check_command(capsys, garden)
    assert (status, err) == (0, "")
    assert "owner Example Garden Society" in out
    assert "records the lease and plot registers, 2018 to 2026" in out
    assert "stated at 2026-12-03T09:00:00Z" in out and "owner-2026" in out
    assert reference(garden, "alpha") in out and reference(garden, "beta") in out
    assert "a signature shows who declared it, not that it is true" in out
    assert "published training data list" in out


def test_the_written_envelope_follows_the_specification(garden: Path) -> None:
    capsys_status = run_models(
        build_parser().parse_args(
            [
                "models",
                "claim",
                "--lock",
                str(garden / "flux-model-lock.json"),
                "--model",
                reference(garden, "beta"),
                "--model",
                reference(garden, "alpha"),
                "--owner",
                "Example Garden Society",
                "--records",
                "the registers",
                "--stated-at",
                STATED_AT,
                "--signing-key",
                str(garden / "owner.key"),
                "--key-id",
                "owner-2026",
                "--out",
                str(garden / "claim.json"),
            ]
        )
    )
    assert capsys_status == 0
    text = (garden / "claim.json").read_text(encoding="utf-8")
    assert text.endswith("}\n")
    envelope = json.loads(text)
    assert set(envelope) == {"payloadType", "payload", "signatures"}
    assert envelope["payloadType"] == "application/vnd.in-toto+json"
    statement = json.loads(base64.b64decode(envelope["payload"]))
    assert statement["_type"] == "https://in-toto.io/Statement/v1"
    assert statement["predicateType"].endswith("/model-training-claim/1-0-0")
    assert [s["name"] for s in statement["subject"]] == ["local/alpha", "local/beta"]
    lock = lock_of(garden)
    assert statement["subject"][0]["digest"] == {"sha256": lock.models[0].digest[7:]}
    assert statement["predicate"] == {
        "trainedOnRecords": False,
        "owner": "Example Garden Society",
        "records": "the registers",
        "statedAt": STATED_AT,
    }
    (item,) = envelope["signatures"]
    assert set(item) == {"keyid", "sig"} and item["keyid"] == "owner-2026"
    assert len(base64.b64decode(item["sig"])) == 64


def test_the_command_json_carries_the_claim(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    claim_command(capsys, garden, "alpha")
    status, out, _ = check_command(capsys, garden, "--json")
    document = json.loads(out)["artifacts"]
    assert status == 0
    assert document["claim"]["owner"] == "Example Garden Society"
    assert document["claim"]["models"] == [reference(garden, "alpha")]
    assert document["claim"]["keyIdAsStated"] == "owner-2026"
    assert "keyId" not in document["claim"]
    assert document["claim"]["trustedKey"] == "sha256:" + hashlib.sha256(public()).hexdigest()
    assert document["claim"]["trainedOnRecords"] is False


# ----------------------------------------------------- what the writer refuses


@pytest.mark.parametrize(
    ("overrides", "words"),
    [
        ({"--stated-at": "2026-12-03 09:00:00"}, "statedAt"),
        ({"--stated-at": "2026-12-03T09:00:00+01:00"}, "statedAt"),
        ({"--stated-at": "2026-02-30T09:00:00Z"}, "statedAt"),
        ({"--owner": "   "}, "owner"),
        ({"--records": ""}, "records"),
        ({"--key-id": " "}, "key id"),
    ],
)
def test_a_claim_that_would_not_be_valid_is_refused_and_nothing_is_written(
    garden: Path,
    capsys: pytest.CaptureFixture[str],
    overrides: Dict[str, str],
    words: str,
) -> None:
    status, out, err = claim_command(capsys, garden, "alpha", **overrides)
    assert status == 1 and out == "" and err.startswith("FLX-4114: ") and words in err
    assert not (garden / "claim.json").exists()


def test_a_model_the_lock_does_not_hold_with_that_digest_is_refused(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = build_parser().parse_args(
        [
            "models", "claim", "--lock", str(garden / "flux-model-lock.json"),
            "--model", "local/alpha@sha256:" + "0" * 64,
            "--owner", "o", "--records", "r", "--signing-key", str(garden / "owner.key"),
            "--key-id", "k", "--out", str(garden / "claim.json"),
        ]
    )  # fmt: skip
    assert run_models(args) == 1
    assert "FLX-4111" in capsys.readouterr().err
    assert not (garden / "claim.json").exists()


def test_a_lock_whose_files_do_not_match_is_refused_before_a_claim_is_written(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (garden / "models" / "alpha.gguf").write_bytes(b"changed")
    status, _, err = claim_command(capsys, garden, "beta")
    assert status == 1 and err.startswith("FLX-4109: ")
    assert not (garden / "claim.json").exists()


def test_a_model_named_twice_is_covered_once(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status, out, _ = claim_command(capsys, garden, "alpha", "alpha")
    assert status == 0 and "claim for 1 model," in out


# ------------------------------------------------------------ what the reader refuses


def write_envelope(root: Path, envelope: Dict[str, Any], name: str = "claim.json") -> None:
    (root / name).write_text(json.dumps(envelope), encoding="utf-8")


def signed(
    body: bytes, *, payload_type: str = training_claim.PAYLOAD_TYPE, seed: bytes = SEED
) -> Dict[str, Any]:
    """An envelope over exactly *body*, signed over the encoding of *payload_type* and *body*."""
    return {
        "payloadType": payload_type,
        "payload": base64.b64encode(body).decode("ascii"),
        "signatures": [
            {
                "keyid": "owner-2026",
                "sig": signer(seed).sign(training_claim.pae(payload_type, body)),
            }
        ],
    }


def statement_of(root: Path, *names: str) -> Dict[str, Any]:
    lock = lock_of(root)
    chosen = [m for m in lock.models if m.name in names]
    return training_claim.build_statement(
        chosen, owner="Example Garden Society", records="the registers", stated_at=STATED_AT
    )


def body_of(statement: Dict[str, Any]) -> bytes:
    return json.dumps(statement, separators=(",", ":")).encode("utf-8")


def refused(
    capsys: pytest.CaptureFixture[str], root: Path, *words: str, claim: str = "claim.json"
) -> str:
    status, out, err = check_command(capsys, root, claim=claim)
    assert status == 1 and out == "", out
    assert err.startswith("FLX-4114: "), err
    for word in words:
        assert word in err, (word, err)
    return err


def test_a_good_hand_made_envelope_is_the_baseline_the_refusals_start_from(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_envelope(garden, signed(body_of(statement_of(garden, "alpha"))))
    assert check_command(capsys, garden)[0] == 0


def test_a_payload_that_was_changed_after_signing_is_refused(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    envelope = signed(body_of(statement_of(garden, "alpha")))
    changed = statement_of(garden, "alpha")
    changed["predicate"]["owner"] = "Someone Else"
    envelope["payload"] = base64.b64encode(body_of(changed)).decode("ascii")
    write_envelope(garden, envelope)
    refused(capsys, garden, "no signature verifies")


def test_a_signature_by_another_key_is_refused(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_envelope(garden, signed(body_of(statement_of(garden, "alpha")), seed=OTHER_SEED))
    refused(capsys, garden, "no signature verifies")


def test_a_trusted_key_that_did_not_sign_is_not_enough_and_one_that_did_is_found_among_several(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    claim_command(capsys, garden, "alpha")
    status, _, err = run(
        capsys, "check", "--lock", str(garden / "flux-model-lock.json"),
        "--claim", str(garden / "claim.json"), "--claim-key", str(garden / "other.pub"),
    )  # fmt: skip
    assert status == 1 and "no signature verifies" in err
    status, _, err = run(
        capsys, "check", "--lock", str(garden / "flux-model-lock.json"),
        "--claim", str(garden / "claim.json"),
        "--claim-key", str(garden / "other.pub"), "--claim-key", str(garden / "owner.pub"),
    )  # fmt: skip
    assert (status, err) == (0, "")


def test_a_wrong_payload_type_is_refused_even_when_it_is_signed(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = body_of(statement_of(garden, "alpha"))
    write_envelope(garden, signed(body, payload_type="application/json"))
    refused(capsys, garden, "payloadType")


@pytest.mark.parametrize(
    ("member", "value", "words"),
    [
        ("_type", "https://in-toto.io/Statement/v0.1", "_type"),
        ("predicateType", "https://example.org/other/1-0-0", "predicateType"),
    ],
)
def test_a_wrong_statement_type_or_predicate_type_is_refused(
    garden: Path, capsys: pytest.CaptureFixture[str], member: str, value: str, words: str
) -> None:
    statement = statement_of(garden, "alpha")
    statement[member] = value
    write_envelope(garden, signed(body_of(statement)))
    refused(capsys, garden, words)


def test_a_claim_that_the_models_were_trained_on_the_records_is_refused(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    statement = statement_of(garden, "alpha")
    statement["predicate"]["trainedOnRecords"] = True
    write_envelope(garden, signed(body_of(statement)))
    refused(capsys, garden, "trainedOnRecords is not false")


def test_a_statement_that_breaks_the_schema_is_refused_naming_where(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    statement = statement_of(garden, "alpha")
    statement["predicate"]["extra"] = "x"
    del statement["predicate"]["records"]
    write_envelope(garden, signed(body_of(statement)))
    refused(capsys, garden, "/predicate")


def test_a_subject_with_another_digest_is_refused(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    statement = statement_of(garden, "alpha")
    statement["subject"][0]["digest"]["sha256"] = "1" * 64
    write_envelope(garden, signed(body_of(statement)))
    refused(capsys, garden, "local/alpha", "1" * 64, "with that digest")


def test_a_subject_the_lock_does_not_hold_is_refused(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    statement = statement_of(garden, "alpha")
    statement["subject"][0]["name"] = "local/gamma"
    write_envelope(garden, signed(body_of(statement)))
    refused(capsys, garden, "local/gamma", "not a model of the lock")


def test_subjects_out_of_order_or_repeated_are_refused(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    statement = statement_of(garden, "alpha", "beta")
    statement["subject"].reverse()
    write_envelope(garden, signed(body_of(statement)))
    refused(capsys, garden, "code point order")
    statement = statement_of(garden, "alpha")
    statement["subject"].append(copy.deepcopy(statement["subject"][0]))
    write_envelope(garden, signed(body_of(statement)))
    refused(capsys, garden, "code point order")


def test_a_repeated_key_in_the_payload_is_refused(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = body_of(statement_of(garden, "alpha"))
    doubled = body.replace(
        b'"trainedOnRecords":false', b'"trainedOnRecords":true,"trainedOnRecords":false'
    )
    assert doubled != body
    write_envelope(garden, signed(doubled))
    refused(capsys, garden, "given twice")


def test_a_number_written_as_a_fraction_in_the_payload_is_refused(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = body_of(statement_of(garden, "alpha"))
    fractional = body.replace(b'"trainedOnRecords":false', b'"trainedOnRecords":false,"n":1.0')
    assert fractional != body
    write_envelope(garden, signed(fractional))
    refused(capsys, garden, "fraction")


def test_nan_in_the_payload_is_refused(garden: Path, capsys: pytest.CaptureFixture[str]) -> None:
    body = body_of(statement_of(garden, "alpha"))
    write_envelope(
        garden, signed(body.replace(b'"trainedOnRecords":false', b'"trainedOnRecords":NaN'))
    )
    refused(capsys, garden, "NaN")


@pytest.mark.parametrize(
    "envelope",
    [
        {"payloadType": "x", "payload": "e30=", "signatures": []},
        {"payloadType": "x", "payload": "e30="},
        {"payloadType": "x", "payload": "e30=", "signatures": [{"sig": "AAAA"}]},
        {"payloadType": "x", "payload": "e30=", "signatures": [{"keyid": "k", "sig": "A", "x": 1}]},
        {
            "payloadType": "x",
            "payload": "e30=",
            "signatures": [{"keyid": "k", "sig": "AAAA"}],
            "x": 1,
        },
        {"payloadType": 1, "payload": "e30=", "signatures": [{"keyid": "k", "sig": "AAAA"}]},
        [],
    ],
)
def test_an_envelope_that_is_not_one_is_refused(
    garden: Path, capsys: pytest.CaptureFixture[str], envelope: Any
) -> None:
    (garden / "claim.json").write_text(json.dumps(envelope), encoding="utf-8")
    refused(capsys, garden)


def test_a_payload_that_is_not_base64_or_not_json_is_refused(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    envelope = signed(body_of(statement_of(garden, "alpha")))
    envelope["payload"] = "not base64!"
    write_envelope(garden, envelope)
    refused(capsys, garden, "base64")
    write_envelope(garden, signed(b"{not json"))
    refused(capsys, garden, "not valid JSON")


def test_a_claim_that_is_not_json_or_repeats_a_key_in_the_envelope_is_refused(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (garden / "claim.json").write_text("{", encoding="utf-8")
    refused(capsys, garden, "not valid JSON")
    (garden / "claim.json").write_text('{"payloadType":"a","payloadType":"b"}', encoding="utf-8")
    refused(capsys, garden, "given twice")


def test_a_claim_that_is_a_link_or_missing_or_over_the_cap_is_refused(
    garden: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    refused(capsys, garden, "cannot be read")
    claim_command(capsys, garden, "alpha")
    (garden / "link.json").symlink_to(garden / "claim.json")
    refused(capsys, garden, "link", claim="link.json")
    monkeypatch.setattr(training_claim, "MAX_CLAIM_BYTES", 100)
    refused(capsys, garden, "larger than 100 bytes")


def test_a_claim_is_never_checked_without_a_trusted_key(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    claim_command(capsys, garden, "alpha")
    status, _, err = run(
        capsys, "check", "--lock", str(garden / "flux-model-lock.json"),
        "--claim", str(garden / "claim.json"),
    )  # fmt: skip
    assert status == 1 and err.startswith("FLX-4114: ") and "--claim-key" in err
    status, _, err = run(
        capsys, "check", "--lock", str(garden / "flux-model-lock.json"),
        "--claim-key", str(garden / "owner.pub"),
    )  # fmt: skip
    assert status == 1 and err.startswith("FLX-4114: ") and "--claim" in err


def test_the_key_a_claim_carries_about_itself_is_never_trusted(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    envelope = signed(body_of(statement_of(garden, "alpha")), seed=OTHER_SEED)
    envelope["signatures"][0]["publicKey"] = public(OTHER_SEED).hex()
    write_envelope(garden, envelope)
    refused(capsys, garden)


def test_the_reader_names_the_key_id_the_verifying_signature_gives(garden: Path) -> None:
    body = body_of(statement_of(garden, "alpha"))
    envelope = signed(body, seed=OTHER_SEED)
    envelope["signatures"][0]["keyid"] = "somebody-else"
    envelope["signatures"].append(signed(body)["signatures"][0])
    write_envelope(garden, envelope)
    verified = training_claim.read_claim(garden / "claim.json", lock_of(garden), [public()])
    assert verified.key_id == "owner-2026"
    assert verified.owner == "Example Garden Society"


def test_building_a_claim_for_no_model_is_refused() -> None:
    with pytest.raises(FluxError) as raised:
        training_claim.build_statement([], owner="o", records="r", stated_at=STATED_AT)
    assert raised.value.code.code == "FLX-4114"


def test_the_claim_schema_in_the_package_is_the_one_in_the_specification() -> None:
    packaged = Path(training_claim.__file__).with_name("model-training-claim-1-0.schema.json")
    spec = Path(__file__).resolve().parents[3] / "docs" / "spec" / packaged.name
    assert packaged.read_bytes() == spec.read_bytes()


def test_a_key_file_may_hold_the_key_as_hex_and_a_bad_one_is_refused_with_the_code(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (garden / "owner.key").write_text(SEED.hex() + "\n", encoding="ascii")
    (garden / "owner.pub").write_text(public().hex() + "\n", encoding="ascii")
    assert claim_command(capsys, garden, "alpha")[0] == 0
    assert check_command(capsys, garden)[0] == 0
    (garden / "owner.key").write_bytes(b"short")
    status, out, err = claim_command(capsys, garden, "alpha", **{"--out": str(garden / "x.json")})
    assert status == 1 and out == "" and err.startswith("FLX-4114: ")
    assert not (garden / "x.json").exists()
    (garden / "owner.pub").write_bytes(b"short")
    status, out, err = check_command(capsys, garden)
    assert status == 1 and err.startswith("FLX-4114: ") and "owner.pub" in err
    status, _, err = claim_command(
        capsys, garden, "alpha", **{"--signing-key": str(garden / "absent.key")}
    )
    assert status == 1 and err.startswith("FLX-4114: ") and "absent.key" in err


def test_the_trusted_key_that_verified_is_reported_among_two(
    garden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    claim_command(capsys, garden, "alpha")
    args = [
        "check",
        "--lock",
        str(garden / "flux-model-lock.json"),
        "--claim",
        str(garden / "claim.json"),
        "--claim-key",
        str(garden / "other.pub"),
        "--claim-key",
        str(garden / "owner.pub"),
    ]
    status, out, _ = run(capsys, *args)
    expected = "sha256:" + hashlib.sha256(public()).hexdigest()
    assert status == 0 and f"verified with the trusted key {expected}" in out
    assert "as its signer states it" in out
    status, out, _ = run(capsys, *args, "--json")
    assert json.loads(out)["artifacts"]["claim"]["trustedKey"] == expected
