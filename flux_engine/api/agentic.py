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
refusals its commands share (``FLX-4105`` to ``FLX-4109`` and ``FLX-4111`` to ``FLX-4124``),
:func:`schema_error_messages`, which validates a document for it, :func:`ed25519_verifies`, which
checks a signature for it, and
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
from typing import (
    TYPE_CHECKING,
    Any,
    List,
    Mapping,
    Optional,
    Protocol,
    Sequence,
    Tuple,
    runtime_checkable,
)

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

FLX_4108: ErrorCode = register(
    "FLX-4108",
    "a model lock is not valid",
    "A model lock is a JSON document that holds the model files a person pins, and its reader "
    "refuses one that cannot be read or does not follow the format: a file over 16 MiB, text "
    "that is not JSON, a repeated key, `NaN` or `Infinity`, a number written with a fraction or "
    "an exponent (a `size` is a plain integer), a member the schema does not allow, names or "
    "paths that are repeated or not in code point order, a path named twice in the lock or two "
    "that differ only in letter case, and a `trainedOnRecords` that is not `false`, which is "
    "refused by name because a model declared as trained or tuned on the records is not one "
    "the engine may use. The message names the model and the member. Nothing was read from the "
    "files the lock names and nothing was fetched. Reading a lock is planned groundwork for the "
    "model-assisted mode, which is in no release, as are the commands `fluxsim models lock` and "
    "`fluxsim models check`.",
)

FLX_4109: ErrorCode = register(
    "FLX-4109",
    "a file a model lock names does not match the lock or cannot be read safely",
    "Before a locked model is used, each file the lock names is opened below the lock's "
    "directory without following a link at any step of its path, and refused when it is "
    "missing, is a link or a directory or not a regular file, lies outside the directory, "
    "has a size other than the lock's, grows while it is read, or has a sha256 other than the "
    "lock's. An entry whose stated digest differs from the sha256 of the canonical form of its "
    "`files` is refused the same way. The message names the model and the path. The check "
    "shows which files are on disk, not which weights a running server loaded, and it never "
    "fetches anything to repair itself. It is planned groundwork for the model-assisted mode, "
    "which is in no release, as are the commands `fluxsim models lock` and "
    "`fluxsim models check`.",
)

FLX_4111: ErrorCode = register(
    "FLX-4111",
    "a model named as local/<name>@<digest> is not in the model lock",
    "A model is named `local/<name>@<digest>`. It is refused when the text is not of that "
    "form, when the lock holds no model of that name, or when the digest is not the one of that "
    "entry. A model a server reports under the same name tells nothing about the weights it "
    "runs, so a model is used only through the lock. The message names what was asked for. "
    "This is planned groundwork for the model-assisted mode, which is in no release, as is the "
    "command `fluxsim models check`.",
)

FLX_4112: ErrorCode = register(
    "FLX-4112",
    "the input of fluxsim models lock is refused",
    "The planned command `fluxsim models lock` hashes the files it is given and writes a model "
    "lock entry for them, and refuses before it writes anything when a file lies outside the "
    "lock's directory, when an argument holds a byte that is not valid text, when the format "
    "cannot be "
    "inferred (only one `.gguf` file infers `gguf`; otherwise `--format` is needed), when a "
    "declaration it cannot know is missing, among them `--not-trained-on-records`, which is "
    "the owner's declaration that the model was not trained or tuned on the records, when the "
    "licence terms and their identifier or address do not agree (`open` needs one of Apache-2.0, "
    "MIT, BSD-2-Clause, BSD-3-Clause or ISC, `custom` needs the address of the terms), when "
    "the name is already in the lock and `--replace` is not given, or when the lock that would "
    "result is not valid or cannot be written (a file that cannot be read as a regular file "
    "below the lock's directory is `FLX-4109`). The command is planned and in no release. "
    "Nothing was written.",
)

FLX_4113: ErrorCode = register(
    "FLX-4113",
    "a model's signature cannot be checked, or does not verify",
    "A model lock entry may name a model-signing bundle, and `fluxsim models check "
    "--verify-signatures` checks it offline, with the public key (`--signature-key`) or the "
    "certificate (`--signature-certificate`, with `--certificate-chain` for its chain) the person "
    "gives and never with Sigstore's keyless method, a transparency log or the network. It is "
    "refused, never passed, when the check cannot run or fails: the optional `model-signing` "
    "library is not installed (the message gives the step that installs it), no key or "
    "certificate was given, or both were, or the one given is not the lock's `method` for that "
    "model; the bundle is missing, is a link or is not a regular file; the files the lock names "
    "do not verify under the signature; the model's directory holds a file the lock does not "
    "name, or the bundle itself, so that a signature could cover files the lock does not pin; or "
    "the signature covers files other than the ones the entry names. Only bundles that are "
    "file-serialized with sha256 are accepted, and each signed file's sha256 must equal the "
    "sha256 the lock pins for it, the signed set being equal to the entry's files, so a "
    "signature is bound to the pinned bytes. The message names the model. A signature shows who signed the bytes the lock pins, not that the model is sound. "
    "This is planned groundwork for the model-assisted mode, which is in no release, as is the "
    "command `fluxsim models check`. Nothing was fetched.",
)

