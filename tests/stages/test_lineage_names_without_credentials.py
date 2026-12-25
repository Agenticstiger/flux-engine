# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A run whose contract binds a location with a credential keeps it out of lineage and the record.

The dataset an expose is written to is named in every lineage event ``apply`` writes and in
``column-provenance.json``, which ``plan`` binds by its digest. A binding location such as
``postgresql://user:password@host:5432/db/table`` names the dataset ``postgresql://host:5432``,
and the plan says so with ``lineageNames: "withoutCredentials"``, which the plan digest covers. A
plan whose locations hold no credential writes no key and keeps its bytes. A plan recorded before
holds no key and rebuilds its record as it was made, so ``replay --assert-digest`` keeps passing;
its run's lineage events carry no credential either way.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

import pytest
import yaml

from flux_engine.core.errors import FluxError
from flux_engine.stages.apply import load_recorded_plan
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.replay import replay

from ._fleet import CONTRACT, DEPOT, bundle, expose, plan_module, repin, run_bundle
from ._same_run import plan_naming
from .test_declared_range_replay import recorded_digest

pytestmark = pytest.mark.integration

KEY = "lineageNames"
SECRET = "yard-secret"
LOCATION = f"postgresql://depot-manager:{SECRET}@db.fleet.test:5432/fleet/depot"


def _bound(tmp_path: Path, location: str = LOCATION) -> Path:
    """The fleet bundle with the depot expose bound to *location*."""
    target = bundle(tmp_path)
    contract = yaml.safe_load((target / CONTRACT).read_text("utf-8"))
    expose(contract, DEPOT)["binding"]["location"] = {"uri": location}
    repin(target, contract)
    return target


def _depot_dataset(layout: RunLayout) -> Mapping[str, Any]:
    record = json.loads(layout.column_provenance_path.read_text("utf-8"))
    return next(entry["dataset"] for entry in record["exposes"] if entry["exposeId"] == DEPOT)


def test_a_run_keeps_the_credential_out_of_lineage_and_the_provenance_record(
    tmp_path: Path,
) -> None:
    layout = run_bundle(_bound(tmp_path), tmp_path / "state")
    assert load_recorded_plan(layout)[KEY] == "withoutCredentials"
    assert _depot_dataset(layout) == {
        "namespace": "postgresql://db.fleet.test:5432",
        "name": "fleet/depot",
    }
    lineage = layout.lineage_path.read_text("utf-8")
    assert "postgresql://db.fleet.test:5432" in lineage
    for text in (lineage, layout.column_provenance_path.read_text("utf-8")):
        assert SECRET not in text
        assert "depot-manager" not in text


def test_a_plan_whose_locations_hold_no_credential_writes_no_key(tmp_path: Path) -> None:
    layout = run_bundle(
        _bound(tmp_path, "postgresql://db.fleet.test:5432/fleet/depot"), tmp_path / "s"
    )
    assert KEY not in load_recorded_plan(layout)
    assert _depot_dataset(layout) == {
        "namespace": "postgresql://db.fleet.test:5432",
        "name": "fleet/depot",
    }


@pytest.mark.parametrize(
    ("location", "dataset"),
    [
        (
            "s3://fleet-store/depot/date_key=20260101/",
            {"namespace": "s3://fleet-store", "name": "depot/date_key=20260101/"},
        ),
    ],
)
def test_a_plan_whose_location_only_looks_like_a_credential_keeps_its_bytes(
    tmp_path: Path, location: str, dataset: Mapping[str, Any]
) -> None:
    """A partition folder is named as written, and the plan holds no key."""
    layout = run_bundle(_bound(tmp_path, location), tmp_path / "s")
    assert KEY not in load_recorded_plan(layout)
    assert _depot_dataset(layout) == dataset


def _replays_its_own_bytes(target: Path, state: Path, layout: RunLayout) -> None:
    """``replay --assert-digest`` passes at one and four jobs, keeps the record and leaves out the secret."""
    digest = recorded_digest(state, layout.run_id)
    record = layout.column_provenance_path.read_bytes()
    for jobs in (1, 4):
        replayed = replay(
            target, run_id=layout.run_id, assert_digest=digest, state_dir=state, jobs=jobs
        )
        assert replayed.success, replayed.stderr
        assert layout.column_provenance_path.read_bytes() == record
        assert SECRET not in layout.lineage_path.read_text("utf-8")


