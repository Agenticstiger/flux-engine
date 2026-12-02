# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` reads a periodic table's rows per period and its kinds from the profile.

A periodic emit projected from a history takes, in each period, rows for each (version, period)
pair the history holds (ADR 0027 section 5). Its profile says how many rows it has per entity (the
relationship onto the history's natural entity is counted per entity) and, for a categorical column
of its own, how its rows divide between levels. Pinned here, on a gym whose passes have monthly dues
lines of two kinds (``dues`` and ``locker``):

* each level of the emit's one categorical column of its own is a kind of its own, which writes the
  level on its rows (``overrides``) and keeps the ``when`` the history's end marker gives;
* each kind takes a count shape per pair whose mean is the rows per pair times the level's share,
  the rows per pair being the published rows per entity over the pairs per entity a plan of the
  bundle holds, so the run's rows per pass are the published ones;
* a run of the bundle gives the published rows per pass and the published shares of the levels;
* a level histogram with a withheld cell gives one kind, and a withheld count of rows per entity
  keeps one row per pair, each with the reason;
* a table with no categorical column of its own, or with two, writes no kinds by level;
* a whole-number mean is a whole count, and a share of none gives no kind.
"""

from __future__ import annotations

import json
from collections import Counter
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from flux_engine.concordance.exposure_lines import EXPOSURE_TOLERANCE
from flux_engine.core.kernels import KERNEL_V2
from flux_engine.stages.plan import plan
from flux_engine.stages.run import run

from .test_history_date_pairs import _block, _init
from .test_history_init import _bins, _levels, _metrics, _states
from .test_init_periods_end_marker import _contract, _profile

pytestmark = pytest.mark.integration

#: The dues line's own kind: a categorical column the history does not hold.
LINE = "        - { name: line_kind, type: STRING, required: true }\n"
LINE_DIMENSION = "        - { name: line_kind, type: categorical }\n"

#: A second categorical column of the emit's own, for the case of two.
DESK = "        - { name: desk, type: STRING, required: true }\n"

#: How far a bundle's rows per pass may lie from the published ones. The pairs are counted on the
#: bundle init writes first, and the bundle it writes last differs in its kinds, so its versions are
#: another draw of the same history: the rate holds in expectation, and at 1,000 passes one draw's
#: pairs per pass lie within a few hundredths of another's. Written one row a pair, the table holds
#: about 0.57 of the published rows.
SPREAD = 0.05

#: The published rows of the dues table, its passes, and each kind's rows.
ROWS, PASSES = 10400, 1000
LEVELS = (["dues", "locker"], [6500, 3900])


def _with_columns(*lines: str) -> str:
    """The gym's contract with *lines* added to the dues table's schema and its dimensions."""
    head, fees = _contract().split("  - exposeId: pass_fee\n")
    held = "        - { name: valid_to, type: DATE, required: false }\n"
    dimension = "        - { name: tier, type: categorical }\n"
    fees = fees.replace(held, held + "".join(lines))
    names = [line.split("name: ")[1].split(",")[0] for line in lines]
    added = "".join(f"        - {{ name: {name}, type: categorical }}\n" for name in names)
    return head + "  - exposeId: pass_fee\n" + fees.replace(dimension, dimension + added)


def _per_pass(*, withheld: bool = False) -> Dict[str, Any]:
    """The dues table's rows per pass: a histogram over the passes, one parent per entity."""
    statistic = _bins(["0", "5", "10", "15", "40"], [100, 300, 400, 200], PASSES)
    if withheld:
        statistic["groups"] = [{"group": "", "status": "D"}]
    return {
        "parent": {"table": "tier_version", "columns": ["pass_id"]},
        "child": {"table": "pass_fee", "columns": ["pass_id"]},
        "statistics": [statistic],
    }


def _gym(
    *,
    counted: bool = True,
    withheld_rows: bool = False,
    cells: Optional[List[str]] = None,
    desk: bool = False,
) -> Dict[str, Any]:
    profile = _profile()
    table = profile["tables"]["pass_fee"]
    table["rowCount"] = ROWS
    statistic = _levels(LEVELS[0], LEVELS[1], ROWS)
    if cells is not None:
        group = statistic["groups"][0]
        group["cellStatus"] = cells
        group["levelCounts"] = [
            count if cell == "F" else None
            for count, cell in zip(group["levelCounts"], cells, strict=True)
        ]
    table["columns"]["line_kind"] = {"domain": "category", "statistics": [statistic]}
    if desk:
        table["columns"]["desk"] = {
            "domain": "category",
            "statistics": [_levels(["east", "west"], [5200, 5200], ROWS)],
        }
    table["columns"]["fee_id"]["metrics"] = _metrics("1", str(ROWS), ROWS)
    if counted:
        profile["relationships"] = [_per_pass(withheld=withheld_rows)]
    return profile


def _entry(tmp_path: Path, profile: Dict[str, Any], contract: str) -> Dict[str, Any]:
    result = _init(tmp_path, profile, contract)
    assert result.exit_code == 0, result.stderr
    (entry,) = _block(tmp_path)["periods"]
    return dict(entry)


def _mean(count: Any) -> Fraction:
    if isinstance(count, int):
        return Fraction(count)
    return sum(
        (
            Fraction(level) * Fraction(weight)
            for level, weight in zip(count["levels"], count["levelWeights"], strict=True)
        ),
        Fraction(0),
    )


def _planned(tmp_path: Path) -> Tuple[int, int]:
    """The dues rows and the passes a plan of the written bundle holds."""
    planned = plan(
        tmp_path / "bundle",
        state_dir=tmp_path / "state",
        profile=tmp_path / "tiers.profile.json",
        kernel=KERNEL_V2.version,
        stage=False,
    )
    assert planned.success, planned.stderr
    emits = planned.artifacts["plan_document"]["emits"]
    entities = _block(tmp_path)["history"][0]["entities"]
    return int(emits["pass_fee"]["rows"]), int(entities)


def test_each_level_of_the_tables_own_column_is_a_kind(tmp_path: Path) -> None:
    entry = _entry(tmp_path, _gym(), _with_columns(LINE))
    kinds = entry["kinds"]
    assert [kind["overrides"] for kind in kinds] == [
        {"line_kind": "dues"},
        {"line_kind": "locker"},
    ]
    assert {kind["when"] for kind in kinds} == {"status IS DISTINCT FROM 'ENDED'"}


def test_the_kinds_rows_give_the_published_rows_per_pass_and_the_shares(tmp_path: Path) -> None:
    entry = _entry(tmp_path, _gym(), _with_columns(LINE))
    means = [_mean(kind["count"]) for kind in entry["kinds"]]
    # The kinds divide each pair's rows by the published shares of the levels.
    assert means[0] / sum(means) == pytest.approx(6500 / 10400, abs=1e-6)
    rows, passes = _planned(tmp_path)
    # The plan of the bundle holds the published rows per pass: 10.4, up to the largest remainder.
    assert rows / passes == pytest.approx(ROWS / PASSES, rel=SPREAD)


def test_a_run_holds_the_published_rows_per_pass_and_shares(tmp_path: Path) -> None:
    _entry(tmp_path, _gym(), _with_columns(LINE))
    profile = tmp_path / "tiers.profile.json"
    outcome = run(tmp_path / "bundle", state_dir=tmp_path / "run", profile=profile, verify=True)
    assert outcome.success, outcome.stderr
    (stream,) = (tmp_path / "run").glob("runs/*/emits/pass_fee.ndjson")
    rows = [json.loads(line) for line in stream.read_text(encoding="utf-8").splitlines() if line]
    passes = {row[1] for row in rows}
    # The rows per pass meet the published rate within the tolerance verify holds a rate of
    # children to, and closer.
    gap = abs(Fraction(len(rows), PASSES) - Fraction(ROWS, PASSES)) / Fraction(ROWS, PASSES)
    assert gap <= EXPOSURE_TOLERANCE
    assert len(rows) / PASSES == pytest.approx(ROWS / PASSES, rel=SPREAD)
    assert len(passes) <= PASSES
    shares = Counter(row[5] for row in rows)
    assert shares["dues"] / len(rows) == pytest.approx(6500 / 10400, abs=0.01)
    assert set(shares) == {"dues", "locker"}


def test_the_rows_per_pass_are_read_and_say_how(tmp_path: Path) -> None:
    profile = _gym()
    states = _states(_init(tmp_path, profile, _with_columns(LINE)))
    state = states["/relationships/0/statistics/0"]
    assert state["state"] == "used"
    assert "rows per pair" in state["note"]
    assert states["/tables/pass_fee/columns/line_kind/statistics/0"]["state"] == "used"


def test_a_withheld_cell_gives_one_kind_of_the_published_rows(tmp_path: Path) -> None:
    entry = _entry(tmp_path, _gym(cells=["F", "D"]), _with_columns(LINE))
    (kind,) = entry["kinds"]
    assert "overrides" not in kind
    rows, passes = _planned(tmp_path)
    assert rows / passes == pytest.approx(ROWS / PASSES, rel=SPREAD)


def test_withheld_rows_per_pass_keep_one_kind_of_one_row(tmp_path: Path) -> None:
    # Kinds drawn one by one would give a pair no row or several: without a rate, one row a pair.
    result = _init(tmp_path, _gym(withheld_rows=True), _with_columns(LINE))
    assert result.exit_code == 0, result.stderr
    (entry,) = _block(tmp_path)["periods"]
    assert entry["kinds"] == [{"count": 1, "when": "status IS DISTINCT FROM 'ENDED'"}]
    assert any(
        "line_kind" in line and "rows per pair are not read" in line
        for line in result.stdout.splitlines()
    )


def test_no_count_of_rows_per_pass_keeps_one_kind_of_one_row(tmp_path: Path) -> None:
    entry = _entry(tmp_path, _gym(counted=False), _with_columns(LINE))
    assert entry["kinds"] == [{"count": 1, "when": "status IS DISTINCT FROM 'ENDED'"}]


def test_a_level_the_column_does_not_declare_writes_no_kinds_by_level(tmp_path: Path) -> None:
    # The contract declares the kinds; a published level outside them is no value of the column.
    declared = LINE.replace("type: STRING", "type: \"enum('dues', 'locker')\"")
    profile = _gym()
    statistic = profile["tables"]["pass_fee"]["columns"]["line_kind"]["statistics"][0]
    statistic["levels"] = ["dues", "towel"]
    result = _init(tmp_path, profile, _with_columns(declared))
    assert result.exit_code == 0, result.stderr
    (entry,) = _block(tmp_path)["periods"]
    (kind,) = entry["kinds"]
    assert "overrides" not in kind


def test_two_columns_of_its_own_write_no_kinds_by_level(tmp_path: Path) -> None:
    result = _init(tmp_path, _gym(desk=True), _with_columns(LINE, DESK))
    assert result.exit_code == 0, result.stderr
    (entry,) = _block(tmp_path)["periods"]
    (kind,) = entry["kinds"]
    assert "overrides" not in kind
    said = [line for line in result.stdout.splitlines() if "pass_fee: periods kinds" in line]
    assert any("line_kind" in line and "desk" in line for line in said)


def test_a_table_with_no_column_of_its_own_writes_one_kind(tmp_path: Path) -> None:
    profile = _gym()
    del profile["tables"]["pass_fee"]["columns"]["line_kind"]
    entry = _entry(tmp_path, profile, _contract())
    (kind,) = entry["kinds"]
    assert "overrides" not in kind
    rows, passes = _planned(tmp_path)
    assert rows / passes == pytest.approx(ROWS / PASSES, rel=SPREAD)


@pytest.mark.parametrize(
    ("mean", "shape"),
    [
        (Fraction(29, 20), {"levels": ["1", "2"], "levelWeights": ["0.55", "0.45"]}),
        (Fraction(3, 10), {"levels": ["0", "1"], "levelWeights": ["0.7", "0.3"]}),
        (Fraction(2), 2),
        (Fraction(0), None),
        (Fraction(1, 3), {"levels": ["0", "1"], "levelWeights": ["0.666666667", "0.333333333"]}),
    ],
    ids=["between-one-and-two", "below-one", "whole", "none", "a-third"],
)
def test_a_count_shape_has_the_mean_and_the_least_spread(mean: Fraction, shape: Any) -> None:
    from flux_engine.author.projection import count_shape

    assert count_shape(mean) == shape


def test_the_profile_file_keeps_its_bytes(tmp_path: Path) -> None:
    # Reading the levels and the rows per pass moves the profile's statistics between the used and
    # unused lists of the ledger, never the document the bundle pins.
    _entry(tmp_path, _gym(), _with_columns(LINE))
    written = (tmp_path / "tiers.profile.json").read_bytes()
    assert json.loads(written) == json.loads(json.dumps(_gym()))


def test_versions_that_change_inside_a_month_keep_the_rows_per_pass(tmp_path: Path) -> None:
    # A pass whose tier changes inside a month holds both versions there (match: overlap), so
    # that month has two pairs; the pairs a plan counts hold them, and the rows per pass stay
    # the published ones.
    _entry(tmp_path, _gym(), _with_columns(LINE))
    profile = tmp_path / "tiers.profile.json"
    outcome = run(tmp_path / "bundle", state_dir=tmp_path / "run", profile=profile)
    assert outcome.success, outcome.stderr
    (stream,) = (tmp_path / "run").glob("runs/*/emits/pass_fee.ndjson")
    rows = [json.loads(line) for line in stream.read_text(encoding="utf-8").splitlines() if line]
    versions: Dict[Tuple[Any, Any], set[Any]] = {}
    for row in rows:
        versions.setdefault((row[1], row[2]), set()).add((row[3], row[4]))
    overlapping = [cell for cell, held in versions.items() if len(held) > 1]
    assert overlapping, "some pass changes its version inside a month"
    gap = abs(Fraction(len(rows), PASSES) - Fraction(ROWS, PASSES)) / Fraction(ROWS, PASSES)
    assert gap <= SPREAD


def _counted(count: int, nulls: int) -> Dict[str, Any]:
    """A category column's count and nullCount metrics."""
    held = _metrics("0", "0", count)["count"]
    return {
        "count": held,
        "nullCount": dict(held, definition="nullCount/1", value=nulls),
    }


#: The line's kind, optional: a row may hold no kind.
NULLABLE = LINE.replace("required: true", "required: false")


def test_a_column_that_may_hold_null_writes_no_kinds_by_level(tmp_path: Path) -> None:
    # A kind writes its level on every row it takes, so the column's NULLs would be lost.
    profile = _gym()
    column = profile["tables"]["pass_fee"]["columns"]["line_kind"]
    column["metrics"] = _counted(7800, 2600)
    column["statistics"] = [_levels(LEVELS[0], [4875, 2925], 7800)]
    result = _init(tmp_path, profile, _with_columns(NULLABLE))
    assert result.exit_code == 0, result.stderr
    (entry,) = _block(tmp_path)["periods"]
    (kind,) = entry["kinds"]
    assert "overrides" not in kind
    assert any(
        "line_kind" in line and "NULL" in line
        for line in result.stdout.splitlines()
        if "pass_fee: periods kinds" in line
    )


def test_an_optional_column_published_with_no_null_is_split(tmp_path: Path) -> None:
    profile = _gym()
    column = profile["tables"]["pass_fee"]["columns"]["line_kind"]
    column["metrics"] = _counted(ROWS, 0)
    entry = _entry(tmp_path, profile, _with_columns(NULLABLE))
    assert [kind["overrides"] for kind in entry["kinds"]] == [
        {"line_kind": "dues"},
        {"line_kind": "locker"},
    ]


def _with_mean(profile: Dict[str, Any], rows: int) -> Dict[str, Any]:
    """*profile* whose rows per pass are a published mean beside the histogram."""
    mean = {
        "definition": "mean/1",
        "sampleSize": profile["relationships"][0]["statistics"][0]["sampleSize"],
        "disclosure": "acro-default",
        "groups": [{"group": "", "k": PASSES, "Sx": str(rows * 65536), "status": "F"}],
    }
    profile["relationships"][0]["statistics"].append(mean)
    return profile


def test_a_published_mean_gives_the_rows_per_pass(tmp_path: Path) -> None:
    # The mean is read before the row count: a mean of 8.2 rows per pass beside 10.4 rows.
    profile = _with_mean(_gym(), 8200)
    states = _states(_init(tmp_path, profile, _with_columns(LINE)))
    assert states["/relationships/0/statistics/1"]["state"] == "used"
    assert states["/tables/pass_fee/rowCount"]["state"] == "unused"
    rows, passes = _planned(tmp_path)
    assert rows / passes == pytest.approx(8.2, rel=SPREAD)


def test_no_row_per_pass_keeps_the_kinds_and_says_why(tmp_path: Path) -> None:
    profile = _with_mean(_gym(), 0)
    result = _init(tmp_path, profile, _with_columns(LINE))
    assert result.exit_code == 0, result.stderr
    (entry,) = _block(tmp_path)["periods"]
    assert sum(_mean(kind["count"]) for kind in entry["kinds"]) == pytest.approx(1, abs=1e-6)
    assert any("counts no row" in line for line in result.stdout.splitlines())


#: A large table beside the gym's, which reads no history.
TOWELS = """\
  - exposeId: towel_log
    kind: table
    binding:
      platform: local
      format: parquet
      location: { path: ./out/towel_log.parquet }
    contract:
      schema:
        - { name: towel_id, type: INT, required: true }
    semantics:
      entities:
        - { name: towel, type: primary, expr: towel_id }
"""


def test_a_large_table_beside_the_history_keeps_the_rows_per_pass(tmp_path: Path) -> None:
    # The pairs are counted over the history's entities, whatever the rows of the other tables.
    profile = _gym()
    profile["tables"]["towel_log"] = {
        "rowCount": 3_000_000,
        "columns": {
            "towel_id": {"domain": "number", "metrics": _metrics("1", "3000000", 3_000_000)}
        },
    }
    _entry(tmp_path, profile, _with_columns(LINE) + TOWELS)
    rows, passes = _planned(tmp_path)
    assert rows / passes == pytest.approx(ROWS / PASSES, rel=SPREAD)


@pytest.mark.parametrize(
    ("entities", "scale"),
    [([1000], None), ([2000], None), ([50_000], "0.04"), ([3000, 70_000], "0.0285")],
    ids=["few", "at-the-bound", "many", "the-largest-history"],
)
def test_the_pairs_are_counted_over_at_most_so_many_entities(
    entities: List[int], scale: Optional[str]
) -> None:
    from flux_engine.author.bundle import _counting_scale

    assert _counting_scale(entities) == scale


@pytest.mark.parametrize(
    ("declared", "levels"),
    [
        ("INT", ["1.0", "2.0"]),
        ("INT", ["1E+100", "2"]),
        ('"DECIMAL(5,1)"', ["1.50", "2.50"]),
        ('"DECIMAL(5,1)"', ["123456", "2"]),
        ("BOOL", ["False", "True"]),
    ],
    ids=[
        "a-whole-number-spelled-with-a-point",
        "past-any-whole-number",
        "finer-than-the-scale",
        "wider-than-the-precision",
        "a-bool-spelled-otherwise",
    ],
)
def test_a_level_the_plan_cannot_write_keeps_the_projection(
    tmp_path: Path, declared: str, levels: List[str]
) -> None:
    # The plan reads an override as the column's value; a level it cannot read writes no kind by
    # level, and the periods entry stays.
    profile = _gym()
    statistic = profile["tables"]["pass_fee"]["columns"]["line_kind"]["statistics"][0]
    statistic["levels"] = levels
    result = _init(tmp_path, profile, _with_columns(LINE.replace("STRING", declared)))
    assert result.exit_code == 0, result.stderr
    (entry,) = _block(tmp_path)["periods"]
    (kind,) = entry["kinds"]
    assert "overrides" not in kind
