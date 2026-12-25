# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0
"""Row rules (check, derive, copies, dependency) counted in DuckDB SQL.

Every public function returns ``(covered, violating)``: two sorted lists of ``_row`` numbers.
Numbers are exact: each one is a struct of an integer numerator and a positive denominator.
A construct that is not translated raises NotImplementedError with its name.
"""

import functools
import re
from contextvars import ContextVar

import duckdb

_ONE = "CAST(1 AS HUGEINT)"
_NULL_NUM = "struct_pack(n := CAST(NULL AS HUGEINT), d := CAST(1 AS HUGEINT))"
_WINDOWS = {"ROW_NUMBER", "RANK", "DENSE_RANK", "FIRST_VALUE", "LAST_VALUE", "LAG", "LEAD"}
_ORDER_BOUND = {"ROW_NUMBER", "FIRST_VALUE", "LAST_VALUE", "LAG", "LEAD"}
_AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
_RESERVED = {
    "AND",
    "OR",
    "NOT",
    "IS",
    "IN",
    "BETWEEN",
    "CASE",
    "WHEN",
    "THEN",
    "ELSE",
    "END",
    "NULL",
    "TRUE",
    "FALSE",
    "DISTINCT",
    "FROM",
    "LIKE",
}
_TOKEN = re.compile(
    r"\s*(?:(?P<str>'(?:[^']|'')*')|(?P<qname>\"(?:[^\"]|\"\")*\")"
    r"|(?P<num>\d+(?:\.\d+)?)|(?P<name>[^\W\d]\w*)"
    r"|(?P<op>\|\||<=|>=|<>|!=|--|/\*|[=<>+\-*/(),.;]))"
)


def _no(what):
    raise NotImplementedError(what)


class _Reading:
    """One of the two readings of NOT IN and NOT BETWEEN over NULL."""

    def __init__(self, unknown_is_false):
        self.unknown_is_false, self.used = unknown_is_false, False


_READING = ContextVar("reading", default=None)


def _under_both_readings(count):
    """Count with each reading and refuse only when the two disagree."""

    @functools.wraps(count)
    def wrapper(*args, **kwargs):
        if _READING.get() is not None:
            return count(*args, **kwargs)
        results = []
        for unknown_is_false in (False, True):
            reading = _Reading(unknown_is_false)
            token = _READING.set(reading)
            try:
                results.append(count(*args, **kwargs))
            finally:
                _READING.reset(token)
            if not reading.used:
                break
        if results[0] != results[-1]:
            _no("NOT IN or NOT BETWEEN over NULL decides the count")
        return results[0]

    return wrapper


def quote(name):
    return '"' + str(name).replace('"', '""') + '"'


def literal(text):
    return "'" + str(text).replace("'", "''") + "'"


def fetch(con, sql):
    """Run a query; a runtime failure of a translated construct is never counted."""
    try:
        return con.execute(sql).fetchall()
    except duckdb.Error as exc:
        message = str(exc)
        if "More than one row" in message:
            _no("a link whose target key repeats")
        _no(f"DuckDB cannot evaluate this faithfully: {message}")


# ---------------------------------------------------------------- the model


def expose_of(contract, expose_id):
    if contract is None:
        _no("a path, window or aggregate needs the contract")
    for expose in contract["exposes"]:
        if expose["exposeId"] == expose_id:
            return expose
    raise KeyError(expose_id)


def relationships(contract, expose_id):
    semantics = expose_of(contract, expose_id).get("semantics") or {}
    return semantics.get("relationships") or []


def relationship(contract, expose_id, name):
    for rel in relationships(contract, expose_id):
        if rel["name"] == name:
            return rel
    _no(f"no relationship {name!r} on {expose_id!r}")


def versioned(contract, expose_id):
    semantics = expose_of(contract, expose_id).get("semantics") or {}
    for dimension in semantics.get("dimensions") or []:
        params = (dimension.get("typeParams") or {}).get("validityParams") or {}
        if params.get("isStart") or params.get("isEnd"):
            return True
    return False


def columns(con, expose_id):
    """Column name to DuckDB type, without the row number."""
    rows = con.execute(f"DESCRIBE {quote(expose_id)}").fetchall()
    return {row[0]: row[1] for row in rows if row[0] != "_row"}


def kind_of(duck_type):
    if duck_type == "BOOLEAN":
        return "bool", None
    if duck_type in (
        "TINYINT",
        "SMALLINT",
        "INTEGER",
        "BIGINT",
        "HUGEINT",
        "UTINYINT",
        "USMALLINT",
        "UINTEGER",
        "UBIGINT",
    ):
        return "num", 0
    decimal = re.fullmatch(r"DECIMAL\((\d+),(\d+)\)", duck_type)
    if decimal:
        return "num", int(decimal.group(2))
    if duck_type == "DOUBLE":
        return "num", None
    if duck_type == "FLOAT":
        _no("single precision column")
    named = {
        "VARCHAR": "str",
        "DATE": "date",
        "TIMESTAMP": "ts",
        "TIMESTAMP WITH TIME ZONE": "tstz",
    }
    if duck_type in named:
        return named[duck_type], None
    _no(f"column type {duck_type} (no FLUID SQL/1 type)")


def check_link_strings(con, child, rel, child_rows=None, parent_rows=None):
    """Stored text is matched; refuse data on which NFC would match differently."""
    child_types = columns(con, child)
    pairs = list(zip(rel["fromColumns"], rel["toColumns"], strict=True))
    if not any(child_types[source] == "VARCHAR" for source, _ in pairs):
        return

    def on(wrap):
        return " AND ".join(
            (
                f"{wrap}(p.{quote(t)}) = {wrap}(c.{quote(f)})"
                if child_types[f] == "VARCHAR"
                else f"p.{quote(t)} = c.{quote(f)}"
            )
            for f, t in pairs
        )

    parent = quote(parent_rows or rel["to"])
    sql = (
        f"SELECT count(*) FROM {quote(child_rows or child)} c WHERE "
        f"(SELECT count(*) FROM {parent} p WHERE {on('')}) <> "
        f"(SELECT count(*) FROM {parent} p WHERE {on('nfc_normalize')})"
    )
    if fetch(con, sql)[0][0]:
        _no("string keys that differ only in their normal form")


