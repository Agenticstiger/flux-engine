# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Move a clone's recorded outcomes to another machine, to replay the clone there (ADR 0044 section 5).

:func:`export_outcomes` writes a new folder from a model-assisted clone and :func:`import_outcomes`
checks such a folder and copies it. A replay reads the copy with no model and no network. The format
is ``docs/spec/OUTCOMES-FOLDER-SPEC.md``::

    OUTCOMES.json      the manifest, written last
    leaves.ndjson      the clone's leaves, ticks 0 to the last committed one
    entries.ndjson     the entries those leaves bind
    outcomes.ndjson    one line for each call those leaves bind, in their order
    outcomes/          the store of the outcomes' bytes (ADR 0040)

**What an import checks.** The folder holds those names and nothing else, through no link. The
manifest pins the three line files by size and digest. The leaves hash to the head the caller
asserts. The leaves then decide the rest: the outcomes are exactly the calls they bind, one line
each in their order, and the entries are the ones they bind, tick by tick. Every outcome's bytes are read by the
store's reader (size, then digest). An index line also states a kind, a model name and a token count
that no leaf binds, so each is worked out from the bytes again.

**What it cannot check.** Whoever writes the whole folder can make it agree with itself, under another
head. So the head an import is given has to come from a channel the reader trusts, and the folder's own is
never taken as proof. No check says that a model gave an answer. Three values are in no leaf and are
taken as they are. The replay finds a wrong run id and a wrong token budget. It finds a wrong tick length only when
an event moves to another tick, so that one has to come with the head.

**Sizes first.** The manifest is read up to its cap. Every other file has a cap that is compared with the size the
manifest or the index states before the file is opened, and at most one byte past that size is read. The outcomes together
have a cap too.

**An import is for replay only.** The copy has no ``clone.json``, so it is not a clone directory and nothing resumes
it, and neither function writes to a path that exists, so nothing is merged. Both build a hidden
folder beside the target and rename it in one step: a failure leaves nothing, and a kill leaves no folder at the target
and the hidden one beside it.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

from flux_engine import safeio
from flux_engine.api.agentic import FLX_4124, schema_error_messages
from flux_engine.clone import entries as entries_mod
from flux_engine.clone import leaf as leaf_mod
from flux_engine.clone.calls import MODEL_AUTHORS
from flux_engine.clone.directory import CloneDirectory, is_same_or_inside
from flux_engine.clone.verify import asks_a_model
from flux_engine.core.canonical import canonical_bytes, sha256_hex
from flux_engine.core.digest import DIGEST_PATTERN
from flux_engine.core.errors import FluxError
from flux_engine.store.blobs import layout_files, read_blob
from flux_engine.store.descriptor import Descriptor
from flux_engine_agentic.chat import (
    CompletionError,
    _no_repeated_key,
    parse_answer,
    read_completion,
)
from flux_engine_agentic.client import NonAnswer
from flux_engine_agentic.outcomes import (
    BUDGET_REASONS,
    INDEX_FILE,
    KIND_ANSWER,
    KIND_BUDGET_REFUSAL,
    MAX_INDEX_BYTES,
    MAX_LINE_BYTES,
    OUTCOMES_DIR,
    CallKey,
    OutcomeStore,
    StoredOutcome,
    budget_refusal_record,
    parse_index,
)
from flux_engine_agentic.runner import tokens_used

__all__ = [
    "LEAVES_FILE",
    "MANIFEST_FILE",
    "MAX_LEAF_BYTES",
    "MAX_LEAVES_BYTES",
    "MAX_MANIFEST_BYTES",
    "MAX_STORE_BYTES",
    "MayBePrivate",
    "OutcomesFolder",
    "export_outcomes",
    "import_outcomes",
]

PathLike = Union[str, "os.PathLike[str]"]

MANIFEST_FILE = "OUTCOMES.json"
LEAVES_FILE = "leaves.ndjson"
ENTRIES_FILE = entries_mod.ENTRIES_FILE

