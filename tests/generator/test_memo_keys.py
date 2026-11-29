# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A memo kept per process under a plan's digest is also keyed by what the run sets.

A plan's digest leaves out the fields a run sets and a build reads (what an ``end`` share is a
share of, the period range a projection is cut at, the periodic rows' budget, how a history gives
its version counts). A memo keyed on the digest alone serves one run's layout to another run of the
same digest. :func:`~flux_engine.generator.relations.run_set_key` holds those fields in one place;
this scan fails for a key under ``flux_engine/`` that holds a plan's digest and not that helper.

What it reads, in every module under ``flux_engine/``:

* a ``<plan>.digest().value`` or ``.hex`` anywhere must sit in a tuple that also calls
  ``run_set_key``, unless the use is listed in :data:`RECORDS` as a record and no memo key;
* a ``<plan>.digest()`` with no ``.value`` and a call of a helper of ``core/digest.py``
  (``digest_of_document`` and the others) must do so wherever it is a key: in a tuple, a subscript,
  a dict key, the argument of ``get`` / ``pop`` / ``setdefault`` or of a cached function, a tuple a
  ``*key*`` function returns, or held in a variable that is, or in a variable that one is assigned
  to, or its text is; ``str``, ``repr``, ``tuple``, ``frozenset``, ``hash`` and ``bytes`` of a
  key are a key still;
* so must a call of a function whose result holds one of them, whatever the function is called and
  through as many such calls as it takes; a tuple that holds that result is followed to where it
  is used, since such a tuple is often a record (the evidence of a verdict);
* the first argument of ``run_set_key`` must be the plan whose digest sits in the same tuple (the
  receiver of the ``.digest()``, or what the function that returns one is called on), unless
  :data:`PAIRED_DIFFERENTLY` says why not;
* a function under ``lru_cache`` / ``cache`` may take no plan (a parameter named as the engine
  names one, :data:`_PLAN_NAMES` or ``*_plan``, or annotated with a plan's type,
  :data:`_PLAN_TYPES`), unless :data:`LRU_PLAN_PARAMETERS` says why not.

The rules run on source text, so each is shown below to catch a mutant of the real source. What
they do not read:

* a digest carried into a key through any other call, such as ``json.dumps(...)``, or into a
  function that keys a memo by its own parameter;
