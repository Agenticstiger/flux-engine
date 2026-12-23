# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Groundwork for the FLUX engine's planned model-assisted mode: what it needs to know about a model.

The mode is planned and ships in no release, and this distribution is not published. A
deterministic run, a clone in the deterministic mode
and every other ``fluxsim`` command read none of it, need no model and import nothing from
here: the core loads this package only when a command that needs it runs
(:func:`flux_engine.api.agentic.load_agentic_distribution`), after checking that it is
installed in the environment and not found on the current directory.

What it holds so far:

* :mod:`flux_engine_agentic.endpoint`: the loopback rule, one strict parser for the address of
  a model server.
* :mod:`flux_engine_agentic.probe`: ``GET /v1/models`` to the ports of a probe list on
  ``127.0.0.1``, and what each server reported.
* :mod:`flux_engine_agentic.chat`, :mod:`flux_engine_agentic.client` and
  :mod:`flux_engine_agentic.conformance`: the model client (a schema on every call, one deadline,
  a token budget, typed records of what did not answer) and the check a server passes before a
  clone would start.
* :mod:`flux_engine_agentic.runner`, :mod:`flux_engine_agentic.outcomes`,
  :mod:`flux_engine_agentic.driver` and :mod:`flux_engine_agentic.skills`: the skill runner, the
  store of every call's outcome, the driver a clone asks for each tick's calls, and the scenario
  and archetype skills. No ``fluxsim`` command uses them yet.
* :mod:`flux_engine_agentic.outcomes_folder`: a clone's recorded outcomes in a folder, to replay the
  clone on another machine.
* :mod:`flux_engine_agentic.cli`: ``fluxsim models``.

It imports the Python standard library and the engine, nothing else. It contacts a loopback
address and no other, downloads no model and no server, and sends no usage or crash report.
Importing the package does nothing: no thread, no socket and no file.
"""

from __future__ import annotations

from typing import Any

__all__ = ["__version__"]


def __getattr__(name: str) -> Any:
    # Read on first use, as the engine's own ``__version__`` is: importing the package costs
    # nothing, and ``importlib.metadata`` is not loaded until someone asks for the version.
    if name == "__version__":
        from importlib import metadata

        # The local keeps the name __version__, as flux_engine's does.
        try:
            __version__ = metadata.version("flux-engine-agentic")
        except metadata.PackageNotFoundError:  # pragma: no cover - a source tree
            __version__ = "0.20.0"
        globals()["__version__"] = __version__
        return __version__
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
