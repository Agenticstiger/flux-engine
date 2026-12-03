# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A profile released under differential privacy: its accounting, its noise and its point estimates.

``docs/spec/PROFILE-SPEC.md`` section 3a is the normative description. A profiler that adds noise
states one release-level account (:class:`Accounting`): the measure, the total privacy loss and
the unit of privacy. Each noisy statistic and each noisy clique states its mechanism, its scale
and its share of the total (:class:`Noise`). This module reads those blocks, checks that the
shares add up to no more than the total (ADR 0019), and turns a noisy vector of counts into a
valid distribution, deterministically and in exact arithmetic (:func:`point_estimate`).

Vocabulary, not dependency: the names measure, privacy unit, privacy loss and scale are
OpenDP's (https://docs.opendp.org, ``opendp.measures``). Zero-concentrated DP is
``zero_concentrated_divergence`` and approximate DP is ``fixed_smoothed_max_divergence`` there.
The projection onto the probability simplex is the sort-based algorithm of Duchi, Shalev-Shwartz,
Singer and Chandra, "Efficient projections onto the l1-ball for learning in high dimensions"
(ICML 2008), the "Norm-Sub" post-processing of Wang et al. for noisy frequencies, written in
:class:`fractions.Fraction` so every platform computes the same numbers.

Nothing here draws noise or reads a record: a number that arrives is a number the profiler
released, and everything computed from it is post-processing of that release.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import (
    ROUND_CEILING,
    Context,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    Overflow,
)
from fractions import Fraction
from math import isqrt
from types import MappingProxyType
from typing import Any, Dict, List, Mapping, Optional, Protocol, Sequence, Set, Tuple

from flux_stats.spelling import read_count, read_decimal, read_texts, refuse

__all__ = [
    "APPROXIMATE_DP",
    "Accounting",
    "Follow",
    "MAX_FOLLOWS",
    "MECHANISMS",
    "MEASURES",
    "Noise",
    "PointEstimate",
    "PrivacyLoss",
    "PrivacyShare",
    "Spent",
    "ZERO_CONCENTRATED_DP",
    "check_budget",
    "ceil_ln",
    "point_estimate",
    "read_accounting",
    "read_noise",
    "read_follows",
    "read_share",
    "reach_of",
    "sampling_widening",
    "variance_of",
    "noise_floor",
    "widening",
]

#: Zero-concentrated DP: the loss is rho, and rho adds under composition. OpenDP's
#: ``zero_concentrated_divergence``.
ZERO_CONCENTRATED_DP = "zeroConcentratedDP"
#: Approximate DP: the loss is (epsilon, delta), and each adds under basic composition. Pure DP
#: is delta = 0. OpenDP's ``fixed_smoothed_max_divergence``.
APPROXIMATE_DP = "approximateDP"
MEASURES: Tuple[str, ...] = (ZERO_CONCENTRATED_DP, APPROXIMATE_DP)

#: The mechanisms a noisy statistic may name, with the variance of one noisy cell for a scale
#: ``s`` (:attr:`Noise.variance`): Gaussian ``s^2``; discrete Gaussian at most ``s^2`` (the engine
#: takes ``s^2``); Laplace ``2 s^2``.
MECHANISMS: Tuple[str, ...] = ("gaussian", "discreteGaussian", "laplace")


@dataclass(frozen=True)
class PrivacyLoss:
    """A privacy loss in one measure: ``rho``, or ``epsilon`` and ``delta``."""

    rho: Optional[Fraction] = None
    epsilon: Optional[Fraction] = None
    delta: Optional[Fraction] = None

    def as_document(self) -> Mapping[str, str]:
        """The loss as a document spells it, each number a decimal string."""
        out = {}
        for key in ("rho", "epsilon", "delta"):
            value = getattr(self, key)
            if value is not None:
                out[key] = _text(value)
        return out


