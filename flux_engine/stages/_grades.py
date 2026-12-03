# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The privacy grade of a run, and the minimum its columns set, from what a stage holds (ADR 0020).

:mod:`flux_engine.evidence.grades` grades a run from the document of the profile it pins, and
:mod:`flux_engine.governance.privacy` turns a column's sensitivity into a floor. This module joins
them for the stages: ``plan`` has the profile and records the grade in the plan, ``apply`` reads the
recorded grade (it is handed no profile for ``--run-id``), and ``ship`` is handed the profile and
grades it again. A plan that pins a profile and records no grade was made by an engine that did not
grade, and is read as ``P1``: nothing shows it to be better.

A run's grade is the weakest of its profile's and the grade each generator plugin the bundle
declares states (ADR 0032). The declaration is in the bundle, which ``inputDigest`` covers, so every
stage reads the plugins' grades from the bundle and never from a plan.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from flux_engine.core.errors import FluxError
from flux_engine.core.grades import Pattern, weakest
from flux_engine.evidence.grades import (
    Accounting,
    ColumnFloor,
    GeneratorGrade,
    ProfileGrade,
    RunGrade,
    grade_profile,
)
from flux_engine.governance.privacy import (
    FLX_4005,
    effective_floors,
    enforce_minimum_grades,
    sensitivities_of,
)
from flux_engine.seam.resolve import (
    ResolvedEmit,
    declared_generators,
    privacy_floors,
    privacy_maximum_loss,
    profile_reference,
    resolve_all_emits,
)

__all__ = [
    "GRADE_KEY",
    "column_floors",
    "generator_grades",
    "privacy_receipt",
    "recorded_grade",
    "require_declared_grade",
    "require_minimum_grade",
    "require_recorded_minimum",
    "require_within_ceiling",
    "run_grade",
    "with_generators",
]

#: ``plan.json``'s key for the grade of the run. Written only when the plan pins a profile or the
#: bundle declares a generator plugin, so a bundle that does neither plans exactly as before.
GRADE_KEY = "privacyGrade"


#: What a plan of a pinned run can record: ``grade_profile`` returns ``P1`` or ``P3``, and
#: :func:`with_generators` only takes the weaker of that and a plugin's grade.
_PINNED_GRADES = frozenset({Pattern.P1, Pattern.P3, Pattern.P5})


def generator_grades(simulation: Mapping[str, Any], *, where: str) -> Tuple[Pattern, ...]:
    """The grade each generator plugin *simulation* declares states, in ``exposeId`` order."""
    return tuple(item.grade for item in declared_generators(simulation, where=where))


def with_generators(grade: Pattern, simulation: Mapping[str, Any], *, where: str) -> Pattern:
    """*grade*, or the weaker grade of a generator plugin the bundle declares (ADR 0032).

    The plugins are read from the bundle, which ``inputDigest`` covers, and never from a plan.
    """
    return weakest([grade, *generator_grades(simulation, where=where)])


def recorded_grade(plan_document: Mapping[str, Any], *, pinned: bool) -> Pattern:
    """The grade a recorded plan names: ``P0`` when the Simulation pins no profile, ``P1`` when it
    pins one and the plan names no grade (a plan from an engine that did not grade).

    A pinned run records only ``P1`` or ``P3`` (what the profile grades) or ``P5`` (what a generator
    plugin can weaken that to). A plan that records any other grade for one, ``P0`` or ``P4``, was
    edited by hand and is read as ``P1``, so it cannot raise the grade of a run that pins a profile.

    ``pinned`` is read from the Simulation (``profile_reference``), never from the plan's own
    ``profileDigest``, which a plan written by hand could leave out. The plugins a bundle declares
    are not read here: :func:`with_generators` takes the weaker of this and theirs.
    """
    if not pinned:
        return Pattern.P0
    recorded = plan_document.get(GRADE_KEY)
    try:
        grade = Pattern(recorded)
    except ValueError:
        return Pattern.P1
    return grade if grade in _PINNED_GRADES else Pattern.P1


def require_recorded_minimum(
    loaded: Any, plan_document: Mapping[str, Any], *, simulation_id: Optional[str]
) -> None:
    """Refuse (``FLX-4005``) a recorded plan whose grade does not meet the minimum its bundle sets.

    For a stage that commits a run without generating one (``apply --run-id`` of a staged plan): it
    reads the grade the plan records, and whether the Simulation pins a profile, from the bundle.
    """
    from flux_engine.runtime import resolve_cast

    cast = resolve_cast(loaded.flux_documents, simulation_id=simulation_id)
    emits = resolve_all_emits(loaded, simulation_id=cast.simulation_id)
    pinned = profile_reference(cast.simulation, where=cast.simulation_id) is not None
    require_minimum_grade(
        with_generators(
            recorded_grade(plan_document, pinned=pinned),
            cast.simulation,
            where=cast.simulation_id,
        ),
        emits,
        cast.simulation,
        where=cast.simulation_id,
    )


