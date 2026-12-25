# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0
"""The names of the rule lines verify prints, as the declarations call for them.

Covered: check, derive, dependency, copy, counts, history, lifetime, within, link, sentinel,
bridge, asOf and the ``pairs`` line of an association.

Lines of other forms (names starting with one of OTHER_PREFIXES, among others) are
outside this count. ``undecided`` lists lines whose presence or name the documents leave open.
``not_scored`` lists the rules left out for a hidden column or table (EXPR-SPEC-2 section 9),
each with the hidden tables and the hidden columns behind it. The bundle
declares a column at ``extensions["com.agentics.flux/1"].emits[<exposeId>].hiddenColumns[].name`` and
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
    """(expose id, rule id) to the sorted names behind it, as `rules.notScored`.

    The names are hidden tables and hidden columns; a column of a hidden table is not named.
    """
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

    def names(self, tables, columns):
        """The hidden tables among *tables*, and the hidden columns among *columns* of others."""
        named = {c for e, c in columns & self.columns if e not in self.tables}
        return sorted((tables & self.tables) | named)


def _partitions(node):
    """The relationship names a text's windows partition by."""
    if isinstance(node, list):
        return set().union(*(_partitions(item) for item in node))
    if not isinstance(node, tuple):
        return set()
    found = {node[3][1][-1]} if node[:1] == ("window",) and node[3][0] == "path" else set()
    return found.union(*(_partitions(item) for item in node))


def _partitioned_into(contract, expose_id, rule, tables):
    """Whether a window of the rule groups rows by a link into one of the tables."""
    names = set()
    for key in ("check", "expr", "when"):
        if rule.get(key) is not None:
            names |= _partitions(parse(rule[key]))
    return any(r["name"] in names and r["to"] in tables for r in relationships(contract, expose_id))


def _conditions(contract, expose_id, rules, index):
    """What the `when` of each earlier derive of the rule's column reads: (columns, tables)."""
    columns, tables = set(), set()
    rule = rules[index]
    for other in rules[:index]:
        if "derive" in rule and other.get("derive") == rule["derive"]:
            read = _reads(contract, expose_id, other, ("when",))
            columns |= read[0]
            tables |= read[1]
    return columns, tables


def _judge(contract, expose_id, rules, block, hidden):
    """Sort the rules of one expose: (scored, open, not scored)."""
    scored, open_rules, unscored = [], {}, {}
    for index, rule in enumerate(rules):
        name = rule["id"]
        try:
            columns, tables = _reads(contract, expose_id, rule)
            drawn = _drawn_from(contract, expose_id, rule, block)
            earlier = _conditions(contract, expose_id, rules, index)
        except NotImplementedError:
            open_rules[name] = "a text that is not read"
            continue
        target = (expose_id, rule.get("derive"))
        behind = hidden.names(tables | earlier[1], (columns | earlier[0]) - {target})
        if target in hidden.columns:
            open_rules[name] = "how rules.notScored lists it"
        elif behind:
            unscored[name] = behind
        elif _partitioned_into(contract, expose_id, rule, hidden.tables):
            open_rules[name] = "a window partitioned by a link into a hidden table"
        elif hidden.names({e for e, _ in drawn}, drawn):
            open_rules[name] = "a distribution that reads a hidden column or table"
        elif tables & hidden.absent:
            open_rules[name] = "a link into an expose the bundle does not emit"
        else:
            scored.append(rule)
    return scored, open_rules, unscored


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
    """The `counts:` and `history:` lines called for, those left open and those not scored."""
    namespace = namespace_of(bundle)
    settings = namespace.get("emits") or {}
    emitted = {
        e["exposeId"]
        for e in _simulation(bundle)["spec"]["emits"]
        if e.get("productRef") == contract["id"]
    }
    hidden = _Hidden(contract, settings, emitted)
    lines, open_lines, unscored = set(), {}, {}
    for entry in namespace.get("counts") or []:
        _counts_entry(contract, entry, emitted, hidden, lines, open_lines, unscored)
    for entry in namespace.get("history") or []:
        # A history on a hidden table is not scored (ADR 0017 section 14).
        if entry["emit"] in emitted - hidden.tables:
            _history_entry(contract, namespace, entry, hidden, lines, unscored, open_lines)
    return lines, open_lines, unscored


def _behind_parent(contract, parent, condition, hidden):
    """What hides a line over the parent's rows: the parent, or what its condition reads."""
    columns, tables = set(), set()
    if condition is not None:
        columns, tables = _reads(contract, parent, {"when": condition}, ("when",))
    return hidden.names(tables | {parent}, columns)


def _counts_entry(contract, entry, emitted, hidden, lines, open_lines, unscored):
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
    if expose_id in hidden.tables or {expose_id, parent} & hidden.absent:
        open_lines.update(dict.fromkeys(names, "a hidden or absent table"))
    elif behind := _behind_parent(contract, parent, entry.get("parentWhen"), hidden):
        unscored.update(dict.fromkeys(names, behind))
    else:
        lines.update(names)