#: The most bytes of the manifest, of the leaves, of one leaf (what a clone directory reads) and of all outcomes together.
MAX_MANIFEST_BYTES = 64 * 1024
MAX_LEAVES_BYTES = 256 * 1024 * 1024
MAX_LEAF_BYTES = 1024 * 1024
MAX_STORE_BYTES = 4 * 1024 * 1024 * 1024
#: The most bytes of each line file. The schema holds the same numbers, so a manifest that states more is refused
#: before the file is opened.
_CAPS = {
    ENTRIES_FILE: entries_mod.MAX_LOG_BYTES,
    LEAVES_FILE: MAX_LEAVES_BYTES,
    INDEX_FILE: MAX_INDEX_BYTES,
}

_SCHEMA_NAME = "outcomes-folder-1-0.schema.json"
_SCHEMA_URL = (
    "https://agenticstiger.github.io/flux/engine/spec/outcomes-folder/1-0-0/FluxOutcomesFolder.json"
)
_FORMAT_VERSION = "1-0-0"

_RUN_ID = re.compile(r"[0-9a-f]{16}")
#: The fewest bytes a line of any of the three files takes, so that short lines cannot cost memory a real file would not.
_LEAST_LINE_BYTES = 64

#: The names a skill's schema gives its slots and a row's states: numbers under these alone say nothing else.
_SLOT = re.compile(r"[st][0-9]{1,6}")
#: The members of a chat completion that hold no text of a prompt or an answer, by what they may hold: a server's own
#: identifier, one fixed word, a number, counts under known names, or nothing at all.
_IDENTIFIERS = frozenset({"id", "model", "system_fingerprint"})
_FIXED = {"finish_reason": "stop", "object": "chat.completion", "role": "assistant"}
_NUMBERS = frozenset({"created", "index"})
_COUNTED = frozenset({"timings", "usage"})
_EMPTY = frozenset(
    "annotations audio function_call kv_transfer_params logprobs prompt_logprobs prompt_token_ids reasoning "
    "reasoning_content refusal service_tier stop_reason token_ids tool_calls".split()
)
_COUNTS = frozenset(
    "accepted_prediction_tokens audio_tokens cache_n cached_tokens completion_tokens "
    "completion_tokens_details predicted_ms predicted_n predicted_per_second predicted_per_token_ms "
    "prompt_ms prompt_n prompt_per_second prompt_per_token_ms prompt_tokens prompt_tokens_details "
    "reasoning_tokens rejected_prediction_tokens total_tokens".split()
)


def _refuse(why: str) -> FluxError:
    return FluxError(FLX_4124, why)


@dataclass(frozen=True)
class MayBePrivate:
    """What a folder holds that may be private. Read it before the folder leaves the machine.

    None of it can be blanked out, because a leaf binds the exact bytes. The engine puts no row of a source, no key of
    one, no statistic of a profile, no prompt and no API key in the folder. A server's reply is
    kept as it came, so what a server repeats is in it.

    ``outcomes``
        The recorded calls. Each line holds the digest of its prompt, which lets someone who guesses the
        scenario notes confirm the guess, and the model pin and policy digest it was made under.
    ``raw_replies``
        The outcomes that are a server's reply as received, with its reply id and whatever else it sent.
    ``reported_models``
        The model names the servers reported. A server may report a file's path, with a user's name in it.
    ``replies_with_time``
        The replies that state when they were made (``created``).
    ``replies_with_text``
        The replies that hold more than numbers under slot names and the members a chat completion has: an answer in
        words, a refusal, an answer that was cut, or a member this engine does not know, whatever it holds.
        Such a reply can repeat the prompt: names of the contract, counts of the clone's entities and the scenario
        notes. It counts too many rather than too few, and does not look inside the reply's id, model name
        and fingerprint.
    ``person_entries``, ``model_entries``
        The entries of a person and of a model. Each names a parameter and a group of the contract and
        the value that was set.
    """

    outcomes: int
    raw_replies: int
    reported_models: Tuple[str, ...]
    replies_with_time: int
    replies_with_text: int
    person_entries: int
    model_entries: int


@dataclass(frozen=True)
class OutcomesFolder:
    """A folder that was written, and what a replay of it needs.

    The bundle, the recorded run ``run_id`` and the clone's skills, with the settings and notes they had, are not in it.
    ``policy_digests`` and ``model_pins`` are the ones its calls were made under, so a driver built
    with another policy or model can be told apart before a replay.
    """

    path: Path
    head: str
    through: int
    tick_ms: int
    run_id: str
    run_digest: str
    simulation_id: str
    policy_digests: Tuple[str, ...]
    model_pins: Tuple[str, ...]
    may_be_private: MayBePrivate


