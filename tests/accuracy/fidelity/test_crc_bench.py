# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The CRC bench's own parts: the epsilon to rho conversion, the pinned reads, the table.

Nothing here touches the network, forge, the engine's CLI or SDNist: the archive
is a small zip served from memory by a stand-in for ``urlopen`` that honours
``Range``. The bench itself runs in its own CI job (see docs/accuracy/FIDELITY-BENCH.md).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import re
import sys
import zipfile
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

from tests.accuracy.fidelity import crc_bench
from tests.accuracy.fidelity.crc_bench import (
    DELTA,
    EXCERPTS,
    Case,
    Score,
    coarsen,
    contract_text,
    eps_to_rho,
    fetch_members,
    levels_of,
    member_names,
    render_markdown,
    strip_cliques,
)

ROOT = "bundle_root"


def test_eps_to_rho_inverts_the_zcdp_to_dp_bound_and_rounds_down() -> None:
    log = math.log(1 / DELTA)
    for epsilon in (1, 5, 10):
        rho = eps_to_rho(epsilon)
        implied = float(rho) + 2 * math.sqrt(float(rho) * log)
        assert implied <= epsilon
        assert epsilon - implied < 1e-6
    assert Decimal("0.0117") < eps_to_rho(1) < Decimal("0.0118")
    assert eps_to_rho(10) < Decimal(1) < eps_to_rho(12)


def test_eps_to_rho_refuses_what_has_no_meaning() -> None:
    with pytest.raises(ValueError):
        eps_to_rho(0)
    with pytest.raises(ValueError):
        eps_to_rho(1, delta=1.5)


def test_coarsen_takes_the_lower_edge_of_the_bin_and_keeps_the_null() -> None:
    assert coarsen("AGEP", "47") == "45"
    assert coarsen("PINCP", "86000.0") == "80000"
    assert coarsen("PINCP", "-4600.0") == "-20000"
    assert coarsen("POVPIP", "499") == "475"
    assert coarsen("POVPIP", "501") == "501"
    assert coarsen("PINCP", "N") == "N"
    assert coarsen("SEX", "2") == "2"


def test_contract_text_declares_each_column_over_the_levels_it_holds() -> None:
    rows = [{"SEX": "2", "MSP": "N"}, {"SEX": "1", "MSP": "3"}]
    levels = levels_of(rows, ["SEX", "MSP"])
    assert levels == {"SEX": ["1", "2"], "MSP": ["N", "3"]}
    text = contract_text(EXCERPTS["ma2019"], levels, "ma2019.csv")
    assert "exposeId: ma2019" in text
    assert "enum('1','2')" in text and "enum('N','3')" in text


