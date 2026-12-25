# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0
"""The names of the rule lines verify prints, as the declarations call for them.

Covered: check, derive, dependency, copy, counts, history, lifetime, within, link, sentinel,
bridge, asOf and the ``pairs`` line of an association.

Lines of other forms (names starting with one of OTHER_PREFIXES, among others) are
outside this count. ``undecided`` lists lines whose presence or name the documents leave open.
``not_scored`` lists the rules left out for a hidden column (EXPR-SPEC-2 section 9). The bundle
declares one at ``extensions["com.agentics.flux/1"].emits[<exposeId>].hiddenColumns[].name`` and
a hidden table at ``emits[<exposeId>].hidden`` (SEAM-FIDELITY-SPEC section 2).
"""

from .sql_rows import parse, relationship, relationships

OTHER_PREFIXES = (
    "period:",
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


def form_lines(contract, bundle):
    """The date and link lines: ``(expose id, name)`` to what it compares, and those left open."""
    namespace = namespace_of(bundle)
    emitted = {
        e["exposeId"]
        for e in _simulation(bundle)["spec"]["emits"]
        if e.get("productRef") == contract["id"]
    }
    forms = _Forms(contract, namespace, emitted)
    forms.lifetimes_lines()
    forms.within_lines()
    forms.link_entries()
    forms.pair_lines()
    forms.as_of_lines()
    return forms.lines, forms.open_lines


class _Forms:
    """Gathers the lines of the date and link declarations."""

    def __init__(self, contract, namespace, emitted):
        self.contract, self.namespace, self.emitted = contract, namespace, emitted
        self.hidden = _Hidden(contract, namespace.get("emits") or {}, emitted)
        self.lines, self.open_lines = {}, {}

    def entries(self, key):
        """The entries of a namespace list whose emit the contract holds and the bundle emits."""
        return [e for e in self.namespace.get(key) or [] if e["emit"] in self.emitted]

    def held(self, expose_id, name):
        return name in {r["name"] for r in relationships(self.contract, expose_id)}

    def walk(self, expose_id, names):
        """The exposes a path crosses and the key columns it reads, or None for no path."""
        tables, columns = [expose_id], set()
        for name in names:
            if not self.held(expose_id, name):
                return None
            rel = relationship(self.contract, expose_id, name)
            columns |= {(expose_id, c) for c in rel["fromColumns"]}
            expose_id = rel["to"]
            columns |= {(expose_id, c) for c in rel["toColumns"]}
            tables.append(expose_id)
        return tables, columns

    def add(self, expose_id, name, spec, tables, columns):
        line = (expose_id, name)
        if set(tables) & (self.hidden.tables | self.hidden.absent) or columns & self.hidden.columns:
            self.open_lines[line] = "a hidden or absent table or column"
        else:
            self.lines[line] = spec

    def life(self, expose_id):
        """The one lifetimes entry of an expose, or None."""
        found = [e for e in self.namespace.get("lifetimes") or [] if e["emit"] == expose_id]
        return found[0] if len(found) == 1 else None

    def lifetimes_lines(self):
        for entry in self.entries("lifetimes"):
            expose_id, start, end = entry["emit"], entry["start"], entry.get("end")
            if end is None:
                self.open_lines[(expose_id, f"lifetime:{start}")] = (
                    "a lifetime without an end: whether it has a line, and its name"
                )
                continue
            spec = {"form": "lifetime", "start": start, "end": end}
            columns = {(expose_id, start), (expose_id, end)}
            self.add(expose_id, f"lifetime:{start}.{end}", spec, [expose_id], columns)

    def ties(self):
        """The within entries, less those a history reads as ``parent.lifetime``."""
        histories = [h for h in self.namespace.get("history") or [] if h.get("parent")]
        return [
            w
            for w in self.entries("within")
            if not any(
                h["emit"] == w["emit"] and _within_is_lifetime(self.contract, {"within": [w]}, h)
                for h in histories
            )
        ]

    def within_lines(self):
        ties = self.ties()
        periods = {}
        for entry in ties:
            if entry.get("lifetime") is True:
                periods.setdefault(entry["emit"], []).append(entry["relationship"].split("."))
        for entry in ties:
            date = None if entry.get("lifetime") is True else entry.get("date")
            waiting, seen = [entry["relationship"].split(".")], set()
            while waiting:
                names = waiting.pop()
                if tuple(names) in seen:
                    continue
                seen.add(tuple(names))
                target = self._within(entry["emit"], names, date)
                if target is not None and len(names) <= len(self.contract["exposes"]):
                    waiting += [names + further for further in periods.get(target, [])]

    def _within(self, expose_id, names, date):
        """Add the line of one level and give the expose it reaches."""
        line = f"within:{'.'.join(names)}.{date if date is not None else 'lifetime'}"
        walked = self.walk(expose_id, names)
        if walked is None:
            self.open_lines[(expose_id, line)] = "a relationship the expose does not declare"
            return None
        tables, columns = walked
        parent, own = self.life(tables[-1]), self.life(expose_id)
        if parent is None or (date is None and (own is None or own.get("end") is None)):
            self.open_lines[(expose_id, line)] = "a lifetime the fact needs is not declared"
            return None
        columns |= {(tables[-1], parent[k]) for k in ("start", "end") if parent.get(k)}
        mine = [date] if date is not None else [own["start"], own["end"]]
        columns |= {(expose_id, c) for c in mine}
        spec = {"form": "within", "names": names, "date": date}
        self.add(expose_id, line, spec, tables, columns)
        return tables[-1]

    def link_entries(self):
        for entry in self.entries("links"):
            expose_id, name = entry["emit"], entry["relationship"]
            if not self.held(expose_id, name):
                continue
            tables, columns = self.walk(expose_id, [name])
            if entry.get("when") is not None:
                reads = _reads(self.contract, expose_id, {"when": entry["when"]}, ("when",))[0]
                spec = {"form": "link", "relationship": name, "when": entry["when"]}
                self.add(expose_id, f"link:{name}", spec, tables, columns | reads)
            for column, text in (entry.get("sentinels") or {}).items():
                self._sentinel(expose_id, name, column, text)

    def _sentinel(self, expose_id, name, column, text):
        line = f"sentinel:{name}.{column}"
        found = self._copy_of(expose_id, name, column)
        walked = found and self.walk(expose_id, found[0])
        if not walked:
            self.open_lines[(expose_id, line)] = "no copy of the column through the relationship"
            return
        path, source, earlier = found
        tables, columns = walked
        columns |= {(tables[-1], source), (expose_id, column)}
        for rule in earlier:
            columns |= _reads(self.contract, expose_id, rule, ("when",))[0]
        spec = {
            "form": "sentinel",
            "column": column,
            "text": text,
            "path": path,
            "earlier": earlier,
        }
        self.add(expose_id, line, spec, tables, columns)

    def _copy_of(self, expose_id, name, column):
        """(path, source column, earlier derives) of the copy a sentinel stands in for."""
        expose = next(e for e in self.contract["exposes"] if e["exposeId"] == expose_id)
        block = (self.namespace.get("emits") or {}).get(expose_id) or {}
        rules = list(expose["contract"].get("invariants") or []) + list(block.get("rules") or [])
        derives = [r for r in rules if r.get("derive") == column]
        for index, rule in enumerate(derives):
            if rule.get("when") is not None or rule.get("expr") is None:
                continue
            node = parse(rule["expr"])
            if node[0] != "path":
                continue
            parts = node[1]
            if "language" in rule and parts[0] == "link":
                parts = parts[1:]
            if len(parts) > 1 and parts[0] == name:
                return parts[:-1], parts[-1], derives[:index]
        if self.namespace.get("copies") is not True:
            return None
        if column in (relationship(self.contract, expose_id, name).get("sharedColumns") or []):
            return [name], column, []
        members = {}
        for other in self.contract["exposes"]:
            for item in other["contract"]["schema"]:
                if item.get("sharedAttribute"):
                    by = members.setdefault(item["sharedAttribute"], {})
                    by.setdefault(other["exposeId"], []).append(item["name"])
        for by in members.values():
            if column not in by.get(expose_id, []):
                continue
            owners = [
                o for o in by if all(len(paths(self.contract, m, o)) == 1 for m in by if m != o)
            ]
            if len(owners) == 1 and owners[0] != expose_id:
                route = paths(self.contract, expose_id, owners[0])[0]
                if route[0] == name:
                    return route, by[owners[0]][0], []
        return None

    def pair_lines(self):
        for key in ("bridges", "associations"):
            for entry in self.entries(key):
                expose_id, names = entry["emit"], entry["relationships"]
                if key == "associations" and entry.get("distinct", True) is not True:
                    continue
                if not all(self.held(expose_id, n) for n in names):
                    continue
                tables, columns = [], set()
                for name in names:
                    walked = self.walk(expose_id, [name])
                    tables += walked[0]
                    columns |= walked[1]
                pair = ",".join(names)
                line = f"bridge:{pair}" if key == "bridges" else f"association:{pair}.pairs"
                spec = {"form": "pairs", "relationships": list(names)}
                self.add(expose_id, line, spec, tables, columns)

    def as_of_lines(self):
        for entry in self.entries("asOf"):
            expose_id, name, date = entry["emit"], entry["relationship"], entry["date"]
            if not self.held(expose_id, name):
                continue
            tables, columns = self.walk(expose_id, [name])
            spec = {"form": "asOf", "relationship": name, "date": date}
            columns |= {(expose_id, date)}
            self.add(expose_id, f"asOf:{name}.{date}", spec, tables, columns)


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
    forms, open_forms = form_lines(contract, bundle)
    layout |= set(forms)
    open_layout.update(open_forms)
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
