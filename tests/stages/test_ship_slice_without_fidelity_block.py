# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``ship`` compares every committed slice with what it packs, also for a table with no fidelity block.

No gate reads the slice of such a table, so the comparison is the only thing that opens it. A slice
that cannot be read cannot be compared, and ship then stops (``FLX-5035``) before it writes anything,
whether or not a copy of the records is in the bundle.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Callable, Dict, NamedTuple, Optional

import pytest

import flux_engine
from flux_engine.stages.apply import apply
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.run import run
from flux_engine.stages.ship import ship

from .conftest import read_json

pytestmark = pytest.mark.integration

EXPOSE_ID = "payment_recovery_moment"
RECORDS = "".join('{"subscriber": "garden-%d"}\n' % number for number in range(50))
STARTER = Path(flux_engine.__file__).parent / "starter" / "bundle"

needs_links = pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symbolic links")


class Applied(NamedTuple):
    bundle: Path
    layout: RunLayout
    slice: Path
    out: Path


@pytest.fixture()
def applied(tmp_path: Path) -> Applied:
    """An applied run whose one emit declares no fidelity block, and the owner's slice beside it."""
    bundle = tmp_path / "bundle"
    shutil.copytree(STARTER, bundle)
    result = apply(bundle, state_dir=tmp_path / ".flux")
    assert result.success, result.stderr
    layout = RunLayout.for_state_dir(tmp_path / ".flux", str(result.artifacts["run_id"]))
    assert not read_json(layout.receipt_path)["emits"][EXPOSE_ID].get("declaresFidelity")
    (tmp_path / "owner").mkdir()
    records = tmp_path / "owner" / "records.ndjson"
    records.write_text(RECORDS, encoding="utf-8")
    return Applied(bundle, layout, records, tmp_path / "out")


def _copy_into(directory: Path) -> Path:
    (directory / "notes").mkdir()
    copy = directory / "notes" / "rows.ndjson"
    copy.write_text(RECORDS, encoding="utf-8")
    return copy


def _ship(applied: Applied, uri: str, bound: Optional[int] = None) -> Any:
    return ship(
        applied.bundle,
        run_id=applied.layout.run_id,
        out_dir=applied.out,
        state_dir=applied.layout.state_dir,
        committed_slice={EXPOSE_ID: uri},
        max_slice_bytes=bound,
    )


def _refused(applied: Applied, result: Any, code: str) -> str:
    """The message of a ship that refused with *code* and wrote nothing."""
    assert result.exit_code == 1 and result.error_code == code, result.stderr
    assert not applied.out.exists() or not any(applied.out.iterdir())
    assert not (applied.layout.state_dir / "boundary").exists()
    assert "garden-" not in result.stderr
    return str(result.stderr)


def _link(applied: Applied) -> str:
    link = applied.slice.with_name("latest.ndjson")
    link.symlink_to(applied.slice)
    return f"file://{link}"


@pytest.mark.parametrize("place", ["bundle", "run"])
def test_a_copy_of_the_slice_is_refused(applied: Applied, place: str) -> None:
    _copy_into(applied.bundle if place == "bundle" else applied.layout.run_dir)
    message = _refused(applied, _ship(applied, f"file://{applied.slice}"), "FLX-8003")
    assert "has the bytes of the committed slice" in message


@needs_links
@pytest.mark.parametrize("copied", [True, False])
def test_a_slice_that_is_a_link_stops_the_ship(applied: Applied, copied: bool) -> None:
    if copied:
        _copy_into(applied.bundle)
    message = _refused(applied, _ship(applied, _link(applied)), "FLX-5035")
    assert EXPOSE_ID in message and "latest.ndjson" in message
    assert "is a link; name the file itself" in message


@pytest.mark.parametrize("copied", [True, False])
def test_a_slice_past_the_byte_bound_stops_the_ship(applied: Applied, copied: bool) -> None:
    if copied:
        _copy_into(applied.bundle)
    size = applied.slice.stat().st_size
    message = _refused(applied, _ship(applied, f"file://{applied.slice}", size - 1), "FLX-5035")
    assert f"larger than {size - 1} bytes" in message and "--max-slice-bytes" in message