# ---------------------------------------------------------------- the parser


def parse(text):
    tokens, position = [], 0
    text = text.rstrip()
    while position < len(text):
        match = _TOKEN.match(text, position)
        if not match:
            _no(f"character {text[position:].lstrip()[:1]!r} in a text")
        kind = match.lastgroup
        value = match.group(kind)
        if value in (";", "--", "/*", "||"):
            _no(f"{value!r} in a flux-expr/2 text")
        tokens.append((kind, value))
        position = match.end()
    parser = _Parser(tokens)
    node = parser.expr()
    if parser.peek() != ("end", ""):
        _no(f"construct at {parser.peek()[1]!r}")
    return node


class _Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.at = 0

    def peek(self, ahead=0):
        index = self.at + ahead
        return self.tokens[index] if index < len(self.tokens) else ("end", "")

    def is_word(self, *words, ahead=0):
        kind, value = self.peek(ahead)
        return kind in ("name", "op") and value.upper() in words

    def take(self, *words):
        if self.is_word(*words):
            self.at += 1
            return self.tokens[self.at - 1][1].upper()
        return None

    def need(self, word):
        if not self.take(word):
            _no(f"expected {word} at {self.peek()[1]!r}")

    def name(self):
        kind, value = self.peek()
        if kind == "qname":
            self.at += 1
            return value[1:-1].replace('""', '"')
        if kind == "name" and value.upper() not in _RESERVED:
            self.at += 1
            return value
        _no(f"expected a name at {value!r}")

    def expr(self):
        node = self.conjunction()
        while self.take("OR"):
            node = ("or", node, self.conjunction())
        return node

    def conjunction(self):
        node = self.negation()
        while self.take("AND"):
            node = ("and", node, self.negation())
        return node

    def negation(self):
        if self.take("NOT"):
            return ("not", self.negation())
        return self.predicate()

    def predicate(self):
        left = self.additive()
        op = self.take("=", "<>", "!=", "<", "<=", ">", ">=")
        if op:
            return ("cmp", "<>" if op == "!=" else op, left, self.additive())
        if self.take("IS"):
            negated = bool(self.take("NOT"))
            if self.take("NULL"):
                return ("isnull", negated, left)
            if self.take("DISTINCT"):
                self.need("FROM")
                return ("distinct", negated, left, self.additive())
            _no(f"IS {self.peek()[1]}")
        negated = False
        if self.is_word("NOT") and self.is_word("IN", "BETWEEN", "LIKE", ahead=1):
            self.at += 1
            negated = True
        if self.take("IN"):
            self.need("(")
            items = [self.expr()]
            while self.take(","):
                items.append(self.expr())
            self.need(")")
            return ("in", negated, left, items)
        if self.take("BETWEEN"):
            low = self.additive()
            self.need("AND")
            return ("between", negated, left, low, self.additive())
        if self.is_word("LIKE"):
            _no("LIKE")
        return left

    def additive(self):
        node = self.term()
        while op := self.take("+", "-"):
            node = ("arith", op, node, self.term())
        return node

    def term(self):
        node = self.unary()
        while op := self.take("*", "/"):
            node = ("arith", op, node, self.unary())
        return node

    def unary(self):
        if self.take("-"):
            return ("neg", self.unary())
        return self.primary()

    def primary(self):
        kind, value = self.peek()
        if kind == "num":
            self.at += 1
            return ("number", value)
        if kind == "str":
            self.at += 1
            return ("string", value[1:-1].replace("''", "'"))
        if self.take("("):
            node = self.expr()
            self.need(")")
            return node
        if self.take("NULL"):
            return ("null",)
        word = self.take("TRUE", "FALSE")
        if word:
            return ("boolean", word == "TRUE")
        if self.take("CASE"):
            return self.case()
        if self.is_word("DATE", "TIMESTAMP") and self.peek(1)[0] == "str":
            self.at += 2
            return ("temporal", value.upper(), self.tokens[self.at - 1][1][1:-1])
        if kind == "name" and self.peek(1) == ("op", "("):
            self.at += 2
            return self.call(value.upper())
        parts = [self.name()]
        while self.take("."):
            parts.append(self.name())
        return ("path", parts)

    def case(self):
        if not self.is_word("WHEN"):
            _no("CASE with an operand")
        branches, otherwise = [], ("null",)
        while self.take("WHEN"):
            condition = self.expr()
            self.need("THEN")
            branches.append((condition, self.expr()))
        if self.take("ELSE"):
            otherwise = self.expr()
        self.need("END")
        return ("case", branches, otherwise)

    def call(self, function):
        args = []
        if not self.take(")"):
            args.append(self.expr())
            while self.take(","):
                args.append(self.expr())
            self.need(")")
        if not self.take("OVER"):
            return ("call", function, args)
        self.need("(")
        self.need("PARTITION")
        self.need("BY")
        partition = self.primary()
        self.need("ORDER")
        self.need("BY")
        keys = []
        while True:
            key = self.primary()
            descending = self.take("ASC", "DESC") == "DESC"
            first = False
            if self.take("NULLS"):
                word = self.take("FIRST", "LAST")
                if not word:
                    _no("NULLS without FIRST or LAST")
                first = word == "FIRST"
            keys.append((key, descending, first))
            if not self.take(","):
                break
        self.need(")")
        return ("window", function, args, partition, keys)


# ---------------------------------------------------------------- the compiler


