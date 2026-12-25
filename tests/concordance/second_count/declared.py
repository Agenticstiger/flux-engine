# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0
"""The rule lines verify prints for check, derive, dependency, copy, counts and history.

Lines of other forms (names starting with one of OTHER_PREFIXES, among others) are
outside this count. ``undecided`` lists lines whose presence or name the documents leave open.
``not_scored`` lists the rules left out for a hidden column (EXPR-SPEC-2 section 9). The bundle
declares one at ``extensions["com.agentics.flux/1"].emits[<exposeId>].hiddenColumns[].name`` and
a hidden table at ``emits[<exposeId>].hidden`` (SEAM-FIDELITY-SPEC section 2).
"""

from .sql_rows import parse, relationship, relationships

OTHER_PREFIXES = (
    "link:",
    "sentinel:",
    "bridge:",
    "lifetime:",
    "within:",
    "period:",
    "asOf:",
    "event:",
    "snapshot:",
)
_NAMESPACE = "com.agentics.flux/1"


def declared(contract, bundle):
    """The set of (expose id, rule name) lines the documents settle."""
    return _lines(contract, bundle)[0]


def undecided(contract, bundle):
    """(expose id, rule name) to the gap that leaves the line open."""
    return _lines(contract, bundle)[1]


def not_scored(contract, bundle):
    """(expose id, rule id) to the sorted hidden columns it reads, as `rules.notScored`."""
    return _lines(contract, bundle)[2]


def _walk(contract, expose_id, node, flux, columns, tables):
    """Collect the (expose, column) pairs a parsed text reads and the exposes it reaches."""
    if isinstance(node, list) or (isinstance(node, tuple) and isinstance(node[0], tuple)):
        for item in node:
            _walk(contract, expose_id, item, flux, columns, tables)
    elif not isinstance(node, tuple):
        return
    elif node[0] == "path":
        parts = node[1]
        if flux and len(parts) > 1 and parts[0] in ("row", "link", "previous"):
            parts = parts[1:]
        for name in parts[:-1]:
            expose_id = relationship(contract, expose_id, name)["to"]
            tables.add(expose_id)
        columns.add((expose_id, parts[-1]))
    elif (
        node[0] == "call"
        and node[2]
        and node[2][0][:1] == ("path",)
        and node[2][0][1][0] == "CHILDREN"
    ):
        child = node[2][0][1][1]
        tables.add(child)
        _walk(contract, child, node[2][1:], flux, columns, tables)
    elif node[0] == "window":
        _walk(contract, expose_id, node[2], flux, columns, tables)
        _walk(contract, expose_id, [key for key, _, _ in node[4]], flux, columns, tables)
    else:
        for item in node[1:]:
            _walk(contract, expose_id, item, flux, columns, tables)


def _reads(contract, expose_id, rule, keys=("check", "expr", "when")):
    """What the rule's texts read: (columns, exposes reached)."""
    columns, tables = set(), set()
    for key in keys:
        if rule.get(key) is not None:
            _walk(contract, expose_id, parse(rule[key]), "language" in rule, columns, tables)
    dependency = rule.get("dependency")
    if dependency and "when" in keys and "expr" in keys:
        columns |= {(expose_id, c) for c in [*dependency["from"], *dependency["to"]]}
    summary = rule.get("aggregate")
    if summary and "expr" in keys:
        child = summary["from"]
        tables.add(child)
        if summary.get("column") is not None:
            columns.add((child, summary["column"]))
        if summary.get("filter") is not None:
            _walk(contract, child, parse(summary["filter"]), False, columns, tables)
    return columns, tables


def _drawn_from(contract, expose_id, rule, block):
    """The columns a rule's `distribution` reads; it is a generation setting, not the rule."""
    setting = rule.get("distribution") or (
        (block.get("invariants") or {}).get(rule["id"]) or {}
    ).get("distribution")
    columns = set()
    if setting:
        _walk(contract, expose_id, parse(setting["of"]), True, columns, set())
    return columns


class _Hidden:
    """What a bundle keeps out of the run's rows."""

    def __init__(self, contract, settings, emitted):
        self.tables = {e for e in emitted if (settings.get(e) or {}).get("hidden")}
        self.columns = {
            (e, c["name"])
            for e in emitted
            for c in (settings.get(e) or {}).get("hiddenColumns") or []
        }
        self.absent = {e["exposeId"] for e in contract["exposes"]} - emitted

    def __bool__(self):
        return bool(self.tables or self.columns or self.absent)


