# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` counts a periodic table's pairs again once a trial declines a rates entry.

The pairs of a periodic emit (its (version, period) pairs per entity) are counted by a plan of the
draft, and they set the weights of the emit's kinds. A trial run can then decline a ``rates`` entry
of a dated column (its calendar's month distance lies above the tolerance), and the bundle is written
again without the entry. Pinned here, on a gym whose dues table is projected from its passes:

* the bundle written after the entry is declined holds the kinds a count on the draft without the
  entry gives, so it equals the bundle written from a profile that never held the entry's statistic.

The decline and the change in the pairs it brings are stood in for, as the trial run is stood in for
in ``tests/cli/test_init_verifies.py``: the first trial declines an entry, and the count made on the
draft that follows holds twice the pairs of the count made before it.
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Dict, Tuple

import pytest

from flux_engine.author import bundle as authoring

from .test_history_date_pairs import _block, _init
from .test_init_period_kinds import LINE, _gym, _with_columns

pytestmark = pytest.mark.integration

#: The entry the stood-in trial declines: a dated column of the dues table.
DECLINED: Tuple[str, str] = ("pass_fee", "valid_to")


def _stand_in(monkeypatch: pytest.MonkeyPatch, before: int, after: int) -> None:
    """Decline :data:`DECLINED` on the first trial; scale the pairs counted before it by *before*, after it by *after*."""
    declined = {"done": False}
    real_count: Callable[..., None] = authoring._count_pairs

    def count(*args: Any) -> None:
        factor = after if declined["done"] else before
        try:
            real_count(*args)
        except authoring._PeriodsCounted as counted:
            pairs: Dict[str, Any] = {
                emit: value * factor if isinstance(value, Fraction) else value
                for emit, value in counted.pairs.items()
            }
            raise authoring._PeriodsCounted(pairs) from counted

    def refuse(*args: Any) -> None:
        if not declined["done"]:
            declined["done"] = True
            raise authoring._ExposuresDeclined(
                {}, {DECLINED: "a trial run puts this column's calendar outside its tolerance"}
            )

    monkeypatch.setattr(authoring, "_count_pairs", count)
    monkeypatch.setattr(authoring, "_refuse_unless_reproduced", refuse)


def _periods(tmp_path: Path, before: int, after: int) -> Any:
    """The periods entry init writes when the pairs counted before the decline are *before* times the real ones, after it *after* times."""
    tmp_path.mkdir()
    with pytest.MonkeyPatch.context() as patch:
        _stand_in(patch, before, after)
        result = _init(tmp_path, _gym(), _with_columns(LINE))
    assert result.exit_code == 0, result.stderr
    return _block(tmp_path)["periods"]


def test_the_kinds_follow_the_pairs_counted_after_the_entry_is_declined(tmp_path: Path) -> None:
    clean = _periods(tmp_path / "clean", 2, 2)
    declined = _periods(tmp_path / "declined", 1, 2)
    assert declined == clean
    # The count is not a no-op: the pairs before the decline would have written other weights.
    assert _periods(tmp_path / "stale", 1, 1) != clean
