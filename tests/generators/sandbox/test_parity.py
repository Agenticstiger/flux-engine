# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Under a sandbox a plugin's run gives the bytes it gives under none, and its refusals.

``--generator-sandbox none`` runs the plugin in a worker with no sandbox around it; ``auto`` runs
the same worker under the sandbox this machine applies. The receipts' digests are the same, every
refusal has the same code and the same words, the plan records which way the plugin ran, and
``EVIDENCE.md`` says so.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.cli import main
from flux_engine.generators import registry
from flux_engine.generators.request import ColumnRequest, Request
from flux_engine.generators.sandbox import AllowedGenerators, _host
from flux_engine.stages.plan import plan
from flux_engine.stages.run import run as run_stage

from .._inprocess import load as load_in_process
from ..conftest import PACKAGE, edit_emit, make_distribution, plugin_bundle
from .conftest import LABEL, mechanism

pytestmark = pytest.mark.integration


def _plan(bundle: Path, state: Path, mode: str, jobs: int = 1) -> Any:
    return plan(
        bundle,
        state_dir=state,
        jobs=jobs,
        allow_generators=AllowedGenerators(("learned",), sandbox=mode),
        generator_path=bundle.parent / "site",
    )


def _receipt(state: Path) -> Dict[str, Any]:
    (path,) = sorted(state.glob("runs/*/receipt.json")) or sorted(state.glob("**/receipt.json"))
    return json.loads(path.read_text(encoding="utf-8"))


def _run(
    installed: Path, tmp_path: Path, mode: str, name: str, jobs: int = 1
) -> Tuple[Dict[str, Any], str]:
    bundle = plugin_bundle(tmp_path, name=name, options={"temperature": "1"})
    state = tmp_path / f"state-{name}"
    planned = _plan(bundle, state, mode, jobs)
    assert planned.exit_code == 0, planned.stderr
    plan_document = json.loads(next(state.glob("**/plan.json")).read_text(encoding="utf-8"))
    return plan_document, str(bundle)


@pytest.mark.parametrize("jobs", [1, 4])
def test_the_sandboxed_worker_gives_the_bytes_the_unsandboxed_worker_gives(
    installed: Path, tmp_path: Path, jobs: int
) -> None:
    unboxed, _ = _run(installed, tmp_path, "none", "unboxed", jobs)
    boxed, _ = _run(installed, tmp_path, "auto", "boxed", jobs)
    assert unboxed["generators"]["payment_recovery_moment"]["sandbox"]["mechanism"] == "none"
    assert boxed["generators"]["payment_recovery_moment"]["sandbox"]["mechanism"] == mechanism()
    # Every digest of the run is the same; only the record of how the plugin ran differs.
    for key in ("bundleDigest", "inputDigest", "emits"):
        if key in unboxed:
            assert unboxed[key] == boxed[key], key


def _ran(tmp_path: Path, mode: str, jobs: int) -> Path:
    """The one run directory of a whole ``run`` of the plugin bundle under *mode*."""
    bundle = plugin_bundle(tmp_path, name=f"bundle-{mode}", options={"temperature": "1"})
    state = tmp_path / f"state-{mode}"
    done = run_stage(
        bundle,
        state_dir=state,
        jobs=jobs,
        allow_generators=AllowedGenerators(("learned",), sandbox=mode),
        generator_path=tmp_path / "site",
    )
    assert done.exit_code == 0, done.stderr
    (directory,) = state.glob("runs/*")
    return directory


#: What a run's recorded plan moves: the plan, and what names its digest.
_NAMES_THE_PLAN = {"plan.json", "receipt.json", "lineage.ndjson", "run-digest.json"}


