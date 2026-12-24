# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``verify`` and ``ship`` fail when the checks of one table could not be made.

A note stands in place of a check. It fails the run when the check could have failed it: a rule the
engine refuses, rows it cannot read, a relationship whose rows cannot be read, a table the Simulation
emits and the run lacks. It stays a note when the engine leaves the check out by design: what reads a
hidden table, and a declared identifier format no column is generated in. A rule that reads a hidden
column is left out alone and named. ``ship`` withholds the table a failing note is about and prints
what stays, in the words of ``verify``.

Each run is planned and applied as any other; only what reads it afterwards is made to refuse.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Tuple

import pytest

from flux_engine.concordance.history_checks import open_sentinel
from flux_engine.core.errors import FluxError
from flux_engine.expr2.errors import Expr2Error
from flux_engine.generator.relations import FLX_3403
from flux_engine.stages.apply import apply
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.plan import plan
from flux_engine.stages.ship import ship
from flux_engine.stages.verify import verify
from tests.bundles import repin_contract
from tests.fixtures.temporal.bundle import copy_bundle

from .test_counts_given_run import given_bundle
from .test_hidden_columns_run import make_bundle as hidden_column_bundle
from .test_identifier_formats_run import LIBRARY, _column, _edited
from .test_reference_exposes_run import _bundle as catalogue_bundle
from .test_reference_exposes_run import _profile_path
from .test_ship_temporal import LIFETIMES, _edit, _hide_table

pytestmark = pytest.mark.integration

checks_module = import_module("flux_engine.stages._module_checks")
verify_module = import_module("flux_engine.stages.verify")

ACCOUNT = "account"
REASON = "recording the first baseline of this run"


class Recorded:
    """A run of *bundle*, and what ``verify`` and ``ship`` say of it."""

    def __init__(self, bundle: Path, **options: Any):
        self.bundle, self.root, self.state = bundle, bundle.parent, bundle.parent / "state"
        planned = plan(self.bundle, state_dir=self.state, kernel="0.2.0", **options)
        assert planned.success, planned.stderr
        applied = apply(self.bundle, state_dir=self.state, run_id=str(planned.artifacts["run_id"]))
        assert applied.success, applied.stderr
        self.layout = RunLayout.for_state_dir(self.state, str(applied.artifacts["run_id"]))

    def verify(self, **options: Any) -> Any:
        return verify(
            self.bundle,
            run_id=self.layout.run_id,
            state_dir=self.state,
            allow_declared_baseline_drift=True,
            **options,
        )

    def ship(self) -> Any:
        """Shipped against slices that are the run's own rows, so only the checks can withhold it."""
        slices: Dict[str, str] = {}
        for emitted in sorted(self.layout.emits_dir.glob("*.ndjson")):
            attested = self.layout.seam_attestation_path(emitted.stem).read_text("utf-8")
            names = json.loads(attested)["columns"]
            held = self.root / f"slice-{emitted.name}"
            rows = (json.loads(line) for line in emitted.read_text("utf-8").splitlines())
            held.write_text(
                "".join(json.dumps(dict(zip(names, row, strict=True))) + "\n" for row in rows),
                "utf-8",
            )
            slices[emitted.stem] = held.as_uri()
        return ship(
            self.bundle,
            run_id=self.layout.run_id,
            out_dir=self.root / "out",
            state_dir=self.state,
            committed_slice=slices,
        )

    def module_checks(self, without: str = "") -> Any:
        receipt = json.loads(self.layout.receipt_path.read_text("utf-8"))
        document = json.loads(self.layout.plan_path.read_text("utf-8"))
        if without:
            del receipt["emits"][without]
        return checks_module.module_checks(
            self.bundle, self.layout, receipt, document, artifacts_ok=True
        )


def _temporal(root: Path, keys: str, edit: Callable[[str], str] = lambda text: text) -> Recorded:
    """A run of the temporal bundle with *keys*, its Simulation changed by *edit*."""
    bundle = copy_bundle(root, "bundle", keys)
    _edit(bundle, edit)
    return Recorded(bundle)


@pytest.fixture()
def recorded(tmp_path: Path) -> Recorded:
    return _temporal(tmp_path, LIFETIMES)