FLX_4114: ErrorCode = register(
    "FLX-4114",
    "an owner's training claim is refused",
    "The owner's training claim is a signed statement that the models it names were not trained "
    "or tuned on the records a profile was made from. `fluxsim models claim` writes one and "
    "`fluxsim models check --claim` checks one, offline, against the ed25519 public keys the "
    "person gives. It is refused when it cannot be read safely or is over its size cap; when its "
    "envelope is not valid or its `payloadType`, `_type` or `predicateType` is not the one "
    "defined; when no signature verifies under a trusted key; when its payload repeats a key, "
    "holds `NaN` or a number with a fraction, or does not follow the schema; when "
    "`trainedOnRecords` is not `false`; when a subject is not a model of the lock with that "
    "digest; or, when writing, when a model is not in the lock, the time is not RFC 3339 UTC to "
    "the second, or the owner or the records text is empty. A signature shows who made the "
    "claim, not that it is true: it can be checked only against a published training data list. "
    "The command is planned and in no release. Nothing was written when it was refused.",
)

FLX_4115: ErrorCode = register(
    "FLX-4115",
    "an offline kit cannot be built from what was given",
    "The planned command `fluxsim offline-kit build` makes a directory that carries wheels, and "
    "the model and server files a model lock names, to a machine with no network. It refuses, "
    "and leaves no directory behind, when the output already exists; when the Python version or "
    "the platform is not one pip download takes; when a requirements line is not "
    "`NAME==VERSION --hash=sha256:HEX` (a line without a pin or a hash, an option, an "
    "environment marker, an extra and a name given twice are refused, and a hash is never "
    "taken from what was downloaded); when `flux-sim-engine` or `flux-engine-agentic` is not "
    "in the file; when pip fails or times out; when a downloaded wheel is not one the file "
    "pins, or has a sha256 the file does not give, or a pinned wheel was not downloaded; when a "
    "file the lock names is not under `models/`, `runtime/` or `signatures/`, cannot be read as "
    "a regular file below the lock's directory through no symbolic link or junction, or has a size or sha256 other "
    "than the lock's; or when the manifest that would result does not follow its schema. The "
    "message names the line, the wheel or the path. No model and no server is downloaded. The "
    "command is planned and in no release.",
)

FLX_4116: ErrorCode = register(
    "FLX-4116",
    "an offline kit fails a check",
    "A kit is checked before anything is installed from it, by `verify_kit.py`, which the kit "
    "carries and which needs only Python's standard library, and again by `fluxsim offline-kit "
    "verify` with the installed engine. A kit fails when `KIT.json` cannot be read, repeats a "
    "key or does not follow its format; when a path breaks the path rule or its role's place, "
    "is out of code point order, is repeated, differs from another only in letter case or "
    "would leave the kit; when a listed file is missing, is not a regular file, is reached "
    "through a link, or has a size or sha256 other than the manifest's; when the kit holds a "
    "file the manifest does not list, a directory that holds no listed file, or a symbolic link or junction; when a wheel is not named in "
    "`wheelhouse/requirements.txt` with its hash, or a requirement has no wheel; or when a file "
    "the model lock names is not listed with the lock's sha256. A failed model lock is the "
    "lock's own refusal, `FLX-4108` or `FLX-4109`. Every failure is printed by path and nothing "
    "is repaired or fetched. The command is planned and in no release.",
)

FLX_4117: ErrorCode = register(
    "FLX-4117",
    "a model server does not honour the response schema it was sent",
    "Before a model-assisted clone asks a server anything, the client sends it two fixed "
    "requests, each with a JSON Schema in `response_format` and a prompt that asks for plain "
    "prose. A server that holds the model to the schema can answer only with a document that "
    "matches it. The server is refused when a request gets no answer (a timeout, an error "
    "status, a redirect, a reply cut short, unframed or over 16 MiB, or no connection), when "
    "the reply is not one readable chat completion, when the answer is prose, sits in a code "
    "fence or is not one whole JSON document, when it is JSON that breaks the schema, or when "
    "the two answers name different models. Some servers accept the field and ignore it, and a "
    "server's `strict` flag is never trusted. The message names the case that failed and what "
    "came back, without quoting the answer. The check is of an honest server and not a "
    "defence: a process that holds the port can pass it, which is the loopback trust "
    "assumption, and every later answer still goes through the engine's own checks. It calls "
    "the model twice, and a server that has not loaded its model yet may need up to two "
    "minutes for each call. Nothing the server said is kept but the model name it reported. "
    "The model-assisted mode is planned and in no release.",
)

