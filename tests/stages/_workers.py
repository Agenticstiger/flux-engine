# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Ask the workers of a run's pool a question, each before the pool shuts them down."""

from __future__ import annotations

from typing import Any, Callable, List

import pytest

from flux_engine.stages import _parallel as parallel


def ask_the_workers(monkeypatch: pytest.MonkeyPatch, question: Callable[[], Any]) -> List[Any]:
    """The answers to *question* from the workers of every pool a run binds, filled as it closes.

    A pool started early and closed for a size the plans did not call for was never handed them:
    its workers still wait for plans, so they have nothing to say and are not asked.
    """
    answers: List[Any] = []
    real = parallel.FramedPool.close

    def asking(self: Any, *, failed: bool = False) -> None:
        if self._bound:
            answers.extend(
                future.result() for future in [self._pool.submit(question) for _ in range(16)]
            )
        real(self, failed=failed)

    monkeypatch.setattr(parallel.FramedPool, "close", asking)
    return answers