def _refusing(real: Callable[..., Any], position: int, error: Exception) -> Callable[..., Any]:
    """*real*, but *error* when the argument at *position* names the account."""

    def call(*args: Any, **options: Any) -> Any:
        if args[position] == ACCOUNT:
            raise error
        return real(*args, **options)

    return call


def _notes(result: Any) -> List[str]:
    return list((result.artifacts.get("rules") or {}).get("notChecked") or ())


#: What keeps the account's checks from being made, the function that says so, and the code.
CAUSES = {
    "a rule the plan of the checks refuses": (
        "tables_needed",
        1,
        FluxError(FLX_3403, "this version does not take the entry"),
        "FLX-3403",
    ),
    "a rule refused on the rows": (
        "score_rules",
        1,
        Expr2Error(FLX_3403, "this version does not take the text"),
        "FLX-3403",
    ),
    "rows the contract's types do not read": (
        "stored_rows_of",
        1,
        ValueError("not a date"),
        "FLX-8001",
    ),
}


@pytest.fixture(params=sorted(CAUSES))
def unchecked(request: Any, recorded: Recorded, monkeypatch: pytest.MonkeyPatch) -> str:
    """The code of a run whose account could not be checked, for each cause."""
    before = recorded.verify()
    assert before.success and not _notes(before), before.stderr
    name, position, error, code = CAUSES[request.param]
    real = getattr(checks_module, name)
    monkeypatch.setattr(checks_module, name, _refusing(real, position, error))
    return code


def test_verify_fails_naming_the_table_with_the_code_of_the_cause(
    recorded: Recorded, unchecked: str
) -> None:
    after = recorded.verify()
    assert (after.exit_code, after.error_code) == (1, unchecked)
    (note,) = [note for note in _notes(after) if note.startswith(f"{ACCOUNT}:")]
    assert note in after.stderr
    assert f"  checks: not run -- {note}" in after.stdout.splitlines()
    assert after.artifacts["rules"]["ok"] is False
    # Every other table and leg is still checked and still reported.
    assert after.artifacts["artifactComponents"]["ok"] is True
    assert "  rfc-04 vectors: 0 failure(s)" in after.stdout


def test_no_golden_baseline_is_recorded_for_such_a_run(recorded: Recorded, unchecked: str) -> None:
    refused = recorded.verify(update_golden=True, reason=REASON)
    assert (refused.exit_code, refused.error_code) == (1, unchecked)
    assert not list((recorded.state / "golden").glob("**/*.json"))


def test_ship_withholds_that_table_alone_and_says_why(recorded: Recorded, unchecked: str) -> None:
    (note,) = [note for note in _notes(recorded.verify()) if note.startswith(f"{ACCOUNT}:")]
    shipped = recorded.ship()
    assert (shipped.exit_code, shipped.error_code) == (1, "FLX-8001")
    assert shipped.artifacts["withheld"] == [ACCOUNT]
    assert note in shipped.stdout
    assert not (recorded.layout.run_dir / "EVIDENCE.md").exists()


def test_a_relationship_whose_rows_cannot_be_read_fails_and_withholds_the_child(
    recorded: Recorded, monkeypatch: pytest.MonkeyPatch
) -> None:
    link = next(link for link in recorded.module_checks().links if link.child == ACCOUNT)

    def unread(*_: Any, **__: Any) -> Any:
        raise ValueError("no such column")

    real = checks_module.link_integrity_columns

    def columns(found: Any, *args: Any, **options: Any) -> Any:
        return None if found.source == ACCOUNT else real(found, *args, **options)

    monkeypatch.setattr(checks_module, "link_integrity_columns", columns)
    monkeypatch.setattr(checks_module, "link_integrity", unread)
    after = recorded.verify()
    assert (after.exit_code, after.error_code) == (1, "FLX-8001")
    (note,) = [note for note in _notes(after) if note.startswith(f"{ACCOUNT}.{link.name}:")]
    assert link.parent in note
    shipped = recorded.ship()
    assert shipped.artifacts["withheld"] == [ACCOUNT]
    assert note in shipped.stdout