* a digest held on an attribute (``self.held``) or in a loop's variable;
* a memo keyed by a value that holds no plan's digest, such as a history's entry (a history's
  layouts, its parents' layouts, its length tables): it holds what a run sets for a history because
  :func:`~flux_engine.seam.history.history_entries_of` writes each such field into the entry.
  :data:`RUN_SET_FIELDS` says where for each field ``run_set_key`` holds, and
  ``test_end_share_memos.py`` and ``test_version_counts_memos.py`` run plans that differ only in
  one of them;
* which function a call reaches: a function, and a cached one, is known by its name alone,
  wherever it is defined, so a call of another function of the same name is read as one too, and
  a cache decorator imported under another name is not read;
* a plan parameter whose name and annotation name no plan, as ``Any``. A parameter named as a plan
  is read as one whatever its annotation, so such a cache over a string is listed in
  :data:`LRU_PLAN_PARAMETERS` too.
"""

from __future__ import annotations

import ast
import dataclasses
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Dict, FrozenSet, Iterator, List, Mapping, Optional, Set, Tuple

import pytest

from flux_engine.seam.history import HistoryEntry

pytestmark = pytest.mark.unit

ENGINE = Path(__file__).resolve().parents[2] / "flux_engine"

Site = Tuple[str, str]

#: Uses of a digest that are no memo key, as ``(path under flux_engine, function)`` with the reason.
RECORDS: Dict[Site, str] = {
    (
        "generator/rows.py",
        "as_document",
    ): "the plan's own document: a record of the digest, no memo",
    ("generator/projections.py", "as_document"): "the projection member of a plan's document",
    ("stages/plan.py", "_fidelity_summary"): "plan.json's record of the generator digest, no memo",
}

#: Keys whose ``run_set_key`` is made over another plan than the one whose digest sits beside it.
PAIRED_DIFFERENTLY: Dict[Site, str] = {}

_BY_ENTRY = (
    "keyed by the history's entry, which compares every field and holds each field a run sets for "
    "the history (see RUN_SET_FIELDS)"
)

#: Functions under ``lru_cache`` that take a plan, with the reason a plan is no part of their key.
LRU_PLAN_PARAMETERS: Dict[Site, str] = {
    ("generator/history.py", "_fit_lengths"): _BY_ENTRY + ": it reads the version counts' mode",
    ("generator/history.py", "length_table"): _BY_ENTRY,
}

#: Where a memo keyed by a history's entry finds each field ``run_set_key`` holds, in the order it
#: holds them: the field of :class:`~flux_engine.seam.history.HistoryEntry` that
#: ``history_entries_of`` writes it into, or ``None`` for a projection's own field, which such a
#: memo reads from the projection it is also keyed by.
RUN_SET_FIELDS: Dict[str, Optional[str]] = {
    "end_shares_of": "end",
    "clip": None,
    "budget": None,
    "version_counts_of": "version_counts",
}

#: The memos that must be keyed by it, as ``(path, function)``: the scan below finds each of them.
MEMO_SITES = {
    ("generator/events.py", "layout_of"),
    ("generator/parent_bounds.py", "deferred_bound"),
    ("generator/periods.py", "layout_of"),
    ("generator/projections.py", "_whole"),
    ("generator/projections.py", "sources_of"),
    ("generator/relations.py", "_layout"),
    ("generator/relations.py", "_history_of"),
    ("generator/relations.py", "_thresholds"),
    ("generator/rows.py", "_whole_rows"),
    ("generator/versionview.py", "view_of"),
}

#: A hash object's ``.digest()`` is bytes: no plan's.
_HASHES = {"sha1", "sha256", "sha512", "md5", "blake2b", "blake2s", "new"}
_NOT_HELPERS = {"require_same_domain", "require_domain", "digests_match"}
_CACHES = {"lru_cache", "cache"}
#: The types of a plan and of each part of one that a build reads.
_PLAN_TYPES = ("GeneratorPlan", "HistoryPick", "HistoryPlan", "HistoryEntry", "ProjectionPlan")
#: The names the engine gives a parameter that holds one of them, besides ``*_plan``.
_PLAN_NAMES = {"plan", "history", "parent", "projection", "pick", "entry", "chain"}
_KEY_BUILDERS = ("key", "identity", "held")
_LOOKUPS = {"get", "pop", "setdefault", "__getitem__", "__setitem__", "__contains__"}
#: The attributes that give a digest's text.
_TEXTS = {"value", "hex"}
#: The nodes a value passes through unchanged on its way to a ``return``.
_CARRIERS = (ast.Tuple, ast.List, ast.Set, ast.Dict, ast.Starred, ast.IfExp)
#: The calls whose result is their argument in another form: a key still.
_CONVERSIONS = {"str", "repr", "tuple", "frozenset", "hash", "bytes"}


def _helpers_of(source: str) -> Set[str]:
    """The public functions of ``core/digest.py`` other than its checks: what makes a digest."""
    return {
        node.name
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef)
        and not node.name.startswith("_")
        and node.name not in _NOT_HELPERS
    }


HELPERS = _helpers_of((ENGINE / "core" / "digest.py").read_text("utf-8"))


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


@dataclass
class Use:
    path: str
    function: str
    kind: str  # "value" (its text), "object" (``.digest()``), "helper" or "returned"
    keyed: bool


@dataclass
class Scan:
    uses: List[Use] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)

    def keyed_sites(self) -> Set[Site]:
        return {(use.path, use.function) for use in self.uses if use.keyed}


def _is_digest_call(node: ast.AST) -> bool:
    if not (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "digest"
        and not node.args
        and not node.keywords
    ):
        return False
    receiver = node.func.value
    return not (isinstance(receiver, ast.Call) and _name(receiver.func) in _HASHES)


def _cached(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(
        _name(decorator.func if isinstance(decorator, ast.Call) else decorator) in _CACHES
        for decorator in function.decorator_list
    )


def _targets(statement: Optional[ast.AST]) -> List[str]:
    if isinstance(statement, ast.Assign):
        return [target.id for target in statement.targets if isinstance(target, ast.Name)]
    if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
        return [statement.target.id]
    return []


def _made_over(call: ast.Call) -> Optional[str]:
    """What a call of a function that returns a digest is made over: its receiver, or its first argument."""
    if isinstance(call.func, ast.Attribute):
        return ast.dump(call.func.value)
    return ast.dump(call.args[0]) if call.args else None


class _Module:
    """One module's tree, read once: each node's parent and the function each node sits in."""

    def __init__(self, path: str, source: str) -> None:
        self.path = path
        self.tree = ast.parse(source)
        self.parents: Dict[ast.AST, ast.AST] = {}
        self.owners: Dict[ast.AST, str] = {self.tree: ""}
        self.calls: List[ast.Call] = []
        self.loads: List[ast.Name] = []
        stack: List[ast.AST] = [self.tree]
        while stack:
            node = stack.pop()
            inner = (
                node.name
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                else self.owners[node]
            )
            for child in ast.iter_child_nodes(node):
                self.parents[child] = node
                self.owners[child] = inner
                stack.append(child)
            if isinstance(node, ast.Call):
                self.calls.append(node)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                self.loads.append(node)
        self.calls.sort(key=lambda node: (node.lineno, node.col_offset))
        self.loads.sort(key=lambda node: (node.lineno, node.col_offset))
        self.run_sets = [call for call in self.calls if _name(call.func) == "run_set_key"]
        # The tuples that call run_set_key: every tuple around such a call.
        self.keyed: Set[ast.AST] = set()
        for call in self.run_sets:
            up = self.parents.get(call)
            while up is not None:
                if isinstance(up, ast.Tuple):
                    self.keyed.add(up)
                up = self.parents.get(up)
        defined = {
            node.name: node
            for node in ast.walk(self.tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.cached = [node for node in defined.values() if _cached(node)]
        # The names a cached function is called by: its own, or what ``cache(...)`` is assigned to.
        self.cached_names = {node.name for node in self.cached}
        for call in self.calls:
            # ``cache(self._build)`` wraps a function by name, as a decorator would.
            if _name(call.func) in _CACHES and call.args and _name(call.args[0]) in defined:
                self.cached.append(defined[_name(call.args[0])])
                up = self.parents.get(call)
                if isinstance(up, ast.Assign):
                    self.cached_names.update(_name(target) for target in up.targets)

    def where(self, node: ast.AST) -> str:
        return f"{self.path}:{getattr(node, 'lineno', 0)} in {self.owners[node] or '<module>'}()"

    def key_of(self, node: ast.AST) -> Optional[ast.AST]:
        """The innermost tuple around *node* that calls ``run_set_key``."""
        up = self.parents.get(node)
        while up is not None:
            if up in self.keyed:
                return up
            up = self.parents.get(up)
        return None

    def in_key(self, node: ast.AST, cached: FrozenSet[str], tuples: bool = True) -> bool:
        """Whether *node* is used as, or in, a key: it goes no further than the call that holds it,
        unless that call only converts it (:data:`_CONVERSIONS`).

        With *tuples*, a tuple that holds *node* is a key wherever it goes, unless it is returned;
        without, the tuple is followed to where it is used, as a function's result is.
        """
        child, up = node, self.parents.get(node)
        while up is not None:
            if isinstance(up, ast.Tuple):
                if isinstance(self.parents.get(up), ast.Return):
                    # A tuple returned is a record, unless the function that returns it builds a key.
                    return any(word in self.owners[up] for word in _KEY_BUILDERS)
                if tuples:
                    return True
            elif isinstance(up, ast.Subscript) and child is up.slice:
                return True
            elif isinstance(up, ast.Dict) and child in up.keys:
                return True
            elif isinstance(up, ast.DictComp) and child is up.key:
                return True
            elif isinstance(up, ast.Compare) and any(
                isinstance(op, (ast.In, ast.NotIn)) for op in up.ops
            ):
                return True
            elif isinstance(up, ast.Call) and not (
                _name(up.func) in _CONVERSIONS and child in up.args
            ):
                called = _name(up.func)
                return (called in _LOOKUPS or called in cached) and (
                    child in up.args or child in up.keywords
                )
            elif isinstance(up, (ast.stmt, ast.Lambda)):
                return False
            child, up = up, self.parents.get(up)
        return False

    def returned(self, node: ast.AST) -> bool:
        """Whether *node*'s value is what its function returns, or a part of it."""
        up = self.parents.get(node)
        while isinstance(up, _CARRIERS):
            up = self.parents.get(up)
        return isinstance(up, ast.Return)

    def assigned_to(self, node: ast.AST) -> List[str]:
        """The names *node*'s expression is assigned to, when the statement is a plain assignment."""
        up = self.parents.get(node)
        while up is not None and not isinstance(up, (ast.stmt, ast.Lambda)):
            up = self.parents.get(up)
        return _targets(up)

    def carried_to(self, node: ast.AST) -> Tuple[List[str], bool]:
        """The names *node*'s value is assigned to as it is, as its text, or in a tuple, list or dict.

        And whether it went into a tuple, list or dict on its way.
        """
        up, held_in = self.parents.get(node), False
        while (
            isinstance(up, (*_CARRIERS, ast.BinOp))
            or (isinstance(up, ast.Call) and _name(up.func) in _CONVERSIONS)
            or (isinstance(up, ast.Attribute) and up.attr in _TEXTS)
        ):
            held_in = held_in or isinstance(up, _CARRIERS)
            up = self.parents.get(up)
        return _targets(up), held_in

    def sources(self, producers: FrozenSet[str]) -> Iterator[Tuple[ast.AST, str, Optional[str]]]:
        """Each use of a digest: its outermost node, its kind and the plan it is made over, if known."""
        for call in self.calls:
            up = self.parents.get(call)
            text = isinstance(up, ast.Attribute) and up.attr in _TEXTS
            top: ast.AST = up if text and up is not None else call
            called = _name(call.func)
            if _is_digest_call(call):
                assert isinstance(call.func, ast.Attribute)
                yield top, "value" if text else "object", ast.dump(call.func.value)
            elif called in HELPERS:
                yield top, "helper", None
            elif called in producers:
                yield top, "returned", _made_over(call)


@lru_cache(maxsize=None)
def _module(path: str, source: str) -> _Module:
    return _Module(path, source)


#: The names in each function that hold a digest, each with whether a tuple that holds it is a key.
Held = Dict[str, Dict[str, bool]]


def _hold(held: Held, function: str, names: List[str], tuples: bool) -> bool:
    """Hold *names* in *function*; whether that holds anything new."""
    kept = held.setdefault(function, {})
    grown = False
    for name in names:
        either = tuples or kept.get(name, False)
        if kept.get(name) != either:
            kept[name] = either
            grown = True
    return grown


def _spread(module: _Module, held: Held) -> None:
    """Hold too each name a held name is assigned to, as it is or in a tuple, list or dict.

    A name that holds the digest inside a tuple, list or dict is a record as often as a key, so a
    tuple that holds that name is followed to where it is used, as a function's result is. A name
    that sits beside ``run_set_key`` holds no digest without it, so it is not followed.
    """
    grown = True
    while grown:
        grown = False
        for node in module.loads:
            names = held.get(module.owners[node], {})
            if node.id in names and module.key_of(node) is None:
                carried, held_in = module.carried_to(node)
                tuples = names[node.id] and not held_in
                grown = _hold(held, module.owners[node], carried, tuples) or grown


@lru_cache(maxsize=None)
def _returning(module: _Module, producers: FrozenSet[str]) -> FrozenSet[str]:
    """The functions of *module* whose result holds a digest that no ``run_set_key`` sits beside."""
    found: Set[str] = set()
    held: Held = {}
    for top, _kind, _made in module.sources(producers):
        if module.key_of(top) is not None:
            continue
        if module.returned(top):
            found.add(module.owners[top])
        else:
            _hold(held, module.owners[top], module.assigned_to(top), True)
    _spread(module, held)
    for node in module.loads:
        if node.id in held.get(module.owners[node], {}) and module.returned(node):
            found.add(module.owners[node])
    # A ``.digest()`` is read as one already, whatever it is called on, and so is a helper's call.
    return frozenset(found - {"", "digest"} - HELPERS)


def _plan_parameters(function: ast.FunctionDef | ast.AsyncFunctionDef) -> List[str]:
    names = []
    for argument in (
        *function.args.posonlyargs,
        *function.args.args,
        *function.args.kwonlyargs,
    ):
        annotation = "" if argument.annotation is None else ast.unparse(argument.annotation)
        if (
            argument.arg in _PLAN_NAMES
            or argument.arg.endswith("_plan")
            or any(kind in annotation for kind in _PLAN_TYPES)
        ):
            names.append(argument.arg)
    return names


_SAID = {"object": "a digest() with no .value", "helper": "a digest helper's result"}


@lru_cache(maxsize=None)
def _checked(
    module: _Module, cached: FrozenSet[str], producers: FrozenSet[str]
) -> Tuple[Tuple[Use, ...], Tuple[str, ...]]:
    """The uses of a digest *module* holds, and its problems."""
    path = module.path
    uses: List[Use] = []
    problems: List[str] = []
    receivers: Dict[ast.AST, Set[str]] = {}
    held: Held = {}
    for top, kind, made in module.sources(producers):
        function = module.owners[top]
        key = module.key_of(top)
        uses.append(Use(path, function, kind, key is not None))
        if key is not None and made is not None:
            receivers.setdefault(key, set()).add(made)
        if (path, function) in RECORDS:
            continue
        # A digest itself is a key in any tuple; a function's result where the tuple is used.
        tuples = kind != "returned"
        if kind == "value" and key is None:
            problems.append(
                f"{module.where(top)}: a digest().value outside a key that holds run_set_key(...); "
                "add it, or list the use in RECORDS with a reason"
            )
        elif kind != "value" and key is None and module.in_key(top, cached, tuples):
            if kind == "returned":
                call = top.value if isinstance(top, ast.Attribute) else top
                assert isinstance(call, ast.Call)
                said = f"{_name(call.func)}()'s result, which holds a digest,"
            else:
                said = _SAID[kind]
            problems.append(f"{module.where(top)}: a memo key holds {said} and no run_set_key(...)")
        elif kind != "value":
            _hold(held, function, module.assigned_to(top), tuples)
    _spread(module, held)
    for node in module.loads:
        names = held.get(module.owners[node], {})
        if (
            node.id in names
            and module.in_key(node, cached, names[node.id])
            and module.key_of(node) is None
        ):
            problems.append(
                f"{module.where(node)}: "
                f"{node.id!r} holds a digest and is a memo key with no run_set_key(...)"
            )
    for call in module.run_sets:
        site = (path, module.owners[call])
        key = module.key_of(call)
        if site in PAIRED_DIFFERENTLY or not call.args:
            continue
        if key is None or ast.dump(call.args[0]) not in receivers.get(key, set()):
            problems.append(
                f"{module.where(call)}: "
                f"run_set_key({ast.unparse(call.args[0])}) is not made over the plan whose digest "
                "sits in the same key; pair them, or list the key in PAIRED_DIFFERENTLY"
            )
    # A cache over a plan is keyed by the plan's fields, not by its digest: see LRU_PLAN_PARAMETERS.
    for function in module.cached:
        names = _plan_parameters(function)
        if names and (path, function.name) not in LRU_PLAN_PARAMETERS:
            problems.append(
                f"{path}:{function.lineno} {function.name}() is cached and takes a plan "
                f"({', '.join(names)}); key it by the plan's digest and run_set_key(...), or list "
                "it in LRU_PLAN_PARAMETERS with a reason"
            )
    return tuple(uses), tuple(problems)


def scan(sources: Mapping[str, str]) -> Scan:
    modules = [_module(path, source) for path, source in sources.items()]
    cached = frozenset(name for module in modules for name in module.cached_names)
    # The functions whose result holds a digest, through as many calls as it takes.
    producers: FrozenSet[str] = frozenset()
    while True:
        found = producers.union(*(_returning(module, producers) for module in modules))
        if found == producers:
            break
        producers = found
    result = Scan()
    for module in modules:
        uses, problems = _checked(module, cached, producers)
        result.uses.extend(uses)
        result.problems.extend(problems)
    return result


SOURCES = {
    path.relative_to(ENGINE).as_posix(): path.read_text("utf-8")
    for path in sorted(ENGINE.rglob("*.py"))
}
REAL = scan(SOURCES)


def test_every_digest_keyed_memo_holds_what_the_run_sets() -> None:
    assert not REAL.problems, "\n".join(REAL.problems)


def test_the_memo_sites_are_the_ones_the_scan_finds() -> None:
    assert REAL.keyed_sites() == MEMO_SITES


def test_the_records_are_still_uses_of_a_digest() -> None:
    uses = {(use.path, use.function) for use in REAL.uses}
    assert set(RECORDS) <= uses


def test_the_allowlists_name_something_that_is_there() -> None:
    assert not set(PAIRED_DIFFERENTLY) - REAL.keyed_sites()
    for path, name in LRU_PLAN_PARAMETERS:
        assert f"def {name}(" in SOURCES[path]


def _run_set_fields(source: str) -> List[str]:
    """The field each member of the tuple ``run_set_key`` returns reads, in order."""
    (function,) = [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef) and node.name == "run_set_key"
    ]
    (returned,) = [node for node in ast.walk(function) if isinstance(node, ast.Return)]
    assert isinstance(returned.value, ast.Tuple)
    fields = []
    for member in returned.value.elts:
        read = member.orelse if isinstance(member, ast.IfExp) else member
        fields.append(_name(read.func if isinstance(read, ast.Call) else read))
    return fields


