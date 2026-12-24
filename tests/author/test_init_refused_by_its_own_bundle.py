# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` writes a bundle where the plan refused the first one it wrote, and says what gave way.

Pinned here, through ``run_init`` and the plan (ADR 0017, ADR 0024):

* the date that says which version of a history a row reads (``asOf``) is not also drawn within the
  lifetime of that version, and the refusal of a contract's rule with no such date names the rule;
* the column of the contract's ``lifecycle.endMarker`` takes part in no pair, so the history ends on it;
* beside a history file, a column counted by a tracked column of a linked table, and a noisy clique
  that holds a tracked column, are left out;
* a duration that leaves the calendar is refused with a code.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest
import yaml

from flux_engine.cli._init import run_init
from flux_engine.generator.dates import KIND_DATE, KIND_TIMESTAMP
from flux_engine.stages.pipeline import _day_text
from flux_engine.stages.run import run
from flux_engine.stages.validate import validate

from . import test_history_date_pairs as dated
from . import test_init_declared_lifecycle as lifecycle
from . import test_init_history_file as declared
from .test_history_init import _levels, _states, _transitions

pytestmark = pytest.mark.integration

#: The first profile format that holds a clique.
SCHEMA_1_4 = "https://agenticstiger.github.io/flux/engine/spec/profile/1-4-0/FluxProfile.json"


def _verified(tmp_path: Path, name: str = "tiers.profile.json") -> None:
    outcome = run(
        tmp_path / "bundle",
        state_dir=tmp_path / "run",
        profile=tmp_path / name,
        verify=True,
    )
    assert outcome.success, outcome.stderr


class TestADateThatPicksTheVersion:
    """A visit names a pass, whose versions differ, and the contract dates a visit by ``visited_on``."""

    def _contract(self, **members: Any) -> str:
        contract = yaml.safe_load(dated.BY_PASS)
        (visit,) = [expose for expose in contract["exposes"] if expose["exposeId"] == "visit"]
        visit["semantics"]["dimensions"] = [{"name": "visited_on", "type": "time"}]
        visit["semantics"]["defaultAggTimeDimension"] = "visited_on"
        visit["contract"].update(members)
        return yaml.safe_dump(contract, sort_keys=False)

    @pytest.mark.parametrize(
        "members", [{}, {"invariants": [{"id": "stated", "check": "tier.tier <> 'none'"}]}]
    )
    def test_the_history_and_the_asof_entry_stay_and_the_pair_is_unused(
        self, tmp_path: Path, members: Dict[str, Any]
    ) -> None:
        result = dated._init(tmp_path, dated._by_pass(), self._contract(**members))
        assert result.exit_code == 0, result.stderr
        block = dated._block(tmp_path)
        assert [entry["emit"] for entry in block["history"]] == ["tier_version"]
        assert block["asOf"] == [{"emit": "visit", "relationship": "tier", "date": "visited_on"}]
        assert "within" not in block
        reasons = dated._reasons(tmp_path, "/relationships/0/dates/0")
        assert reasons and all("which version of the parent a row reads" in why for why in reasons)
        _verified(tmp_path)

    def test_the_asof_entry_of_a_history_file_keeps_its_date_too(self, tmp_path: Path) -> None:
        path = dated._history_file(tmp_path)
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        del document["history"][0]["activation"]
        document["asOf"] = [{"emit": "visit", "relationship": "tier", "date": "visited_on"}]
        path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
        result = dated._init(tmp_path, dated._by_pass(), dated.BY_PASS, path)
        assert result.exit_code == 0, result.stderr
        assert "within" not in dated._block(tmp_path)

    @pytest.mark.parametrize(
        "entry",
        [
            {"emit": "visit", "relationship": "tier", "date": ["visited_on"]},
            {"emit": "visit", "relationship": {"name": "tier"}, "date": "visited_on"},
        ],
    )
    def test_an_asof_entry_the_file_spells_wrongly_is_the_plans_to_refuse(
        self, tmp_path: Path, entry: Dict[str, Any]
    ) -> None:
        path = dated._history_file(tmp_path)
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        document["asOf"] = [entry]
        path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
        result = dated._init(tmp_path, dated._by_pass(), dated.BY_PASS, path)
        assert result.exit_code == 1
        assert "asOf[0]" in result.stderr and "is a non-empty string" in result.stderr

    @pytest.mark.parametrize("column", ["tier_name"])
    def test_a_derive_with_no_time_column_names_the_rule_and_the_way_out(
        self, tmp_path: Path, column: str
    ) -> None:
        contract = yaml.safe_load(dated.BY_PASS)
        (visit,) = [expose for expose in contract["exposes"] if expose["exposeId"] == "visit"]
        visit["contract"]["schema"].append({"name": column, "type": "STRING", "required": False})
        visit["contract"]["invariants"] = [{"id": "stated", "derive": column, "expr": "tier.tier"}]
        result = dated._init(tmp_path, dated._by_pass(), yaml.safe_dump(contract, sort_keys=False))
        assert result.exit_code == 1
        assert "FLX-6106" in result.stderr and "rule 'stated' of 'visit'" in result.stderr
        assert "column of 'visit' as semantics.defaultAggTimeDimension" in result.stderr