class Value:
    """A compiled term: its type, its SQL and, for a number, its static scale."""

    def __init__(self, kind, sql, scale=None):
        self.kind, self.sql, self.scale = kind, sql, scale


def _bind(parts, body):
    """Evaluate each part once, then apply body to the names that stand for them."""
    fields = ", ".join(f"a{i} := {part}" for i, part in enumerate(parts))
    names = [f"struct_extract(p, 'a{i}')" for i in range(len(parts))]
    return f"list_transform([struct_pack({fields})], lambda p: {body(*names)})[1]"


def _n(x):
    return f"struct_extract({x}, 'n')"


def _d(x):
    return f"struct_extract({x}, 'd')"


def _num(n, d=_ONE):
    return f"struct_pack(n := CAST({n} AS HUGEINT), d := CAST({d} AS HUGEINT))"


def _power(exponent):
    return f"CAST('1{'0' * exponent}' AS HUGEINT)"


def column_value(reference, duck_type):
    kind, scale = kind_of(duck_type)
    if kind != "num":
        return Value(kind, reference)
    if duck_type == "DOUBLE":

        def body(x):
            text = f"CAST({x} AS VARCHAR)"
            mantissa = f"split_part({text}, 'e', 1)"
            shift = (
                f"(length(split_part({mantissa}, '.', 2)) - "
                f"coalesce(TRY_CAST(nullif(split_part({text}, 'e', 2), '') AS INTEGER), 0))"
            )
            digits = f"CAST(replace({mantissa}, '.', '') AS HUGEINT)"
            up = f"CAST('1' || repeat('0', greatest(-{shift}, 0)) AS HUGEINT)"
            down = f"CAST('1' || repeat('0', greatest({shift}, 0)) AS HUGEINT)"
            return (
                f"CASE WHEN {x} IS NULL THEN {_NULL_NUM} ELSE {_num(f'{digits} * {up}', down)} END"
            )

        return Value("num", _bind([reference], body), None)
    if scale:
        digits = f"replace(CAST({reference} AS VARCHAR), '.', '')"
        return Value("num", _num(digits, _power(scale)), scale)
    return Value("num", _num(reference), 0)


def _unify(values):
    """One type for several terms; a NULL literal takes it from a typed one."""
    kinds = {v.kind for v in values if v.kind != "null"}
    if len(kinds) != 1:
        _no(f"type error or untyped NULL (operand types {sorted(kinds)})")
    kind = kinds.pop()
    for value in values:
        if value.kind == "null":
            value.kind = kind
            value.sql = _NULL_NUM if kind == "num" else "NULL"
            value.scale = 0
    return kind


def _scales(left, right, combine=max):
    if left is None or right is None:
        return None
    return combine(left, right)


def _predicate(value):
    if value.kind != "bool":
        _no("type error: a predicate is expected")
    return f"coalesce({value.sql}, FALSE)"


def same(left, right):
    """IS NOT DISTINCT FROM, numbers by value."""
    _unify([left, right])
    if left.kind != "num":
        return f"({left.sql} IS NOT DISTINCT FROM {right.sql})"
    return _bind(
        [left.sql, right.sql],
        lambda a, b: (
            f"CASE WHEN {_n(a)} IS NULL OR {_n(b)} IS NULL "
            f"THEN {_n(a)} IS NULL AND {_n(b)} IS NULL "
            f"ELSE {_n(a)} * {_d(b)} = {_n(b)} * {_d(a)} END"
        ),
    )


def _compare(op, left, right):
    if "null" in (left.kind, right.kind):
        _no("the NULL literal as an operand of a comparison (EXPR-SPEC-2 section 4, FLX-6104)")
    kind = _unify([left, right])
    if kind == "bool" and op not in ("=", "<>"):
        _no("ordering of booleans")
    if kind != "num":
        return Value("bool", f"coalesce({left.sql} {op} {right.sql}, FALSE)")
    body = _bind([left.sql, right.sql], lambda a, b: f"{_n(a)} * {_d(b)} {op} {_n(b)} * {_d(a)}")
    return Value("bool", f"coalesce({body}, FALSE)")


def _arithmetic(op, left, right):
    if _unify([left, right]) != "num":
        _no(f"type error: {op} takes numbers")

    def body(a, b):
        an, ad, bn, bd = _n(a), _d(a), _n(b), _d(b)
        if op in "+-":
            return (
                f"CASE WHEN {ad} % {bd} = 0 THEN {_num(f'{an} {op} {bn} * ({ad} // {bd})', ad)} "
                f"WHEN {bd} % {ad} = 0 THEN {_num(f'{an} * ({bd} // {ad}) {op} {bn}', bd)} "
                f"ELSE {_num(f'{an} * {bd} {op} {bn} * {ad}', f'{ad} * {bd}')} END"
            )
        if op == "*":
            return _num(f"{an} * {bn}", f"{ad} * {bd}")
        sign = f"(CASE WHEN {bn} < 0 THEN -1 ELSE 1 END)"
        undefined = f"{bn} IS NULL OR {bn} = 0"
        return _num(
            f"CASE WHEN {undefined} THEN NULL ELSE {an} * {bd} * {sign} END",
            f"CASE WHEN {undefined} THEN 1 ELSE coalesce({ad} * {bn} * {sign}, 1) END",
        )

    scale = None
    if op in "+-":
        scale = _scales(left.scale, right.scale)
    elif op == "*":
        scale = _scales(left.scale, right.scale, lambda a, b: a + b)
    return Value("num", _bind([left.sql, right.sql], body), scale)


