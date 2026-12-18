# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Single-use tokens for the two-step write tools: a presented token is spent before anything else is checked."""

from __future__ import annotations

import secrets
import time
from typing import Any, Callable, Dict, Mapping, NamedTuple, Optional

from flux_engine.core.digest import digest_of_document
from flux_engine.mcp._errors import ToolFailure

__all__ = ["MAX_OUTSTANDING", "TOKEN_SECONDS", "Spent", "TokenStore"]

TOKEN_SECONDS = 120.0
MAX_OUTSTANDING = 64


class _Entry(NamedTuple):
    tool: str
    binding: str
    content: Mapping[str, Any]
    expires: float


def _binding(tool: str, arguments: Mapping[str, Any]) -> str:
    return str(digest_of_document([tool, dict(arguments)], subject="mcp tool arguments"))


class Spent:
    def __init__(self, entry: _Entry) -> None:
        self._entry = entry

    @property
    def content(self) -> Mapping[str, Any]:
        return dict(self._entry.content)

    def verify(
        self, tool: str, arguments: Mapping[str, Any], content: Optional[Mapping[str, Any]] = None
    ) -> None:
        old = self._entry.content
        if self._entry.tool != tool or self._entry.binding != _binding(tool, arguments):
            raise ToolFailure("the token was issued for other arguments; prepare again")
        new = dict(content or {})
        moved = sorted(key for key in {*old, *new} if old.get(key) != new.get(key))
        if moved:
            raise ToolFailure(f"{', '.join(moved)} changed since the plan was made; prepare again")


class TokenStore:
    """clock: monotonic seconds."""

    def __init__(
        self, clock: Callable[[], float] = time.monotonic, seconds: float = TOKEN_SECONDS
    ) -> None:
        self._clock = clock
        self._seconds = seconds
        self._entries: Dict[str, _Entry] = {}

    @property
    def seconds(self) -> float:
        return self._seconds

    def issue(
        self, tool: str, arguments: Mapping[str, Any], content: Optional[Mapping[str, Any]] = None
    ) -> str:
        now = self._clock()
        entries = self._entries
        for key in [k for k, e in entries.items() if e.expires <= now]:
            del entries[key]
        while len(entries) >= MAX_OUTSTANDING:
            entries.pop(next(iter(entries)))
        token = secrets.token_urlsafe(24)
        entries[token] = _Entry(
            tool, _binding(tool, arguments), dict(content or {}), now + self._seconds
        )
        return token

    def spend(self, token: str) -> Spent:
        """The token leaves the store at once, even when it is then refused."""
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
        self.spend(token).verify(tool, arguments, content)
