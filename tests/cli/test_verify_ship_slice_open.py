# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``verify``, ``ship`` and ``run`` open a committed slice as ``boundary commit`` opens it.

The slice is opened as a regular file only: a link, a pipe, a device and a directory are
refused (``FLX-5035``), a pipe without hanging, and no more than ``--max-slice-bytes`` is read.
A line that names a key twice is refused rather than read as its last value. Each refusal
names the slice and never a value of it, and ``ship`` writes nothing when it refuses.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.cli import main
from flux_engine.stages.apply import apply
from flux_engine.stages.layout import RunLayout

from .conftest import FIXTURE_BUNDLE

pytestmark = pytest.mark.integration

EXPOSE_ID = "payment_recovery_moment"
SECRET = "zz-secret-value-37"


@pytest.fixture(scope="module")
def applied(tmp_path_factory: pytest.TempPathFactory) -> Dict[str, Any]:
    """An applied run, and a slice of its own emitted rows (every property then holds)."""
    root = tmp_path_factory.mktemp("slice-open")
    state_dir = root / ".flux"
    result = apply(FIXTURE_BUNDLE, state_dir=state_dir)
    assert result.success, result.stderr
    run_id = str(result.artifacts["run_id"])
    layout = RunLayout.for_state_dir(state_dir, run_id)
    columns = json.loads(layout.seam_attestation_path(EXPOSE_ID).read_text())["columns"]
    rows = [
        dict(zip(columns, json.loads(line), strict=True))
        for line in layout.emit_path(EXPOSE_ID).read_text(encoding="utf-8").splitlines()
        if line
    ]
    assert rows
    text = "\n".join(json.dumps(row) for row in rows) + "\n"
    return {"state_dir": state_dir, "run_id": run_id, "text": text, "rows": rows}


def _slice(tmp_path: Path, text: str, name: str = "slice.ndjson") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _main(capsys: pytest.CaptureFixture[str], argv: List[str]) -> Tuple[int, str, str]:
    capsys.readouterr()
    code = main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _verify(
    capsys: pytest.CaptureFixture[str], applied: Dict[str, Any], path: Path, *extra: str
) -> Tuple[int, str, str]:
    return _main(
        capsys,
        [
            "verify",
            str(FIXTURE_BUNDLE),
            "--run-id",
            applied["run_id"],
            "--state-dir",
            str(applied["state_dir"]),
            "--committed-slice",
            f"{EXPOSE_ID}=file://{path}",
            *extra,
        ],
    )


def _ship(
    capsys: pytest.CaptureFixture[str],
    applied: Dict[str, Any],
    path: Path,
    out: Path,
    *extra: str,
) -> Tuple[int, str, str]:
    return _main(
        capsys,
        [
            "ship",
            str(FIXTURE_BUNDLE),
            "--run-id",
            applied["run_id"],
            "--state-dir",
            str(applied["state_dir"]),
            "-o",
            str(out),
            "--committed-slice",
            f"{EXPOSE_ID}=file://{path}",
            *extra,
        ],
    )


def _link(tmp_path: Path, applied: Dict[str, Any]) -> Path:
    real = _slice(tmp_path, applied["text"], "real.ndjson")
    link = tmp_path / "link.ndjson"
    link.symlink_to(real)
    return link


