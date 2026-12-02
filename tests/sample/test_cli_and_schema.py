# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim sample``, the facade's ``sample``, the result schema and ``self_describe``."""

from __future__ import annotations

import asyncio
import io
import json
import os
import socket
from pathlib import Path
from typing import Any, Dict

import pytest

from flux_engine import engine
from flux_engine.cli import main
from flux_engine.result_format import result_schema
from tests.sample.conftest import AS_OF, FIXTURES, contract, fixture_text

pytestmark = pytest.mark.unit


def _validate(document: Dict[str, Any]) -> None:
    from jsonschema import Draft202012Validator

    Draft202012Validator(result_schema("sample")).validate(document)


def _run(argv: list, capsys: pytest.CaptureFixture[str]) -> tuple:
    status = main(argv)
    captured = capsys.readouterr()
    return status, captured.out, captured.err


def test_the_command_prints_one_json_row_per_line_under_a_header_per_port(
    capsys: pytest.CaptureFixture[str],
) -> None:
    status, out, _ = _run(
        ["sample", str(FIXTURES / "streams.fluid.yaml"), "--rows", "3", "--as-of", AS_OF], capsys
    )
    assert status == 0
    lines = out.strip().splitlines()
    assert lines[0].startswith('# output "readings": 3 rows, sha256:')
    assert lines[4].startswith('# input-stream "ingest-readings/stream": 3 rows, sha256:')
    assert [list(json.loads(line)) for line in lines[1:4]] == [
        ["bed_id", "moisture", "read_at"]
    ] * 3


@pytest.mark.parametrize("name", ["nested-0.7.7", "flat", "streams"])
def test_the_json_document_matches_its_schema_and_the_facade(
    name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = str(FIXTURES / f"{name}.fluid.yaml")
    status, out, _ = _run(
        ["sample", path, "--rows", "20", "--seed", "s", "--as-of", AS_OF, "--json"], capsys
    )
    assert status == 0
    printed = json.loads(out)
    _validate(printed)
    assert printed["stage"] == "sample" and printed["formatVersion"] == "1.1"
    result = asyncio.run(engine.sample(fixture_text(name), rows=20, seed="s", as_of=AS_OF))
    assert out == json.dumps(engine.envelope(result), indent=2, sort_keys=True) + "\n"


def test_a_refusal_is_an_envelope_with_its_code(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    path = tmp_path / "c.yaml"
    path.write_text(contract([{"name": "t", "type": "time"}]), encoding="utf-8")
    status, out, err = _run(["sample", str(path), "--json"], capsys)
    document = json.loads(out)
    assert status == 1 and document["error"]["code"] == "FLX-3412"
    _validate(document)
    assert "FLX-3412" in err


def test_the_facade_returns_a_refusal_as_a_failed_result() -> None:
    result = asyncio.run(engine.sample("not: [a contract", rows=1))
    assert not result.success and result.error_code == "FLX-3410" and result.stage == "sample"


def test_the_contract_is_read_from_standard_input(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    stdin = io.TextIOWrapper(io.BytesIO(fixture_text("flat").encode("utf-8")))
    monkeypatch.setattr("sys.stdin", stdin)
    status, out, _ = _run(["sample", "-", "--rows", "2", "--as-of", AS_OF, "--json"], capsys)
    assert status == 0 and json.loads(out)["artifacts"]["ports"][0]["id"] == "loans"


def test_a_file_past_the_text_bound_is_refused_unread(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    path = tmp_path / "big.yaml"
    path.write_bytes(b"#" * (1024 * 1024 + 1))
    status, out, _ = _run(["sample", str(path), "--json"], capsys)
    assert status == 1 and json.loads(out)["error"]["code"] == "FLX-3414"


def test_a_link_is_not_followed(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    link = tmp_path / "link.yaml"
    link.symlink_to(FIXTURES / "flat.fluid.yaml")
    status, out, _ = _run(["sample", str(link), "--json"], capsys)
    assert status == 1 and json.loads(out)["error"]["code"] == "FLX-2117"


def test_self_describe_publishes_the_mode_and_its_bounds() -> None:
    from flux_engine.describe import self_describe
    from flux_engine.result_format import schema_ids

    described = self_describe()
    assert described["capabilities"]["sample"] is True
    mode = described["sample"]
    assert mode["version"] == "1" and "0.7.7" in mode["fluidVersions"]
    assert mode["bounds"]["maxRows"] == 10_000 and mode["bounds"]["maxTextBytes"] == 1024 * 1024
    assert mode["bounds"]["nullFraction"] == "0.1"
    assert schema_ids()["sample"].endswith("/FluxSampleResult.json")


def test_the_rows_help_names_the_published_bound() -> None:
    from flux_engine.cli import build_parser
    from flux_engine.sample.bounds import BOUNDS

    sub = next(
        a for a in build_parser()._actions if hasattr(a, "choices") and isinstance(a.choices, dict)
    )
    rows = next(a for a in sub.choices["sample"]._actions if a.dest == "rows")
    assert f"1 to {BOUNDS.max_rows} " in (rows.help or "")


def test_the_text_bound_is_within_the_bundle_file_cap() -> None:
    from flux_engine.sample.bounds import BOUNDS
    from flux_engine.seam.resolve import MAX_FILE_BYTES

    assert BOUNDS.max_text_bytes <= MAX_FILE_BYTES


def test_the_fluid_versions_are_the_ones_the_flux_schema_accepts() -> None:
    import importlib.util
    import sys

    from flux_engine.sample.bounds import FLUID_VERSIONS
    from flux_engine.spec import flux_schema_path

    spec = importlib.util.spec_from_file_location(
        "gen_docs", Path(__file__).resolve().parents[2] / "scripts" / "gen_docs.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("gen_docs", module)
    spec.loader.exec_module(module)
    accepted = module._accepted_fluid_versions(
        json.loads(flux_schema_path().read_text(encoding="utf-8"))
    )
    assert tuple(accepted) == FLUID_VERSIONS


def test_the_output_carries_nothing_from_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    from flux_engine.sample import sample_contract

    monkeypatch.setenv("FLUX_SAMPLE_CANARY", "canary-value-7f3e")
    text = json.dumps(sample_contract(fixture_text("streams"), rows=50, as_of=AS_OF))
    for leaked in ("canary-value-7f3e", os.getcwd(), str(Path.home()), socket.gethostname()):
        assert leaked not in text


def test_importing_the_cli_does_not_import_the_sample_engine() -> None:
    import subprocess
    import sys

    probe = "import sys, flux_engine.cli; print([m for m in ('flux_engine.sample.run', 'numpy') if m in sys.modules])"
    out = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    ).stdout
    assert out.strip() == "[]"
