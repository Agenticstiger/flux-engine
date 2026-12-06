# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim verify --statement-key`` goes with ``--statement`` and is refused without it."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from flux_engine.cli import main


def test_a_statement_key_without_a_statement_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    key = tmp_path / "library.pub"
    key.write_text("not read\n", encoding="utf-8")
    with pytest.raises(SystemExit) as caught:
        main(["verify", str(tmp_path), "--run-id", "any", "--statement-key", str(key)])
    assert caught.value.code == 2
    assert "--statement-key needs --statement" in capsys.readouterr().err


def test_the_python_api_refuses_a_statement_key_without_a_statement(tmp_path: Path) -> None:
    from flux_engine import engine
    from flux_engine.stages.verify import verify

    key = tmp_path / "library.pub"
    key.write_text("not read\n", encoding="utf-8")
    result = verify(
        tmp_path, run_id="0123456789abcdef", state_dir=tmp_path / "state", statement_key=key
    )
    assert result.exit_code == 1
    assert result.error_code == "FLX-4011"
    assert "--statement-key needs --statement" in result.stderr
    via_engine = asyncio.run(
        engine.verify(
            tmp_path, run_id="0123456789abcdef", state_dir=tmp_path / "state", statement_key=key
        )
    )
    assert via_engine.error_code == "FLX-4011"
    assert not (tmp_path / "state").exists()
