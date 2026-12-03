# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The agentic tier's two ports -- both propose-only.

ADR-0004 fixes the division of labour: "a skill proposes content within
bounds the kernel already enforces, it never resolves world state." The
deterministic kernel plays the resolving role a generative agent framework
would hand to a language model. That is why both ports here return a
*proposal*: nothing on this surface can write a fact into the world, and
so nothing on it can move a run's outcome except through a kernel decision
that was going to be made anyway.

The other half of ADR-0004 is replay. Every call is keyed by the seed path,
the model pin, the prompt digest, and the policy digest, so a second run
over the same bundle reaches the same content from cache without calling
out again. :class:`SkillInvocation` carries exactly that key, which is why
it carries no free-form request field.

Nothing in the core distribution imports this module's implementations;
the agentic tier ships separately and can be uninstalled without touching
anything else.

The same module owns what the core needs to know about that distribution: the
three refusals its commands share (``FLX-4105`` to ``FLX-4107``) and
:func:`load_agentic_distribution`, the one place the core imports it. The
package imports the core, never the other way round, so the codes live here
and the package raises them.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
import sysconfig
from dataclasses import dataclass
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Optional, Protocol, Tuple, runtime_checkable

from flux_engine.core.errors import ErrorCode, FluxError, register

if TYPE_CHECKING:
    from flux_engine.api.digests import DigestRef

#: Only the four ports are the public surface (``flux_engine.api`` re-exports them). The codes,
#: the install step and the loader below are the core's own business with the distribution:
#: the CLI and the package import them from this module by name.
__all__ = ["ModelPort", "SkillInvocation", "SkillProposal", "SkillRunner"]

FLX_4105: ErrorCode = register(
    "FLX-4105",
    "a command needs the flux-engine-agentic distribution, which is not installed or was refused",
    "Commands that reach a language model or its files, such as `fluxsim models`, are planned "
    "and in no release. Their work is planned for the flux-engine-agentic distribution, which "
    "is not published and which the core loads only when one of them runs. The "
    "distribution must be installed in this environment, not as an editable install, and the "
    "module's file must lie under the environment's purelib or platlib directory and be listed "
    "in the distribution's RECORD, so a directory of the same name on the current directory or "
    "on PYTHONPATH is never imported. The message says which of these failed. To try it, "
    "install it from a checkout of the repository, into the "
    "environment that runs fluxsim, with `pip install ./packages/flux-engine-agentic`. Nothing "
    "was imported from the refused copy. Every other command works without the distribution.",
)

FLX_4106: ErrorCode = register(
    "FLX-4106",
    "a model server endpoint is not a literal loopback address",
    "An endpoint is `http://`, then the literal address `127.0.0.1` or `[::1]`, then a port "
    "from 1 to 65535, and optionally a final `/`. A host name, `localhost` included, is "
    "refused, so name resolution cannot move the endpoint off this machine. So are user "
    "information, a zone id, an IPv4-mapped form such as `[::ffff:127.0.0.1]`, any other "
    "address, `https://`, a path, a query, a fragment, a missing port, and a port written "
    "with a sign, spaces, leading zeros or digits that are not ASCII. There is no setting "
    "that allows another address. Nothing was sent.",
)

FLX_4107: ErrorCode = register(
    "FLX-4107",
    "the model probe's port list is not valid",
    "The probe list is set by `--port` (repeatable) or by the environment variable "
    "FLUX_MODEL_PROBE_PORTS, a comma-separated list of port numbers. Each is plain ASCII "
    "digits from 1 to 65535, with no sign, no spaces and no leading zeros, and a list holds "
    "no empty item. `--port` wins over the variable. Nothing was sent.",
)

#: The step the refusal of :func:`load_agentic_distribution` ends with. The distribution is not
#: published yet, so the step builds it from a checkout of the repository.
INSTALL_STEP = "pip install ./packages/flux-engine-agentic"

#: The sentence the refusal carries before the step.
INSTALL_ADVICE = (
    "flux-engine-agentic is not published yet; install it from a checkout of the repository, "
    "into the environment that runs fluxsim, with: "
)

#: The entry point group and name through which a distribution declares that it provides the
#: model-assisted mode itself, and not only a module of the right name.
MODE_ENTRY_POINT_GROUP = "flux_engine.agentic"
MODE_ENTRY_POINT_NAME = "skill-runner"

