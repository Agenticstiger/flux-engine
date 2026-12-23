# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init``: write a small, working project into a new directory.

The files come from :mod:`flux_engine.starter`, or, given ``--contract`` and
``--profile``, from :mod:`flux_engine.author`; this module owns what the person
at the terminal sees. The point of the command is the first five minutes, so it
ends by printing the exact next command, spelled the way that works for however
this process was started (see :func:`command_prefix`).
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
from dataclasses import dataclass, replace
from importlib import metadata
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import unquote, urlparse

from flux_engine.api.stages import StageResult

__all__ = ["command_prefix", "run_init"]

_PROG = "fluxsim"

#: The name the package is published under. It is only the answer when this
#: process cannot say which distribution it came from (a source tree that was
#: never installed): see :func:`_distribution`.
_PUBLISHED_NAME = "flux-sim-engine"

#: The command that turns the scaffolded project into a first result: plan,
#: apply, verify, and an evidence pack written to ``out/``.
RUN_ARGS = "run . --verify --ship -o out"


def _distribution() -> str:
    """The name this installation carries, found through the package it ships.

    The name is asked for rather than written down here, so renaming the
    distribution changes nothing in this module.
    """
    names = metadata.packages_distributions().get("flux_engine") or []
    return names[0] if names else _PUBLISHED_NAME


def _installed_from() -> str:
    """What this installation came from, spelled for ``uvx --from``.

    A distribution installed from a wheel, a directory or a git URL records
    that (PEP 610, ``direct_url.json``), and that is what the hint must repeat:
    the package name alone makes ``uvx`` ask an index, and an index may hold a
    different package under that name, or none. Only an installation that
    really came from an index falls back to the name.
    """
    name = _distribution()
    try:
        text = metadata.distribution(name).read_text("direct_url.json")
        info = json.loads(text) if text else {}
    except (metadata.PackageNotFoundError, ValueError):
        return name
    url = info.get("url") if isinstance(info, dict) else None
    if not isinstance(url, str) or not url:
        return name
    vcs = info.get("vcs_info")
    if isinstance(vcs, dict) and vcs.get("vcs") and vcs.get("commit_id"):
        spec = f"{vcs['vcs']}+{url}@{vcs['commit_id']}"
        if isinstance(info.get("subdirectory"), str) and info["subdirectory"]:
            spec += f"#subdirectory={info['subdirectory']}"
        return shlex.quote(spec)
    if url.startswith("file://"):
        return shlex.quote(unquote(urlparse(url).path))
    return shlex.quote(url)


def command_prefix() -> str:
    """How to type ``fluxsim`` from here, so the printed next step is one that works.

    Four situations differ, and each is a first-run dead end if the hint
    ignores it:

    * Started through ``uvx``: the tool lives in a throwaway environment, so a
      bare ``fluxsim`` on the next line is "command not found". The hint is the
      ``uvx --from <source>`` spelling, with the source this installation was
      made from (see :func:`_installed_from`). uv unpacks those environments
      under its cache's ``archive-v0`` directory; a wrong guess prints a
      spelling that still runs.
    * An environment that is not on ``PATH`` (a virtualenv that was never
      activated): the hint is the absolute path of the script that is running.
    * ``python -m flux_engine.cli`` with no ``fluxsim`` on ``PATH``: the hint
      repeats that spelling.
    * Anything else: ``fluxsim``.
    """
    if "archive-v0" in Path(sys.prefix).parts:
        return f"uvx --from {_installed_from()} {_PROG}"
    script = Path(sys.argv[0]) if sys.argv and sys.argv[0] else None
    found = shutil.which(_PROG)
    if script is not None and script.name == _PROG and script.is_file():
        if found is None or Path(found).resolve() != script.resolve():
            return shlex.quote(str(script.resolve()))
    elif found is None and script is not None and script.name == "__main__.py":
        return f"{shlex.quote(sys.executable)} -m flux_engine.cli"
    return _PROG


def _cd(directory: str) -> str:
    """``cd`` into *directory*; a name that starts with ``-`` would read as an option."""
    quoted = shlex.quote(directory)
    return f"cd -- {quoted}" if directory.startswith("-") else f"cd {quoted}"


def _needs_contract(
    profile: Optional[str], consumers: Optional[str], contract: Optional[str]
) -> Optional[StageResult]:
    """The refusal of ``--profile`` or ``--consumers`` given without ``--contract``, or ``None``."""
    if contract is not None:
        return None
    if profile is not None:
        return StageResult(
            stage="init",
            exit_code=2,
            stderr=(
                "init: --profile needs --contract: a bundle for your data is written from its "
                "FLUID contract and its profile together, for example `fluxsim init bundle "
                "--contract contract.orders.fluid.yaml --profile orders.profile.json`"
            ),
        )
    if consumers is not None:
        return StageResult(
            stage="init",
            exit_code=2,
            stderr=(
                "init: --consumers needs --contract: the consumers' questions are read against "
                "the contract's exposes"
            ),
        )
    return None


def run_init(
    directory: str,
    *,
    contract: Optional[str] = None,
    profile: Optional[str] = None,
    strict: bool = False,
    allow: Tuple[str, ...] = (),
    request: Optional[str] = None,
    overlays: Tuple[str, ...] = (),
    consumers: Optional[str] = None,
    window: Optional[Tuple[str, str]] = None,
    history: Optional[str] = None,
    clone: bool = False,
) -> StageResult:
    """Scaffold *directory* and report it as a :class:`StageResult`.

    With *contract* and *profile*, the project is a bundle for that data
    (:func:`run_author`), or, given *overlays* (``--overlay``, ADR 0030 section 7), one bundle
    per overlay file in a directory of *directory* named after it (:func:`run_author_overlays`); with a contract and no profile, a profile request is written
    instead (:func:`~flux_engine.cli._request.run_request`, ADR 0018); with neither, it
    is the starter. Exit ``0`` when the
    project was written. Exit ``1`` when it could not be: the directory holds
    something, is a file, or a write failed. The command line itself was well
    formed in those cases, which is what exit ``2`` is reserved for, so a
    wrapper can tell "pick another name" from "fix the invocation".

    *clone* (``--clone``) writes the clone's ``continuation`` block into the Simulation of a bundle
    written from a contract and a profile (:func:`_clone_declared`).
    """
    if not directory.strip():
        return StageResult(
            stage="init",
            exit_code=2,
            stderr="init: say where to write the project, for example `fluxsim init demo`",
        )
    for refused in (
        _needs_contract(profile, consumers, contract),
        _request_refused(contract, profile, request),
        _flags_refused(contract, profile, strict, allow),
        _overlays_need_inputs(overlays, contract, profile),
        _clone_refused(clone, contract, profile, overlays),
    ):
        if refused is not None:
            return refused
    given = _window_given(window, contract, profile)
    if isinstance(given, StageResult):
        return given
    declared = _history_declared(history, contract, profile, window)
    if isinstance(declared, StageResult):
        return declared
    flags = {
        "strict": strict,
        "allow": allow,
        "consumers": consumers,
        "window": given,
        "history": declared,
        "clone": clone,
    }
    return _written_project(directory, (contract, profile), request, overlays, flags)