def summary(child, on, function, argument):
    """The value of COUNT, SUM, MIN, MAX or AVG over the child rows (EXPR-SPEC-2 section 5)."""
    table = f"{quote(child[0])} AS {child[1]}"
    if function == "COUNT":
        keep = f" AND {_predicate(argument)}" if argument else ""
        return Value("num", _num(f"(SELECT count(*) FROM {table} WHERE {on}{keep})"), 0)
    inner = f"(SELECT {argument.sql} AS v FROM {table} WHERE {on}) AS v_rows"
    if argument.kind != "num":
        if function in ("MIN", "MAX") and argument.kind in ("str", "date", "ts", "tstz"):
            return Value(argument.kind, f"(SELECT {function.lower()}(v) FROM {inner})")
        _no(f"{function} of a {argument.kind}")
    if argument.scale is None:
        _no(f"FLX-6110: {function} of a number of unbounded scale")
    ten = _power(argument.scale)
    scaled = (
        f"CASE WHEN {_n('v')} IS NULL THEN CAST(NULL AS HUGEINT) "
        f"WHEN ({_n('v')} * {ten}) % {_d('v')} = 0 "
        f"THEN ({_n('v')} * {ten}) // {_d('v')} "
        f"ELSE CAST(error('a value finer than its static scale') AS HUGEINT) END"
    )
    over = "sum" if function == "AVG" else function.lower()
    divisor = f"greatest({ten} * count({_n('v')}), 1)" if function == "AVG" else ten
    sql = (
        f"(SELECT struct_pack(n := CAST({over}({scaled}) AS HUGEINT), "
        f"d := CAST({divisor} AS HUGEINT)) FROM {inner})"
    )
    return Value("num", sql, None if function == "AVG" else argument.scale)


