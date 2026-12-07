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
    def __init__(self, data: bytes, total: int, url: str) -> None:
        self._data, self._url = data, url
        self.headers = {"Content-Range": f"bytes 0-{len(data) - 1}/{total}"}

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def read(self) -> bytes:
        return self._data

    def geturl(self) -> str:
        return self._url


def _opener(blob: bytes, calls: list[str]) -> Any:
    def open_(request: Any, timeout: Optional[float] = None) -> _Response:
        match = re.fullmatch(r"bytes=(\d+)-(\d+)", request.headers["Range"])
        assert match is not None
        first, last = int(match.group(1)), int(match.group(2))
        calls.append(request.headers["Range"])
        return _Response(blob[first : last + 1], len(blob), "https://example.invalid/blob")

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
            "pass",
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
