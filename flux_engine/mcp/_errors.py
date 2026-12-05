# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The one error a tool raises: a message fit to show a connected client."""

from __future__ import annotations

__all__ = ["ToolFailure"]


class ToolFailure(Exception):
    """A tool refused or failed; its text names no path outside the project root."""