def test_a_cache_over_an_entry_holds_each_field_the_run_sets() -> None:
    """What makes :data:`LRU_PLAN_PARAMETERS`' reason hold, and every memo keyed by an entry with it.

    The entry is a dataclass whose fields cannot be set once it is made, that compares every field
    and writes no equality of its own, and each field ``run_set_key`` holds is one of the entry's or
    a projection's own. A field the run comes to set fails here until :data:`RUN_SET_FIELDS` says
    where a memo keyed by an entry finds it.
    """
    assert _run_set_fields(SOURCES["generator/relations.py"]) == list(RUN_SET_FIELDS)
    # The dataclass writes a __setattr__ that refuses a change, and an __eq__ over every field.
    assert HistoryEntry.__dataclass_params__.eq and "__setattr__" in vars(HistoryEntry)
    fields = dataclasses.fields(HistoryEntry)
    assert all(item.compare for item in fields)
    assert {held for held in RUN_SET_FIELDS.values() if held} <= {item.name for item in fields}
    (declared,) = [
        node
        for node in _module("seam/history.py", SOURCES["seam/history.py"]).tree.body
        if isinstance(node, ast.ClassDef) and node.name == "HistoryEntry"
    ]
    written = {node.name for node in declared.body if isinstance(node, ast.FunctionDef)}
    assert not written & {"__eq__", "__hash__"}


