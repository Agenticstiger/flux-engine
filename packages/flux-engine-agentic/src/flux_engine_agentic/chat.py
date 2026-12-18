# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The request a model call sends, and the reader of the answer it gets back.

Nothing here touches a socket. A request is built from text and a schema into canonical bytes
(RFC 8785, so the same call is the same bytes on every machine and the digest of the bytes is
the prompt digest of ADR 0044 section 4). An answer is read from the bytes a server returned, as
received, under bounds of its own: the same reader runs on a live answer and on one an outcome
store hands back, so a replay parses exactly what a live call did.

The request always carries a JSON Schema in ``response_format``. A small instruction-tuned model
asked for JSON without one wraps it in a code fence, so none of its answers parse, while with one
its answers parse and pass the engine's checks; a call without a schema cannot be built here. The schema may use only what every supported server honours (objects,
strings, integers, enums and required fields, ADR 0044 section 2); the engine checks ranges,
sums and scope itself, and constrained decoding only lowers the rate of refusals.

Every refusal to build a request is ``FLX-4118``. A reply that cannot be read is a
:class:`CompletionError`, whose reason is a short fixed phrase: the caller records it as a failed
check, never as a model's answer.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from flux_engine.api.agentic import FLX_4118
from flux_engine.core.errors import FluxError
from flux_engine.seam.coverage import printable
from flux_engine_agentic.probe import _int_claim
from flux_stats.privacy_statement import jcs_bytes

__all__ = [
    "CHAT_PATH",
    "MAX_ANSWER_DEPTH",
    "MAX_ANSWER_VALUES",
    "MAX_MODEL_CHARACTERS",
    "MAX_REQUEST_BYTES",
    "MAX_RESPONSE_BYTES",
    "MAX_TOKEN_BUDGET",
    "ChatRequest",
    "Completion",
    "CompletionError",
    "build_chat_request",
    "check_schema_vocabulary",
    "digest_of",
    "parse_answer",
    "read_completion",
]

#: The one route a call is sent to.
CHAT_PATH = "/v1/chat/completions"

#: What a server's reply may weigh: 16 MiB, ADR 0040 section 5's cap on a record.
MAX_RESPONSE_BYTES = 16 * 1024 * 1024

#: What a request may weigh. A 1B model reads a few thousand tokens, so a megabyte is far past
#: any prompt the engine builds.
MAX_REQUEST_BYTES = 1024 * 1024

#: The most a call may ask the model to write.
MAX_TOKEN_BUDGET = 65536

#: How deep a reply, or the JSON inside its text, may nest before it is refused.
MAX_ANSWER_DEPTH = 32

#: How many values a reply, or the JSON inside its text, may hold before it is parsed: a parsed
#: value costs far more memory than its bytes, so 16 MiB of empty lists would cost over a
#: gigabyte. A completion holds a few dozen, and a proposal a few thousand at most.
MAX_ANSWER_VALUES = 65536

#: A model name, as a request carries it and as a server reports it.
MAX_MODEL_CHARACTERS = 512

_SEED_LIMIT = 2**31 - 1

_SCHEMA_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")

#: The keywords a schema may use, and the types. Every server the mode supports honours these;
#: anything else is refused, so a schema never leans on a feature some server ignores.
_SCHEMA_KEYWORDS = frozenset(
    {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "enum",
        "minimum",
        "maximum",
        "title",
        "description",
    }
)
_SCHEMA_TYPES = frozenset({"object", "string", "integer"})
_SCHEMA_DEPTH = 8


def _refuse(reason: str) -> FluxError:
    return FluxError(FLX_4118, reason)


_MAX_TEXT = 1000

#: Integers an enum may hold: the range a double and every JSON reader holds exactly.
_SAFE_INTEGER = 2**53


def _check_enum(node: dict[str, Any], kind: str, where: str) -> None:
    values = node["enum"]
    if not isinstance(values, list) or not values:
        raise _refuse(f"the enum at {where} is not a non-empty list")
    if kind == "string":
        fits = all(isinstance(item, str) for item in values)
    else:
        fits = all(
            isinstance(item, int) and not isinstance(item, bool) and abs(item) <= _SAFE_INTEGER
            for item in values
        )
    if not fits:
        raise _refuse(f"the enum at {where} holds a value that is not of its type, {kind}")
    if len(set(values)) != len(values):
        raise _refuse(f"the enum at {where} repeats a value")


def _check_keywords(node: dict[str, Any], where: str) -> str:
    """Refuse a keyword outside the vocabulary or a missing type; return the node's type."""
    for keyword in node:
        if keyword not in _SCHEMA_KEYWORDS:
            raise _refuse(
                f"the schema at {where} uses {printable(str(keyword)[:40])!r}, which is outside "
                "objects, strings, integers, enums and required fields"
            )
    kind = node.get("type")
    if not (isinstance(kind, str) and kind in _SCHEMA_TYPES):
        raise _refuse(f"the schema at {where} has no type of object, string or integer")
    return kind