def _history_entry(contract, namespace, entry, hidden, lines, unscored, open_lines):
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
        if behind := hidden.names({to}, read):
            unscored[(expose_id, "history:within_parent")] = behind
        else:
            add("within_parent")
    wanted = (("min_children", minimum), ("parent_when", "parentWhen" in parent))
    names = [(expose_id, f"history:{name}") for name, asked in wanted if asked]
    if behind := _behind_parent(contract, to, parent.get("parentWhen"), hidden):
        unscored.update(dict.fromkeys(names, behind))
    else:
        lines.update(names)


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
    """The date and link lines: ``(expose id, name)`` to what it compares, those left open and
    those not scored."""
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
    return forms.lines, forms.open_lines, forms.unscored


class _Forms:
    """Gathers the lines of the date and link declarations."""

    def __init__(self, contract, namespace, emitted):
        self.contract, self.namespace, self.emitted = contract, namespace, emitted
        self.hidden = _Hidden(contract, namespace.get("emits") or {}, emitted)
        self.lines, self.open_lines, self.unscored = {}, {}, {}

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
        if expose_id in self.hidden.tables or set(tables) & self.hidden.absent:
            self.open_lines[line] = "a hidden or absent table"
        elif behind := self.hidden.names(set(tables), columns):
            self.unscored[line] = behind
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
                h["emit"] == w["emit"] and within_is_lifetime(self.contract, {"within": [w]}, h)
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
            # An entry without `lifetime: true` names a date.
            date = None if entry.get("lifetime") is True else entry["date"]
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
        # The source is the copy's to read: a sentinel's rows are those that reach no row.
        columns |= {(expose_id, column)}
        for rule in earlier:
            read = _reads(self.contract, expose_id, rule, ("when",))
            columns |= read[0]
            tables += sorted(read[1])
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
                distinct = entry.get("distinct", True) is True
                if not all(self.held(expose_id, n) for n in names):
                    continue
                tables, columns = [], set()
                for name in names:
                    walked = self.walk(expose_id, [name])
                    tables += walked[0]
                    columns |= walked[1]
                pair = ",".join(names)
                if key == "associations":
                    self._rows_per_parent(expose_id, names, distinct)
                    if not distinct:
                        continue
                line = f"bridge:{pair}" if key == "bridges" else f"association:{pair}.pairs"
                spec = {"form": "pairs", "relationships": list(names)}
                # The pairs read the emit's own keys alone: a hidden parent leaves them scored.
                absent = set(tables) & self.hidden.absent
                own = {c for c in columns if c[0] == expose_id}
                self.add(expose_id, line, spec, [expose_id, *absent], own)

    def _rows_per_parent(self, expose_id, names, distinct):
        """The line of each side whose counts entry has a shape (ADR 0039 section 4)."""
        shaped = {
            e["relationship"]
            for e in self.entries("counts")
            if e["emit"] == expose_id and e.get("children") is not None
        }
        for side in (n for n in names if n in shaped):
            line = f"association:{','.join(names)}.rows:{side}"
            if not distinct:
                self.open_lines[(expose_id, line)] = "rows per parent of a table that repeats pairs"
                continue
            tables, columns = self.walk(expose_id, [side])
            self.add(expose_id, line, {"form": "rows", "side": side}, tables, columns)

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
            rules, left_open, unscored = _judge(contract, expose_id, rules, block, hidden)
            open_lines.update({(expose_id, n): why for n, why in left_open.items()})
            unscored_lines.update({(expose_id, n): c for n, c in unscored.items()})
        for rule in rules:
            line = (expose_id, rule["id"])
            if (rule.get("dependency") or {}).get("bothWays"):
                open_lines[line] = "bothWays"
            else:
                lines.add(line)

    for found, left_open, unscored in (
        layout_lines(contract, bundle),
        form_lines(contract, bundle),
    ):
        lines |= set(found)
        open_lines.update(left_open)
        unscored_lines.update(unscored)

    written = emitted - hidden.tables
    if namespace.get("copies") is True:
        _shared_columns(contract, written, emitted, hidden, lines, unscored_lines)
        _shared_attributes(contract, written, emitted, hidden, lines, open_lines, unscored_lines)
    return lines, open_lines, unscored_lines


def _shared_columns(contract, written, emitted, hidden, lines, unscored):
    for expose_id in written:
        for rel in relationships(contract, expose_id):
            if rel["to"] in emitted:
                for column in rel.get("sharedColumns") or []:
                    line = (expose_id, f"{rel['name']}.{column}")
                    if rel["to"] in hidden.tables:
                        unscored[line] = [rel["to"]]
                    else:
                        lines.add(line)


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


def _shared_attributes(contract, written, emitted, hidden, lines, open_lines, unscored):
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
            if expose_id not in written or not crossed <= emitted:
                continue
            for column in names:
                suffix = f".{column}" if len(names) > 1 else ""
                line = (expose_id, attribute + suffix)
                if crossed & hidden.tables:
                    unscored[line] = sorted(crossed & hidden.tables)
                else:
                    lines.add(line)
