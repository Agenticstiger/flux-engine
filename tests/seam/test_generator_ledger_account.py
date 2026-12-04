# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A generator's account may state its loss as an event the engine recomputes (ADR 0041 section 9).

Beside the loss it states, a ``P4`` account may carry ``event`` (in the ledger's vocabulary), the
unit it is stated at, the ``records`` it was made from and the ``ledger`` it was charged to. An
account that carries no event is checked for form only: it enters no total, so its run meets no
floor of ``P3`` or ``P4``.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.governance import ledger as L
from flux_engine.governance.ledger_wiring import generator_account
from flux_engine.seam.generators import bound_into_h, read_generators_block

pytestmark = pytest.mark.unit

DIGEST = "sha256:" + "ab" * 32
PROFILE = "sha256:" + "cd" * 32


def _entry(**privacy: Any) -> Dict[str, Any]:
    account: Dict[str, Any] = {
        "unit": "one member with all of their visits",
        "accounting": "a Renyi accountant over the training steps",
        "epsilon": "3",
        "delta": "0.00001",
    }
    account.update(privacy)
    return {
        "plugin": "learned",
        "distribution": "my-package",
        "version": "1.2.0",
        "grade": "P4",
        "privacy": account,
        "model": {"digest": DIGEST},
        "reproducibility": "environment",
    }


def _read(entry: Dict[str, Any]) -> Any:
    from flux_engine.seam.resolve import FLX_3105

    (declared,) = read_generators_block(
        {"members": entry}, emits=frozenset({"members"}), where="generators", code=FLX_3105
    )
    return declared


EVENT = {"class_name": "ZCDpEvent", "rho": "0.5"}
UNIT = {"expose": "members"}


def test_an_account_with_an_event_enters_the_ledger_as_the_model() -> None:
    declared = _read(
        _entry(event=EVENT, privacyUnit=UNIT, records="garden-members", ledger=[PROFILE])
    )
    account = generator_account(declared)
    assert account is not None
    assert account.entry.release == DIGEST
    assert account.entry.event == L.ZCDpEvent(Decimal("0.5"))
    assert account.entry.unit == L.Unit("members", ())
    assert account.entry.covers == "full"
    assert account.entry.stated == L.Stated(Decimal("3"), Decimal("0.00001"))
    assert account.records == "garden-members"
    assert account.charged == (PROFILE,)


def test_an_account_with_no_event_enters_no_total() -> None:
    assert generator_account(_read(_entry())) is None


def test_the_new_members_are_bound_into_h_only_when_declared() -> None:
    plain = bound_into_h((_read(_entry()),), "members")
    with_event = bound_into_h((_read(_entry(event=EVENT, privacyUnit=UNIT)),), "members")
    assert "event" not in plain["privacy"]
    assert with_event["privacy"]["event"] == EVENT
    assert with_event["privacy"]["privacyUnit"] == UNIT


@pytest.mark.parametrize(
    "privacy",
    [
        {"event": EVENT},  # an event names its unit
        {"privacyUnit": UNIT},  # a unit without an event
        {"records": "garden-members"},  # records without an event
        {"event": {"class_name": "MysteryDpEvent"}, "privacyUnit": UNIT},
        {"event": EVENT, "privacyUnit": UNIT, "records": "ünicode"},
        {"event": EVENT, "privacyUnit": UNIT, "records": "-starts-with-a-dash"},
        {"event": EVENT, "privacyUnit": UNIT, "ledger": ["not-a-digest"]},
        {"event": EVENT, "privacyUnit": UNIT, "ledger": [PROFILE, PROFILE]},
        {"event": EVENT, "privacyUnit": {"expose": "members", "extra": 1}},
        {"event": EVENT, "privacyUnit": UNIT, "groupSize": 0},
        # a table is the child of one followed relationship only, as the profile reader holds it
        {
            "event": EVENT,
            "privacyUnit": {"expose": "members", "follows": ["members/visits", "staff/visits"]},
        },
        # a parent the unit does not reach, and a cycle, reach nothing from the unit
        {"event": EVENT, "privacyUnit": {"expose": "members", "follows": ["staff/visits"]}},
        {"event": EVENT, "privacyUnit": {"expose": "members", "follows": ["a/b", "b/a"]}},
        # the unit's own expose is never a followed child
        {"event": EVENT, "privacyUnit": {"expose": "members", "follows": ["visits/members"]}},
    ],
)
def test_a_malformed_ledger_member_is_refused(privacy: Dict[str, Any]) -> None:
    with pytest.raises(FluxError) as caught:
        _read(_entry(**privacy))
    assert caught.value.code.code == "FLX-3105"


def test_the_ledger_members_keep_the_order_the_bundle_writes() -> None:
    later = "sha256:" + "01" * 32
    follows = ["members/visits", "members/bookings"]
    declared = _read(
        _entry(
            event=EVENT,
            privacyUnit={"expose": "members", "follows": follows},
            ledger=[PROFILE, later],
        )
    )
    document = declared.privacy.to_document()
    assert document["ledger"] == [PROFILE, later]
    assert document["privacyUnit"]["follows"] == follows