def _written_project(
    directory: str,
    inputs: Tuple[Optional[str], Optional[str]],
    request: Optional[str],
    overlays: Tuple[str, ...],
    flags: Mapping[str, Any],
) -> StageResult:
    """The project for *inputs*, the contract and the profile: a bundle, a profile request or the starter.

    *flags* are the fields of :class:`_AuthorRequest` besides the two inputs (``--strict``,
    ``--allow``, ``--consumers``, the window, the history and ``--clone``).
    """
    contract, profile = inputs
    if contract is not None and profile is not None:
        asked = _AuthorRequest(contract, profile, **flags)
        if overlays:
            return run_author_overlays(directory, asked, overlays)
        return run_author(directory, asked)
    if contract is not None:
        from flux_engine.cli._request import run_request

        return run_request(directory, contract, request, consumers=flags["consumers"])
    return _starter_written(directory)


def _request_refused(
    contract: Optional[str], profile: Optional[str], request: Optional[str]
) -> Optional[StageResult]:
    """The refusal (exit ``2``) of ``--request`` without ``--contract`` or beside ``--profile``."""
    if request is not None and profile is not None:
        return StageResult(
            stage="init",
            exit_code=2,
            stderr=(
                "init: --request names where the profile request is written, and none is "
                "written once a profile is given; drop --request or --profile"
            ),
        )
    if request is not None and contract is None:
        return StageResult(
            stage="init",
            exit_code=2,
            stderr=("init: --request needs --contract, which the profile request is made from"),
        )
    return None


def _clone_refused(
    clone: bool, contract: Optional[str], profile: Optional[str], overlays: Tuple[str, ...]
) -> Optional[StageResult]:
    """The refusal (exit ``2``) of ``--clone`` without a contract and a profile, or beside ``--overlay``."""
    if not clone:
        return None
    if contract is None or profile is None:
        return StageResult(
            stage="init",
            exit_code=2,
            stderr=(
                "init: --clone needs --contract and --profile: the continuation block is derived "
                "from what the profile measured of each history"
            ),
        )
    if overlays:
        return StageResult(
            stage="init",
            exit_code=2,
            stderr=(
                "init: --clone writes one bundle's block, and --overlay writes one bundle for each "
                "overlay; write the bundle you mean to clone without --overlay"
            ),
        )
    return None


def _flags_refused(
    contract: Optional[str], profile: Optional[str], strict: bool, allow: Tuple[str, ...]
) -> Optional[StageResult]:
    """The refusal (exit ``2``) of ``--strict`` or ``--allow`` where there is no bundle to check."""
    if not (strict or allow):
        return None
    flag = "--strict" if strict else "--allow"
    if contract is None:
        return StageResult(
            stage="init",
            exit_code=2,
            stderr=(
                f"init: {flag} checks a bundle written from --contract and --profile; the "
                "starter project has no profile to check"
            ),
        )
    if profile is None:
        return StageResult(
            stage="init",
            exit_code=2,
            stderr=(
                f"init: {flag} checks a bundle written from --contract and --profile; "
                "with no profile, init writes the profile request, and there is no bundle to check"
            ),
        )
    if not strict:
        return StageResult(
            stage="init",
            exit_code=2,
            stderr=(
                "init: --allow accepts what --strict would refuse; pass --strict too, or drop "
                "--allow"
            ),
        )
    return None


def _starter_written(directory: str) -> StageResult:
    """Write the starter project into *directory* and say what was written and what to run next."""
    from flux_engine.starter import PURPOSES, ScaffoldError, scaffold

    try:
        names = scaffold(Path(directory))
    except ScaffoldError as error:
        return StageResult(stage="init", exit_code=1, stderr=f"init: {error}")

    width = max(len(name) for name in names)
    steps = [] if directory == "." else [_cd(directory)]
    steps.append(f"{command_prefix()} {RUN_ARGS}")
    lines = [
        f"created {directory} with a small FLUX bundle and its FLUID contract "
        f"({len(names)} files):",
        "",
    ]
    lines += [f"  {name:<{width}}  {PURPOSES.get(name, '')}".rstrip() for name in names]
    lines += ["", "next:"]
    lines += [f"  {step}" for step in steps]
    return StageResult(
        stage="init",
        exit_code=0,
        _artifacts={"directory": directory, "files": list(names), "next": steps},
        stdout="\n".join(lines),
    )


def _window_given(
    window: Optional[Tuple[str, str]], contract: Optional[str], profile: Optional[str]
) -> Any:
    """The window ``--window`` gives as RFC 3339 texts, ``None`` without it, or the refusal (exit ``2``)."""
    from flux_engine.author.window import WindowError, parse_window
    from flux_engine.seam.coverage import printable

    if window is None:
        return None
    if contract is None or profile is None:
        return StageResult(
            stage="init",
            exit_code=2,
            stderr=(
                "init: --window sets the run window of a bundle written from --contract and "
                "--profile; pass both, for example `fluxsim init bundle --contract "
                "contract.orders.fluid.yaml --profile orders.profile.json --window 2025-01-01 "
                "2025-12-31`"
            ),
        )
    try:
        return parse_window(window[0], window[1])
    except WindowError as error:
        return StageResult(stage="init", exit_code=2, stderr=f"init: {printable(str(error))}")


def _history_declared(
    history: Optional[str],
    contract: Optional[str],
    profile: Optional[str],
    window: Optional[Tuple[str, str]],
) -> Any:
    """The history file ``--history`` names, read; ``None`` without it; or the refusal.

    Exit ``2`` when it comes without ``--contract`` and ``--profile``, or when the file's
    ``timeBounds`` and ``--window`` both give the window. Exit ``1`` when the file cannot be read or
    holds what a history file may not; the message names it.
    """
    from flux_engine.author.declared_history import DeclaredHistoryError, read_history_file
    from flux_engine.seam.coverage import printable

    if history is None:
        return None
    if contract is None or profile is None:
        return StageResult(
            stage="init",
            exit_code=2,
            stderr=(
                "init: --history declares the history of a bundle written from --contract and "
                "--profile; pass both, for example `fluxsim init bundle --contract "
                "contract.orders.fluid.yaml --profile orders.profile.json --history "
                "history.yml`"
            ),
        )
    try:
        declared = read_history_file(Path(history))
    except DeclaredHistoryError as error:
        return StageResult(stage="init", exit_code=1, stderr=f"init: --history {error}")
    if declared.time_bounds is not None and window is not None:
        return StageResult(
            stage="init",
            exit_code=2,
            stderr=(
                f"init: {printable(declared.name)} gives the window in timeBounds and --window "
                "gives it too; give the window once"
            ),
        )
    return declared


def _overlays_need_inputs(
    overlays: Tuple[str, ...], contract: Optional[str], profile: Optional[str]
) -> Optional[StageResult]:
    """The refusal (exit ``2``) when ``--overlay`` comes without the contract and profile it patches."""
    if not overlays or (contract is not None and profile is not None):
        return None
    return StageResult(
        stage="init",
        exit_code=2,
        stderr=(
            "init: --overlay patches the profile a bundle is written from; pass --contract "
            "and --profile too, for example `fluxsim init bundles --contract "
            "contract.orders.fluid.yaml --profile orders.profile.json --overlay double.yml`"
        ),
    )