@dataclass(frozen=True)
class _Bound:
    """One call a leaf binds: its tick, its key and the digest of its outcome."""

    tick: int
    key: CallKey
    outcome: str

    @property
    def where(self) -> str:
        path = self.key.seed_path
        skill = path[3] if len(path) > 3 else path[-1]
        return f"tick {self.tick}, skill {skill!r}"


@dataclass(frozen=True)
class _Leaves:
    """What the leaves say: the run they start from, the calls they bind and each tick's entries digest."""

    lines: Tuple[bytes, ...]
    head: str
    run_digest: str
    calls: Tuple[_Bound, ...]
    entries: Tuple[Optional[str], ...]

    @property
    def through(self) -> int:
        return len(self.lines) - 1


@dataclass(frozen=True)
class _Content:
    """Everything a folder is written from, checked."""

    leaves: _Leaves
    entries: Tuple[bytes, ...]
    outcomes: Tuple[StoredOutcome, ...]
    store: Path
    simulation_id: str
    may_be_private: MayBePrivate


# -- the two functions -----------------------------------------------------------------------------


def export_outcomes(clone_dir: PathLike, out: PathLike) -> OutcomesFolder:
    """Write the outcomes of the clone in *clone_dir* to the new folder *out*, through its last committed tick.

    Only what a committed leaf binds is written: an outcome or an entry written ahead of a tick that is not
    committed stays behind. The clone is read and not changed, and no lock is taken. The result's
    ``may_be_private`` says what the folder discloses.
    ``FLX-4124`` when the clone asks no model, has made no tick or its outcomes or entries fail a check, or when *out*
    exists. A directory that is not a clone, or a damaged one, is refused as every reader of it does.
    """
    source = Path(clone_dir)
    directory = CloneDirectory.open(source)
    target = _target(out, source, "the clone directory")
    if not asks_a_model(directory):
        raise _refuse(f"{source}: this clone asks no model, so it has no outcomes to move")
    if directory.committed_tick() < 1:
        raise _refuse(f"{source}: this clone has made no tick yet")
    # The leaves first: what a running clone writes after them is not bound by them and is left out.
    leaves = _read_leaves(directory.leaves())
    try:
        store = OutcomeStore.open(source, writer=False)
    except FluxError as error:
        raise _refuse(f"{INDEX_FILE}: {error.detail}") from None
    outcomes = []
    for bound in leaves.calls:
        stored = store.get(bound.key)
        if stored is None or stored.descriptor.digest != bound.outcome:
            raise _refuse(f"{bound.where}: the index does not hold the outcome the leaf binds")
        outcomes.append(stored)
    try:
        lines = entries_mod.read_lines(entries_mod.log_path(source))
    except (entries_mod.EntryError, OSError) as error:
        raise _refuse(f"the entries log cannot be read: {error}") from None
    content = _check(leaves, lines, outcomes, store.root, whole=False)
    manifest = _manifest(
        content,
        run_id=str(directory.read_source()["runId"]),
        tick_ms=int(directory.manifest["tickMs"]),
    )
    return _write(target, content, manifest)