def _text(value: Fraction) -> str:
    """An exact decimal text of *value* when it terminates, else ``numerator/denominator``."""
    denominator = value.denominator
    while denominator % 2 == 0:
        denominator //= 2
    while denominator % 5 == 0:
        denominator //= 5
    if denominator != 1:
        return f"{value.numerator}/{value.denominator}"
    text = format(Decimal(value.numerator) / Decimal(value.denominator), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


@dataclass(frozen=True)
class Accounting:
    """The release-level account: the measure, the total privacy loss and the unit of privacy.

    ``unit`` is an expose id: neighbouring data sets differ by adding or removing one row of that
    expose (OpenDP's symmetric distance at distance one).
    """

    measure: str
    total: PrivacyLoss
    unit: str
    #: The relationships the unit follows (format 1-4-0), each with its public cap; empty for a unit
    #: that is one row of the expose.
    follows: Tuple[Follow, ...] = ()
    #: ``m_T`` for every table the unit reaches (:func:`reach_of`); empty when the
    #: unit follows nothing, and then :meth:`reach` is 1 for the expose and 0 for every other table.
    reached: Mapping[str, int] = field(default_factory=dict)
    #: The profiler declares that the structure of the release was chosen without the data, or is
    #: part of it (PROFILE-SPEC.md section 3a): the levels and bin edges of its histograms and
    #: cliques, the bins of every ``groupByBins``, the group keys of its grouped noisy statistics,
    #: the ``sampleSize`` bands, every ``rowFloor`` and every ``maxChildren``. The engine cannot
    #: check it.
    public_structure: bool = False
    #: Format 1-6-0 (PROFILE-SPEC.md section 3a, ADR 0041): the owner's identifier of the set of
    #: records the release was made from, whether the release's noise bounds all it published
    #: (``full``) or not (``partial``), and what it leaves out, sorted. ``None`` before 1-6-0.
    records: Optional[str] = None
    covers: Optional[str] = None
    leaves_out: Tuple[str, ...] = ()

    def reach(self, table: str) -> int:
        """``m_T``: how many rows of *table* one unit contributes. 1 for the expose, 0 for a table the
        unit does not reach."""
        if table == self.unit:
            return 1
        return self.reached.get(table, 0)


@dataclass(frozen=True)
class Noise:
    """One noisy statistic's mechanism, scale and share of the budget."""

    mechanism: str
    scale: Fraction
    loss: PrivacyLoss
    #: The L1 sensitivity and the squared L2 sensitivity the share was checked at, under adding or
    #: removing one unit of privacy (:func:`read_noise`), so an accountant can recompute the loss
    #: from the mechanism and the scale. ``None`` for a part built without them. Neither takes part in
    #: equality or hashing: they follow from where the part sits, not from what it publishes.
    l1: Optional[Fraction] = field(default=None, compare=False)
    l2_squared: Optional[Fraction] = field(default=None, compare=False)

    @property
    def variance(self) -> Fraction:
        """The variance of one noisy cell, exact. The discrete Gaussian's is not above ``scale^2``."""
        return variance_of(self.mechanism, self.scale)


@dataclass(frozen=True)
class PrivacyShare:
    """A share of the budget with no mechanism and no scale: a bare ``privacyLoss``.

    It is what choosing cliques or releasing a domain spent (``cliqueSelection``): the profiler
    states the loss, and there is no noise block to check it against. It adds to the account as a
    :class:`Noise` does, in the account's measure.
    """

    loss: PrivacyLoss


class Spent(Protocol):
    """A part of the account: anything that states the privacy loss it spends."""

    @property
    def loss(self) -> PrivacyLoss: ...


def variance_of(mechanism: str, scale: Fraction) -> Fraction:
    """The variance of one cell released by *mechanism* at *scale*: ``scale^2``, or twice it for Laplace."""
    square = scale * scale
    return 2 * square if mechanism == "laplace" else square


def _mapping(value: Any, where: str, keys: Sequence[str]) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise refuse(where, f"expected an object, got {type(value).__name__}")
    found = {str(key) for key in value}
    unknown = sorted(found - set(keys))
    if unknown:
        raise refuse(where, f"unknown key {unknown[0]!r}")
    missing = [key for key in keys if key not in found]
    if missing:
        raise refuse(where, f"missing key {missing[0]!r}")
    return value


def _loss(value: Any, where: str, measure: str) -> PrivacyLoss:
    """A privacy loss in *measure*: positive rho, or positive epsilon and a delta in [0, 1)."""
    if measure == ZERO_CONCENTRATED_DP:
        raw = _mapping(value, where, ("rho",))
        rho = read_decimal(raw["rho"], f"{where}.rho")
        if rho <= 0 or str(raw["rho"]).startswith("-"):
            raise refuse(f"{where}.rho", "a privacy loss is above zero")
        return PrivacyLoss(rho=rho)
    raw = _mapping(value, where, ("epsilon", "delta"))
    epsilon = read_decimal(raw["epsilon"], f"{where}.epsilon")
    delta = read_decimal(raw["delta"], f"{where}.delta")
    if epsilon <= 0:
        raise refuse(f"{where}.epsilon", "a privacy loss is above zero")
    if not 0 <= delta < 1:
        raise refuse(f"{where}.delta", "delta lies in [0, 1)")
    return PrivacyLoss(epsilon=epsilon, delta=delta)


# ---------------------------------------------------------------------------
# A unit of privacy that follows its child rows (ADR 0037)
# ---------------------------------------------------------------------------

# A unit with ``follows`` is one row of the expose with the rows of child tables that reference it
# through the listed relationships, which form a tree rooted at the expose; ``m_T`` is the product of
# the caps along the one path into a table, and a noisy statistic of ``T`` is charged ``m_T`` times
# the sensitivity of one row of ``T``. Two paths into one table, or a parent the unit does not reach,
# would make the stated reach understate what one unit changes, so both are refused.

#: The most relationships one unit may follow.
MAX_FOLLOWS = 1024


@dataclass(frozen=True)
class Follow:
    """One followed relationship: its two ends and the fixed public cap on children per parent."""

    parent_table: str
    parent_columns: Tuple[str, ...]
    child_table: str
    child_columns: Tuple[str, ...]
    max_children: int


def _end(value: Any, where: str) -> Tuple[str, Tuple[str, ...]]:
    if not isinstance(value, Mapping):
        raise refuse(where, f"expected an object, got {type(value).__name__}")
    unknown = sorted(str(key) for key in value if key not in ("table", "columns"))
    if unknown:
        raise refuse(where, f"unknown key {unknown[0]!r}")
    for key in ("table", "columns"):
        if key not in value:
            raise refuse(where, f"missing key {key!r}")
    table = read_texts([value["table"]], f"{where}.table")[0]
    columns = tuple(read_texts(value["columns"], f"{where}.columns"))
    if not columns:
        raise refuse(f"{where}.columns", "names at least one key column")
    return table, columns


def _follow(value: Any, where: str) -> Follow:
    if not isinstance(value, Mapping):
        raise refuse(where, f"expected an object, got {type(value).__name__}")
    unknown = sorted(str(key) for key in value if key not in ("parent", "child", "maxChildren"))
    if unknown:
        raise refuse(where, f"unknown key {unknown[0]!r}")
    for key in ("parent", "child", "maxChildren"):
        if key not in value:
            raise refuse(where, f"missing key {key!r}")
    parent_table, parent_columns = _end(value["parent"], f"{where}.parent")
    child_table, child_columns = _end(value["child"], f"{where}.child")
    if len(parent_columns) != len(child_columns):
        raise refuse(where, "a parent and a child key have the same number of columns")
    cap = read_count(value["maxChildren"], f"{where}.maxChildren")
    if cap < 1:
        raise refuse(
            f"{where}.maxChildren", "a cap on children per parent is a count of at least 1"
        )
    return Follow(parent_table, parent_columns, child_table, child_columns, cap)


def read_follows(value: Any, where: str) -> Tuple[Follow, ...]:
    """Read the ``follows`` list of a ``privacyUnit``: each entry on its own, not yet as a tree."""
    if not isinstance(value, list):
        raise refuse(where, f"expected a list, got {type(value).__name__}")
    if not value:
        raise refuse(where, "follows names at least one relationship, or is left out")
    if len(value) > MAX_FOLLOWS:
        raise refuse(where, f"follows names at most {MAX_FOLLOWS} relationships")
    return tuple(_follow(item, f"{where}[{index}]") for index, item in enumerate(value))


def reach_of(unit: str, follows: Sequence[Follow], where: str) -> Mapping[str, int]:
    """``m_T`` of every table the followed relationships reach, the expose included, or refuse.

    The relationships must form a tree rooted at *unit* (see the module text); an entry that breaks
    that is refused with ``FLX-5036`` at ``where[index]``, never quoting a value of the document.
    """
    parent_of = _children_by_table(unit, follows, where)
    reach: Dict[str, int] = {unit: 1}
    for index, entry in enumerate(follows):
        if entry.child_table in reach:
            continue
        path = _path_into(entry, parent_of, reach, f"{where}[{index}]")
        count = reach[path[-1].parent_table]
        for step in reversed(path):
            count *= step.max_children
            reach[step.child_table] = count
    return MappingProxyType(reach)


def _children_by_table(unit: str, follows: Sequence[Follow], where: str) -> Dict[str, Follow]:
    """Each followed relationship by its child table, refusing a table with two paths into it."""
    parent_of: Dict[str, Follow] = {}
    for index, entry in enumerate(follows):
        at = f"{where}[{index}]"
        if entry.child_table == unit:
            raise refuse(at, "the unit's own expose is never the child of a followed relationship")
        if entry.child_table in parent_of:
            raise refuse(
                at,
                "a table is the child of one followed relationship only: a second path into it "
                "would make the stated reach understate what one unit changes",
            )
        parent_of[entry.child_table] = entry
    return parent_of


def _path_into(
    entry: Follow, parent_of: Mapping[str, Follow], reach: Mapping[str, int], at: str
) -> List[Follow]:
    """The relationships from *entry* up to one whose parent is already reached, *entry* first."""
    path: List[Follow] = []
    seen: Set[str] = set()
    current = entry
    while True:
        if current.child_table in seen:
            raise refuse(at, "followed relationships form no cycle")
        seen.add(current.child_table)
        path.append(current)
        if current.parent_table in reach:
            return path
        found = parent_of.get(current.parent_table)
        if found is None:
            raise refuse(
                at,
                "the parent of a followed relationship is the unit's expose or a table another "
                "followed relationship reaches: the rows of a parent the unit does not reach "
                "move with that parent, not with the unit",
            )
        current = found


#: The members format 1-6-0 adds to the ``privacy`` block (PROFILE-SPEC.md section 3a).
COVER_KEYS: Tuple[str, ...] = ("records", "covers", "leavesOut")
#: ``records``: ASCII only, so no normalisation can make two equal-looking values differ.
_RECORDS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}")
_MOST_LEAVES_OUT = 64
_LONGEST_LEAVE_OUT = 256