def _archive(members: Dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(f"{ROOT}/{name}", data)
    return buffer.getvalue()


class _Response:
    def __init__(
        self, data: bytes, total: int, url: str, *, first: int = 0, status: int = 206
    ) -> None:
        self._data, self._url, self.status = data, url, status
        self.headers = {"Content-Range": f"bytes {first}-{first + len(data) - 1}/{total}"}
        self.reads: list[Optional[int]] = []

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def read(self, amount: Optional[int] = None) -> bytes:
        self.reads.append(amount)
        return self._data if amount is None else self._data[:amount]

    def geturl(self) -> str:
        return self._url


def _opener(blob: bytes, calls: list[str]) -> Any:
    def open_(request: Any, timeout: Optional[float] = None) -> _Response:
        match = re.fullmatch(r"bytes=(\d+)-(\d+)", request.headers["Range"])
        assert match is not None
        first, last = int(match.group(1)), int(match.group(2))
        calls.append(request.headers["Range"])
        return _Response(
            blob[first : last + 1], len(blob), "https://example.invalid/blob", first=first
        )

    return open_


def _pins(members: Dict[str, bytes], blob: bytes) -> Dict[str, Any]:
    return {
        "archive": {"url": "https://example.invalid/archive.zip", "bytes": len(blob), "root": ROOT},
        "members": {
            name: {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
            for name, data in members.items()
        },
    }


def test_fetch_members_reads_by_range_checks_the_pin_and_caches(tmp_path: Path) -> None:
    members = {"a/one.csv": b"x,y\n1,2\n" * 50, "a/two.json": b'{"k": 1}'}
    blob = _archive(members)
    pins, calls = _pins(members, blob), []
    fetch_members(["a/one.csv"], tmp_path, pins, opener=_opener(blob, calls))
    assert (tmp_path / "a/one.csv").read_bytes() == members["a/one.csv"]
    assert not (tmp_path / "a/two.json").exists()
    assert all(call.startswith("bytes=") for call in calls) and len(calls) > 1
    before = len(calls)
    fetch_members(["a/one.csv"], tmp_path, pins, opener=_opener(blob, calls))
    assert len(calls) == before  # a cached member that matches its pin is not read again


def test_fetch_members_refuses_a_member_that_is_not_its_pin(tmp_path: Path) -> None:
    members = {"a/one.csv": b"x,y\n1,2\n"}
    blob = _archive(members)
    pins = _pins(members, blob)
    pins["members"]["a/one.csv"]["sha256"] = "0" * 64
    with pytest.raises(RuntimeError, match="not the pinned"):
        fetch_members(["a/one.csv"], tmp_path, pins, opener=_opener(blob, []))
    assert not (tmp_path / "a/one.csv").exists()


def test_fetch_members_refuses_a_member_with_no_pin(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="no pin"):
        fetch_members(["a/unpinned.csv"], tmp_path, _pins({}, b""), opener=None)


def test_every_member_the_bench_reads_has_a_pin_in_the_repository() -> None:
    pins = crc_bench.load_pins()
    for excerpt in EXCERPTS.values():
        for name in member_names(excerpt):
            assert re.fullmatch(r"[0-9a-f]{64}", pins["members"][name]["sha256"]), name
    assert pins["archive"]["url"].startswith("https://github.com/usnistgov/")


def test_the_table_lists_rows_outside_the_release_range_and_does_not_count_them() -> None:
    cases = [
        Case("ma2019 simple eps=1", 7660, "pass", "k-marginal=860", "bar"),
        Case("ma2019 simple eps=20", 0, "outside the release range", "needs rho=2", "bar"),
    ]
    table = render_markdown("CRC bench", cases)
    assert "Verdict: **passed**." in table
    assert "| ma2019 simple eps=20 | 0 | - | outside the release range |" in table
    failing = cases + [Case("weakened", 7000, "FAIL", "k-marginal=500", "bar")]
    assert "Verdict: **FAILED**." in render_markdown("CRC bench", failing)


def test_the_bar_is_the_archive_row_less_a_margin() -> None:
    aim = Score(855, 0.0, 7634)
    assert crc_bench._verdict(Score(830, 0.0, 7600), aim, 30, 0.5)
    assert not crc_bench._verdict(Score(820, 0.0, 7600), aim, 30, 0.5)
    assert not crc_bench._verdict(Score(900, 1.2, 7600), aim, 30, 0.5)
    # On the bench's own grid the unique exact matches are compared there, when it is known.
    assert not crc_bench._verdict(Score(900, 0.0, 7600, 1.2), Score(855, 0.0, 7634, 0.2), 30, 0.5)
    assert crc_bench._verdict(Score(900, 9.0, 7600, 0.4), Score(855, 0.0, 7634, 0.2), 30, 0.5)


def test_strip_cliques_leaves_the_rest_of_the_profile(tmp_path: Path) -> None:
    source, target = tmp_path / "p.json", tmp_path / "q.json"
    source.write_text(
        json.dumps({"tables": {"t": {"cliques": [1], "cliqueSelection": {}, "columns": {"a": 1}}}}),
        encoding="utf-8",
    )
    strip_cliques(source, target, "t")
    assert json.loads(target.read_text(encoding="utf-8")) == {
        "tables": {"t": {"columns": {"a": 1}}}
    }


def test_the_bench_imports_no_sdnist() -> None:
    assert not any(name == "sdnist" or name.startswith("sdnist.") for name in sys.modules)
    source = Path(crc_bench.__file__).read_text(encoding="utf-8")
    assert not re.search(r"^\s*(import|from)\s+sdnist\b", source, re.MULTILINE)


def _release_options() -> Any:
    return argparse.Namespace(forge="fluid")


def test_a_release_whose_aim_selection_is_refused_is_made_again_with_mst(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "eps5").mkdir()
    commands: list[list[str]] = []

    def fake_run(command: Any, cwd: Path, log: Path, *, label: str) -> None:
        commands.append(list(command))
        if "--clique-method" not in command:
            raise crc_bench.CommandFailed(
                "release exited 1: ...tail only",
                "noise\nprofile_release_selection_failed\nmore noise after it",
            )

    monkeypatch.setattr(crc_bench, "run", fake_run)
    method = crc_bench.release_profile(
        _release_options(),
        EXCERPTS["ma2019"],
        tmp_path,
        tmp_path / "log",
        "c.yaml",
        "s.csv",
        "r.yml",
        "eps5",
        Decimal("0.0118"),
    )
    assert method == crc_bench.Release("mst", fallback=True)
    assert commands[1][-2:] == ["--clique-method", "mst"]
    assert "--rho" in commands[0] and commands[0][commands[0].index("--rho") + 1] == "0.0118"


def test_another_failure_of_the_release_is_not_retried(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "eps1").mkdir()
    calls: list[int] = []

    def fake_run(command: Any, cwd: Path, log: Path, *, label: str) -> None:
        calls.append(1)
        raise RuntimeError("release exited 2: a different refusal")

    monkeypatch.setattr(crc_bench, "run", fake_run)
    with pytest.raises(RuntimeError, match="different refusal"):
        crc_bench.release_profile(
            _release_options(),
            EXCERPTS["ma2019"],
            tmp_path,
            tmp_path / "log",
            "c.yaml",
            "s.csv",
            "r.yml",
            "eps1",
            Decimal("0.0117"),
        )
    assert calls == [1]


def test_a_large_budget_goes_straight_to_mst(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "eps10").mkdir()
    commands: list[list[str]] = []
    monkeypatch.setattr(
        crc_bench, "run", lambda command, cwd, log, *, label: commands.append(list(command))
    )
    method = crc_bench.release_profile(
        _release_options(),
        EXCERPTS["ma2019"],
        tmp_path,
        tmp_path / "log",
        "c.yaml",
        "s.csv",
        "r.yml",
        "eps10",
        Decimal("0.9815"),
    )
    assert method == crc_bench.Release("mst", fallback=False) and len(commands) == 1
    assert commands[0][-2:] == ["--clique-method", "mst"]


def test_a_release_that_aim_made_is_not_a_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "eps1").mkdir()
    monkeypatch.setattr(crc_bench, "run", lambda command, cwd, log, *, label: None)
    released = crc_bench.release_profile(
        _release_options(),
        EXCERPTS["ma2019"],
        tmp_path,
        tmp_path / "log",
        "c.yaml",
        "s.csv",
        "r.yml",
        "eps1",
        Decimal("0.0117"),
    )
    assert released == crc_bench.Release("aim", fallback=False)


def _cases() -> list[Case]:
    return [
        Case("ma2019 simple eps=1", 7660, "pass", "k=832", "bar", cliques="AIM"),
        Case(
            "ma2019 simple eps=5", 7660, "pass", "k=850", "bar", cliques="MST (after AIM refusal)"
        ),
        Case("ma2019 simple eps=10", 7660, "pass", "k=854", "bar", cliques="MST"),
        Case(
            "ma2019 simple eps=1 weakened (cliques removed)",
            7660,
            "caught",
            "k=345",
            "bar",
            cliques="none",
        ),
        Case("ma2019 simple eps=20", 0, "outside the release range", "needs rho=2", "bar"),
    ]


def test_the_table_names_the_clique_method_of_every_row() -> None:
    table = render_markdown("CRC bench", _cases())
    assert "| Case | n | Cliques | Result | Measured | Criterion |" in table
    assert "| ma2019 simple eps=1 | 7,660 | AIM | pass |" in table
    assert "| ma2019 simple eps=5 | 7,660 | MST (after AIM refusal) | pass |" in table
    assert "| ma2019 simple eps=20 | 0 | - | outside the release range |" in table


def test_the_summary_counts_the_methods_and_the_fallbacks() -> None:
    cases = _cases()
    assert crc_bench.clique_summary(cases) == "cliques: 1 AIM, 2 MST (fallback after refusal: 1)"
    table = render_markdown("CRC bench", cases)
    assert "cliques: 1 AIM, 2 MST (fallback after refusal: 1)" in table
    assert crc_bench.clique_summary([]) == "cliques: 0 AIM, 0 MST (fallback after refusal: 0)"


def test_the_json_carries_the_method_of_every_case() -> None:
    rows = [case.to_json() for case in _cases()]
    assert [row["cliques"] for row in rows][:3] == ["AIM", "MST (after AIM refusal)", "MST"]
    assert rows[4]["cliques"] == "-"


# ---------------------------------------------------------------------------
# a program that hangs or fails leaves its log
# ---------------------------------------------------------------------------


def test_a_command_past_its_timeout_is_killed_and_its_output_logged(tmp_path: Path) -> None:
    log = tmp_path / "bench.log"
    code = "import time; print('partial output', flush=True); time.sleep(60)"
    with pytest.raises(crc_bench.CommandFailed, match="timed out after 1"):
        crc_bench.run([sys.executable, "-c", code], tmp_path, log, label="sleeper", timeout=1)
    assert "partial output" in log.read_text(encoding="utf-8")


def test_a_failed_command_is_logged_and_so_is_one_that_succeeded(tmp_path: Path) -> None:
    log = tmp_path / "bench.log"
    crc_bench.run([sys.executable, "-c", "print('fine')"], tmp_path, log, label="ok")
    assert "fine" in log.read_text(encoding="utf-8")
    with pytest.raises(crc_bench.CommandFailed):
        crc_bench.run(
            [sys.executable, "-c", "import sys; print('bad'); sys.exit(3)"],
            tmp_path,
            log,
            label="bad",
        )
    assert "bad" in log.read_text(encoding="utf-8")


def test_the_default_timeouts_follow_the_kind_of_command() -> None:
    assert crc_bench.default_timeout("release eps1 (aim)") == 25 * 60
    assert crc_bench.default_timeout("sdnist aim_e_1_simple.csv") == 10 * 60
    assert crc_bench.default_timeout("init generated") == 10 * 60


def test_tool_version_refuses_an_empty_output() -> None:
    with pytest.raises(RuntimeError, match="printed no version"):
        crc_bench.tool_version([sys.executable, "-c", "pass"])
    assert crc_bench.tool_version([sys.executable, "-c", "print('a'); print('1.2.3')"]) == "1.2.3"


def _bench_options(tmp_path: Path) -> argparse.Namespace:
    return argparse.Namespace(
        excerpt="ma2019",
        eps=[1, 5],
        workdir=tmp_path / "work",
        out=tmp_path / "out",
        fluxsim="fluxsim",
        forge="fluid",
        sdnist_python="python",
        margin=75,
        uem_margin=0.5,
    )


def test_a_failure_partway_still_writes_the_rows_scored_so_far(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rows = [{"A": "1"}, {"A": "2"}]
    monkeypatch.setattr(crc_bench, "fetch_members", lambda *a, **k: None)
    monkeypatch.setattr(crc_bench, "load_pins", lambda: {})
    monkeypatch.setattr(crc_bench, "features_of", lambda cache, excerpt: ["A"])
    monkeypatch.setattr(crc_bench, "read_excerpt", lambda path, features: rows)
    monkeypatch.setattr(crc_bench, "run", lambda *a, **k: None)
    monkeypatch.setattr(crc_bench, "tool_version", lambda command: "1.0")
    monkeypatch.setattr(crc_bench, "read_report", lambda path: Score(900, 0.0, 2))
    monkeypatch.setattr(crc_bench, "strip_cliques", lambda *a, **k: None)
    monkeypatch.setattr(
        crc_bench, "release_profile", lambda *a, **k: crc_bench.Release("aim", False)
    )
    monkeypatch.setattr(crc_bench, "_generate", lambda *a, **k: (tmp_path / "g.csv", 2, 0.1))
    monkeypatch.setattr(crc_bench, "grid_score", lambda score, *a, **k: score)
    calls: list[int] = []

    def fake_score(*args: Any, **kwargs: Any) -> Score:
        calls.append(1)
        # AIM row, generated row and the weakened row of epsilon 1 score; epsilon 5 then fails
        # at its generated row, the fifth call (the fourth is its AIM row).
        if len(calls) > 4:
            raise crc_bench.CommandFailed("sdnist exited 1: boom", "boom")
        return Score(100 if len(calls) == 3 else 900, 0.0, 2)

    monkeypatch.setattr(crc_bench, "sdnist_score", fake_score)
    options = _bench_options(tmp_path)
    with pytest.raises(crc_bench.CommandFailed, match="boom"):
        crc_bench.bench(options)
    document = json.loads((options.out / "crc-ma2019.json").read_text(encoding="utf-8"))
    assert "boom" in document["error"]
    assert [case["result"] for case in document["cases"]] == [
        "pass",
        "caught",
        "caught",
    ]
    table = (options.out / "crc-ma2019.md").read_text(encoding="utf-8")
    assert "Verdict: **FAILED**." in table and "boom" in table
    assert "| ma2019 simple eps=1 |" in table


# ---------------------------------------------------------------------------
# the unique exact matches on the bench's own grid
# ---------------------------------------------------------------------------


def test_the_grid_unique_exact_matches_count_unique_target_rows_a_row_matches() -> None:
    target = [{"A": "1"}, {"A": "2"}, {"A": "2"}, {"A": "3"}, {"A": "4"}]
    # Unique in the target: 1, 3, 4. Generated rows hold 1 and 2 and 2 again.
    synthetic = [{"A": "1"}, {"A": "2"}, {"A": "2"}]
    assert crc_bench.unique_exact_match_percent(target, synthetic, ["A"]) == pytest.approx(33.33)
    assert crc_bench.unique_exact_match_percent([{"A": "1"}] * 2, synthetic, ["A"]) == 0.0


# ---------------------------------------------------------------------------
# the unique exact matches gate sits above the draw-to-draw spread
# ---------------------------------------------------------------------------


def _world(count: int, offset: int = 0) -> list:
    """*count* distinct records over two columns, so each is unique in itself."""
    return [{"A": str(offset + index), "B": str(index % 7)} for index in range(count)]


def test_the_uem_tolerance_is_the_margin_plus_a_number_of_spreads() -> None:
    assert crc_bench.uem_tolerance(0.5, 0.1, 3.0) == pytest.approx(0.8)
    assert crc_bench.uem_tolerance(0.5, 0.0, 3.0) == pytest.approx(0.5)
    assert crc_bench.uem_tolerance(0.5, 0.117, 2.0) == pytest.approx(0.73)


def test_each_route_has_the_tolerance_its_own_measured_spread_gives() -> None:
    assert crc_bench.DEFAULT_UEM_MARGIN == 0.5
    assert crc_bench.UEM_NOISE_Z >= 2
    assert 0 < crc_bench.UEM_NOISE_SD_AIM < crc_bench.UEM_NOISE_SD_MST
    assert crc_bench.UEM_TOLERANCE_MST == crc_bench.uem_tolerance(
        crc_bench.DEFAULT_UEM_MARGIN, crc_bench.UEM_NOISE_SD_MST, crc_bench.UEM_NOISE_Z
    )
    assert crc_bench.UEM_TOLERANCE_AIM == crc_bench.uem_tolerance(
        crc_bench.DEFAULT_UEM_MARGIN, crc_bench.UEM_NOISE_SD_AIM, crc_bench.UEM_NOISE_Z
    )
    assert crc_bench.UEM_TOLERANCE_MST == 0.86 and crc_bench.UEM_TOLERANCE_AIM == 0.56


def test_the_tolerance_follows_the_route_the_release_used() -> None:
    assert crc_bench.route_tolerance("AIM") == crc_bench.UEM_TOLERANCE_AIM
    assert crc_bench.route_tolerance("MST") == crc_bench.UEM_TOLERANCE_MST
    assert crc_bench.route_tolerance(crc_bench.FALLBACK_LABEL) == crc_bench.UEM_TOLERANCE_MST


@pytest.mark.parametrize("label", ["-", "", "aim", "none", "AIM (x)"])
def test_a_route_the_bench_does_not_know_is_refused_not_given_the_wider_bar(label: str) -> None:
    with pytest.raises(ValueError, match="route"):
        crc_bench.route_tolerance(label)


def test_a_share_of_0_60_fails_an_aim_cell_and_passes_an_mst_cell() -> None:
    aim = Score(901, 0.0, 9275, 0.0)
    measured = Score(900, 0.0, 9275, 0.60)
    for route, expected in (("AIM", "FAIL"), ("MST", "pass"), (crc_bench.FALLBACK_LABEL, "pass")):
        case = crc_bench.judge_cell(
            "ma2019", 1, "ma2019 simple eps=1", 100, measured, aim, None, "bar", route,
            margin=75, uem_margin=crc_bench.route_tolerance(route),
        )  # fmt: skip
        assert case.result == expected, route


def test_an_explicit_uem_margin_overrides_both_routes() -> None:
    assert crc_bench.cell_uem_margin(0.3, "AIM") == 0.3
    assert crc_bench.cell_uem_margin(0.3, "MST") == 0.3
    assert crc_bench.cell_uem_margin(None, "AIM") == crc_bench.UEM_TOLERANCE_AIM
    assert crc_bench.cell_uem_margin(None, "MST") == crc_bench.UEM_TOLERANCE_MST


def test_the_worst_measured_draws_pass_the_mst_tolerance() -> None:
    # Highest grid shares seen in the repeated draws of an MST cell (tx2019 and ma2019 at
    # epsilon 5 and 10), against AIM rows that sit at 0.00%.
    aim = Score(901, 0.07, 9275, 0.0)
    for worst in crc_bench.WORST_MEASURED_UEM:
        measured = Score(850, 0.06, 9275, worst)
        assert crc_bench._verdict(measured, aim, 75, crc_bench.UEM_TOLERANCE_MST), worst
    # The draw that turned a run red before the tolerance followed the spread.
    assert 0.54 in crc_bench.WORST_MEASURED_UEM
    assert not crc_bench._verdict(
        Score(852, 0.07, 9275, 0.54), aim, 75, crc_bench.DEFAULT_UEM_MARGIN
    )
    # The highest AIM-route draws (ma2019, tx2019, national2019 at epsilon 1) pass the AIM bar.
    for worst in crc_bench.WORST_MEASURED_UEM_AIM:
        assert crc_bench._verdict(
            Score(850, 0.0, 9275, worst), aim, 75, crc_bench.UEM_TOLERANCE_AIM
        )


def test_the_tolerance_keeps_the_k_marginal_bar_at_75() -> None:
    assert crc_bench.DEFAULT_MARGIN == 75
    aim = Score(901, 0.07, 9275, 0.0)
    assert crc_bench._verdict(Score(826, 0.0, 9275, 0.0), aim, 75, crc_bench.UEM_TOLERANCE_MST)
    assert not crc_bench._verdict(Score(825, 0.0, 9275, 0.0), aim, 75, crc_bench.UEM_TOLERANCE_MST)


def test_memorised_rows_copy_a_share_of_the_real_rows_into_the_generated_rows() -> None:
    real, generated = _world(1000), _world(1000, offset=5000)
    mixed = crc_bench.memorised_rows(real, generated, 0.02)
    assert len(mixed) == len(generated)
    copied = [row for row in mixed if row in real]
    assert len(copied) == 20
    assert [row for row in mixed if row not in real] == generated[:980]
    # The same inputs give the same rows.
    assert crc_bench.memorised_rows(real, generated, 0.02) == mixed
    assert crc_bench.memorised_rows(real, generated, 0.0) == generated


def test_a_memorising_route_fails_the_default_gate_and_a_clean_one_passes() -> None:
    real, clean = _world(2000), _world(2000, offset=9000)
    features = ["A", "B"]
    aim = Score(900, 0.0, 2000, 0.0)
    share = crc_bench.MEMORISED_SHARE
    clean_share = crc_bench.unique_exact_match_percent(real, clean, features)
    assert clean_share == 0.0
    mixed = crc_bench.memorised_rows(real, clean, share)
    leaked = crc_bench.unique_exact_match_percent(real, mixed, features)
    assert leaked == pytest.approx(share * 100)
    for tolerance in (crc_bench.UEM_TOLERANCE_AIM, crc_bench.UEM_TOLERANCE_MST):
        assert crc_bench._verdict(Score(900, 0.0, 2000, clean_share), aim, 75, tolerance)
        assert not crc_bench._verdict(Score(900, 0.0, 2000, leaked), aim, 75, tolerance)
        # The share is what the gate must catch: above the tolerance with room to spare.
        assert share * 100 >= 2 * tolerance


def test_the_memorising_row_is_caught_by_the_gate_and_fails_a_gate_that_cannot_see_it() -> None:
    real, clean = _world(2000), _world(2000, offset=9000)
    aim = Score(900, 0.0, 2000, 0.0)

    def case(uem_margin: float) -> Case:
        return crc_bench.memorising_case(
            "ma2019 simple eps=1", real, clean, ["A", "B"], aim, "bar",
            margin=75, uem_margin=uem_margin,
        )  # fmt: skip

    for route in ("AIM", "MST"):
        caught = case(crc_bench.route_tolerance(route))
        assert caught.result == crc_bench.CAUGHT and not caught.failed, route
        assert "memorising" in caught.case and "2% of the real rows copied" in caught.case
        assert caught.cliques == "none"
    blind = case(100.0)
    assert blind.result == "FAIL" and blind.failed


# ---------------------------------------------------------------------------
# the range reads check what the server answered
# ---------------------------------------------------------------------------

URL = "https://example.invalid/archive.zip"


def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(crc_bench.time, "sleep", lambda seconds: None)


def test_a_server_that_ignores_range_is_refused_before_the_body_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fast(monkeypatch)
    blob = b"0123456789" * 100
    seen: list[_Response] = []

    def opener(request: Any, timeout: Optional[float] = None) -> _Response:
        response = _Response(blob, len(blob), URL, status=200)
        response.headers = {}
        seen.append(response)
        return response

    with pytest.raises(RuntimeError, match="206"):
        crc_bench.RangeFile(URL, opener=opener)
    assert seen and all(not response.reads for response in seen)


def test_a_read_that_answers_a_different_range_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fast(monkeypatch)
    blob = bytes(range(256)) * 4
    good = _opener(blob, [])

    def opener(request: Any, timeout: Optional[float] = None) -> _Response:
        if request.headers["Range"] == "bytes=0-0":
            return good(request, timeout)
        return _Response(blob[:10], len(blob), URL, first=5)

    file = crc_bench.RangeFile(URL, opener=opener)
    with pytest.raises(RuntimeError, match="Content-Range"):
        file.read(10)


def test_a_body_longer_than_the_request_is_refused_after_reading_one_byte_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fast(monkeypatch)
    blob = bytes(range(256)) * 4
    good = _opener(blob, [])
    responses: list[_Response] = []

    def opener(request: Any, timeout: Optional[float] = None) -> _Response:
        if request.headers["Range"] == "bytes=0-0":
            return good(request, timeout)
        response = _Response(blob[:20], len(blob), URL, first=0)
        response.headers = {"Content-Range": f"bytes 0-9/{len(blob)}"}
        responses.append(response)
        return response

    file = crc_bench.RangeFile(URL, opener=opener)
    buffer = bytearray(10)
    with pytest.raises(RuntimeError, match="more than"):
        file.readinto(buffer)
    assert responses[0].reads == [11]


def test_the_first_probe_is_retried_and_an_incomplete_read_is_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import http.client

    _fast(monkeypatch)
    blob = bytes(range(256)) * 4
    good = _opener(blob, [])
    attempts = {"probe": 0, "read": 0}

    def opener(request: Any, timeout: Optional[float] = None) -> _Response:
        if request.headers["Range"] == "bytes=0-0":
            attempts["probe"] += 1
            if attempts["probe"] < 3:
                raise OSError("reset")
            return good(request, timeout)
        attempts["read"] += 1
        if attempts["read"] == 1:
            raise http.client.IncompleteRead(b"", 5)
        return good(request, timeout)

    file = crc_bench.RangeFile(URL, opener=opener)
    assert file.size == len(blob) and attempts["probe"] == 3
    assert file.read(10) == blob[:10] and attempts["read"] == 2


def test_a_retry_after_an_http_error_starts_again_from_the_original_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import urllib.error

    _fast(monkeypatch)
    blob = bytes(range(256)) * 4
    urls: list[str] = []

    def opener(request: Any, timeout: Optional[float] = None) -> _Response:
        urls.append(request.full_url)
        first, last = (int(n) for n in request.headers["Range"][6:].split("-"))
        if request.full_url == URL:
            return _Response(
                blob[first : last + 1], len(blob), "https://signed.invalid/blob?sig=1", first=first
            )
        raise urllib.error.HTTPError(request.full_url, 403, "expired", {}, None)  # type: ignore[arg-type]

    file = crc_bench.RangeFile(URL, opener=opener)
    urls.clear()
    assert file.read(4) == blob[:4]
    # The signed address answers 403 once it has gone stale; the next attempt resolves afresh.
    assert urls == ["https://signed.invalid/blob?sig=1", URL]


def test_an_archive_of_another_size_than_the_pin_is_refused(tmp_path: Path) -> None:
    members = {"a/one.csv": b"x,y\n1,2\n"}
    blob = _archive(members)
    pins = _pins(members, blob)
    pins["archive"]["bytes"] = len(blob) + 1
    with pytest.raises(RuntimeError, match="archive is"):
        fetch_members(["a/one.csv"], tmp_path, pins, opener=_opener(blob, []))


def test_a_member_whose_size_is_not_its_pin_is_refused_before_it_is_decompressed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    members = {"a/one.csv": b"x,y\n1,2\n" * 20}
    blob = _archive(members)
    pins = _pins(members, blob)
    pins["members"]["a/one.csv"]["bytes"] = 5
    reads: list[str] = []
    original = zipfile.ZipFile.read

    def spy(self: zipfile.ZipFile, name: Any, pwd: Any = None) -> bytes:
        reads.append(str(name))
        return original(self, name, pwd)

    monkeypatch.setattr(zipfile.ZipFile, "read", spy)
    with pytest.raises(RuntimeError, match="bytes"):
        fetch_members(["a/one.csv"], tmp_path, pins, opener=_opener(blob, []))
    assert reads == []


def test_a_member_path_that_escapes_the_cache_is_refused(tmp_path: Path) -> None:
    members = {"../outside.csv": b"x"}
    blob = _archive({"b/ok.csv": b"x"})
    pins = _pins(members, blob)
    cache = tmp_path / "cache"
    with pytest.raises(RuntimeError, match="outside the cache"):
        fetch_members(["../outside.csv"], cache, pins, opener=_opener(blob, []))
    assert not (tmp_path / "outside.csv").exists()


# ---------------------------------------------------------------------------
# known gaps: a listed cell that fails is reported, and one that passes is an error
# ---------------------------------------------------------------------------

GAP_REASON = "AIM clique selection fails in OpenDP 0.16.0 at this rho; the route falls back to MST"


def test_the_known_gaps_name_exactly_the_two_national_cells() -> None:
    assert set(crc_bench.KNOWN_GAPS) == {
        ("national2019", "simple", 5),
        ("national2019", "simple", 10),
    }
    assert set(crc_bench.KNOWN_GAPS.values()) == {GAP_REASON}


def test_a_listed_cell_that_fails_the_bar_is_a_known_gap_and_not_a_failure() -> None:
    aim, measured = Score(829, 0.0, 27253), Score(739, 0.0, 27253)
    case = crc_bench.judge_cell(
        "national2019", 5, "national2019 simple eps=5", 27253, measured, aim, None, "bar", "MST",
        margin=75, uem_margin=0.5,
    )  # fmt: skip
    assert case.result == "KNOWN GAP" and not case.failed
    assert case.gap == "90 points below AIM"
    assert GAP_REASON in case.measured and "90 points below AIM" in case.measured
    assert case.to_json()["gap"] == "90 points below AIM"


def test_a_listed_cell_that_misses_on_uem_only_reports_the_gap_in_uem_points() -> None:
    aim, measured = Score(829, 0.0, 27253, 0.0), Score(800, 0.0, 27253, 0.7)
    case = crc_bench.judge_cell(
        "national2019", 5, "national2019 simple eps=5", 27253, measured, aim, None, "bar", "MST",
        margin=75, uem_margin=0.5,
    )  # fmt: skip
    assert case.result == "KNOWN GAP" and case.gap == "0.7 points above AIM on UEM"
    assert "points below AIM" not in case.measured and case.gap in case.measured
    assert case.to_json()["gap"] == "0.7 points above AIM on UEM"
    assert case.gap in crc_bench.known_gap_summary([case])
    assert "points below" not in crc_bench.known_gap_summary([case])


def test_a_listed_cell_that_misses_on_both_reports_both_gaps() -> None:
    aim, measured = Score(829, 0.0, 27253, 0.0), Score(739, 0.0, 27253, 0.7)
    case = crc_bench.judge_cell(
        "national2019", 10, "national2019 simple eps=10", 27253, measured, aim, None, "bar", "MST",
        margin=75, uem_margin=0.5,
    )  # fmt: skip
    assert case.gap == "90 points below AIM; 0.7 points above AIM on UEM"
    assert case.to_json()["gap"] == case.gap


def test_a_listed_cell_that_passes_the_bar_turns_the_run_red() -> None:
    aim, measured = Score(829, 0.0, 27253), Score(800, 0.0, 27253)
    case = crc_bench.judge_cell(
        "national2019", 10, "national2019 simple eps=10", 27253, measured, aim, None, "bar", "MST",
        margin=75, uem_margin=0.5,
    )  # fmt: skip
    assert case.failed and case.result == "FAIL"
    assert "known gap closed: remove the entry" in case.measured


def test_an_unlisted_cell_that_fails_is_still_a_failure() -> None:
    aim, measured = Score(829, 0.0, 27253), Score(739, 0.0, 27253)
    for excerpt, epsilon in (("national2019", 1), ("ma2019", 5), ("tx2019", 10)):
        case = crc_bench.judge_cell(
            excerpt, epsilon, f"{excerpt} simple eps={epsilon}", 100, measured, aim, None, "bar",
            "MST", margin=75, uem_margin=0.5,
        )  # fmt: skip
        assert case.result == "FAIL" and case.failed and case.gap is None
    ok = crc_bench.judge_cell(
        "ma2019", 5, "ma2019 simple eps=5", 100, Score(800, 0.0, 1), aim, None, "bar", "MST",
        margin=75, uem_margin=0.5,
    )  # fmt: skip
    assert ok.result == "pass"


def test_the_table_and_summary_show_a_known_gap_and_the_run_stays_green() -> None:
    cases = [
        Case("national2019 simple eps=1", 27253, "pass", "k=786", "bar", cliques="AIM"),
        Case(
            "national2019 simple eps=5", 27253, "KNOWN GAP", f"{GAP_REASON}; 90 points", "bar",
            cliques="MST", gap="90 points below AIM",
        ),
        Case(
            "national2019 simple eps=10", 27253, "KNOWN GAP", f"{GAP_REASON}; 97 points", "bar",
            cliques="MST", gap="97 points below AIM",
        ),
    ]  # fmt: skip
    assert crc_bench.known_gap_summary(cases) == (
        "known gaps: 2 (national2019 simple eps=5: 90 points below AIM, "
        "national2019 simple eps=10: 97 points below AIM)"
    )
    assert crc_bench.known_gap_summary(cases[:1]) == ""
    table = render_markdown("CRC bench", cases)
    assert "Verdict: **passed**." in table
    assert "known gaps: 2 (national2019 simple eps=5: 90 points below AIM" in table
    assert "| national2019 simple eps=5 | 27,253 | MST | KNOWN GAP |" in table