def _check_text_keywords(node: dict[str, Any], kind: str, where: str) -> None:
    for keyword in ("title", "description"):
        if keyword in node and (
            not isinstance(node[keyword], str) or len(node[keyword]) > _MAX_TEXT
        ):
            raise _refuse(f"the {keyword} at {where} is not text of at most {_MAX_TEXT} characters")


def _check_required(node: dict[str, Any], properties: dict[str, Any], where: str) -> None:
    required = node.get("required", [])
    if (
        not isinstance(required, list)
        or not all(isinstance(name, str) for name in required)
        or len(set(required)) != len(required)
    ):
        raise _refuse(f"required at {where} is not a list of distinct names")
    for name in required:
        if name not in properties:
            raise _refuse(f"required at {where} names a property the object does not list")


def _check_object(node: dict[str, Any], kind: str, where: str, depth: int) -> None:
    for keyword in ("enum", "minimum", "maximum"):
        if keyword in node:
            raise _refuse(f"the object at {where} has {keyword}, which an object cannot")
    properties = node.get("properties")
    if not isinstance(properties, dict):
        raise _refuse(f"the object at {where} lists no properties")
    if node.get("additionalProperties", True) is not False:
        raise _refuse(f"the object at {where} does not set additionalProperties to false")
    _check_required(node, properties, where)
    for name, child in properties.items():
        _check_schema_node(child, f"{where}/{name}", depth + 1)


def _check_scalar_only(node: dict[str, Any], kind: str, where: str, depth: int) -> None:
    for keyword in ("properties", "required", "additionalProperties"):
        if keyword in node:
            raise _refuse(f"the {kind} at {where} has {keyword}, which only an object can")
    if "enum" in node:
        _check_enum(node, kind, where)


def _check_string(node: dict[str, Any], kind: str, where: str, depth: int) -> None:
    _check_scalar_only(node, kind, where, depth)
    for keyword in ("minimum", "maximum"):
        if keyword in node:
            raise _refuse(f"the string at {where} has {keyword}, which only an integer can")


def _check_integer(node: dict[str, Any], kind: str, where: str, depth: int) -> None:
    _check_scalar_only(node, kind, where, depth)
    bounds = []
    for keyword in ("minimum", "maximum"):
        if keyword in node:
            bound = node[keyword]
            if not isinstance(bound, int) or isinstance(bound, bool) or abs(bound) > _SAFE_INTEGER:
                raise _refuse(f"the {keyword} at {where} is not a whole number")
            bounds.append(bound)
    if len(bounds) == 2 and bounds[0] > bounds[1]:
        raise _refuse(f"the minimum at {where} is above its maximum")
    low, high = node.get("minimum"), node.get("maximum")
    for item in node.get("enum", []):
        if (low is not None and item < low) or (high is not None and item > high):
            raise _refuse(f"the enum at {where} holds a value outside its minimum and maximum")


#: One check per type; each takes the node, its type, where it is and how deep.
_TYPE_CHECKS = {"object": _check_object, "string": _check_string, "integer": _check_integer}


def _check_schema_node(node: Any, where: str, depth: int) -> None:
    if depth > _SCHEMA_DEPTH:
        raise _refuse(f"the schema nests deeper than {_SCHEMA_DEPTH} levels at {where}")
    if not isinstance(node, dict):
        raise _refuse(f"the schema at {where} is not an object")
    kind = _check_keywords(node, where)
    _check_text_keywords(node, kind, where)
    _TYPE_CHECKS[kind](node, kind, where, depth)


def check_schema_vocabulary(schema: Mapping[str, Any]) -> None:
    """Refuse (``FLX-4118``) a schema that uses more than the part every server honours.

    Every node has a ``type`` of ``object``, ``string`` or ``integer``. An object lists its
    ``properties``, sets ``additionalProperties`` to ``false`` and may name ``required``
    properties it lists, each once. A string or an integer may have an ``enum`` of distinct
    values of its type; an integer may have whole-number ``minimum`` and ``maximum`` in order. Any
    node may have ``title`` and ``description`` as short text. An array, a ``$ref``, ``oneOf``,
    ``pattern``, ``format``, a node with no type and the rest are refused, whatever a given server
    would do with them, and so is a schema no answer could satisfy.
    """
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise _refuse("the schema is not an object schema")
    _check_schema_node(schema, "#", 0)