def _read_cover(value: Mapping[str, Any], where: str) -> Tuple[Optional[str], str, Tuple[str, ...]]:
    """``records``, ``covers`` and ``leavesOut`` of a 1-6-0 ``privacy`` block, or refuse them."""
    records = value.get("records")
    if "records" in value and (not isinstance(records, str) or not _RECORDS.fullmatch(records)):
        raise refuse(
            f"{where}.records",
            "is 1 to 256 ASCII letters, digits, '.', '_', ':', '/' and '-', starting with a letter "
            "or a digit",
        )
    if "covers" not in value:
        raise refuse(
            f"{where}.covers", "is required in a format 1-6-0 document with a privacy block"
        )
    covers = value["covers"]
    if covers not in ("full", "partial"):
        raise refuse(f"{where}.covers", "is 'full' or 'partial'")
    if (covers == "partial") != ("leavesOut" in value):
        raise refuse(f"{where}.leavesOut", "is present exactly when covers is 'partial'")
    leaves: Tuple[str, ...] = ()
    if "leavesOut" in value:
        raw = value["leavesOut"]
        if (
            not isinstance(raw, list)
            or not 1 <= len(raw) <= _MOST_LEAVES_OUT
            or not all(
                isinstance(item, str)
                and 1 <= len(item) <= _LONGEST_LEAVE_OUT
                and not any(ord(char) < 32 or 127 <= ord(char) < 160 for char in item)
                for item in raw
            )
            or len(set(raw)) != len(raw)
        ):
            raise refuse(
                f"{where}.leavesOut",
                f"is 1 to {_MOST_LEAVES_OUT} distinct texts, each 1 to {_LONGEST_LEAVE_OUT} "
                "characters with no control character",
            )
        leaves = tuple(sorted(raw))
    return (records if isinstance(records, str) else None), covers, leaves