def _labels(
    emits: Sequence[ResolvedEmit],
) -> Tuple[Mapping[Tuple[str, str], str], List[Tuple[str, str]]]:
    columns = [
        (resolved.expose_id, name) for resolved in emits for name in resolved.compile().column_names
    ]
    labels = sensitivities_of([(resolved.expose_id, resolved.expose) for resolved in emits])
    return labels, columns


def require_minimum_grade(
    grade: Pattern,
    emits: Sequence[ResolvedEmit],
    simulation: Mapping[str, Any],
    *,
    where: str,
    grade_of: str = "the run's grade",
    accounting: Optional[Accounting] = None,
) -> None:
    """Refuse (``FLX-4005``) a run of *grade* with a labelled column whose floor it does not meet.

    *grade_of* names the profile whose grade this is, when it is not the pinned one. *accounting* is
    the account of the pinned profile: a labelled column of an expose its unit of privacy does not
    reach counts as ``P1`` (:meth:`flux_engine.evidence.grades.Accounting.unreached`).

    A bundle that labels no column with a sensitivity that has a floor is not checked at all.
    """
    floors = effective_floors(privacy_floors(simulation, where=where))
    labels, columns = _labels(emits)
    labels = {key: label for key, label in labels.items() if label in floors}
    _refuse_labelled_reference_columns(emits, labels)
    if labels:
        fixed = accounting.unreached({name for name, _ in columns}) if accounting else frozenset()
        enforce_minimum_grades(grade, labels, floors, columns, grade_of=grade_of, fixed=fixed)


def _refuse_labelled_reference_columns(
    emits: Sequence[ResolvedEmit], labels: Mapping[Tuple[str, str], str]
) -> None:
    """Refuse (``FLX-4005``) a reference expose with a column whose sensitivity sets a minimum grade.

    A reference expose is released whole (ADR 0023 section 2): its rows are the profile's
    published rows, with no noise on them, so no grade covers a column a sensitivity floor
    applies to. The refusal does not depend on the run's grade.
    """
    reference = {resolved.expose_id for resolved in emits if resolved.is_reference}
    held = sorted(
        (expose_id, name, label)
        for (expose_id, name), label in labels.items()
        if expose_id in reference
    )
    if held:
        shown = "; ".join(
            f"{expose_id}.{name} is labelled {label}" for expose_id, name, label in held[:10]
        )
        raise FluxError(
            FLX_4005,
            f"{shown}; the expose is a reference expose, which is released whole with the rows "
            "its profile publishes and no noise, so no grade covers a column with a minimum; "
            "drop the label if the column holds no personal data, or generate the expose from "
            "statistics with a fidelity block instead",
        )


def require_declared_grade(
    emits: Sequence[ResolvedEmit], simulation: Mapping[str, Any], *, where: str
) -> None:
    """Refuse (``FLX-4005``) a run whose declared plugins alone put it below a labelled column's floor.

    The run's grade is at most the weakest grade a plugin states, whatever its profile is, so a
    refusal from the plugins' grades alone is a refusal the full grade would make. It reads the
    bundle only, so a command that goes on to run a plugin refuses first, before any plugin code
    is found or imported. A bundle that declares no plugin is not checked here.
    """
    declared = generator_grades(simulation, where=where)
    if declared:
        require_minimum_grade(weakest(declared), emits, simulation, where=where)


def _units_published(
    profile: Optional[Mapping[str, Any]], accounting: Optional[Accounting]
) -> Optional[int]:
    """N, the number of units in the records, when the pinned profile publishes it: the exact row
    count of the unit's own table. A noisy count is not N, and a profile without one publishes none.
    """
    if profile is None or accounting is None:
        return None
    tables = profile.get("tables")
    table = tables.get(accounting.unit) if isinstance(tables, Mapping) else None
    count = table.get("rowCount") if isinstance(table, Mapping) else None
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        return None
    return count


def _ceiling(
    simulation: Mapping[str, Any],
    profile: Optional[Mapping[str, Any]],
    accounting: Optional[Accounting],
    *,
    where: str,
) -> Any:
    """The ceiling of the run's ledger: the bundle's ``privacy.maximumLoss`` or the built-in one."""
    from flux_engine.governance.ledger_wiring import read_maximum_loss

    return read_maximum_loss(
        privacy_maximum_loss(simulation, where=where),
        units=_units_published(profile, accounting),
        where=f"{where}: privacy.maximumLoss",
    )