def test_a_new_plan_replays_its_own_bytes_at_one_and_four_jobs(tmp_path: Path) -> None:
    target = _bound(tmp_path)
    state = tmp_path / "state"
    _replays_its_own_bytes(target, state, run_bundle(target, state))


def test_a_plan_recorded_before_replays_its_own_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _bound(tmp_path)
    state = tmp_path / "state"
    named = plan_module.dataset_for_expose

    def as_before(contract: Mapping[str, Any], expose_id: str, **_: Any) -> Any:
        return named(contract, expose_id, with_credentials=True)

    # As engine 0.16.0 made it: the record names the dataset as its location is written, and the
    # plan holds no key.
    with monkeypatch.context() as patched:
        patched.setattr(plan_module, "dataset_for_expose", as_before)
        layout = run_bundle(target, state)
    assert KEY not in load_recorded_plan(layout)
    assert SECRET in _depot_dataset(layout)["namespace"]
    _replays_its_own_bytes(target, state, layout)


def test_a_plan_with_a_lineage_names_value_this_engine_does_not_know_is_refused(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state"
    layout = run_bundle(_bound(tmp_path), state)
    moved = plan_naming(state, layout, KEY, "tomorrow")
    with pytest.raises(FluxError, match=f"FLX-2102.*{KEY}"):
        load_recorded_plan(moved)


ENCODED = f"/fleet/depot-manager%3A{SECRET}%40db.fleet.test/depot"
OTHER = "vehicle_version"


def _bound_twice(tmp_path: Path) -> Path:
    """The fleet bundle with a written credential in one location and an encoded one in another."""
    target = _bound(tmp_path)
    contract = yaml.safe_load((target / CONTRACT).read_text("utf-8"))
    expose(contract, OTHER)["binding"]["location"] = {"uri": ENCODED}
    repin(target, contract)
    return target


def test_a_credential_only_the_decoded_location_shows_is_kept_out_and_named_in_the_plan(
    tmp_path: Path,
) -> None:
    target, state = _bound(tmp_path, ENCODED), tmp_path / "state"
    layout = run_bundle(target, state)
    assert load_recorded_plan(layout)[KEY] == "withoutEncodedCredentials"
    assert _depot_dataset(layout) == {"namespace": "flux", "name": DEPOT}
    for path in (layout.lineage_path, layout.column_provenance_path):
        assert SECRET not in path.read_text("utf-8")
    _replays_its_own_bytes(target, state, layout)


@pytest.mark.parametrize("value", [None, "withoutCredentials"])
def test_a_plan_recorded_before_the_decoding_replays_its_own_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: Any
) -> None:
    """With no key, and with the earlier value, the record is rebuilt without the decoding."""
    target = _bound(tmp_path, ENCODED) if value is None else _bound_twice(tmp_path)
    state = tmp_path / "state"
    named = plan_module.dataset_for_expose

    def as_before(contract: Mapping[str, Any], expose_id: str, **options: Any) -> Any:
        return named(contract, expose_id, **{**options, "decoded": False})

    with monkeypatch.context() as patched:
        patched.setattr(plan_module, "dataset_for_expose", as_before)
        layout = run_bundle(target, state)
    assert load_recorded_plan(layout).get(KEY) == value
    assert SECRET in layout.column_provenance_path.read_text("utf-8")
    _replays_its_own_bytes(target, state, layout)


def test_a_plan_with_both_kinds_names_the_later_value(tmp_path: Path) -> None:
    target, state = _bound_twice(tmp_path), tmp_path / "state"
    layout = run_bundle(target, state)
    assert load_recorded_plan(layout)[KEY] == "withoutEncodedCredentials"
    assert SECRET not in layout.column_provenance_path.read_text("utf-8")
    _replays_its_own_bytes(target, state, layout)


TOKEN = "npm" + "_AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
WITH_TOKEN = f"s3://fleet-store/{TOKEN}/depot"


def test_a_service_token_in_a_location_is_kept_out_and_named_in_the_plan(tmp_path: Path) -> None:
    target, state = _bound(tmp_path, WITH_TOKEN), tmp_path / "state"
    layout = run_bundle(target, state)
    assert load_recorded_plan(layout)[KEY] == "withoutCredentials3"
    assert _depot_dataset(layout) == {"namespace": "flux", "name": DEPOT}
    for path in (layout.lineage_path, layout.column_provenance_path):
        assert TOKEN not in path.read_text("utf-8")
    _replays_its_own_bytes(target, state, layout)