class Compiler:
    def __init__(self, con, contract, flux):
        self.con, self.contract, self.flux = con, contract, flux
        self.aliases = 0
        self.windows = []
        self.links = []
        # How many of the links and windows above decide which rows are covered.
        self.covering = (0, 0)

    def mark_coverage(self):
        self.covering = (len(self.links), len(self.windows))

    def alias(self):
        self.aliases += 1
        return f"t{self.aliases}"

    def column(self, scope, name):
        expose_id, alias = scope
        types = columns(self.con, expose_id)
        if name not in types:
            _no(f"unknown column {name!r} of {expose_id!r}")
        return column_value(f"{alias}.{quote(name)}", types[name])

    def join(self, rel, source, target):
        return " AND ".join(
            f"{target}.{quote(t)} = {source}.{quote(f)}"
            for f, t in zip(rel["fromColumns"], rel["toColumns"], strict=True)
        )

    def link(self, scope, names, column):
        expose_id, alias = scope
        rel = relationship(self.contract, expose_id, names[0])
        if versioned(self.contract, rel["to"]):
            _no("a path into a table with a validity window (FLX-6106, as-of links)")
        self.links.append((expose_id, rel, alias == "e", False))
        target = self.alias()
        inner_scope = (rel["to"], target)
        if len(names) == 1:
            inner = self.column(inner_scope, column)
        else:
            inner = self.link(inner_scope, names[1:], column)
        sql = (
            f"(SELECT {inner.sql} FROM {quote(rel['to'])} AS {target} "
            f"WHERE {self.join(rel, alias, target)})"
        )
        return Value(inner.kind, sql, inner.scale)

    def reaches(self, scope, names):
        expose_id, alias = scope
        rel = relationship(self.contract, expose_id, names[0])
        if versioned(self.contract, rel["to"]):
            _no("a path into a table with a validity window (FLX-6106, as-of links)")
        self.links.append((expose_id, rel, alias == "e", False))
        target = self.alias()
        rest = ""
        if len(names) > 1:
            rest = " AND " + self.reaches((rel["to"], target), names[1:])
        return (
            f"EXISTS (SELECT 1 FROM {quote(rel['to'])} AS {target} "
            f"WHERE {self.join(rel, alias, target)}{rest})"
        )

    def path(self, scope, parts):
        if self.flux:
            root = parts[0]
            if root in ("row", "link", "previous", "CHILDREN") and len(parts) > 1:
                names = set(columns(self.con, scope[0]))
                if self.contract is not None:
                    names |= {r["name"] for r in relationships(self.contract, scope[0])}
                if root in names:
                    _no(f"FLX-6105: {root!r} is both a root and a name")
                if root == "previous":
                    _no("previous")
                if root == "CHILDREN":
                    _no("a children collection used as a path")
                if root == "row" and len(parts) != 2:
                    _no("row. with more than one name")
                if root == "link" and len(parts) < 3:
                    _no("link. without a relationship and a column")
                parts = parts[1:]
        elif len(parts) > 2:
            _no("a path over several links in a contract text")
        if len(parts) == 1:
            return self.column(scope, parts[0])
        return self.link(scope, parts[:-1], parts[-1])

    def compile(self, node, scope):
        tag = node[0]
        return getattr(self, "c_" + tag)(node, scope)

    def c_number(self, node, scope):
        whole, _, fraction = node[1].partition(".")
        return Value("num", _num(literal(whole + fraction), _power(len(fraction))), len(fraction))

    def c_string(self, node, scope):
        return Value("str", literal(node[1]))

    def c_boolean(self, node, scope):
        return Value("bool", "TRUE" if node[1] else "FALSE")

    def c_null(self, node, scope):
        return Value("null", "NULL")

    def c_temporal(self, node, scope):
        kind = {"DATE": "date", "TIMESTAMP": "ts"}[node[1]]
        return Value(kind, f"CAST({literal(node[2])} AS {node[1]})")

    def c_path(self, node, scope):
        return self.path(scope, node[1])

    def c_or(self, node, scope):
        left, right = (_predicate(self.compile(n, scope)) for n in node[1:])
        return Value("bool", f"({left} OR {right})")

    def c_and(self, node, scope):
        left, right = (_predicate(self.compile(n, scope)) for n in node[1:])
        return Value("bool", f"({left} AND {right})")

    def c_not(self, node, scope):
        return Value("bool", f"(NOT {_predicate(self.compile(node[1], scope))})")

    def c_cmp(self, node, scope):
        return _compare(node[1], self.compile(node[2], scope), self.compile(node[3], scope))

    def c_isnull(self, node, scope):
        value = self.compile(node[2], scope)
        if value.kind == "null":
            _no("FLX-6104: IS NULL over the NULL literal")
        inner = _n(value.sql) if value.kind == "num" else value.sql
        return Value("bool", f"({inner} IS {'NOT ' if node[1] else ''}NULL)")

    def c_distinct(self, node, scope):
        equal = same(self.compile(node[2], scope), self.compile(node[3], scope))
        return Value("bool", equal if node[1] else f"(NOT {equal})")

    def _negated(self, result, operands):
        reading = _READING.get()
        reading.used = True
        if not reading.unknown_is_false:
            return Value("bool", f"(NOT {result})")
        missing = " OR ".join(
            f"{_n(v.sql) if v.kind == 'num' else v.sql} IS NULL" for v in operands
        )
        return Value("bool", f"CASE WHEN {missing} THEN FALSE ELSE NOT ({result}) END")

    def c_in(self, node, scope):
        _, negated, left, items = node
        tested = self.compile(left, scope)
        values = [self.compile(item, scope) for item in items]
        if any(v.kind == "null" for v in values):
            _no("FLX-6104: NULL as an IN item")
        parts = [_compare("=", tested, v).sql for v in values]
        result = "(" + " OR ".join(parts) + ")"
        return self._negated(result, [tested, *values]) if negated else Value("bool", result)

    def c_between(self, node, scope):
        _, negated, *terms = node
        tested, low, high = (self.compile(t, scope) for t in terms)
        if any(v.kind == "null" for v in (tested, low, high)):
            _no("FLX-6104: NULL as a BETWEEN operand")
        result = f"({_compare('>=', tested, low).sql} AND {_compare('<=', tested, high).sql})"
        return self._negated(result, [tested, low, high]) if negated else Value("bool", result)

    def c_arith(self, node, scope):
        return _arithmetic(node[1], self.compile(node[2], scope), self.compile(node[3], scope))

    def c_neg(self, node, scope):
        value = self.compile(node[1], scope)
        if value.kind != "num":
            _no("minus of something that is not a number")
        sql = _bind([value.sql], lambda a: _num(f"-{_n(a)}", _d(a)))
        return Value("num", sql, value.scale)

    def c_case(self, node, scope):
        _, branches, otherwise = node
        conditions = [_predicate(self.compile(c, scope)) for c, _ in branches]
        results = [self.compile(r, scope) for _, r in branches]
        results.append(self.compile(otherwise, scope))
        kind = _unify(results)
        whens = " ".join(
            f"WHEN {c} THEN {r.sql}" for c, r in zip(conditions, results, strict=False)
        )
        scale = None
        if kind == "num" and all(r.scale is not None for r in results):
            scale = max(r.scale for r in results)
        return Value(kind, f"CASE {whens} ELSE {results[-1].sql} END", scale)

    def coalesce(self, values):
        kind = _unify(values)
        if kind != "num":
            return Value(kind, f"coalesce({', '.join(v.sql for v in values)})")
        scale = None
        if all(v.scale is not None for v in values):
            scale = max(v.scale for v in values)

        def body(*names):
            whens = " ".join(f"WHEN {_n(x)} IS NOT NULL THEN {x}" for x in names)
            return f"CASE {whens} ELSE {_NULL_NUM} END"

        return Value("num", _bind([v.sql for v in values], body), scale)

    def c_call(self, node, scope):
        _, function, args = node
        if function in _AGGREGATES:
            return self.aggregate(scope, function, args)
        if function in _WINDOWS:
            _no(f"{function} without OVER")
        if function == "ROUND":
            return self.round(scope, args)
        values = [self.compile(a, scope) for a in args]
        if function == "COALESCE" and values:
            return self.coalesce(values)
        if function in ("DAYS_BETWEEN", "MONTHS_BETWEEN", "YEARS_BETWEEN") and len(values) == 2:
            if _unify(values) != "date":
                _no(f"{function} over other than dates")
            part = function.split("_")[0].lower().rstrip("s")
            sql = f"date_sub('{part}', {values[0].sql}, {values[1].sql})"
            return Value("num", _num(sql), 0)
        if function in ("ADD_DAYS", "ADD_MONTHS", "ADD_YEARS") and len(values) == 2:
            return self.add(function, *values)
        if function == "DATE" and len(values) == 1 and values[0].kind == "ts":
            return Value("date", f"CAST({values[0].sql} AS DATE)")
        _no(f"function {function}")

    def add(self, function, date, count):
        if self.flux:
            _no(f"{function} belongs to flux-expr/3 in a FLUX-side text")
        if date.kind != "date" or count.kind != "num" or count.scale != 0:
            _no(f"type error in {function}")
        unit = {"ADD_DAYS": "to_days", "ADD_MONTHS": "to_months", "ADD_YEARS": "to_months"}
        factor = 12 if function == "ADD_YEARS" else 1

        def body(d, n):
            whole = f"CAST(CASE WHEN {_n(n)} % {_d(n)} = 0 THEN {_n(n)} // {_d(n)} END AS INTEGER)"
            moved = f"CAST({d} + {unit[function]}({factor} * {whole}) AS DATE)"
            return (
                f"CASE WHEN {moved} BETWEEN DATE '0001-01-01' AND DATE '9999-12-31' "
                f"THEN {moved} END"
            )

        return Value("date", _bind([date.sql, count.sql], body))

    def round(self, scope, args):
        if len(args) not in (2, 3) or args[1][0] != "number" or "." in args[1][1]:
            _no("ROUND with a scale that is not a non-negative integer literal")
        even = False
        if len(args) == 3:
            if args[2] not in (("string", "HALF_TO_EVEN"), ("string", "HALF_AWAY_FROM_ZERO")):
                _no("ROUND mode")
            even = args[2][1] == "HALF_TO_EVEN"
        places = int(args[1][1])
        value = self.compile(args[0], scope)
        if value.kind != "num":
            _no("ROUND of something that is not a number")
        ten = _power(places)

        def body(a):
            scaled = f"(abs({_n(a)}) * {ten})"
            q = f"({scaled} // {_d(a)})"
            twice = f"(2 * ({scaled} % {_d(a)}))"
            tie = f"{q} % 2 = 1" if even else "TRUE"
            up = f"CASE WHEN {twice} > {_d(a)} OR ({twice} = {_d(a)} AND {tie}) THEN 1 ELSE 0 END"
            sign = f"(CASE WHEN {_n(a)} < 0 THEN -1 ELSE 1 END)"
            return _num(f"{sign} * ({q} + {up})", ten)

        return Value("num", _bind([value.sql], body), places)

    def children(self, scope, node):
        if node[0] != "path" or node[1][0] != "CHILDREN" or len(node[1]) not in (2, 3):
            _no("an aggregate over something that is not a children collection")
        child = node[1][1]
        links = [r for r in relationships(self.contract, child) if r["to"] == scope[0]]
        if len(node[1]) == 3:
            links = [r for r in links if r["name"] == node[1][2]]
        if len(links) != 1:
            _no("FLX-6106: no single relationship for a children collection")
        self.links.append((child, links[0], False, scope[1] == "e"))
        alias = self.alias()
        return (child, alias), self.join(links[0], alias, scope[1])

    def aggregate(self, scope, function, args):
        if not self.flux:
            _no(f"{function} in a contract text")
        if not (len(args) == 2 or (function == "COUNT" and len(args) == 1)):
            _no(f"arguments of {function}")
        child, on = self.children(scope, args[0])
        windows = len(self.windows)
        argument = self.compile(args[1], child) if len(args) == 2 else None
        if len(self.windows) != windows:
            _no("FLX-6107: a window inside an aggregate")
        return summary(child, on, function, argument)

    def c_window(self, node, scope):
        _, function, args, partition, keys = node
        if not self.flux or function not in _WINDOWS:
            _no(f"window {function}")
        if partition[0] != "path":
            _no("PARTITION BY something that is not a relationship")
        parts = partition[1]
        if parts[0] == "link" and len(parts) == 2:
            parts = parts[1:]
        elif len(parts) != 1 or parts[0] in columns(self.con, scope[0]):
            _no("FLX-6105/6106: PARTITION BY")
        rel = relationship(self.contract, scope[0], parts[0])
        before = len(self.windows)
        values = [self.compile(a, scope) for a in args]
        order = []
        for key, descending, first in keys:
            if key[0] != "path":
                _no("a sort key that is not a column")
            value = self.compile(key, scope)
            # A column sorts as it is stored; a linked number would sort by its struct.
            if key[1][-1] in columns(self.con, scope[0]) and len(key[1]) == 1:
                raw = f"{scope[1]}.{quote(key[1][0])}"
            elif value.kind == "num":
                _no("a number sort key over a link")
            else:
                raw = value.sql
            order.append((raw, "DESC" if descending else "ASC", "FIRST" if first else "LAST"))
        if len(self.windows) != before:
            _no("FLX-6107: a window inside a window")
        cols = [f"{scope[1]}.{quote(c)}" for c in rel["fromColumns"]]
        self.windows.append((function, rel, cols, [o[0] for o in order]))
        over = f"PARTITION BY {', '.join(cols)} ORDER BY " + ", ".join(
            f"{raw} {way} NULLS {end}" for raw, way, end in order
        )
        if function in ("ROW_NUMBER", "RANK", "DENSE_RANK"):
            if values:
                _no(f"arguments of {function}")
            return Value("num", _num(f"{function.lower()}() OVER ({over})"), 0)
        if function in ("FIRST_VALUE", "LAST_VALUE"):
            if len(values) != 1 or values[0].kind == "null":
                _no(f"arguments of {function}")
            frame = " ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING"
            sql = f"{function.lower()}({values[0].sql}) OVER ({over}{frame})"
            return Value(values[0].kind, sql, values[0].scale)
        if not 1 <= len(values) <= 3 or values[0].kind == "null":
            _no(f"arguments of {function}")
        step = "1"
        if len(args) > 1:
            if args[1][0] != "number" or not args[1][1].isdigit() or int(args[1][1]) < 1:
                _no(f"offset of {function}")
            step = args[1][1]
        default = "NULL"
        scale = values[0].scale
        if len(values) == 3:
            _unify([values[0], values[2]])
            default = values[2].sql
            scale = _scales(scale, values[2].scale)
        sql = f"{function.lower()}({values[0].sql}, {step}, {default}) OVER ({over})"
        return Value(values[0].kind, sql, scale)

    def check_windows(self, expose_id):
        """Refuse the data on which the documents leave a window's value open."""
        table = "fx_all AS e"
        for index, (function, rel, cols, keys) in enumerate(self.windows):
            counted = "TRUE" if index < self.covering[1] else "e.fx_in"
            missing = " + ".join(f"CAST({c} IS NULL AS INTEGER)" for c in cols)
            parent = self.alias()
            partial = f"({missing}) > 0 AND ({missing}) < {len(cols)}"
            unmatched = (
                f"({missing}) = 0 AND NOT EXISTS (SELECT 1 FROM {quote(rel['to'])} AS {parent} "
                f"WHERE {self.join(rel, 'e', parent)})"
            )
            sql = (
                f"SELECT {counted}, ({partial}) OR ({unmatched}), ({missing}) = {len(cols)} "
                f"FROM {table}"
            )
            flags = fetch(self.con, sql)
            stray = any(odd for _, odd, _ in flags)
            # An odd row may belong to the partition of the rows without a link.
            if any(is_counted and (odd or (empty and stray)) for is_counted, odd, empty in flags):
                _no("a window over half filled or unmatched links")
            if function in _ORDER_BOUND:
                chosen = ", ".join(f"{expr} AS k{i}" for i, expr in enumerate(cols + keys))
                names = ", ".join(f"k{i}" for i in range(len(cols + keys)))
                sql = (
                    f"SELECT 1 FROM (SELECT {chosen}, {counted} AS fx_counted FROM {table}) "
                    f"GROUP BY {names} HAVING count(*) > 1 AND bool_or(fx_counted)"
                )
                if fetch(self.con, sql):
                    _no("ties under a window that depends on the order")