def test_relationships_whose_keys_cannot_be_read_fail_naming_each_table(
    recorded: Recorded, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second guard: resolving the bundle reads the same keys, and refuses it first."""

    def refused(_: Any) -> Any:
        raise FluxError(FLX_3403, "this version does not take the key")

    monkeypatch.setattr(checks_module, "compile_keys", refused)
    after = recorded.verify()
    assert (after.exit_code, after.error_code) == (1, "FLX-3403")
    assert f"{ACCOUNT}: its relationships cannot be read (FLX-3403)" in _notes(after)
    assert ACCOUNT in recorded.ship().artifacts["withheld"]


def test_a_run_file_that_is_gone_is_refused_before_any_note(recorded: Recorded) -> None:
    recorded.layout.emit_path(ACCOUNT).unlink()
    after = recorded.verify()
    assert (after.exit_code, after.error_code) == (1, "FLX-2110")
    assert not _notes(after)


def test_a_table_the_simulation_emits_and_the_run_lacks_fails(recorded: Recorded) -> None:
    """A second guard: ``FLX-2110`` refuses such a run directory first."""
    checks = recorded.module_checks(without="customer")
    assert any(ACCOUNT in line and "customer" in line for line in checks.failures())


def test_what_reads_a_hidden_table_stays_a_note_that_says_so(tmp_path: Path) -> None:
    recorded = _temporal(tmp_path, "", _hide_table)
    after = recorded.verify()
    assert after.success, after.stderr
    notes = _notes(after)
    assert notes and all("customer" in note and "hidden" in note for note in notes)


def test_ship_packs_the_table_and_prints_the_notes_that_stay(tmp_path: Path) -> None:
    recorded = _temporal(tmp_path, "", _hide_table)
    notes = _notes(recorded.verify())
    shipped = recorded.ship()
    assert shipped.success, shipped.stderr
    assert notes
    for note in notes:
        assert f"checks: not run -- {note}" in shipped.stdout


def _unread(*_: Any, **__: Any) -> Any:
    raise ValueError("not a value of the column")


def _fails_with_one_note(run: Recorded, about: str) -> str:
    """The one note of a run ``verify`` fails for it alone."""
    after = run.verify()
    assert (after.exit_code, after.error_code) == (1, "FLX-8001")
    (note,) = _notes(after)
    assert note.startswith(f"{about}:") and note in after.stderr
    return note


def test_a_catalogue_that_cannot_be_compared_with_its_published_rows_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = catalogue_bundle(tmp_path)
    run = Recorded(bundle, profile=_profile_path(bundle))
    assert run.verify().success
    monkeypatch.setattr(checks_module, "_reference_share", _unread)
    assert "published rows" in _fails_with_one_note(run, "product")


def test_a_relationship_that_cannot_be_grouped_by_its_given_column_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Recorded(given_bundle(tmp_path))
    assert run.verify().success
    monkeypatch.setattr(checks_module, "grouped_spread", _unread)
    assert "segment" in _fails_with_one_note(run, "invoice.account")


def test_listed_identifier_formats_whose_rows_cannot_be_read_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Recorded(_edited(LIBRARY, tmp_path / "bundle"))
    assert run.verify().success
    real = checks_module._format_shares

    class Unread:
        def table(self, _: str) -> Any:
            return None, ("FLX-8001", "its rows cannot be read")

    def shares(reader: Any, expose_id: str, *rest: Any) -> Any:
        return real(Unread() if expose_id == "branch" else reader, expose_id, *rest)

    monkeypatch.setattr(checks_module, "_format_shares", shares)
    assert "identifier formats" in _fails_with_one_note(run, "branch")


def test_an_unlisted_format_that_cannot_be_read_stays_a_note_in_both(tmp_path: Path) -> None:
    def overlapping(document: Dict[str, Any]) -> None:
        _column(document, "branch", "city")["identifierFormat"] = [
            {"prefixes": ["A"], "mask": "99"},
            {"mask": "A99"},
        ]

    run = Recorded(_edited(LIBRARY, tmp_path / "bundle", overlapping))
    after = run.verify()
    assert after.success, after.stderr
    (note,) = _notes(after)
    assert note.startswith("branch.city:")
    shipped = run.ship()
    assert shipped.success, shipped.stderr
    assert f"checks: not run -- {note}" in shipped.stdout


#: The rules of the hidden-column bundle, each of which reads the customer's hidden ``signup``.
ON_SIGNUP = ("account.since_copy", "customer.signup_copy")
SIGNUP_REASON = (
    "it reads the hidden column customer.signup; the run's streams hold no hidden column and no "
    "hidden table"
)


def test_a_rule_on_a_hidden_column_is_left_out_by_name_in_both(tmp_path: Path) -> None:
    """The run's rows hold no hidden column, so a healthy run leaves those rules out."""
    run = Recorded(hidden_column_bundle(tmp_path))
    after = run.verify()
    assert after.success, after.stderr
    assert not _notes(after)
    assert after.artifacts["rules"]["notScored"] == [
        {"rule": name, "reason": SIGNUP_REASON} for name in ON_SIGNUP
    ]
    assert after.stdout.splitlines()[0].endswith(" | 2 rules not scored")
    shipped = run.ship()
    assert shipped.success, shipped.stderr
    for name in ON_SIGNUP:
        line = f"  rules: not scored -- {name}: {SIGNUP_REASON}"
        assert line in after.stdout.splitlines() and line in shipped.stdout.splitlines()


#: What the bundle gains for a path of two links: each customer links to a region with a hidden date.
REGION_CONTRACT = (
    (
        "        - { name: cu_age, type: INT, required: false }\n",
        "        - { name: cu_region, type: STRING, required: false }\n",
    ),
    (
        "        - { name: customer, type: primary, expr: cu_id }\n",
        "      relationships:\n"
        "        - name: region\n          to: region\n          fromColumns: [cu_region]\n"
        "          toColumns: [r_id]\n          cardinality: many_to_one\n"
        "  - exposeId: region\n    kind: table\n"
        "    binding:\n      platform: aws\n      format: glue_table\n"
        "      location: { database: retail, table: region, region: eu-west-1 }\n"
        "    contract:\n      schema:\n"
        "        - { name: r_id, type: STRING, required: true }\n"
        "        - { name: r_size, type: INT, required: false }\n"
        "    semantics:\n      entities:\n"
        "        - { name: region, type: primary, expr: r_id }\n",
    ),
)
REGION_EMIT = """\
      region:
        rows: 5
        hiddenColumns:
          - { name: opened, type: DATE }
        fidelity:
          encoding: { fractionalBits: 16, rounding: floor }
          records: { min: 1, max: 1000000 }
          columns:
            r_size: { range: { min: '1', max: '9' } }
            opened: { range: { min: '2026-01-01', max: '2026-06-30' } }
          properties:
            - property: mean
              column: r_size
              tolerance: { type: absolute, value: "100" }
          budget: { maxChecksPerState: 20, maxStateAge: P30D }
          failureAction: withholdBundle
"""


def _with_region(bundle: Path) -> Path:
    """*bundle* with the regions, a copy of their hidden date, and accounts that link to no customer."""
    contract, simulation = bundle / "store-star.fluid.yml", bundle / "simulation.flux.yml"
    text = contract.read_text("utf-8")
    for anchor, added in REGION_CONTRACT:
        assert text.count(anchor) == 1
        text = text.replace(anchor, anchor + added)
    contract.write_text(text, "utf-8")
    text = simulation.read_text("utf-8")
    head, mark, account = text.partition(
        "    - productRef: retail.store_star\n      exposeId: account\n"
    )
    pinned, extension, emits = account.partition("extensions:\n  com.agentics.flux/1:\n")
    assert mark and extension
    links = (
        "    links:\n      - emit: account\n        relationship: customer\n"
        "        when: \"a_score > 50\"\n        sentinels: { a_since: '2000-01-01' }\n"
    )
    region = mark.replace("exposeId: account", "exposeId: region")
    copied = 'expr: "ADD_DAYS(customer.signup, 0)"'
    assert emits.count(copied) == 1
    emits = emits.replace(copied, 'expr: "customer.region.opened"')
    simulation.write_text(
        head + mark + pinned + region + pinned + extension + links + emits + REGION_EMIT, "utf-8"
    )
    repin_contract(contract, simulation, "retail.store_star")
    return bundle


def test_a_sentinel_beside_a_copy_of_a_hidden_column_reads_the_linked_rows(tmp_path: Path) -> None:
    """Only the copy names the customer, and it is left out: its rows still say which links reach one."""
    after = Recorded(_with_region(hidden_column_bundle(tmp_path))).verify()
    assert after.success, after.stderr
    assert {each["rule"] for each in after.artifacts["rules"]["notScored"]} == set(ON_SIGNUP)
    (sentinel,) = [
        each
        for each in after.artifacts["rules"]["emits"]["account"]
        if each["rule"].startswith("sentinel:")
    ]
    assert sentinel["rule"] == "sentinel:customer.a_since" and sentinel["met"] is True
    assert sentinel["satisfied"] == sentinel["total"] > 0


#: A check of the customer that its rows break, beside the rule that reads the hidden column.
AGE_RULE = """\
          - id: older_than_drawn
            language: flux-expr/3
            check: "EXTRACT(YEAR FROM cu_signup) > 2100"
"""


def _enforced(real: Callable[..., Any]) -> Callable[..., Any]:
    """*real*, but with ``older_than_drawn`` enforced: `plan` would refuse to generate it."""

    def call(*args: Any, **options: Any) -> Any:
        found = real(*args, **options)
        return found._replace(
            shares=tuple(
                replace(share, enforced=True) if share.rule_id == "older_than_drawn" else share
                for share in found.shares
            )
        )

    return call


def test_a_broken_rule_beside_one_on_a_hidden_column_fails_and_withholds_the_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = hidden_column_bundle(tmp_path)
    path = bundle / "simulation.flux.yml"
    text, copy = path.read_text("utf-8"), "          - id: signup_copy\n"
    assert text.count(copy) == 1
    path.write_text(text.replace(copy, AGE_RULE + copy), "utf-8")
    run = Recorded(bundle)
    monkeypatch.setattr(checks_module, "score_rules", _enforced(checks_module.score_rules))
    after = run.verify()
    assert after.exit_code == 1
    assert "rule customer.older_than_drawn: 0 of 40" in after.stderr
    assert {each["rule"] for each in after.artifacts["rules"]["notScored"]} == set(ON_SIGNUP)
    shipped = run.ship()
    assert shipped.artifacts["withheld"] == ["customer"]


def test_a_rule_refused_beside_a_hidden_column_still_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Recorded(hidden_column_bundle(tmp_path))
    refused = Expr2Error(FLX_3403, "this version does not take the text")
    real = checks_module.score_rules
    monkeypatch.setattr(checks_module, "score_rules", _refusing(real, 1, refused))
    after = run.verify()
    assert (after.exit_code, after.error_code) == (1, "FLX-3403")
    assert "check not run: account:" in after.stderr


def test_what_the_run_breaks_is_coded_before_what_is_not_known() -> None:
    legs = object.__new__(verify_module._Legs)
    for minimum, unmade, expected in (
        ("FLX-2124", "FLX-3403", "FLX-2124"),
        (None, "FLX-3403", "FLX-3403"),
        (None, None, None),
    ):
        object.__setattr__(legs, "min_children_code", minimum)
        object.__setattr__(legs, "not_made_code", unmade)
        assert legs.module_code() == expected
        assert verify_module._verdict_code(None, False, "FLX-5037", legs.module_code()) == (
            "FLX-5037"
        )


def test_ship_says_how_to_have_the_check_made(recorded: Recorded, unchecked: str) -> None:
    recorded.verify()
    shipped = recorded.ship()
    assert "run.unchecked" in shipped.stderr and "engine version" in shipped.stderr


INSTANT = "2025-12-31T00:00:00Z"


def _ticket_contract() -> Dict[str, Any]:
    """An expose ``ticket`` with a rule, and the same with the hidden columns the plan reads."""
    return {
        "fluidVersion": "0.7.7",
        "exposes": [
            {
                "exposeId": "ticket",
                "contract": {
                    "schema": [
                        {"name": "t_id", "type": "STRING", "required": True},
                        {"name": "t_kind", "type": "STRING"},
                    ],
                    "invariants": [
                        {"id": "kind_of_id", "dependency": {"from": ["batch"], "to": ["t_kind"]}}
                    ],
                },
                "semantics": {"entities": [{"name": "ticket", "type": "primary", "expr": "t_id"}]},
            }
        ],
    }


def _ticket_job(hidden: List[str]) -> Any:
    contract = _ticket_contract()
    planning = json.loads(json.dumps(contract))
    schema = planning["exposes"][0]["contract"]["schema"]
    schema.extend({"name": name, "type": "STRING"} for name in hidden)
    return checks_module.RuleJob(
        contract,
        None,
        True,
        ("ticket",),
        planning_document=planning if hidden else None,
        hidden=frozenset(("ticket", name) for name in hidden),
    )


@pytest.mark.parametrize("hidden, fails", [(["batch"], False), (["other"], True), ([], True)])
def test_a_dependency_on_a_hidden_column_is_told_from_one_on_no_column(
    hidden: List[str], fails: bool
) -> None:
    class Rows:
        def table(self, _: str) -> Any:
            return [{"t_id": "a", "t_kind": "x"}], None

    notes = checks_module._Notes()
    found, _, left_out = checks_module._rule_pass(Rows(), _ticket_job(hidden), "ticket", notes)
    assert found == () and bool(notes.not_made) is fails
    if fails:
        (line,) = notes.lines
        assert line.startswith("ticket:") and left_out == ()
    else:
        ((name, reason),) = left_out
        assert name == "ticket.kind_of_id" and "the hidden column ticket.batch;" in reason
        assert notes.lines == []


def test_an_instant_open_end_is_read_on_no_rows() -> None:
    entry = SimpleNamespace(open_end=INSTANT)
    versions = SimpleNamespace(start="valid_from")
    assert open_sentinel(entry, (), versions) is None
    held = open_sentinel(
        entry, [{"valid_from": datetime(2024, 1, 1, tzinfo=timezone.utc)}], versions
    )
    assert held == datetime(2025, 12, 31, tzinfo=timezone.utc)


def test_rules_on_a_hidden_column_cost_no_date_fact(tmp_path: Path) -> None:
    """The customer's rule reads a hidden column; its lifetime is still a line of the run."""

    def edit(text: str) -> str:
        block = "      customer:\n        rows: 60\n"
        assert text.count(block) == 1
        text = text.replace(block, block + HIDDEN_CHURN_RULE)
        column = "            cu_score: { range"
        return text.replace(
            column,
            "            churn: { range: { min: '2024-01-01', max: '2025-12-31' } }\n" + column,
            1,
        )

    run = _temporal(tmp_path, LIFETIMES, edit)
    after = run.verify()
    assert after.success, after.stderr
    assert [each["rule"] for each in after.artifacts["rules"]["notScored"]] == [
        "customer.churn_known"
    ]
    lines = {entry["rule"] for entry in after.artifacts["rules"]["emits"]["customer"]}
    assert any(line.startswith("lifetime:") for line in lines)


#: A hidden column of the customer, and a check of the bundle's own that reads it.
HIDDEN_CHURN_RULE = """\
        hiddenColumns:
          - { name: churn, type: DATE }
        rules:
          - id: churn_known
            language: flux-expr/3
            check: "ADD_DAYS(churn, 1) > churn"
"""


@pytest.mark.parametrize(
    "unheld, fails", [(("",), True), (("", "no reason"), True), (("no reason",), False)]
)
def test_keys_whose_rows_cannot_be_read_fail_when_a_repeat_would(
    unheld: Tuple[str, ...], fails: bool
) -> None:
    class Unread:
        def table(self, _: str) -> Any:
            return None, ("FLX-8001", "its rows cannot be read")

    keys = tuple(((f"k{index}",), why) for index, why in enumerate(unheld))
    found = checks_module.module_pass(
        Unread(), ACCOUNT, checks_module.ModuleJob(ACCOUNT, unique=keys)
    )
    assert found.unique == () and len(found.notes) == 1
    assert found.notes[0].startswith(f"{ACCOUNT}:") and "keys" in found.notes[0]
    assert [each.expose_id for each in found.not_made] == ([ACCOUNT] if fails else [])