@dataclass(frozen=True)
class ChatRequest:
    """One call's request: its bytes, their digest, and the cap on what the model may write.

    ``body`` is the canonical JSON the server receives, exactly. ``digest`` is
    ``"sha256:"`` and the lower-case hex of ``body``: the engine's prompt digest of the call.
    ``max_tokens`` is the call's token budget, the cap the server is asked to hold to, and
    ``model`` the name the request asks for.
    """

    body: bytes
    digest: str
    max_tokens: int
    model: str


def digest_of(body: bytes) -> str:
    """``"sha256:"`` and the lower-case hex of *body*."""
    return "sha256:" + hashlib.sha256(body).hexdigest()


def _printable_ascii(text: str) -> bool:
    return text.isascii() and text.isprintable()


def build_chat_request(
    *,
    model: str,
    system: str,
    user: str,
    schema_name: str,
    schema: Mapping[str, Any],
    max_tokens: int,
    seed: int,
) -> ChatRequest:
    """The request for one call, as canonical bytes, or ``FLX-4118`` naming what is wrong.

    The two messages, the schema and the cap go into one document that asks for no randomness
    (``temperature`` 0, the *seed*), one answer and no stream. ``strict`` is set, and nothing
    relies on it: a server may ignore it, which is what :mod:`flux_engine_agentic.conformance`
    checks before a clone starts.
    """
    if (
        not isinstance(model, str)
        or not model
        or len(model) > MAX_MODEL_CHARACTERS
        or not _printable_ascii(model)
    ):
        raise _refuse(
            f"the model name is empty, over {MAX_MODEL_CHARACTERS} characters or not printable ASCII"
        )
    if not isinstance(schema_name, str) or not _SCHEMA_NAME.fullmatch(schema_name):
        raise _refuse("the schema's name is not 1 to 64 letters, digits, underscores or hyphens")
    if (
        not isinstance(max_tokens, int)
        or isinstance(max_tokens, bool)
        or not 1 <= max_tokens <= MAX_TOKEN_BUDGET
    ):
        raise _refuse(f"the token budget is not a whole number from 1 to {MAX_TOKEN_BUDGET}")
    if not isinstance(seed, int) or isinstance(seed, bool) or not 0 <= seed <= _SEED_LIMIT:
        raise _refuse(f"the seed is not a whole number from 0 to {_SEED_LIMIT}")
    if not isinstance(system, str) or not isinstance(user, str):
        raise _refuse("a message is not text")
    check_schema_vocabulary(schema)
    document = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": schema_name, "strict": True, "schema": dict(schema)},
        },
        "max_tokens": max_tokens,
        "temperature": 0,
        "seed": seed,
        "stream": False,
    }
    try:
        body = jcs_bytes(document)
    except (ValueError, TypeError, RecursionError):
        raise _refuse("the request holds something JSON cannot carry") from None
    if len(body) > MAX_REQUEST_BYTES:
        raise _refuse(f"the request is over {MAX_REQUEST_BYTES} bytes")
    return ChatRequest(body, digest_of(body), max_tokens, model)


class CompletionError(Exception):
    """A reply, or the text in it, that cannot be read; ``reason`` is a short fixed phrase."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Completion:
    """What a server's reply says, every value the server's own claim.

    ``model`` is the identity the server reports. ``content`` is the message text, empty when the
    model refused. ``finish_reason`` is ``stop``, ``length`` and so on, as the server wrote it, or
    an empty string. ``refusal`` is the model's refusal text when the reply has one. The two token
    counts are the server's usage figures, ``None`` when it gave none.
    """

    model: str
    content: str
    finish_reason: str
    refusal: Optional[str]
    prompt_tokens: Optional[int]
    completion_tokens: Optional[int]


def _refuse_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def _no_repeated_key(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for key, value in pairs:
        if key in found:
            raise ValueError("a key is repeated")
        found[key] = value
    return found


def _finite_float(text: str) -> float:
    value = float(text)
    if value in (float("inf"), float("-inf")):
        raise ValueError("a number is too large")
    return value


def _is_text(value: str) -> bool:
    """Whether *value* encodes as UTF-8: a lone surrogate, which a JSON escape can write, does not."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _check_bounds(value: Any, limit: int, what: str) -> None:
    """Refuse nesting past *limit* and any string that is not text, walked without recursion."""
    stack = [(value, 1)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, str):
            if not _is_text(node):
                raise CompletionError(f"{what} holds a lone surrogate")
            continue
        if isinstance(node, dict):
            if depth > limit:
                raise CompletionError(f"{what} nests deeper than {limit} levels")
            for key, child in node.items():
                if not _is_text(key):
                    raise CompletionError(f"{what} holds a lone surrogate")
                stack.append((child, depth + 1))
        elif isinstance(node, list):
            if depth > limit:
                raise CompletionError(f"{what} nests deeper than {limit} levels")
            stack.extend((child, depth + 1) for child in node)


