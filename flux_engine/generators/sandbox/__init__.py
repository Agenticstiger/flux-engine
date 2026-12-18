# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A generator plugin runs in a worker of its own, under the platform's deny-default sandbox.

``--generator-sandbox`` says how a plugin runs, and the person running ``fluxsim`` decides it:

* ``auto``, the default: in a worker process the engine starts under macOS's Seatbelt, or on Linux under
  bubblewrap when a probe run of it works, else under the worker's own Landlock and seccomp
  confinement. The worker may read the interpreter, its installation directories, the engine's package
  and the plugin's own directory, may write nothing but ``/dev/null``, and has no network, no other
  process and no environment beyond ``PATH``, ``LC_ALL`` and ``TZ``. Where none of them can be applied
  (Windows, or a machine where every probe fails) the command is refused before any plugin code runs.
* ``none``: in the same worker, started as an unconfined process of its own: the plugin has the rights
  of the person running it, but is never loaded into the engine's process, and it is the one way to
  run a plugin where no sandbox can be applied (Windows). The plan records it, and so does
  ``EVIDENCE.md``.

There is no environment variable and no bundle key for it: like ``--allow-generator`` it is the word of
the person on their own command line. The choice travels with the allowed names, as
:class:`AllowedGenerators`, so every stage hands it on unchanged; a plain sequence of names means
``auto``. So does ``--generator-store``, the artefact store a plugin's model is read from (ADR 0040):
also the person's word, never a bundle's.

The worker (:mod:`._worker`), its protocol (:mod:`._wire`, :mod:`._limits`) and the Linux confinement
(:mod:`._linux`) import the standard library only. This module imports nothing heavier, so the worker
loads it first; :mod:`._host`, which starts and talks to the worker, loads only when a plugin runs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Optional, Tuple

__all__ = [
    "AUTO",
    "MECHANISMS",
    "MODES",
    "NONE",
    "AllowedGenerators",
    "mode_of",
    "store_of",
]

#: Run the plugin in a sandboxed worker, under the first sandbox a probe shows working here.
AUTO = "auto"
#: Run the plugin in an unconfined worker process of its own, never in the engine's process.
NONE = "none"
#: The sandboxes a worker runs under, as ``--generator-sandbox``, the plan and ``EVIDENCE.md`` name them.
MECHANISMS: Tuple[str, ...] = ("seatbelt", "bubblewrap", "landlock")
#: What ``--generator-sandbox`` takes: ``auto``, one sandbox by name (refused where it does not work),
#: or ``none``.
MODES: Tuple[str, ...] = (AUTO, *MECHANISMS, NONE)

#: What a sequence of allowed names that says nothing more means.
DEFAULT_MODE = AUTO


class AllowedGenerators(Tuple[str, ...]):
    """The plugins a command allows (``--allow-generator``), how they run (``--generator-sandbox``)
    and where their models are read from (``--generator-store``).

    A tuple of entry-point names, so every stage that takes a sequence of names takes it, with the
    sandbox mode and the store beside them. ``sandbox`` ``None`` means the default
    (:data:`DEFAULT_MODE`); ``store`` ``None`` means the command named no store.
    """

    sandbox: Optional[str]
    store: Optional[Path]

    def __new__(
        cls,
        names: Iterable[str] = (),
        sandbox: Optional[str] = None,
        store: Optional[Any] = None,
    ) -> "AllowedGenerators":
        if sandbox is not None and sandbox not in MODES:
            raise ValueError(f"the generator sandbox is one of {', '.join(MODES)}, not {sandbox!r}")
        made = super().__new__(cls, tuple(names))
        made.sandbox = sandbox
        made.store = None if store is None else Path(store)
        return made

    def __reduce__(self) -> Any:
        return (AllowedGenerators, (tuple(self), self.sandbox, self.store))

    def __repr__(self) -> str:
        return f"AllowedGenerators({tuple(self)!r}, sandbox={self.sandbox!r}, store={self.store!r})"


def mode_of(allowed: Iterable[str]) -> str:
    """One of :data:`MODES`: what *allowed* says, or the default when it says nothing."""
    mode = getattr(allowed, "sandbox", None)
    return mode if mode in MODES else DEFAULT_MODE


def store_of(allowed: Iterable[str]) -> Optional[Path]:
    """The store *allowed* names for plugins' models, or ``None`` when it names none."""
    store = getattr(allowed, "store", None)
    return store if isinstance(store, Path) else None