def test_at_the_byte_bound_the_slice_is_compared(applied: Applied) -> None:
    copy = _copy_into(applied.bundle)
    uri, size = f"file://{applied.slice}", applied.slice.stat().st_size
    _refused(applied, _ship(applied, uri, size), "FLX-8003")
    shutil.rmtree(copy.parent)
    shipped = _ship(applied, uri, size)
    assert shipped.exit_code == 0, shipped.stderr


def _missing(records: Path) -> str:
    return f"file://{records.with_name('missing.ndjson')}"


def _directory(records: Path) -> str:
    return f"file://{records.parent}"


def _pipe(records: Path) -> str:
    if not hasattr(os, "mkfifo"):
        pytest.skip("needs named pipes")
    pipe = records.with_name("pipe.ndjson")
    os.mkfifo(pipe)
    return f"file://{pipe}"


def _closed(records: Path) -> str:
    if not hasattr(os, "geteuid") or os.geteuid() == 0:
        pytest.skip("root reads any file")
    records.chmod(0)
    return f"file://{records}"


def _bare_path(records: Path) -> str:
    return str(records)


def _other_scheme(records: Path) -> str:
    return f"https://{records}"


def _other_host(records: Path) -> str:
    return f"file://elsewhere{records}"


def _query(records: Path) -> str:
    return f"file://{records}?part=1"


def _broken_host(records: Path) -> str:
    return f"file://[{records}"


CANNOT_BE_READ: Dict[str, Callable[[Path], str]] = {
    "missing": _missing,
    "directory": _directory,
    "pipe": _pipe,
    "closed": _closed,
    "bare-path": _bare_path,
    "other-scheme": _other_scheme,
    "other-host": _other_host,
    "query": _query,
    "broken-host": _broken_host,
}


@pytest.mark.timeout(60)
@pytest.mark.parametrize("case", sorted(CANNOT_BE_READ))
def test_a_slice_that_cannot_be_read_stops_the_ship(applied: Applied, case: str) -> None:
    _copy_into(applied.bundle)
    uri = CANNOT_BE_READ[case](applied.slice)
    assert EXPOSE_ID in _refused(applied, _ship(applied, uri), "FLX-5035")


def test_a_slice_is_compared_by_its_bytes_whatever_they_are(applied: Applied) -> None:
    """No gate parses this slice, so bytes that are not UTF-8 JSON lines are compared all the same."""
    applied.slice.write_bytes(b"\xff\xfe\x00 records")
    shipped = _ship(applied, f"file://{applied.slice}")
    assert shipped.exit_code == 0, shipped.stderr
    shutil.rmtree(applied.out)
    (applied.bundle / "notes").mkdir()
    shutil.copyfile(applied.slice, applied.bundle / "notes" / "rows.bin")
    _refused(applied, _ship(applied, f"file://{applied.slice}"), "FLX-8003")


def test_an_empty_slice_holds_no_record_to_compare(applied: Applied) -> None:
    applied.slice.write_bytes(b"")
    (applied.bundle / "notes").mkdir()
    (applied.bundle / "notes" / "empty.txt").write_bytes(b"")
    shipped = _ship(applied, f"file://{applied.slice}")
    assert shipped.exit_code == 0, shipped.stderr


@needs_links
def test_a_run_that_ships_refuses_a_slice_that_is_a_link(applied: Applied) -> None:
    _copy_into(applied.bundle)
    result = run(
        applied.bundle,
        state_dir=applied.layout.state_dir.with_name(".flux-run"),
        ship=True,
        out_dir=applied.out,
        committed_slice={EXPOSE_ID: _link(applied)},
    )
    _refused(applied, result, "FLX-5035")
    assert not applied.layout.state_dir.with_name(".flux-run").joinpath("boundary").exists()
