# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A run's privacy ledger, built from the releases it rests on (ADR 0041 sections 1, 6, 7 and 9).

:mod:`flux_engine.governance.ledger` holds the arithmetic. This module builds its entries and holds
its total to a ceiling:

* **The pinned profile's entry** is built from the profile, never from the loss it states: each
  noisy part becomes the event of its mechanism, its scale and the sensitivity the profile reader
  checked it at (:attr:`flux_stats.noise.Noise.l1`, :attr:`flux_stats.noise.Noise.l2_squared`), in
  dp-accounting's vocabulary, where a Gaussian's noise multiplier is its standard deviation over its
  L2 sensitivity. A value that is not a finite decimal is rounded toward the larger loss: a
  multiplier or a scale down, a sensitivity up. A share the profile states with no mechanism (a
  table's ``cliqueSelection``) enters as the zCDP or approximate-DP event of its measure, checked
  and not recomputed.
* **What an entry covers.** A profile of an earlier format than ``1-6-0`` covers everything only when
  it is graded ``P3``; otherwise it is ``partial`` and leaves out what its grade's reasons name.
* **One ledger per set of records.** The pinned profile's entry, and each generator's account, go
  into one ledger unless both name records and the names differ. A generator that names the pinned
  profile's records and was not charged with the pinned profile's release is refused (``FLX-4006``),
  and so is one charged with a release whose account is partial.
* **The ceiling.** A run that meets a floor of ``P3`` or ``P4`` does so only within the ceiling:
  epsilon at most 10, at delta at most ``min(1/N^2, 1e-6)`` or ``1e-9`` when no release publishes N,
  or the bundle's own ``privacy.maximumLoss``, which may only tighten it (``FLX-3105``). A total
  outside it, or one with a partial entry, is refused by the floor gate (``FLX-4005``).

The pattern of a budget held to a ceiling and refused, not warned, past it is IBM diffprivlib's
``BudgetAccountant`` (MIT); the event vocabulary is Google dp-accounting's (Apache-2.0).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Context, Decimal
from fractions import Fraction
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from flux_engine.core.errors import FluxError, get
from flux_engine.governance import ledger as L
from flux_engine.governance.ledger_errors import FLX_4006

__all__ = [
    "BUILT_IN_EPSILON",
    "Ceiling",
    "GeneratorAccount",
    "ProfileAccount",
    "RunLedger",
    "built_in_ceiling",
    "check_ceiling",
    "generator_account",
    "part_event",
    "profile_account",
    "read_maximum_loss",
    "run_ledgers",
]

#: The built-in ceiling's epsilon (ADR 0041 section 7).
BUILT_IN_EPSILON = Decimal(10)
#: The built-in ceiling's delta when a release publishes N is at most this, and at most ``1/N^2``.
_BUILT_IN_DELTA = Decimal("1e-6")
#: The built-in ceiling's delta when no release publishes N.
_UNKNOWN_N_DELTA = Decimal("1e-9")

#: Digits an event's number is rounded to. Each rounding goes toward the larger loss.
_DIGITS = 30
_DOWN = Context(prec=_DIGITS, rounding=ROUND_FLOOR)
_UP = Context(prec=_DIGITS + 10, rounding=ROUND_CEILING)
_SHOWN = Decimal("0.000001")


def _down(value: Fraction) -> Decimal:
    """*value* as a decimal at most *value*, exact when it terminates within the digits kept."""
    return _DOWN.divide(Decimal(value.numerator), Decimal(value.denominator))


def _sqrt_up(value: Fraction) -> Decimal:
    """A decimal at least ``sqrt(value)``, exact when the root is a terminating decimal."""
    root = _UP.sqrt(_UP.divide(Decimal(value.numerator), Decimal(value.denominator)))
    exact = Fraction(root)
    return root if exact * exact >= value else _UP.next_plus(root)


def _sensitivity(value: Optional[Fraction], name: str, where: str) -> Fraction:
    if not isinstance(value, Fraction) or value <= 0:
        raise FluxError(
            FLX_4006,
            f"{where} carries no {name} sensitivity, so its loss cannot be recomputed",
        )
    return value


def part_event(noise: Any, where: str = "a noisy part") -> L.Event:
    """The event of one noisy part of a profile: its mechanism, scale and sensitivity.

    A Gaussian is ``GaussianDpEvent(scale / sqrt(l2^2))``, a discrete Gaussian
    ``DiscreteGaussianDpEvent(scale, sqrt(l2^2))`` and a Laplace ``LaplaceDpEvent(scale / l1)``. A
    multiplier or scale that is not a terminating decimal is rounded down and a sensitivity up, so the
    event's loss is never below the part's. A part with no sensitivity is refused (``FLX-4006``).
    """
    scale = Fraction(noise.scale)
    if noise.mechanism == "laplace":
        l1 = _sensitivity(noise.l1, "L1", where)
        return L.LaplaceDpEvent(_down(scale / l1))
    l2_squared = _sensitivity(noise.l2_squared, "L2", where)
    root = _sqrt_up(l2_squared)
    if noise.mechanism == "gaussian":
        return L.GaussianDpEvent(_DOWN.divide(_down(scale), root))
    if noise.mechanism == "discreteGaussian":
        return L.DiscreteGaussianDpEvent(_down(scale), _DOWN.plus(root))
    raise FluxError(FLX_4006, f"{where} names a mechanism the ledger does not know")


def _share_event(share: Any, measure: str) -> L.Event:
    """A share stated with no mechanism, in its measure: checked against the total, not recomputed."""
    loss = share.loss
    if measure == "zeroConcentratedDP" and loss.rho is not None:
        return L.ZCDpEvent(_UP_TO_DIGITS(loss.rho))
    if loss.epsilon is not None and loss.delta is not None:
        return L.EpsilonDeltaDpEvent(_UP_TO_DIGITS(loss.epsilon), _UP_TO_DIGITS(loss.delta))
    raise FluxError(FLX_4006, "a share of the profile's budget states no loss the ledger reads")


def _UP_TO_DIGITS(value: Fraction) -> Decimal:  # noqa: N802 - a rounding, named like its pair
    return Context(prec=_DIGITS, rounding=ROUND_CEILING).divide(
        Decimal(value.numerator), Decimal(value.denominator)
    )


@dataclass(frozen=True)
class ProfileAccount:
    """The pinned profile's entry in the ledger, and the records it names (``None``: none named)."""

    entry: L.Entry
    records: Optional[str] = None
    #: Where each share of the budget that names no mechanism sits (a ``cliqueSelection``): its
    #: loss is entered as stated, checked against the profile's total and not recomputed.
    shares: Tuple[str, ...] = ()


@dataclass(frozen=True)
class GeneratorAccount:
    """A generator's account (ADR 0032) as a ledger entry.

    ``records`` is the records it names, ``None`` when it names none (it is then composed with the
    pinned profile). ``charged`` is the release digests of the owner's ledger it was charged to.
    """

    entry: L.Entry
    records: Optional[str] = None
    charged: Tuple[str, ...] = ()


@dataclass(frozen=True)
class RunLedger:
    """One ledger of a run: the records it belongs to (``None``: unnamed) and its total."""

    records: Optional[str]
    total: L.Total
    #: Releases a generator's account was charged with that no entry of the run carries.
    listed: Tuple[str, ...] = ()
    #: Parts of the pinned profile entered as stated, checked and not recomputed (no mechanism).
    checked: Tuple[str, ...] = ()


def _unit_of(accounting: Any) -> L.Unit:
    relationships = tuple(
        sorted(f"{item.parent_table}/{item.child_table}" for item in accounting.follows)
    )
    return L.Unit(accounting.unit, relationships)


def profile_account(document: Mapping[str, Any], *, release: str) -> Optional[ProfileAccount]:
    """The entry of the profile *document*, pinned as *release*, or ``None`` when it states no account.

    A profile its reader refuses has no parts to enter and is refused (``FLX-4006``): its grade is
    ``P1`` already, so this is reached only by a caller that needs the entry.
    """
    from flux_engine.evidence.grades import grade_profile
    from flux_stats.errors import FluxError as StatsError
    from flux_stats.noise import Noise
    from flux_stats.profile import parse_profile

    block = document.get("privacy") if isinstance(document, Mapping) else None
    if not isinstance(block, Mapping):
        return None
    try:
        read = parse_profile(document, allow_emptied_entries=True)
    except StatsError:
        raise FluxError(
            FLX_4006, "the pinned profile's reader refuses it, so its account cannot be entered"
        ) from None
    accounting = read.accounting
    if accounting is None:  # pragma: no cover - the reader reads a privacy block into an account
        return None
    leaves: List[L.Event] = []
    shares: List[str] = []
    for where, part in read.parts:
        if isinstance(part, Noise):
            leaves.append(part_event(part, where))
        else:
            leaves.append(_share_event(part, accounting.measure))
            shares.append(where)
    event: L.Event = L.ComposedDpEvent(tuple(leaves)) if leaves else L.ZCDpEvent(Decimal(0))
    grade = grade_profile(document, pinned=True)
    # A 1-6-0 profile states its cover; an earlier one is full only when graded P3 (ADR 0041
    # section 6). A stated full cover that the grade contradicts is read as partial: the weaker claim.
    covers, leaves_out = ("full", ()) if not grade.reasons else ("partial", grade.reasons)
    if accounting.covers == "partial":
        covers, leaves_out = "partial", accounting.leaves_out
    stated: Optional[L.Stated] = None
    total = accounting.total
    if accounting.measure != "zeroConcentratedDP" and total.epsilon is not None:
        if total.delta is not None and 0 < total.delta < 1:
            stated = L.Stated(_UP_TO_DIGITS(total.epsilon), _DOWN.plus(_down(total.delta)))
    entry = L.Entry(
        release,
        event,
        covers,
        _unit_of(accounting),
        leaves_out=tuple(sorted(set(leaves_out))),
        stated=stated,
    )
    return ProfileAccount(entry, accounting.records, tuple(shares))


def generator_account(declared: Any) -> Optional[GeneratorAccount]:
    """The ledger entry of a ``P4`` generator a bundle declares, or ``None`` when it has none.

    The entry's release is the model's digest, which the account binds (``model.digest``); its event
    is the account's ``event``, recomputed like any other; its stated loss, when stated as epsilon
    and delta, is checked against the event. A ``P5`` plugin, and a ``P4`` whose account states no
    event, have no entry: the latter enters no total, so its run meets no floor of ``P3`` or ``P4``.
    """
    privacy = getattr(declared, "privacy", None)
    if privacy is None or privacy.event is None or declared.model_digest is None:
        return None
    stated: Optional[L.Stated] = None
    if privacy.epsilon is not None and privacy.delta is not None and Decimal(privacy.delta) > 0:
        stated = L.Stated(Decimal(privacy.epsilon), Decimal(privacy.delta))
    entry = L.Entry(
        declared.model_digest,
        L.parse_event(privacy.event),
        "full",
        L.Unit(privacy.unit_expose, privacy.unit_follows),
        group_size=privacy.group_size,
        stated=stated,
    )
    return GeneratorAccount(entry, privacy.records, privacy.ledger)


def _seed_errors(profile: ProfileAccount, account: GeneratorAccount) -> Optional[str]:
    pinned = profile.entry.release
    if pinned in account.charged and profile.entry.covers == "partial":
        return (
            f"the generator {account.entry.release[:24]}... is charged with the pinned profile, "
            "whose account is partial, so it cannot seed a generator's ledger"
        )
    if (
        account.records is not None
        and account.records == profile.records
        and pinned not in account.charged
    ):
        return (
            f"the generator {account.entry.release[:24]}... names the pinned profile's records and "
            "was not charged with the pinned profile's release: two ledgers of one set of records "
            "that disagree"
        )
    return None


def run_ledgers(
    profile: Optional[ProfileAccount],
    generators: Sequence[GeneratorAccount],
    *,
    delta: Union[Decimal, str],
) -> Tuple[RunLedger, ...]:
    """The ledgers of a run: one per set of records, in the order of their names (unnamed first)."""
    pinned_key = profile.records if profile is not None else None
    groups: Dict[Optional[str], List[L.Entry]] = {}
    units: Dict[Optional[str], L.Unit] = {}
    charged: Dict[Optional[str], set] = {}
    if profile is not None:
        groups[pinned_key] = [profile.entry]
        units[pinned_key] = profile.entry.unit
    for account in generators:
        if profile is not None:
            problem = _seed_errors(profile, account)
            if problem is not None:
                raise FluxError(FLX_4006, problem)
        key = account.records if account.records is not None else pinned_key
        groups.setdefault(key, []).append(account.entry)
        units.setdefault(key, account.entry.unit)
        charged.setdefault(key, set()).update(account.charged)
    ledgers: List[RunLedger] = []
    for key in sorted(groups, key=lambda name: (name is not None, name or "")):
        entries = groups[key]
        held = {item.release for item in entries}
        listed = tuple(sorted(charged.get(key, set()) - held))
        checked = profile.shares if profile is not None and key == pinned_key else ()
        ledgers.append(RunLedger(key, L.compose(entries, delta, units[key]), listed, checked))
    return tuple(ledgers)


@dataclass(frozen=True)
class Ceiling:
    """The most a run's ledger may total and still meet a floor of ``P3`` or ``P4``."""

    epsilon: Decimal
    delta: Decimal
    source: str


def built_in_ceiling(units: Optional[int]) -> Ceiling:
    """Epsilon 10 at delta ``min(1/N^2, 1e-6)``, or at ``1e-9`` when *units* (N) is unknown."""
    if units is None:
        return Ceiling(BUILT_IN_EPSILON, _UNKNOWN_N_DELTA, "the built-in ceiling")
    if isinstance(units, bool) or not isinstance(units, int) or units < 1:
        raise ValueError("the number of units is a whole number of at least 1")
    inverse = _DOWN.divide(Decimal(1), Decimal(units) * Decimal(units))
    return Ceiling(BUILT_IN_EPSILON, min(inverse, _BUILT_IN_DELTA), "the built-in ceiling")


def _decimal(value: Any, where: str) -> Decimal:
    try:
        return L._number(value, where)  # the ledger's own reader of a decimal string
    except FluxError as error:
        raise FluxError(get("FLX-3105"), error.detail) from None


def read_maximum_loss(block: Any, *, units: Optional[int], where: str) -> Ceiling:
    """The ceiling a bundle declares under ``privacy.maximumLoss``, or the built-in one.

    The block is ``{epsilon, delta}``, each a decimal string, and nothing else. It may only tighten
    the built-in ceiling: an epsilon above 10, a delta above the built-in delta, a delta of zero or
    a malformed block is refused (``FLX-3105``). The ledger converts at the smaller delta, so a
    bundle cannot buy a smaller epsilon with a larger delta.
    """
    built_in = built_in_ceiling(units)
    if block is None:
        return built_in
    code = get("FLX-3105")
    if not isinstance(block, Mapping) or sorted(str(key) for key in block) != ["delta", "epsilon"]:
        raise FluxError(code, f"{where} is a mapping holding exactly epsilon and delta")
    epsilon = _decimal(block["epsilon"], f"{where}.epsilon")
    delta = _decimal(block["delta"], f"{where}.delta")
    if epsilon > built_in.epsilon:
        raise FluxError(
            code,
            f"{where}.epsilon is above {_shown(built_in.epsilon)}, the built-in ceiling: a "
            "Simulation may tighten the ceiling and never loosen it",
        )
    if delta.is_zero() or delta > built_in.delta:
        raise FluxError(
            code,
            f"{where}.delta is zero or above {_shown_delta(built_in.delta)}, the built-in "
            "ceiling's delta: a Simulation may tighten the ceiling and never loosen it",
        )
    return Ceiling(epsilon, delta, "the bundle's maximumLoss")


def _shown(value: Decimal) -> str:
    text = format(value.quantize(_SHOWN, rounding=ROUND_CEILING), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _shown_delta(value: Decimal) -> str:
    return format(value, ".6g")


def check_ceiling(total: L.Total, ceiling: Ceiling, *, column: str, floor: str) -> None:
    """Refuse (``FLX-4005``) a run whose ledger does not meet *floor* within *ceiling*.

    A total with a partial entry bounds no release completely, so it never meets the ceiling. A
    total converted at a delta above the ceiling's is refused too: compare at the ceiling's delta.
    """
    from flux_engine.governance.privacy import FLX_4005

    stated = (
        f"{column} needs {floor} or stronger, which a run meets only when its ledger's total is "
        f"within the ceiling, epsilon {_shown(ceiling.epsilon)} at delta "
        f"{_shown_delta(ceiling.delta)} ({ceiling.source})"
    )
    if not total.complete:
        raise FluxError(
            FLX_4005,
            f"{stated}, and the ledger holds a partial account, so no total bounds every release "
            "of these records",
        )
    if total.delta > ceiling.delta:
        raise FluxError(
            FLX_4005,
            f"{stated}, and the ledger's total is converted at delta "
            f"{_shown_delta(total.delta)}, above the ceiling's",
        )
    if total.epsilon > ceiling.epsilon:
        raise FluxError(
            FLX_4005,
            f"{stated}, and the ledger's total is epsilon {_shown(total.epsilon)} at delta "
            f"{_shown_delta(total.delta)}",
        )
