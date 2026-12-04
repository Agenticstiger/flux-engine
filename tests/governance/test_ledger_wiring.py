# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A run's privacy ledger is built from the releases it rests on (ADR 0041 sections 1, 6, 7 and 9).

The pinned profile's entry is built by the engine from the profile itself: each noisy part becomes
the event of its mechanism, scale and sensitivity, never the loss the profile states. A generator's
account joins the same ledger unless both name different records. A total is held to a ceiling.
"""

from __future__ import annotations

import copy
import json
import re
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.evidence.grades import grade_profile
from flux_engine.governance import ledger as L
from flux_engine.governance.ledger_wiring import (
    BUILT_IN_EPSILON,
    Ceiling,
    GeneratorAccount,
    built_in_ceiling,
    check_ceiling,
    part_event,
    profile_account,
    read_maximum_loss,
    run_ledgers,
)
from flux_stats.noise import Noise, PrivacyLoss

from ._ledger_support import code_of, entry, rel, zc

pytestmark = pytest.mark.unit

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "private-telco" / "telco.profile.json"
PINNED = rel("the pinned profile")
UNIT = L.Unit("subscriber", ())


def _telco() -> Dict[str, Any]:
    document: Dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return document


def _noise(mechanism: str, scale: str, *, l1: int, l2_squared: int) -> Noise:
    return Noise(
        mechanism=mechanism,
        scale=Fraction(scale),
        loss=PrivacyLoss(rho=Fraction(1)),
        l1=Fraction(l1),
        l2_squared=Fraction(l2_squared),
    )


# ------------------------------------------------------------------------------------------------
# One part, one event
# ------------------------------------------------------------------------------------------------


def test_a_gaussian_part_is_entered_with_its_sensitivity_folded_into_the_multiplier() -> None:
    event = part_event(_noise("gaussian", "4.48", l1=2, l2_squared=4))
    assert event == L.GaussianDpEvent(Decimal("2.24"))


def test_a_gaussian_part_whose_sensitivity_is_not_a_square_rounds_toward_the_larger_loss() -> None:
    noise = _noise("gaussian", "3", l1=2, l2_squared=2)
    event = part_event(noise)
    assert isinstance(event, L.GaussianDpEvent)
    exact_rho = Fraction(2, 2 * 9)
    # alpha / (2 z^2) at alpha = 1 is the part's rho: never below the exact one.
    assert Fraction(1) / (2 * Fraction(event.noise_multiplier) ** 2) >= exact_rho
    assert Fraction(1) / (2 * Fraction(event.noise_multiplier) ** 2) - exact_rho < Fraction(
        1, 10**25
    )


def test_a_laplace_part_is_its_scale_over_its_l1_sensitivity_rounded_down() -> None:
    event = part_event(_noise("laplace", "1", l1=3, l2_squared=9))
    assert isinstance(event, L.LaplaceDpEvent)
    assert Fraction(event.noise_multiplier) <= Fraction(1, 3)
    assert Fraction(1, 3) - Fraction(event.noise_multiplier) < Fraction(1, 10**25)


def test_a_discrete_gaussian_part_keeps_its_scale_and_states_its_sensitivity() -> None:
    event = part_event(_noise("discreteGaussian", "5", l1=3, l2_squared=9))
    assert event == L.DiscreteGaussianDpEvent(Decimal("5"), Decimal("3"))


def test_a_discrete_gaussian_sensitivity_that_is_not_a_square_rounds_up() -> None:
    event = part_event(_noise("discreteGaussian", "3", l1=2, l2_squared=2))
    assert isinstance(event, L.DiscreteGaussianDpEvent)
    assert event.sigma == Decimal("3")
    assert Fraction(event.sensitivity) ** 2 >= 2


# ------------------------------------------------------------------------------------------------
# The pinned profile's entry
# ------------------------------------------------------------------------------------------------


def test_the_profile_entry_is_built_from_its_parts_and_not_from_the_loss_it_states() -> None:
    account = profile_account(_telco(), release=PINNED)
    assert account is not None
    assert account.records is None
    item = account.entry
    assert item.release == PINNED
    assert item.unit == UNIT
    assert item.covers == "full" and item.leaves_out == ()
    assert item.event == L.ComposedDpEvent(
        (L.GaussianDpEvent(Decimal("2.24")), L.GaussianDpEvent(Decimal("2.24")))
    )
    total = L.compose([item], "1e-9", UNIT)
    # The parts spend rho 2 / (2 * 2.24^2), below the 0.3 the profile states.
    stated_only = L.compose(
        [L.Entry(PINNED, L.ZCDpEvent(Decimal("0.3")), "full", UNIT)], "1e-9", UNIT
    )
    assert total.epsilon < stated_only.epsilon


def test_a_profile_with_no_privacy_block_has_no_entry() -> None:
    document = _telco()
    del document["privacy"]
    assert profile_account(document, release=PINNED) is None


def test_an_older_profile_that_is_not_p3_is_read_as_partial_with_its_grade_reasons() -> None:
    document = _telco()
    document["tables"]["subscriber"]["rowCount"] = 9195
    reasons = grade_profile(document, pinned=True).reasons
    assert reasons, "the exact row count keeps the profile from P3"
    account = profile_account(document, release=PINNED)
    assert account is not None
    assert account.entry.covers == "partial"
    assert account.entry.leaves_out == tuple(sorted(set(reasons)))
    total = L.compose([account.entry], "1e-9", UNIT)
    assert not total.complete and total.applied == ()


# ------------------------------------------------------------------------------------------------
# The ceiling (section 7)
# ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("units", "delta"),
    [(None, "1e-9"), (100, "0.000001"), (1000, "0.000001"), (10_000, "1e-8")],
)
def test_the_built_in_ceiling(units: Any, delta: str) -> None:
    from flux_engine.governance.ledger_ceiling import lifetime_epsilon

    ceiling = built_in_ceiling(units)
    assert ceiling.delta == Decimal(delta)
    # Rho 1, the records' lifetime budget, is below epsilon 10 at every one of these deltas.
    assert ceiling.epsilon == lifetime_epsilon(Decimal(delta)) < BUILT_IN_EPSILON == Decimal(10)


@pytest.mark.parametrize(
    ("block", "units"),
    [
        ({"epsilon": "10.5", "delta": "1e-10"}, None),
        ({"epsilon": "1", "delta": "0.5"}, None),
        ({"epsilon": "1", "delta": "1e-8"}, None),
        ({"epsilon": "1", "delta": "1e-7"}, 10_000),
        ({"epsilon": "1"}, None),
        ({"epsilon": 1, "delta": "1e-10"}, None),
        ({"epsilon": "1", "delta": "1e-10", "rho": "1"}, None),
    ],
)
def test_a_maximum_loss_that_loosens_or_is_malformed_is_refused(block: Any, units: Any) -> None:
    with pytest.raises(FluxError) as caught:
        read_maximum_loss(block, units=units, where="privacy.maximumLoss")
    assert code_of(caught.value) == "FLX-3105"


def test_a_maximum_loss_that_tightens_is_taken_at_the_smaller_delta() -> None:
    ceiling = read_maximum_loss(
        {"epsilon": "3", "delta": "1e-12"}, units=None, where="privacy.maximumLoss"
    )
    assert ceiling == Ceiling(Decimal("3"), Decimal("1e-12"), "the bundle's maximumLoss")
    assert read_maximum_loss(None, units=None, where="privacy.maximumLoss") == built_in_ceiling(
        None
    )


def test_a_total_above_the_ceiling_is_refused_by_the_floor_gate() -> None:
    ceiling = built_in_ceiling(None)
    within = L.compose([entry(zc("0.25"))], ceiling.delta, L.Unit("customers", ("orders",)))
    check_ceiling(within, ceiling, column="members.email", floor="P3")
    above = L.compose([entry(zc("2"))], ceiling.delta, L.Unit("customers", ("orders",)))
    with pytest.raises(FluxError) as caught:
        check_ceiling(above, ceiling, column="members.email", floor="P3")
    assert code_of(caught.value) == "FLX-4005"
    message = str(caught.value)
    for needed in ("members.email", "P3", "epsilon 9.521767", "1e-9", "14.15"):
        assert needed in message, needed


def test_a_total_with_a_partial_entry_never_meets_the_ceiling() -> None:
    unit = L.Unit("customers", ("orders",))
    total = L.compose(
        [entry(zc("0.01")), entry(zc("0.01"), "other", covers="partial", leaves_out=("counts",))],
        "1e-9",
        unit,
    )
    with pytest.raises(FluxError) as caught:
        check_ceiling(total, built_in_ceiling(None), column="members.email", floor="P3")
    assert code_of(caught.value) == "FLX-4005"
    assert "no total bounds every release" in str(caught.value)


def _garden() -> Dict[str, Any]:
    """The 1-6-0 example without its structural pairs: P3, ``covers: full``, records named."""
    spec = FIXTURE.parents[2].parent / "docs" / "spec" / "profile-1-6-history-example.json"
    document: Dict[str, Any] = json.loads(spec.read_text(encoding="utf-8"))
    del document["tables"]["lease"]["history"]["columns"]["status"]["structural"]
    return document


def test_a_1_6_0_profile_enters_the_cover_and_the_records_it_states() -> None:
    account = profile_account(_garden(), release=PINNED)
    assert account is not None
    assert account.records == "allotments/2026"
    assert account.entry.covers == "full" and account.entry.leaves_out == ()
    assert account.entry.unit == L.Unit("gardener", ("lease",))


def test_a_1_6_0_partial_profile_enters_what_it_states_it_leaves_out() -> None:
    document = _garden()
    document["privacy"]["covers"] = "partial"
    document["privacy"]["leavesOut"] = ["tables.lease.periods", "invariants"]
    account = profile_account(document, release=PINNED)
    assert account is not None
    assert account.entry.covers == "partial"
    assert account.entry.leaves_out == ("invariants", "tables.lease.periods")


def test_a_1_6_0_full_cover_the_grade_contradicts_is_entered_as_partial() -> None:
    document = _garden()
    document["tables"]["gardener"]["rowCount"] = 41
    reasons = grade_profile(document, pinned=True).reasons
    account = profile_account(document, release=PINNED)
    assert account is not None
    assert account.entry.covers == "partial"
    assert account.entry.leaves_out == tuple(sorted(set(reasons)))


def test_a_total_converted_at_a_delta_above_the_ceilings_is_refused() -> None:
    total = L.compose([entry(zc("0.01"), unit=UNIT)], "1e-6", UNIT)
    with pytest.raises(FluxError) as caught:
        check_ceiling(total, built_in_ceiling(None), column="members.email", floor="P3")
    assert code_of(caught.value) == "FLX-4005"
    assert "above the ceiling's" in str(caught.value)


# ------------------------------------------------------------------------------------------------
# One ledger per set of records (section 9)
# ------------------------------------------------------------------------------------------------


def _profile() -> Any:
    account = profile_account(_telco(), release=PINNED)
    assert account is not None
    return account


def test_a_generator_with_no_records_is_composed_with_the_pinned_profile() -> None:
    model = GeneratorAccount(
        L.Entry(rel("a model"), L.ZCDpEvent(Decimal("0.5")), "full", UNIT),
        records=None,
        charged=(),
    )
    (ledger,) = run_ledgers(_profile(), [model], delta="1e-9")
    assert {item.release for item in ledger.total.applied} == {PINNED, rel("a model")}
    alone = L.compose([_profile().entry], "1e-9", UNIT)
    assert ledger.total.epsilon > alone.epsilon


def test_a_generator_of_other_records_keeps_a_ledger_of_its_own() -> None:
    profile = copy.copy(_profile())
    object.__setattr__(profile, "records", "garden-members")
    model = GeneratorAccount(
        L.Entry(rel("a model"), L.ZCDpEvent(Decimal("0.5")), "full", UNIT),
        records="garden-visits",
        charged=(),
    )
    ledgers = run_ledgers(profile, [model], delta="1e-9")
    assert [ledger.records for ledger in ledgers] == ["garden-members", "garden-visits"]
    assert [len(ledger.total.applied) for ledger in ledgers] == [1, 1]


def test_a_generator_that_names_records_joins_a_pinned_profile_that_names_none() -> None:
    profile = _profile()
    assert profile.records is None
    model = GeneratorAccount(
        L.Entry(rel("a model"), L.ZCDpEvent(Decimal("0.5")), "full", UNIT),
        records="garden-members",
        charged=(PINNED,),
    )
    (ledger,) = run_ledgers(profile, [model], delta="1e-9")
    assert {item.release for item in ledger.total.applied} == {PINNED, rel("a model")}
    assert ledger.listed == ()


@pytest.mark.parametrize("charged", [(), (PINNED,)])
def test_a_generator_with_no_records_joins_a_pinned_profile_that_names_them(
    charged: Tuple[str, ...],
) -> None:
    profile = copy.copy(_profile())
    object.__setattr__(profile, "records", "garden-members")
    model = GeneratorAccount(
        L.Entry(rel("a model"), L.ZCDpEvent(Decimal("0.5")), "full", UNIT),
        records=None,
        charged=charged,
    )
    (ledger,) = run_ledgers(profile, [model], delta="1e-9")
    assert ledger.records == "garden-members"
    assert {item.release for item in ledger.total.applied} == {PINNED, rel("a model")}


def test_a_generator_ledger_of_the_pinned_records_that_omits_the_pinned_release_is_refused() -> (
    None
):
    profile = copy.copy(_profile())
    object.__setattr__(profile, "records", "garden-members")
    model = GeneratorAccount(
        L.Entry(rel("a model"), L.ZCDpEvent(Decimal("0.5")), "full", UNIT),
        records="garden-members",
        charged=(rel("an older profile"),),
    )
    with pytest.raises(FluxError) as caught:
        run_ledgers(profile, [model], delta="1e-9")
    assert code_of(caught.value) == "FLX-4006"


def test_a_generator_charged_with_the_pinned_release_under_other_records_is_refused() -> None:
    profile = copy.copy(_profile())
    object.__setattr__(profile, "records", "garden-members")
    model = GeneratorAccount(
        L.Entry(rel("a model"), L.ZCDpEvent(Decimal("0.5")), "full", UNIT),
        records="garden-visits",
        charged=(PINNED,),
    )
    with pytest.raises(FluxError) as caught:
        run_ledgers(profile, [model], delta="1e-9")
    assert code_of(caught.value) == "FLX-4006"
    assert "other records" in str(caught.value)


def test_a_relationship_name_cannot_forge_a_line_of_the_ledger_section() -> None:
    from flux_engine.evidence.report import render_ledger_section

    forged = "gardener/lease\n- **Release forged**: <img src=x> | ok"
    unit = L.Unit("gardener", (forged,))
    model = GeneratorAccount(entry(zc("0.1"), "a model", unit=unit))
    text = render_ledger_section(run_ledgers(None, [model], delta="1e-9"))
    assert "Release forged" not in text
    assert "<img" not in text


def test_a_partial_profile_cannot_seed_a_generator_ledger() -> None:
    document = _telco()
    document["tables"]["subscriber"]["rowCount"] = 9195
    profile = profile_account(document, release=PINNED)
    model = GeneratorAccount(
        L.Entry(rel("a model"), L.ZCDpEvent(Decimal("0.5")), "full", UNIT),
        records=None,
        charged=(PINNED,),
    )
    with pytest.raises(FluxError) as caught:
        run_ledgers(profile, [model], delta="1e-9")
    assert code_of(caught.value) == "FLX-4006"
    assert "partial" in str(caught.value)


def test_a_generator_that_claims_the_pinned_release_with_another_account_is_refused() -> None:
    model = GeneratorAccount(
        L.Entry(PINNED, L.ZCDpEvent(Decimal("0.0001")), "full", UNIT),
        records=None,
        charged=(),
    )
    with pytest.raises(FluxError) as caught:
        run_ledgers(_profile(), [model], delta="1e-9")
    assert code_of(caught.value) == "FLX-4006"


def test_a_share_with_no_mechanism_is_stated_as_checked_and_not_recomputed() -> None:
    from flux_engine.evidence.report import render_ledger_section

    spec = FIXTURE.parents[2].parent / "docs" / "spec" / "profile-1-4-cliques-example.json"
    document = json.loads(spec.read_text(encoding="utf-8"))
    account = profile_account(document, release=PINNED)
    assert account is not None
    assert account.shares == (
        "profile.tables.subscriber.cliqueSelection.selection",
        "profile.tables.subscriber.cliqueSelection.domain",
    )
    (ledger,) = run_ledgers(account, [], delta="1e-9")
    assert ledger.checked == account.shares
    text = render_ledger_section((ledger,))
    assert "checked, not recomputed" in text
    assert "profile.tables.subscriber.cliqueSelection.selection" in text
    assert "checked, not recomputed" not in render_ledger_section(
        run_ledgers(_profile(), [], delta="1e-9")
    )


def _approximate_cliques() -> Dict[str, Any]:
    """The 1-4-0 cliques example restated under approximate DP: every part and share at epsilon 20."""
    spec = FIXTURE.parents[2].parent / "docs" / "spec" / "profile-1-4-cliques-example.json"

    def restate(node: Any) -> Any:
        if isinstance(node, dict):
            if set(node) == {"rho"}:
                return {"epsilon": "20", "delta": "0.000000001"}
            return {key: restate(value) for key, value in node.items()}
        if isinstance(node, list):
            return [restate(item) for item in node]
        return node

    document: Dict[str, Any] = restate(json.loads(spec.read_text(encoding="utf-8")))
    document["privacy"]["measure"] = "approximateDP"
    document["privacy"]["privacyLoss"] = {"epsilon": "100", "delta": "0.000001"}
    return document


def test_an_approximate_dp_share_with_no_mechanism_is_refused_by_name() -> None:
    document = _approximate_cliques()
    assert grade_profile(document, pinned=True).pattern.value == "P3"
    with pytest.raises(FluxError) as caught:
        profile_account(document, release=PINNED)
    assert code_of(caught.value) == "FLX-4006"
    assert "profile.tables.subscriber.cliqueSelection.selection" in str(caught.value)
    assert "approximate" in str(caught.value)


def test_an_approximate_dp_profile_is_entered_at_the_engines_figure_and_states_no_loss() -> None:
    # The reader checks each part's stated loss and the total; the ledger needs only its own figure,
    # so a stated total it cannot bound for mixed mechanisms is never held against the profile.
    document = _approximate_cliques()
    del document["tables"]["subscriber"]["cliqueSelection"]
    account = profile_account(document, release=PINNED)
    assert account is not None
    assert account.entry.stated is None


def test_a_total_too_large_to_print_in_fixed_digits_is_still_refused_and_stated() -> None:
    from flux_engine.evidence.report import render_ledger_section

    total = L.compose([entry(zc("1" + "0" * 30), unit=UNIT)], "1e-9", UNIT)
    with pytest.raises(FluxError) as caught:
        check_ceiling(total, built_in_ceiling(None), column="members.email", floor="P3")
    assert code_of(caught.value) == "FLX-4005"
    model = GeneratorAccount(entry(zc("1" + "0" * 30), "a model", unit=UNIT))
    text = render_ledger_section(run_ledgers(None, [model], delta="1e-9"))
    assert "full-cover total: epsilon" in text


def test_the_ledger_names_the_records_as_stated_and_holds_no_digest_of_their_content() -> None:
    from flux_engine.evidence.report import render_ledger_section

    (ledger,) = run_ledgers(profile_account(_garden(), release=PINNED), [], delta="1e-9")
    assert ledger.records == "allotments/2026"
    text = render_ledger_section((ledger,))
    shown = re.findall(r"sha256:[0-9a-f]*", text)
    assert shown and all(PINNED.startswith(digest) for digest in shown)


# ------------------------------------------------------------------------------------------------
# What EVIDENCE.md says (section 10)
# ------------------------------------------------------------------------------------------------


def test_the_ledger_section_states_the_total_then_entries_then_partial_then_what_it_misses() -> (
    None
):
    from flux_engine.evidence.report import render_ledger_section

    model = GeneratorAccount(
        L.Entry(
            rel("a model"),
            L.ZCDpEvent(Decimal("0.5")),
            "partial",
            UNIT,
            leaves_out=("exact one-way counts",),
        ),
        records=None,
        charged=(rel("an unseen release"),),
    )
    ledgers = run_ledgers(_profile(), [model], delta="1e-9")
    text = render_ledger_section(ledgers)
    order = [
        "full-cover total",
        "epsilon",
        "delta_c",
        "Canonne, Kamath and Steinke",
        "dp-accounting 0.7.0",
        PINNED[:24],
        "recomputed",
        "partial",
        "exact one-way counts",
        "P1",
        "no total bounds every release",
        rel("an unseen release")[:24],
        "arithmetic",
    ]
    positions = [text.find(needle) for needle in order]
    assert all(position >= 0 for position in positions), dict(zip(order, positions, strict=True))
    assert positions == sorted(positions), dict(zip(order, positions, strict=True))
    assert "training" in text


# -- a unit names its relationships by their child tables, in the order it follows them ----------


def _chain(*pairs: Tuple[str, str]) -> Any:
    from types import SimpleNamespace

    follows = tuple(SimpleNamespace(parent_table=p, child_table=c) for p, c in pairs)
    return SimpleNamespace(unit="person", follows=follows)


def test_a_unit_names_the_child_tables_in_the_order_it_follows_them() -> None:
    from flux_engine.governance.ledger_wiring import _unit_of

    unit = _unit_of(_chain(("person", "account"), ("account", "txn")))
    assert unit == L.Unit("person", ("account", "txn"))
    # Never sorted: the chain's order is the unit's meaning.
    unit = _unit_of(_chain(("person", "zone"), ("zone", "account")))
    assert unit.relationships == ("zone", "account")


def test_the_one_hop_prefix_of_a_two_hop_unit_is_finer_and_converts() -> None:
    ledger_unit = L.Unit("person", ("account", "txn"))
    finer = L.Entry(
        "sha256:" + "a" * 64,
        L.ZCDpEvent(Decimal("0.01")),
        "full",
        L.Unit("person", ("account",)),
        group_size=3,
    )
    total = L.compose([finer], "1e-9", ledger_unit)
    (applied,) = total.applied
    assert applied.converted == L.ZCDpEvent(Decimal("0.09"))


@pytest.mark.parametrize(
    "relationships",
    [("txn",), ("txn", "account"), ("account", "txn", "branch")],
    ids=["mid-chain", "reordered", "coarser"],
)
def test_a_unit_off_the_chain_is_refused(relationships: Tuple[str, ...]) -> None:
    ledger_unit = L.Unit("person", ("account", "txn"))
    off = L.Entry(
        "sha256:" + "b" * 64,
        L.ZCDpEvent(Decimal("0.01")),
        "full",
        L.Unit("person", relationships),
        group_size=3,
    )
    with pytest.raises(FluxError) as caught:
        L.compose([off], "1e-9", ledger_unit)
    assert caught.value.code.code == "FLX-4007"


def test_a_generator_names_its_unit_by_child_tables_in_follows_order() -> None:
    from types import SimpleNamespace

    from flux_engine.governance.ledger_wiring import generator_account

    privacy = SimpleNamespace(
        event={"class_name": "ZCDpEvent", "rho": "0.1"},
        epsilon=None,
        delta=None,
        unit_expose="person",
        unit_follows=("person/zone", "zone/account"),
        group_size=None,
        records=None,
        ledger=(),
    )
    declared = SimpleNamespace(privacy=privacy, model_digest="sha256:" + "c" * 64)
    account = generator_account(declared)
    assert account is not None
    assert account.entry.unit == L.Unit("person", ("zone", "account"))


def test_a_profile_ledger_unit_meets_the_statement_rule() -> None:
    """The privacy statement's check 8: the relationships are the child tables of
    ``privacyUnit.follows``, in the order ``follows`` lists them."""
    document = _garden()
    account = profile_account(document, release=PINNED)
    assert account is not None
    stated = document["privacy"]["privacyUnit"]
    assert account.entry.unit.expose == stated["expose"]
    assert list(account.entry.unit.relationships) == [
        item["child"]["table"] for item in stated["follows"]
    ]


def test_a_profile_ledger_unit_is_a_statement_ledger_unit() -> None:
    from jsonschema import Draft202012Validator

    spec = FIXTURE.parents[2].parent / "docs" / "spec" / "privacy-statement-1-0.schema.json"
    schema: Dict[str, Any] = json.loads(spec.read_text(encoding="utf-8"))
    account = profile_account(_garden(), release=PINNED)
    assert account is not None
    unit = account.entry.unit
    written = {"expose": unit.expose, "relationships": list(unit.relationships)}
    Draft202012Validator({"$ref": "#/$defs/LedgerUnit", "$defs": schema["$defs"]}).validate(written)


def _two_hop_garden() -> Dict[str, Any]:
    """The garden profile with a second hop: one gardener's leases, then each lease's plots."""
    document = _garden()
    document["tables"]["lease"]["columns"].setdefault("id", {"domain": "category"})
    document["tables"]["plot"] = {"columns": {"lease_id": {"domain": "category"}}}
    link = {
        "parent": {"table": "lease", "columns": ["id"]},
        "child": {"table": "plot", "columns": ["lease_id"]},
    }
    document["relationships"].append(dict(link, statistics=[]))
    document["privacy"]["privacyUnit"]["follows"].append(dict(link, maxChildren=3))
    return document


def _model(*follows: str) -> Any:
    from types import SimpleNamespace

    from flux_engine.governance.ledger_wiring import generator_account

    privacy = SimpleNamespace(
        event={"class_name": "ZCDpEvent", "rho": "0.01"},
        epsilon=None,
        delta=None,
        unit_expose="gardener",
        unit_follows=follows,
        group_size=3,
        records=None,
        ledger=(),
    )
    account = generator_account(SimpleNamespace(privacy=privacy, model_digest=rel("a model")))
    assert account is not None
    return account


def test_a_one_hop_generator_composes_into_a_two_hop_profile_ledger() -> None:
    profile = profile_account(_two_hop_garden(), release=PINNED)
    assert profile is not None
    assert profile.entry.unit == L.Unit("gardener", ("lease", "plot"))
    model = _model("gardener/lease")
    assert model.entry.unit == L.Unit("gardener", ("lease",))
    (ledger,) = run_ledgers(profile, [model], delta="1e-9")
    assert ledger.unit == profile.entry.unit
    applied = {item.release: item for item in ledger.total.applied}
    assert set(applied) == {PINNED, rel("a model")}
    assert applied[rel("a model")].converted == L.ZCDpEvent(Decimal("0.09"))


def test_a_generator_unit_off_the_profile_chain_is_refused() -> None:
    profile = profile_account(_two_hop_garden(), release=PINNED)
    assert profile is not None
    with pytest.raises(FluxError) as caught:
        run_ledgers(profile, [_model("lease/plot")], delta="1e-9")
    assert caught.value.code.code == "FLX-4007"


def test_a_two_hop_profile_ledger_unit_is_a_statement_ledger_unit() -> None:
    from jsonschema import Draft202012Validator

    spec = FIXTURE.parents[2].parent / "docs" / "spec" / "privacy-statement-1-0.schema.json"
    schema: Dict[str, Any] = json.loads(spec.read_text(encoding="utf-8"))
    account = profile_account(_two_hop_garden(), release=PINNED)
    assert account is not None
    unit = account.entry.unit
    written = {"expose": unit.expose, "relationships": list(unit.relationships)}
    assert written["relationships"] == ["lease", "plot"]
    Draft202012Validator({"$ref": "#/$defs/LedgerUnit", "$defs": schema["$defs"]}).validate(written)