def _grouped(assumptions: List[Tuple[str, str]]) -> List[Tuple[str, str]]:
    """One line per assumption, naming every column it is made for, in first-seen order."""
    from flux_engine.seam.coverage import printable

    subjects: Dict[str, List[str]] = {}
    for subject, sentence in assumptions:
        listed = subjects.setdefault(sentence, [])
        if subject not in listed:
            listed.append(subject)
    return [
        (", ".join(printable(name) for name in names), sentence)
        for sentence, names in subjects.items()
    ]


_DATES_PAGE = "docs/how-to/keep-dates-inside-their-parents-lifetime.md"


def _dates_pointer(bundle: Any) -> List[str]:
    """One line that points at the dates how-to when the bundle declares ``lifetimes`` or ``within``.

    A bundle that declares neither gets no line, so its output is what it was.
    """
    from flux_engine.author.bundle import _simulation_of
    from flux_engine.seam.resolve import EXTENSION_NAMESPACE

    extensions = _simulation_of(bundle.files).get("extensions")
    block = extensions.get(EXTENSION_NAMESPACE) if isinstance(extensions, dict) else None
    if not isinstance(block, dict) or not (block.get("lifetimes") or block.get("within")):
        return []
    return [
        f"dates: the Simulation declares lifetimes or within entries; {_DATES_PAGE} reads "
        "them, and says how to change one"
    ]


def _next_run(directory: str, profile: str) -> List[str]:
    """The command that runs the bundle: the profile goes with it, since the Simulation pins it."""
    return [f"{command_prefix()} run {shlex.quote(directory)} --profile {shlex.quote(profile)}"]


def _grade_shortfalls(
    contract: str, profile: str, bundle: Any
) -> Tuple[str, List[Tuple[str, str, str, str]]]:
    """The grade of the run this profile gives, and each labelled column whose floor it is below.

    The grade is read from the profile as ``plan`` reads it (ADR 0020), and the floors are the
    built-in ones, which are all a freshly written Simulation carries. A column is
    ``(exposeId, column, sensitivity, minimum)``; none is listed for an expose that was not
    written. Nothing is raised from what ``author_bundle`` already read: a file that cannot be
    read here lists nothing.
    """
    from flux_engine.author.bundle import _read_contract
    from flux_engine.core.errors import FluxError
    from flux_engine.core.grades import at_least
    from flux_engine.evidence.grades import grade_profile
    from flux_engine.governance.privacy import effective_floors, sensitivities_of
    from flux_engine.seam.keys import declared_exposes
    from flux_engine.seam.profile import load_profile

    try:
        document, _ = _read_contract(Path(contract))
        pinned = load_profile(Path(profile))
    except (FluxError, OSError, ValueError):
        return "", []
    written = {
        expose.expose_id: {column.name for column in expose.columns}
        for expose in bundle.exposes
        if expose.skipped is None
    }
    exposes = declared_exposes(document)
    labels = sensitivities_of(
        [(name, exposes[name]) for name in sorted(written) if name in exposes]
    )
    grade = grade_profile(pinned.document, pinned=True).pattern
    floors = effective_floors(None)
    below = [
        (expose_id, column, label, floors[label].value)
        for (expose_id, column), label in sorted(labels.items())
        if column in written[expose_id] and label in floors and not at_least(grade, floors[label])
    ]
    return grade.value, below


def _privacy_overstated(profile: str) -> Optional[Dict[str, Any]]:
    """The stated loss and what the profile's noise blocks spend, when the stated loss is the larger.

    Both are values the profile states: the ``privacy`` block's total, and the sum of the ``noise``
    blocks' shares (ADR 0019). Nothing here depends on the records. A total above what is spent is
    accepted, a bound that is not tight, and this says by how much. ``None`` when the profile states
    no loss, the reader refuses it, or the loss is spent in full.
    """
    from fractions import Fraction

    from flux_engine.core.errors import FluxError
    from flux_engine.evidence.grades import accounting_of
    from flux_engine.seam.profile import load_profile

    try:
        account = accounting_of(load_profile(Path(profile)).document)
    except (FluxError, OSError, ValueError):
        return None
    if account is None:
        return None
    try:
        over = [
            key
            for key, stated in account.total.items()
            if Fraction(account.spent.get(key, "0")) < Fraction(stated)
        ]
    except (ValueError, ZeroDivisionError):
        return None
    if not over:
        return None
    return {
        "measure": account.measure,
        "stated": {key: account.total[key] for key in over},
        "spent": {key: account.spent.get(key, "0") for key in over},
        "parts": account.parts,
    }


def _privacy_lines(overstated: Optional[Dict[str, Any]]) -> List[str]:
    """One line saying the profile states more privacy loss than its noise blocks spend."""
    if overstated is None:
        return []
    stated = ", ".join(f"{key} {value}" for key, value in overstated["stated"].items())
    spent = ", ".join(f"{key} {value}" for key, value in overstated["spent"].items())
    return [
        f"privacy: the release's loss is the stated {stated}; the noisy statistics and cliques this "
        f"profile still holds spend {spent} of it, and a statistic dropped from it after the "
        "release spent its share all the same; the grade reads the statistics, not the stated loss"
    ]


def _tier_report(profile: str) -> Optional[Dict[str, Any]]:
    """What the profile states of its release, when its tier is not ``full``; else ``None``.

    The block is the owner's statement, read and checked by the profile reader (PROFILE-SPEC
    section 5c), and the report is the one ``verify`` makes of it
    (:func:`flux_engine.stages._confidentiality.verify_report`) with the limits a coarse release
    kept. Names, classes, pointers and limits only. ``None`` for a profile with no block, for one
    whose tier is ``full``, and for a file the reader refuses (``author_bundle`` has reported that).
    """
    from flux_engine.core.errors import FluxError
    from flux_engine.seam.profile import load_profile
    from flux_engine.stages._confidentiality import verify_report

    try:
        parsed = load_profile(Path(profile)).profile
    except (FluxError, OSError, ValueError):
        return None
    report = verify_report(parsed)
    block = parsed.confidentiality
    if report is None or block is None or report["tier"] == ["full"]:
        return None
    if block.coarsening is not None:
        report["coarsening"] = {
            "maxBins": block.coarsening.max_bins,
            "maxLevels": block.coarsening.max_levels,
            "shareStep": f"{block.coarsening.share_step:f}",
        }
    return report


def _tier_lines(report: Optional[Dict[str, Any]]) -> List[str]:
    """One line naming the profile's tier and what its release did to the numbers; none for ``full``."""
    from flux_stats.confidentiality import KIND_DOMAIN

    if report is None:
        return []
    parts: List[str] = []
    limits = report.get("coarsening")
    if limits is not None:
        parts.append(
            f"sensitive columns held to {limits['maxBins']} bins and {limits['maxLevels']} "
            f"levels, shares in steps of {limits['shareStep']}"
        )
    kinds = {item["kind"] for item in report["transforms"]}
    if kinds:
        moved = len(report["transforms"])
        parts.append(
            f"{moved} column{'s' if moved != 1 else ''} transformed by "
            f"{', '.join(kind for kind in KIND_DOMAIN if kind in kinds)}"
        )
    if report["perturbed"]:
        noisy = len(report["perturbed"])
        parts.append(f"{noisy} statistic{'s' if noisy != 1 else ''} perturbed")
    named = ", ".join(report["tier"])
    return [f"profile tier: {named} ({'; '.join(parts)})" if parts else f"profile tier: {named}"]