#: The distribution that provides ``flux_engine_agentic``.
AGENTIC_DISTRIBUTION = "flux-engine-agentic"


@dataclass(frozen=True)
class SkillInvocation:
    """One call, addressed by everything that makes it reproducible.

    Attributes
    ----------
    skill_name
        The skill attached to the kind.
    seed_path
        The canonical seed-tree path for this call (KERNEL-SPEC section 3's
        ``("sim", sim_id, "agentic", skill_name, "subject", ordinal,
        call_ordinal)``). Derivation is by path, never by call order.
    subject_ordinal, call_ordinal
        Position within that path, carried separately so a runner can log
        and budget per subject without re-parsing the path.
    prompt_digest
        The rendered request, digested.
    policy_digest
        The governing policy, digested. A policy change changes the key and
        therefore invalidates the cached content -- it cannot silently
        reuse content produced under the old policy.
    token_budget
        The hard cap for this call. A runner that would exceed it declines
        the call rather than truncating it.
    """

    skill_name: str
    seed_path: tuple[str, ...]
    subject_ordinal: int
    call_ordinal: int
    prompt_digest: "DigestRef"
    policy_digest: "DigestRef"
    token_budget: int


@dataclass(frozen=True)
class SkillProposal:
    """Content offered to the kernel, which decides what to do with it.

    Attributes
    ----------
    content
        The proposed text. It is an input to a kernel decision, never a
        world state change.
    model_id
        The pinned model identity the content came from.
    tokens_used
        Charged against :attr:`SkillInvocation.token_budget`.
    replayed
        True when the content came from the replay cache rather than a
        fresh call. Recorded, because "the same answer" and "the same
        answer again without asking" are different facts about a run.
    content_digest
        The proposal, digested, so the run's trace can bind to it without
        carrying the text.
    """

    content: str
    model_id: str
    tokens_used: int
    replayed: bool
    content_digest: "DigestRef"


@runtime_checkable
class ModelPort(Protocol):
    """The one place a language model can be reached. Propose-only.

    An implementation may only return content. It has no path to the
    scheduler, the trace, or any emitted row, so no choice it makes can
    become a fact about the world without a kernel decision in between.
    """

    model_id: str

    def propose(self, invocation: SkillInvocation) -> SkillProposal:
        """Return content for *invocation*, within its token budget."""


@runtime_checkable
class SkillRunner(Protocol):
    """Runs a skill through a :class:`ModelPort`, under budget and replay.

    The runner owns the cache lookup, the budget accounting, and the
    refusal when either fails. It is also propose-only: its return value is
    a proposal, and the kernel remains the only thing that resolves state.

    **Reserved** (:data:`flux_engine.api.RESERVED_PORTS`): this build ships
    no implementation of this shape and no parameter through which a
    consumer could inject one. :class:`AIGate.invoke
    <flux_engine.governance.gate.AIGate>` reaches the model port directly.
    """

    def run(self, invocation: SkillInvocation, model: ModelPort) -> SkillProposal:
        """Return the proposal for *invocation*, from cache when the key matches."""

    def budget_remaining(self, skill_name: str) -> int:
        """Tokens still available to *skill_name* under the governing policy."""


def _install_directories() -> list[Path]:
    """The environment's ``purelib`` and ``platlib`` directories, resolved, without repeats."""
    from flux_engine.generators.registry import _resolved

    found: list[Path] = []
    for key in ("purelib", "platlib"):
        resolved = _resolved(sysconfig.get_paths()[key])
        if resolved is not None and resolved not in found:
            found.append(resolved)
    return found


def _agentic_problem() -> Optional[str]:
    """Why ``flux_engine_agentic`` may not be imported, or ``None`` when it may."""
    return _checked_agentic_spec()[0]