def _judge(contract, expose_id, rules, block, hidden):
    """Sort the rules of one expose: (scored, open, not scored, darkened)."""
    scored, open_rules, unscored = [], {}, {}
    read, unread = {}, {}
    for index, rule in enumerate(rules):
        try:
            read[index] = (
                *_reads(contract, expose_id, rule),
                _drawn_from(contract, expose_id, rule, block),
            )
        except NotImplementedError as exc:
            unread[index] = str(exc)
    if any(tables & hidden.tables for _, tables, _ in read.values()):
        return [], {}, {}, True
    for index, rule in enumerate(rules):
        name = rule["id"]
        # A text that was not read may reach a hidden table, which would darken every rule.
        if unread and (hidden.tables or index in unread):
            open_rules[name] = "a text that is not read"
            continue
        columns, tables, drawn = read[index]
        target = (expose_id, rule.get("derive"))
        own = (columns - {target}) & hidden.columns
        try:
            after_hidden = "derive" in rule and any(
                other.get("derive") == rule["derive"]
                and _reads(contract, expose_id, other, ("when",))[0] & hidden.columns
                for other in rules[:index]
            )
        except NotImplementedError:
            open_rules[name] = "a text that is not read"
            continue
        if own or target in hidden.columns or after_hidden:
            stated = own and target not in hidden.columns and not after_hidden
            if stated and all(e == expose_id for e, _ in own):
                unscored[name] = sorted(c for _, c in own)
            else:
                open_rules[name] = "how rules.notScored lists it"
        elif drawn & hidden.columns:
            open_rules[name] = "a distribution that reads a hidden column"
        elif tables & hidden.absent:
            open_rules[name] = "a link into an expose the bundle does not emit"
        else:
            scored.append(rule)
    return scored, open_rules, unscored, False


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


def namespace_of(bundle):
    return (_simulation(bundle).get("extensions") or {}).get(_NAMESPACE) or {}


def layout_lines(contract, bundle):
    """The `counts:` and `history:` lines the declarations call for, and those left open."""
    namespace = namespace_of(bundle)
    settings = namespace.get("emits") or {}
    emitted = {
        e["exposeId"]
        for e in _simulation(bundle)["spec"]["emits"]
        if e.get("productRef") == contract["id"]
    }
    hidden = _Hidden(contract, settings, emitted)
    lines, open_lines = set(), {}
    for entry in namespace.get("counts") or []:
        _counts_entry(contract, entry, emitted, hidden, lines, open_lines)
    for entry in namespace.get("history") or []:
        # A history on a hidden table is not scored (ADR 0017 section 14).
        if entry["emit"] in emitted - hidden.tables:
            _history_entry(contract, namespace, entry, hidden, lines, open_lines)
    return lines, open_lines


def _reads_hidden(contract, parent, condition, hidden):
    if condition is None:
        return False
    return bool(_reads(contract, parent, {"when": condition}, ("when",))[0] & hidden.columns)


def _counts_entry(contract, entry, emitted, hidden, lines, open_lines):
    """The lines of an entry (ADR 0016 section 8), each there when its key asks for something."""
    expose_id = entry["emit"]
    held = {item["name"] for item in relationships(contract, expose_id)}
    if expose_id not in emitted or entry["relationship"] not in held:
        return
    parent = relationship(contract, expose_id, entry["relationship"])["to"]
    asked = {
        "minChildren": int(entry.get("minChildren") or 0) > 0,
        "parentWhen": entry.get("parentWhen") is not None,
    }
    names = [
        (expose_id, f"counts:{entry['relationship']}.{n}") for n, held in asked.items() if held
    ]
    if {expose_id, parent} & (hidden.tables | hidden.absent):
        open_lines.update(dict.fromkeys(names, "a hidden or absent table"))
    elif not _reads_hidden(contract, parent, entry.get("parentWhen"), hidden):
        lines.update(names)


def _history_entry(contract, namespace, entry, hidden, lines, open_lines):
    """The lines of ADR 0017 section 14 and the amendments that add to it."""
    expose_id = entry["emit"]

    def add(name):
        lines.add((expose_id, f"history:{name}"))

    add("no_gaps_no_overlap")
    add("one_current")
    end = entry.get("end") or {}
    if end.get("column") and end.get("value") is not None:
        add("ended_is_last")
    if "openEnd" in entry:
        add("open_end")
    else:
        open_lines[(expose_id, "history:open_end")] = "present only with an end in the year 9999"
    parent = entry.get("parent")
    if not parent:
        return
    to = relationship(contract, expose_id, parent["relationship"])["to"]
    lifetime = parent.get("lifetime") is True or within_is_lifetime(contract, namespace, entry)
    minimum = int(parent.get("minChildren") or 0) > 0
    if to in hidden.absent:
        asked = (
            ("min_children", minimum),
            ("parent_when", "parentWhen" in parent),
            ("within_parent", lifetime),
        )
        for name in [n for n, wanted in asked if wanted]:
            open_lines[(expose_id, f"history:{name}")] = "a parent the bundle does not emit"
        return
    if lifetime:
        life = [e for e in namespace.get("lifetimes") or [] if e["emit"] == to]
        read = {(to, e[k]) for e in life for k in ("start", "end") if e.get(k)}
        if to in hidden.tables:
            open_lines[(expose_id, "history:within_parent")] = "a hidden parent table"
        elif not read & hidden.columns:
            add("within_parent")
    # A hidden parent leaves both lines out, and so does a condition on a hidden column.
    if to in hidden.tables or _reads_hidden(contract, to, parent.get("parentWhen"), hidden):
        return
    if minimum:
        add("min_children")
    if "parentWhen" in parent:
        add("parent_when")