FLX_4118: ErrorCode = register(
    "FLX-4118",
    "a model call is refused before it is sent",
    "The client refuses a call without opening a connection when the request is not one it may "
    "send: the model name is empty, not printable ASCII or over 512 characters; a message is "
    "not text; the schema's name is not 1 to 64 letters, digits, underscores or hyphens; the "
    "schema is not an object schema, nests deeper than 8 levels, or uses more than objects, "
    "strings, integers, enums and required fields (every node needs a `type`, an object lists "
    "its `properties` and sets `additionalProperties` to false, an array, a `$ref`, `oneOf`, a "
    "`pattern` or a `format` is refused, and so is a schema no answer could satisfy, such as a "
    "`required` name the object does not list, a repeated enum value, an integer enum value "
    "outside the `minimum` and `maximum`, or a `minimum` above the `maximum`; its integers are "
    "whole numbers within 2^53, and a `title` or `description` is text of at most 1000 "
    "characters); the token budget is not a whole number from 1 to 65536; the seed is not a "
    "whole number from 0 to 2147483647; the request holds what JSON cannot carry or is over "
    "1 MiB; the request's bytes do not hash to the prompt digest the call names; or the "
    "deadline is not a number of seconds above 0 and at most 3600. A client is refused when its "
    "reply cap is not from 1 byte to 16 MiB, or its API key is empty, over 4096 characters, or "
    "holds a space or a character that is not printable ASCII. The message never quotes the "
    "key. Nothing was sent. The model-assisted mode is planned and in no release.",
)

FLX_4119: ErrorCode = register(
    "FLX-4119",
    "a clone's outcome store or its index is not valid, or refuses a write",
    "A model-assisted clone keeps every model call's outcome in `outcomes/`, an artefact store, "
    "and maps each call's key to its outcome in `outcomes.ndjson`. The index is refused when it "
    "cannot be read as a regular file, is over 64 MiB, holds a line over 8 KiB, a line that is "
    "not canonical JSON of the format's closed members, a repeated key, a number that is not "
    "a whole number, a digest that is not sha256: and 64 lowercase hex digits, a key whose "
    "digest differs from the one the line states, or a last line that reads whole but lacks its "
    "line feed (a part of a line a crash left is cut by the writer instead). A write is refused "
    "when the key already has an outcome, because nothing is asked twice, when the outcome is "
    "over 16 MiB, or when the index would pass its cap. A blob that fails the store's size or "
    "digest check is the store's own refusal. The message names the check and quotes nothing "
    "a model server said. Nothing was changed when a write was refused. "
    "The model-assisted mode is planned and in no release.",
)

FLX_4120: ErrorCode = register(
    "FLX-4120",
    "a replay or a resume holds no outcome that matches a call, or one that does not match",
    "A model-assisted clone never asks a model again: a replay, a resume and a regeneration read "
    "the outcomes the clone recorded. They are refused when the outcome index holds another number "
    "of outcomes for the calls due by a tick than the clone's skills make, when a call due at a "
    "tick has no stored outcome under its key, when the stored outcome and the budget disagree "
    "about whether the call was allowed or state another token budget than the call's, when a "
    "committed leaf binds a call the index does not hold as bound, or when an outcome in the "
    "index belongs to no skill of the clone. A message about one call names its tick and skill. "
    "Nothing was sent to a model. The model-assisted mode is planned and in no release.",
)

FLX_4121: ErrorCode = register(
    "FLX-4121",
    "a skill call is refused before a request is built",
    "The skill runner refuses a call, and sends and records nothing, when the call is not one it "
    "may make: its seed path is not 1 to 16 parts of text and whole numbers, its model pin is not "
    "a name of the model lock, its calls in one cadence are not in canonical order or repeat an "
    "ordinal, its token budget is not a whole number from 1 to 65536, or its policy digest is "
    "not a digest. A call the window budget refuses is not this error: it is recorded as an "
    "outcome and changes nothing for the cadence. "
    "The model-assisted mode is planned and in no release.",
)