def import_outcomes(folder: PathLike, out: PathLike, *, assert_head: str) -> OutcomesFolder:
    """Check the outcomes folder *folder* against *assert_head* and copy it to the new folder *out*, for a replay.

    *assert_head* is the clone's head at the folder's last tick, from a channel the caller trusts: the
    person who exported it, or a signed head (``fluxsim clone head``). The one in the folder proves nothing.
    Every check is made before the first byte is written, and what is written is what was checked. The copy is replayed and
    never resumed. ``FLX-4124`` for a folder that fails a check, or when *out* exists.

    An import does not say that a model gave the answers, or which model it was: only that they are
    the ones the clone with this head recorded.
    """
    if not isinstance(assert_head, str) or DIGEST_PATTERN.fullmatch(assert_head) is None:
        raise _refuse("assert_head is sha256: and 64 lowercase hex digits")
    source = Path(folder)
    _require_only(source, "", {MANIFEST_FILE, *_CAPS, OUTCOMES_DIR})
    target = _target(out, source, "the folder it is read from")
    manifest = _read_manifest(source)
    if manifest["head"] != assert_head:
        raise _refuse(f"the folder is of the head {manifest['head']}, not of {assert_head}")
    data = {name: _read_listed(source, name, manifest["files"][name]) for name in sorted(_CAPS)}

    lines = _lines(data[LEAVES_FILE], LEAVES_FILE, MAX_LEAF_BYTES)
    found_head = leaf_mod.head(lines)  # before a leaf is parsed: only the clone's own are
    if found_head != assert_head:
        raise _refuse(f"the leaves hash to the head {found_head}, not to {assert_head}")
    leaves = _read_leaves(lines)
    for name, stated, found in (
        ("through", manifest["through"], leaves.through),
        ("runDigest", manifest["runDigest"], leaves.run_digest),
    ):
        if stated != found:
            raise _refuse(f"{MANIFEST_FILE} states {name} {stated} and the leaves give {found}")
    _lines(data[INDEX_FILE], INDEX_FILE, MAX_LINE_BYTES)
    try:
        outcomes = parse_index(data[INDEX_FILE])
    except FluxError as error:
        raise _refuse(f"{INDEX_FILE}: {error.detail}") from None
    _require_in_order(leaves.calls, outcomes)
    _require_store(source / OUTCOMES_DIR, outcomes)
    content = _check(
        leaves,
        _lines(data[ENTRIES_FILE], ENTRIES_FILE, entries_mod.MAX_LINE_BYTES),
        outcomes,
        source / OUTCOMES_DIR,
        whole=True,
    )
    if manifest["simulationId"] != content.simulation_id:
        raise _refuse(f"{MANIFEST_FILE} states another simulationId than the calls have")
    if _line_files(content) != data:
        raise _refuse("a line file holds more than the lines that were read from it")
    return _write(target, content, manifest)


# -- what both check ---------------------------------------------------------------------------------


def _read_leaves(lines: Sequence[bytes]) -> _Leaves:
    """The leaves of a model-assisted clone, ticks 0 to the last, and their head."""
    if len(lines) < 2:
        raise _refuse(f"{LEAVES_FILE} holds the genesis leaf and one leaf or more after it")
    calls: List[_Bound] = []
    entries: List[Optional[str]] = []
    run_digest = ""
    for tick, line in enumerate(lines):
        try:
            document = leaf_mod.read_leaf(line)
            called = leaf_mod.tick_calls_of(document) if tick else None
        except (leaf_mod.LeafError, FluxError, ValueError, RecursionError) as error:
            why = str(error) if isinstance(error, leaf_mod.LeafError) else "it cannot be read"
            raise _refuse(f"{LEAVES_FILE}, line {tick + 1}: {why}") from None
        if document["tick"] != tick:
            raise _refuse(f"{LEAVES_FILE}, line {tick + 1}: it is not the leaf of tick {tick}")
        if tick == 0:
            run_digest = document["genesis"]
            continue
        if called is None:
            raise _refuse(f"the leaf of tick {tick} binds no calls: the clone asks no model")
        entries.append(document["entries"])
        for call in called.calls:
            try:
                key = CallKey.from_document(dict(call.key))
            except FluxError as error:
                raise _refuse(f"the leaf of tick {tick}: {error.detail}") from None
            calls.append(_Bound(tick, key, call.outcome))
    return _Leaves(tuple(lines), leaf_mod.head(lines), run_digest, tuple(calls), tuple(entries))


