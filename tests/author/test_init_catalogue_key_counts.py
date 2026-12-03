# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A foreign key into a catalogue is drawn by the counts its profile gives over the catalogue's keys.

A garden: plots, the leases of each plot, and a plant catalogue published whole under
``references``. Each lease grows one plant, a foreign key into the catalogue, and the profile counts
the leases by plant in a ``levelHistogram/1`` over the catalogue's published keys. Pinned here,
through the command and, for the slow ones, a real run:

* the key declares the catalogue's keys as its levels, whether the key is text or a whole number;
* with some cells withheld, the withheld keys share what the published cells leave of the total,
  and a level is never assumed to be zero;
* with noisy counts (a private release whose unit is the plot, followed into its leases), the
  levels are the point estimate of the noisy counts;
* a whole-number key whose counts name a level that is no published key, or that has no counts,
  still picks a catalogue row uniformly;
* every generated plant id is a catalogue key, and the bundle passes its own profile.
"""

from __future__ import annotations

import collections
import json
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from flux_engine.cli._init import run_init
from flux_engine.stages.run import run
from flux_engine.stages.verify import verify
from flux_stats.profile import SCHEMA_URL_1_3_0, SCHEMA_URL_1_5_0

from . import test_catalogue_init as catalogue

pytestmark = pytest.mark.integration

PLOTS = 300
#: The leases of each plant, most of them on a few common plants and a long tail of rare ones.
COUNTS = [200, 150, 120, 60, 40, 20, 6, 4]
LEASES = sum(COUNTS)
TEXT_KEYS = [f"P{number:02d}" for number in range(1, len(COUNTS) + 1)]
NUMBER_KEYS = [str(number) for number in range(1, len(COUNTS) + 1)]
BAND = {"min": 100, "max": 999}
#: The cells withheld under the minimum cell (the two smallest) and the one withheld beside them so
#: that the total gives none of them away.
WITHHELD = (5, 6, 7)

_BINDING = (
    "    binding:\n      platform: aws\n      format: glue_table\n"
    "      location: {{ database: garden, table: {name}, region: eu-west-1 }}\n"
)


def contract_text(key_type: str = "STRING") -> str:
    return f"""\
fluidVersion: "0.7.7"
kind: DataProduct
id: garden.allotments
name: Allotments
metadata:
  owner:
    team: garden-team
exposes:
  - exposeId: plot
    kind: table
{_BINDING.format(name="plot")}    contract:
      schema:
        - {{ name: id, type: STRING, required: true }}
        - {{ name: tier, type: STRING, required: true }}
    semantics:
      entities:
        - {{ name: plot, type: primary, expr: id }}
  - exposeId: plant
    kind: table
    policy: {{ classification: Public }}
{_BINDING.format(name="plant")}    contract:
      schema:
        - {{ name: plant_id, type: {key_type}, required: true }}
        - {{ name: common_name, type: STRING, required: true }}
        - {{ name: family, type: STRING, required: true }}
    semantics:
      entities:
        - {{ name: plant, type: primary, expr: plant_id }}
  - exposeId: lease
    kind: table
{_BINDING.format(name="lease")}    contract:
      schema:
        - {{ name: lease_no, type: STRING, required: true }}
        - {{ name: plot_id, type: STRING, required: true }}
        - {{ name: plant_id, type: {key_type}, required: true }}
    semantics:
      entities:
        - {{ name: lease, type: primary, expr: lease_no }}
      relationships:
        - name: holds
          to: plot
          fromColumns: [plot_id]
          toColumns: [id]
          cardinality: many_to_one
        - name: grows
          to: plant
          fromColumns: [plant_id]
          toColumns: [plant_id]
          cardinality: many_to_one
