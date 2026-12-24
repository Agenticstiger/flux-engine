# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``verify`` leaves the scorecard it forms: ``scorecard.json`` in the run directory, or where ``--scorecard-out`` says.

The bytes are the ones ``ship`` writes for the same run and profile, and the document the
``--json`` envelope carries. A run that pins no profile is scored against what its bundle declares
and gets that scorecard as its file; ``ship`` accepts a file of those bytes and refuses any other.
The path ``--scorecard-out`` names is refused, before any leg runs, when the run pins a profile it
was handed none of, or when it is not a place the file may go.
"""

# ruff: noqa: F811
# The fixtures are the scorecard tests' own, imported by name so a run is built one way.

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import tarfile
from contextlib import redirect_stderr, redirect_stdout
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict

import pytest

from flux_engine import engine
from flux_engine.cli import main
from flux_engine.concordance.sampling import SampleRequest
from flux_engine.concordance.scorecard import SCORECARD_FILE
from flux_engine.stages.verify import verify

from .conftest import FIXTURE_BUNDLE
from .test_scorecard_stages import (  # noqa: F401
    Pinned,
    Unpinned,
    _property,
    compiled_and_rows,
    drifted_profile,
    own_pinned,
    own_profile,
    unpinned,
)
from .test_ship_no_follow import _plant

pytestmark = pytest.mark.integration


def _text_of(document: Dict[str, Any]) -> bytes:
    """A scorecard document as ``ship`` writes it: sorted keys, two-space indent, a final newline."""
    return (json.dumps(document, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _packed(archive: Path, name: str) -> bytes:
    with tarfile.open(archive) as packed:
        member = next(item for item in packed.getmembers() if item.name.endswith(f"/run/{name}"))
        extracted = packed.extractfile(member)
        assert extracted is not None
        return extracted.read()


@pytest.fixture
def before_any_leg(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test if the stage reads a single emit: the refusal must come first."""

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a leg ran before the refusal")

    # The package re-exports the stage function under the module's name: look the module up.
    monkeypatch.setattr(sys.modules["flux_engine.stages.verify"], "_run_legs", refuse)