# -- each rule catches a mutant of the real source ----------------------------------------------

VIEW = "generator/versionview.py"
VIEW_KEY = "    held = (root.digest, root.seed_tree_version, history.digest().value, run_set_key(history))\n"


def _mutant(path: str, old: str, new: str) -> Scan:
    """The scan of the engine with *old* in *path* replaced by *new* (in memory: no file changes)."""
    assert SOURCES[path].count(old) == 1, (path, old)
    return scan({**SOURCES, path: SOURCES[path].replace(old, new)})


def _caught(found: Scan, path: str, text: str) -> None:
    assert any(path in problem and text in problem for problem in found.problems), found.problems


def test_a_key_that_drops_the_helper_is_caught() -> None:
    found = _mutant(
        VIEW, "history.digest().value, run_set_key(history))", "history.digest().value)"
    )
    _caught(found, VIEW, "outside a key that holds run_set_key")


def test_a_key_by_the_digests_hex_is_caught() -> None:
    found = _mutant(VIEW, "history.digest().value, run_set_key(history))", "history.digest().hex)")
    _caught(found, VIEW, "outside a key that holds run_set_key")


def test_a_digest_moved_into_a_variable_is_caught() -> None:
    found = _mutant(
        VIEW,
        VIEW_KEY,
        "    fingerprint = history.digest().value\n"
        "    held = (root.digest, root.seed_tree_version, fingerprint, run_set_key(history))\n",
    )
    _caught(found, VIEW, "outside a key that holds run_set_key")