#: A JSON string, escapes included, matched where it starts. The loop is unrolled (a run of plain
#: characters, then escapes each followed by a run) and every quantifier is possessive, so a match
#: never gives back what it took and a string that does not close fails in one pass.
_JSON_STRING = re.compile(r'"[^"\\]*+(?:\\.[^"\\]*+)*+"', re.DOTALL)


def _too_many_values(text: str, what: str) -> bool:
    """Whether *text* may hold more than :data:`MAX_ANSWER_VALUES` values, decided before parsing.

    Every string, every comma and every opening bracket or brace counts, which bounds the values
    of a JSON text from above. The text is walked once, from left to right: each string is skipped
    where it starts, a string that does not close makes the text invalid JSON at once, and the walk
    stops as soon as the count passes the bound, so no input costs more than one pass.
    """
    count = 1
    position = 0
    while True:
        start = text.find('"', position)
        end = len(text) if start < 0 else start
        count += text.count(",", position, end)
        count += text.count("[", position, end) + text.count("{", position, end)
        if count > MAX_ANSWER_VALUES:
            return True
        if start < 0:
            return False
        match = _JSON_STRING.match(text, start)
        if match is None:
            raise CompletionError(f"{what} is not valid JSON")
        count += 1
        position = match.end()


def _load(text: str, what: str) -> Any:
    if _too_many_values(text, what):
        raise CompletionError(f"{what} holds more than {MAX_ANSWER_VALUES} values")
    try:
        document = json.loads(
            text,
            parse_constant=_refuse_constant,
            parse_float=_finite_float,
            object_pairs_hook=_no_repeated_key,
        )
    except (ValueError, RecursionError):
        raise CompletionError(f"{what} is not valid JSON") from None
    _check_bounds(document, MAX_ANSWER_DEPTH, what)
    return document


def parse_answer(content: str) -> Any:
    """The JSON a model's message holds, or :class:`CompletionError`.

    The text must be one JSON document and nothing else: a code fence, a lead-in sentence or a
    second document is a refusal, since that is how a model that ignored the schema answers. A
    repeated key, ``NaN``, ``Infinity``, a number too large for a double and a string that holds a
    lone surrogate are refused, and so are nesting past :data:`MAX_ANSWER_DEPTH` and more than
    :data:`MAX_ANSWER_VALUES` values.
    """
    if not isinstance(content, str) or len(content) > MAX_RESPONSE_BYTES:
        raise CompletionError("the message is not text within the size cap")
    return _load(content, "the message")


def read_completion(raw: bytes) -> Completion:
    """Read the bytes of a chat completion, or raise :class:`CompletionError`.

    Reads at most :data:`MAX_RESPONSE_BYTES` bytes of UTF-8 JSON with the bounds of
    :func:`parse_answer`, and takes the first and only choice. A reply with no choice, more than one,
    no model name or no message is refused, and so is one whose model name is not printable text,
    since it is the identity the evidence states. A reply whose message has a ``refusal`` and no
    text is a :class:`Completion` with that refusal, not an error: the model answered, with a no.
    """
    if len(raw) > MAX_RESPONSE_BYTES:
        raise CompletionError("the reply is over the size cap")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise CompletionError("the reply is not UTF-8") from None
    document = _load(text, "the reply")
    if not isinstance(document, dict):
        raise CompletionError("the reply is not a JSON object")
    model = document.get("model")
    if (
        not isinstance(model, str)
        or not model
        or len(model) > MAX_MODEL_CHARACTERS
        or not model.isprintable()
    ):
        raise CompletionError("the reply names no model, or one that is not printable text")
    choices = document.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise CompletionError("the reply does not hold exactly one choice")
    choice = choices[0]
    message = choice.get("message")
    if not isinstance(message, dict):
        raise CompletionError("the choice holds no message")
    content = message.get("content")
    refusal = message.get("refusal")
    if refusal is not None and not isinstance(refusal, str):
        raise CompletionError("the refusal is not text")
    if content is None and refusal:
        content = ""
    if not isinstance(content, str):
        raise CompletionError("the message holds no text")
    finish = choice.get("finish_reason")
    if finish is not None and not isinstance(finish, str):
        raise CompletionError("the finish reason is not text")
    usage = document.get("usage")
    prompt_tokens = completion_tokens = None
    if isinstance(usage, dict):
        prompt_tokens = _int_claim(usage.get("prompt_tokens"))
        completion_tokens = _int_claim(usage.get("completion_tokens"))
    return Completion(
        model=model,
        content=content,
        finish_reason=finish or "",
        refusal=refusal or None,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
    )
