# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``init`` says when the ops of a table of change events lie past the tolerance of ``verify``.

A run has one event for each version of the history, and a source also sends an update that changes
no tracked column. The history here has 1,850 versions of 1,000 entities, of which 200 end, so a
run makes 1,000 inserts, 200 deletes and 650 updates whatever the profile counts.
"""

from __future__ import annotations

import collections
import copy
import json
import random
import re
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import pytest
import yaml

from flux_engine.author.event_counts import missed_event_counts
from flux_engine.core.errors import get
from flux_engine.generator.events import declared_counts
from flux_engine.seam.history import read_history_block
from flux_engine.seam.projections import read_events_block
from flux_engine.stages.run import run
from flux_engine.stages.verify import verify
from flux_stats.profile import SCHEMA_URL_1_5_0

from . import test_init_history_file as declared
from .test_history_init import _init as _inferred
from .test_history_init import _levels
from .test_init_noisy_release_1_5 import _noisy
from .test_projection_init import CONTRACT as PROJECTED
from .test_projection_init import _profile_with

pytestmark = pytest.mark.integration

SUBJECT = "plan_change: events op"
PLACE = "/extensions/com.agentics.flux~11/emits/plan_change/fidelity/properties/0/tolerance/max"


def _profile(c: int, d: int, u: int) -> Dict[str, Any]:
    """The profile of the tests of ``--history``, with these events; its tables agree on 200 ended."""
    profile = declared._profile_for_status()
    columns = profile["tables"]["plan_version"]["columns"]
    columns["status"]["statistics"] = [_levels(declared.STATUS, [1650, 200], 1850)]
    change = profile["tables"]["plan_change"]
    change["rowCount"] = c + d + u
    change["columns"]["op"]["statistics"] = [_levels(["c", "d", "u"], [c, d, u], c + d + u)]
    return profile


def _said(tmp_path: Path, profile: Dict[str, Any], document: Any = None) -> Optional[str]:
    """What ``init`` says of the ops of ``plan_change``, ``None`` when it says nothing."""
    declared._inputs(tmp_path, profile)
    result = declared._declared(tmp_path, document or declared.HISTORY_FILE)
    found = [text for subject, text in declared._notes(result) if subject == SUBJECT]
    assert len(found) <= 1
    assert all(f"{SUBJECT}: {text}" in result.stdout for text in found)
    return found[0] if found else None


def _verified(tmp_path: Path, scale: Optional[str] = None) -> Any:
    """``verify`` of a run of the bundle against the profile, at *scale* times its size."""
    state, profile = tmp_path / "state", tmp_path / "plans.profile.json"
    outcome = run(tmp_path / "bundle", state_dir=state, profile=profile, scale=scale)
    assert outcome.success, outcome.stdout + outcome.stderr
    return verify(
        tmp_path / "bundle",
        state_dir=state,
        run_id=outcome.artifacts["apply"]["run_id"],
        profile=profile,
    )


def _made(tmp_path: Path) -> Dict[str, int]:
    """The ops of the events the run in ``state`` holds."""
    (stream,) = (tmp_path / "state").glob("runs/*/emits/plan_change.ndjson")
    (seam,) = (tmp_path / "state").glob("runs/*/seam-attestation-plan_change.json")
    place = json.loads(seam.read_text(encoding="utf-8"))["columns"].index("op")
    lines = stream.read_text(encoding="utf-8").splitlines()
    return dict(collections.Counter(json.loads(line)[place] for line in lines))


@pytest.mark.parametrize(
    ("events", "words"),
    [
        (1850, None),
        (2100, None),
        (2400, "can fail"),
        (3000, "can fail"),
        (3150, "will fail"),
        (3300, "will fail"),
        (3500, "will fail"),
        (3700, "will fail"),
    ],
)
def test_the_line_says_whether_a_run_at_the_bundles_size_fails(
    tmp_path: Path, events: int, words: Optional[str]
) -> None:
    said = _said(tmp_path, _profile(1000, 200, events - 1200))
    checked = _verified(tmp_path)
    assert checked.success == (words != "will fail"), checked.stdout + checked.stderr
    if words is None:
        assert said is None
        return
    assert said is not None
    assert f"`fluxsim verify --profile` {words} the levelHistogram of op" in said
    assert ("the sooner the more rows the run has" in said) == (words == "can fail")
    assert "the run makes 1850 events (c 1000, d 200, u 650), one for each version" in said
    assert f"the profile counts c 1000, d 200, u {events - 1200}. " in said
    # The way that keeps the check stands first, and says when it helps.
    first = said.index("where the profile counts such updates, profile the other events alone")
    assert first < said.index("Otherwise widen its tolerance")


def _without_snapshots() -> Dict[str, Any]:
    """The history file with no ``snapshots``: the key of a snapshot does not grow with a run."""
    document = copy.deepcopy(declared.HISTORY_FILE)
    del document["snapshots"]
    return document


def test_a_run_that_passes_at_the_bundles_size_fails_at_a_larger_one(tmp_path: Path) -> None:
    said = _said(tmp_path, _profile(1000, 200, 1200), _without_snapshots())
    assert said is not None and "can fail" in said
    assert _verified(tmp_path).success
    larger = _verified(tmp_path, scale="10")
    assert not larger.success
    assert "levelHistogram of op" in larger.stdout + larger.stderr


def test_the_tolerance_the_line_names_passes_at_a_larger_size_too(tmp_path: Path) -> None:
    said = _said(tmp_path, _profile(1000, 200, 2500), _without_snapshots())
    assert said is not None
    found = re.search(r"raise (\S+) from 0\.10 to (0\.\d\d) or more", said)
    assert found is not None and found.group(1) == PLACE
    path = tmp_path / "bundle" / "simulation.flux.yml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    emit = document["extensions"]["com.agentics.flux/1"]["emits"]["plan_change"]
    held = emit["fidelity"]["properties"][0]
    assert (held["property"], held["column"]) == ("levelHistogram", "op")
    assert not _verified(tmp_path).success
    held["tolerance"]["max"] = found.group(2)
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    for scale in (None, "10"):
        checked = _verified(tmp_path, scale=scale)
        assert "levelHistogram of op" not in checked.stdout + checked.stderr
        assert checked.success, checked.stdout + checked.stderr


def _closing(**end: str) -> Dict[str, Any]:
    document = copy.deepcopy(declared.HISTORY_FILE)
    document["history"][0]["end"] = {"mode": "closeLast", "share": "0.2", **end}
    return document


def test_a_closed_last_version_adds_an_event_for_each_entity_that_ends(tmp_path: Path) -> None:
    said = _said(tmp_path, _profile(1000, 200, 3500), _closing())
    assert said is not None
    assert "the run makes 2050 events (c 1000, d 200, u 850)" in said
    assert "one for each version of plan_version and one for each entity that ends" in said
    assert not _verified(tmp_path).success
    assert _made(tmp_path) == {"c": 1000, "d": 200, "u": 850}


@pytest.mark.parametrize(
    "counted",
    [(1000, 200, 50), (1000, 900, 650), (4000, 20, 900)],
    ids=["fewer updates", "more deletes", "more inserts"],
)
def test_no_more_updates_than_the_run_makes_are_not_looked_for(
    tmp_path: Path, counted: Tuple[int, int, int]
) -> None:
    said = _said(tmp_path, _profile(*counted))
    assert said is not None
    assert "Where the two tables were counted over other days, profile them over the same" in said
    assert "tracked column" not in said


def test_an_op_the_entry_leaves_out_is_said(tmp_path: Path) -> None:
    document = copy.deepcopy(declared.HISTORY_FILE)
    document["events"][0]["on"] = ["c", "d"]
    said = _said(tmp_path, _profile(1000, 200, 650), document)
    assert said is not None and not _verified(tmp_path).success
    assert (
        "the run makes 1200 events (c 1000, d 200), the changes of plan_version that the entry "
        "keeps (`on`), and the profile counts c 1000, d 200, u 650" in said
    )
    assert "The entry's `on` leaves out u, which the profile counts: where that is meant" in said
    assert "tracked column" not in said
    # What it says is done: the profile counts only the ops the entry keeps.
    agreeing = tmp_path / "agreeing"
    agreeing.mkdir()
    assert _said(agreeing, _profile(1000, 200, 0), document) is None
    assert _verified(agreeing).success


def test_the_line_reads_the_profile_an_overlay_makes(tmp_path: Path) -> None:
    # The profile agrees with the history, and the overlay restates its updates.
    declared._inputs(tmp_path, _profile(1000, 200, 650))
    restated = _profile(1000, 200, 2500)["tables"]["plan_change"]["columns"]["op"]
    overlay = tmp_path / "busy.yml"
    patch = {"tables": {"plan_change": {"columns": {"op": {"statistics": restated["statistics"]}}}}}
    overlay.write_text(yaml.safe_dump({"name": "busy", "patch": patch}), encoding="utf-8")
    history = declared._write(tmp_path, declared.HISTORY_FILE)
    result = declared._init(tmp_path, history, overlays=(str(overlay),))
    assert result.exit_code == 0, result.stderr
    assert "the profile counts c 1000, d 200, u 2500" in result.stdout


def test_a_withheld_count_is_left_out_on_both_sides(tmp_path: Path) -> None:
    # The deletes are withheld, so the inserts and the updates are compared on their own.
    profile = _profile(1000, 200, 3500)
    (statistic,) = profile["tables"]["plan_change"]["columns"]["op"]["statistics"]
    statistic["groups"][0].update(levelCounts=[1000, None, 3500], cellStatus=["F", "C", "F"])
    said = _said(tmp_path, profile)
    assert said is not None and not _verified(tmp_path).success
    assert "the run makes 1850 events (c 1000, d 200, u 650), one for each version" in said
    assert "the profile counts c 1000, d withheld, u 3500" in said


@pytest.mark.usefixtures("beyond_the_lifetime_budget")
@pytest.mark.parametrize(
    ("updates", "words"), [(950, None), (1950, "can fail"), (3500, "will fail")]
)
def test_the_noise_of_a_release_widens_what_is_allowed(
    tmp_path: Path, updates: int, words: Optional[str]
) -> None:
    profile = _profile(1000, 200, updates)
    op = profile["tables"]["plan_change"]["columns"]["op"]
    op["statistics"] = [_noisy(op["statistics"][0])]
    profile["_schemaURL"] = SCHEMA_URL_1_5_0
    profile["disclosureRules"]["noisy"] = {}
    links: List[Dict[str, Any]] = [
        {
            "parent": {"table": parent, "columns": [column]},
            "child": {"table": child, "columns": [column]},
        }
        for parent, child, column in (
            ("account", "plan_version", "account_id"),
            ("plan_version", "plan_change", "plan_id"),
        )
    ]
    profile["relationships"] = [{**link, "statistics": []} for link in links]
    profile["privacy"] = {
        "measure": "zeroConcentratedDP",
        "privacyLoss": {"rho": "10"},
        "privacyUnit": {
            "expose": "account",
            "follows": [
                {**link, "maxChildren": most} for link, most in zip(links, (10, 1), strict=True)
            ],
        },
    }
    said = _said(tmp_path, profile)
    assert _verified(tmp_path).success == (words != "will fail")
    assert (said is None) == (words is None), said
    assert said is None or f"--profile` {words} the" in said


# --- an op column that declares no d ----------------------------------------------------------

NO_D = "plan_change: events on"


def _without_d(path: Path) -> None:
    """Have the contract at *path* declare ``c`` and ``u`` alone for ``plan_change.op``."""
    text = path.read_text(encoding="utf-8")
    document = yaml.safe_load(text)
    (change,) = [item for item in document["exposes"] if item["exposeId"] == "plan_change"]
    (op,) = [column for column in change["contract"]["schema"] if column["name"] == "op"]
    assert op["type"] == "enum('c','u','d')"
    op["type"] = "enum('c','u')"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


def _marked(tmp_path: Path, ended: int, updates: int) -> Any:
    """``init`` of a contract that ends entities by a marker and whose op column declares no ``d``."""
    profile = _profile(1000, 0, updates)
    tables = profile["tables"]
    tables["plan_version"]["columns"]["status"]["statistics"] = [
        _levels(declared.STATUS, [1850 - ended, ended], 1850)
    ]
    tables["plan_change"]["columns"]["op"]["statistics"] = [
        _levels(["c", "u"], [1000, updates], 1000 + updates)
    ]
    declared._inputs(tmp_path, profile)
    contract = tmp_path / "plans.fluid.yml"
    _without_d(contract)
    document = yaml.safe_load(contract.read_text(encoding="utf-8"))
    (version,) = [item for item in document["exposes"] if item["exposeId"] == "plan_version"]
    (natural,) = [item for item in version["semantics"]["entities"] if item["type"] == "natural"]
    natural["lifecycle"] = {"endMarker": {"column": "status", "value": "ended"}}
    contract.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    history = copy.deepcopy(declared.HISTORY_FILE)
    del history["history"][0]["end"]
    return declared._declared(tmp_path, history)


def _texts(result: Any, wanted: str) -> List[str]:
    return [text for subject, text in declared._notes(result) if subject == wanted]


def test_an_op_the_contract_does_not_declare_is_never_written(tmp_path: Path) -> None:
    result = _marked(tmp_path, 200, 850)
    (events,) = declared._namespace(tmp_path)["events"]
    assert events["on"] == ["c", "u"]
    assert _verified(tmp_path).success
    # The change into the final version is the d, so 200 of the 850 changes are in no event.
    assert _made(tmp_path) == {"c": 1000, "u": 650}
    kept, lost = _texts(result, NO_D)
    assert kept == "set to c, u, the only ops the contract declares for op"
    assert "the 200 changes that end an entity of plan_version are in the history and in no" in lost


def test_the_lost_ends_are_said_beside_the_counts(tmp_path: Path) -> None:
    result = _marked(tmp_path, 350, 850)
    (said,) = _texts(result, SUBJECT)
    assert "the profile counts c 1000, u 850" in said and "withheld" not in said
    assert any("the 350 changes that end an entity" in text for text in _texts(result, NO_D))


def test_a_closed_last_version_loses_no_change_without_d(tmp_path: Path) -> None:
    contract = tmp_path / "contract.yml"
    contract.write_text(PROJECTED.read_text(encoding="utf-8"), encoding="utf-8")
    _without_d(contract)
    profile = _profile_with("plan_change")
    change = profile["tables"]["plan_change"]
    change["rowCount"] = 1850
    change["columns"]["op"]["statistics"] = [_levels(["c", "u"], [1000, 850], 1850)]
    result = _inferred(tmp_path, profile, contract.read_text(encoding="utf-8"))
    namespace = declared._namespace(tmp_path)
    assert namespace["history"][0]["end"]["mode"] == "closeLast"
    assert namespace["events"][0]["on"] == ["c", "u"]
    assert _verified(tmp_path).success
    assert _made(tmp_path) == {"c": 1000, "u": 850}
    (kept,) = _texts(result, NO_D)
    assert kept == "set to c, u, the only ops the contract declares for op"


def test_an_on_the_history_file_gives_stays_as_written(tmp_path: Path) -> None:
    declared._inputs(tmp_path, _profile(1000, 200, 650))
    _without_d(tmp_path / "plans.fluid.yml")
    document = copy.deepcopy(declared.HISTORY_FILE)
    document["events"][0]["on"] = ["u"]
    declared._declared(tmp_path, document)
    assert declared._namespace(tmp_path)["events"] == document["events"]


def test_a_column_that_declares_every_op_gets_no_on(tmp_path: Path) -> None:
    _inferred(tmp_path, _profile_with("plan_change"), PROJECTED.read_text(encoding="utf-8"))
    (events,) = declared._namespace(tmp_path)["events"]
    assert "on" not in events


@pytest.mark.parametrize("share", [None, "0", "0.0"])
def test_a_history_that_ends_nobody_leaves_the_entry_as_it_was(
    tmp_path: Path, share: Optional[str]
) -> None:
    # No d is made, so the bundle of a contract without d is the one init wrote before.
    document = copy.deepcopy(declared.HISTORY_FILE)
    if share is None:
        del document["history"][0]["end"]
    else:
        document["history"][0]["end"]["share"] = share
    declared._inputs(tmp_path, _profile(1000, 200, 650))
    _without_d(tmp_path / "plans.fluid.yml")
    result = declared._declared(tmp_path, document)
    assert declared._namespace(tmp_path)["events"] == document["events"]
    assert not _texts(result, NO_D)


def test_a_parent_that_is_no_mapping_is_refused_in_words(tmp_path: Path) -> None:
    document = copy.deepcopy(declared.HISTORY_FILE)
    document["history"][0]["parent"] = "account"
    result = declared._init(tmp_path, declared._write(tmp_path, document))
    assert result.exit_code == 1 and "parent" in result.stderr


def test_under_a_parents_lifetime_the_lost_ends_have_no_number() -> None:
    namespace = _namespace_of("finalVersion", "0.2", ["c", "u"], 1850)
    namespace["history"][0]["parent"]["lifetime"] = True
    ((subject, said),) = missed_event_counts(namespace, _counting({"c": 1000, "u": 650}))
    assert subject == NO_D
    assert said.startswith("the changes that end an entity of plan_version are in the history")


# --- the counts, worked out a second time ---------------------------------------------------


def _namespace_of(end: Optional[str], share: str, on: Optional[List[str]], rows: int) -> Any:
    """What the check reads of a bundle: its history, its events entry and the property of ``op``."""
    document = copy.deepcopy(declared.HISTORY_FILE)
    (history,), (events,) = document["history"], document["events"]
    history.pop("end")
    if end is not None:
        history["end"] = {"mode": end, "share": share}
        if end == "finalVersion":
            history["end"].update(column="status", value="ended")
    if on is not None:
        events["on"] = on
    tolerance = {"type": "distance", "measure": "totalVariation", "max": "0.10", "sampling": True}
    scored = {"property": "levelHistogram", "column": "op", "tolerance": tolerance}
    return {
        "history": [history],
        "events": [events],
        "emits": {
            "plan_version": {"rows": rows},
            "plan_change": {"fidelity": {"properties": [scored]}},
        },
    }


def _counting(counts: Dict[str, int]) -> Any:
    """A profile that counts the ops of ``plan_change`` so, and holds nothing else."""
    levels = sorted(counts)
    statistic = SimpleNamespace(level_counts=tuple(counts[op] for op in levels), k=1)
    group = SimpleNamespace(statistic=statistic, suppressed_cells=(), noisy=())
    entry = SimpleNamespace(
        identifier="levelHistogram/1",
        group_by=None,
        group_by_link=None,
        group_by_bins=None,
        per=(),
        groups=(group,),
        levels=tuple(levels),
        cell_variance=None,
    )
    column = SimpleNamespace(statistics=(entry,), clique_statistics=())
    table = SimpleNamespace(columns={"op": column})
    return SimpleNamespace(tables={"plan_change": table})


def _op_line(namespace: Any, counts: Dict[str, int]) -> Optional[str]:
    lines = dict(missed_event_counts(namespace, _counting(counts)))
    return lines.get(SUBJECT)


def test_the_line_comes_where_the_shares_lie_past_the_tolerance_and_nowhere_else() -> None:
    """Some hundred made-up histories and profiles, the distance worked out here from the counts."""
    draw = random.Random(20261225)
    seen: Dict[str, int] = collections.Counter()
    for _ in range(1500):
        end = draw.choice([None, "finalVersion", "closeLast"])
        ops = draw.choice([["c", "d", "u"], ["c", "u"]])
        on = draw.choice([None, ["c", "u"], ["c", "d"], ["u"]]) if "d" in ops else ["c", "u"]
        rows, entities = draw.choice([1300, 1850, 2600]), 1000
        share = draw.choice(["0", "0.05", "0.2", "0.4", "1"])
        namespace = _namespace_of(end, share, on, rows)
        # Every version is an event and every end a d; under finalVersion only an entity with two
        # versions or more can end, and its last version is that d. The plan's own layout counts them.
        every = _counts(
            {**namespace, "events": [{**namespace["events"][0], "on": list("cud")}]}, rows
        )
        assert every is not None and every["c"] == entities
        assert every["u"] == rows - entities - (every["d"] if end == "finalVersion" else 0)
        made = {op: every[op] if on is None or op in on else 0 for op in ops}
        counted = {op: draw.choice([0, 5, 50, 200, 650, 1000, 3000]) for op in ops}
        said = _op_line(namespace, counted)
        if not sum(made.values()) or not sum(counted.values()):
            assert said is None
            continue
        apart = sum(
            abs(
                Fraction(made[op], sum(made.values()))
                - Fraction(counted[op], sum(counted.values()))
            )
            for op in ops
        )
        assert (said is not None) == (apart / 2 > Fraction(1, 10)), (end, share, on, rows, counted)
        if said is None:
            seen["none"] += 1
            continue
        raised = re.search(r"from 0\.10 to (\d(?:\.\d+)?) or more", said)
        assert raised is not None
        named = Fraction(raised.group(1))
        assert apart / 2 <= named < apart / 2 + Fraction(1, 100)
        kept = "u" if on is None else "".join(on)
        updates = Fraction(counted["u"], sum(counted.values())) > Fraction(
            made["u"], sum(made.values())
        )
        assert ("no tracked column" in said) == (updates and "u" in kept)
        left = [op for op in ops if on is not None and op not in on and counted[op]]
        assert ("leaves out" in said) == bool(left)
        for word, there in (("updates", updates), ("left", bool(left))):
            seen[word] += there
    assert all(seen[word] >= 50 for word in ("none", "updates", "left")), seen


# --- what declared values alone give ---------------------------------------------------------


def _counts(document: Dict[str, Any], rows: int = 1850) -> Optional[Dict[str, int]]:
    codes = {"code": get("FLX-3105"), "refusal": get("FLX-3403")}
    emits = frozenset({"plan_version", "plan_change"})
    (history,) = read_history_block(document["history"], emits=emits, where="history", **codes)
    (events,) = read_events_block(document["events"], emits=emits, where="events", **codes)
    return declared_counts(events, history, rows)


@pytest.mark.parametrize("end", [None, "finalVersion", "closeLast", "closeLast on a column"])
@pytest.mark.parametrize("on", [None, ["c", "u"], ["d"]])
def test_the_declared_counts_are_those_of_a_run(
    tmp_path: Path, end: Optional[str], on: Optional[List[str]]
) -> None:
    # Half of the entities would end, and only the 40 in 100 with two versions or more can.
    document = copy.deepcopy(declared.HISTORY_FILE)
    entry = document["history"][0]
    if end is None:
        del entry["end"]
    elif end == "closeLast":
        entry["end"] = {"mode": "closeLast", "share": "0.9"}
    else:
        entry["end"]["mode"] = end.split(" ")[0]
        entry["end"]["share"] = "0.9"
    if on is not None:
        document["events"][0]["on"] = on
    counted = _counts(document)
    assert counted is not None
    if not sum(counted.values()):
        return
    declared._inputs(tmp_path, _profile(1000, 200, 650))
    declared._declared(tmp_path, document)
    outcome = run(
        tmp_path / "bundle", state_dir=tmp_path / "state", profile=tmp_path / "plans.profile.json"
    )
    assert outcome.success, outcome.stdout + outcome.stderr
    assert _made(tmp_path) == {op: count for op, count in counted.items() if count}


def test_a_condition_and_a_parents_lifetime_leave_the_counts_to_the_plan() -> None:
    limited = copy.deepcopy(declared.HISTORY_FILE)
    limited["events"][0]["when"] = "valid_from >= DATE '2025-03-01'"
    assert _counts(limited) is None
    bound = copy.deepcopy(declared.HISTORY_FILE)
    bound["history"][0]["parent"]["lifetime"] = True
    assert _counts(bound) is None


def test_a_bundle_with_no_events_reads_no_profile() -> None:
    nothing: Any = None
    assert missed_event_counts({"emits": {"plan_version": {"rows": 1850}}}, nothing) == []