def _evidence_ledgers(
    simulation: Mapping[str, Any],
    profile: Optional[Mapping[str, Any]],
    release: Optional[str],
    accounting: Optional[Accounting],
    *,
    where: str,
) -> Tuple[Tuple[Any, ...], Optional[str]]:
    """The run's ledgers for its evidence, at the ceiling's delta, and why not when they cannot be.

    Nothing is refused here: the gates refuse before a run is written, and the evidence states
    what it can. A run that rests on no release with an account has no ledger.
    """
    has_account = isinstance(profile, Mapping) and isinstance(profile.get("privacy"), Mapping)
    declared = [
        item for item in declared_generators(simulation, where=where) if item.grade is Pattern.P4
    ]
    if not has_account and not declared:
        return (), None
    from flux_engine.governance.ledger_wiring import (
        generator_account,
        profile_account,
        run_ledgers,
    )

    try:
        pinned = (
            profile_account(profile, release=release)
            if profile is not None and release is not None
            else None
        )
        generators = [account for account in map(generator_account, declared) if account]
        if pinned is None and not generators:
            return (), None
        ceiling = _ceiling(simulation, profile, accounting, where=where)
        return run_ledgers(pinned, generators, delta=ceiling.delta), None
    except FluxError as error:
        return (), f"the engine refused it ({error.code.code})"


def _stated(profile: Optional[Mapping[str, Any]], release: Optional[str]) -> Dict[str, Any]:
    """The pinned release's stated-loss event by its digest, or nothing (spec section 3.4)."""
    from flux_engine.governance.ledger_wiring import stated_event

    if release is None:
        return {}
    event = stated_event(profile)
    return {} if event is None else {release: event}


def _unit_of_ledger(ledger: Any) -> Any:
    """The unit a ledger was composed at; :func:`run_ledgers` always names it."""
    assert ledger.unit is not None
    return ledger.unit


def _budget_ledgers(
    simulation: Mapping[str, Any],
    profile: Optional[Mapping[str, Any]],
    release: Optional[str],
    ceiling: Any,
    *,
    where: str,
) -> Tuple[Any, ...]:
    """Every set of records the run rests on, composed for the budget; the ledger's refusals stand."""
    from flux_engine.governance.ledger_wiring import (
        generator_account,
        profile_account,
        run_ledgers,
    )

    declared = [
        item for item in declared_generators(simulation, where=where) if item.grade is Pattern.P4
    ]
    pinned = (
        profile_account(profile, release=release)
        if isinstance(profile, Mapping)
        and isinstance(profile.get("privacy"), Mapping)
        and release is not None
        else None
    )
    generators = [
        generator_account(item) or _stated_account(item, pinned)
        for item in declared
        if generator_account(item) is not None or _stated_account(item, pinned) is not None
    ]
    for account in generators:
        if release is not None and account.entry.release == release:
            from flux_engine.governance.ledger_errors import FLX_4006

            raise FluxError(
                FLX_4006,
                f"a generator's model digest {release[:24]}... is the pinned profile's: a release is "
                "entered once, under its own account",
            )
    if pinned is None and not generators:
        return ()
    return run_ledgers(pinned, generators, delta=ceiling.delta)


def _stated_account(item: Any, pinned: Any) -> Any:
    """A ``P4`` account that states its loss and no event, entered by its stated loss for the budget.

    With no event it enters no total a floor reads (ADR 0041 section 9), yet what it states is spent
    from the records: a rho as ``ZCDpEvent``, an epsilon and delta as ``EpsilonDeltaDpEvent``, at the
    pinned profile's unit (or its own expose's). An epsilon at a delta above 0 has no rho bound, so
    the budget refuses it. ``None`` when it states no loss or names no model digest.
    """
    from flux_engine.governance import ledger as L
    from flux_engine.governance.ledger_wiring import GeneratorAccount

    privacy = getattr(item, "privacy", None)
    digest = getattr(item, "model_digest", None)
    if privacy is None or digest is None or privacy.event is not None:
        return None
    if privacy.rho is not None:
        event: Any = L.ZCDpEvent(L._number(str(privacy.rho), "privacy.rho"))
    elif privacy.epsilon is not None:
        delta = L._number(str(privacy.delta or "0"), "privacy.delta")
        event = L.EpsilonDeltaDpEvent(L._number(str(privacy.epsilon), "privacy.epsilon"), delta)
    else:
        return None
    unit = pinned.entry.unit if pinned is not None else L.Unit(item.expose_id)
    return GeneratorAccount(
        L.Entry(digest, event, "full", unit), getattr(privacy, "records", None), ()
    )


