# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Text columns written by a pinned Faker, through validate, plan, apply, verify and replay.

``tests/fixtures/library-text`` lists a name and a street in two locales, an e-mail address that is
NULL on a fifth of the rows, and a loan's remark. The tests change its text, or that of the
subscriptions fixture, for the shapes it lacks.
"""

from __future__ import annotations

import re
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.core.kernels import KERNEL_V2
from flux_engine.evidence.provenance import render_provenance_section
from flux_engine.generator import text_cells
from flux_engine.stages import pipeline
from flux_engine.stages.apply import apply, load_recorded_plan
from flux_engine.stages.plan import plan
from flux_engine.stages.replay import replay
from flux_engine.stages.validate import validate
from flux_engine.stages.verify import verify

from ._fleet import run_bundle
from ._same_run import (
    assert_same_run_at_one_and_four_jobs,
    assert_shares_join_to_the_run,
    plan_naming,
)
from .test_conditional_links_run import _tables
from .test_declared_range_replay import recorded_digest
from .test_identifier_formats_run import (
    PROJECTIONS,
    Edit,
    _column,
    _edited,
    assert_h_moves_and_g_holds,
)

pytestmark = pytest.mark.integration

READERS = Path(__file__).resolve().parents[1] / "fixtures" / "library-text"
WORD = {"formatter": "word", "locales": {"en_GB": "1"}}
Tables = Dict[str, List[Dict[str, Any]]]


@pytest.fixture(scope="module")
def readers() -> Tables:
    return _tables(pipeline.execute(READERS, kernel=KERNEL_V2))


@pytest.fixture(scope="module")
def applied(tmp_path_factory: pytest.TempPathFactory) -> Any:
    state = tmp_path_factory.mktemp("readers") / ".flux"
    return state, run_bundle(READERS, state)


# --- what a run holds ---------------------------------------------------------------------------


def test_a_text_column_holds_text_and_a_null_only_where_it_declares_one(readers: Tables) -> None:
    names = [row["full_name"] for row in readers["reader"]]
    assert all(isinstance(name, str) and name.strip() for name in names)
    assert len(set(names)) > 280
    emails = [row["email"] for row in readers["reader"]]
    assert 40 < emails.count(None) < 80
    hosts = {email.rpartition("@")[2] for email in emails if email is not None}
    assert hosts <= {"example.com", "example.net", "example.org"}
    assert all(row["remark"].endswith(".") for row in readers["loan"])


def test_the_other_columns_are_the_ones_a_run_without_text_draws(
    readers: Tables, tmp_path: Path
) -> None:
    """A text cell draws on a path of its own, so a column beside it keeps every draw it had.

    The rows are compared by what does not read ``H``, which the text itself moves.
    """

    def _no_text_on_loans(space: Dict[str, Any]) -> None:
        space["text"]["columns"]["loan"] = {"remark": WORD}

    other = _tables(
        pipeline.execute(
            _edited(READERS, tmp_path / "b", simulation=_no_text_on_loans), kernel=KERNEL_V2
        )
    )
    assert [row["remark"] for row in other["loan"]] != [row["remark"] for row in readers["loan"]]
    assert [row["loan_id"] for row in other["loan"]] == [row["loan_id"] for row in readers["loan"]]


def test_four_jobs_write_what_one_job_writes() -> None:
    assert_same_run_at_one_and_four_jobs(READERS, kernel=KERNEL_V2, scale=Decimal(10))


@pytest.mark.parametrize("count", [2, 5])
def test_the_shards_join_into_the_run(tmp_path: Path, count: int) -> None:
    assert_shares_join_to_the_run(READERS, tmp_path, run_bundle, count, ("reader", "loan"))


@pytest.mark.parametrize("scale", ["0.5", "3"])
def test_a_scaled_run_draws_every_row(scale: str) -> None:
    tables = _tables(pipeline.execute(READERS, kernel=KERNEL_V2, scale=Decimal(scale)))
    assert len({row["full_name"] for row in tables["reader"]}) > 270 * float(scale)


def test_a_seed_moves_the_text(readers: Tables, tmp_path: Path) -> None:
    bundle = _edited(READERS, tmp_path / "seeded")
    path = bundle / "simulation.flux.yml"
    path.write_text(path.read_text(encoding="utf-8").replace("seed: 42", "seed: 43"), "utf-8")
    other = _tables(pipeline.execute(bundle, kernel=KERNEL_V2))
    same = sum(
        a["full_name"] == b["full_name"]
        for a, b in zip(other["reader"], readers["reader"], strict=True)
    )
    assert same < 5


def test_verify_and_replay_accept_the_run(applied: Any) -> None:
    state, layout = applied
    checked = verify(READERS, run_id=layout.run_id, state_dir=state)
    assert checked.success, checked.stderr
    again = replay(
        READERS,
        run_id=layout.run_id,
        assert_digest=recorded_digest(state, layout.run_id),
        state_dir=state,
        jobs=4,
    )
    assert again.success, again.stderr


def test_a_rule_reads_the_text_of_its_row(readers: Tables, tmp_path: Path) -> None:
    bundle = _edited(
        READERS,
        tmp_path / "b",
        lambda document: next(e for e in document["exposes"] if e["exposeId"] == "reader")[
            "contract"
        ]["schema"].append({"name": "label", "type": "STRING"}),
        _derives("label", "full_name || ', ' || street"),
    )
    rows = _tables(pipeline.execute(bundle, kernel=KERNEL_V2))["reader"]
    assert all(row["label"] == f"{row['full_name']}, {row['street']}" for row in rows)


# --- what the plan and the digests record ---------------------------------------------------------


def _without_text(space: Dict[str, Any]) -> None:
    space.pop("text")
    levels = {"levels": {"a": "0.5", "b": "0.5"}}
    space["emits"]["reader"]["fidelity"]["columns"].update(
        {name: dict(levels) for name in ("full_name", "street", "email")}
    )
    space["emits"]["loan"]["fidelity"]["columns"]["remark"] = dict(levels)


def test_the_plan_names_the_faker_and_the_table_only_when_it_has_text(
    applied: Any, tmp_path: Path
) -> None:
    _state, layout = applied
    recorded = load_recorded_plan(layout)
    assert recorded["text"] == {"faker": "40.54.0", "formatters": "text/1"}
    plain = _edited(READERS, tmp_path / "b", simulation=_without_text)
    assert "text" not in load_recorded_plan(run_bundle(plain, tmp_path / "c"))


def test_the_report_says_that_text_is_not_drawn_from_the_profile() -> None:
    reader, _loan = (emit.coverage for emit in pipeline.execute(READERS, kernel=KERNEL_V2).emits)
    section = render_provenance_section([reader])
    line = next(line for line in section.splitlines() if "`full_name`" in line)
    assert "name by Faker 40.54.0 (de_DE 0.3, en_GB 0.7)" in line
    assert "not drawn from the profile" in line
    assert "not drawn from the profile" not in section.replace(line, "").split("`visits`")[1]


@pytest.mark.parametrize(
    "named",
    [
        "text/1",
        {"faker": "40.54.0", "formatters": "text/2"},
        {"formatters": "text/1"},
        {"faker": "4" * 100_000, "formatters": "text/1"},
    ],
    ids=["no mapping", "another table", "no version", "a version without an end"],
)
def test_a_plan_whose_text_another_table_wrote_is_refused(applied: Any, named: Any) -> None:
    state, layout = applied
    with pytest.raises(FluxError, match="FLX-2102.*'text/1'") as refused:
        load_recorded_plan(plan_naming(state, layout, "text", named))
    assert len(str(refused.value)) < 1_000


def test_h_moves_with_the_text_of_its_own_emit_and_g_never_does(tmp_path: Path) -> None:
    assert_h_moves_and_g_holds(
        READERS,
        tmp_path,
        change=lambda space: space["text"]["columns"]["loan"].update(remark=WORD),
        remove=lambda space: space.pop("text"),
        changed={"loan"},
        listed={"reader", "loan"},
    )


# --- the pin --------------------------------------------------------------------------------------


@pytest.fixture
def another_faker(monkeypatch: pytest.MonkeyPatch) -> Any:
    import faker

    text_cells.clear_memos()
    monkeypatch.setattr(faker, "VERSION", "40.55.0")
    yield
    text_cells.clear_memos()


def test_every_stage_refuses_another_faker_by_both_versions(
    applied: Any, another_faker: None, tmp_path: Path
) -> None:
    state, layout = applied
    digest = recorded_digest(state, layout.run_id)
    results = [
        validate(READERS),
        apply(READERS, run_id=layout.run_id, state_dir=state),
        plan(READERS, state_dir=tmp_path, kernel="0.2.0"),
        verify(READERS, run_id=layout.run_id, state_dir=state),
        replay(READERS, run_id=layout.run_id, assert_digest=digest, state_dir=state),
    ]
    for result in results:
        assert not result.success, result.stage
        assert "FLX-3423" in result.stderr, result.stage
        assert "40.54.0" in result.stderr and "40.55.0" in result.stderr, result.stage


def test_a_bundle_without_text_needs_no_faker(another_faker: None, tmp_path: Path) -> None:
    plain = _edited(READERS, tmp_path / "b", simulation=_without_text)
    assert validate(plain).success


# --- histories and their projections --------------------------------------------------------------


def _noted(document: Dict[str, Any]) -> None:
    for expose in ("subscription_version", "subscription_current", "subscription_change"):
        held = next(e for e in document["exposes"] if e["exposeId"] == expose)
        held["contract"]["schema"].append({"name": "holder", "type": "STRING", "required": True})


def _list_note(expose: str) -> Edit:
    def listed(space: Dict[str, Any]) -> None:
        space["text"] = {
            "faker": "40.54.0",
            "columns": {expose: {"holder": {"formatter": "name", "locales": {"en_GB": "1"}}}},
        }
        # An event declares each of its columns, the ones it copies from the history too.
        event = space["emits"]["subscription_change"]["fidelity"]["columns"]
        event["holder"] = {"levels": {"unread": "1"}}

    return listed


def test_an_entity_keeps_its_text_on_every_version_and_in_every_projection(tmp_path: Path) -> None:
    bundle = _edited(PROJECTIONS, tmp_path / "b", _noted, _list_note("subscription_version"))
    checked = validate(bundle)
    assert checked.success, checked.stderr
    tables = _tables(pipeline.execute(bundle, kernel=KERNEL_V2))
    held: Dict[Any, Any] = {}
    for row in tables["subscription_version"]:
        assert held.setdefault(row["subscription_id"], row["holder"]) == row["holder"]
    assert len(set(held.values())) > len(held) * 0.9
    for expose in ("subscription_current", "subscription_change"):
        assert all(row["holder"] == held[row["subscription_id"]] for row in tables[expose])


def test_a_projected_column_is_refused_and_named(tmp_path: Path) -> None:
    bundle = _edited(PROJECTIONS, tmp_path / "b", _noted, _list_note("subscription_current"))
    checked = validate(bundle)
    assert "FLX-3105" in checked.stderr and "'holder'" in checked.stderr
    assert "history" in checked.stderr


# --- refusals -------------------------------------------------------------------------------------


def _list(column: str, expose: str = "reader") -> Edit:
    return lambda space: space["text"]["columns"][expose].update({column: WORD})


def _declares(entry: Dict[str, Any]) -> Edit:
    return lambda space: space["emits"]["reader"]["fidelity"]["columns"].update(full_name=entry)


def _derives(column: str, text: str) -> Edit:
    rule = {"id": "made", "language": "flux-expr/3", "derive": column, "expr": text}
    return lambda space: space["emits"]["reader"].update(rules=[rule])


def _type(name: str) -> Edit:
    return lambda document: _column(document, "reader", "full_name").update(type=name)


@pytest.mark.parametrize(
    ("contract", "simulation", "said"),
    [
        (None, _list("visits"), "is INT"),
        (None, _list("reader_id"), "is an identifier"),
        (None, _list("reader_id", "loan"), "'reader_id'"),
        (_type("enum('a','b')"), None, "names its values in its type"),
        (None, _declares({"levels": {"a": "1"}}), "takes the place of a draw"),
        (None, _declares({"family": "categorical"}), "takes the place of a draw"),
        (None, _declares({"unique": True}), "is an identifier"),
        (None, _declares({"nullFraction": "0.1"}), "required"),
        (None, lambda space: space["emits"]["reader"].pop("fidelity"), "no fidelity block"),
        (None, _derives("full_name", "street || email"), "is set by a rule"),
        (
            None,
            lambda space: space.update(
                conditions={"loan": [{"count": 900, "values": {"remark": "a"}}]}
            ),
            "remark",
        ),
        (
            None,
            lambda space: space["emits"]["loan"]["fidelity"]["columns"].update(
                days={
                    "range": {"min": "1", "max": "28"},
                    "bins": ["1", "15", "28"],
                    "given": "remark",
                    "binWeightsGiven": {"a": ["0.5", "0.5"]},
                }
            ),
            "'remark' is not categorical",
        ),
        (
            lambda document: _column(document, "reader", "full_name").update(
                validationRules=[{"type": "regex", "constraint": "^[A-Z].*$"}]
            ),
            None,
            "'regex' rule",
        ),
    ],
)
def test_validate_and_plan_refuse_a_column_text_cannot_fill(
    contract: Any, simulation: Any, said: str, tmp_path: Path
) -> None:
    bundle = _edited(READERS, tmp_path / "bundle", contract, simulation)
    for result in (validate(bundle), plan(bundle, state_dir=tmp_path / "s", kernel="0.2.0")):
        assert not result.success
        assert said in result.stderr, result.stderr


def test_validate_refuses_beside_an_emit_whose_rows_follow_from_the_run(tmp_path: Path) -> None:
    def edit(space: Dict[str, Any]) -> None:
        _list("visits")(space)
        space["emits"]["loan"].pop("rows")

    checked = validate(_edited(READERS, tmp_path / "bundle", simulation=edit))
    assert "is INT" in checked.stderr


@pytest.mark.parametrize(
    ("contract", "kernel", "said"),
    [
        (_type("varchar(10)"), "0.2.0", "FLX-3424: .*'full_name' row [0-9]+ .*allows 10"),
        (None, "0.1.0", "FLX-3105: .*declares text, which kernel 0.2.0 generates"),
    ],
    ids=["a value past its column's length", "kernel 0.1.0"],
)
def test_plan_alone_refuses(contract: Any, kernel: str, said: str, tmp_path: Path) -> None:
    bundle = _edited(READERS, tmp_path / "b", contract)
    assert validate(bundle).success
    refused = plan(bundle, state_dir=tmp_path / "s", kernel=kernel)
    assert re.search(said, refused.stderr), refused.stderr


def test_locales_take_their_shares(readers: Tables) -> None:
    """About three streets in ten are German: a German street name is one word and a number."""
    ends = Counter(
        row["street"].split()[-1].rstrip("0123456789/") == "" for row in readers["reader"]
    )
    assert 60 < ends[True] < 130