def _parameters_line(counts: Dict[str, int]) -> str:
    """The register's shares, worded as ``plan`` words them."""
    declared = sum(counts.values())
    parts = [f"{counts.get('profile', 0)} from the pinned profile"]
    if "contract" in counts:
        parts.append(f"{counts['contract']} from the contract")
    if counts.get("overlay"):
        parts.append(f"{counts['overlay']} from the overlay")
    parts.append(f"{counts.get('assumption', 0)} assumed")
    parts.append(f"{counts.get('default', 0)} default")
    return f"parameters: {declared} declared -- {', '.join(parts)}"


def _ledger_lines(bundle: Any, request: Optional[Path] = None) -> List[str]:
    """The ledger's counts, each unused statistic with its reason (ADR 0014), and what would replace an assumption.

    The last is the statistics a profile of the contract would publish in place of the bundle's
    assumptions (ADR 0030 section 8), with the profile request *request* that asks for them.
    """
    counts = bundle.ledger.counts()
    total = sum(counts.values())
    noun = "statistic" if total == 1 else "statistics"
    lines = [
        f"profile: {total} {noun} -- {counts['used']} used, {counts['unused']} unused, "
        f"{counts['withheld']} withheld"
    ]
    return (
        lines + _noisy_lines(bundle) + _unused_lines(bundle) + _replaceable_lines(bundle, request)
    )


def _noisy_lines(bundle: Any) -> List[str]:
    """Each statistic released under noise, with its mechanism, scale and variance."""
    from flux_engine.seam.coverage import printable

    noisy = [entry for entry in bundle.ledger if entry.noise is not None]
    if not noisy:
        return []
    lines = [
        "noisy (released under differential privacy, and read as point estimates: negative "
        "cells projected away, normalised; each cell's variance is in the ledger):"
    ]
    for entry in noisy:
        assert entry.noise is not None
        lines.append(
            f"  - {printable(entry.pointer)}: {entry.noise['mechanism']}, scale "
            f"{entry.noise['scale']}, variance {entry.noise['variance']}"
            + (f"; {entry.noise['read']}" if entry.noise.get("read") else "")
        )
    return lines


def _unused_lines(bundle: Any) -> List[str]:
    """Each unused statistic with the reason no rule reads it."""
    from flux_engine.seam.coverage import printable

    unused = bundle.ledger.unused_entries()
    if not unused:
        return []
    lines = ["unused (no number rests on these; the register lists them):"]
    for entry in unused:
        definition = f" ({printable(entry.definition)})" if entry.definition else ""
        lines.append(f"  - {printable(entry.pointer)}{definition}: {printable(entry.note)}")
    return lines


def _replaceable_lines(bundle: Any, request: Optional[Path]) -> List[str]:
    """Each statistic a profile of the contract would publish in place of an assumption."""
    from flux_engine.seam.coverage import printable

    replaceable = bundle.ledger.replacements
    if not replaceable:
        return []
    asked = f" ({printable(str(request))} asks a profiler for them)" if request else ""
    lines = [f"a profile of the contract would replace assumptions{asked}:"]
    for pointer, definition, count in replaceable:
        named = f" ({printable(definition)})" if definition else ""
        noun = "number" if count == 1 else "numbers"
        lines.append(f"  - {printable(pointer)}{named}: {count} assumed {noun}")
    return lines


def _strict_refusal(findings: Any) -> str:
    """What ``--strict`` refused, one line per finding, and how to accept one."""
    from flux_engine.seam.coverage import printable

    parts = []
    if findings.unused:
        parts.append(
            f"{len(findings.unused)} statistic{'s' if len(findings.unused) != 1 else ''} of "
            "the profile unused"
        )
    if findings.gaps:
        many = len(findings.gaps) != 1
        parts.append(
            f"{len(findings.gaps)} assumption{'s' if many else ''} standing in for what the "
            "profile did not publish"
        )
    if findings.stale:
        parts.append(
            f"{len(findings.stale)} --allow pointer{'s' if len(findings.stale) != 1 else ''} "
            "accepting nothing"
        )
    lines = [f"init: --strict refuses this bundle ({', '.join(parts)}); nothing was written"]
    for pointer, definition, reason in findings.unused:
        named = f" ({printable(definition)})" if definition else ""
        lines.append(f"  unused {printable(pointer)}{named}: {printable(reason)}")
    for gap in findings.gaps:
        lines.append(f"  gap {printable(gap.pointer)}: {printable(gap.reason)}")
    for pointer in findings.stale:
        lines.append(f"  --allow {printable(pointer)} accepts nothing")
    lines.append(
        "accept one with --allow POINTER (a profile pointer for a statistic, a Simulation "
        "pointer for a gap), or publish what the profile left out"
    )
    return "\n".join(lines)


def _maybe_path(text: Optional[str]) -> Optional[Path]:
    return Path(text) if text is not None else None


def _consumer_report_lines(bundle: Any) -> List[str]:
    """A blank line, then the consumers' report; nothing when no consumers were given."""
    if bundle.consumers is None:
        return []
    return [""] + bundle.consumers.lines()


def _consumer_report_document(bundle: Any) -> Dict[str, Any]:
    """The consumers' report as one ``consumers`` entry; nothing when no consumers were given."""
    if bundle.consumers is None:
        return {}
    return {"consumers": bundle.consumers.as_document()}


@dataclass(frozen=True)
class _AuthorRequest:
    """What ``init`` writes a bundle from: the two documents as named, and the options that shape it."""

    contract: str
    profile: str
    strict: bool = False
    allow: Tuple[str, ...] = ()
    consumers: Optional[str] = None
    window: Optional[Tuple[str, str]] = None
    history: Optional[Any] = None
    clone: bool = False
    #: The histories ``--clone`` goes on with, once they are known (:func:`_without_formats`).
    continued: FrozenSet[str] = frozenset()


def _authored(asked: _AuthorRequest, overlay: Optional[Any]) -> Any:
    """The checked bundle for the contract and profile of *asked* (with *overlay*), or the refusal to report.

    Exit ``1`` when an input cannot be used (the message names it and, for a refusal the engine
    shares, its ``FLX`` code), when no expose can be written, or when *asked* is strict and refuses
    an unused statistic or a gap that no allow pointer accepts (ADR 0014). Nothing is written here.
    """
    from flux_engine.author import AuthorError, AuthorInputs, author_bundle
    from flux_engine.core.errors import FluxError

    try:
        bundle = author_bundle(
            AuthorInputs(
                Path(asked.contract),
                Path(asked.profile),
                overlay,
                _maybe_path(asked.consumers),
                asked.window,
                asked.history,
                asked.continued,
            )
        )
    except (AuthorError, FluxError, OSError) as error:
        return _authoring_refused(error, asked.contract)
    refused = _strict_refused(bundle, asked.allow) if asked.strict else None
    return bundle if refused is None else refused