def _marked(*, status_by_tier: bool = False, tier_by_status: bool = False) -> Dict[str, Any]:
    """The gym's profile, whose status never moves but to its end, with a pair of status and tier."""
    profile = lifecycle._gym_profile(moving=False)
    table = profile["tables"]["tier_version"]
    if status_by_tier:
        table["columns"]["status"]["statistics"].append(
            _transitions(
                "tier",
                lifecycle.STATUS,
                {"basic": [700, 250, 50], "plus": [300, 250, 50], "pro": [100, 100, 50]},
            )
        )
    if tier_by_status:
        table["columns"]["tier"]["statistics"].append(
            _transitions(
                "status",
                ["basic", "plus", "pro"],
                {"ACTIVE": [700, 300, 100], "ENDED": [250, 250, 100], "PAUSED": [50, 50, 50]},
            )
        )
    return profile


MARKER = {"endMarker": {"column": "status", "value": "ENDED"}}


class TestTheEndMarkerTakesPartInNoPair:
    @pytest.mark.parametrize("pair", ["status_by_tier", "tier_by_status"])
    def test_the_history_ends_on_the_marker(self, tmp_path: Path, pair: str) -> None:
        profile = _marked(**{pair: True})
        result = dated._init(tmp_path, profile, lifecycle._lifecycle(**MARKER))
        assert result.exit_code == 0, result.stderr
        entry = lifecycle._entry(tmp_path)
        assert entry is not None
        end = entry["end"]
        assert (end["mode"], end["column"], end["value"]) == ("finalVersion", "status", "ENDED")
        columns = dated._block(tmp_path)["emits"]["tier_version"]["fidelity"]["columns"]
        assert "given" not in columns["status"] and columns["tier"].get("given") != "status"
        column = "status" if pair == "status_by_tier" else "tier"
        state = _states(result)[f"/tables/tier_version/columns/{column}/statistics/1"]
        assert state["state"] == "unused" and "lifecycle.endMarker" in state["note"]
        _verified(tmp_path)

    @pytest.mark.parametrize("pair", ["status_by_tier", "tier_by_status"])
    def test_a_marker_the_history_cannot_end_on_leaves_the_bundle_as_it_was(
        self, tmp_path: Path, pair: str
    ) -> None:
        """The value is no level of the column, with the pair or without it."""
        profile = _marked(**{pair: True})
        found: List[Dict[str, Any]] = []
        unknown = {"endMarker": {"column": "status", "value": "GONE"}}
        for name, contract in (("no", lifecycle.GYM), ("unknown", lifecycle._lifecycle(**unknown))):
            (tmp_path / name).mkdir()
            result = dated._init(tmp_path / name, profile, contract)
            assert result.exit_code == 0, result.stderr
            block = dated._block(tmp_path / name)
            found.append({key: block[key] for key in ("emits", "history", "unused")})
        assert found[0] == found[1]

    @pytest.mark.parametrize("window", [None, ("2024-01-01", "2026-01-01")])
    def test_a_history_the_plan_refuses_leaves_the_pairs_as_they_were(
        self, tmp_path: Path, window: Optional[Tuple[str, str]]
    ) -> None:
        """The natural entity is a foreign key too, so the history goes, and nothing ends on the marker."""
        profile = _marked(tier_by_status=True)
        profile["tables"]["tier_version"]["history"]["entity"] = ["member_id"]
        found: List[Dict[str, Any]] = []
        for name, text in (("no", lifecycle.GYM), ("marker", lifecycle._lifecycle(**MARKER))):
            contract = yaml.safe_load(text)
            (versions,) = [e for e in contract["exposes"] if e["exposeId"] == "tier_version"]
            for entity in versions["semantics"]["entities"]:
                if entity["type"] == "natural":
                    entity["expr"] = "member_id"
            folder = tmp_path / name
            folder.mkdir()
            (folder / "c.fluid.yml").write_text(yaml.safe_dump(contract, sort_keys=False), "utf-8")
            (folder / "p.json").write_text(json.dumps(profile), encoding="utf-8")
            result = run_init(
                str(folder / "bundle"),
                contract=str(folder / "c.fluid.yml"),
                profile=str(folder / "p.json"),
                window=window,
            )
            assert result.exit_code == 0, result.stderr
            block = dated._block(folder)
            assert "history" not in block
            found.append({key: block[key] for key in ("emits", "unused")})
        assert found[0] == found[1]
        columns = found[1]["emits"]["tier_version"]["fidelity"]["columns"]
        assert columns["tier"]["given"] == "status"


