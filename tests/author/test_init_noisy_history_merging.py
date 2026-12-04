# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` recovers what a noisy history still carries where its cells drown in the noise.

Adjacent bins of a noisy history member, each inside the noise floor on its own, are read together
where their sum stands clear of it. Members that count the same records (the entities, or the
pairs of consecutive versions) share one total, the inverse-variance mean of what each states, and
each noisy one is projected onto it. Where the release withholds the version lengths and the end
column has no histogram to derive them from, the lengths are drawn over the days an entity's
versions share, with a ledger note, so the history is still written.
"""

from __future__ import annotations

import copy
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List

import pytest

import tests.author.test_history_date_pairs as tiers
import tests.author.test_init_noisy_release_1_5 as released
from flux_stats.noise import noise_floor

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("beyond_the_lifetime_budget")]


def _noise(scale: str) -> Dict[str, Any]:
    return {"mechanism": "gaussian", "scale": scale, "privacyLoss": {"rho": "0.5"}}


def _member(definition: str, values: List[str], scale: str, **extra: Any) -> Dict[str, Any]:
    return {
        "definition": definition,
        **extra,
        "sampleSize": {"min": 1000, "max": 9999},
        "disclosure": "noisy",
        "noise": _noise(scale),
        "groups": [{"group": "", "status": "F", "noisyCounts": values}],
    }


def _thin_lengths(scale: str = "40") -> Dict[str, Any]:
    """The tiers' release with its 850 version lengths spread over twelve bins, each inside the noise."""
    profile = released._released_tiers()
    edges = ["1", "30", "60", "90", "120", "150", "180", "210", "240", "270", "300", "330", "365"]
    counts = ["71"] * 11 + ["69"]
    history = profile["tables"]["tier_version"]["history"]
    history["versionLength"] = _member("marginalHistogram/1", counts, scale, bins=edges)
    return profile


def _ledger(result: Any) -> Dict[str, Dict[str, Any]]:
    return {entry["pointer"]: entry for entry in result.artifacts["ledger"]["statistics"]}


def test_bins_each_inside_the_noise_are_read_together(tmp_path: Path) -> None:
    from flux_stats.noise_merging import run_floor

    profile = _thin_lengths()
    floor = noise_floor("gaussian", Fraction(40), 12)
    assert all(int(count) <= floor for count in ["71"] * 12)
    assert 7 * 71 > run_floor("gaussian", Fraction(40), 12, 7)
    result = released._init(tmp_path, profile, tiers.TIERS)
    (history,) = released._block(tmp_path)["history"]
    weights = history["length"]["binWeights"]
    assert any(weight != "0" for weight in weights)
    entry = _ledger(result)["/tables/tier_version/history/versionLength"]
    assert entry["state"] == "used"
    assert entry["noise"]["read"].startswith("bins 1 to 7, each inside the noise, read together")
    assert "bins 1 to 7, each inside the noise, read together" in result.stdout
    released._plans(tmp_path)


def test_a_member_is_projected_onto_the_total_its_members_share(tmp_path: Path) -> None:
    profile = released._released_tiers()
    history = profile["tables"]["tier_version"]["history"]
    history["versionsPerEntity"]["groups"][0]["noisyCounts"] = ["380", "330", "230"]
    result = released._init(tmp_path, profile, tiers.TIERS)
    (written,) = released._block(tmp_path)["history"]
    # 940 over three cells, 1000 over three (first starts) and 1000 over two (last versions).
    shared = (Fraction(940, 3) + Fraction(1000, 3) + Fraction(1000, 2)) / (
        Fraction(1, 3) + Fraction(1, 3) + Fraction(1, 2)
    )
    assert written["entities"] == int(shared + Fraction(1, 2)) == 983
    note = _ledger(result)["/tables/tier_version/history/versionsPerEntity"]["noise"]["read"]
    assert note == "projected onto the total of 983 it shares with 2 other members"
    released._plans(tmp_path)


def test_members_that_agree_read_as_before(tmp_path: Path) -> None:
    result = released._init(tmp_path, released._released_tiers(), tiers.TIERS)
    (history,) = released._block(tmp_path)["history"]
    assert history["entities"] == 1000
    assert history["versions"]["binWeights"] == ["0.4", "0.35", "0.25"]
    read = _ledger(result)["/tables/tier_version/history/versionsPerEntity"]["noise"]["read"]
    assert read == "projected onto the total of 1000 it shares with 2 other members"