def _check(
    leaves: _Leaves,
    entry_lines: Sequence[bytes],
    outcomes: Sequence[StoredOutcome],
    store: Path,
    *,
    whole: bool,
) -> _Content:
    """Hold *outcomes*, which are the leaves' own in their order, and the entries to the leaves, and read every reply."""
    if not outcomes:
        raise _refuse("the leaves bind no call, so there is no outcome to move")
    simulations = {
        bound.key.seed_path[1] if len(bound.key.seed_path) > 1 else None for bound in leaves.calls
    }
    simulation_id = next(iter(simulations))
    if len(simulations) != 1 or not isinstance(simulation_id, str):
        raise _refuse("the calls the leaves bind are not all of one simulation")
    if len({stored.key_digest for stored in outcomes}) != len(outcomes):
        raise _refuse("two leaves bind the same call, and nothing is asked twice")
    held = sum({stored.descriptor.digest: stored.descriptor.size for stored in outcomes}.values())
    if held > MAX_STORE_BYTES:
        raise _refuse(f"the outcomes are {held} bytes together, above {MAX_STORE_BYTES}")
    kept, persons = _entries_of(leaves, entry_lines, whole=whole)
    models: Dict[str, None] = {}
    raw = timed = worded = 0
    for bound, stored in zip(leaves.calls, outcomes, strict=True):
        try:
            body = read_blob(store, stored.descriptor)
        except FluxError as error:
            raise _refuse(f"{bound.where}: {error.detail}") from None
        reply = _reply(bound, stored, body)
        if reply is None:
            continue
        document, only_numbers = reply
        raw += 1
        models[str(stored.model)] = None
        timed += _is_number(document.get("created"))
        worded += not only_numbers
    return _Content(
        leaves=leaves,
        entries=kept,
        outcomes=tuple(outcomes),
        store=store,
        simulation_id=simulation_id,
        may_be_private=MayBePrivate(
            outcomes=len(outcomes),
            raw_replies=raw,
            reported_models=tuple(sorted(models)),
            replies_with_time=timed,
            replies_with_text=worded,
            person_entries=persons,
            model_entries=len(kept) - persons,
        ),
    )


def _entries_of(
    leaves: _Leaves, lines: Sequence[bytes], *, whole: bool
) -> Tuple[Tuple[bytes, ...], int]:
    """The entry lines the leaves bind, and how many are a person's.

    With *whole*, an entry past the last tick is refused; without it, a clone's own log may hold some and
    they are left out. A leaf binds the lines that take effect at its tick, in the log's order, and
    the log never goes back in ticks, so the leaves fix every byte of it.
    """
    by_tick: Dict[int, List[bytes]] = {}
    kept: List[bytes] = []
    persons = last = 0
    for number, line in enumerate(lines, start=1):
        try:
            entry = entries_mod.entry_from_line(line)
        except entries_mod.EntryError as error:
            raise _refuse(f"{ENTRIES_FILE}, line {number}: {error}") from None
        if entry.from_tick < last:
            raise _refuse(f"{ENTRIES_FILE}, line {number}: it takes effect before the line above")
        last = entry.from_tick
        if entry.from_tick > leaves.through:
            if whole:
                raise _refuse(
                    f"{ENTRIES_FILE}, line {number}: it takes effect at tick {entry.from_tick}, "
                    f"after the last leaf, {leaves.through}"
                )
            break
        by_tick.setdefault(entry.from_tick, []).append(line)
        kept.append(line)
        persons += entry.author not in MODEL_AUTHORS
    for tick, bound in enumerate(leaves.entries, start=1):
        if entries_mod.digest_of(by_tick.get(tick, ())) != bound:
            raise _refuse(f"tick {tick}: the entries are not the ones the leaf binds")
    return tuple(kept), persons


def _reply(
    bound: _Bound, stored: StoredOutcome, body: bytes
) -> Optional[Tuple[Dict[str, Any], bool]]:
    """Hold an index line to the bytes it cites; an answer's document, and whether it holds only numbers.

    A leaf binds the key and the digest of the bytes, and not the line's kind, model name or
    token count, so each is worked out from the bytes again. ``None`` for an outcome that is no answer.
    """
    if stored.kind != KIND_ANSWER:
        if stored.used is not None or body not in _records(stored.kind, body):
            raise _refuse(f"{bound.where}: the outcome is not the {stored.kind} its line states")
        return None
    try:
        completion = read_completion(body)
    except CompletionError as error:
        raise _refuse(f"{bound.where}: the line states an answer, and {error}") from None
    if (completion.model, tokens_used(completion)) != (stored.model, stored.used):
        raise _refuse(
            f"{bound.where}: the line states another model name or token count than the reply holds"
        )
    document = json.loads(body.decode("utf-8"))
    try:
        numbers = completion.refusal is None and _only_numbers(parse_answer(completion.content))
    except CompletionError:
        numbers = False
    return document, numbers and _is_plain(document)