# ---------------------------------------------------------------- the rules


def _compiler(con, contract, rule):
    language = rule.get("language")
    if language not in (None, "flux-expr/2"):
        _no(f"language {language}")
    return Compiler(con, contract, language is not None)


def _split(rows):
    covered = [row for row, is_covered, _ in rows if is_covered]
    violating = [row for row, is_covered, holds in rows if is_covered and not holds]
    return covered, violating


def _run(compiler, expose_id, covered, holds):
    con = compiler.con
    for child, rel, _, _ in compiler.links[: compiler.covering[0]]:
        check_link_strings(con, child, rel)
    fetch(
        con,
        (
            f"CREATE OR REPLACE TEMP TABLE fx_all AS "
            f"SELECT e.*, {covered} AS fx_in FROM {quote(expose_id)} AS e"
        ),
    )
    fetch(con, "CREATE OR REPLACE TEMP VIEW fx_rows AS SELECT * FROM fx_all WHERE fx_in")
    for child, rel, from_rows, to_rows in compiler.links[compiler.covering[0] :]:
        check_link_strings(
            con, child, rel, "fx_rows" if from_rows else None, "fx_rows" if to_rows else None
        )
    compiler.check_windows(expose_id)
    # A window reads every row of its partition; anything else reads the covered rows only.
    if compiler.windows:
        holds, source = f"CASE WHEN e.fx_in THEN {holds} ELSE TRUE END", "fx_all"
    else:
        source = "fx_rows"
    sql = f"SELECT e._row, e.fx_in, {holds} FROM {source} AS e ORDER BY e._row"
    return _split(fetch(con, sql))


