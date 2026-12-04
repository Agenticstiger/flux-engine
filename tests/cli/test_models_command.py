# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim models``: a name in the core, work in a distribution the core loads only when it runs.

What the core owes is on the cold path and at the refusal: ``--help`` imports nothing of
``flux_engine_agentic``; the command is refused, with the install step, where the distribution
is not installed; and a directory of that name on the current directory is never imported, not
even when the distribution is installed. The tests that need the distribution installed skip
where it is not, and fail rather than skip under ``FLUX_AGENTIC_INSTALLED=1``, which
``make test-agentic`` sets: a run that was meant to cover the installed case cannot pass by
skipping it.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from importlib import metadata
from pathlib import Path
from typing import List, Sequence

import pytest

from flux_engine.cli import build_parser, main

pytestmark = pytest.mark.integration

MODULE = "flux_engine_agentic"
INSTALL_STEP = "pip install ./packages/flux-engine-agentic"


def _installed() -> bool:
    try:
        metadata.distribution("flux-engine-agentic")
    except metadata.PackageNotFoundError:
        return False
    return True


def run_flux(args: Sequence[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run ``python -m flux_engine.cli`` as a subprocess, as an installed ``fluxsim`` runs."""
    return subprocess.run(
        [sys.executable, "-m", "flux_engine.cli", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=120,
    )


INSTALLED = _installed()
REQUIRED = os.environ.get("FLUX_AGENTIC_INSTALLED") == "1"


@pytest.fixture
def distribution_installed() -> None:
    if INSTALLED:
        return
    if REQUIRED:
        pytest.fail("FLUX_AGENTIC_INSTALLED=1, and flux-engine-agentic is not installed")
    pytest.skip("flux-engine-agentic is not installed here")


@pytest.fixture
def distribution_absent() -> None:
    if INSTALLED:
        pytest.skip("flux-engine-agentic is installed here, so the absent case cannot be shown")


def _modules_after(argv: List[str]) -> List[str]:
    """The ``flux_engine_agentic`` modules a fresh interpreter holds after ``main(argv)``."""
    script = (
        "import sys\n"
        "from flux_engine.cli import main\n"
        f"try:\n    main({argv!r})\n"
        "except SystemExit:\n    pass\n"
        "print(sorted(name for name in sys.modules if name.split('.')[0] == "
        f"{MODULE!r}))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=120
    )
    return list(json.loads(result.stdout.strip().splitlines()[-1].replace("'", '"')))


@pytest.mark.parametrize(
    "argv", [["--help"], ["models", "--help"], ["plugins"], ["explain", "FLX-4105"]]
)
def test_help_and_other_commands_import_nothing_of_the_distribution(argv: List[str]) -> None:
    assert _modules_after(argv) == []


def test_building_the_parser_imports_nothing_of_the_distribution() -> None:
    script = (
        "import sys\n"
        "from flux_engine.cli import build_parser\n"
        "build_parser()\n"
        f"print([name for name in sys.modules if name.split('.')[0] == {MODULE!r}])\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=120
    )
    assert result.stdout.strip() == "[]", result.stderr


def test_models_is_a_command_with_a_repeatable_port_and_an_endpoint() -> None:
    args = build_parser().parse_args(
        ["models", "--port", "9931", "--port", "8080", "--endpoint", "http://127.0.0.1:1"]
    )
    assert args.command == "models"
    assert args.port == ["9931", "8080"]
    assert args.endpoint == "http://127.0.0.1:1"
    bare = build_parser().parse_args(["models"])
    assert bare.port is None
    assert bare.endpoint is None


def test_the_help_says_it_is_planned_in_no_release_loopback_only_and_downloads_nothing() -> None:
    from flux_engine.cli._parser import _children

    text = " ".join(_children(build_parser())["models"].format_help().split())
    assert "Planned, and in no release" in text
    assert "ships in no release" in text
    assert "is not published" in text
    assert "loopback" in text
    assert "nothing is downloaded" in text
    assert INSTALL_STEP in text
    assert "off by default" not in text


def test_models_lock_parses_its_files_and_declarations() -> None:
    args = build_parser().parse_args(
        [
            "models", "lock", "a.gguf", "b.gguf", "--lock", "k/lock.json", "--name", "m",
            "--format", "safetensors", "--source-uri", "https://example.org/m", "--no-revision",
            "--provider", "P", "--licence", "custom", "--licence-uri", "https://example.org/t",
            "--disclosure", "none", "--not-trained-on-records", "--replace",
        ]
    )  # fmt: skip
    assert args.command == "models"
    assert args.models_command == "lock"
    assert args.files == ["a.gguf", "b.gguf"]
    assert args.lock == "k/lock.json"
    assert args.format == "safetensors"
    assert args.no_revision is True and args.revision is None
    assert args.not_trained_on_records is True and args.replace is True
    assert args.stage_name == "models-lock"


def test_models_lock_does_not_make_the_owners_declaration_a_usage_error() -> None:
    args = build_parser().parse_args(
        [
            "models", "lock", "a.gguf", "--name", "m", "--source-uri", "https://example.org/m",
            "--revision", "v1", "--provider", "P", "--licence", "open", "--spdx", "MIT",
            "--disclosure", "full",
        ]
    )  # fmt: skip
    assert args.not_trained_on_records is False  # the command refuses it with FLX-4112


def test_models_check_parses_a_lock_a_model_and_json() -> None:
    args = build_parser().parse_args(
        ["models", "check", "--lock", "k/lock.json", "--model", "local/m@sha256:00", "--json"]
    )
    assert args.models_command == "check"
    assert args.lock == "k/lock.json"
    assert args.model == "local/m@sha256:00"
    assert args.json is True
    assert args.stage_name == "models-check"
    bare = build_parser().parse_args(["models", "check"])
    assert bare.lock is None and bare.model is None


def test_models_check_parses_the_signature_and_claim_flags() -> None:
    args = build_parser().parse_args(
        [
            "models", "check", "--verify-signatures", "--signature-certificate", "leaf.pem",
            "--certificate-chain", "a.pem", "--certificate-chain", "b.pem",
            "--claim", "claim.json", "--claim-key", "owner.pub",
        ]
    )  # fmt: skip
    assert args.verify_signatures is True
    assert args.signature_certificate == "leaf.pem" and args.signature_key is None
    assert args.certificate_chain == ["a.pem", "b.pem"]
    assert args.claim == "claim.json" and args.claim_key == ["owner.pub"]
    bare = build_parser().parse_args(["models", "check"])
    assert bare.verify_signatures is False
    assert bare.signature_key is None and bare.signature_certificate is None
    assert bare.certificate_chain is None and bare.claim is None and bare.claim_key is None


def test_a_signature_key_and_a_signature_certificate_cannot_be_given_together() -> None:
    with pytest.raises(SystemExit) as raised:
        build_parser().parse_args(
            ["models", "check", "--signature-key", "k.pem", "--signature-certificate", "c.pem"]
        )
    assert raised.value.code == 2


def test_models_claim_parses_the_models_the_text_and_the_key(tmp_path: Path) -> None:
    key = tmp_path / "owner.key"
    key.write_bytes(bytes(range(32)))
    args = build_parser().parse_args(
        [
            "models", "claim", "--lock", "k/lock.json", "--model", "local/a@sha256:00",
            "--model", "local/b@sha256:01", "--owner", "Example Society",
            "--records", "the registers", "--stated-at", "2026-12-03T09:00:00Z",
            "--signing-key", str(key), "--key-id", "owner-2026", "--out", "claim.json",
        ]
    )  # fmt: skip
    assert args.models_command == "claim" and args.stage_name == "models-claim"
    assert args.model == ["local/a@sha256:00", "local/b@sha256:01"]
    assert args.owner == "Example Society" and args.records == "the registers"
    assert args.stated_at == "2026-12-03T09:00:00Z"
    assert args.signing_key == str(key)
    assert args.key_id == "owner-2026" and args.out == "claim.json"


def test_models_bom_parses_the_lock_the_models_and_where_to_write() -> None:
    args = build_parser().parse_args(
        [
            "models", "bom", "--lock", "k/lock.json", "--model", "local/a@sha256:00",
            "--model", "local/b@sha256:11", "--out", "ml-bom.cdx.json", "--replace",
        ]
    )  # fmt: skip
    assert args.models_command == "bom" and args.stage_name == "models-bom"
    assert args.lock == "k/lock.json" and args.out == "ml-bom.cdx.json"
    assert args.model == ["local/a@sha256:00", "local/b@sha256:11"] and args.replace is True
    bare = build_parser().parse_args(["models", "bom", "--model", "x", "--out", "y"])
    assert bare.lock is None and bare.replace is False


def test_models_bom_needs_a_model_and_a_place_to_write() -> None:
    for argv in (["models", "bom", "--out", "y"], ["models", "bom", "--model", "x"]):
        with pytest.raises(SystemExit):
            build_parser().parse_args(argv)


def test_models_claim_needs_a_model_the_text_a_key_and_a_place_to_write() -> None:
    for missing in ("--model", "--owner", "--records", "--signing-key", "--key-id", "--out"):
        given = {
            "--model": "local/a@sha256:00",
            "--owner": "o",
            "--records": "r",
            "--signing-key": __file__,
            "--key-id": "k",
            "--out": "c.json",
        }
        del given[missing]
        argv = ["models", "claim", *[x for pair in given.items() for x in pair]]
        with pytest.raises(SystemExit) as raised:
            build_parser().parse_args(argv)
        assert raised.value.code == 2, missing


def test_models_alone_is_still_the_probe() -> None:
    args = build_parser().parse_args(["models", "--port", "9931"])
    assert args.models_command is None
    assert args.port == ["9931"]


def test_the_help_of_the_lock_commands_says_they_are_planned_and_in_no_release() -> None:
    from flux_engine.cli._parser import _children

    models = _children(build_parser())["models"]
    for name in ("lock", "claim", "check", "bom"):
        text = " ".join(_children(models)[name].format_help().split())
        assert "Planned, and in no release" in text
        assert "is not published" in text
        assert INSTALL_STEP in text
        assert "nothing is fetched" in text.lower()
    lock = " ".join(_children(models)["lock"].format_help().split())
    assert "--not-trained-on-records" in lock
    assert "labelled so and never the default" in lock


def test_the_models_help_lists_its_commands_and_the_top_level_help_still_omits_models() -> None:
    from flux_engine.cli._parser import _children

    assert sorted(_children(_children(build_parser())["models"])) == [
        "bom",
        "check",
        "claim",
        "lock",
    ]
    top = build_parser().format_help()
    assert not any(line.split()[:1] == ["models"] for line in top.splitlines())


def test_the_top_level_help_does_not_list_the_planned_command() -> None:
    text = build_parser().format_help()
    assert not any(line.split()[:1] == ["models"] for line in text.splitlines())
    assert "list the models" not in text


def test_without_the_distribution_models_is_refused_with_the_install_step(
    tmp_path: Path, distribution_absent: None
) -> None:
    result = run_flux(["models"], cwd=tmp_path)
    assert result.returncode == 1
    assert result.stdout == ""
    assert "FLX-4105" in result.stderr
    assert "is not installed" in result.stderr
    assert INSTALL_STEP in result.stderr


def test_without_the_distribution_the_refusal_is_the_envelope_under_json(
    tmp_path: Path, distribution_absent: None
) -> None:
    result = run_flux(["--json", "models"], cwd=tmp_path)
    document = json.loads(result.stdout)
    assert document["stage"] == "models"
    assert document["ok"] is False
    assert document["error"]["code"] == "FLX-4105"
    assert INSTALL_STEP in document["error"]["message"]
    assert result.returncode == document["exitCode"] == 1


def test_with_the_distribution_installed_json_is_refused_as_text_only(
    tmp_path: Path, distribution_installed: None
) -> None:
    result = run_flux(["--json", "models"], cwd=tmp_path)
    document = json.loads(result.stdout)
    assert result.returncode == 2
    assert document["exitCode"] == 2
    assert document["error"]["code"] is None
    assert "text only" in document["error"]["message"]


def test_with_the_distribution_installed_an_endpoint_and_a_port_option_are_a_usage_error(
    tmp_path: Path, distribution_installed: None
) -> None:
    result = run_flux(
        ["models", "--endpoint", "http://127.0.0.1:9931", "--port", "9931"], cwd=tmp_path
    )
    assert result.returncode == 2
    assert result.stdout == ""
    assert "--endpoint" in result.stderr
    assert "--port" in result.stderr


@pytest.mark.parametrize("planted", ["module", "dist-info"])
def test_a_directory_of_that_name_on_the_current_directory_is_refused_and_never_imported(
    tmp_path: Path, planted: str
) -> None:
    marker = tmp_path / "marker"
    here = tmp_path / "here"
    here.mkdir()
    if planted == "module":
        package = here / MODULE
        package.mkdir()
        (package / "__init__.py").write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('imported')\n",
            encoding="utf-8",
        )
        (package / "cli.py").write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n", encoding="utf-8"
        )
    else:
        info = here / "flux_engine_agentic-9.9.9.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(
            "Metadata-Version: 2.1\nName: flux-engine-agentic\nVersion: 9.9.9\n", encoding="utf-8"
        )
        (info / "RECORD").write_text("", encoding="utf-8")
        package = here / MODULE
        package.mkdir()
        (package / "__init__.py").write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('imported')\n",
            encoding="utf-8",
        )
    environment = {
        name: value
        for name, value in os.environ.items()
        if name not in ("PYTHONSAFEPATH", "PYTHONPATH")
    }
    # `python -m` puts the current directory first on sys.path: the hazard under test.
    result = subprocess.run(
        [sys.executable, "-m", "flux_engine.cli", "models", "--port", "1"],
        cwd=here,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 1, result.stderr
    assert "FLX-4105" in result.stderr
    assert INSTALL_STEP in result.stderr
    assert not marker.exists()


def test_with_the_distribution_installed_models_runs_and_lists_what_it_finds(
    tmp_path: Path, distribution_installed: None
) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    result = run_flux(["models", "--port", str(port)], cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("Servers on this machine (what each reported; unchecked)")
    assert f"no server on 127.0.0.1:{port}" in result.stdout
    assert "llama-server --offline --host 127.0.0.1" in result.stdout


def test_with_the_distribution_installed_a_refused_endpoint_exits_two(
    tmp_path: Path, distribution_installed: None
) -> None:
    result = run_flux(["models", "--endpoint", "http://localhost:9931"], cwd=tmp_path)
    assert result.returncode == 2
    assert "FLX-4106" in result.stderr
    assert result.stdout == ""


def test_with_the_distribution_installed_a_refused_port_exits_two(
    tmp_path: Path, distribution_installed: None
) -> None:
    result = run_flux(["models", "--port", "0"], cwd=tmp_path)
    assert result.returncode == 2
    assert "FLX-4107" in result.stderr


def test_main_returns_the_status_of_the_distribution_in_process(
    capsys: pytest.CaptureFixture[str], distribution_installed: None
) -> None:
    assert main(["models", "--endpoint", "https://127.0.0.1:1"]) == 2
    assert "FLX-4106" in capsys.readouterr().err


def test_with_the_distribution_installed_models_check_refuses_a_missing_lock(
    tmp_path: Path, distribution_installed: None
) -> None:
    result = run_flux(["models", "check"], cwd=tmp_path)
    assert result.returncode == 1
    assert result.stdout == ""
    assert "FLX-4108" in result.stderr


def test_with_the_distribution_installed_models_check_answers_json_and_lock_does_not(
    tmp_path: Path, distribution_installed: None
) -> None:
    checked = run_flux(["--json", "models", "check", "--lock", "absent.json"], cwd=tmp_path)
    document = json.loads(checked.stdout)
    assert checked.returncode == 1
    assert document["ok"] is False
    assert document["error"]["code"] == "FLX-4108"
    refused = run_flux(
        [
            "--json", "models", "lock", "a.gguf", "--name", "m", "--source-uri",
            "https://example.org/m", "--no-revision", "--provider", "P", "--licence", "open",
            "--spdx", "MIT", "--disclosure", "none",
        ],
        cwd=tmp_path,
    )  # fmt: skip
    assert json.loads(refused.stdout)["error"]["message"].startswith("models prints text only")