def test_a_key_by_a_digest_with_no_value_is_caught() -> None:
    found = _mutant(VIEW, "history.digest().value, run_set_key(history))", "history.digest())")
    _caught(found, VIEW, "digest() with no .value")


def test_a_digest_object_held_in_a_variable_is_caught() -> None:
    found = _mutant(
        VIEW,
        VIEW_KEY,
        "    fingerprint = history.digest()\n"
        "    held = (root.digest, root.seed_tree_version, fingerprint)\n",
    )
    _caught(found, VIEW, "'fingerprint' holds a digest")


def test_a_digest_object_passed_from_variable_to_variable_is_caught() -> None:
    for step in ("fingerprint", "fingerprint.value", "fingerprint.hex"):
        found = _mutant(
            VIEW,
            VIEW_KEY,
            "    fingerprint = history.digest()\n"
            f"    again = {step}\n"
            "    held = (root.digest, root.seed_tree_version, again)\n",
        )
        _caught(found, VIEW, "'again' holds a digest")


def test_a_digest_as_the_key_of_a_dict_comprehension_is_caught() -> None:
    source = "def layout(plan, rows):\n    return {plan.digest(): row for row in rows}\n"
    _caught(
        scan({**SOURCES, "stages/made.py": source}), "stages/made.py", "digest() with no .value"
    )