def _records(kind: str, body: bytes) -> Tuple[bytes, ...]:
    """The typed records *body* may be, for an outcome of *kind* that is no answer."""
    if kind == KIND_BUDGET_REFUSAL:
        return tuple(budget_refusal_record(reason) for reason in BUDGET_REASONS)
    try:
        reason = json.loads(body.decode("utf-8"))["reason"]
        return (NonAnswer(kind, reason).record(),) if _is_reason(reason) else ()
    except (ValueError, KeyError, TypeError, RecursionError):
        return ()


def _is_reason(value: object) -> bool:
    return (
        isinstance(value, str) and re.fullmatch(r"[A-Za-z]{1,32}|http [0-9]{3}", value) is not None
    )


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _only_numbers(value: Any) -> bool:
    """Whether an answer is numbers under slot names and nothing else."""
    return isinstance(value, dict) and all(
        _SLOT.fullmatch(key) and (_is_number(child) or _only_numbers(child))
        for key, child in value.items()
    )


def _is_plain(document: Mapping[str, Any]) -> bool:
    """Whether a reply holds nothing beside its message but what the format of a chat completion gives it."""
    choice = document["choices"][0]
    members = [
        *((name, value) for name, value in document.items() if name != "choices"),
        *((name, value) for name, value in choice.items() if name != "message"),
        *((name, value) for name, value in choice["message"].items() if name != "content"),
    ]
    return all(_is_known(name, value) for name, value in members)


def _is_known(name: str, value: Any) -> bool:
    if value is None:
        return name in _IDENTIFIERS | _FIXED.keys() | _NUMBERS | _COUNTED | _EMPTY
    if name in _IDENTIFIERS:
        return isinstance(value, str)
    if name in _FIXED:
        return bool(value == _FIXED[name])
    if name in _NUMBERS:
        return _is_number(value)
    if name in _COUNTED:
        return _holds_counts(value)
    return name in _EMPTY and value in ("", [], {})


def _holds_counts(value: Any) -> bool:
    return isinstance(value, dict) and all(
        name in _COUNTS and (child is None or _is_number(child) or _holds_counts(child))
        for name, child in value.items()
    )


# -- reading a folder --------------------------------------------------------------------------------


def _require_only(folder: Path, inside: str, names: Iterable[str]) -> None:
    """Refuse a directory that is a link, lacks one of *names* or holds another.

    The listing stops at the first name that is not expected, so a directory with very many is not read.
    """
    path = folder / inside if inside else folder
    missing = set(names)
    try:
        safeio.require_real_directory(path)
        with os.scandir(path) as listing:
            for entry in listing:
                if entry.name not in missing:
                    raise _refuse(f"{_shown(inside, entry.name)} is not a file of the format")
                missing.discard(entry.name)
    except FluxError as error:
        raise _refuse(error.detail) from None
    except (OSError, ValueError) as error:
        why = getattr(error, "strerror", None) or "it is not a path"
        raise _refuse(f"{inside or folder} cannot be listed: {why}") from None
    if missing:
        raise _refuse(f"{_shown(inside, min(missing))} is missing")


def _shown(inside: str, name: str) -> str:
    return repr(f"{inside}/{name}" if inside else name)


def _read(folder: Path, name: str, limit: int) -> bytes:
    """At most *limit* bytes and one more of the file *name* of the folder, through no link."""
    try:
        return safeio.read_bytes_nofollow(folder / name, limit + 1)
    except safeio.UnsafeFileError:
        raise _refuse(f"{name} is a link or is not a regular file") from None
    except OSError as error:
        raise _refuse(f"{name} cannot be read: {error.strerror}") from None


def _schema() -> Mapping[str, Any]:
    text = resources.files("flux_engine_agentic").joinpath(_SCHEMA_NAME).read_text("utf-8")
    loaded = json.loads(text)
    assert isinstance(loaded, dict)
    return loaded


def _no_fraction(text: str) -> Any:
    raise ValueError("a number that is not a whole number")