def _split_cover(
    value: Any, where: str, *, from_1_6: bool
) -> Tuple[Any, Tuple[Optional[str], Optional[str], Tuple[str, ...]]]:
    """The ``privacy`` block without its 1-6-0 cover members, and the cover read from them.

    An earlier format that holds a cover member is refused by its name.
    """
    if not isinstance(value, Mapping):
        return value, (None, None, ())
    cover = {key: value[key] for key in COVER_KEYS if key in value}
    if cover and not from_1_6:
        raise refuse(
            f"{where}.{sorted(cover)[0]}",
            "is a member of format 1-6-0, and the document names an earlier format",
        )
    rest = {key: item for key, item in value.items() if key not in COVER_KEYS}
    return rest, (_read_cover(cover, where) if from_1_6 else (None, None, ()))


def read_accounting(value: Any, where: str, *, from_1_6: bool = False) -> Accounting:
    """Read the ``privacy`` block: ``measure``, ``privacyLoss`` and ``privacyUnit``.

    In a document of format 1-6-0 (*from_1_6*) also ``records``, ``covers`` and ``leavesOut``;
    ``covers`` is then required. An earlier format that holds any of the three is refused.
    """
    value, (records, covers, leaves) = _split_cover(value, where, from_1_6=from_1_6)
    allowed = {"measure", "privacyLoss", "privacyUnit", "publicStructure"}
    unknown = (
        sorted(str(key) for key in value if key not in allowed)
        if isinstance(value, Mapping)
        else []
    )
    if unknown:
        raise refuse(where, f"unknown key {unknown[0]!r}")
    declared = value.get("publicStructure") if isinstance(value, Mapping) else None
    if isinstance(value, Mapping) and "publicStructure" in value and not isinstance(declared, bool):
        # A present null is not "undeclared": the schema holds a boolean, and so does this.
        raise refuse(f"{where}.publicStructure", "is true or false")
    raw = _mapping(
        (
            {key: item for key, item in value.items() if key != "publicStructure"}
            if isinstance(value, Mapping)
            else value
        ),
        where,
        ("measure", "privacyLoss", "privacyUnit"),
    )
    measure = raw["measure"]
    if measure not in MEASURES:
        raise refuse(f"{where}.measure", f"a measure is one of {list(MEASURES)}")
    unit = raw["privacyUnit"]
    if not isinstance(unit, Mapping):
        raise refuse(f"{where}.privacyUnit", f"expected an object, got {type(unit).__name__}")
    unit = _mapping(
        unit, f"{where}.privacyUnit", ("expose", "follows") if "follows" in unit else ("expose",)
    )
    expose = unit["expose"]
    if not isinstance(expose, str) or not expose:
        raise refuse(f"{where}.privacyUnit.expose", "the unit of privacy is an expose id")
    follows: Tuple[Follow, ...] = ()
    reached: Mapping[str, int] = {}
    if "follows" in unit:
        at = f"{where}.privacyUnit.follows"
        follows = read_follows(unit["follows"], at)
        reached = reach_of(expose, follows, at)
    return Accounting(
        measure=measure,
        total=_loss(raw["privacyLoss"], f"{where}.privacyLoss", measure),
        unit=expose,
        follows=follows,
        reached=MappingProxyType(dict(reached)),
        public_structure=declared is True,
        records=records,
        covers=covers,
        leaves_out=leaves,
    )