def _checked_agentic_spec() -> Tuple[Optional[str], Optional[ModuleSpec]]:
    """Why ``flux_engine_agentic`` may not be imported and ``None``, or ``None`` and its spec.

    Nothing is imported: the distribution is read from its metadata and the module is located
    with :func:`importlib.util.find_spec`, which for a top-level name executes nothing. The
    spec returned is the one every check was made on, so the caller runs it and never looks
    the name up again.
    """
    from importlib import metadata

    from flux_engine.generators.registry import (
        _is_editable,
        _metadata_directory,
        _record_of,
        _resolved,
        _under,
        _Unreadable,
    )
    from flux_engine.governance.skills import AGENTIC_EXTENSION_MODULE

    try:
        dist = metadata.distribution(AGENTIC_DISTRIBUTION)
    except metadata.PackageNotFoundError:
        return f"the distribution {AGENTIC_DISTRIBUTION} is not installed", None
    if _is_editable(dist):
        return f"the distribution {AGENTIC_DISTRIBUTION} is an editable install", None
    directories = _install_directories()
    metadata_directory = _metadata_directory(dist)
    if metadata_directory is None or metadata_directory.parent not in directories:
        return (
            f"the metadata of {AGENTIC_DISTRIBUTION} was found outside this environment's "
            "installation directories"
        ), None
    try:
        spec = importlib.util.find_spec(AGENTIC_EXTENSION_MODULE)
    except (ImportError, ValueError):
        spec = None
    origin = _resolved(spec.origin) if spec is not None and spec.origin else None
    if origin is None or not spec or not spec.has_location or spec.loader is None:
        return f"the module {AGENTIC_EXTENSION_MODULE} has no file to check", None
    if not any(_under(origin, directory) for directory in directories):
        return (
            f"the module {AGENTIC_EXTENSION_MODULE} was found outside this environment's "
            "installation directories, not in the installed distribution"
        ), None
    try:
        listed = _record_of(dist, metadata_directory.parent)
    except _Unreadable:
        return f"the RECORD of {AGENTIC_DISTRIBUTION} cannot be read", None
    if origin not in listed:
        return (
            f"the file of the module {AGENTIC_EXTENSION_MODULE} is not listed in the RECORD "
            f"of {AGENTIC_DISTRIBUTION}"
        ), None
    return None, spec


def load_agentic_distribution() -> ModuleType:
    """Import and return ``flux_engine_agentic``, after checking where it comes from.

    The checks are ADR 0032 section 3's, applied to a distribution the person installed
    rather than to a plugin they named: the distribution exists and is not an editable
    install, and the module's file lies under the environment's ``purelib`` or ``platlib``
    and is listed in the distribution's ``RECORD``. A directory of the same name on the
    current directory or on ``PYTHONPATH`` fails the second, because ``find_spec`` finds
    what an import would. Otherwise it raises :class:`~flux_engine.core.errors.FluxError`
    ``FLX-4105`` naming the failed check and the install step, and imports nothing.

    Called only when a command that needs the distribution runs, never on ``--help``.
    """
    problem, spec = _checked_agentic_spec()
    if problem is not None or spec is None or spec.loader is None:
        raise FluxError(
            FLX_4105,
            f"{problem}; {INSTALL_ADVICE}{INSTALL_STEP}",
        )
    # Run the spec the checks were made on. Importing the name again would search the path a
    # second time, and a copy that appeared in between would be the one imported.
    loaded = sys.modules.get(spec.name)
    if loaded is not None and getattr(loaded.__spec__, "origin", None) == spec.origin:
        return loaded
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(spec.name, None)
        raise
    return module


def agentic_mode_available() -> bool:
    """Whether the model-assisted mode can run: a checked distribution that declares it.

    True only when the distribution passes every check :func:`load_agentic_distribution` makes
    (installed, not editable, its module under the environment's install directories and
    listed in its ``RECORD``) and declares an entry point named ``skill-runner`` in the group
    ``flux_engine.agentic``. The entry point is read from the distribution's metadata and is
    never imported. A module of the right name that nothing installed, such as an empty
    package on ``PYTHONPATH`` or in the current directory, is not the mode; nor is the
    distribution while it declares no runner. Imports nothing of the distribution.
    """
    from importlib import metadata

    from flux_engine.generators.registry import _ENTRY_POINTS_UNREADABLE

    if _agentic_problem() is not None:
        return False
    try:
        dist = metadata.distribution(AGENTIC_DISTRIBUTION)
        return any(
            point.group == MODE_ENTRY_POINT_GROUP and point.name == MODE_ENTRY_POINT_NAME
            for point in dist.entry_points
        )
    except (metadata.PackageNotFoundError, *_ENTRY_POINTS_UNREADABLE):
        return False