def _authoring_refused(error: Exception, contract: str) -> StageResult:
    """The refusal to report (exit ``1``) for an input the bundle could not be authored from."""
    from flux_engine.author import AuthorError
    from flux_engine.core.errors import FluxError
    from flux_engine.seam.coverage import printable

    if isinstance(error, AuthorError):
        # A refusal can quote the contract (a column name, a FLUX message about it): no
        # control character of it reaches the terminal.
        code = getattr(error, "code", None)
        if isinstance(code, str):
            return StageResult(
                stage="init",
                exit_code=1,
                _artifacts={"code": code},
                stderr=f"init: {printable(str(error))}",
                error_code=code,
            )
        return StageResult(stage="init", exit_code=1, stderr=f"init: {printable(str(error))}")
    if isinstance(error, FluxError):
        if error.code.code == "FLX-3109":
            # The profile could not be read. FLX-3109's title is about a pin and a profile
            # that do not pair, which says nothing here, so its detail is the message.
            return StageResult(stage="init", exit_code=1, stderr=f"init: {printable(error.detail)}")
        return StageResult(
            stage="init",
            exit_code=1,
            _artifacts={"code": error.code.code},
            stderr=f"init: {printable(str(error))}",
            error_code=error.code.code,
        )
    assert isinstance(error, OSError)
    return StageResult(
        stage="init",
        exit_code=1,
        stderr=(
            f"init: cannot read {printable(str(error.filename or contract))}: "
            f"{error.strerror or error}"
        ),
    )


def _strict_refused(bundle: Any, allow: Tuple[str, ...]) -> Optional[StageResult]:
    """The refusal when ``--strict`` finds an unused statistic or a gap no *allow* pointer accepts."""
    from flux_engine.author import strict_findings
    from flux_engine.seam.coverage import printable

    try:
        findings = strict_findings(bundle, allow)
    except ValueError as error:
        return StageResult(
            stage="init",
            exit_code=2,
            stderr=f"init: --allow takes a JSON Pointer (RFC 6901): {printable(str(error))}",
        )
    if not findings.refused:
        return None
    return StageResult(
        stage="init",
        exit_code=1,
        _artifacts={
            "strict": {
                "unused": [
                    {"pointer": pointer, "definition": definition, "reason": reason}
                    for pointer, definition, reason in findings.unused
                ],
                "gaps": [{"pointer": gap.pointer, "reason": gap.reason} for gap in findings.gaps],
                "staleAllow": list(findings.stale),
            }
        },
        stderr=_strict_refusal(findings),
    )


def run_author(directory: str, asked: _AuthorRequest) -> StageResult:
    """Write a bundle for the data the contract and profile of *asked* describe into *directory*.

    Exit ``1`` when an input cannot be used (the message names it and, for a
    refusal the engine shares, its ``FLX`` code), when no expose can be written,
    when *strict* refuses an unused statistic or a gap that no *allow* pointer
    accepts (ADR 0014), or when the directory cannot take the files. Nothing is
    written then.
    """
    from flux_engine.starter import ScaffoldError, write_project

    bundle = _authored(asked, None)
    if isinstance(bundle, StageResult):
        return bundle
    declared = None
    if asked.clone:
        declared = _clone_declared(bundle, asked)
        if isinstance(declared, StageResult):
            return declared
        bundle = replace(declared.bundle, files=declared.files)
    request = _request_path(directory, bundle)
    try:
        names = write_project(Path(directory), lambda: bundle.files)
    except ScaffoldError as error:
        return StageResult(stage="init", exit_code=1, stderr=f"init: {error}")
    written = _write_request(request, bundle)
    if isinstance(written, StageResult):
        return _naming_what_stays(written, _remove(Path(directory), names, request))
    described = _described(directory, bundle, names, asked.contract, asked.profile, written)
    if declared is None:
        return described
    return _clone_described(described, declared, directory, asked.profile)


@dataclass(frozen=True)
class _CloneDeclared:
    """The block ``--clone`` wrote: the files that hold it, what it continues and what it left out."""

    #: The bundle as written without the block, a format no clone can continue left off its lists.
    bundle: Any
    files: Tuple[Any, ...]
    candidates: Tuple[Any, ...]
    left: Tuple[Any, ...]


def _clone_declared(bundle: Any, asked: _AuthorRequest) -> Any:
    """The bundle's files with the ``continuation`` block written, or the refusal (exit ``1``).

    Each history the Simulation declares gets an entry made from the profile
    (:func:`flux_engine.author.continuation.derive_continuation`), and the engine's own plan accepts
    the block before anything is written (:func:`~flux_engine.author.continuation.check_by_plan`).
    A history that cannot be continued is left out and named with its reason. When none can be,
    nothing is written: init never leaves a partial project.
    """
    from flux_engine.author.continuation import check_by_plan, derive_continuation, with_block
    from flux_engine.core.errors import FluxError
    from flux_engine.seam.coverage import printable

    try:
        derived = derive_continuation(_simulation_document(bundle))
        cloned = _without_formats(bundle, asked, derived.candidates)
        if isinstance(cloned, StageResult):
            return cloned
        kept, refused = check_by_plan(cloned.files, derived.candidates, Path(asked.profile))
        if kept and refused:
            # A history that is not continued follows its formats, as init without --clone writes it.
            cloned = _without_formats(bundle, asked, kept)
            if isinstance(cloned, StageResult):
                return cloned
    except ValueError as error:
        return StageResult(stage="init", exit_code=1, stderr=f"init: {printable(str(error))}")
    except (FluxError, OSError) as error:
        return _authoring_refused(error, asked.contract)
    left = (*derived.left, *refused)
    if not kept:
        lines = [
            "init: --clone found no history it can continue, and writes nothing:",
            *(f"  {printable(held.emit)}: {held.code}: {printable(held.reason)}" for held in left),
        ]
        if not left:
            lines.append(
                "  the bundle declares no history; a profile with a table's history gives one, "
                "unless a rule of the contract sets a column the history sets itself"
            )
        return StageResult(
            stage="init",
            exit_code=1,
            _artifacts={
                "code": left[0].code if left else "FLX-3403",
                "clone": {
                    "histories": [],
                    "streams": [],
                    "refusals": [held.as_document() for held in left],
                },
            },
            stderr="\n".join(lines),
            error_code=left[0].code if left else "FLX-3403",
        )
    members = [held.member for held in kept]
    files = with_block(cloned.files, members)
    _require_block_only(_simulation_document(cloned), replace(cloned, files=files), members)
    return _CloneDeclared(bundle=cloned, files=files, candidates=tuple(kept), left=tuple(left))


def _without_formats(bundle: Any, asked: _AuthorRequest, candidates: Sequence[Any]) -> Any:
    """The bundle authored for a clone of *candidates*, or the refusal to report.

    A format's values are dealt over the rows one run has, so a clone has none for a later row, and
    ``plan`` refuses a listed column of a table it goes on with. The bundle is authored again with
    those histories named, and only when it lists a format: every other bundle is the one given.
    """
    namespace = (_simulation_document(bundle).get("extensions") or {}).get("com.agentics.flux/1")
    if not candidates or not (namespace or {}).get("identifiers"):
        return bundle
    return _authored(replace(asked, continued=frozenset(held.emit for held in candidates)), None)


def _require_block_only(
    original: Dict[str, Any], written: Any, members: List[Dict[str, Any]]
) -> None:
    """Read the written Simulation back and refuse unless it is the original plus the block.

    ``with_block`` edits the text of the file. This parses the result again and holds it equal to
    the document ``init`` made with only the ``continuation`` block added to the engine's
    namespace, so a text edit that changed anything else, or put the block elsewhere, writes
    nothing. It is a failure of the engine, not of the person's input: an internal error.
    """
    import copy

    expected = copy.deepcopy(original)
    namespace = expected.setdefault("extensions", {}).setdefault("com.agentics.flux/1", {})
    namespace["continuation"] = {"histories": copy.deepcopy(members)}
    if _simulation_document(written) != expected:
        raise RuntimeError(
            "internal error: the Simulation with the continuation block does not read back as "
            "the Simulation init made plus the block, so nothing was written"
        )


