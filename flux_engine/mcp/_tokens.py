# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Single-use tokens for the two-step write tools (ADR 0045 section 6).

A prepare tool issues a token bound to the tool's name and the digest of its arguments, and to the
content the plan was made over (the digest of a bundle, a clone's identity and head); the matching
complete tool redeems it. Tokens live in this process's memory only, are redeemed once, expire after
:data:`TOKEN_SECONDS` and are gone when the server ends. A token that is presented is spent at once,
before anything else is checked, whether or not the call that presented it is accepted, so a
changed argument, or content that changed under the plan, needs a new prepare.
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Mapping, Optional

from flux_engine.core.digest import digest_of_document
from flux_engine.mcp._errors import ToolFailure

__all__ = ["MAX_OUTSTANDING", "TOKEN_SECONDS", "Spent", "TokenStore"]

#: How long a token can be redeemed after it was issued, in seconds.
TOKEN_SECONDS = 120.0
#: The most tokens held at once; the oldest is dropped past it.
MAX_OUTSTANDING = 64


@dataclass(frozen=True)
class _Entry:
    tool: str
    binding: str
    content: Mapping[str, Any]
    expires: float


def _binding(tool: str, arguments: Mapping[str, Any]) -> str:
    """The digest of a tool's name and arguments that a token is bound to."""
    return str(digest_of_document([tool, dict(arguments)], subject="mcp tool arguments"))


class Spent:
    """A token that was presented: it is gone from the store, and can be checked once more here."""

    def __init__(self, entry: _Entry) -> None:
        self._entry = entry

    @property
    def content(self) -> Mapping[str, Any]:
        """The content the plan was made over, as the prepare tool gave it."""
        return dict(self._entry.content)

    def verify(
        self, tool: str, arguments: Mapping[str, Any], content: Optional[Mapping[str, Any]] = None
    ) -> None:
        """Check the arguments and the content now at hand against what the token was issued for.

        A :class:`ToolFailure` for another tool, other arguments, or content that is not what the
        plan was made over (the failure names what moved, never its value).
        """
        entry = self._entry
        if entry.tool != tool or entry.binding != _binding(tool, arguments):
            raise ToolFailure("the token was issued for other arguments; prepare again")
        now = dict(content or {})
        moved = sorted(
            name
            for name in set(entry.content) | set(now)
            if entry.content.get(name) != now.get(name)
        )
        if moved:
            raise ToolFailure(f"{', '.join(moved)} changed since the plan was made; prepare again")


class TokenStore:
    """The tokens a server has issued and not yet seen again.

    *clock* is a function returning seconds that never go back (``time.monotonic`` by default);
    a test passes its own.
    """

    def __init__(
        self, clock: Callable[[], float] = time.monotonic, seconds: float = TOKEN_SECONDS
    ) -> None:
        self._clock = clock
        self._seconds = seconds
        self._entries: Dict[str, _Entry] = {}

    @property
    def seconds(self) -> float:
        """How long a token lasts."""
        return self._seconds

    def issue(
        self, tool: str, arguments: Mapping[str, Any], content: Optional[Mapping[str, Any]] = None
    ) -> str:
        """A new token for *tool* with *arguments*, and the *content* its plan was made over."""
        now = self._clock()
        for stale in [key for key, entry in self._entries.items() if entry.expires <= now]:
            del self._entries[stale]
        while len(self._entries) >= MAX_OUTSTANDING:
            del self._entries[next(iter(self._entries))]
        token = secrets.token_urlsafe(24)
        self._entries[token] = _Entry(
            tool, _binding(tool, arguments), dict(content or {}), now + self._seconds
        )
        return token

    def spend(self, token: str) -> Spent:
        """Take *token* out of the store, or refuse with a :class:`ToolFailure`.

        Refused: a token this server did not issue or has already spent, and one past its time.
        A token that is refused for being late is spent too. The caller checks the rest with
        :meth:`Spent.verify`, after it has validated its arguments.
        """
        entry = self._entries.pop(token, None) if isinstance(token, str) else None
        if entry is None:
            raise ToolFailure("the token is unknown or was already used; prepare again")
        if self._clock() >= entry.expires:
            raise ToolFailure("the token has expired; prepare again")
        return Spent(entry)

    def redeem(
        self,
        token: str,
        tool: str,
        arguments: Mapping[str, Any],
        content: Optional[Mapping[str, Any]] = None,
    ) -> None:
        """Spend *token* for *tool* with *arguments* and *content*, or refuse with a :class:`ToolFailure`.

        :meth:`spend` and then :meth:`Spent.verify`; the token is spent in every case.
        """
        self.spend(token).verify(tool, arguments, content)