def read_noise(
    value: Any,
    where: str,
    accounting: Accounting,
    *,
    l1: Fraction,
    l2_squared: Fraction,
) -> Noise:
    """Read a ``noise`` block: ``mechanism``, ``scale`` and the share ``privacyLoss``.

    ``l1`` and ``l2_squared`` are the L1 sensitivity and the squared L2 sensitivity of what the
    block noises, under adding or removing one unit of privacy: the sensitivity of one row of the
    table, times the table's reach (:meth:`Accounting.reach`). They have no default: a count table
    passes its reach for both, written out, so a caller that forgets them fails instead of charging a
    sensitivity of one by accident.
    """
    raw = _mapping(value, where, ("mechanism", "scale", "privacyLoss"))
    mechanism = raw["mechanism"]
    if mechanism not in MECHANISMS:
        raise refuse(f"{where}.mechanism", f"a mechanism is one of {list(MECHANISMS)}")
    scale = read_decimal(raw["scale"], f"{where}.scale")
    if scale <= 0 or str(raw["scale"]).startswith("-"):
        raise refuse(f"{where}.scale", "a noise scale is above zero")
    loss = _loss(raw["privacyLoss"], f"{where}.privacyLoss", accounting.measure)
    _require_spent(mechanism, scale, loss, f"{where}.privacyLoss", l1=l1, l2_squared=l2_squared)
    return Noise(mechanism=mechanism, scale=scale, loss=loss, l1=l1, l2_squared=l2_squared)


def read_share(value: Any, where: str, accounting: Accounting) -> PrivacyShare:
    """Read ``{"privacyLoss": ...}``, a share stated without a mechanism, in the account's measure."""
    raw = _mapping(value, where, ("privacyLoss",))
    return PrivacyShare(loss=_loss(raw["privacyLoss"], f"{where}.privacyLoss", accounting.measure))


#: The arithmetic that turns a rho and a delta into an epsilon: 60 significant digits and every
#: inexact result rounded up, so the same digits on every platform and never below the exact value.
#: Written out here, not taken from the thread's context, so no setting of the caller can move it.
_EPSILON_CONTEXT = Context(
    prec=60,
    rounding=ROUND_CEILING,
    Emin=-999_999_999,
    Emax=999_999_999,
    traps=[InvalidOperation, Overflow, DivisionByZero],
)


def _epsilon_at_delta(rho: Fraction, delta: Fraction) -> Fraction:
    """An upper bound on ``rho + 2 sqrt(rho ln(1 / delta))``, as an exact rational.

    Bun and Steinke (2016), Proposition 1.3: a mechanism that is rho-zero-concentrated DP is
    (epsilon, delta)-DP for every delta in (0, 1) with this epsilon. The value is computed in
    :class:`decimal.Decimal` at 60 digits with every inexact step rounded up. The logarithm and the
    square root are the two operations that round half to even whatever the context says, so each is
    moved to the next representable number above, which is never below the exact value. The result
    is a little above the true epsilon (about 1e-58 of it) and never below it, so a stated epsilon
    that reaches it is at least what the mechanism spends. ``rho`` is above zero and ``delta`` in
    ``(0, 1)``. A value the arithmetic cannot hold raises :class:`ArithmeticError`.
    """
    ctx = _EPSILON_CONTEXT
    rho_up = ctx.divide(Decimal(rho.numerator), Decimal(rho.denominator))
    inverse = ctx.divide(Decimal(delta.denominator), Decimal(delta.numerator))
    log_up = ctx.next_plus(ctx.ln(inverse))
    root_up = ctx.next_plus(ctx.sqrt(ctx.multiply(rho_up, log_up)))
    epsilon = ctx.add(rho_up, ctx.multiply(Decimal(2), root_up))
    return Fraction(epsilon)


def _require_spent(
    mechanism: str,
    scale: Fraction,
    loss: PrivacyLoss,
    where: str,
    *,
    l1: Fraction,
    l2_squared: Fraction,
) -> None:
    """Refuse a share below what the mechanism spends on a release of the stated sensitivity (ADR 0019).

    ``l1`` is the L1 sensitivity and ``l2_squared`` the squared L2 sensitivity of the released
    vector under adding or removing one row of the unit's expose. A count table has both equal to
    one: a row lands in one cell. Each pairing of a mechanism and a measure is checked, in exact
    arithmetic, and a stated share is at least what is spent (a larger one is slack):

    * A Gaussian or discrete Gaussian of scale ``s`` spends rho = ``l2_squared`` / (2 s^2)
      (Canonne, Kamath and Steinke 2020 for the discrete one). Under zero-concentrated DP the
      share is at least that rho.
    * A Gaussian or discrete Gaussian under approximate DP states a delta in (0, 1), for it never
      satisfies delta = 0, and an epsilon at least ``rho + 2 sqrt(rho ln(1 / delta))`` with that
      rho (Bun and Steinke 2016, Proposition 1.3). The bound is computed by
      :func:`_epsilon_at_delta`, rounded up, and compared with the stated epsilon exactly.
    * A Laplace of scale ``b`` spends epsilon = ``l1`` / b under approximate DP, with any delta.
    * A Laplace under zero-concentrated DP spends rho = (``l1`` / b)^2 / 2, since an epsilon-DP
      release is (epsilon^2 / 2)-zero-concentrated DP (Bun and Steinke 2016, Proposition 1.4). A
      tighter stated rho cannot be checked and is refused.

    A refusal names the formula and never a value of the document.
    """
    if l1 <= 0 or l2_squared <= 0:
        raise ValueError("a sensitivity is above zero")
    if mechanism == "laplace":
        _require_laplace(scale, loss, where, l1)
    else:
        _require_gaussian(scale, loss, where, l2_squared)