def _no_end_histogram(profile: Dict[str, Any]) -> Dict[str, Any]:
    found = copy.deepcopy(profile)
    column = found["tables"]["tier_version"]["columns"]["valid_to"]
    column["metrics"] = {"count": column["metrics"]["count"]}
    return found


def test_withheld_lengths_with_no_end_histogram_are_drawn_over_the_entities_span(
    tmp_path: Path,
) -> None:
    profile = _no_end_histogram(tiers._profile())
    length = profile["tables"]["tier_version"]["history"]["versionLength"]
    length["groups"] = [{"group": "", "status": "C"}]
    result = released._init(tmp_path, profile, tiers.TIERS)
    (history,) = released._block(tmp_path)["history"]
    # 1850 versions of 1000 entities whose first starts average late April 2025 (the bins'
    # middles by their counts): about 126 days to the window's end on 2025-09-01 hold 1.85
    # versions each, so the lengths run evenly from 1 to 136 days, a mean of 68.5.
    assert history["length"] == {"bins": ["1", "136"], "binWeights": ["1"], "closed": "lower"}
    assert "history length: The days of a version, which the release withholds" in result.stdout
    assert "fill the days from the mean published first start to the window's end" in result.stdout
    # The ledger keeps the lengths withheld and says what init drew in their place.
    entry = _ledger(result)["/tables/tier_version/history/versionLength"]
    assert entry["state"] == "withheld"
    assert entry["note"].startswith("the profile withheld it (status C); init derived the length:")
    assert "from 1 to 136 days" in entry["note"]
    released._plans(tmp_path)


def test_noisy_lengths_drowned_whole_are_drawn_over_the_entities_span(tmp_path: Path) -> None:
    profile = _no_end_histogram(_thin_lengths(scale="400"))
    result = released._init(tmp_path, profile, tiers.TIERS)
    (history,) = released._block(tmp_path)["history"]
    assert history["length"]["bins"][0] == "1" and len(history["length"]["bins"]) == 2
    assert "history length: The days of a version, which the release withholds" in result.stdout
    released._plans(tmp_path)


def test_an_exact_member_decides_the_total_the_noisy_ones_share(tmp_path: Path) -> None:
    profile = released._released_tiers()
    exact = copy.deepcopy(tiers._profile()["tables"]["tier_version"]["history"]["lastVersion"])
    exact["groups"] = [{"group": "", "k": 980, "levelCounts": [147, 833], "status": "F"}]
    profile["tables"]["tier_version"]["history"]["lastVersion"] = exact
    result = released._init(tmp_path, profile, tiers.TIERS)
    (written,) = released._block(tmp_path)["history"]
    assert written["entities"] == 980
    note = _ledger(result)["/tables/tier_version/history/versionsPerEntity"]["noise"]["read"]
    assert note == "projected onto the total of 980 it shares with 2 other members"


TIMESTAMPED = tiers.TIERS.replace(
    "{ name: valid_from, type: DATE, required: true }",
    "{ name: valid_from, type: TIMESTAMP, required: true }",
).replace(
    "{ name: valid_to, type: DATE, required: false }",
    "{ name: valid_to, type: TIMESTAMP, required: false }",
)


def test_withheld_lengths_of_a_timestamp_window_are_counted_in_days(tmp_path: Path) -> None:
    assert TIMESTAMPED != tiers.TIERS
    profile = _no_end_histogram(tiers._profile())
    length = profile["tables"]["tier_version"]["history"]["versionLength"]
    length["groups"] = [{"group": "", "status": "C"}]
    released._init(tmp_path, profile, TIMESTAMPED)
    (history,) = released._block(tmp_path)["history"]
    assert history["length"] == {"bins": ["1", "136"], "binWeights": ["1"], "closed": "lower"}
    released._plans(tmp_path)


def test_a_shared_total_is_held_to_the_entities_the_key_can_take(tmp_path: Path) -> None:
    profile = released._released_tiers()
    history = profile["tables"]["tier_version"]["history"]
    cells = {
        "versionsPerEntity": ["403", "342", "243"],
        "firstStart": ["434", "324", "258"],
        "versionLength": ["257", "362", "262"],
        "chain": ["11", "4", "809", "30"],
        "lastVersion": ["163", "843"],
    }
    for key, values in cells.items():
        history[key]["groups"][0]["noisyCounts"] = values
        history[key]["noise"]["mechanism"] = "discreteGaussian"
    # The pooled mean of 988, 1016 and 1006 passes the 1000 values pass_id takes (1 to 1000).
    result = released._init(tmp_path, profile, tiers.TIERS)
    (written,) = released._block(tmp_path)["history"]
    assert written["entities"] == 1000
    note = _ledger(result)["/tables/tier_version/history/versionsPerEntity"]["noise"]["read"]
    assert note == "projected onto the total of 1000 it shares with 2 other members"
    released._plans(tmp_path)