def privacy_receipt(
    simulation: Mapping[str, Any],
    profile: Optional[Mapping[str, Any]],
    release: Optional[str],
    accounting: Optional[Accounting],
    *,
    where: str,
) -> Optional[Dict[str, Any]]:
    """The run's privacy receipt (:mod:`flux_engine.governance.ledger_receipt`), or ``None``.

    ``None`` when the run rests on no release with an account. Read after
    :func:`require_within_ceiling`, which refuses a ledger that cannot be composed, so every set of
    records the run rests on is written.
    """
    if not _has_account(simulation, profile, where=where):
        return None
    ceiling = _ceiling(simulation, profile, accounting, where=where)
    ledgers = _budget_ledgers(simulation, profile, release, ceiling, where=where)
    if not ledgers:
        return None
    from flux_engine.governance.ledger_receipt import receipt_document

    return receipt_document(ledgers, ceiling, _stated(profile, release))


def _has_account(
    simulation: Mapping[str, Any], profile: Optional[Mapping[str, Any]], *, where: str
) -> bool:
    """Whether the run rests on a release with an account: a pinned profile with a ``privacy``
    block, or a ``P4`` generator. A run that rests on none loads no ledger module."""
    if isinstance(profile, Mapping) and isinstance(profile.get("privacy"), Mapping):
        return True
    return any(item.grade is Pattern.P4 for item in declared_generators(simulation, where=where))


def _check_generator_stated_losses(simulation: Mapping[str, Any], *, where: str) -> None:
    """Hold each ``P4`` generator's stated loss alone to the lifetime budget (``FLX-4010``)."""
    from flux_engine.governance.ledger_ceiling import check_stated_loss

    for item in declared_generators(simulation, where=where):
        stated = getattr(item, "privacy", None)
        if item.grade is not Pattern.P4 or stated is None:
            continue
        where_of = f"the generator of {item.expose_id}"
        if stated.rho is not None:
            check_stated_loss({"rho": str(stated.rho)}, where=where_of)
        if stated.epsilon is not None:
            check_stated_loss(
                {"epsilon": str(stated.epsilon), "delta": str(stated.delta)}, where=where_of
            )


def require_within_ceiling(
    emits: Sequence[ResolvedEmit],
    simulation: Mapping[str, Any],
    profile: Optional[Mapping[str, Any]],
    release: Optional[str],
    *,
    where: str,
    accounting: Optional[Accounting] = None,
) -> Tuple[Any, ...]:
    """Refuse a run past its records' budget (``FLX-4010``), or one that meets a floor of ``P3`` or
    ``P4`` outside its ledger's ceiling (``FLX-4005``).

    Read after :func:`require_minimum_grade` has passed (ADR 0041 section 7). The pinned profile's
    stated loss, and every ledger the run's releases compose, are held to the budget whatever floor
    the run must meet. A run whose labelled columns set no floor of ``P3`` or stronger is not checked
    further, and states what its ledger could not compose. Otherwise the ledger of every set of records the run rests on (the pinned
    profile, *release*, and each ``P4`` generator's account) must be within the ceiling: the
    bundle's ``privacy.maximumLoss`` or the built-in one. A ``P4`` generator whose account states no
    event enters no total, so the run meets no such floor. Returns the ledgers, empty when there is
    nothing to check.
    """
    from flux_engine.core.grades import at_least

    floors = effective_floors(privacy_floors(simulation, where=where))
    labels, columns = _labels(emits)
    fixed = accounting.unreached({name for name, _ in columns}) if accounting else frozenset()
    emitted = set(columns)
    strict = sorted(
        (expose_id, name, label)
        for (expose_id, name), label in labels.items()
        if label in floors
        and at_least(floors[label], Pattern.P3)
        and expose_id not in fixed
        and (expose_id, name) in emitted
    )
    privacy = profile.get("privacy") if isinstance(profile, Mapping) else None
    if not strict and not _has_account(simulation, profile, where=where):
        return ()  # a run that rests on no release with an account spends nothing
    from flux_engine.governance.ledger_ceiling import check_budget, check_stated_loss

    if isinstance(privacy, Mapping):
        check_stated_loss(privacy.get("privacyLoss"), where="the pinned profile")
    _check_generator_stated_losses(simulation, where=where)
    if not strict:
        # No floor needs the ledger complete, yet the budget is the records' own: every set of
        # records the run rests on is held to it, and one the ledger cannot compose is refused.
        ceiling = _ceiling(simulation, profile, accounting, where=where)
        for ledger in _budget_ledgers(simulation, profile, release, ceiling, where=where):
            check_budget(
                ledger.entries, _unit_of_ledger(ledger), ceiling, _stated(profile, release)
            )
        return ()
    from flux_engine.governance.ledger_wiring import (
        check_ceiling,
        generator_account,
        profile_account,
        run_ledgers,
    )
    from flux_engine.governance.privacy import _name

    expose_id, name, label = strict[0]
    column = f"{_name(expose_id)}.{_name(name)}"
    floor = floors[label].value
    declared = [
        item for item in declared_generators(simulation, where=where) if item.grade is Pattern.P4
    ]
    unaccounted = sorted(item.expose_id for item in declared if generator_account(item) is None)
    if unaccounted:
        raise FluxError(
            FLX_4005,
            f"{column} is {label}, which needs {floor} or stronger, and the generator of "
            f"{_name(unaccounted[0])} states its loss with no event the engine can recompute, so "
            "it enters no total and the run meets no such floor; state the account's event and "
            "the unit it is stated at (ADR 0041)",
        )
    generators = [account for account in map(generator_account, declared) if account is not None]
    pinned = (
        profile_account(profile, release=release)
        if profile is not None and release is not None
        else None
    )
    if pinned is None and not generators:
        return ()
    ceiling = _ceiling(simulation, profile, accounting, where=where)
    ledgers = run_ledgers(pinned, generators, delta=ceiling.delta)
    for ledger in ledgers:
        check_budget(ledger.entries, _unit_of_ledger(ledger), ceiling, _stated(profile, release))
        check_ceiling(ledger.total, ceiling, column=column, floor=floor)
    return ledgers