class TestBesideAHistoryFile:
    def test_a_column_counted_by_a_tracked_column_of_the_linked_table_keeps_its_own_draw(
        self, tmp_path: Path
    ) -> None:
        contract, profile = self._mood_by_tier()
        result = dated._init(tmp_path, profile, contract, self._tracks_tier(tmp_path))
        assert result.exit_code == 0, result.stderr
        columns = dated._block(tmp_path)["emits"]["visit"]["fidelity"]["columns"]
        assert "given" not in columns["mood"]
        state = _states(result)["/tables/visit/columns/mood/statistics/1"]
        assert state["state"] == "unused" and "tier" in state["note"]
        _verified(tmp_path)

    def _tracks_tier(self, tmp_path: Path) -> Path:
        path = dated._history_file(tmp_path)
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        document["history"][0]["tracked"] = copy.deepcopy(
            declared.HISTORY_FILE["history"][0]["tracked"]
        )
        path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
        return path

    def _mood_by_tier(self) -> Tuple[str, Dict[str, Any]]:
        contract = dated.BY_PASS.replace(
            "        - { name: visited_on, type: DATE, required: false }\n",
            "        - { name: visited_on, type: DATE, required: false }\n"
            "        - { name: mood, type: STRING, required: true }\n",
        )
        profile = dated._by_pass()
        del profile["tables"]["tier_version"]["history"]
        by_tier = _transitions(
            "tier", ["fine", "flat"], {"basic": [1200, 300], "plus": [300, 700], "pro": [100, 400]}
        )
        del by_tier["groupBy"]
        by_tier["groupByLink"] = {
            "parent": {"table": "tier_version", "columns": ["pass_id"]},
            "columns": ["pass_id"],
            "column": "tier",
        }
        profile["tables"]["visit"]["columns"]["mood"] = {
            "domain": "category",
            "statistics": [_levels(["fine", "flat"], [1600, 1400], 3000), by_tier],
        }
        return contract, profile

    @pytest.mark.parametrize("held", ["tier", "status"])
    def test_a_noisy_clique_that_holds_a_column_the_file_sets_is_left_out(
        self, tmp_path: Path, held: str
    ) -> None:
        """The file tracks ``tier`` and ends its entities on ``status``."""
        profile = declared._profile_for_status()
        profile["_schemaURL"] = SCHEMA_1_4
        table = profile["tables"]["plan_version"]
        levels, counts = {
            "tier": (["basic", "plus", "pro"], ["800.5", "350", "100", "199", "249.5", "151"]),
            "status": (declared.STATUS, ["1090.5", "10", "410", "339.5"]),
        }[held]
        table["cliques"] = [
            {
                "definition": "cliqueMarginal/1",
                "columns": ["channel", held],
                "levels": [["app", "web"], levels],
                "noisyCounts": counts,
                "noise": {
                    "mechanism": "discreteGaussian",
                    "scale": "2.24",
                    "privacyLoss": {"rho": "0.1"},
                },
            }
        ]
        table["cliqueSelection"] = {
            "method": "fixed",
            "producer": "https://example.invalid/profiler",
            "published": "measured",
        }
        profile["privacy"] = {
            "measure": "zeroConcentratedDP",
            "privacyLoss": {"rho": "0.1"},
            "privacyUnit": {"expose": "plan_version"},
            "publicStructure": True,
        }
        declared._inputs(tmp_path, profile)
        result = declared._declared(tmp_path)
        columns = declared._namespace(tmp_path)["emits"]["plan_version"]["fidelity"]["columns"]
        assert "given" not in columns[held] and "given" not in columns["channel"]
        unused = json.dumps(declared._namespace(tmp_path)["unused"])
        assert "/tables/plan_version/cliques/0" in unused
        why = {"tier": "the history file tracks tier", "status": "ends its entities on status"}
        assert why[held] in unused
        assert result.exit_code == 0


