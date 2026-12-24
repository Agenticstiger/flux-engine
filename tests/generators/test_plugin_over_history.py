# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A table a history lays out, or one made from a history, takes no generator plugin (ADR 0032 section 5).

A history sets the dates of its versions, tracks the columns that change and carries every other one,
the same value on each version of an entity (ADR 0017 section 6). A plugin generates every column that
is no key, no foreign key and no identifier, so its values took their place: two versions of one
entity held on one day, and a carried column differed between them. ``verify`` counts a history's own
lines only for a table with a ``fidelity`` block and never compares a carried column, so it could pass
such a run.

A snapshot, an events or a periods table takes its rows from a history (ADR 0027). The plugin's values
were never used on a snapshot, whose plan still recorded the plugin, and ``plan`` stopped at the first
row of the other two where ``validate`` passed them.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest
import yaml

from flux_engine.core.digest import digest_of_contract
from flux_engine.stages.apply import apply
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.plan import plan
from flux_engine.stages.replay import replay
from flux_engine.stages.validate import validate
from flux_engine.stages.verify import verify
from tests.stages.test_rules_into_history_columns import _unrefused

from .conftest import GENERATING_PLUGIN, NAMESPACE, make_distribution

pytestmark = pytest.mark.integration

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "history-chain"
#: The same bundle, whose last three tables are made from the history.
PROJECTIONS = FIXTURE.parent / "history-projections"
VERSIONS = "subscription_version"
#: The test plugin, which makes no DATE, with a day of 2023 for each.
DATED_PLUGIN = GENERATING_PLUGIN.replace(
    '        if column.type == "INT":',
    '        if column.type == "DATE":\n'
    '            return "2023-%02d-%02d" % (1 + word % 12, 1 + word % 28)\n'
    '        if column.type == "INT":',
)

Exposes = Dict[str, Dict[str, Any]]
Edit = Callable[[Exposes, Dict[str, Any]], None]


@pytest.fixture
def dated(site: Path) -> Path:
    """The test plugin that makes dates, installed."""
    make_distribution(site, plugin_source=DATED_PLUGIN)
    return site


def _bundle(
    root: Path, expose: Optional[str], edit: Optional[Edit] = None, *, fixture: Path = FIXTURE
) -> Path:
    """The subscriptions bundle, *expose* made by the test plugin, with *edit* applied to it."""
    bundle = root / "bundle"
    shutil.copytree(fixture, bundle)
    contract = yaml.safe_load((bundle / "subscriptions.fluid.yml").read_text(encoding="utf-8"))
    simulation = yaml.safe_load((bundle / "simulation.flux.yml").read_text(encoding="utf-8"))
    settings = simulation["extensions"][NAMESPACE]
    if expose is not None:
        settings["generators"] = {
            expose: {
                "plugin": "learned",
                "distribution": "fxgen-plugin",
                "version": "1.0",
                "grade": "P5",
                "reproducibility": "bytes",
            }
        }
    if edit is not None:
        edit({item["exposeId"]: item for item in contract["exposes"]}, settings)
    digest = digest_of_contract(contract, subject="the contract").value
    for emit in simulation["spec"]["emits"]:
        emit["provenance"] = {"contractDigest": digest}
    for name, document in (
        ("subscriptions.fluid.yml", contract),
        ("simulation.flux.yml", simulation),
    ):
        (bundle / name).write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return bundle


def _planned(bundle: Path, state: Path, site: Path) -> Any:
    return plan(bundle, state_dir=state, allow_generators=("learned",), generator_path=site)


def _refused(bundle: Path, state: Path, site: Path, *texts: str) -> None:
    """``validate`` and ``plan`` both refuse *bundle*, each with every one of *texts*; no run is made."""
    for result in (validate(bundle), _planned(bundle, state, site)):
        assert (result.exit_code, result.error_code) == (1, "FLX-3105"), result.stderr
        assert all(text in result.stderr for text in texts), result.stderr
    assert not list(state.glob("runs/*"))


def _tracked(exposes: Exposes, settings: Dict[str, Any]) -> None:
    moves = {"basic": {"pro": "1"}, "pro": {"team": "1"}, "team": {"basic": "1"}}
    settings["history"][0]["tracked"] = [{"column": "plan", "transitions": moves}]


def _without_fidelity(exposes: Exposes, settings: Dict[str, Any]) -> None:
    """The history sets every date of its table, so the table may do without a block."""
    settings["emits"][VERSIONS].pop("fidelity")
    settings["history"][0]["activation"] = "started_on"


def _dates_are_keys(exposes: Exposes, settings: Dict[str, Any]) -> None:
    """The engine derives both dates, and the plugin would generate the carried columns alone."""
    exposes[VERSIONS]["semantics"]["entities"] += [
        {"name": f"{column}_key", "type": "unique", "expr": column}
        for column in ("valid_from", "valid_to")
    ]


@pytest.mark.parametrize(
    ("edit", "named"),
    [
        (None, "'valid_from', 'valid_to', 'plan', 'status', 'started_on'"),
        (_tracked, "'valid_from', 'valid_to', 'plan', 'status', 'started_on'"),
        (_without_fidelity, "'valid_from', 'valid_to', 'plan', 'status', 'started_on'"),
        (_dates_are_keys, "'plan', 'status', 'started_on'"),
    ],
)
def test_validate_and_plan_refuse_a_plugin_on_a_table_with_a_history(
    dated: Path, tmp_path: Path, edit: Optional[Edit], named: str
) -> None:
    _refused(
        _bundle(tmp_path, VERSIONS, edit),
        tmp_path / "state",
        dated,
        f"emit {VERSIONS!r} is generated by a plugin and declares a history",
        f"replace the history's in {named}. Leave the plugin off a table that has a history",
    )


