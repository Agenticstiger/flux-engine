# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The protocol's constants, and the resource limits the worker lowers before any plugin code runs.

Standard library only: the worker imports it before anything else.
"""

from __future__ import annotations

import signal
import sys
from typing import Any, Dict, Mapping, Optional

__all__ = [
    "CPU_GRACE",
    "MODEL_LIMIT",
    "PROTOCOL",
    "REPLY_LIMIT",
    "REQUEST_LIMIT",
    "STDERR_CAP",
    "apply",
]

#: The worker's protocol, named in the engine's first frame and in the worker's first reply; both
#: ends refuse any other.
PROTOCOL = "flux-generator-worker/1"

#: The most bytes of one frame the engine sends the worker: a request, its columns and levels.
REQUEST_LIMIT = 4 << 20

#: The most bytes of one frame the worker sends the engine: one chunk of a column's values.
REPLY_LIMIT = 64 << 20

#: The most bytes of the one payload frame that carries a plugin's model to its worker: the cap of
#: the model's media type in the artefact store (``flux_engine.store.media``), which this module,
#: loaded by the worker before anything else, does not import.
MODEL_LIMIT = 1 << 30


#: The most bytes of standard error a worker may write, as the file size limit: a write past it
#: fails (the worker ignores ``SIGXFSZ``) instead of ending the worker. The pattern is the file size
#: limit of nsjail's ``--rlimit_fsize`` and of OpenSSH's ``sandbox-rlimit.c``.
STDERR_CAP = 1 << 20

#: Seconds between the soft CPU limit, where Linux sends ``SIGXCPU``, and the hard one, where it
#: sends ``SIGKILL``: with both at one value the kernel kills first and the engine cannot say why.
CPU_GRACE = 2


def _lower(resource: Any, which: int, value: int, spare: int = 0) -> int:
    """Lower the limits of *which* to *value* (the hard one *spare* above it), keeping any that is
    already lower; the new soft value."""
    soft, hard = resource.getrlimit(which)
    for current in (soft, hard):
        if current != resource.RLIM_INFINITY and current < value:
            value = current
    ceiling = value + spare
    if hard != resource.RLIM_INFINITY and hard < ceiling:
        ceiling = hard
    resource.setrlimit(which, (value, ceiling))
    return int(value)


def apply(limits: Mapping[str, Any]) -> Dict[str, Optional[int]]:
    """Lower the limits *limits* names; what each became, ``None`` where the platform has none.

    ``cpu`` seconds of CPU, ``nofile`` open descriptors, and ``addressSpace`` bytes where the platform
    enforces it (Linux; macOS accepts ``RLIMIT_AS`` and ignores it, so no number is claimed there).
    A file may not grow past :data:`STDERR_CAP` (``RLIMIT_FSIZE``, with ``SIGXFSZ`` ignored, so the
    one file the worker may write is its error file, held to that size) and no core is written.
    The hard CPU limit lies :data:`CPU_GRACE` seconds past the soft one.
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
    ignored = getattr(signal, "SIGXFSZ", None)
    if ignored is not None:
        signal.signal(ignored, signal.SIG_IGN)
    done["fsize"] = _lower(resource, resource.RLIMIT_FSIZE, STDERR_CAP)
    done["core"] = _lower(resource, resource.RLIMIT_CORE, 0)
    cpu = limits.get("cpu")
    if type(cpu) is int and cpu > 0:
        done["cpu"] = _lower(resource, resource.RLIMIT_CPU, cpu, CPU_GRACE)
    nofile = limits.get("nofile")
    if type(nofile) is int and nofile > 0:
        done["nofile"] = _lower(resource, resource.RLIMIT_NOFILE, nofile)
    space = limits.get("addressSpace")
    if type(space) is int and space > 0 and sys.platform.startswith("linux"):
        done["addressSpace"] = _lower(resource, resource.RLIMIT_AS, space)
    return done
