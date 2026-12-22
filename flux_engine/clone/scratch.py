# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The scratch directory a clone regenerates its recorded run in.

Every clone command that reads the bundle regenerates the recorded run in a fresh ``flux-clone-*``
directory under the temporary directory and removes it when it is done. The directory, the lock its
owner holds on it and the sweep of the ones a killed process left are
:mod:`flux_engine.stages._scratch`'s, which a run's pool of workers uses as well.
"""

from __future__ import annotations

from flux_engine.stages._scratch import MARKER, PREFIX, UNMARKED_AGE_S, scratch_directory, sweep

__all__ = ["MARKER", "PREFIX", "UNMARKED_AGE_S", "scratch_directory", "sweep"]
