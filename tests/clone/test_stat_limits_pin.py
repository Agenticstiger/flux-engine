# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The limits of the statistical window lines are measured for the code that scores a window (``flux_engine/clone/stat_limits.py``).

``stat_limits.py`` is written by ``python -m tests.accuracy.clone.set_limits --write`` and holds a digest of the
code the limits were measured with. This test fails when that code changed and the limits were not measured
again, so a later edit to the statistics cannot leave the false-alarm rate unmeasured with nothing to say so. It
reads files only and needs no simulation and no SciPy.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from flux_engine.clone import stat_limits
from tests.accuracy.clone import _pin

REGENERATE = (
    "the code the statistical limits were measured with has changed: regenerate them under the heavy lock "
    "with `python -m tests.accuracy.clone.set_limits --write` and commit the result"
)


def test_the_limits_were_measured_with_the_code_that_is_here() -> None:
    assert _pin.code_digest() == stat_limits.CODE_DIGEST, REGENERATE


def test_the_pin_is_exactly_what_the_generator_writes() -> None:
    starts = {name: limit.start for name, limit in stat_limits.LIMITS.items()}
    written = _pin.render(starts, stat_limits.TESTS, stat_limits.CODE_DIGEST)
    assert _pin.PIN.read_text("utf-8") == written, "stat_limits.py was edited by hand"


def test_every_file_the_digest_covers_exists() -> None:
    assert all((_pin.ROOT / name).is_file() for name in _pin.DEPENDS_ON)


@pytest.mark.parametrize("name", _pin.DEPENDS_ON)
def test_a_change_to_any_covered_file_changes_the_digest(name: str, tmp_path: Path) -> None:
    for covered in _pin.DEPENDS_ON:
        target = tmp_path / covered
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_pin.ROOT / covered, target)
    assert _pin.code_digest(tmp_path) == _pin.code_digest()
    with (tmp_path / name).open("ab") as stream:
        stream.write(b"# a change\n")
    assert _pin.code_digest(tmp_path) != _pin.code_digest()


def test_line_ends_do_not_change_the_digest(tmp_path: Path) -> None:
    for covered in _pin.DEPENDS_ON:
        target = tmp_path / covered
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((_pin.ROOT / covered).read_bytes().replace(b"\n", b"\r\n"))
    assert _pin.code_digest(tmp_path) == _pin.code_digest()