def _repeated_key(tmp_path: Path, applied: Dict[str, Any]) -> Path:
    first = dict(applied["rows"][0])
    line = json.dumps(first)[:-1] + f', "market": "{SECRET}"' + "}"
    lines = applied["text"].splitlines()
    return _slice(tmp_path, "\n".join([*lines[:1], line, *lines[1:]]) + "\n")


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symbolic links")
def test_verify_refuses_a_slice_that_is_a_link(
    applied: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = _verify(capsys, applied, _link(tmp_path, applied))
    assert code == 1
    assert "FLX-5035" in err and "link.ndjson" in err


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symbolic links")
def test_ship_refuses_a_slice_that_is_a_link_and_writes_nothing(
    applied: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    code, _, err = _ship(capsys, applied, _link(tmp_path, applied), out)
    assert code == 1
    assert "FLX-5035" in err and "link.ndjson" in err
    assert not out.exists()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
@pytest.mark.timeout(60)
def test_verify_and_ship_refuse_a_pipe_and_do_not_hang(
    applied: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pipe = tmp_path / "pipe.ndjson"
    os.mkfifo(pipe)
    code, _, err = _verify(capsys, applied, pipe)
    assert code == 1 and "FLX-5035" in err and "not a regular file" in err
    code, _, err = _ship(capsys, applied, pipe, tmp_path / "out")
    assert code == 1 and "FLX-5035" in err and "not a regular file" in err


def test_verify_and_ship_refuse_a_directory(
    applied: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "folder.ndjson"
    folder.mkdir()
    code, _, err = _verify(capsys, applied, folder)
    assert code == 1 and "FLX-5035" in err and "folder.ndjson" in err
    assert "not a regular file" in err
    code, _, err = _ship(capsys, applied, folder, tmp_path / "out")
    assert code == 1 and "FLX-5035" in err and "folder.ndjson" in err
    assert "not a regular file" in err


def test_verify_and_ship_refuse_a_line_that_repeats_a_key_without_naming_the_value(
    applied: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _repeated_key(tmp_path, applied)
    code, out, err = _verify(capsys, applied, path)
    assert code == 1 and "FLX-5035" in err and "line 2 repeats a key" in err
    assert SECRET not in out + err
    code, out, err = _ship(capsys, applied, path, tmp_path / "out")
    assert code == 1 and "FLX-5035" in err and "line 2 repeats a key" in err
    assert SECRET not in out + err
    assert not (tmp_path / "out").exists()


def test_verify_and_ship_read_up_to_the_bound_and_refuse_one_byte_more(
    applied: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _slice(tmp_path, applied["text"])
    size = path.stat().st_size
    code, _, err = _verify(capsys, applied, path, "--max-slice-bytes", str(size - 1))
    assert code == 1 and "FLX-5035" in err and f"larger than {size - 1} bytes" in err
    code, _, err = _verify(capsys, applied, path, "--max-slice-bytes", str(size))
    assert code == 0, err
    out = tmp_path / "out"
    code, _, err = _ship(capsys, applied, path, out, "--max-slice-bytes", str(size - 1))
    assert code == 1 and "FLX-5035" in err and f"larger than {size - 1} bytes" in err
    assert not out.exists()
    code, _, err = _ship(capsys, applied, path, out, "--max-slice-bytes", str(size))
    assert code == 0, err


@pytest.mark.parametrize("command", ["verify", "ship", "run", "boundary commit"])
@pytest.mark.parametrize("bound", ["0", "-1", "1.5", "ten", "1_000", "+5", " 5"])
def test_a_bound_that_is_not_a_whole_number_of_at_least_one_is_a_usage_error(
    command: str, bound: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = {
        "verify": ["verify", str(FIXTURE_BUNDLE), "--run-id", "r"],
        "ship": ["ship", str(FIXTURE_BUNDLE), "--run-id", "r", "-o", str(tmp_path / "out")],
        "run": ["run", str(FIXTURE_BUNDLE)],
        "boundary commit": [
            "boundary",
            "commit",
            str(FIXTURE_BUNDLE),
            "--committed-slice",
            f"{EXPOSE_ID}=file://{tmp_path}/slice.ndjson",
            "-o",
            str(tmp_path / "state.json"),
        ],
    }[command]
    with pytest.raises(SystemExit) as caught:
        main([*argv, "--max-slice-bytes", bound])
    assert caught.value.code == 2
    assert "--max-slice-bytes" in capsys.readouterr().err


def test_run_on_the_command_line_hands_the_bound_to_the_run_stage(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    import flux_engine.stages.run  # noqa: F401 - so sys.modules holds the module, not the function
    from flux_engine.api.stages import StageResult

    stage = sys.modules["flux_engine.stages.run"]

    seen: Dict[str, Any] = {}

    def spy(*_args: Any, **kwargs: Any) -> StageResult:
        seen.update(kwargs)
        return StageResult(stage="run", exit_code=0)

    monkeypatch.setattr(stage, "run", spy)
    main(["run", str(FIXTURE_BUNDLE), "--verify", "--max-slice-bytes", "4096"])
    assert seen["max_slice_bytes"] == 4096
    seen.clear()
    main(["run", str(FIXTURE_BUNDLE), "--verify"])
    assert seen["max_slice_bytes"] is None


@pytest.mark.parametrize(
    ("command", "module", "name"),
    [
        ("verify", "flux_engine.stages.verify", "verify"),
        ("ship", "flux_engine.stages.ship", "ship"),
    ],
)
def test_verify_and_ship_hand_the_bound_to_the_stage(
    command: str,
    module: str,
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib

    from flux_engine.api.stages import StageResult

    seen: Dict[str, Any] = {}

    def spy(*_args: Any, **kwargs: Any) -> StageResult:
        seen.update(kwargs)
        return StageResult(stage=command, exit_code=0)

    monkeypatch.setattr(importlib.import_module(module), name, spy)
    argv = {
        "verify": ["verify", str(FIXTURE_BUNDLE), "--run-id", "r"],
        "ship": ["ship", str(FIXTURE_BUNDLE), "--run-id", "r", "-o", str(tmp_path / "out")],
    }[command]
    main([*argv, "--max-slice-bytes", "4096"])
    assert seen["max_slice_bytes"] == 4096
    seen.clear()
    main(argv)
    assert seen["max_slice_bytes"] is None


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads any file")
def test_ship_refuses_a_slice_it_cannot_read_as_flx_5035_and_writes_nothing(
    applied: Dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _slice(tmp_path, applied["text"], "closed.ndjson")
    path.chmod(0)
    out = tmp_path / "out"
    try:
        code, _, err = _ship(capsys, applied, path, out)
    finally:
        path.chmod(0o600)
    assert code == 1 and "FLX-5035" in err and "closed.ndjson" in err
    assert not out.exists()


@pytest.mark.parametrize("command", ["verify", "ship", "run"])
@pytest.mark.parametrize("option", ["--committed-slice", "--boundary-state"])
def test_a_table_given_twice_is_a_usage_error_and_nothing_is_dropped(
    command: str, option: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only one value could be used, so the other would be neither read nor compared."""
    argv = {
        "verify": ["verify", str(FIXTURE_BUNDLE), "--run-id", "r"],
        "ship": ["ship", str(FIXTURE_BUNDLE), "--run-id", "r", "-o", str(tmp_path / "out")],
        "run": ["run", str(FIXTURE_BUNDLE), "--state-dir", str(tmp_path / "state")],
    }[command]
    scheme = "file://" if option == "--committed-slice" else ""
    given = [f"{EXPOSE_ID}={scheme}{tmp_path}/{name}" for name in ("one", "two")]
    with pytest.raises(SystemExit) as caught:
        main([*argv, option, given[0], option, given[1]])
    assert caught.value.code == 2
    err = capsys.readouterr().err
    assert f"{option} is given once for each table" in err and EXPOSE_ID in err
    assert not (tmp_path / "state").exists() and not (tmp_path / "out").exists()
