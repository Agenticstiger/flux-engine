# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

__all__ = ["ToolFailure"]


class ToolFailure(Exception):
    """str(failure) is shown to the client as is, so it must name no path outside the root."""
