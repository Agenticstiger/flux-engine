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
  table's ``cliqueSelection``) enters as the zCDP event of its rho, checked and not recomputed; under
  approximate DP such a share could only be an entry of its own, so that profile is refused.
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

from flux_engine.core.errors import FluxError
from flux_engine.governance import ledger as L
from flux_engine.governance.ledger_ceiling import (
    BUILT_IN_EPSILON,
    Ceiling,
    built_in_ceiling,
    read_maximum_loss,
    shown,
    shown_delta,
)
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
    "stated_event",
]

#: Digits an event's number is rounded to. Each rounding goes toward the larger loss.
_DIGITS = 30
_DOWN = Context(prec=_DIGITS, rounding=ROUND_FLOOR)
_UP = Context(prec=_DIGITS + 10, rounding=ROUND_CEILING)
_CEILING = Context(prec=_DIGITS, rounding=ROUND_CEILING)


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
        return L.DiscreteGaussianDpEvent(_down(scale), _CEILING.plus(root))
    raise FluxError(FLX_4006, f"{where} names a mechanism the ledger does not know")


def _share_event(share: Any) -> L.Event:
    """A zCDP share stated with no mechanism: checked against the total, not recomputed."""
    loss = share.loss
    if loss.rho is not None:
        return L.ZCDpEvent(_UP_TO_DIGITS(loss.rho))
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
    #: The entries the total was composed from, in the order they were entered, for the receipt.
    entries: Tuple[L.Entry, ...] = ()
    #: The ledger's unit of privacy, the one the total was composed at.
    unit: Optional[L.Unit] = None


def _unit_of(accounting: Any) -> L.Unit:
    """The profile's unit: its expose, and the child table of each relationship it follows.

    In the order ``follows`` lists them and never sorted, so a finer unit is a prefix of the chain
    (:meth:`ledger.Unit.finer_than`), as a privacy statement names it (PRIVACY-STATEMENT-SPEC.md
    section 3.4).
    """
    return L.Unit(accounting.unit, tuple(item.child_table for item in accounting.follows))


def _child_tables(follows: Sequence[str]) -> Tuple[str, ...]:
    """The child table of each ``<parent table>/<child table>`` name, in the order given."""
    return tuple(name.split("/", 1)[1] for name in follows)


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
        elif accounting.measure != "zeroConcentratedDP":
            # An approximate-DP share composes only as an entry of its own (ADR 0041 section 4),
            # and one release is one entry, so the ledger cannot enter this profile.
            raise FluxError(
                FLX_4006,
                f"the pinned profile states its budget under approximate differential privacy, "
                f"and {where} is a share of it that names no mechanism: the ledger adds such a "
                "share only as an entry of its own, which a profile's one release cannot be; "
                "state the profile under zero-concentrated differential privacy",
            )
        else:
            leaves.append(_share_event(part))
            shares.append(where)
    event: L.Event = L.ComposedDpEvent(tuple(leaves)) if leaves else L.ZCDpEvent(Decimal(0))
    grade = grade_profile(document, pinned=True)
    # A 1-6-0 profile states its cover; an earlier one is full only when graded P3 (ADR 0041
    # section 6). A stated full cover that the grade contradicts is read as partial: the weaker claim.
    covers, leaves_out = ("full", ()) if not grade.reasons else ("partial", grade.reasons)
    if accounting.covers == "partial":
        covers, leaves_out = "partial", accounting.leaves_out
    # No stated loss: the ledger holds the engine's own figure, and the reader has already checked
    # each part's stated loss against its scale and the parts against the total. A stated total
    # the ledger could bound only for one kind of mechanism would refuse a valid mixed release.
    entry = L.Entry(
        release,
        event,
        covers,
        _unit_of(accounting),
        leaves_out=tuple(sorted(set(leaves_out))),
    )
    return ProfileAccount(entry, accounting.records, tuple(shares))


def stated_event(profile: Any) -> Optional[L.Event]:
    """The event a profile's stated loss defines, as a privacy statement writes the release's entry.

    ``ZCDpEvent`` with the stated rho under zero-concentrated DP, ``EpsilonDeltaDpEvent`` with the
    stated epsilon and delta under approximate DP (PRIVACY-STATEMENT-SPEC.md section 3.4), or
    ``None`` when the profile states neither. The profile's reader has checked that its parts add
    up to no more than this, so it bounds the event the engine builds from the parts.
    """
    privacy = profile.get("privacy") if isinstance(profile, Mapping) else None
    loss = privacy.get("privacyLoss") if isinstance(privacy, Mapping) else None
    if not isinstance(privacy, Mapping) or not isinstance(loss, Mapping):
        return None
    measure = privacy.get("measure")
    if measure == "zeroConcentratedDP" and sorted(loss) == ["rho"]:
        return L.ZCDpEvent(L._number(loss["rho"], "privacyLoss.rho"))
    if measure == "approximateDP" and sorted(loss) == ["delta", "epsilon"]:
        return L.EpsilonDeltaDpEvent(
            L._number(loss["epsilon"], "privacyLoss.epsilon"),
            L._number(loss["delta"], "privacyLoss.delta"),
        )
    return None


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
        L.Unit(privacy.unit_expose, _child_tables(privacy.unit_follows)),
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
        pinned in account.charged
        and account.records is not None
        and profile.records is not None
        and account.records != profile.records
    ):
        return (
            f"the generator {account.entry.release[:24]}... was charged with the pinned profile's "
            "release and names other records: one set of records under two names, whose ledgers "
            "the run would keep apart"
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
        # Kept apart only when both name records and the names differ (ADR 0041 section 9): a
        # pinned profile that names none takes every generator into its own ledger.
        apart = account.records is not None and (profile is None or pinned_key is not None)
        key = account.records if apart else pinned_key
        groups.setdefault(key, []).append(account.entry)
        units.setdefault(key, account.entry.unit)
        charged.setdefault(key, set()).update(account.charged)
    ledgers: List[RunLedger] = []
    for key in sorted(groups, key=lambda name: (name is not None, name or "")):
        entries = groups[key]
        held = {item.release for item in entries}
        listed = tuple(sorted(charged.get(key, set()) - held))
        checked = profile.shares if profile is not None and key == pinned_key else ()
        total = L.compose(entries, delta, units[key])
        ledgers.append(RunLedger(key, total, listed, checked, tuple(entries), units[key]))
    return tuple(ledgers)


def check_ceiling(total: L.Total, ceiling: Ceiling, *, column: str, floor: str) -> None:
    """Refuse (``FLX-4005``) a run whose ledger does not meet *floor* within *ceiling*.

    A total with a partial entry bounds no release completely, so it never meets the ceiling. A
    total converted at a delta above the ceiling's is refused too: compare at the ceiling's delta.
    """
    from flux_engine.governance.privacy import FLX_4005

    stated = (
        f"{column} needs {floor} or stronger, which a run meets only when its ledger's total is "
        f"within the ceiling, epsilon {shown(ceiling.epsilon)} at delta "
        f"{shown_delta(ceiling.delta)} ({ceiling.source})"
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
            f"{shown_delta(total.delta)}, above the ceiling's",
        )
    if total.epsilon > ceiling.epsilon:
        raise FluxError(
            FLX_4005,
            f"{stated}, and the ledger's total is epsilon {shown(total.epsilon)} at delta "
            f"{shown_delta(total.delta)}",
        )
