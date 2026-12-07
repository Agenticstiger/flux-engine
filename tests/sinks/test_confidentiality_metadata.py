# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A Parquet or an Arrow IPC file states the confidentiality of its table (PROFILE-SPEC section 5c).

A run planned from a profile that holds the block writes ``flux.classification``, ``flux.tier``,
``flux.transforms`` and, on a column, ``flux.sensitivity`` into the file's schema metadata. They
are their own keys: ``flux.header`` keeps its four fields and ``outputDigest`` covers none of them.
A run planned from a profile without the block writes none, and its files are what they were.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.stages.run import run

from ._confidential import PROFILE, written
from .conftest import pyarrow_or_skip

pa = pyarrow_or_skip()
import pyarrow.ipc as ipc  # noqa: E402
import pyarrow.parquet as pq  # noqa: E402

pytestmark = pytest.mark.integration

KEYS = (b"flux.classification", b"flux.tier", b"flux.transforms")
DUES_TRANSFORMS = [
    {"column": "amount", "family": "dues-amounts", "kind": "scale"},
    {"column": "club", "family": "clubs", "kind": "permute"},
    {"column": "paid_on", "family": "dues-dates", "kind": "shift"},
]


def _schemas(path: Path, sink: str) -> Dict[str, Any]:
    """The schema of the one file each table of a sink's output holds, by table."""
    found: Dict[str, Any] = {}
    for table in sorted(entry for entry in path.iterdir() if entry.is_dir()):
        [file] = sorted(table.glob("*.parquet" if sink == "parquet" else "*.arrow"))
        if sink == "parquet":
            found[table.name] = pq.read_schema(file)
        else:
            with pa.memory_map(str(file)) as source:
                found[table.name] = ipc.open_file(source).schema
    return found


def _delivered(
    tmp_path: Path, sink: str, *, block: bool, without_club: bool = False
) -> Tuple[Dict[str, Any], Any]:
    bundle = written(tmp_path, block=block, without_club=without_club)
    out = tmp_path / sink
    done = run(
        bundle,
        state_dir=tmp_path / "state",
        profile=tmp_path / PROFILE,
        sink=f"{sink}:{out}",
    )
    assert done.success, done.stderr + done.stdout
    return _schemas(out, sink), done