def _simulation_document(bundle: Any) -> Dict[str, Any]:
    """The Simulation document a bundle's files hold."""
    import yaml

    for entry in bundle.files:
        if entry.name == "simulation.flux.yml":
            loaded = yaml.safe_load(entry.data)
            return loaded if isinstance(loaded, dict) else {}
    return {}


def _clone_described(
    result: StageResult, declared: _CloneDeclared, directory: str, profile: str
) -> StageResult:
    """*result*, the bundle's description, with what ``--clone`` made of each history added."""
    from flux_engine.seam.coverage import printable

    lines: List[str] = []
    for held in declared.candidates:
        lines.append(
            f"continuation: {printable(held.emit)} ({'; '.join(held.notes)}); "
            f"streams: {', '.join(printable(name) for name in held.streams)}"
        )
    for gone in declared.left:
        lines.append(
            f"continuation: {printable(gone.emit)} left out ({gone.code}): {printable(gone.reason)}"
        )
    prefix = command_prefix()
    quoted = shlex.quote(directory)
    given = shlex.quote(profile)
    hints = [
        f"{prefix} clone try {quoted} --profile {given}",
        f"{prefix} clone up {quoted} --profile {given} --ticks 10",
    ]
    head, sep, tail = result.stdout.rpartition("\n\nnext:")
    if sep:
        # The hints join the next block: `plan` accepts this bundle, so they run.
        text = (
            f"{head}\n\n"
            + "\n".join(lines)
            + f"{sep}{tail}"
            + "".join(f"\n  {hint}" for hint in hints)
        )
    else:
        text = result.stdout + "\n\n" + "\n".join(lines)
        hints = []
    artifacts = dict(result.artifacts)
    artifacts["clone"] = {
        "histories": [held.member for held in declared.candidates],
        "streams": sorted({name for held in declared.candidates for name in held.streams}),
        "refusals": [held.as_document() for held in declared.left],
        "next": hints,
    }
    return replace(result, _artifacts=artifacts, stdout=text)


def _request_path(directory: str, bundle: Any) -> Optional[Path]:
    """Where the profile request for the bundle's assumptions goes: inside *directory*, or ``None``.

    ``None`` when no assumption has a statistic to replace it. The file is
    ``requests/assumptions.profile-request.yml`` under the bundle directory (ADR 0030 section 8,
    amended 2026-11-24), so it is created and removed with the bundle: ``write_project`` refuses a
    directory that holds anything, so nothing here is ever overwritten. It is in a subdirectory
    because the loader refuses any other file at the top of a bundle directory (``FLX-3108``,
    ADR 0006) and reads no deeper, so ``inputDigest`` does not cover it.
    """
    from flux_engine.author.replace import ASSUMPTIONS_REQUEST_PATH

    if bundle.assumptions_request is None:
        return None
    return Path(directory) / ASSUMPTIONS_REQUEST_PATH


def _write_request(target: Optional[Path], bundle: Any) -> Any:
    """Write the profile request for the bundle's assumptions to *target*; the path, or the refusal."""
    from flux_engine.cli._request import _write_new
    from flux_engine.seam.coverage import printable
    from flux_stats.request import render_request

    if target is None:
        return None
    try:
        target.parent.mkdir(exist_ok=True)
        _write_new(target, render_request(bundle.assumptions_request).encode("utf-8"))
    except OSError as error:
        return StageResult(
            stage="init",
            exit_code=1,
            stderr=f"init: cannot write {printable(str(target))}: {error.strerror or error}",
        )
    return target


def _rmdir_if_empty(directory: Path) -> List[Path]:
    """Remove *directory* when it is empty; the directory, in a list, when it is still there.

    Cleanup is best effort: a directory that still holds something or cannot be removed (a
    permission refused, say) is left as it is, so the refusal that led here is the one reported,
    and what stays is returned for that refusal to name (:func:`_naming_what_stays`).
    """
    try:
        directory.rmdir()
    except OSError:
        pass
    return [directory] if os.path.lexists(directory) else []


def _unlink_if_there(path: Path) -> List[Path]:
    """Remove the file *path* if it is there; the path, in a list, when it is still there.

    Best effort, like :func:`_rmdir_if_empty`: a file that cannot be removed (a permission
    refused, say) is left as it is, and named by the refusal that led to the cleanup.
    """
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
    return [path] if os.path.lexists(path) else []


def _remove_request(request: Path) -> List[Path]:
    """Remove a profile *request* ``init`` wrote, and the directory it went in when that is empty.

    Returns what is still there.
    """
    return _unlink_if_there(request) + _rmdir_if_empty(request.parent)


def _rmdir_parents_of(directory: Path, names: Tuple[str, ...]) -> List[Path]:
    """Remove the directories inside *directory* that removing *names* left empty, deepest first.

    A file with a directory in its name (a bundle's ``store/``) leaves those. *directory* itself stays.
    Returns what is still there.
    """
    left: List[Path] = []
    for name in sorted(names, key=len, reverse=True):
        for parent in (directory / name).parents:
            if parent == directory or directory not in parent.parents:
                break
            left += _rmdir_if_empty(parent)
    return left


def _remove(directory: Path, names: Tuple[str, ...], request: Optional[Path] = None) -> List[Path]:
    """Remove the files *names* ``init`` wrote into *directory* and its *request*, and the directory when it is empty.

    Returns what is still there.
    """
    left: List[Path] = []
    for name in names:
        left += _unlink_if_there(directory / name)
    left += _rmdir_parents_of(directory, names)
    if request is not None:
        left += _remove_request(request)
    return left + _rmdir_if_empty(directory)


def _naming_what_stays(result: StageResult, left: Sequence[Path]) -> StageResult:
    """*result*, with a line naming each file or directory cleanup could not remove.

    What lies inside a named directory is not named again: removing the directory removes it.
    """
    from flux_engine.seam.coverage import printable

    there = [path for path in dict.fromkeys(left) if os.path.lexists(path)]
    named = [path for path in there if not any(other in path.parents for other in there)]
    if not named:
        return result
    them = "it" if len(named) == 1 else "them"
    listed = ", ".join(printable(str(path)) for path in named)
    return replace(
        result, stderr=f"{result.stderr}\ninit: could not remove {listed}; remove {them} by hand"
    )


def _read_overlays(files: Tuple[str, ...]) -> Any:
    """The overlays of *files*, in the order given, or the refusal to report (exit ``1``).

    Each file is read with the namespace's own reader (:func:`flux_engine.seam.overlay.read_overlay_file`),
    and two files that name one overlay are refused: each overlay is a directory named after it.
    """
    from flux_engine.core.errors import FluxError
    from flux_engine.seam.coverage import printable
    from flux_engine.seam.overlay import read_overlay_file
    from flux_engine.seam.resolve import FLX_3105

    overlays: List[Any] = []
    named: Dict[str, str] = {}
    for file in files:
        try:
            overlay = read_overlay_file(Path(file), code=FLX_3105)
        except FluxError as error:
            return StageResult(
                stage="init",
                exit_code=1,
                _artifacts={"code": error.code.code},
                stderr=f"init: --overlay {printable(error.detail or str(error))}",
                error_code=error.code.code,
            )
        if overlay.name in named:
            return StageResult(
                stage="init",
                exit_code=1,
                stderr=(
                    f"init: {printable(Path(file).name)} and {printable(Path(named[overlay.name]).name)} "
                    f"both name the overlay {overlay.name}; each overlay is a directory named after it"
                ),
            )
        named[overlay.name] = file
        overlays.append(overlay)
    return overlays