def column_floors(
    grade: Pattern,
    emits: Sequence[ResolvedEmit],
    simulation: Mapping[str, Any],
    *,
    where: str,
    accounting: Optional[Accounting] = None,
) -> Tuple[ColumnFloor, ...]:
    """Each column of the run with its sensitivity, its minimum and whether *grade* meets it.

    A column of an expose the profile's unit of privacy does not reach is held to the weaker of
    *grade* and ``P1`` (:meth:`flux_engine.evidence.grades.Accounting.unreached`).
    """
    from flux_engine.core.grades import at_least

    floors = effective_floors(privacy_floors(simulation, where=where))
    labels, columns = _labels(emits)
    fixed = accounting.unreached({name for name, _ in columns}) if accounting else frozenset()
    rows: List[ColumnFloor] = []
    for expose_id, name in columns:
        label = labels.get((expose_id, name))
        floor: Optional[Pattern] = floors.get(label) if label is not None else None
        held = weakest([grade, Pattern.P1]) if expose_id in fixed else grade
        rows.append(
            ColumnFloor(expose_id, name, label, floor, floor is None or at_least(held, floor))
        )
    return tuple(rows)


def run_grade(
    emits: Sequence[ResolvedEmit],
    simulation: Mapping[str, Any],
    profile: Optional[Mapping[str, Any]],
    *,
    pinned: bool,
    recorded: Optional[Pattern] = None,
    where: str,
    release: Optional[str] = None,
) -> RunGrade:
    """The run's grade: the weakest of the pinned profile's, any *recorded* one and every plugin's.

    The profile is graded from its document. The plugins are the ones the bundle declares
    (ADR 0032), each with the grade and, for ``P4``, the account it declares.
    """
    graded = grade_profile(profile, pinned=pinned)
    pattern = weakest([graded.pattern, recorded]) if recorded is not None else graded.pattern
    if pattern is not graded.pattern:
        graded = ProfileGrade(
            pattern,
            graded.reasons + ("the plan records a lower grade",),
            graded.accounting,
            graded.pinned,
        )
    generators = tuple(
        GeneratorGrade(
            expose_id=item.expose_id,
            plugin=item.plugin,
            distribution=item.distribution,
            version=item.version,
            pattern=item.grade,
            unit=item.privacy.unit if item.privacy is not None else None,
            loss=item.privacy.loss if item.privacy is not None else None,
            accounting=item.privacy.accounting if item.privacy is not None else None,
        )
        for item in declared_generators(simulation, where=where)
    )
    result = RunGrade(graded, (), generators)
    ledgers, problem = (
        _evidence_ledgers(simulation, profile, release, graded.accounting, where=where)
        if release is not None or generators
        else ((), None)
    )
    return RunGrade(
        graded,
        column_floors(result.pattern, emits, simulation, where=where, accounting=graded.accounting),
        generators,
        ledgers,
        problem,
    )