def _when(compiler, expose_id, rule):
    if rule.get("when") is None:
        return "TRUE"
    node = parse(rule["when"])
    covered = _predicate(compiler.compile(node, (expose_id, "e")))
    compiler.mark_coverage()
    return covered


def _coverage(compiler, expose_id, rule, earlier, contract):
    """The rows of a rule: its `when`, less those an earlier derive of the column covers."""
    covered = _when(compiler, expose_id, rule)
    for other in earlier:
        first = _compiler(compiler.con, contract, other)
        first.aliases = compiler.aliases + 1000
        taken = _when(first, expose_id, other)
        compiler.aliases = first.aliases
        compiler.links += first.links
        compiler.windows += first.windows
        compiler.mark_coverage()
        covered = f"({covered} AND NOT {taken})"
    return covered


@_under_both_readings
def check_rows(con, expose_id, rule, contract=None):
    """A row violates when the predicate is not TRUE (EXPR-SPEC-2 section 6)."""
    compiler = _compiler(con, contract, rule)
    covered = _when(compiler, expose_id, rule)
    holds = _predicate(compiler.compile(parse(rule["check"]), (expose_id, "e")))
    return _run(compiler, expose_id, covered, holds)


@_under_both_readings
def derive_rows(con, expose_id, rule, contract=None, earlier=(), sentinels=()):
    """A row violates when the column IS DISTINCT FROM the value.

    ``earlier`` holds the derive rules of the same column declared before this one.
    ``sentinels`` holds the columns a link sentinel covers on this expose.
    """
    if "aggregate" in rule:
        return aggregate_rows(con, expose_id, rule, contract, earlier)
    compiler = _compiler(con, contract, rule)
    scope = (expose_id, "e")
    covered = _coverage(compiler, expose_id, rule, earlier, contract)
    node = parse(rule["expr"])
    column = compiler.column(scope, rule["derive"])
    holds = same(column, compiler.compile(node, scope))
    if rule["derive"] in sentinels and rule.get("when") is None and node[0] == "path":
        parts = node[1][1:] if compiler.flux and node[1][0] == "link" else node[1]
        if len(parts) > 1 and parts[0] != "row":
            covered = f"({covered} AND {compiler.reaches(scope, parts[:-1])})"
            compiler.mark_coverage()
    return _run(compiler, expose_id, covered, holds)


@_under_both_readings
def aggregate_rows(con, expose_id, rule, contract, earlier=()):
    """A contract derive with aggregate, read as EXPR-SPEC-2 section 5 reads it."""
    spec = rule["aggregate"]
    compiler = Compiler(con, contract, True)
    scope = (expose_id, "e")
    covered = _coverage(compiler, expose_id, rule, earlier, contract)
    rel = relationship(contract, spec["from"], spec["via"])
    if rel["to"] != expose_id:
        _no("an aggregate whose relationship does not point here")
    if versioned(contract, expose_id):
        _no("an aggregate onto a table with a validity window")
    function = spec["function"].upper()
    children = ("path", ["CHILDREN", spec["from"], spec["via"]])
    args = [children]
    condition = None
    if spec.get("filter") is not None:
        condition = parse(spec["filter"])
    if function == "COUNT":
        if condition:
            args.append(condition)
    elif function in ("SUM", "MIN", "MAX"):
        argument = ("path", [spec["column"]])
        if condition:
            argument = ("case", [(condition, argument)], ("null",))
        args.append(argument)
    else:
        _no(f"aggregate function {function}")
    # The filter and the column are core texts, read in the child's row scope.
    child, on = compiler.children(scope, children)
    compiler.flux = False
    argument = compiler.compile(args[1], child) if len(args) == 2 else None
    value = summary(child, on, function, argument)
    column = compiler.column(scope, rule["derive"])
    if spec.get("ifNone") is not None:
        fallback = str(spec["ifNone"])
        if value.kind == "num":
            if not re.fullmatch(r"-?\d+(\.\d+)?", fallback):
                _no("ifNone that is not a plain decimal")
            node = parse(fallback)
        elif value.kind == "date":
            node = ("temporal", "DATE", fallback)
        elif value.kind == "str":
            node = ("string", fallback)
        else:
            _no(f"ifNone for a {value.kind}")
        value = compiler.coalesce([value, compiler.compile(node, scope)])
    return _run(compiler, expose_id, covered, same(column, value))