def _authored_each(asked: _AuthorRequest, overlays: List[Any]) -> Any:
    """The checked bundle of each overlay, or the first refusal, which names the overlay."""
    bundles: List[Any] = []
    for overlay in overlays:
        bundle = _authored(asked, overlay)
        if isinstance(bundle, StageResult):
            if bundle.stderr:
                bundle = replace(
                    bundle, stderr=f"{bundle.stderr}\n(written with the overlay {overlay.name})"
                )
            return bundle
        bundles.append(bundle)
    return bundles


def _written_each(root: Path, bundles: List[Any], asked: _AuthorRequest) -> StageResult:
    """Write each bundle into *root*, named after its overlay, with the request for its assumptions.

    When a directory or a file cannot be written, everything this call wrote is removed, *root*
    too when this call made it, and the refusal names what stays.
    """
    from flux_engine.starter import ScaffoldError, write_project

    requests = [_request_path(str(root / bundle.overlay.name), bundle) for bundle in bundles]
    written: List[Tuple[Path, bool, Tuple[str, ...], Optional[Path]]] = []
    results: List[StageResult] = []
    root_was_there = os.path.lexists(root)

    def undo(result: StageResult) -> StageResult:
        """*result*, after removing what this call wrote, naming what stays."""
        left: List[Path] = []
        for path, was_there, files, request in written:
            for name in files:
                left += _unlink_if_there(path / name)
            left += _rmdir_parents_of(path, files)
            if not was_there:
                shutil.rmtree(path, ignore_errors=True)
                left.append(path)
            if request is not None:
                left += _remove_request(request)
        if not root_was_there:
            left += _rmdir_if_empty(root)
        return _naming_what_stays(result, left)

    for bundle, request in zip(bundles, requests, strict=True):
        target = root / bundle.overlay.name
        existed = target.exists()
        try:
            names = write_project(target, lambda bundle=bundle: bundle.files)  # type: ignore[misc]
        except ScaffoldError as error:
            return undo(StageResult(stage="init", exit_code=1, stderr=f"init: {error}"))
        placed = _write_request(request, bundle)
        written.append((target, existed, names, request))
        if isinstance(placed, StageResult):
            return undo(placed)
        results.append(
            _described(str(target), bundle, names, asked.contract, asked.profile, placed)
        )
    return StageResult(
        stage="init",
        exit_code=0,
        _artifacts={
            "directory": str(root),
            "overlays": [result.artifacts for result in results],
            "next": [step for result in results for step in result.artifacts.get("next", [])],
        },
        stdout="\n\n".join(result.stdout for result in results),
    )


def run_author_overlays(
    directory: str, asked: _AuthorRequest, overlay_files: Tuple[str, ...]
) -> StageResult:
    """Write one bundle per overlay of *overlay_files* into *directory*, each in a directory named after it.

    Each bundle is :func:`run_author`'s, written from the overlaid profile, with the overlay in its
    Simulation, the profile pinned as published, and its register citing the overlay for the
    numbers it changed (ADR 0030 sections 7 and 8). Every overlay is read and every bundle is
    checked before anything is written, and when a directory cannot take its bundle, the
    bundles written before it are removed.
    """
    from flux_engine.seam.coverage import printable

    overlays = _read_overlays(overlay_files)
    if isinstance(overlays, StageResult):
        return overlays
    bundles = _authored_each(asked, overlays)
    if isinstance(bundles, StageResult):
        return bundles
    done = _written_each(Path(directory), bundles, asked)
    if done.exit_code != 0:
        return done
    heading = f"created {len(bundles)} bundles in {printable(directory)}, one for each overlay:"
    return replace(done, stdout=f"{heading}\n\n{done.stdout}")


#: Why a property the profile cannot score is left out of the fidelity block.
_LEFT_OUT_REASON = (
    "the profile holds no statistic of this property's shape to compare with, so `verify "
    "--profile` would refuse it (FLX-5037)"
)


def _left_out_name(prop: Any) -> str:
    """What a left out property is called in a line: its kind and its column."""
    from flux_engine.seam.coverage import printable

    document = prop.document
    columns = document.get("columns") or [document.get("column")]
    return f"{document['property']} of {' and '.join(printable(str(name)) for name in columns)}"


def _joined_checks_document(expose: Any) -> Dict[str, Any]:
    """What the expose's block declares over its relationships and leaves out; nothing for neither."""
    found: Dict[str, Any] = {}
    if expose.joined:
        found["relationships"] = [dict(entry) for entry in expose.joined]
    if expose.joined_left_out:
        found["relationshipsLeftOut"] = [
            {"statistic": name, "reason": why} for name, why in expose.joined_left_out
        ]
    return found


def _joined_checks_lines(exposes: Sequence[Any]) -> List[str]:
    """What a person should know of the joined-row statistics `verify` compares, and of those it does not."""
    from flux_engine.seam.coverage import printable

    lines = []
    drawn = [
        f"{printable(expose.expose_id)} (over relationship {printable(str(entry['relationship']))})"
        for expose in exposes
        for entry in expose.joined
        if "expressions" in entry
    ]
    if drawn:
        noun = "a histogram" if len(drawn) == 1 else "histograms"
        lines.append(
            f"checks: `verify` compares {noun} of {', '.join(drawn)} with the profile's, and that "
            "check can fail. A run draws one difference or ratio for every parent alike and cuts it to the "
            "rule's bounds, so where it is commonly a large share of the parent's value the histogram "
            "moves, most visibly on a large table. So it does where many rows violate the rule or are not "
            "covered by it. If it does not matter to your use, raise the entry's `max` under "
            "`fidelity.relationships` and run again"
        )
    left_out = [
        f"  - {printable(expose.expose_id)}: {printable(name)}: {printable(why)}"
        for expose in exposes
        for name, why in expose.joined_left_out
    ]
    if left_out:
        noun = "statistic" if len(left_out) == 1 else "statistics"
        lines.append(
            f"checks: left out {len(left_out)} joined-row {noun} the bundle was written from, which "
            "`verify` does not compare the run with:"
        )
        lines += left_out
    return lines