@pytest.mark.parametrize("fixture", [FIXTURE, PROJECTIONS])
@pytest.mark.parametrize("expose", ["customer", "invoice"])
def test_a_plugin_on_another_table_of_the_bundle_is_planned_as_before(
    dated: Path, tmp_path: Path, expose: str, fixture: Path
) -> None:
    bundle = _bundle(tmp_path, expose, fixture=fixture)
    result = _planned(bundle, tmp_path / "state", dated)
    assert validate(bundle).success and result.success, result.stderr


def test_a_plugin_on_the_table_without_its_history_is_planned_as_before(
    dated: Path, tmp_path: Path
) -> None:
    bundle = _bundle(tmp_path, VERSIONS, lambda exposes, settings: settings.pop("history"))
    result = _planned(bundle, tmp_path / "state", dated)
    assert validate(bundle).success and result.success, result.stderr


def _emits(state: Path, run_id: str) -> Path:
    return RunLayout.for_state_dir(state, run_id).receipt_path.parent / "emits"


def _chains(emits: Path) -> List[List[Dict[str, Any]]]:
    """The versions of each entity the run wrote, in the order they start."""
    contract = yaml.safe_load((FIXTURE / "subscriptions.fluid.yml").read_text(encoding="utf-8"))
    (declared,) = [item for item in contract["exposes"] if item["exposeId"] == VERSIONS]
    names = [column["name"] for column in declared["contract"]["schema"]]
    chains: Dict[Any, List[Dict[str, Any]]] = {}
    for line in (emits / f"{VERSIONS}.ndjson").read_text(encoding="utf-8").splitlines():
        row = dict(zip(names, json.loads(line), strict=True))
        chains.setdefault(row["subscription_id"], []).append(row)
    return [sorted(chain, key=lambda row: str(row["valid_from"])) for chain in chains.values()]


def _overlaps(emits: Path) -> int:
    """How many versions start before the one of their entity that came before them has ended."""
    return sum(
        later["valid_from"] < (earlier["valid_to"] or "9999-12-31")
        for chain in _chains(emits)
        for earlier, later in zip(chain, chain[1:], strict=False)
    )


def _differing(emits: Path, column: str) -> int:
    """How many entities hold more than one value of *column*."""
    return sum(len({row[column] for row in chain}) > 1 for chain in _chains(emits))


def test_the_history_alone_lays_out_versions_that_neither_overlap_nor_change_a_carried_column(
    tmp_path: Path,
) -> None:
    bundle, state = _bundle(tmp_path, None), tmp_path / "state"
    made = plan(bundle, state_dir=state)
    assert made.success, made.stderr
    run_id = str(made.artifacts["run_id"])
    assert apply(bundle, run_id=run_id, state_dir=state).success
    emits = _emits(state, run_id)
    assert _overlaps(emits) == _differing(emits, "status") == 0


def _applies_and_replays(bundle: Path, state: Path, run_id: str, site: Path) -> None:
    applied = apply(bundle, run_id=run_id, state_dir=state)
    assert applied.success, applied.stderr
    layout = RunLayout.for_state_dir(state, run_id)
    receipt = json.loads(layout.receipt_path.read_text(encoding="utf-8"))
    again = replay(
        bundle,
        run_id=run_id,
        assert_digest=receipt["runDigest"],
        state_dir=state,
        allow_generators=("learned",),
        generator_path=site,
    )
    assert again.success, again.stderr


def test_a_recorded_plan_that_holds_the_combination_applies_and_replays_as_it_was(
    dated: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle, state = _bundle(tmp_path, VERSIONS, _without_fidelity), tmp_path / "state"
    with monkeypatch.context() as patched:
        _unrefused(patched)
        made = _planned(bundle, state, dated)
    assert made.success, made.stderr
    run_id = str(made.artifacts["run_id"])
    _applies_and_replays(bundle, state, run_id, dated)
    emits = _emits(state, run_id)
    assert _overlaps(emits) > 0 and _differing(emits, "status") > 0, "what the refusal is for"
    checked = verify(bundle, run_id=run_id, state_dir=state)
    assert checked.success, "and verify says nothing of it: the table has no fidelity block"
    assert not _planned(bundle, tmp_path / "new", dated).success


@pytest.mark.parametrize(
    ("expose", "kind", "named"),
    [
        ("subscription_current", "snapshots", "'plan', 'status', 'started_on'"),
        ("subscription_change", "events", "'op', "),
        ("subscription_month", "periods", "'month', 'plan'"),
    ],
)
def test_validate_and_plan_refuse_a_plugin_on_a_table_made_from_a_history(
    dated: Path, tmp_path: Path, expose: str, kind: str, named: str
) -> None:
    _refused(
        _bundle(tmp_path, expose, fixture=PROJECTIONS),
        tmp_path / "state",
        dated,
        f"emit {expose!r} is generated by a plugin and made from the history {VERSIONS!r} ({kind})",
        f"plugin's values for {named}",
        "Leave the plugin off a table made from a history",
    )


def test_a_recorded_plan_with_a_plugin_on_a_snapshot_applies_and_replays_as_it_was(
    dated: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _bundle(tmp_path, "subscription_current", fixture=PROJECTIONS)
    state = tmp_path / "state"
    with monkeypatch.context() as patched:
        _unrefused(patched)
        made = _planned(bundle, state, dated)
    assert made.success, made.stderr
    _applies_and_replays(bundle, state, str(made.artifacts["run_id"]), dated)
    assert not _planned(bundle, tmp_path / "new", dated).success
