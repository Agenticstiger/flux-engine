# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Puts the evals folder on the import path, so the tests read ``flux_agentic_evals`` as the tasks do."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from probes_stand_in import served  # noqa: E402, F401  (a fixture of the probe tests)