"""


def _histogram(levels: List[str], counts: List[Optional[int]], total: int) -> Dict[str, Any]:
    return {
        "definition": "levelHistogram/1",
        "levels": levels,
        "sampleSize": BAND,
        "disclosure": "none",
        "groups": [{"group": "", "k": total, "levelCounts": counts, "status": "F"}],
    }


def profile_document(keys: List[str]) -> Dict[str, Any]:
    """A public profile: the plant catalogue published whole, the leases counted by plant."""
    return {
        "_producer": "urn:example:garden-profiler",
        "_schemaURL": SCHEMA_URL_1_3_0,
        "encoding": {"fractionalBits": 16, "rounding": "floor"},
        "disclosureRules": {"none": {}},
        "tables": {
            "plot": {
                "rowCount": PLOTS,
                "columns": {
                    "id": {"domain": "category"},
                    "tier": {
                        "domain": "category",
                        "statistics": [_histogram(["community", "standard"], [100, 200], PLOTS)],
                    },
                },
            },
            "lease": {
                "rowCount": LEASES,
                "columns": {
                    "lease_no": {"domain": "category"},
                    "plot_id": {"domain": "category"},
                    "plant_id": {
                        "domain": "category",
                        "statistics": [_histogram(keys, list(COUNTS), LEASES)],
                    },
                },
            },
        },
        "references": {
            "plant": {
                "disclosure": "none",
                "columns": ["plant_id", "common_name", "family"],
                "rows": [[key, f"Plant {key}", "Fabaceae"] for key in keys],
            }
        },
    }


def withheld_document(keys: List[str]) -> Dict[str, Any]:
    """The leases counted under a minimum cell of 10: three cells withheld, the total published."""
    document = profile_document(keys)
    document["disclosureRules"] = {"none": {}, "cells": {"minimumCell": 10}}
    statistic = document["tables"]["lease"]["columns"]["plant_id"]["statistics"][0]
    statistic["disclosure"] = "cells"
    group = statistic["groups"][0]
    group["cellStatus"] = ["C" if index in WITHHELD else "F" for index in range(len(keys))]
    group["levelCounts"] = [
        None if index in WITHHELD else count for index, count in enumerate(COUNTS)
    ]
    return document


#: Noisy counts of the leases per plant: one rare plant's comes out below zero.
NOISY = ["201.5", "148", "121.25", "59", "41.5", "18", "3.5", "-1.25"]


def noisy_document(keys: List[str]) -> Dict[str, Any]:
    """A private release: the plot is the unit, followed into its leases, the counts noisy."""
    document = profile_document(keys)
    document["_schemaURL"] = SCHEMA_URL_1_5_0
    document["disclosureRules"] = {"none": {}, "noisy": {}}
    link = {
        "parent": {"table": "plot", "columns": ["id"]},
        "child": {"table": "lease", "columns": ["plot_id"]},
    }
    document["privacy"] = {
        "measure": "zeroConcentratedDP",
        "privacyLoss": {"rho": "0.5"},
        "privacyUnit": {"expose": "plot", "follows": [{**link, "maxChildren": 4}]},
        "publicStructure": True,
    }
    document["relationships"] = [{**link, "statistics": []}]
    statistic = document["tables"]["lease"]["columns"]["plant_id"]["statistics"][0]
    statistic["disclosure"] = "noisy"
    statistic["noise"] = {"mechanism": "gaussian", "scale": "8", "privacyLoss": {"rho": "0.125"}}
    statistic["groups"] = [{"group": "", "status": "F", "noisyCounts": list(NOISY)}]
    return document


class Authored(catalogue.Authored):
    """A bundle written by ``fluxsim init`` from a garden profile."""

    def __init__(
        self,
        root: Path,
        document: Dict[str, Any],
        key_type: str,
        *,
        contract: Optional[str] = None,
    ) -> None:
        super().__init__(root, document, contract or contract_text(key_type))

    @property
    def key(self) -> Dict[str, Any]:
        """The key's declaration; none at all for a key that picks a catalogue row uniformly."""
        columns = self.block["emits"]["lease"].get("fidelity", {}).get("columns", {})
        return columns.get("plant_id", {})

    def shares(self) -> Dict[str, Fraction]:
        levels = self.key["levels"]
        return {str(level): Fraction(share) for level, share in levels.items()}

    def drawn(self) -> List[Any]:
        """Run the bundle and verify it; the plant id of every lease the run wrote."""
        state = self.root / "state"
        outcome = run(self.bundle, state_dir=state, profile=self.profile)
        assert outcome.success, outcome.stderr
        run_id = outcome.artifacts["plan"]["run_id"]
        verified = verify(self.bundle, run_id=run_id, state_dir=state, profile=self.profile)
        text = verified.stdout + verified.stderr
        assert verified.success, text
        assert "fidelity lease: passed" in text, text
        emitted = (state / "runs" / run_id / "emits" / "lease.ndjson").read_text("utf-8")
        return [json.loads(line)[2] for line in emitted.splitlines()]


KEYS = {"STRING": TEXT_KEYS, "INTEGER": NUMBER_KEYS}
FORMS = {"exact": profile_document, "withheld": withheld_document, "noisy": noisy_document}
_STATISTIC = "/tables/lease/columns/plant_id/statistics/0"