def _read_manifest(folder: Path) -> Dict[str, Any]:
    data = _read(folder, MANIFEST_FILE, MAX_MANIFEST_BYTES)
    if len(data) > MAX_MANIFEST_BYTES:
        raise _refuse(f"{MANIFEST_FILE} is above {MAX_MANIFEST_BYTES} bytes")
    try:
        document = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_no_repeated_key,
            parse_float=_no_fraction,
            parse_constant=_no_fraction,
        )
        written = canonical_bytes(document) + b"\n"
    except (ValueError, RecursionError, FluxError):
        raise _refuse(f"{MANIFEST_FILE} is not JSON this format reads") from None
    problems = schema_error_messages(document, _schema())
    if problems:
        raise _refuse(f"{MANIFEST_FILE}: {problems[0][:300]}")
    if written != data:
        raise _refuse(f"{MANIFEST_FILE} is not in canonical form")
    if _RUN_ID.fullmatch(document["runId"]) is None:
        raise _refuse(f"{MANIFEST_FILE}: runId is 16 lowercase hex digits")
    if document["digest"] != _manifest_digest(document):
        raise _refuse(f"{MANIFEST_FILE}: its digest is not the digest of its other members")
    assert isinstance(document, dict)
    return document


def _read_listed(folder: Path, name: str, listed: Mapping[str, Any]) -> bytes:
    """The bytes of a line file, held to the size, which the schema has capped, and then to the digest."""
    size = listed["size"]
    data = _read(folder, name, size)
    if len(data) != size:
        raise _refuse(f"{name} does not have the {size} bytes the manifest states")
    if sha256_hex(data) != listed["sha256"]:
        raise _refuse(f"{name}: its digest is not the one the manifest states")
    return data


def _lines(data: bytes, name: str, limit: int) -> List[bytes]:
    if data.count(b"\n") * _LEAST_LINE_BYTES > len(data):
        raise _refuse(f"{name} holds lines too short for its format")
    lines = data.split(b"\n")
    if lines.pop():
        raise _refuse(f"{name}: the last line has no line feed after it")
    for number, line in enumerate(lines, start=1):
        if len(line) > limit:
            raise _refuse(f"{name}, line {number}: it is above {limit} bytes")
    return lines


def _require_in_order(calls: Sequence[_Bound], outcomes: Sequence[StoredOutcome]) -> None:
    """Refuse an index that is not one line for each call the leaves bind, in their order."""
    for number, bound in enumerate(calls):
        if number >= len(outcomes):
            raise _refuse(f"{bound.where}: {INDEX_FILE} has no line for the call the leaf binds")
        stored = outcomes[number]
        if stored.key != bound.key or stored.descriptor.digest != bound.outcome:
            raise _refuse(
                f"{bound.where}: line {number + 1} of {INDEX_FILE} is not the outcome the leaf binds"
            )
    if len(outcomes) > len(calls):
        raise _refuse(
            f"{INDEX_FILE} has {len(outcomes)} lines, and the leaves bind {len(calls)} calls"
        )


def _require_store(store: Path, outcomes: Sequence[StoredOutcome]) -> None:
    """Refuse a store that holds anything but the blobs of *outcomes* and its two layout files."""
    descriptors = _descriptors(outcomes)
    folder = store.parent
    layout = layout_files(descriptors)
    _require_only(folder, OUTCOMES_DIR, {"blobs", *layout})
    _require_only(folder, f"{OUTCOMES_DIR}/blobs", {"sha256"})
    _require_only(folder, f"{OUTCOMES_DIR}/blobs/sha256", {item.hex for item in descriptors})
    for name, expected in layout.items():
        if _read(store, name, len(expected)) != expected:
            raise _refuse(f"{OUTCOMES_DIR}/{name} is not the one the outcomes give")


def _descriptors(outcomes: Sequence[StoredOutcome]) -> List[Descriptor]:
    """One descriptor for each file of the store: two calls with the same reply share one."""
    return list({stored.descriptor.digest: stored.descriptor for stored in outcomes}.values())


# -- writing a folder --------------------------------------------------------------------------------


def _target(out: PathLike, source: Path, what: str) -> Path:
    """The path to write, whose parent exists and which does not exist itself and is not in *source*."""
    try:
        given = Path(os.path.abspath(out))
        parent = Path(os.path.realpath(given.parent))
        target = parent / given.name
        if os.path.lexists(target):
            raise _refuse(f"{target} exists; a new folder is written, and nothing is merged")
        if not parent.is_dir():
            raise _refuse(f"{parent} is not a directory to write a folder in")
        if is_same_or_inside(target, source):
            raise _refuse(f"{target} lies in {what}")
    except (OSError, ValueError) as error:
        why = getattr(error, "strerror", None) or "it is not a path"
        raise _refuse(f"{os.fspath(out)!r} cannot be written: {why}") from None
    return target