def test_a_key_by_a_digest_helper_is_caught() -> None:
    for helper in (
        "digest_of_document(history.as_document(), subject='history')",
        "digest_of_document(history.as_document(), subject='history').value",
    ):
        found = _mutant(VIEW, "history.digest().value, run_set_key(history))", helper + ")")
        _caught(found, VIEW, "digest helper's result")


def test_a_run_set_key_over_another_plan_than_the_digest_is_caught() -> None:
    found = _mutant(
        VIEW,
        "history.digest().value, run_set_key(history))",
        "history.digest().value, run_set_key(chain))",
    )
    _caught(found, VIEW, "run_set_key(chain) is not made over the plan")


def test_a_run_set_key_over_the_projection_for_the_history_is_caught() -> None:
    found = _mutant(
        "generator/events.py",
        "run_set_key(projection.history, projection)",
        "run_set_key(projection, projection)",
    )
    _caught(found, "generator/events.py", "run_set_key(projection) is not made over the plan")


def test_a_digest_keyed_memo_outside_the_generator_is_caught() -> None:
    source = (
        "_KEPT = {}\n\n\n"
        "def layout(plan):\n"
        "    held = (plan.digest().value, 3)\n"
        "    return _KEPT.setdefault(held, 1)\n"
    )
    _caught(scan({**SOURCES, "stages/new_memo.py": source}), "stages/new_memo.py", "outside a key")


