# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Single-use tokens for the two-step write tools (ADR 0045 section 6).

A prepare tool issues a token bound to the tool's name and the digest of its arguments; the
matching complete tool redeems it. Tokens live in this process's memory only, are redeemed once,
expire after :data:`TOKEN_SECONDS` and are gone when the server ends. A token that is presented
is spent, whether or not the call that presented it was accepted, so a changed argument needs a
new prepare.
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Mapping

from flux_engine.core.digest import digest_of_document
from flux_engine.mcp._errors import ToolFailure

__all__ = ["MAX_OUTSTANDING", "TOKEN_SECONDS", "TokenStore"]

#: How long a token can be redeemed after it was issued, in seconds.
TOKEN_SECONDS = 120.0
#: The most tokens held at once; the oldest is dropped past it.
MAX_OUTSTANDING = 64


@dataclass(frozen=True)
class _Entry:
    tool: str
    binding: str
    expires: float


def _binding(tool: str, arguments: Mapping[str, Any]) -> str:
    """The digest of a tool's name and arguments that a token is bound to."""
    return str(digest_of_document([tool, dict(arguments)], subject="mcp tool arguments"))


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

    def issue(self, tool: str, arguments: Mapping[str, Any]) -> str:
        """A new token for *tool* with *arguments*."""
        now = self._clock()
        for stale in [key for key, entry in self._entries.items() if entry.expires <= now]:
            del self._entries[stale]
        while len(self._entries) >= MAX_OUTSTANDING:
            del self._entries[next(iter(self._entries))]
        token = secrets.token_urlsafe(24)
        self._entries[token] = _Entry(tool, _binding(tool, arguments), now + self._seconds)
        return token

    def redeem(self, token: str, tool: str, arguments: Mapping[str, Any]) -> None:
        """Spend *token* for *tool* with *arguments*, or refuse with a :class:`ToolFailure`.

        Refused: a token this server did not issue or has already spent, one past its time, and
        one issued for another tool or other arguments. The token is spent in every case.
        """
        entry = self._entries.pop(token, None) if isinstance(token, str) else None
        if entry is None:
            raise ToolFailure("the token is unknown or was already used; prepare again")
        if self._clock() >= entry.expires:
            raise ToolFailure("the token has expired; prepare again")
        if entry.tool != tool or entry.binding != _binding(tool, arguments):
            raise ToolFailure("the token was issued for other arguments; prepare again")
