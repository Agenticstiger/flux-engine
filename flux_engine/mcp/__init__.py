# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The MCP server of ``fluxsim mcp`` (ADR 0045 section 6).

Tools over standard input and output that let a connected client list, read and, when the
person allows it, steer the living clones under one project root. The server is a thin client
of the engine facade (:mod:`flux_engine.engine`) and the clone stages: it reads no clone
directory itself and makes no digest or badge.

Importing this package loads no MCP SDK. The SDK, from the ``[mcp]`` extra, is imported inside
:func:`flux_engine.mcp.server.serve` and :func:`flux_engine.mcp.server.build_server` alone.
"""

from __future__ import annotations
