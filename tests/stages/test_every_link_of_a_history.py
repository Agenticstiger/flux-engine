# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Every link of every bundled Simulation with a history reads the row its stored key names (ADR 0022 section 2).

No link is chosen by hand. Each bundle is run with one more table for each table that links to
another: a probe names a row of the table, and reads, through each of its links, the column the key
points at. The value read is the key the row stores, whether the relationship picked it or a history
carries it. Where the link has an ``asOf`` entry, the probe reads the version's own
key too, which is that of the version valid on the row's date. Both are compared over the written rows.

Each history first gains the two shapes the bundles do not have: a foreign key that is not its parent's,
which it carries (``badge``), and a child that dates its link and has no rule (``sighting``).

Left out is a link whose key a projection sets (ADR 0027): its row stores the version's key and not
the one the relationship picked, and the plan takes no rule of the table itself over it. Left out too is
a recorded bundle that a new plan refuses.
"""

from __future__ import annotations

import copy
import shutil
from pathlib import Path
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Tuple

import pytest
import yaml

from flux_engine.core.digest import digest_of_document
from flux_engine.stages.layout import RunLayout

from ._fleet import run_bundle
from .test_asof_run import NAMESPACE
from .test_history_run import _rows

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
ROWS = 300
BADGES = 7
WIDE = {"range": {"min": "2021-01-01", "max": "2027-12-31"}}


#: Held for the plan recorded from it: a new one refuses its parentWhen (test_history_parent_condition.py).
REFUSED = "parent-when-run-0.21.0"


def _histories() -> List[Path]:
    """The bundles that declare a history: every one the tests hold, and those the package ships."""
    found = []
    for base in (ROOT / "tests" / "fixtures", ROOT / "flux_engine"):
        for path in sorted(base.rglob("simulation.flux.yml")):
            if REFUSED in path.parts:
                continue
            document = yaml.safe_load(path.read_text("utf-8"))
            if document.get("extensions", {}).get(NAMESPACE, {}).get("history"):
                found.append(path.parent)
    return found


BUNDLES = _histories()


class _Link(NamedTuple):
    """One link of a table: its name, its first column, the table it reaches, and the date of its as-of entry.

    *window* is the validity columns of the table reached and its chain mode, when the link is dated.
    """

    name: str
    column: str
    target: str
    to_column: str
    date: Optional[str]
    window: Tuple[str, str, str] = ("", "", "")


def _entry(rows: int, columns: Mapping[str, Any], measured: str) -> Dict[str, Any]:
    """An emit's entry in the namespace: *rows* rows of *columns*, and a property every run meets."""
    fidelity = {
        "encoding": {"fractionalBits": 16, "rounding": "floor"},
        "records": {"min": 1, "max": 1000000},
        "columns": dict(columns),
        "properties": [
            {
                "property": "mean",
                "column": measured,
                "tolerance": {"type": "absolute", "value": "1000"},
            }
        ],
        "budget": {"maxChecksPerState": 20, "maxStateAge": "P30D"},
        "failureAction": "withholdBundle",
    }
    return {"rows": rows, "fidelity": fidelity}


def _table(
    like: Mapping[str, Any],
    name: str,
    schema: List[Dict[str, Any]],
    links: List[Tuple[str, str, str, str]],
) -> Dict[str, Any]:
    """An expose bound as *like* is, whose first column is its key and whose *links* are to-one."""
    made = copy.deepcopy(dict(like))
    made.update(exposeId=name, contract={"schema": schema})
    made["binding"]["location"]["table"] = name
    made["semantics"] = {
        "entities": [{"name": name, "type": "primary", "expr": schema[0]["name"]}],
        "relationships": [
            {
                "name": link,
                "to": target,
                "fromColumns": [column],
                "toColumns": [key],
                "cardinality": "many_to_one",
            }
            for link, target, column, key in links
        ],
    }
    return made


def _primary(expose: Mapping[str, Any]) -> Optional[str]:
    entities = expose.get("semantics", {}).get("entities", [])
    return next((entity["expr"] for entity in entities if entity["type"] == "primary"), None)


def _type_of(expose: Mapping[str, Any], name: str) -> str:
    schema = expose["contract"]["schema"]
    return str(next(column["type"] for column in schema if column["name"] == name))