def _require_laplace(scale: Fraction, loss: PrivacyLoss, where: str, l1: Fraction) -> None:
    """A Laplace's share: epsilon at least ``l1 / scale``, or rho at least half its square."""
    epsilon = l1 / scale
    if loss.rho is not None:
        if loss.rho < epsilon * epsilon / 2:
            raise refuse(
                where,
                f"states a rho below ({_text(l1)} / scale)^2 / 2, "
                "what a Laplace spends under zero-concentrated DP",
            )
    elif loss.epsilon is not None and loss.epsilon < epsilon:
        raise refuse(
            where, f"states an epsilon below {_text(l1)} / scale, what a count table spends"
        )


def _require_gaussian(scale: Fraction, loss: PrivacyLoss, where: str, l2_squared: Fraction) -> None:
    """A (discrete) Gaussian's share: rho at least ``l2_squared / (2 scale^2)``, or its epsilon."""
    rho = l2_squared / (2 * scale * scale)
    if loss.rho is not None:
        if loss.rho < rho:
            raise refuse(
                where,
                f"states a rho below {_text(l2_squared)} / (2 scale^2), what a count table spends",
            )
        return
    if loss.epsilon is None or loss.delta is None:
        return
    if not 0 < loss.delta < 1:
        raise refuse(
            where, "states a delta outside (0, 1), and a Gaussian never satisfies delta = 0"
        )
    try:
        needed = _epsilon_at_delta(rho, loss.delta)
    except (ArithmeticError, ValueError):
        raise refuse(
            where, "states a delta or a scale too extreme for its epsilon to be checked"
        ) from None
    if loss.epsilon < needed:
        raise refuse(
            where,
            "states an epsilon below rho + 2 sqrt(rho ln(1 / delta)) with rho = "
            f"{_text(l2_squared)} / (2 scale^2), what a Gaussian spends at that delta",
        )


def check_budget(accounting: Accounting, parts: Sequence[Tuple[str, Spent]]) -> None:
    """Refuse a release whose parts add up to more than its total (ADR 0019).

    Under zero-concentrated DP the parts' rho adds; under approximate DP their epsilon adds and
    their delta adds (basic composition). Each is compared on its own, in exact arithmetic. A
    total above what the parts spend is accepted, and so is one with no part at all: a stated loss
    is an upper bound, and overstating it is the conservative side. The grade does not rest on the
    block alone (ADR 0020), so a block that nothing spends earns no grade. ``parts`` pairs each
    part's place in the document with its :class:`Noise` or :class:`PrivacyShare`.
    """
    total = accounting.total
    for key in ("rho", "epsilon", "delta"):
        limit = getattr(total, key)
        if limit is None:
            continue
        spent = sum((getattr(noise.loss, key) for _, noise in parts), Fraction(0))
        if spent > limit:
            names = ", ".join(where for where, _ in parts[:3])
            more = "" if len(parts) <= 3 else f" and {len(parts) - 3} more"
            raise refuse(
                "profile.privacy",
                f"the parts add up to more than the total {key} "
                f"({len(parts)} parts, among them {names}{more})",
            )


# ---------------------------------------------------------------------------
# A noisy vector of counts as a distribution
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PointEstimate:
    """A noisy vector of cell counts read as a point estimate: a distribution and a size.

    ``total`` is the sum of the noisy values, the estimate of the records behind them (it can be
    zero or below when the noise swamps the counts). ``weights`` are the cells after the
    projection of :func:`point_estimate`: non-negative, adding up to ``total`` when ``total`` is
    above zero, and equal otherwise.
    """

    total: Fraction
    weights: Tuple[Fraction, ...]

    @property
    def shares(self) -> Tuple[Fraction, ...]:
        """The cells as a distribution: non-negative and adding up to exactly one."""
        if self.total <= 0:
            return tuple(Fraction(1, len(self.weights)) for _ in self.weights)
        return tuple(weight / self.total for weight in self.weights)

    @property
    def records(self) -> int:
        """The estimated record count: the total rounded half up, and zero when it is not above zero."""
        if self.total <= 0:
            return 0
        return int(self.total + Fraction(1, 2))

    @property
    def counts(self) -> Tuple[int, ...]:
        """Whole counts that add up to :attr:`records`: the shares by the largest remainder.

        Each cell takes the whole part of its share of the records, and the records that are left
        go one each to the cells with the largest remainders, the lowest position first among
        equals. All-integer, deterministic, and equal to the noisy values themselves when those
        are whole, non-negative and add up to a whole number.
        """
        size = self.records
        if size == 0:
            return tuple(0 for _ in self.weights)
        exact = [share * size for share in self.shares]
        counts = [int(value) for value in exact]
        order = sorted(range(len(exact)), key=lambda i: (-(exact[i] - counts[i]), i))
        for position in order[: size - sum(counts)]:
            counts[position] += 1
        return tuple(counts)