@pytest.mark.parametrize(
    ("other", "value"),
    [(None, None), (LOCATION, "withoutCredentials"), (ENCODED, "withoutEncodedCredentials")],
)
def test_a_plan_recorded_before_the_service_tokens_replays_its_own_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, other: Any, value: Any
) -> None:
    """With no key and with either earlier value, the record names the location as it did."""
    target, state = _bound(tmp_path, WITH_TOKEN), tmp_path / "state"
    if other is not None:
        contract = yaml.safe_load((target / CONTRACT).read_text("utf-8"))
        expose(contract, OTHER)["binding"]["location"] = {"uri": other}
        repin(target, contract)
    named = plan_module.dataset_for_expose

    def as_before(contract: Mapping[str, Any], expose_id: str, **options: Any) -> Any:
        return named(contract, expose_id, **{**options, "service_tokens": False})

    with monkeypatch.context() as patched:
        patched.setattr(plan_module, "dataset_for_expose", as_before)
        layout = run_bundle(target, state)
    assert load_recorded_plan(layout).get(KEY) == value
    assert _depot_dataset(layout) == {"namespace": "s3://fleet-store", "name": f"{TOKEN}/depot"}
    _replays_its_own_bytes(target, state, layout)
    # The run's lineage events follow the rules of this engine.
    assert TOKEN not in layout.lineage_path.read_text("utf-8")


def test_a_token_only_the_decoded_location_shows_takes_the_later_value(tmp_path: Path) -> None:
    """The name changes by the decoding and by the new shape at once."""
    encoded = "%6E" + TOKEN[1:]  # its first letter, percent-encoded
    target, state = _bound(tmp_path, f"/fleet/{encoded}/depot"), tmp_path / "state"
    layout = run_bundle(target, state)
    assert load_recorded_plan(layout)[KEY] == "withoutCredentials3"
    assert _depot_dataset(layout) == {"namespace": "flux", "name": DEPOT}
    for path in (layout.lineage_path, layout.column_provenance_path):
        assert encoded not in path.read_text("utf-8")
    _replays_its_own_bytes(target, state, layout)


@pytest.mark.parametrize("token_first", [True, False])
def test_a_plan_with_every_kind_names_the_last_value(tmp_path: Path, token_first: bool) -> None:
    target, state = _bound(tmp_path, WITH_TOKEN if token_first else ENCODED), tmp_path / "state"
    contract = yaml.safe_load((target / CONTRACT).read_text("utf-8"))
    other = ENCODED if token_first else WITH_TOKEN
    expose(contract, OTHER)["binding"]["location"] = {"uri": other}
    repin(target, contract)
    layout = run_bundle(target, state)
    assert load_recorded_plan(layout)[KEY] == "withoutCredentials3"
    text = layout.column_provenance_path.read_text("utf-8")
    assert TOKEN not in text and SECRET not in text
    _replays_its_own_bytes(target, state, layout)


@pytest.mark.parametrize(
    ("location", "value", "dataset"),
    [
        # The encoded ``@`` alone names the expose by its id, so the rules before the tokens give this name.
        (f"s3://fleet-store/{TOKEN}/month%40end", "withoutEncodedCredentials", None),
        # The written ``@`` alone does, so the first rules give it.
        (f"s3://fleet-store/{TOKEN}/month@end", "withoutCredentials", None),
        (
            f"abfss://{'dapi' + '0123456789abcdef' * 2}@lake.dfs.core.windows.net/depot",
            "withoutCredentials3",
            {"namespace": "abfss://lake.dfs.core.windows.net", "name": "depot"},
        ),
    ],
)
def test_the_value_is_the_first_whose_rules_give_the_name(
    tmp_path: Path, location: str, value: str, dataset: Any
) -> None:
    """More than one rule can leave a location's token out, and the record is rebuilt with the value's own."""
    target, state = _bound(tmp_path, location), tmp_path / "state"
    layout = run_bundle(target, state)
    assert load_recorded_plan(layout)[KEY] == value
    assert _depot_dataset(layout) == (dataset or {"namespace": "flux", "name": DEPOT})
    _replays_its_own_bytes(target, state, layout)