@_under_both_readings
def copy_rows(con, expose_id, column, path, contract, earlier=()):
    """A sharedColumns or sharedAttribute copy (EXPR-SPEC-2 section 9).

    ``path`` is the list of relationship names to the owner. The source column is ``column``,
    or the second item when ``column`` is a ``(column, source column)`` pair. An empty path
    copies within the row. Covered rows are those whose whole path reaches a row.
    """
    target, source = column if isinstance(column, tuple) else (column, column)
    compiler = Compiler(con, contract, True)
    scope = (expose_id, "e")
    if path:
        covered = compiler.reaches(scope, list(path))
        compiler.mark_coverage()
        value = compiler.link(scope, list(path), source)
    else:
        covered = "TRUE"
        value = compiler.column(scope, source)
    for other in earlier:
        first = _compiler(con, contract, other)
        first.aliases = compiler.aliases + 1000
        covered = f"({covered} AND NOT {_when(first, expose_id, other)})"
        compiler.links += first.links
        compiler.windows += first.windows
        compiler.mark_coverage()
    return _run(compiler, expose_id, covered, same(compiler.column(scope, target), value))


# ---------------------------------------------------------------- dependencies


def _key(name, duck_type):
    kind, _ = kind_of(duck_type)
    column = quote(name)
    if kind == "str":
        return f"nfc_normalize({column})"
    if kind == "ts" or kind == "tstz":
        return f"epoch_ms({column})"
    if duck_type == "DOUBLE":
        return f"{column} + 0.0"
    return column


def _dependency(con, expose_id, from_columns, to_columns, required):
    types = columns(con, expose_id)
    for name in [*from_columns, *to_columns]:
        if name not in types:
            _no(f"unknown column {name!r} of {expose_id!r}")
    table = quote(expose_id)
    present = " AND ".join(f"{quote(c)} IS NOT NULL" for c in required)
    for name in [*from_columns, *to_columns]:
        if types[name] == "DOUBLE":
            sql = f"SELECT count(*) FROM {table} WHERE {present} AND NOT isfinite({quote(name)})"
            if fetch(con, sql)[0][0]:
                _no("a float that has no decimal value")
    for name in from_columns:
        if types[name].startswith("TIMESTAMP"):
            finer = f"epoch_us({quote(name)}) % 1000 <> 0"
            sql = f"SELECT count(*) FROM {table} WHERE {present} AND {finer}"
            if fetch(con, sql)[0][0]:
                _no("a key timestamp finer than a millisecond")
    keys = [_key(c, types[c]) for c in from_columns]
    key_list = ", ".join(f"{expr} AS k{i}" for i, expr in enumerate(keys))
    names = ", ".join(f"k{i}" for i in range(len(keys)))
    for name in to_columns:
        kind, _ = kind_of(types[name])
        if kind not in ("str", "ts", "tstz"):
            continue
        normal = _key(name, types[name])
        sql = (
            f"SELECT {key_list} FROM {table} WHERE {present} GROUP BY ALL HAVING "
            f"count(DISTINCT {quote(name)}) <> count(DISTINCT {normal})"
        )
        if fetch(con, sql):
            _no("to values that differ only as keys would not")
    values = ", ".join(f"{quote(c)} AS v{i}" for i, c in enumerate(to_columns))
    tos = ", ".join(f"v{i}" for i in range(len(to_columns)))
    on = " AND ".join(f"c.k{i} = w.k{i}" for i in range(len(keys)))
    held = " AND ".join(f"c.v{i} IS NOT DISTINCT FROM w.v{i}" for i in range(len(to_columns)))
    sql = f"""
        WITH c AS (SELECT _row, {key_list}, {values} FROM {table} WHERE {present}),
        g AS (SELECT {names}, {tos}, count(*) AS size, min(_row) AS met FROM c GROUP BY ALL),
        w AS (SELECT * FROM g QUALIFY row_number() OVER
              (PARTITION BY {names} ORDER BY size DESC, met) = 1)
        SELECT c._row, TRUE, ({held}) FROM c JOIN w ON {on} ORDER BY c._row
    """
    return _split(fetch(con, sql))


def _sides(rule):
    if rule.get("when") is not None:
        _no("when on a dependency")
    dependency = rule["dependency"]
    source, target = dependency["from"], dependency["to"]
    if not source or not target or set(source) & set(target):
        _no("a dependency the RFC refuses")
    return dependency, source, target


def dependency_rows(con, expose_id, rule, contract=None):
    """Covered rows, and those that do not carry their key's most common `to` values."""
    _, source, target = _sides(rule)
    return _dependency(con, expose_id, source, target, source)


def dependency_reverse_rows(con, expose_id, rule, contract=None):
    """The reverse count of a bothWays dependency, over rows with both sides present."""
    dependency, source, target = _sides(rule)
    if not dependency.get("bothWays") or len(source) != 1 or len(target) != 1:
        _no("a reverse count without bothWays and one column a side")
    return _dependency(con, expose_id, target, source, [*source, *target])
