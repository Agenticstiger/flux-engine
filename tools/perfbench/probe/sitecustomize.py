# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""perfbench's start-up hook: loads the probe into every Python process of a probe run.

perfbench puts this directory first on ``PYTHONPATH`` for a probe run, so the interpreter
imports this module at start-up in the run's own process and in every interpreter it starts,
the forkserver included: the start-up hook coverage.py uses to measure subprocesses. Nothing
happens unless ``PERFBENCH_PROBE_DIR`` is set. A ``sitecustomize`` further down the path, which
this one hides, is run afterwards.
"""

from __future__ import annotations

import os
import sys


def _run_the_hidden_one() -> None:
    import importlib.machinery
    import importlib.util

    here = os.path.dirname(os.path.abspath(__file__))
    rest = [p for p in sys.path if os.path.abspath(p or os.curdir) != here]
    spec = importlib.machinery.PathFinder.find_spec("sitecustomize", rest)
    if spec is not None and spec.loader is not None:
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)


if os.environ.get("PERFBENCH_PROBE_DIR"):
    import _perfbench_probe  # this directory is on the path, which is how this module was found

    _perfbench_probe.start()
_run_the_hidden_one()