#: Functions that return a digest under names no rule reads, and one that passes another's on.
MADE = (
    "def fingerprint(plan):\n    return (plan.digest(), 3)\n\n\n"
    "def stamp(plan):\n    found = digest_of_document(plan.as_document(), subject='plan')\n"
    "    kept = found\n    return kept\n\n\n"
    "def passed_on(plan):\n    return [stamp(plan)]\n"
)


def _kept(body: str) -> Scan:
    """The scan of the engine with *body* as a function of a new module beside :data:`MADE`."""
    used = f"_KEPT = {{}}\n\n\ndef layout(plan):\n{body}"
    return scan({**SOURCES, "stages/made.py": MADE, "generator/kept.py": used})


def test_a_digest_a_function_returns_is_caught_where_it_is_a_key_whatever_its_name() -> None:
    for key in (
        "_KEPT.setdefault(fingerprint(plan), 1)",
        "_KEPT[(passed_on(plan), 2)]",
        "_KEPT[str(stamp(plan))]",
    ):
        _caught(_kept(f"    return {key}\n"), "generator/kept.py", "which holds a digest, and no")
    held = "    found = (fingerprint(plan), 2)\n    again = found\n    return _KEPT.get(again)\n"
    _caught(_kept(held), "generator/kept.py", "'again' holds a digest")