def within_is_lifetime(contract, namespace, entry):
    """A `within` entry that is read as `parent.lifetime` (amendment of 2026-11-26)."""
    expose = next(e for e in contract["exposes"] if e["exposeId"] == entry["emit"])
    starts = {
        d.get("expr") or d["name"]
        for d in expose["semantics"].get("dimensions") or []
        if ((d.get("typeParams") or {}).get("validityParams") or {}).get("isStart")
    }
    return any(
        w["emit"] == entry["emit"]
        and w["relationship"] == entry["parent"]["relationship"]
        and w.get("date") in starts
        and not {"offset", "target", "exposure", "lifetime"} & set(w)
        for w in namespace.get("within") or []
    )


def _lines(contract, bundle):
    simulation = _simulation(bundle)
    namespace = namespace_of(bundle)
    settings = namespace.get("emits") or {}
    emitted = {
        e["exposeId"] for e in simulation["spec"]["emits"] if e.get("productRef") == contract["id"]
    }
    lines, open_lines, unscored_lines = set(), {}, {}
    hidden = _Hidden(contract, settings, emitted)
    dark = set()

    for expose in contract["exposes"]:
        expose_id = expose["exposeId"]
        if expose_id not in emitted:
            continue
        block = settings.get(expose_id) or {}
        rules = list(expose["contract"].get("invariants") or []) + list(block.get("rules") or [])
        rules = [
            r
            for r in rules
            if not r.get("aggregate") or _counted_layout(namespace, emitted, r["aggregate"])
        ]
        if expose_id in hidden.tables:
            open_lines.update({(expose_id, r["id"]): "a rule of a hidden expose" for r in rules})
            continue
        if hidden:
            rules, left_open, unscored, darkened = _judge(contract, expose_id, rules, block, hidden)
            open_lines.update({(expose_id, n): why for n, why in left_open.items()})
            unscored_lines.update({(expose_id, n): c for n, c in unscored.items()})
            if darkened:
                dark.add(expose_id)
        for rule in rules:
            line = (expose_id, rule["id"])
            if (rule.get("dependency") or {}).get("bothWays"):
                open_lines[line] = "bothWays"
            else:
                lines.add(line)

    layout, open_layout = layout_lines(contract, bundle)
    lines |= {line for line in layout if line[0] not in dark}
    open_lines.update(open_layout)
    open_lines.update(
        {n: "beside a rule that reads a hidden table" for n in layout if n[0] in dark}
    )

    written = emitted - hidden.tables
    if namespace.get("copies") is True:
        copies, open_copies = set(), {}
        _shared_columns(contract, written - dark, written, copies)
        _shared_attributes(contract, written, copies, open_copies)
        lines |= {line for line in copies if line[0] not in dark}
        open_lines.update({n: why for n, why in open_copies.items() if n[0] not in dark})
        # A copy is a rule too: one from a hidden table may darken its expose.
        for expose_id in _copying_from(contract, written - dark, hidden.tables):
            for line in [n for n in lines if n[0] == expose_id]:
                lines.remove(line)
                open_lines[line] = "a copy from a hidden table beside it"
            for line in [n for n in unscored_lines if n[0] == expose_id]:
                open_lines[line] = "a copy from a hidden table beside it"
                del unscored_lines[line]
    return lines, open_lines, unscored_lines


def _copying_from(contract, exposes, tables):
    """The exposes whose sharedColumns or sharedAttribute copy from one of the tables."""
    found = {
        e
        for e in exposes
        for rel in relationships(contract, e)
        if rel.get("sharedColumns") and rel["to"] in tables
    }
    members = {}
    for expose in contract["exposes"]:
        for column in expose["contract"]["schema"]:
            if column.get("sharedAttribute"):
                members.setdefault(column["sharedAttribute"], set()).add(expose["exposeId"])
    for by in members.values():
        for expose_id in by & exposes:
            for owner in by - {expose_id}:
                for route in paths(contract, expose_id, owner):
                    at = expose_id
                    for name in route:
                        at = relationship(contract, at, name)["to"]
                        if at in tables:
                            found.add(expose_id)
    return found


def _shared_columns(contract, copying, written, lines):
    for expose_id in copying:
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