def test_verify_leaves_the_scorecard_ship_writes(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    assert not (pinned.run_dir / SCORECARD_FILE).exists(), "nothing is written before verify"

    verified = pinned.verify(profile=pinned.profile)

    assert verified.success, verified.stderr
    written = (pinned.run_dir / SCORECARD_FILE).read_bytes()
    document = verified.artifacts["scorecard"]["document"]
    assert json.loads(written) == document
    assert written == _text_of(document), "the bytes of the scorecard, as ship writes them"

    shipped = pinned.ship(tmp_path / "out", profile=pinned.profile)
    assert shipped.success, shipped.stderr
    assert (pinned.run_dir / SCORECARD_FILE).read_bytes() == written, "ship writes the same bytes"
    assert _packed(Path(shipped.artifacts["archive"]), SCORECARD_FILE) == written


def test_verify_leaves_the_scorecard_of_a_run_it_fails(
    tmp_path: Path, drifted_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, drifted_profile)

    verified = pinned.verify(profile=pinned.profile)

    assert verified.exit_code == 1, verified.stderr
    written = (pinned.run_dir / SCORECARD_FILE).read_bytes()
    document = verified.artifacts["scorecard"]["document"]
    assert _property(document, "000:mean:amount")["outcome"] == "outside"
    assert written == _text_of(document)
    shipped = pinned.ship(tmp_path / "out", profile=pinned.profile)
    assert shipped.exit_code == 1 and shipped.error_code == "FLX-8001", shipped.stderr
    assert shipped.artifacts["scorecard"] == document, "the withheld ship shows the same scores"
    assert (pinned.run_dir / SCORECARD_FILE).read_bytes() == written, "a withheld ship adds none"


@pytest.mark.parametrize("jobs", [1, 4])
def test_the_file_holds_the_same_bytes_whatever_the_jobs(
    tmp_path: Path, own_profile: Dict[str, Any], jobs: int
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    assert pinned.verify(profile=pinned.profile, jobs=1).success
    one = (pinned.run_dir / SCORECARD_FILE).read_bytes()
    (pinned.run_dir / SCORECARD_FILE).unlink()

    assert pinned.verify(profile=pinned.profile, jobs=jobs).success

    assert (pinned.run_dir / SCORECARD_FILE).read_bytes() == one


def test_the_json_envelope_and_the_file_carry_one_document(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    out = io.StringIO()
    with redirect_stdout(out):
        code = main(
            [
                "verify",
                str(pinned.bundle),
                "--run-id",
                pinned.run_id,
                "--state-dir",
                str(pinned.state),
                "--profile",
                str(pinned.profile),
                "--json",
            ]
        )
    assert code == 0
    envelope = json.loads(out.getvalue())
    written = (pinned.run_dir / SCORECARD_FILE).read_bytes()
    assert json.loads(written) == envelope["artifacts"]["scorecard"]["document"]
    assert written == _text_of(envelope["artifacts"]["scorecard"]["document"])


def test_run_with_verify_leaves_the_scorecard(tmp_path: Path, own_profile: Dict[str, Any]) -> None:
    from flux_engine.stages.run import run

    from .test_scorecard_stages import _pinned_bundle

    bundle, profile, _ = _pinned_bundle(tmp_path / "pinned", own_profile)
    result = run(bundle, state_dir=tmp_path / "state", profile=profile, verify=True)
    assert result.success, result.stderr
    run_dir = tmp_path / "state" / "runs" / result.artifacts["plan"]["run_id"]
    assert json.loads((run_dir / SCORECARD_FILE).read_text("utf-8")) == (
        result.artifacts["verify"]["scorecard"]["document"]
    )


def test_a_run_that_pins_no_profile_gets_the_declared_scorecard_as_its_file(
    unpinned: Unpinned,
) -> None:
    verified = verify(FIXTURE_BUNDLE, run_id=unpinned.run_id, state_dir=unpinned.state)

    assert verified.success, verified.stderr
    document = verified.artifacts["scorecard"]["document"]
    assert document["reference"] == {"kind": "declarations"}
    assert (unpinned.run_dir / SCORECARD_FILE).read_bytes() == _text_of(document)


def test_a_pinned_run_handed_no_profile_gets_no_file(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)

    verified = pinned.verify()

    assert verified.artifacts["scorecard"]["status"] == "not checked"
    assert not (pinned.run_dir / SCORECARD_FILE).exists()


@pytest.mark.parametrize("where", ["linked/cards", "linked/new", "linked/.."])
@pytest.mark.usefixtures("before_any_leg")
def test_scorecard_out_that_a_link_leads_out_of_the_bundle_is_refused_before_any_leg(
    tmp_path: Path, own_profile: Dict[str, Any], where: str
) -> None:
    """The link is higher up than the folder the file goes to, which is no link itself."""
    pinned = Pinned(tmp_path, own_profile)
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "cards").mkdir(parents=True)
    (pinned.bundle / "linked").symlink_to(elsewhere, target_is_directory=True)

    refused = pinned.verify(
        profile=pinned.profile, scorecard_out=pinned.bundle / where / "card.json"
    )

    assert refused.exit_code == 1 and refused.error_code == "FLX-2118", refused.stderr
    assert "goes through a link out of the bundle directory" in refused.stderr
    assert "is no link" in refused.stderr and "outside it" in refused.stderr
    assert not list(tmp_path.rglob("card.json")), "nothing was written"


@pytest.mark.parametrize(
    "typed", ["bundle/out/scorecard.json", "far/card.json", "bundle/../c.json"]
)
def test_a_place_no_link_leads_out_of_the_bundle_is_accepted(tmp_path: Path, typed: str) -> None:
    from flux_engine.stages.verify import _check_scorecard_out

    (tmp_path / "bundle").mkdir()

    _check_scorecard_out(tmp_path / typed, tmp_path / "state", tmp_path / "bundle")


def test_a_sampled_verify_forms_no_scorecard_and_writes_none(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    sample = SampleRequest(fraction=Fraction(1), block_records=8, seed=0)

    verified = pinned.verify(profile=pinned.profile, sample=sample)

    assert verified.success, verified.stderr
    assert not (pinned.run_dir / SCORECARD_FILE).exists()


def test_verify_replaces_a_link_at_the_scorecard(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    scorecard = pinned.run_dir / SCORECARD_FILE
    victim = _plant(scorecard, tmp_path / "outside")

    verified = pinned.verify(profile=pinned.profile)

    assert verified.success, verified.stderr
    assert victim.read_bytes() == b"original", "the file the link pointed at is untouched"
    assert scorecard.is_file() and not scorecard.is_symlink()
    assert json.loads(scorecard.read_text("utf-8"))["overall"]["score"] == "1"


def test_scorecard_out_writes_there_and_leaves_the_run_directory_alone(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    target = tmp_path / "cards" / "card.json"

    verified = pinned.verify(profile=pinned.profile, scorecard_out=target)

    assert verified.success, verified.stderr
    written = target.read_bytes()
    assert written == _text_of(verified.artifacts["scorecard"]["document"])
    assert not (pinned.run_dir / SCORECARD_FILE).exists()
    shipped = pinned.ship(tmp_path / "out", profile=pinned.profile)
    assert shipped.success, shipped.stderr
    assert (pinned.run_dir / SCORECARD_FILE).read_bytes() == written


def test_scorecard_out_replaces_a_link_at_its_name(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    target = tmp_path / "card.json"
    victim = _plant(target, tmp_path / "outside")

    verified = pinned.verify(profile=pinned.profile, scorecard_out=target)

    assert verified.success, verified.stderr
    assert victim.read_bytes() == b"original"
    assert target.is_file() and not target.is_symlink()
    assert json.loads(target.read_text("utf-8"))["overall"]["score"] == "1"


@pytest.mark.usefixtures("before_any_leg")
def test_scorecard_out_refuses_a_linked_directory_before_any_leg(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    real = tmp_path / "real"
    real.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(real, target_is_directory=True)

    refused = pinned.verify(profile=pinned.profile, scorecard_out=linked / "card.json")

    assert refused.exit_code == 1 and refused.error_code == "FLX-2118", refused.stderr
    assert list(real.iterdir()) == [], "nothing was written through the link"
    assert not (pinned.run_dir / SCORECARD_FILE).exists()


@pytest.mark.usefixtures("before_any_leg")
def test_scorecard_out_refuses_a_directory_at_its_name_before_any_leg(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    target = tmp_path / "card.json"
    target.mkdir()

    refused = pinned.verify(profile=pinned.profile, scorecard_out=target)

    assert refused.exit_code == 1 and refused.error_code == "FLX-2125", refused.stderr
    assert "not a regular file" in refused.stderr
    assert list(target.iterdir()) == []


@pytest.mark.parametrize(
    "where", ["runs/{run}/receipt.json", "runs/{run}/scorecard.json", "golden/card.json"]
)
@pytest.mark.usefixtures("before_any_leg")
def test_scorecard_out_refuses_a_place_in_the_state_directory_before_any_leg(
    tmp_path: Path, own_profile: Dict[str, Any], where: str
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    target = pinned.state / where.format(run=pinned.run_id)
    kept = target.read_bytes() if target.exists() else None

    refused = pinned.verify(profile=pinned.profile, scorecard_out=target)

    assert refused.exit_code == 1 and refused.error_code == "FLX-2125", refused.stderr
    assert "state directory" in refused.stderr
    assert (target.read_bytes() if target.exists() else None) == kept


def test_scorecard_out_writes_the_declared_scorecard_of_a_run_that_pins_no_profile(
    unpinned: Unpinned, tmp_path: Path
) -> None:
    target = tmp_path / "card.json"
    (unpinned.run_dir / SCORECARD_FILE).unlink(missing_ok=True)

    verified = verify(
        FIXTURE_BUNDLE, run_id=unpinned.run_id, state_dir=unpinned.state, scorecard_out=target
    )

    assert verified.success, verified.stderr
    assert target.read_bytes() == _text_of(verified.artifacts["scorecard"]["document"])
    assert not (unpinned.run_dir / SCORECARD_FILE).exists()


@pytest.mark.usefixtures("before_any_leg")
def test_scorecard_out_refuses_a_pinned_run_handed_no_profile_before_any_leg(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    target = tmp_path / "card.json"

    refused = pinned.verify(scorecard_out=target)

    assert refused.exit_code == 1 and refused.error_code == "FLX-3109", refused.stderr
    assert "--profile" in refused.stderr
    assert not target.exists()


@pytest.mark.usefixtures("before_any_leg")
def test_scorecard_out_with_a_sample_is_refused_before_any_leg(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    target = tmp_path / "card.json"

    refused = pinned.verify(
        profile=pinned.profile,
        scorecard_out=target,
        sample=SampleRequest(fraction=Fraction(1), block_records=8, seed=0),
    )

    assert refused.exit_code == 2, refused.stderr
    assert "sample" in refused.stderr and "--scorecard-out" in refused.stderr
    assert not target.exists()


def test_the_cli_refuses_a_sample_with_scorecard_out_as_a_usage_error(tmp_path: Path) -> None:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err), pytest.raises(SystemExit) as raised:
        main(
            [
                "verify",
                str(tmp_path),
                "--run-id",
                "x",
                "--sample",
                "1",
                "--scorecard-out",
                str(tmp_path / "card.json"),
            ]
        )
    assert raised.value.code == 2
    message = err.getvalue() + out.getvalue()
    assert "unrecognized" not in message
    assert "a sampled verify forms none" in message


def test_the_cli_writes_the_scorecard_where_scorecard_out_says(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    target = tmp_path / "card.json"
    out = io.StringIO()
    with redirect_stdout(out):
        code = main(
            [
                "verify",
                str(pinned.bundle),
                "--run-id",
                pinned.run_id,
                "--state-dir",
                str(pinned.state),
                "--profile",
                str(pinned.profile),
                "--scorecard-out",
                str(target),
                "--json",
            ]
        )
    assert code == 0
    document = json.loads(out.getvalue())["artifacts"]["scorecard"]["document"]
    assert target.read_bytes() == _text_of(document)
    assert not (pinned.run_dir / SCORECARD_FILE).exists()


def test_the_async_api_takes_scorecard_out(tmp_path: Path, own_profile: Dict[str, Any]) -> None:
    pinned = Pinned(tmp_path, own_profile)
    target = tmp_path / "card.json"

    result = asyncio.run(
        engine.verify(
            pinned.bundle,
            run_id=pinned.run_id,
            state_dir=pinned.state,
            profile=pinned.profile,
            scorecard_out=target,
        )
    )

    assert result.success, result.stderr
    assert target.read_bytes() == _text_of(result.artifacts["scorecard"]["document"])


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symbolic links")
def test_a_stray_file_in_an_unpinned_run_that_is_not_its_scorecard_withholds_the_ship(
    unpinned: Unpinned, tmp_path: Path
) -> None:
    from flux_engine.stages.ship import ship

    verified = verify(FIXTURE_BUNDLE, run_id=unpinned.run_id, state_dir=unpinned.state)
    assert verified.success, verified.stderr
    planted = unpinned.run_dir / SCORECARD_FILE
    planted.write_text('{"met": true}\n', encoding="utf-8")
    try:
        stray = ship(
            FIXTURE_BUNDLE,
            run_id=unpinned.run_id,
            out_dir=tmp_path / "out",
            state_dir=unpinned.state,
        )
        assert stray.error_code == "FLX-8001", stray.stderr
        assert "not the scorecard formed for this run" in stray.stderr
    finally:
        planted.unlink()


@pytest.mark.usefixtures("before_any_leg")
def test_scorecard_out_refuses_the_state_directory_under_another_spelling(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    folded = Path(str(pinned.state).swapcase())
    if not folded.exists():
        pytest.skip("the file system tells letter cases apart")
    target = folded / "runs" / pinned.run_id / "receipt.json"
    kept = (pinned.run_dir / "receipt.json").read_bytes()

    refused = pinned.verify(profile=pinned.profile, scorecard_out=target)

    assert refused.exit_code == 1 and refused.error_code == "FLX-2125", refused.stderr
    assert (pinned.run_dir / "receipt.json").read_bytes() == kept


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a user the mode applies to"
)
def test_a_run_directory_that_cannot_be_written_is_skipped_with_one_note(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    pinned.run_dir.chmod(0o500)
    try:
        refused = pinned.verify(profile=pinned.profile)
        elsewhere = pinned.verify(profile=pinned.profile, scorecard_out=tmp_path / "card.json")
    finally:
        pinned.run_dir.chmod(0o700)

    assert refused.success, refused.stderr
    assert refused.stderr.count("note:") == 1
    assert str(pinned.run_dir) in refused.stderr
    assert "carries on" in refused.stderr and "--scorecard-out" in refused.stderr
    assert not (pinned.run_dir / SCORECARD_FILE).exists()
    assert elsewhere.success, elsewhere.stderr
    assert "note:" not in elsewhere.stderr
    assert (tmp_path / "card.json").is_file()


def test_a_run_whose_artifacts_moved_writes_no_scorecard_file(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    emit = next((pinned.run_dir / "emits").iterdir())
    emit.write_bytes(emit.read_bytes() + b"\n")

    verified = pinned.verify(profile=pinned.profile)

    assert verified.exit_code == 1
    assert not (pinned.run_dir / SCORECARD_FILE).exists()


def test_update_golden_leaves_the_scorecard_file(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)

    updated = pinned.verify(profile=pinned.profile, update_golden=True, reason="first record")

    assert updated.success, updated.stderr
    assert (pinned.run_dir / SCORECARD_FILE).is_file()


def test_scorecard_out_under_a_file_is_refused_with_the_cause(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")

    refused = pinned.verify(profile=pinned.profile, scorecard_out=blocker / "card.json")

    assert refused.exit_code == 1, refused.stderr
    assert refused.error_code in {"FLX-2118", "FLX-2125"}, refused.stderr


def test_scorecard_out_with_dotted_parts_that_leave_the_state_directory_is_written(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    outside = tmp_path / "out"
    outside.mkdir()
    target = pinned.state / ".." / "out" / "card.json"

    written = pinned.verify(profile=pinned.profile, scorecard_out=target)

    assert written.success, written.stderr
    assert (outside / "card.json").is_file()


@pytest.mark.skipif(os.name == "nt", reason="directory modes are not enforced the same way")
def test_scorecard_out_in_a_directory_that_cannot_be_written_is_refused_before_any_leg(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    sealed = tmp_path / "sealed"
    sealed.mkdir()
    sealed.chmod(0o500)
    try:
        refused = pinned.verify(profile=pinned.profile, scorecard_out=sealed / "card.json")
    finally:
        sealed.chmod(0o700)

    assert refused.exit_code == 1 and refused.error_code == "FLX-2125", refused.stderr
    assert "not writable" in refused.stderr


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_scorecard_out_refuses_a_name_that_is_not_a_regular_file(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    pipe = tmp_path / "card.json"
    os.mkfifo(pipe)

    refused = pinned.verify(profile=pinned.profile, scorecard_out=pipe)

    assert refused.exit_code == 1 and refused.error_code == "FLX-2125", refused.stderr
    assert "not a regular file" in refused.stderr
    assert not pipe.is_file()


@pytest.mark.skipif(os.name == "nt", reason="links are not made the same way")
def test_scorecard_out_is_checked_again_just_before_the_write(
    tmp_path: Path, own_profile: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A directory that becomes a link while the legs run is refused, and nothing is written."""
    import importlib

    verify_stage = importlib.import_module("flux_engine.stages.verify")

    pinned = Pinned(tmp_path, own_profile)
    out = tmp_path / "out"
    out.mkdir()
    runs = pinned.state / "runs"
    legs = verify_stage._run_legs

    def swapped(*args: Any, **kwargs: Any) -> Any:
        found = legs(*args, **kwargs)
        out.rmdir()
        out.symlink_to(runs, target_is_directory=True)
        return found

    monkeypatch.setattr(verify_stage, "_run_legs", swapped)

    refused = pinned.verify(profile=pinned.profile, scorecard_out=out / "card.json")

    assert refused.exit_code == 1 and refused.error_code == "FLX-2118", refused.stderr
    assert not (runs / "card.json").exists()


def test_scorecard_out_beside_the_bundles_documents_is_refused_before_any_leg(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    """The reader takes every file directly in the directory, so a scorecard there would spoil it."""
    from flux_engine.stages.validate import validate

    pinned = Pinned(tmp_path, own_profile)
    before = sorted(path.name for path in pinned.bundle.iterdir())

    refused = pinned.verify(profile=pinned.profile, scorecard_out=pinned.bundle / SCORECARD_FILE)

    assert refused.exit_code == 1 and refused.error_code == "FLX-2125", refused.stderr
    assert "inside the bundle directory" in refused.stderr and "outside it" in refused.stderr
    assert str(pinned.bundle / "out" / SCORECARD_FILE) in refused.stderr
    assert sorted(path.name for path in pinned.bundle.iterdir()) == before
    assert validate(pinned.bundle).success


@pytest.mark.parametrize(
    ("folder", "why"),
    [
        ("run", "evidence pack"),
        ("RUN", "evidence pack"),
        ("run/deeper", "evidence pack"),
        ("store", "stored tables"),
        ("store/blobs/sha256", "stored tables"),
    ],
)
@pytest.mark.usefixtures("before_any_leg")
def test_scorecard_out_in_a_folder_the_engine_reads_or_fills_is_refused_before_any_leg(
    tmp_path: Path, own_profile: Dict[str, Any], folder: str, why: str
) -> None:
    pinned = Pinned(tmp_path, own_profile)

    refused = pinned.verify(
        profile=pinned.profile, scorecard_out=pinned.bundle / folder / SCORECARD_FILE
    )

    assert refused.exit_code == 1 and refused.error_code == "FLX-2125", refused.stderr
    assert why in refused.stderr
    assert str(pinned.bundle / "out" / SCORECARD_FILE) in refused.stderr
    assert not (pinned.bundle / folder).exists()


@pytest.mark.parametrize("folder", [".flux", "kept/.flux"])
@pytest.mark.usefixtures("before_any_leg")
def test_scorecard_out_among_the_records_of_earlier_runs_is_refused(
    tmp_path: Path, own_profile: Dict[str, Any], folder: str
) -> None:
    """A state directory in the bundle that this verify does not use is one all the same."""
    pinned = Pinned(tmp_path, own_profile)
    earlier = pinned.bundle / folder / "runs" / "r1"
    earlier.mkdir(parents=True)
    (earlier / "plan.json").write_text("{}", encoding="utf-8")

    refused = pinned.verify(profile=pinned.profile, scorecard_out=earlier / "receipt.json")

    assert refused.exit_code == 1 and refused.error_code == "FLX-2125", refused.stderr
    assert "records of earlier runs" in refused.stderr
    assert sorted(path.name for path in earlier.iterdir()) == ["plan.json"]


@pytest.mark.usefixtures("before_any_leg")
def test_scorecard_out_in_a_bundle_that_was_itself_a_state_directory_is_refused(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    pinned = Pinned(tmp_path, own_profile)
    earlier = pinned.bundle / "runs" / "r1"
    earlier.mkdir(parents=True)
    (earlier / "plan.json").write_text("{}", encoding="utf-8")

    for name in (earlier / "receipt.json", pinned.bundle / "out" / SCORECARD_FILE):
        refused = pinned.verify(profile=pinned.profile, scorecard_out=name)
        assert refused.exit_code == 1 and refused.error_code == "FLX-2125", refused.stderr
        assert "earlier runs" in refused.stderr and "outside it" in refused.stderr


@pytest.mark.parametrize("folder", ["out", "reports/run", "new/deeper"])
def test_scorecard_out_in_a_folder_of_the_bundle_leaves_the_bundle_as_the_reader_sees_it(
    tmp_path: Path, own_profile: Dict[str, Any], folder: str
) -> None:
    from flux_engine.core.kernels import KERNEL_V2
    from flux_engine.seam.resolve import load_bundle
    from flux_engine.stages.pipeline import input_digest_of

    pinned = Pinned(tmp_path, own_profile)
    before = input_digest_of(load_bundle(pinned.bundle), kernel=KERNEL_V2).ref.value
    target = pinned.bundle / folder / SCORECARD_FILE

    written = pinned.verify(profile=pinned.profile, scorecard_out=target)

    assert written.success, written.stderr
    assert not (pinned.run_dir / SCORECARD_FILE).exists()
    assert input_digest_of(load_bundle(pinned.bundle), kernel=KERNEL_V2).ref.value == before
    again = pinned.verify(profile=pinned.profile)
    assert again.success, again.stderr
    assert target.read_bytes() == (pinned.run_dir / SCORECARD_FILE).read_bytes()


def test_ship_packs_a_scorecard_in_a_folder_of_the_bundle_unless_it_writes_there(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    """As the page of ``FLX-2125`` says of every file in a folder of the bundle."""
    pinned = Pinned(tmp_path, own_profile)
    target = pinned.bundle / "out" / SCORECARD_FILE
    assert pinned.verify(profile=pinned.profile, scorecard_out=target).success

    for out, held in ((tmp_path / "dist", True), (pinned.bundle / "out", False)):
        shipped = pinned.ship(out, profile=pinned.profile)
        assert shipped.success, shipped.stderr
        with tarfile.open(Path(shipped.artifacts["archive"])) as packed:
            names = packed.getnames()
        assert any(name.endswith(f"/out/{SCORECARD_FILE}") for name in names) is held


def _file_as_a_parent(root: Path) -> Path:
    blocker = root / "blocker"
    blocker.write_text("x", encoding="utf-8")
    return blocker / "sub" / SCORECARD_FILE


def _a_name_too_long(root: Path) -> Path:
    return root / ("n" * 300) / SCORECARD_FILE


def _a_loop_of_links(root: Path) -> Path:
    (root / "loop-a").symlink_to(root / "loop-b")
    (root / "loop-b").symlink_to(root / "loop-a")
    return root / "loop-a" / "sub" / SCORECARD_FILE


@pytest.mark.parametrize("make", [_file_as_a_parent, _a_name_too_long, _a_loop_of_links])
@pytest.mark.usefixtures("before_any_leg")
def test_scorecard_out_whose_directory_cannot_be_examined_is_refused_before_any_leg(
    tmp_path: Path, own_profile: Dict[str, Any], make: Any
) -> None:
    """A path part that is a file, a loop of links or too long is a refusal, never a crash."""
    pinned = Pinned(tmp_path, own_profile)
    target = make(tmp_path)

    refused = pinned.verify(profile=pinned.profile, scorecard_out=target)

    assert refused.exit_code == 1 and refused.error_code == "FLX-2125", refused.stderr
    assert "cannot be examined" in refused.stderr
    assert "Traceback" not in refused.stderr
    assert not (pinned.run_dir / SCORECARD_FILE).exists()


@pytest.mark.skipif(os.name == "nt", reason="links are not made the same way")
@pytest.mark.parametrize("held_by", ["bundle", "state"])
@pytest.mark.usefixtures("before_any_leg")
def test_scorecard_out_that_links_to_the_bundle_or_state_directory_says_so(
    tmp_path: Path, own_profile: Dict[str, Any], held_by: str
) -> None:
    """The name, or the directory it links to, is inside the directory: refused, link kept."""
    pinned = Pinned(tmp_path, own_profile)
    directory = pinned.bundle if held_by == "bundle" else pinned.state
    name = tmp_path / "card.json"
    name.symlink_to(directory, target_is_directory=True)

    refused = pinned.verify(profile=pinned.profile, scorecard_out=name)

    assert refused.exit_code == 1 and refused.error_code == "FLX-2125", refused.stderr
    assert "or the directory it links to" in refused.stderr
    assert f"inside the {held_by} directory" in refused.stderr
    assert name.is_symlink()


@pytest.mark.skipif(os.name == "nt", reason="links are not made the same way")
def test_scorecard_out_that_links_to_a_file_in_the_bundle_replaces_the_link(
    tmp_path: Path, own_profile: Dict[str, Any]
) -> None:
    """A link to a file there is no place inside the bundle: the write replaces it, never follows."""
    pinned = Pinned(tmp_path, own_profile)
    kept = next(path for path in sorted(pinned.bundle.iterdir()) if path.is_file())
    before = kept.read_bytes()
    name = tmp_path / "card.json"
    name.symlink_to(kept)

    written = pinned.verify(profile=pinned.profile, scorecard_out=name)

    assert written.success, written.stderr
    assert not name.is_symlink() and name.is_file()
    assert kept.read_bytes() == before


def test_the_note_comes_from_the_attempted_write_only(
    tmp_path: Path, own_profile: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run directory the access check calls unwritable, which the write finds writable, gets no note."""
    import importlib

    pinned = Pinned(tmp_path, own_profile)
    run_dir = pinned.run_dir
    real_access = os.access

    def doubtful(path: Any, mode: int, *args: Any, **kwargs: Any) -> bool:
        if Path(path) == run_dir:
            return False
        return real_access(path, mode, *args, **kwargs)

    monkeypatch.setattr(importlib.import_module("flux_engine.stages.verify").os, "access", doubtful)

    written = pinned.verify(profile=pinned.profile)

    assert written.success, written.stderr
    assert "note:" not in written.stderr
    assert (run_dir / SCORECARD_FILE).is_file()