@pytest.mark.parametrize("sink", ["parquet", "arrow-ipc"])
def test_a_file_states_the_class_the_tier_and_the_transforms_of_its_table(
    tmp_path: Path, sink: str
) -> None:
    schemas, _ = _delivered(tmp_path, sink, block=True)
    dues = schemas["dues"]
    meta = dues.metadata
    assert meta[b"flux.classification"] == b"confidential"
    assert meta[b"flux.tier"] == b"coarse,distorted"
    assert json.loads(meta[b"flux.transforms"]) == DUES_TRANSFORMS
    assert meta[b"flux.transforms"] == json.dumps(
        DUES_TRANSFORMS, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")
    sensitivity = {
        field.name: field.metadata[b"flux.sensitivity"].decode()
        for field in dues
        if b"flux.sensitivity" in (field.metadata or {})
    }
    assert sensitivity == {"amount": "confidential", "club": "confidential", "paid_on": "internal"}
    # A table with its own class and no transform states the class, the tier, and nothing else.
    account = schemas["account"].metadata
    assert account[b"flux.classification"] == b"internal"
    assert account[b"flux.tier"] == b"coarse,distorted"
    assert b"flux.transforms" not in account
    assert all(b"flux.sensitivity" not in (field.metadata or {}) for field in schemas["account"])


def _every_byte(schema: Any) -> bytes:
    """Everything a file's schema holds in metadata, its own and its fields'."""
    return b"\n".join(
        [*schema.metadata.keys(), *schema.metadata.values()]
        + [v for f in schema for v in (*(f.metadata or {}).keys(), *(f.metadata or {}).values())]
    )


@pytest.mark.parametrize("sink", ["parquet", "arrow-ipc"])
def test_a_column_the_file_does_not_hold_is_named_nowhere_in_its_metadata(
    tmp_path: Path, sink: str
) -> None:
    schemas, _ = _delivered(tmp_path, sink, block=True, without_club=True)
    dues = schemas["dues"]
    assert [field.name for field in dues] == ["dues_id", "amount", "paid_on"]
    assert json.loads(dues.metadata[b"flux.transforms"]) == [
        item for item in DUES_TRANSFORMS if item["column"] != "club"
    ]
    for schema in schemas.values():
        assert b"club" not in _every_byte(schema)
        assert b"clubs" not in _every_byte(schema)


def test_transforms_are_kept_to_the_columns_the_stream_declares() -> None:
    from flux_engine.core.digest import DigestDomain, DigestRef
    from flux_engine.sinks._columnar import _schema_metadata
    from flux_engine.sinks.receipts import StreamContext

    context = StreamContext(
        run_id="run-1",
        expose_id="dues",
        rows=0,
        output_digest=DigestRef(
            "sha256:" + "0" * 64, DigestDomain.JCS_DOCUMENT, "outputDigest:dues"
        ),
        confidentiality={
            "classification": "confidential",
            "tier": ["coarse"],
            "transforms": [
                {"column": "amount", "family": "dues-amounts", "kind": "scale"},
                {"column": "renewal_note", "family": "notes", "kind": "permute"},
            ],
            "sensitivity": {},
        },
    )
    found = _schema_metadata(context, ("dues_id", "amount"))
    assert json.loads(found["flux.transforms"]) == [
        {"column": "amount", "family": "dues-amounts", "kind": "scale"}
    ]
    assert "renewal_note" not in "".join(found.values())
    none_left = _schema_metadata(context, ("dues_id",))
    assert "flux.transforms" not in none_left


@pytest.mark.parametrize("sink", ["parquet", "arrow-ipc"])
def test_the_header_keeps_its_four_fields_and_no_value_is_written(
    tmp_path: Path, sink: str
) -> None:
    schemas, _ = _delivered(tmp_path, sink, block=True)
    for schema in schemas.values():
        header = json.loads(schema.metadata[b"flux.header"])
        assert sorted(header) == ["columns", "contractDigest", "exposeId", "types"]
        written = b"".join(
            [*schema.metadata.values(), *(v for f in schema for v in (f.metadata or {}).values())]
        )
        for forbidden in (b"factor", b"offset", b"permutation", b"4000"):
            assert forbidden not in written


@pytest.mark.parametrize("sink", ["parquet", "arrow-ipc"])
def test_a_run_without_the_block_writes_none_of_the_keys_and_the_same_rows(
    tmp_path: Path, sink: str
) -> None:
    with_block, stated = _delivered(tmp_path / "with", sink, block=True)
    without, plain = _delivered(tmp_path / "without", sink, block=False)
    for schema in without.values():
        assert not [key for key in KEYS if key in schema.metadata]
        assert all(b"flux.sensitivity" not in (field.metadata or {}) for field in schema)
    digests: List[str] = []
    for schema in (with_block, without):
        digests.append(
            json.dumps(
                {
                    name: item.metadata[b"flux.outputDigest"].decode()
                    for name, item in schema.items()
                }
            )
        )
    assert digests[0] == digests[1]
    assert stated.success and plain.success


def _kept(tmp_path: Path) -> Tuple[Any, Path]:
    from flux_engine.stages.layout import RunLayout

    bundle = written(tmp_path, block=True)
    done = run(bundle, state_dir=tmp_path / "state", profile=tmp_path / PROFILE)
    assert done.success, done.stderr + done.stdout
    layout = RunLayout.for_state_dir(tmp_path / "state", str(done.artifacts["plan"]["run_id"]))
    return layout, bundle


def test_deliver_run_labels_the_files_from_the_recorded_plan(tmp_path: Path) -> None:
    from flux_engine.sinks.registry import open_target
    from flux_engine.stages.deliver import deliver_run

    layout, bundle = _kept(tmp_path)
    out = tmp_path / "again"
    receipts = deliver_run(layout, bundle, target=open_target(f"parquet:{out}"))
    assert len(receipts) == 2
    dues = _schemas(out, "parquet")["dues"].metadata
    assert dues[b"flux.classification"] == b"confidential"
    assert json.loads(dues[b"flux.transforms"]) == DUES_TRANSFORMS


def test_deliver_run_refuses_a_plan_that_does_not_check_and_writes_no_file(
    tmp_path: Path,
) -> None:
    from flux_engine.core.errors import FluxError
    from flux_engine.sinks.registry import open_target
    from flux_engine.stages.deliver import deliver_run

    layout, bundle = _kept(tmp_path)
    document = json.loads(layout.plan_path.read_text(encoding="utf-8"))
    document["confidentiality"]["classification"] = "public"
    layout.plan_path.write_text(json.dumps(document), encoding="utf-8")
    out = tmp_path / "again"
    with pytest.raises(FluxError):
        deliver_run(layout, bundle, target=open_target(f"parquet:{out}"))
    assert not out.exists() or not [path for path in out.rglob("*") if path.is_file()]


@pytest.mark.parametrize("sink", ["parquet", "arrow-ipc"])
def test_the_plan_names_no_column_it_does_not_write(tmp_path: Path, sink: str) -> None:
    """The profile names ``club``, the contract leaves it out: the recorded plan has neither it nor
    its family, and so neither has the run directory that a shipped pack copies whole."""
    _, done = _delivered(tmp_path, sink, block=True, without_club=True)
    run_id = done.artifacts["plan"]["run_id"]
    plan_file = tmp_path / "state" / "runs" / run_id / "plan.json"
    plan = json.loads(plan_file.read_text(encoding="utf-8"))

    dues = plan["confidentiality"]["exposes"]["dues"]
    assert dues["transforms"] == [item for item in DUES_TRANSFORMS if item["column"] != "club"]
    assert "club" not in dues["sensitivity"]
    assert dues["sensitivity"]["amount"] == "confidential"
    for text in (plan_file.read_bytes(), json.dumps(plan["confidentiality"]).encode("utf-8")):
        assert b"club" not in text
        assert b"clubs" not in text


def test_the_plan_keeps_every_column_the_expose_writes(tmp_path: Path) -> None:
    _, done = _delivered(tmp_path, "parquet", block=True)
    run_id = done.artifacts["plan"]["run_id"]
    plan = json.loads(
        (tmp_path / "state" / "runs" / run_id / "plan.json").read_text(encoding="utf-8")
    )
    assert plan["confidentiality"]["exposes"]["dues"]["transforms"] == DUES_TRANSFORMS


def test_a_table_the_plan_writes_nothing_of_keeps_its_class_and_no_column() -> None:
    """An expose the plan does not say it writes, such as one whose rows come from the scenario or
    one the contract leaves out, keeps its class and names no transform and no column."""
    from flux_engine.stages._confidentiality import confidentiality_document
    from flux_stats.profile import parse_profile

    from ._confidential import profile_document

    profile = parse_profile(profile_document(block=True))
    stated = confidentiality_document(profile, {})
    assert stated is not None
    for name, entry in stated["exposes"].items():
        assert set(entry) == {"classification"}, name


def _column(name: str, *, hidden: bool = False) -> Any:
    from flux_engine.seam.contract import CompiledColumn, parse_logical_type

    return CompiledColumn(
        name=name,
        logical_type=parse_logical_type("TEXT"),
        required=False,
        declared_type="TEXT",
        hidden=hidden,
    )


def test_every_emit_says_the_columns_it_writes_and_a_hidden_column_is_not_one() -> None:
    """An emit drawn by the generator and one whose rows come from the scenario each say their
    written columns; a hidden column, which no stream writes, is left out."""
    from types import SimpleNamespace

    from flux_engine.seam.contract import CompiledExpose
    from flux_engine.stages._confidentiality import written_columns

    drawn = SimpleNamespace(
        plan=object(),
        resolved=SimpleNamespace(expose_id="dues"),
        expose=CompiledExpose(
            expose_id="dues",
            columns=(_column("dues_id"), _column("club"), _column("member", hidden=True)),
        ),
    )
    scenario = SimpleNamespace(
        plan=None,
        resolved=SimpleNamespace(expose_id="visits"),
        expose=CompiledExpose(expose_id="visits", columns=(_column("visit_id"),)),
    )
    assert written_columns([drawn, scenario]) == {
        "dues": ("dues_id", "club"),
        "visits": ("visit_id",),
    }
