# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` on a profile gives the bundle of the profile less what its ledger lists as unused.

A gym's dues table is projected from its passes by month, and its kinds are weighted by the (version,
period) pairs a plan of the bundle counts. The dues also hold a settled date a calendar shapes, one
month's worth of rows the run cannot reach, so a trial run declines the column's ``rates`` entry and the
bundle is written again without it. Pinned here, with no stand-in for the trial:

* the trial declines the entry, and the ledger lists the calendar as unused;
* init on the profile without the statistics the ledger lists gives the same bundle as init on the
  whole profile, kinds included.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest

from ._written import generated
from .test_history_date_pairs import _block, _init
from .test_init_period_kinds import LINE, _gym, _with_columns
from .test_init_periods_end_marker import _metrics, _ms

pytestmark = pytest.mark.integration

#: Two dates of a dues row besides its month: the day it was signed and the day it was settled.
DATES = (
    "        - { name: signed_on, type: DATE, required: false }\n"
    "        - { name: settled_on, type: DATE, required: false }\n"
)


def _contract() -> str:
    return _with_columns(LINE).replace(LINE, LINE + DATES)


def _dated_gym() -> Dict[str, Any]:
    """The gym's profile, its dues rows signed and settled, settled in months the run cannot reach."""
    from tests.cli.test_init_dates import HOLDS, _calendar, _months, _pair, _stat

    profile = _gym()
    table = profile["tables"]["pass_fee"]
    for column in ("signed_on", "settled_on"):
        table["columns"][column] = {
            "domain": "timestamp",
            "metrics": _metrics(_ms(2025, 1, 1), _ms(2025, 9, 1), 10400),
        }
    table["datePairs"] = [_pair("signed_on", "settled_on", HOLDS)]
    month = _stat("month", _months(m3=300, m10=100, m1=40, m7=0))
    table["calendar"] = [_calendar("settled_on", month=month)]
    return profile


def test_a_profile_cut_by_the_unused_list_gives_the_bundle_of_the_whole_profile(
    tmp_path: Path,
) -> None:
    from tests.cli.test_init_ledger_entries import _drop

    profile = _dated_gym()
    whole = tmp_path / "whole"
    whole.mkdir()
    assert _init(whole, profile, _contract()).exit_code == 0
    block = _block(whole)
    assert "rates" not in block
    listed = [item["statistic"]["pointer"] for item in block["unused"]]
    assert "/tables/pass_fee/calendar/0" in listed
    cut = tmp_path / "cut"
    cut.mkdir()
    assert _init(cut, _drop(profile, listed), _contract()).exit_code == 0
    assert generated(_block(cut)) == generated(block)
