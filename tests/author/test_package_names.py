# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``flux_engine.author`` lists the names it loads on first use, without loading them."""

from __future__ import annotations

import json
import subprocess
import sys

_PROBE = """
import json, sys
import flux_engine.author as author
listed = dir(author)
print("probe:" + json.dumps({
    "missing": [name for name in author.__all__ if name not in listed],
    "sorted": listed == sorted(listed),
    "bundle_loaded": "flux_engine.author.bundle" in sys.modules,
}))
"""


def test_dir_lists_every_lazy_name_before_any_is_loaded() -> None:
    # A clean process: in this one another test may already have loaded the names.
    result = subprocess.run(
        [sys.executable, "-c", _PROBE], capture_output=True, text=True, check=True
    )
    probe = json.loads(result.stdout.rpartition("probe:")[2])
    assert probe["missing"] == [], result.stdout + result.stderr
    assert probe["sorted"]
    assert not probe["bundle_loaded"], "dir() must not load flux_engine.author.bundle"