def _links(
    expose: Mapping[str, Any], emitted: Any, dates: Mapping[Any, str], projected: Any
) -> List[_Link]:
    """The links of *expose* to a table of *emitted*, but one whose key is among the *projected* columns."""
    own = expose["exposeId"]
    return [
        _Link(
            link["name"],
            link["fromColumns"][0],
            link["to"],
            link["toColumns"][0],
            dates.get((own, link["name"])),
        )
        for link in expose.get("semantics", {}).get("relationships", [])
        if link["to"] in emitted
        and len(link["fromColumns"]) == 1
        and link["fromColumns"][0] not in projected
    ]


def _probe(
    expose: Mapping[str, Any], links: List[_Link], by_id: Mapping[str, Any]
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """The probe of a table: its expose, and its entry in the namespace's ``emits``."""
    own, key = expose["exposeId"], _primary(expose)
    assert key is not None
    name = f"probe_{own}"
    read = [(f"{link.name}_key", f"probed.{link.name}.{link.to_column}", link) for link in links]
    read += [
        (f"{link.name}_version", f"probed.{link.name}.{_primary(by_id[link.target])}", link)
        for link in links
        if link.date is not None
    ]
    schema = [
        {"name": "probe_id", "type": "INT", "required": True},
        {"name": "row_key", "type": _type_of(expose, key), "required": True},
        *(
            {"name": column, "type": _type_of(by_id[link.target], path.split(".")[-1])}
            for column, path, link in read
        ),
    ]
    entry = _entry(ROWS, {"probe_id": {"range": {"min": "1", "max": str(ROWS)}}}, "probe_id")
    entry["rules"] = [
        {"id": f"{own}_{column}", "language": "flux-expr/2", "derive": column, "expr": path}
        for column, path, _ in read
    ]
    return _table(expose, name, schema, [("probed", own, "row_key", key)]), entry


def _with_shapes(contract: Dict[str, Any], namespace: Dict[str, Any]) -> List[str]:
    """Give each history of *contract* a key it carries and a dated child with no rule; the new tables."""
    by_id = {expose["exposeId"]: expose for expose in contract["exposes"]}
    made = []
    for entry in namespace["history"]:
        version = by_id.get(entry["emit"])
        if version is None:
            continue
        entities = version["semantics"]["entities"]
        natural = next(item["expr"] for item in entities if item["type"] == "natural")
        badge, sighting = f"badge_{entry['emit']}", f"sighting_{entry['emit']}"
        number = {"type": "INT", "required": True}
        contract["exposes"] += [
            _table(version, badge, [{"name": "badge_id", **number}], []),
            _table(
                version,
                sighting,
                [
                    {"name": "sighting_id", **number},
                    {"name": "seen", "type": _type_of(version, natural)},
                    {"name": "seen_on", "type": "DATE"},
                ],
                [("version", entry["emit"], "seen", natural)],
            ),
        ]
        version["contract"]["schema"].append({"name": "badge_id", "type": "INT"})
        version["semantics"].setdefault("relationships", []).append(
            {
                "name": "badge",
                "to": badge,
                "fromColumns": ["badge_id"],
                "toColumns": ["badge_id"],
                "cardinality": "many_to_one",
            }
        )
        namespace["emits"][badge] = _entry(
            BADGES, {"badge_id": {"range": {"min": "1", "max": str(BADGES)}}}, "badge_id"
        )
        namespace["emits"][sighting] = _entry(
            ROWS,
            {
                "sighting_id": {"range": {"min": "1", "max": str(ROWS)}},
                "seen": {"nullFraction": "0.1"},
                "seen_on": WIDE,
            },
            "sighting_id",
        )
        namespace.setdefault("asOf", []).append(
            {"emit": sighting, "relationship": "version", "date": "seen_on"}
        )
        made += [badge, sighting]
    return made


def _windows(contract: Mapping[str, Any], namespace: Mapping[str, Any]) -> Dict[str, Any]:
    """The validity start and end columns of each history of *contract*, and its chain mode."""
    chains = {entry["emit"]: entry.get("chain", "nextStart") for entry in namespace["history"]}
    found = {}
    for expose in contract["exposes"]:
        if expose["exposeId"] in chains:
            ends = {}
            for dimension in expose["semantics"]["dimensions"]:
                for role in dimension.get("typeParams", {}).get("validityParams", {}):
                    ends[role] = dimension["name"]
            found[expose["exposeId"]] = (ends["isStart"], ends["isEnd"], chains[expose["exposeId"]])
    return found


def _probed(source: Path, target: Path) -> Dict[str, List[_Link]]:
    """A copy of the bundle at *source* with its probes; the links of each table that has one."""
    shutil.copytree(source, target)
    path = target / "simulation.flux.yml"
    document = yaml.safe_load(path.read_text("utf-8"))
    namespace = document["extensions"][NAMESPACE]
    namespace.pop("profile", None)
    emits = {emit["exposeId"]: emit for emit in document["spec"]["emits"]}
    of = {
        entry["emit"]: entry["of"]
        for key in ("snapshots", "events", "periods")
        for entry in namespace.get(key, [])
    }
    # A period's rows grow with the window, so the plan takes no child of it.
    periodic = {entry["emit"] for entry in namespace.get("periods", [])}
    probes: Dict[str, List[_Link]] = {}
    for file in sorted(target.glob("*.fluid.y*ml")):
        contract = yaml.safe_load(file.read_text("utf-8"))
        template = document["spec"]["emits"][0]
        for name in _with_shapes(contract, namespace):
            emits[name] = {**template, "productRef": contract["id"], "exposeId": name}
            document["spec"]["emits"].append(emits[name])
        dates = {(e["emit"], e["relationship"]): e["date"] for e in namespace["asOf"]}
        windows = _windows(contract, namespace)
        by_id = {expose["exposeId"]: expose for expose in contract["exposes"]}
        for own, expose in list(by_id.items()):
            version = by_id[of[own]]["contract"]["schema"] if own in of else []
            projected = {column["name"] for column in version}
            links = (
                _links(expose, emits, dates, projected)
                if own in emits and own not in periodic
                else []
            )
            if not links or _primary(expose) is None:
                continue
            links = [link._replace(window=windows.get(link.target, link.window)) for link in links]
            probes[own] = links
            made, entry = _probe(expose, links, by_id)
            contract["exposes"].append(made)
            namespace["emits"][made["exposeId"]] = entry
            document["spec"]["emits"].append({**emits[own], "exposeId": made["exposeId"]})
        file.write_text(yaml.safe_dump(contract, sort_keys=False), "utf-8")
        digest = digest_of_document(contract, subject=f"contractDigest:{contract['id']}").value
        for emit in document["spec"]["emits"]:
            if emit["productRef"] == contract["id"]:
                emit["provenance"] = {"contractDigest": digest}
    path.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    return probes


def _misread(
    layout: RunLayout, probes: Mapping[str, List[_Link]], keys: Mapping[str, str]
) -> Dict[str, str]:
    """Each link a probe read another row through, with how many of its rows did."""
    found: Dict[str, str] = {}
    for own, links in probes.items():
        rows = {row[keys[own]]: row for row in _rows(layout, own)}
        read = _rows(layout, f"probe_{own}")
        for link in links:
            wrong = 0
            for probe in read:
                row = rows[probe["row_key"]]
                expected = row[link.column]
                if link.date is not None:
                    chain = [
                        version
                        for version in _rows(layout, link.target)
                        if version[link.to_column] == expected
                    ]
                    valid = _valid(chain, row[link.date], link.window)
                    expected = None if valid is None else expected
                    version = None if valid is None else valid[keys[link.target]]
                    wrong += probe[f"{link.name}_version"] != version
                wrong += probe[f"{link.name}_key"] != expected
            if wrong:
                found[f"{own}.{link.name}"] = f"{wrong} of {len(read)}"
    return found


def _valid(
    chain: List[Dict[str, Any]], day: Optional[str], window: Tuple[str, str, str]
) -> Optional[Dict[str, Any]]:
    """The version of *chain* valid on *day*, by the texts the run wrote: a DATE sorts as it reads."""
    start, end, mode = window
    for version in chain:
        stop = version[end]
        if day is not None and version[start] <= day:
            if stop is None or day < stop or (mode == "dayBefore" and day == stop):
                return version
    return None


@pytest.mark.parametrize(
    "bundle", BUNDLES, ids=[str(path.relative_to(ROOT)).replace("/", "-") for path in BUNDLES]
)
def test_every_link_reads_the_row_its_stored_key_names(bundle: Path, tmp_path: Path) -> None:
    probes = _probed(bundle, tmp_path / "bundle")
    assert any(link.date is not None for links in probes.values() for link in links)
    assert any(link.name == "badge" for links in probes.values() for link in links)
    layout = run_bundle(tmp_path / "bundle", tmp_path / "state")
    keys = {}
    for file in (tmp_path / "bundle").glob("*.fluid.y*ml"):
        for expose in yaml.safe_load(file.read_text("utf-8"))["exposes"]:
            keys[expose["exposeId"]] = _primary(expose)
    assert _misread(layout, probes, keys) == {}
