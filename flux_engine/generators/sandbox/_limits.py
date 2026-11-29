# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The protocol's constants, and the resource limits the worker lowers before any plugin code runs.

Standard library only: the worker imports it before anything else.
"""

from __future__ import annotations

import sys
from typing import Any, Dict, Mapping, Optional

__all__ = ["PROTOCOL", "REPLY_LIMIT", "REQUEST_LIMIT", "apply"]

#: The worker's protocol, named in the engine's first frame and in the worker's first reply; both
#: ends refuse any other.
PROTOCOL = "flux-generator-worker/1"

#: The most bytes of one frame the engine sends the worker: a request, its columns and levels.
REQUEST_LIMIT = 4 << 20

#: The most bytes of one frame the worker sends the engine: one chunk of a column's values.
REPLY_LIMIT = 64 << 20


def _lower(resource: Any, which: int, value: int) -> int:
    """Lower both limits of *which* to *value*, keeping one that is already lower; the new value."""
    soft, hard = resource.getrlimit(which)
    for current in (soft, hard):
        if current != resource.RLIM_INFINITY and current < value:
            value = current
    resource.setrlimit(which, (value, value))
    return int(value)


def apply(limits: Mapping[str, Any]) -> Dict[str, Optional[int]]:
    """Lower the limits *limits* names; what each became, ``None`` where the platform has none.

    ``cpu`` seconds of CPU, ``nofile`` open descriptors, and ``addressSpace`` bytes where the platform
    enforces it (Linux; macOS accepts ``RLIMIT_AS`` and ignores it, so no number is claimed there).
    A file may not grow (``RLIMIT_FSIZE`` 0) and no core is written.
    """
    done: Dict[str, Optional[int]] = {
        "cpu": None,
        "fsize": None,
        "core": None,
        "nofile": None,
        "addressSpace": None,
    }
    try:
        import resource
    except ImportError:  # no resource limits on this platform
        return done
    done["fsize"] = _lower(resource, resource.RLIMIT_FSIZE, 0)
    done["core"] = _lower(resource, resource.RLIMIT_CORE, 0)
    cpu = limits.get("cpu")
    if type(cpu) is int and cpu > 0:
        done["cpu"] = _lower(resource, resource.RLIMIT_CPU, cpu)
    nofile = limits.get("nofile")
    if type(nofile) is int and nofile > 0:
        done["nofile"] = _lower(resource, resource.RLIMIT_NOFILE, nofile)
    space = limits.get("addressSpace")
    if type(space) is int and space > 0 and sys.platform.startswith("linux"):
        done["addressSpace"] = _lower(resource, resource.RLIMIT_AS, space)
    return done
