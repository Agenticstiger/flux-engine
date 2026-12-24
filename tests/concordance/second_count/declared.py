# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0
"""The rule lines verify prints for check, derive, dependency and copy rules.

Lines of other forms (names starting with one of OTHER_PREFIXES, among others) are
outside this count. ``undecided`` lists lines whose presence or name the documents leave open.
"""

from .sql_rows import relationship, relationships

OTHER_PREFIXES = (
    "link:",
    "sentinel:",
    "bridge:",
    "counts:",
    "lifetime:",
    "within:",
    "period:",
    "asOf:",
)
_NAMESPACE = "com.agentics.flux/1"


def declared(contract, bundle):
    """The set of (expose id, rule name) lines the documents settle."""
    return _lines(contract, bundle)[0]


def undecided(contract, bundle):
    """(expose id, rule name) to the gap that leaves the line open."""
    return _lines(contract, bundle)[1]


def _simulation(bundle):
    documents = [bundle] if isinstance(bundle, dict) else list(bundle)
    found = [d for d in documents if d.get("kind") == "Simulation"]
    if len(found) != 1:
        raise NotImplementedError("a bundle without exactly one Simulation")
    return found[0]


def _counted_layout(namespace, emitted, summary):
    """Whether the aggregate is generated, and so checked (ADR 0016 sections 5 and 8)."""
    child, via = summary["from"], summary["via"]
    settings = (namespace.get("emits") or {}).get(child) or {}
    return (
        child in emitted
        and "fidelity" in settings
        and any(
            entry["emit"] == child and entry["relationship"] == via
            for entry in namespace.get("counts") or []
        )
    )


def _lines(contract, bundle):
    simulation = _simulation(bundle)
    namespace = (simulation.get("extensions") or {}).get(_NAMESPACE) or {}
    settings = namespace.get("emits") or {}
    emitted = {
        e["exposeId"] for e in simulation["spec"]["emits"] if e.get("productRef") == contract["id"]
    }
    lines, open_lines = set(), {}

    for expose in contract["exposes"]:
        expose_id = expose["exposeId"]
        if expose_id not in emitted:
            continue
        rules = list(expose["contract"].get("invariants") or [])
        rules += (settings.get(expose_id) or {}).get("rules") or []
        for rule in rules:
            line = (expose_id, rule["id"])
            summary = rule.get("aggregate")
            if summary and not _counted_layout(namespace, emitted, summary):
                continue
            if (rule.get("dependency") or {}).get("bothWays"):
                open_lines[line] = "bothWays"
            else:
                lines.add(line)

    if namespace.get("copies") is True:
        _shared_columns(contract, emitted, lines)
        _shared_attributes(contract, emitted, lines, open_lines)
    return lines, open_lines


def _shared_columns(contract, written, lines):
    for expose_id in written:
        for rel in relationships(contract, expose_id):
            if rel["to"] in written:
                for column in rel.get("sharedColumns") or []:
                    lines.add((expose_id, f"{rel['name']}.{column}"))


def paths(contract, start, goal, seen=()):
    """The relationship name paths from one expose to another that visit no expose twice."""
    result = []
    for rel in relationships(contract, start):
        if rel["to"] == goal and goal != start:
            result.append([rel["name"]])
        elif rel["to"] not in seen and rel["to"] not in (start, goal):
            result += [
                [rel["name"], *rest] for rest in paths(contract, rel["to"], goal, (*seen, start))
            ]
    return result


def _shared_attributes(contract, written, lines, open_lines):
    members = {}
    for expose in contract["exposes"]:
        for column in expose["contract"]["schema"]:
            if column.get("sharedAttribute"):
                by_expose = members.setdefault(column["sharedAttribute"], {})
                by_expose.setdefault(expose["exposeId"], []).append(column["name"])
    for attribute, by_expose in members.items():
        owners = [
            owner
            for owner in by_expose
            if all(len(paths(contract, other, owner)) == 1 for other in by_expose if other != owner)
        ]
        if len(owners) != 1:
            raise NotImplementedError(f"sharedAttribute {attribute}: no single owner (FLX-6210)")
        owner = owners[0]
        for expose_id, names in by_expose.items():
            if expose_id == owner:
                if expose_id in written:
                    for column in names[1:]:
                        open_lines[(expose_id, f"{attribute}.{column}")] = (
                            "name of a second member on the owner"
                        )
                continue
            route, at = paths(contract, expose_id, owner)[0], expose_id
            crossed = {expose_id}
            for name in route:
                at = relationship(contract, at, name)["to"]
                crossed.add(at)
            if not crossed <= written:
                continue
            for column in names:
                suffix = f".{column}" if len(names) > 1 else ""
                lines.add((expose_id, attribute + suffix))