@pytest.fixture(scope="module", params=sorted(FORMS))
def form(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture(scope="module", params=sorted(KEYS))
def key_type(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture(scope="module")
def authored(tmp_path_factory: pytest.TempPathFactory, form: str, key_type: str) -> Authored:
    root = tmp_path_factory.mktemp(f"garden-{form}-{key_type.lower()}")
    return Authored(root, FORMS[form](KEYS[key_type]), key_type)


def test_the_key_declares_every_catalogue_key_as_a_level(authored: Authored, key_type: str) -> None:
    shares = authored.shares()
    assert sorted(shares) == sorted(KEYS[key_type])
    assert sum(shares.values()) == 1
    assert _STATISTIC not in authored.unused()


def test_the_levels_follow_the_published_counts(
    authored: Authored, form: str, key_type: str
) -> None:
    shares = authored.shares()
    keys = KEYS[key_type]
    if form == "exact":
        for key, count in zip(keys, COUNTS, strict=True):
            assert abs(shares[key] - Fraction(count, LEASES)) < Fraction(1, 10**6)
    elif form == "withheld":
        published = sum(count for index, count in enumerate(COUNTS) if index not in WITHHELD)
        each = Fraction(LEASES - published, len(WITHHELD) * LEASES)
        for index, key in enumerate(keys):
            expected = each if index in WITHHELD else Fraction(COUNTS[index], LEASES)
            assert abs(shares[key] - expected) < Fraction(1, 10**6)
            assert shares[key] > 0
    else:
        noisy = [Fraction(text) for text in NOISY]
        # The point estimate keeps the order of the noisy counts and clips the one below zero.
        ordered = sorted(keys, key=lambda key: noisy[keys.index(key)], reverse=True)
        assert [shares[key] for key in ordered] == sorted(shares.values(), reverse=True)
        assert shares[keys[-1]] == 0
        assert abs(shares[keys[0]] - noisy[0] / sum(noisy)) < Fraction(1, 50)


def test_a_whole_number_key_counted_over_levels_that_are_no_keys_picks_uniformly(
    tmp_path: Path,
) -> None:
    document = profile_document(NUMBER_KEYS)
    statistic = document["tables"]["lease"]["columns"]["plant_id"]["statistics"][0]
    statistic["levels"] = [str(number) for number in range(11, 11 + len(COUNTS))]
    authored = Authored(tmp_path, document, "INTEGER")
    assert "levels" not in authored.key
    assert "uniformly" in authored.unused()[_STATISTIC]


def test_a_whole_number_key_with_no_counts_picks_uniformly(tmp_path: Path) -> None:
    document = profile_document(NUMBER_KEYS)
    del document["tables"]["lease"]["columns"]["plant_id"]["statistics"]
    authored = Authored(tmp_path, document, "INTEGER")
    assert "levels" not in authored.key
    assert "bins" not in authored.key


@pytest.mark.slow
@pytest.mark.parametrize("key_type", sorted(KEYS))
def test_every_generated_plant_is_a_catalogue_key_drawn_by_its_counts(
    tmp_path: Path, key_type: str
) -> None:
    keys = KEYS[key_type]
    authored = Authored(tmp_path, withheld_document(keys), key_type)
    drawn = collections.Counter(str(value) for value in authored.drawn())
    assert set(drawn) <= set(keys)
    assert sum(drawn.values()) == LEASES
    # Drawn by the counts: the common plants hold far more leases than a uniform pick would give.
    assert drawn[keys[0]] > 2 * LEASES // len(keys)
    assert drawn[keys[0]] > drawn[keys[4]]


@pytest.mark.slow
def test_a_noisy_release_runs_and_passes_its_own_profile(tmp_path: Path) -> None:
    authored = Authored(tmp_path, noisy_document(NUMBER_KEYS), "INTEGER")
    drawn = collections.Counter(str(value) for value in authored.drawn())
    assert set(drawn) <= set(NUMBER_KEYS)
    assert drawn[NUMBER_KEYS[0]] > drawn[NUMBER_KEYS[4]]


FAMILIES = ["Fabaceae", "Fabaceae", "Cucurbitaceae", "Cucurbitaceae"] * 2


def test_a_column_is_drawn_given_the_family_its_whole_number_key_names(tmp_path: Path) -> None:
    """The bed of a lease follows the family of its plant, read through the whole-number key."""
    document = profile_document(NUMBER_KEYS)
    rows = document["references"]["plant"]["rows"]
    for row, family in zip(rows, FAMILIES, strict=True):
        row[2] = family
    per_family: Dict[str, int] = {}
    for family, count in zip(FAMILIES, COUNTS, strict=True):
        per_family[family] = per_family.get(family, 0) + count
    groups: List[Dict[str, Any]] = [
        {
            "group": family,
            "k": total,
            "levelCounts": [total // 3, total - total // 3],
            "status": "F",
        }
        for family, total in sorted(per_family.items())
    ]
    raised = sum(group["levelCounts"][0] for group in groups)
    grouped = _histogram(["raised", "sunken"], [], LEASES)
    grouped["groupByLink"] = {
        "parent": {"table": "plant", "columns": ["plant_id"]},
        "columns": ["plant_id"],
        "column": "family",
    }
    grouped["groups"] = groups
    document["tables"]["lease"]["columns"]["bed"] = {
        "domain": "category",
        "statistics": [
            _histogram(["raised", "sunken"], [raised, LEASES - raised], LEASES),
            grouped,
        ],
    }
    text = contract_text("INTEGER").replace(
        "        - { name: plant_id, type: INTEGER, required: true }\n    semantics:\n"
        "      entities:\n        - { name: lease",
        "        - { name: plant_id, type: INTEGER, required: true }\n"
        "        - { name: bed, type: STRING, required: true }\n    semantics:\n"
        "      entities:\n        - { name: lease",
    )
    assert "name: bed" in text
    authored = Authored(tmp_path, document, "INTEGER", contract=text)
    bed = authored.block["emits"]["lease"]["fidelity"]["columns"]["bed"]
    assert bed["given"] == "grows.family"
    assert sorted(bed["levelWeightsGiven"]) == sorted(per_family)
    assert "/tables/lease/columns/bed/statistics/1" not in authored.unused()


def test_a_whole_number_key_counted_outside_its_contract_range_keeps_its_plan(
    tmp_path: Path,
) -> None:
    """Levels the contract's range rule rules out are never declared: the key keeps its old plan."""
    text = contract_text("INTEGER").replace(
        "        - { name: plant_id, type: INTEGER, required: true }\n    semantics:\n"
        "      entities:\n        - { name: lease",
        "        - name: plant_id\n          type: INTEGER\n          required: true\n"
        "          validationRules:\n"
        "            - { type: range, constraint: 'between 3 and 8' }\n"
        "    semantics:\n      entities:\n        - { name: lease",
    )
    assert "between 3 and 8" in text
    authored = Authored(tmp_path, profile_document(NUMBER_KEYS), "INTEGER", contract=text)
    assert "levels" not in authored.key
    assert "outside the range the contract declares" in authored.unused()[_STATISTIC]


def test_a_key_in_no_canonical_decimal_text_is_named_by_the_catalogue_check(
    tmp_path: Path,
) -> None:
    """A published key such as ``1e1`` is refused by the catalogue's own check, with its reason."""
    keys = ["1e1", "2e1", "3e1"]
    document = profile_document(keys)
    statistic = document["tables"]["lease"]["columns"]["plant_id"]["statistics"][0]
    statistic["groups"][0]["levelCounts"] = [300, 200, 100]
    statistic["groups"][0]["k"] = 600
    text = contract_text("INTEGER").replace(
        "        - { name: plant_id, type: INTEGER, required: true }\n    semantics:\n"
        "      entities:\n        - { name: lease",
        "        - name: plant_id\n          type: INTEGER\n          required: true\n"
        "          validationRules:\n"
        "            - { type: range, constraint: 'between 1 and 100' }\n"
        "    semantics:\n      entities:\n        - { name: lease",
    )
    (tmp_path / "profile.json").write_text(json.dumps(document), encoding="utf-8")
    (tmp_path / "garden.fluid.yml").write_text(text, encoding="utf-8")
    result = run_init(
        str(tmp_path / "bundle"),
        contract=str(tmp_path / "garden.fluid.yml"),
        profile=str(tmp_path / "profile.json"),
    )
    assert result.exit_code == 1
    assert "FLX-3403" in result.stderr
    assert "canonical decimal text" in result.stderr


def test_a_statistic_grouped_by_the_whole_number_key_names_it_a_foreign_key(
    tmp_path: Path,
) -> None:
    """The reason a statistic grouped by the key is passed over reads as it does for a text key."""
    reasons = {}
    for key_type in sorted(KEYS):
        document = profile_document(KEYS[key_type])
        grouped = _histogram(["raised", "sunken"], [], LEASES)
        grouped["groupBy"] = "plant_id"
        grouped["groups"] = [
            {
                "group": key,
                "k": count,
                "levelCounts": [count // 2, count - count // 2],
                "status": "F",
            }
            for key, count in zip(KEYS[key_type], COUNTS, strict=True)
        ]
        raised = sum(count // 2 for count in COUNTS)
        document["tables"]["lease"]["columns"]["bed"] = {
            "domain": "category",
            "statistics": [
                _histogram(["raised", "sunken"], [raised, LEASES - raised], LEASES),
                grouped,
            ],
        }
        text = contract_text(key_type).replace(
            f"        - {{ name: plant_id, type: {key_type}, required: true }}\n    semantics:\n"
            "      entities:\n        - { name: lease",
            f"        - {{ name: plant_id, type: {key_type}, required: true }}\n"
            "        - { name: bed, type: STRING, required: true }\n    semantics:\n"
            "      entities:\n        - { name: lease",
        )
        assert "name: bed" in text
        (tmp_path / key_type).mkdir()
        authored = Authored(tmp_path / key_type, document, key_type, contract=text)
        reasons[key_type] = authored.unused()["/tables/lease/columns/bed/statistics/1"]
    assert reasons["INTEGER"] == reasons["STRING"]
    assert "is a foreign key" in reasons["INTEGER"]