FLX_4122: ErrorCode = register(
    "FLX-4122",
    "a clone that asks a model is refused by a command that does not read its outcomes yet",
    "A model-assisted clone keeps the outcome of every model call in `outcomes/` and "
    "`outcomes.ndjson`, and each of its tick leaves binds the calls due at the tick. "
    "`fluxsim clone verify`, `clone export` and `clone fork` regenerate a clone from its bundle "
    "and do not read those outcomes yet, so they refuse such a clone rather than report the "
    "leaves they regenerate as different from the stored ones. `fluxsim clone step` and `clone "
    "resume` hold no skills yet, and refuse it rather than make ticks that bind no calls. A clone is "
    "taken to ask a model when its directory holds the outcome store or its index, or when its first "
    "tick leaf holds `calls`. No tick was made and no entry was added. The model-assisted mode is planned and in no release.",
)

FLX_4123: ErrorCode = register(
    "FLX-4123",
    "the entries log of a model-assisted clone does not hold what its stored outcomes yield",
    "A model's proposals reach the entries log through the kernel, which judges each exactly as "
    "it judges a person's and writes the entry it accepts before any row of the tick is made. A "
    "resume, a regeneration or a replay reads the stored outcomes again and judges the same "
    "proposals against the same law; it is refused when a proposal yields an entry the log does "
    "not hold at that place, when the log holds an entry of a model at a tick that the "
    "stored outcomes do not yield, or when a replay or a committed tick made again, which write "
    "nothing, would have to write one. The message then names the tick and the entry's place in "
    "the log and gives the digest of the entry the log holds, of the one the outcomes yield, or "
    "of both. `clone resume --from genesis` is refused with it too, naming the two ticks, when a "
    "person's entry follows a model's that no committed tick binds, since cutting the first would "
    "renumber the second. "
    "No entry was added to the log. The model-assisted mode is planned and in no release.",
)

FLX_4124: ErrorCode = register(
    "FLX-4124",
    "a folder of a clone's outcomes cannot be written, or does not hold what it says",
    "`export_outcomes` writes the outcomes of a model-assisted clone to a new folder and "
    "`import_outcomes` checks such a folder and copies it, so that the clone is replayed on another "
    "machine (docs/spec/OUTCOMES-FOLDER-SPEC.md). An import is refused when a file is missing, "
    "changed, over its cap, a link, or not one the format has; when the leaves do not hash to the "
    "head the caller asserts, which has to come from a channel the caller trusts; when the outcomes "
    "are not exactly the ones the leaves bind, in their order; when a reply does not hold the model "
    "name or token count its line states; or when the entries are not the ones the leaves bind. The "
    "message names the tick and the skill where there is one. An export is refused when the clone "
    "asks no model or has made no tick, and when the clone itself fails one of these checks. Both "
    "refuse a target that exists. Nothing is left at the target when either is refused. "
    "The model-assisted mode is planned and in no release.",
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
    The model-assisted mode's runner in ``flux-engine-agentic`` is not of
    this shape: :meth:`run` returns a text :class:`SkillProposal`, which
    cannot carry the bytes a server returned or the typed record of a call
    that got no answer. A port of the right shape is a later change of this
    API.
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


def schema_error_messages(document: object, schema: Mapping[str, Any]) -> List[str]:
    """The messages of every way *document* breaks *schema* (JSON Schema 2020-12), one per error.

    Each is ``<json pointer>: <message>``, in the order of the pointers, so that a caller names
    where the document breaks. An empty list means the document conforms. ``jsonschema`` is
    imported here and nowhere in the module's scope: the distribution this module serves
    imports the standard library and the engine only, so the engine validates for it.
    """
    from jsonschema import Draft202012Validator

    validator = Draft202012Validator(dict(schema))
    found = sorted(validator.iter_errors(document), key=lambda error: list(map(str, error.path)))
    return [
        f"{''.join('/' + str(part) for part in error.absolute_path) or '/'}: {error.message}"
        for error in found
    ]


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


def ed25519_verifies(public_keys: "Sequence[bytes]", signature: bytes, payload: bytes) -> bool:
    """Whether *signature* is an ed25519 signature of *payload* under one of *public_keys*.

    Each key is 32 raw bytes; a key of another length never verifies. ``cryptography`` is
    imported here and nowhere in the module's scope, for the same reason as
    :func:`schema_error_messages`: the distribution this module serves imports the standard
    library and the engine only, so the engine checks the signature for it.
    """
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    for key in public_keys:
        if len(key) != 32:
            continue
        try:
            Ed25519PublicKey.from_public_bytes(bytes(key)).verify(signature, payload)
        except InvalidSignature:
            continue
        return True
    return False
