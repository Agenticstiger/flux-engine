# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``kill -9`` at each write of an outcomes folder: the source is as it was and no folder stands at the target.

A child process exports a recorded clone, or imports its folder, and kills itself with ``SIGKILL`` half-way through
its nth write, or with every file written and the folder not yet renamed. The parent checks that
the target does not exist, that what is left beside it is not a folder an import takes (but for the
last point, where it is whole and has no name of its own yet), that the source's bytes are
unchanged, and that the same call then succeeds.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

if not os.environ.get("FLUX_AGENTIC_INSTALLED"):
    pytest.importorskip("flux_engine_agentic")

from flux_engine.core.errors import FluxError  # noqa: E402
from flux_engine_agentic.outcomes_folder import export_outcomes, import_outcomes  # noqa: E402
from tests.agentic._folder import files_of, record  # noqa: E402
from tests.agentic._scenario import opened  # noqa: E402
from tests.clone._recorded import Recorded  # noqa: E402

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL"),
]

#: Six outcomes, the store's two layout files, the three line files and the manifest.
WRITES = 12

_CHILD = r"""
import json, os, signal, sys

args = json.loads(sys.argv[1])
from flux_engine_agentic import outcomes_folder as folder

put, seen = folder._put, [0]


def die():
    os.kill(os.getpid(), signal.SIGKILL)


def torn(path, data):
    seen[0] += 1
    if seen[0] == args["nth"]:
        put(path, data[: len(data) // 2])
        die()
    put(path, data)


folder._put = torn
if args["nth"] == 0:
    folder.os.rename = lambda *names: die()
if args["head"] is None:
    folder.export_outcomes(args["source"], args["out"])
else:
    folder.import_outcomes(args["source"], args["out"], assert_head=args["head"])
"""

recorded = pytest.fixture(scope="module", name="recorded")(opened)


@pytest.fixture(scope="module")
def held(recorded: Recorded, tmp_path_factory: pytest.TempPathFactory) -> Any:
    base = tmp_path_factory.mktemp("held")
    head = record(recorded, base / "clone")
    return SimpleNamespace(
        head=head,
        clone=base / "clone",
        folder=export_outcomes(base / "clone", base / "folder").path,
    )


@pytest.mark.parametrize("nth", range(WRITES + 1))
@pytest.mark.parametrize("what", ["export", "import"])
def test_a_kill_at_any_write_leaves_the_source_and_no_folder(
    held: Any, tmp_path: Path, what: str, nth: int
) -> None:
    source = held.clone if what == "export" else held.folder
    head = None if what == "export" else held.head
    out = tmp_path / "out"
    before = files_of(source)
    killed = subprocess.run(
        [sys.executable, "-c", _CHILD]
        + [json.dumps({"source": str(source), "out": str(out), "head": head, "nth": nth})],
        capture_output=True,
        timeout=600,
        env={**os.environ, "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"},
    )
    assert killed.returncode == -signal.SIGKILL, killed.stderr.decode(errors="replace")[-2000:]
    assert files_of(source) == before
    (left,) = tmp_path.iterdir()
    assert not out.exists() and left.name.startswith(".outcomes-")
    if nth:
        with pytest.raises(FluxError) as caught:
            import_outcomes(left, tmp_path / "taken", assert_head=held.head)
        assert caught.value.code.code == "FLX-4124"
        assert not (tmp_path / "taken").exists()
    if what == "export":
        export_outcomes(source, out)
    else:
        import_outcomes(source, out, assert_head=held.head)
    assert files_of(out) == files_of(held.folder)


def test_the_kill_points_are_every_write(held: Any) -> None:
    assert len(files_of(held.folder)) == WRITES