class TestADayPastTheCalendar:
    LAST = 2_932_896  # 9999-12-31 in days since 1970-01-01

    def test_the_last_day_is_spelled_and_the_one_after_it_is_named(self) -> None:
        assert _day_text(KIND_DATE, self.LAST) == "9999-12-31"
        assert _day_text(KIND_DATE, self.LAST + 1) == "a day after 9999-12-31"
        assert _day_text(KIND_DATE, -719_162) == "0001-01-01"
        assert _day_text(KIND_DATE, -719_163) == "a day before 0001-01-01"
        day = 86_400_000
        assert _day_text(KIND_TIMESTAMP, self.LAST * day) == "9999-12-31T00:00:00.000Z"
        assert _day_text(KIND_TIMESTAMP, (self.LAST + 1) * day) == "a day after 9999-12-31"

    def test_a_lifetime_that_can_only_end_after_it_is_refused_with_its_code(
        self, tmp_path: Path
    ) -> None:
        pair = dated._pair("enrolled_on", "renewed_on", dated.HOLDS)
        result = dated._init(tmp_path, dated._profile(pair))
        assert result.exit_code == 0, result.stderr
        path = tmp_path / "bundle" / "simulation.flux.yml"
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        document["spec"]["timeBounds"] = {
            "start": "2024-01-01T00:00:00.000Z",
            "end": "9999-12-31T23:59:59.999Z",
        }
        block = document["extensions"][dated.NAMESPACE]
        columns = block["emits"]["tier_version"]["fidelity"]["columns"]
        for name in ("enrolled_on", "renewed_on"):
            columns[name] = {"range": {"min": "2024-01-01", "max": "9999-12-31"}}
        (entry,) = block["lifetimes"]
        entry["duration"] = {"bins": ["1", "30"], "binWeights": ["1"], "closed": "lower"}
        entry["endPastWindow"] = "kept"
        path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
        refused = validate(tmp_path / "bundle")
        assert refused.exit_code == 1 and refused.error_code == "FLX-6204", refused.stderr
        assert "ends no sooner than a day after 9999-12-31" in str(refused.stderr)