def _line_files(content: _Content) -> Dict[str, bytes]:
    lines = {
        ENTRIES_FILE: content.entries,
        LEAVES_FILE: content.leaves.lines,
        INDEX_FILE: tuple(stored.line() for stored in content.outcomes),
    }
    return {name: b"".join(line + b"\n" for line in held) for name, held in lines.items()}


def _manifest_digest(document: Mapping[str, Any]) -> str:
    rest = {key: value for key, value in document.items() if key != "digest"}
    return "sha256:" + sha256_hex(canonical_bytes(rest))


def _manifest(content: _Content, *, run_id: str, tick_ms: int) -> Dict[str, Any]:
    files = {}
    for name, data in _line_files(content).items():
        if len(data) > _CAPS[name]:
            raise _refuse(f"{name} would be {len(data)} bytes, above {_CAPS[name]}")
        files[name] = {"sha256": sha256_hex(data), "size": len(data)}
    document: Dict[str, Any] = {
        "_schemaURL": _SCHEMA_URL,
        "files": files,
        "formatVersion": _FORMAT_VERSION,
        "head": content.leaves.head,
        "runDigest": content.leaves.run_digest,
        "runId": run_id,
        "simulationId": content.simulation_id,
        "through": content.leaves.through,
        "tickMs": tick_ms,
    }
    document["digest"] = _manifest_digest(document)
    problems = schema_error_messages(document, _schema())
    if problems:
        raise _refuse(f"the manifest that would result is not valid: {problems[0][:300]}")
    return document


def _put(path: Path, data: bytes) -> None:
    """Write a new file for its owner alone and sync it."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)
        stream.flush()
        safeio.sync_file(stream.fileno())


def _fill(folder: Path, content: _Content, manifest: Mapping[str, Any]) -> None:
    """Every file of the folder, the manifest last."""
    store = folder / OUTCOMES_DIR
    blobs = store / "blobs" / "sha256"
    for made in (store, blobs.parent, blobs):
        os.mkdir(made, 0o700)
    descriptors = _descriptors(content.outcomes)
    for descriptor in descriptors:
        # Read again, and so checked again: what is written is what its digest names.
        try:
            body = read_blob(content.store, descriptor)
        except FluxError as error:
            raise _refuse(f"an outcome changed while it was copied: {error.detail}") from None
        _put(blobs / descriptor.hex, body)
    for name, data in layout_files(descriptors).items():
        _put(store / name, data)
    for name, data in _line_files(content).items():
        _put(folder / name, data)
    for made in (blobs, blobs.parent, store, folder):
        safeio._fsync_directory(made)
    _put(folder / MANIFEST_FILE, canonical_bytes(dict(manifest)) + b"\n")
    safeio._fsync_directory(folder)


def _write(target: Path, content: _Content, manifest: Mapping[str, Any]) -> OutcomesFolder:
    """Fill a hidden folder beside *target* and give it the name in one step, or leave nothing."""
    staged = target.parent / f".outcomes-{secrets.token_hex(8)}.tmp"
    try:
        os.mkdir(staged, 0o700)
        _fill(staged, content, manifest)
        if os.path.lexists(target):
            raise _refuse(f"{target} exists; a new folder is written, and nothing is merged")
        os.rename(staged, target)
        safeio._fsync_directory(target.parent)
    except BaseException as error:
        shutil.rmtree(staged, ignore_errors=True)
        if isinstance(error, OSError) and not isinstance(error, FluxError):
            why = error.strerror or type(error).__name__
            raise _refuse(f"{target} cannot be written: {why}") from error
        raise
    keys = [bound.key for bound in content.leaves.calls]
    return OutcomesFolder(
        path=target,
        head=content.leaves.head,
        through=content.leaves.through,
        tick_ms=manifest["tickMs"],
        run_id=manifest["runId"],
        run_digest=content.leaves.run_digest,
        simulation_id=content.simulation_id,
        policy_digests=tuple(sorted({key.policy_digest for key in keys})),
        model_pins=tuple(sorted({key.model_pin for key in keys})),
        may_be_private=content.may_be_private,
    )