@pytest.mark.parametrize("jobs", [1, 4])
def test_a_run_under_the_sandbox_writes_the_row_bytes_and_run_digests_it_writes_under_none(
    installed: Path, tmp_path: Path, jobs: int
) -> None:
    unboxed = _ran(tmp_path, "none", jobs)
    boxed = _ran(tmp_path, "auto", jobs)
    assert sorted(path.name for path in unboxed.rglob("*")) == sorted(
        path.name for path in boxed.rglob("*")
    )
    rows = sorted(path.relative_to(unboxed) for path in (unboxed / "emits").iterdir())
    assert rows, "the run wrote no rows"
    for path in rows:
        assert _sha256(unboxed / path) == _sha256(boxed / path), path
    # Every artifact that does not name the plan is the same file.
    for path in sorted(unboxed.rglob("*")):
        if path.is_file() and path.name not in _NAMES_THE_PLAN:
            assert _sha256(path) == _sha256(boxed / path.relative_to(unboxed)), path.name
    left = json.loads((unboxed / "run-digest.json").read_text(encoding="utf-8"))
    right = json.loads((boxed / "run-digest.json").read_text(encoding="utf-8"))
    assert left["components"] == right["components"]
    assert left["inputDigest"] == right["inputDigest"]
    # The plan records how the plugin ran, so its own digest is the one thing that differs.
    assert left.pop("planDigest") != right.pop("planDigest")
    assert left == right


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _evidence(tmp_path: Path, capsys: pytest.CaptureFixture[str], *flags: str) -> str:
    """The "Reproducibility" section of a shipped run's ``EVIDENCE.md``."""
    bundle = plugin_bundle(tmp_path, options={"temperature": "1"})
    edit_emit(bundle, lambda emit: emit.pop("fidelity"))  # ship needs a slice for a fidelity block
    state = ["--state-dir", str(tmp_path / "state")]
    code = main(
        [
            "run",
            str(bundle),
            *state,
            "--allow-generator",
            "learned",
            "--generator-path",
            str(tmp_path / "site"),
            *flags,
        ]
        + ["--ship", "-o", str(tmp_path / "out")]
    )
    captured = capsys.readouterr()
    assert code == 0, captured.err + captured.out
    (report,) = (tmp_path / "state").glob("runs/*/EVIDENCE.md")
    text = report.read_text(encoding="utf-8")
    return text.split("## Reproducibility", 1)[1].split("## Fidelity", 1)[0]