def _described(
    directory: str,
    bundle: Any,
    names: Tuple[str, ...],
    contract: str,
    profile: str,
    request: Optional[Path] = None,
) -> StageResult:
    """What ``init`` says of a bundle it wrote into *directory*: files, columns, ledger, next step."""
    from flux_engine.seam.coverage import printable

    width = max(len(printable(name)) for name in names)
    purposes = {entry.name: entry.purpose for entry in bundle.files}
    with_overlay = f" with the overlay {bundle.overlay.name}" if bundle.overlay is not None else ""
    lines = [
        f"created {printable(directory)} from {printable(Path(contract).name)} and "
        f"{printable(Path(profile).name)}{with_overlay} "
        f"({len(names)} files):",
        "",
    ]
    lines += [f"  {printable(name):<{width}}  {purposes.get(name, '')}".rstrip() for name in names]
    exposes: List[Dict[str, Any]] = []
    assumptions: List[Tuple[str, str]] = []
    nothing_to_verify: List[str] = []
    carried: List[str] = []
    left_out: List[Tuple[str, str]] = []
    for expose in bundle.exposes:
        if expose.skipped is not None:
            lines += ["", f"{printable(expose.expose_id)}: not written -- {expose.skipped}"]
            exposes.append({"exposeId": expose.expose_id, "skipped": expose.skipped})
            continue
        if expose.reference:
            lines += [
                "",
                f"{printable(expose.expose_id)}: released whole, {expose.rows} published rows "
                "(reference: true)",
            ]
            exposes.append({"exposeId": expose.expose_id, "reference": True, "rows": expose.rows})
            continue
        shown = [printable(column.name) for column in expose.columns]
        column_width = max((len(name) for name in shown), default=0)
        lines += [
            "",
            f"{printable(expose.expose_id)}: {expose.rows} rows, {len(expose.columns)} columns",
        ]
        lines += [
            f"  {name:<{column_width}}  {column.how}".rstrip()
            for name, column in zip(shown, expose.columns, strict=True)
        ]
        if expose.copula is not None:
            lines += [f"  copula: {printable(sentence)}" for sentence in expose.copula.notes]
        assumptions += expose.assumptions
        if not expose.properties and not expose.joined:
            (carried if expose.carries else nothing_to_verify).append(printable(expose.expose_id))
        left_out += [
            (printable(expose.expose_id), _left_out_name(prop)) for prop in expose.left_out
        ]
        exposes.append(
            {
                "exposeId": expose.expose_id,
                "rows": expose.rows,
                "columns": [{"name": column.name, "how": column.how} for column in expose.columns],
                "properties": [dict(prop.document) for prop in expose.properties],
                "leftOut": [
                    {"property": dict(prop.document), "reason": _LEFT_OUT_REASON}
                    for prop in expose.left_out
                ],
                "assumptions": [
                    {"subject": subject, "assumption": sentence}
                    for subject, sentence in expose.assumptions
                ],
                **_joined_checks_document(expose),
                **(
                    {
                        "copula": {
                            "columns": list(expose.copula.columns),
                            "measure": expose.copula.measure or None,
                            "notes": list(expose.copula.notes),
                        }
                    }
                    if expose.copula is not None
                    else {}
                ),
            }
        )
    assumptions += list(bundle.notes)
    tier = _tier_report(profile)
    lines += [""] + _tier_lines(tier) + _ledger_lines(bundle, request)
    lines += [_parameters_line(dict(bundle.counts))]
    lines += _dates_pointer(bundle)
    lines += _consumer_report_lines(bundle)
    if assumptions:
        lines.append(
            "assumed (the register gives each assumed number its reason; replace what you "
            "know better):"
        )
        lines += [
            f"  - {subjects}: {printable(sentence)}" for subjects, sentence in _grouped(assumptions)
        ]
    if left_out:
        gone = ", ".join(f"{name} ({table})" for table, name in left_out)
        noun = "property" if len(left_out) == 1 else "properties"
        lines.append(
            f"checks: left out {len(left_out)} {noun}, which the profile has no statistic to "
            f"compare with (FLX-5037): {gone}; the fidelity block lists no such property, "
            "and a profile that carries the statistic lets you declare it"
        )
    lines += _joined_checks_lines(bundle.exposes)
    if nothing_to_verify:
        tables = ", ".join(nothing_to_verify)
        noun, has = ("table", "has") if len(nothing_to_verify) == 1 else ("tables", "have")
        lines.append(
            f"checks: {noun} {tables} {has} nothing to verify: the profile publishes no statistic "
            "a property of it could be scored against, so its fidelity block lists no property "
            "and `verify --profile` reports it as not scored"
        )
    if carried:
        tables = ", ".join(carried)
        noun, has = ("table", "has") if len(carried) == 1 else ("tables", "have")
        lines.append(
            f"checks: {noun} {tables} {has} nothing to verify against the profile: every column "
            "it could score holds the values of the history it is projected from, which the "
            "projection's own checks hold it to, so its fidelity block lists no property"
        )
    grade, below = _grade_shortfalls(contract, profile, bundle)
    overstated = _privacy_overstated(profile)
    if overstated is not None:
        lines += [""] + _privacy_lines(overstated)
    steps = [] if below else _next_run(directory, profile)
    if below:
        # `plan` refuses this bundle (FLX-4005), so no run command is offered for it.
        floor_columns = ", ".join(
            f"{printable(short_expose)}.{printable(short_column)} is {short_label} (needs {short_minimum} or stronger)"
            for short_expose, short_column, short_label, short_minimum in below[:5]
        )
        more = f", and {len(below) - 5} more" if len(below) > 5 else ""
        lines += [
            "",
            f"grade: this profile gives the run {grade}, below what a column's sensitivity sets: "
            f"{floor_columns}{more}. `plan` refuses the bundle (FLX-4005) until the profile releases "
            "every statistic it publishes under noise (docs/spec/PROFILE-SPEC.md section 3a), "
            "or the label is corrected; no run command is suggested",
        ]
    else:
        lines += ["", "next:"] + [f"  {step}" for step in steps]
    return StageResult(
        stage="init",
        exit_code=0,
        _artifacts={
            "directory": directory,
            "files": list(names),
            "next": steps,
            "grade": {
                "grade": grade,
                "belowMinimum": [
                    {
                        "exposeId": short_expose,
                        "column": short_column,
                        "sensitivity": short_label,
                        "minimum": short_minimum,
                    }
                    for short_expose, short_column, short_label, short_minimum in below
                ],
            },
            **({"privacyLoss": overstated} if overstated is not None else {}),
            **({"confidentiality": tier} if tier is not None else {}),
            "simulationId": bundle.simulation_id,
            "profileDigest": bundle.profile_digest,
            **({"historyFile": bundle.history_file} if bundle.history_file is not None else {}),
            **({"assumptionsRequest": str(request)} if request is not None else {}),
            **(
                {"overlay": {"name": bundle.overlay.name, "digest": bundle.overlay.digest.value}}
                if bundle.overlay is not None
                else {}
            ),
            "parameters": {"declared": sum(bundle.counts.values()), "counts": dict(bundle.counts)},
            "exposes": exposes,
            "notes": [
                {"subject": subject, "assumption": sentence} for subject, sentence in bundle.notes
            ],
            "ledger": {
                "counts": bundle.ledger.counts(),
                "statistics": [entry.as_document() for entry in bundle.ledger],
                # What an owner can leave out: the register's list, an entry whose members are
                # all unused named whole (the statistics above name each member on its own).
                "unused": [
                    {"pointer": entry.pointer, "definition": entry.definition, "reason": entry.note}
                    for entry in bundle.ledger.unused_entries()
                ],
                "replacedBy": [
                    {"pointer": pointer, "definition": definition, "assumptions": count}
                    for pointer, definition, count in bundle.ledger.replacements
                ],
            },
            "gaps": [{"pointer": gap.pointer, "reason": gap.reason} for gap in bundle.gaps],
            **_consumer_report_document(bundle),
        },
        stdout="\n".join(lines),
    )
