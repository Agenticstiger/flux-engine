# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A model-assisted clone to move, and the edits a foreign or changed outcomes folder is made with.

``python -m tests.agentic._folder`` records :data:`RECORDED` again: a bundle, the two files of its
recorded run a replay reads, and an outcomes folder, replayed to one fixed head on every system the
tests run on. It is needed when a skill's prompt changes, since a prompt's digest is in each call's key.
Without the package installed, run it with ``PYTHONPATH=packages/flux-engine-agentic/src``.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from flux_engine.clone import replay_clone, resume_clone, start_clone
from flux_engine.clone.run import add_entry
from flux_engine.core.canonical import canonical_bytes
from flux_engine_agentic.outcomes import OutcomeStore
from tests.agentic._scenario import DWELL, Scripted, drift, skills_driver
from tests.clone._recorded import Recorded

MANIFEST = "OUTCOMES.json"
LINE_FILES = ("entries.ndjson", "leaves.ndjson", "outcomes.ndjson")
#: Calls are due at ticks 1, 4 and 7, two each; a person's entry takes effect at tick 6.
THROUGH = 7
RECORDED = Path(__file__).resolve().parents[1] / "fixtures" / "outcomes-folder"


def record(
    held: Recorded, where: Path, client: Optional[Any] = None, *, notes: Optional[str] = None
) -> str:
    """Record a clone of seven ticks at *where*, with one entry of a person, and return its head."""
    client = Scripted(drift) if client is None else client
    start_clone(
        held.bundle,
        run_id=held.run_id,
        state_dir=held.state,
        clone_dir=where,
        ticks=5,
        agentic=skills_driver(client, notes=notes),
    )
    assert add_entry(where, DWELL, {"model": "van"}, 1200).verdict.accepted
    report = resume_clone(where, ticks=THROUGH - 5, agentic=skills_driver(client, notes=notes))
    return str(report.head)


def replay(held: Recorded, folder: Path, head: str, *, notes: Optional[str] = None) -> str:
    """The head a replay gives from the folder's outcomes and entries, with no model to ask."""
    manifest = read_manifest(folder)
    return replay_clone(
        held.bundle,
        run_id=manifest["runId"],
        state_dir=held.state,
        through=manifest["through"],
        tick_ms=manifest["tickMs"],
        assert_head=head,
        entries=folder / "entries.ndjson",
        agentic=skills_driver(None, store=OutcomeStore.open(folder, writer=False), notes=notes),
    )


def files_of(folder: Path) -> Dict[str, bytes]:
    """Every file below *folder*, by its path there."""
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def read_manifest(folder: Path) -> Dict[str, Any]:
    return json.loads((folder / MANIFEST).read_bytes())


def write_manifest(folder: Path, document: Dict[str, Any], *, digest: bool = True) -> None:
    if digest:
        rest = {key: value for key, value in document.items() if key != "digest"}
        document["digest"] = "sha256:" + hashlib.sha256(canonical_bytes(rest)).hexdigest()
    (folder / MANIFEST).write_bytes(canonical_bytes(document) + b"\n")


def reseal(folder: Path, **members: Any) -> None:
    """Make the manifest agree with the line files as they are now, as a careful forger would."""
    document = read_manifest(folder)
    for name in LINE_FILES:
        data = (folder / name).read_bytes()
        document["files"][name] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
    document.update(members)
    write_manifest(folder, document)


def edit_lines(folder: Path, name: str, change: Callable[[List[bytes]], List[bytes]]) -> None:
    """Change the lines of a line file with *change* and reseal the manifest."""
    path = folder / name
    lines = change(path.read_bytes().split(b"\n")[:-1])
    path.write_bytes(b"".join(line + b"\n" for line in lines))
    reseal(folder)


def reindex(folder: Path) -> None:
    """Write the store's ``index.json`` again for the blobs that are there now, as the format has it."""
    from flux_engine.store.blobs import layout_files
    from flux_engine_agentic.outcomes import parse_index

    outcomes = parse_index((folder / "outcomes.ndjson").read_bytes())
    files = layout_files([item.descriptor for item in outcomes])
    (folder / "outcomes" / "index.json").write_bytes(files["index.json"])


def replace_blob(folder: Path, line: int, body: bytes, **members: Any) -> None:
    """Put *body* in place of the outcome of index line *line*, with every name, digest and size made to agree."""
    path = folder / "outcomes.ndjson"
    lines = path.read_bytes().split(b"\n")[:-1]
    document = json.loads(lines[line])
    blobs = folder / "outcomes" / "blobs" / "sha256"
    old = document["outcome"]["digest"][7:]
    new = hashlib.sha256(body).hexdigest()
    document["outcome"] = {**document["outcome"], "digest": "sha256:" + new, "size": len(body)}
    document.update(members)
    lines[line] = canonical_bytes(document)
    path.write_bytes(b"".join(item + b"\n" for item in lines))
    if not any(old.encode() in item for item in lines):
        (blobs / old).unlink()
    (blobs / new).write_bytes(body)
    reindex(folder)
    reseal(folder)


def _record_fixture() -> str:
    from flux_engine_agentic.outcomes_folder import export_outcomes
    from tests.agentic._scenario import open_simulation
    from tests.clone._recorded import build, tracked_model

    with tempfile.TemporaryDirectory() as scratch:
        held = build(Path(scratch), simulation=open_simulation, **tracked_model())
        head = record(held, Path(scratch) / "clone")
        if RECORDED.exists():
            shutil.rmtree(RECORDED)
        run = Path("runs") / held.run_id
        (RECORDED / "state" / run).mkdir(parents=True)
        shutil.copytree(held.bundle, RECORDED / "bundle")
        for name in ("plan.json", "run-digest.json"):
            shutil.copy(held.state / run / name, RECORDED / "state" / run / name)
        export_outcomes(Path(scratch) / "clone", RECORDED / "folder")
    return head


if __name__ == "__main__":
    print(_record_fixture())