def test_a_cli_run_in_the_worker_records_it_and_says_so(
    installed: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    section = _evidence(tmp_path, capsys)
    assert "It ran in a worker process" in section and "no network, no write" in section


def test_none_is_recorded_as_an_unconfined_worker(
    installed: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    section = _evidence(tmp_path, capsys, "--generator-sandbox", "none")
    assert "unconfined worker process" in section and "`--generator-sandbox none`" in section
    assert "never in the engine's process" in section


@pytest.mark.parametrize(
    "options",
    [
        {"misbehave": "type", "at": "3"},
        {"misbehave": "range", "at": "3"},
        {"misbehave": "levels", "at": "3"},
        {"misbehave": "null", "at": "3"},
        {"misbehave": "long", "at": "3"},
        {"misbehave": "short"},
        {"misbehave": "many"},
        {"stated": "environment"},
    ],
)
def test_a_refusal_in_the_sandboxed_worker_is_the_refusal_under_none(
    installed: Path, tmp_path: Path, options: Dict[str, str]
) -> None:
    outcomes: List[Tuple[int, str, str]] = []
    for mode in ("none", "auto"):
        bundle = plugin_bundle(tmp_path, name=f"b-{mode}", options=options)
        done = _plan(bundle, tmp_path / f"s-{mode}", mode)
        outcomes.append(
            (done.exit_code, str(done.error_code), done.stderr.replace(str(bundle), "B"))
        )
    assert outcomes[0][0] == 1 and outcomes[0][1] in ("FLX-3120", "FLX-3121")
    assert outcomes[0] == outcomes[1]


_RAISING = """
class Generator:
    def __init__(self, options):
        self.where = options.get("where")

    def statement(self, request):
        if self.where == "statement":
            raise KeyError("a secret value")
        return {"grade": "P5", "reproducibility": "bytes"}

    def generate(self, request, start, stop):
        raise ZeroDivisionError("a secret value")


def factory(options):
    if options.get("where") == "factory":
        raise RuntimeError("the factory failed: password=hunter2")
    return Generator(options)
"""


@pytest.mark.parametrize(
    ("where", "code"),
    [("factory", "FLX-3124"), ("statement", "FLX-3120"), ("generate", "FLX-3121")],
)
def test_a_plugin_that_raises_is_refused_alike(
    site: Path, tmp_path: Path, where: str, code: str
) -> None:
    make_distribution(site, plugin_source=_RAISING)
    outcomes = []
    for mode in ("none", "auto"):
        bundle = plugin_bundle(tmp_path, name=f"b-{mode}", options={"where": where})
        done = _plan(bundle, tmp_path / f"s-{mode}", mode)
        outcomes.append((done.exit_code, str(done.error_code), done.stderr))
    assert outcomes[0][:2] == (1, code)
    assert outcomes[0] == outcomes[1]
    assert "hunter2" not in outcomes[1][2] and "a secret value" not in outcomes[1][2]


@pytest.mark.parametrize(
    "source",
    [
        "import a_module_that_is_not_installed\n\ndef factory(options):\n    return None\n",
        "raise ValueError('import failed')\n",
        "def other(options):\n    return None\n",
    ],
)
def test_an_import_failure_is_refused_alike(site: Path, tmp_path: Path, source: str) -> None:
    make_distribution(site, plugin_source=source)
    outcomes = []
    for mode in ("none", "auto"):
        bundle = plugin_bundle(tmp_path, name=f"b-{mode}")
        done = _plan(bundle, tmp_path / f"s-{mode}", mode)
        outcomes.append((done.exit_code, str(done.error_code), done.stderr))
    assert outcomes[0][:2] == (1, "FLX-3124")
    assert outcomes[0] == outcomes[1]
    assert LABEL.split(" (")[0] in outcomes[1][2]


def test_values_of_every_type_cross_unchanged(site: Path) -> None:
    """The values a plugin may return, and the ones it may not, reach the engine's checks as they were."""
    from .conftest import request, start

    source = """
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal


class Text(str):
    pass


class Number(int):
    pass


class Odd:
    pass


VALUES = [
    None, True, False, 0, -7, 2 ** 80, "", "caf\\u00e9", Text("sub"), Number(5), Decimal("1.50"),
    Decimal("-0.000"), Decimal("NaN"), 1.5, float("inf"), date(2026, 1, 2),
    datetime(2026, 1, 2, 3, 4, 5, 6000, tzinfo=timezone(timedelta(hours=-5))),
    datetime(2026, 1, 2, 3, 4, 5), b"\\x00\\xff", bytearray(b"ab"), [1, [2, "x"]], (1, (2,)),
    {"k": [1, {"n": None}]}, {1: "int key"}, Odd(),
]


class Generator:
    def statement(self, request):
        return {"values": VALUES}

    def generate(self, request, start, stop):
        return [VALUES[start:stop]]


def factory(options):
    return Generator()
"""
    worker = start(site, source)
    try:
        stated = worker.statement(request())
        returned = worker.generate(request(columns=1, rows=25), 0, 25)
    finally:
        worker.close()
    values = stated["values"]
    assert values[:8] == [None, True, False, 0, -7, 2**80, "", "café"]
    # A statement is checked by exact type, so a subclass of str or int crosses as its class name.
    assert [type(item).__name__ for item in values[8:10]] == ["Text", "Number"]
    assert str(values[10]) == "1.50" and str(values[11]) == "-0.000" and values[12].is_nan()
    assert type(values[13]) is float and values[14] == float("inf")
    assert values[16].utcoffset().total_seconds() == -5 * 3600 and values[16].microsecond == 6000
    assert values[17].tzinfo is None
    assert values[18:20] == [b"\x00\xff", b"ab"]
    assert values[20] == [1, [2, "x"]] and values[21] == (1, (2,))
    assert values[22] == {"k": [1, {"n": None}]} and values[23] == {1: "int key"}
    assert type(values[24]).__name__ == "Odd"
    same = [index for index in range(24) if index not in (8, 9, 12)]  # NaN is equal to nothing
    assert [returned[0][index] for index in same] == [values[index] for index in same]
    # A value is checked as an instance, so there a subclass crosses as str or int.
    assert returned[0][8:10] == ["sub", 5]
    assert [type(item) for item in returned[0][8:10]] == [str, int]
    assert type(returned[0][24]).__name__ == "Odd"


def test_the_shares_of_a_plugin_run_joined_are_the_whole_runs_data(
    installed: Path, tmp_path: Path
) -> None:
    """``--shard 1/2`` and ``2/2`` under the worker hold the rows, and the digest, of one whole run."""
    from flux_engine.core.canonical import sha256_hex
    from flux_engine.stages import pipeline

    bundle = plugin_bundle(tmp_path, options={"temperature": "1"})
    allowed = AllowedGenerators(("learned",), sandbox="auto")

    def run(shard: Any = None) -> Any:
        return pipeline.execute(
            bundle, allow_generators=allowed, generator_path=tmp_path / "site", shard=shard
        )

    whole = run()
    shares = [run((index, 2)) for index in (1, 2)]
    expose = "payment_recovery_moment"
    joined = b"".join(share.emit(expose).writer.stream_bytes() for share in shares)
    assert joined == whole.emit(expose).writer.stream_bytes()
    assert sha256_hex(joined) == sha256_hex(whole.emit(expose).writer.stream_bytes())
    assert [tuple(row) for share in shares for row in share.emit(expose).rows] == [
        tuple(row) for row in whole.emit(expose).rows
    ]


#: The ADR's cost bound: a table of this size costs at most this much more through the worker.
_COST_ROWS, _COST_COLUMNS, _COST_BOUND_SECONDS = 32_561, 13, 0.5


@pytest.mark.slow
def test_the_worker_adds_at_most_half_a_second_to_a_run_of_32561_rows_of_13_int_columns(
    installed: Path,
) -> None:
    asked = Request(
        expose_id="e",
        columns=tuple(
            ColumnRequest(
                name=f"c{index}",
                type="INT",
                nullable=False,
                constraints={"range": {"min": "0", "max": "1000"}},
            )
            for index in range(_COST_COLUMNS)
        ),
        n=_COST_ROWS,
        start=0,
        stop=_COST_ROWS,
        seed=b"\x01" * 32,
        options={},
    )
    chosen = mechanism()

    def in_process() -> Any:
        resolved = registry.resolve("learned", "fxgen-plugin", "1.0", generator_path=installed)
        for name in [m for m in sys.modules if m == PACKAGE or m.startswith(PACKAGE + ".")]:
            del sys.modules[name]
        importlib.invalidate_caches()
        plugin = load_in_process(resolved)({})
        plugin.statement(asked)
        return plugin.generate(asked, 0, _COST_ROWS)

    def in_worker() -> Any:
        resolved = registry.resolve("learned", "fxgen-plugin", "1.0", generator_path=installed)
        worker = _host.start(resolved, expose_id="e", options={}, name=LABEL, mechanism=chosen)

        try:
            worker.statement(asked)
            return worker.generate(asked, 0, _COST_ROWS)
        finally:
            worker.close()

    # The fastest of five rounds: a shared machine only ever adds time, so the minimum is the
    # reading least moved by other work on it.
    fastest: Dict[str, float] = {}
    values: Dict[str, Any] = {}
    for label, make in (("process", in_process), ("worker", in_worker)):
        seconds = []
        for _ in range(5):
            began = time.perf_counter()
            values[label] = make()
            seconds.append(time.perf_counter() - began)
        fastest[label] = min(seconds)
    assert [list(column) for column in values["process"]] == [
        list(column) for column in values["worker"]
    ]
    added = fastest["worker"] - fastest["process"]
    assert added <= _COST_BOUND_SECONDS, (fastest, added)