def test_a_digest_given_to_a_cached_function_is_caught() -> None:
    source = (
        "@lru_cache(maxsize=4)\ndef built(held, rows=0):\n    return 1\n\n\n"
        "def layout(plan):\n    return built({given})\n"
    )
    for given, said in (
        ("plan.digest()", "digest() with no .value"),
        ("plan.digest(), rows=3", "digest() with no .value"),
        ("rows=3, held=plan.digest()", "digest() with no .value"),
        ("digest_of_document(plan.as_document(), subject='plan')", "digest helper's result"),
    ):
        found = scan({**SOURCES, "stages/cached.py": source.format(given=given)})
        _caught(found, "stages/cached.py", said)
    wrapped = (
        "class Reader:\n    def __init__(self):\n        self.built = functools.cache(self._built)\n\n"
        "    def _built(self, held):\n        return 1\n\n"
        "    def layout(self, plan):\n        fingerprint = plan.digest()\n"
        "        return self.built(fingerprint)\n"
    )
    _caught(scan({**SOURCES, "stages/cached.py": wrapped}), "stages/cached.py", "'fingerprint'")


def test_a_cache_over_a_plan_is_caught() -> None:
    for source in (
        "@lru_cache(maxsize=4)\ndef built(plan, root):\n    return 1\n",
        "@functools.cache\ndef built(held: 'GeneratorPlan'):\n    return 1\n",
        "@lru_cache\ndef built(pick: HistoryPick):\n    return 1\n",
        "@lru_cache\ndef built(made: 'Optional[HistoryPlan]'):\n    return 1\n",
        "@lru_cache\ndef built(made: HistoryEntry, kind: LogicalKind):\n    return 1\n",
        "@lru_cache\ndef built(made: ProjectionPlan):\n    return 1\n",
        "def built(plan):\n    return 1\n\n\nmade = functools.cache(built)\n",
        "@lru_cache\nasync def built(made: HistoryEntry):\n    return 1\n",
        *(
            f"@lru_cache\ndef built({name}, rows: int):\n    return 1\n"
            for name in sorted(_PLAN_NAMES)
        ),
    ):
        _caught(scan({**SOURCES, "stages/cached.py": source}), "stages/cached.py", "takes a plan")


def test_a_cache_over_an_entry_the_allowlist_does_not_name_is_caught() -> None:
    found = _mutant(
        "generator/history.py",
        "def length_table(entry: HistoryEntry",
        "def length_table_of(entry: HistoryEntry",
    )
    _caught(found, "generator/history.py", "length_table_of() is cached and takes a plan (entry)")


def test_what_is_no_memo_key_is_not_caught() -> None:
    source = (
        "@lru_cache\ndef built(rows: int, names: tuple):\n    return 1\n\n\n"
        "def same(left, right):\n    return left.digest() == right.digest()\n\n\n"
        "def hashed(data):\n    return sha256(data).digest()\n\n\n"
        "def fingerprint(plan):\n    return plan.digest()\n\n\n"
        "def kept(plan):\n    return _KEPT[(fingerprint(plan), run_set_key(plan))]\n\n\n"
        "def stated(plan):\n    return {'plan': fingerprint(plan), 'rows': built(3, ())}\n\n\n"
        "def counted(data):\n    return built(len(hashed(data)), (same(data, data),))\n\n\n"
        "def scored(plan):\n    evidence = (fingerprint(plan),)\n    held = evidence\n"
        "    return Verdict(evidence=held, basis=(fingerprint(plan), 2))\n"
    )
    assert scan({**SOURCES, "stages/records.py": source}).problems == REAL.problems


def test_a_key_builder_that_returns_a_digest_tuple_is_caught() -> None:
    source = "def held_key(plan):\n    return (plan.digest(), 3)\n"
    _caught(scan({**SOURCES, "stages/keys.py": source}), "stages/keys.py", "no .value")