def point_estimate(noisy: Sequence[Fraction]) -> PointEstimate:
    """The noisy counts as a valid distribution, by one rule, in exact arithmetic.

    Let ``x`` be the noisy values and ``T`` their sum. When ``T`` is above zero the estimate is the
    Euclidean projection of ``x`` onto ``{p : p >= 0, sum p = T}``: each cell is ``max(x_i - t, 0)``
    for the one threshold ``t`` that makes them add up to ``T`` (found by sorting, exactly). A
    vector that is already non-negative is returned as it is (``t = 0``), and a negative cell
    takes the mass it lacked from the cells above it, evenly. The shares are the cells over
    ``T``. When ``T`` is not above zero the vector carries no information about the shares, and
    they are equal. The result depends on the values alone, never on their order of arrival.
    """
    if not noisy:
        raise ValueError("a vector of counts has at least one cell")
    values = [Fraction(value) for value in noisy]
    total = sum(values, Fraction(0))
    if total <= 0:
        return PointEstimate(total=total, weights=tuple(Fraction(0) for _ in values))
    ordered = sorted(values, reverse=True)
    running = Fraction(0)
    threshold = Fraction(0)
    for count, value in enumerate(ordered, start=1):
        running += value
        candidate = (running - total) / count
        if value - candidate > 0:
            threshold = candidate
        else:
            break
    weights = tuple(max(value - threshold, Fraction(0)) for value in values)
    return PointEstimate(total=total, weights=weights)


# ---------------------------------------------------------------------------
# How far noise can move a distribution
# ---------------------------------------------------------------------------

#: The exponent of the confidence the widening is taken at: the noise stays inside its bound
#: with probability at least ``1 - e^-5``, about 0.993, when it is Gaussian.
CONFIDENCE_EXPONENT = 5

_PLACES = 12