def test_laplace_bins_each_inside_the_noise_are_read_together(tmp_path: Path) -> None:
    profile = _thin_lengths(scale="20")
    profile["tables"]["tier_version"]["history"]["versionLength"]["noise"]["mechanism"] = "laplace"
    result = released._init(tmp_path, profile, tiers.TIERS)
    entry = _ledger(result)["/tables/tier_version/history/versionLength"]
    assert entry["state"] == "used"
    assert "read together" in entry["noise"]["read"]


def _set_noisy(node: Dict[str, Any], values: List[int], scale: str = "10") -> None:
    node["disclosure"] = "noisy"
    node["noise"] = _noise(scale)
    node["groups"] = [{"group": "", "status": "F", "noisyCounts": [str(v) for v in values]}]


def test_the_pairs_are_held_to_the_rows_not_to_the_entity_key(tmp_path: Path) -> None:
    # 100 entities (pass_id 1 to 100) with 1850 versions, so 1750 pairs: far more than the key's
    # values, and the pairs' total must not be held to them.
    profile = released._released_tiers()
    table = profile["tables"]["tier_version"]
    table["columns"]["pass_id"]["metrics"]["max"]["value"] = "100"
    history = table["history"]
    _set_noisy(history["versionsPerEntity"], [10, 50, 40])
    _set_noisy(history["firstStart"], [42, 33, 25])
    _set_noisy(history["versionLength"], [612, 788, 350])
    _set_noisy(history["chain"], [60, 30, 1600, 60])
    _set_noisy(history["lastVersion"], [15, 85])
    result = released._init(tmp_path, profile, tiers.TIERS)
    read = _ledger(result)["/tables/tier_version/history/versionLength"]["noise"]["read"]
    assert read == "projected onto the total of 1750 it shares with 1 other member"
    (written,) = released._block(tmp_path)["history"]
    assert written["length"]["binWeights"][:3] == ["0.349714286", "0.450285714", "0.2"]


def test_lengths_read_together_leave_a_withheld_chain_to_the_default(tmp_path: Path) -> None:
    profile = _thin_lengths()
    _set_noisy(profile["tables"]["tier_version"]["history"]["chain"], [3, 2, 4, 1], scale="40")
    result = released._init(tmp_path, profile, tiers.TIERS)
    (written,) = released._block(tmp_path)["history"]
    assert written["chain"] == "nextStart"
    assert (
        "read together"
        in _ledger(result)["/tables/tier_version/history/versionLength"]["noise"]["read"]
    )
    released._plans(tmp_path)


def test_a_key_the_contract_does_not_type_as_whole_is_held_to_its_distinct_values() -> None:
    from flux_engine.author.noisy import _key_values

    def metric(value: str) -> Dict[str, Any]:
        return {"status": "F", "value": value}

    # A key of halves from 1 to 3 holds five values; its span counts three.
    column: Dict[str, Any] = {
        "domain": "number",
        "metrics": {"min": metric("1"), "max": metric("3")},
    }
    assert _key_values(column, whole=False) == []
    assert _key_values(column, whole=True) == [3]
    column["metrics"]["distinctCount"] = metric("5")
    assert _key_values(column, whole=False) == [5]


DECIMAL_FROM = "- { name: pass_id, type: INT, required: true }"
DECIMAL_TO = '- { name: pass_id, type: "DECIMAL(10,1)", required: true }'


def test_a_decimal_entity_key_does_not_hold_the_shared_total_to_its_span(tmp_path: Path) -> None:
    profile = released._released_tiers()
    table = profile["tables"]["tier_version"]
    table["columns"]["pass_id"]["metrics"]["max"]["value"] = "100"
    history = table["history"]
    _set_noisy(history["versionsPerEntity"], [403, 342, 243])
    _set_noisy(history["firstStart"], [434, 324, 258])
    _set_noisy(history["lastVersion"], [163, 843])
    contract = tiers.TIERS.replace(DECIMAL_FROM, DECIMAL_TO)
    assert contract != tiers.TIERS
    result = released._init(tmp_path, profile, contract)
    read = _ledger(result)["/tables/tier_version/history/versionsPerEntity"]["noise"]["read"]
    assert "the total of 100 " not in read