def _root_up(value: Fraction) -> Fraction:
    """A square root of a non-negative rational, rounded up to :data:`_PLACES` decimal places.

    Exact integer arithmetic, so the same number on every platform, and never below the root.
    """
    scale = 10 ** (2 * _PLACES)
    scaled = -((-value.numerator * scale) // value.denominator)  # the ceiling of value * scale
    root = isqrt(scaled)
    if root * root < scaled:
        root += 1
    return Fraction(root, 10**_PLACES)


def widening(cell_variance: Fraction, cells: int, total: Fraction, records: int) -> Fraction:
    """How much a noisy count table's tolerance widens: the noise's reach on a total variation.

    A reference of ``cells`` cells, each a count with independent noise of variance ``v``, whose
    noisy values add up to ``total`` (``T``, the exact estimated number of records) and whose
    point estimate is spelled as whole counts over ``records`` (``K``). The cells' shares err by
    ``eta_i / T``, and the total variation distance of the normalised estimate from the true
    distribution is at most ``|eta|_1 / T``. With ``m`` cells, ``|eta|_1 <= sqrt(m) |eta|_2``, and
    for Gaussian ``eta``, with probability at least ``1 - e^-t`` (Laurent and Massart 2000, Lemma
    1), ``|eta|_2 <= sqrt(m v) + sqrt(2 t v)``. Taking ``t = 5``, the bound is::

        w = sqrt(m) * (sqrt(m v) + sqrt(10 v)) / T  +  m / (2 K)

    The last term is the most the whole counts the estimate is spelled in (largest remainder) can
    differ from its shares. Each root is rounded up to 12 decimal places, in exact integers, and
    ``w`` is rounded up to 12 places, so it is a terminating decimal and never below the bound.
    ``total`` and ``records`` must be above zero. The bound is for the estimate before its
    projection onto the non-negative vectors, and needs the cells' noise to have a covariance at
    most ``v`` times the identity. A discrete Gaussian is sub-Gaussian with a variance proxy of
    ``scale^2`` (Canonne, Kamath and Steinke 2020), and the same tail holds for a sub-Gaussian
    vector (Hsu, Kakade and Zhang 2012), so it holds for it with ``v = scale^2``. A Laplace's tails
    are heavier, so its pass rate is the one the tests measure (SCORECARD-SPEC.md section 9).
    """
    if total <= 0 or records <= 0 or cells <= 0:
        raise ValueError("a widening needs cells, a total and a record count above zero")
    count = Fraction(cells)
    reach = _root_up(count) * (
        _root_up(count * cell_variance) + _root_up(2 * CONFIDENCE_EXPONENT * cell_variance)
    )
    return _round_up(reach / Fraction(total) + count / (2 * records))


def _round_up(value: Fraction) -> Fraction:
    """*value* rounded up to :data:`_PLACES` decimal places, in exact integers."""
    scale = 10**_PLACES
    return Fraction(-((-value.numerator * scale) // value.denominator), scale)


def sampling_widening(
    cells: int, rows: int, largest_share: Fraction, *, exact_allocation: bool = False
) -> Fraction:
    """How much a distance tolerance widens because a run generated ``rows`` rows by sampling.

    A reference of ``cells`` cells (``m``) is compared with the shares of ``rows`` rows (``n``),
    each drawn independently, so a cell's count has a variance of at most ``v = n p`` for the
    largest share ``p`` any cell has. This is the bound of :func:`widening` with the noise's
    variance replaced by ``v``, the total and the record count both ``n``::

        w = sqrt(m) * (sqrt(m v) + sqrt(10 v)) / n  +  m / (2 n)

    rounded as :func:`widening` rounds it: each root up to 12 decimal places and ``w`` up to 12
    places, so it is a terminating decimal and never below the bound. With ``exact_allocation``
    the run places whole counts by largest remainder, so the shares carry no sampling variance
    and only the rounding term ``m / (2 n)`` remains, rounded up to 12 places. ``cells`` and
    ``rows`` must be at least one and ``largest_share`` in ``(0, 1]``.
    """
    if rows < 1 or cells < 1:
        raise ValueError("a sampling widening needs at least one cell and one row")
    if not 0 < largest_share <= 1:
        raise ValueError("a sampling widening needs a largest share above zero and at most one")
    if exact_allocation:
        return _round_up(Fraction(cells, 2 * rows))
    return widening(rows * Fraction(largest_share), cells, Fraction(rows), rows)


# ---------------------------------------------------------------------------
# When a noisy count stands clear of its noise
# ---------------------------------------------------------------------------

#: e between two rationals 10^-39 apart, so a power of e can be compared with a whole number
#: exactly: ``_E_BELOW < e < _E_ABOVE``.
_E_BELOW = Fraction(2718281828459045235360287471352662497757, 10**39)
_E_ABOVE = _E_BELOW + Fraction(1, 10**39)


def ceil_ln(count: int) -> int:
    """The least whole ``k`` with ``e^k >= count``, that is ``ceil(ln(count))``, in exact arithmetic.

    ``e^k`` is compared with ``count`` through rationals on either side of ``e``, so the answer is
    the same on every platform. ``count`` must be at least one. A power of e is never a whole
    number past ``e^0``, so the comparison is decided once the two bounds of ``e^k`` fall on one
    side of ``count``; :class:`ArithmeticError` if they ever straddle it, which needs a ``count``
    within one part in about 10^37 of a power of e.
    """
    if count < 1:
        raise ValueError("ceil_ln needs a count of at least one")
    k, below, above = 0, Fraction(1), Fraction(1)
    while True:
        if below >= count:
            return k
        if above >= count:
            raise ArithmeticError(f"e^{k} cannot be told from {count} at this precision")
        k, below, above = k + 1, below * _E_BELOW, above * _E_ABOVE


def noise_floor(mechanism: str, scale: Fraction, cells: int) -> Fraction:
    """The count a noisy cell must exceed to stand clear of the noise, among ``cells`` cells.

    Each of ``m`` cells carries independent noise, and a cell whose true count is zero is read as
    noise alone. With ``t`` :data:`CONFIDENCE_EXPONENT` and ``ceil(ln m)`` from :func:`ceil_ln`, a
    union bound over the ``m`` cells keeps every such cell at or below the floor with probability
    at least ``1 - e^-t``:

    - a Gaussian or discrete Gaussian of variance ``v`` (``scale^2``), sub-Gaussian with that
      variance proxy as in :func:`widening`: ``P(eta > a) <= e^(-a^2 / 2v)``, so the floor is
      ``sqrt(2 v (t + ceil(ln m)))``, its root rounded up to 12 decimal places;
    - a Laplace of scale ``b``: ``P(eta > a) = e^(-a / b) / 2``, so the floor is
      ``b (t + ceil(ln m))``.

    A cell above the floor is one the noise alone reaches with probability at most ``e^-t / m``.
    The floor reads the released numbers only, so using it is post-processing of the release.
    """
    if cells < 1:
        raise ValueError("a noise floor needs at least one cell")
    if scale < 0:
        raise ValueError("a noise floor needs a scale of at least zero")
    exponent = CONFIDENCE_EXPONENT + ceil_ln(cells)
    if mechanism == "laplace":
        return Fraction(scale) * exponent
    return _root_up(2 * variance_of(mechanism, Fraction(scale)) * exponent)
