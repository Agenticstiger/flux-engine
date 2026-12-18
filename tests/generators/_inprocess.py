# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Import a resolved plugin in the test's own process, for tests only.

The engine never imports a plugin in its own process: only the plugin's sandboxed worker does
(ADR 0042). The tests of the registry and of the plugin finder still need the import the worker
makes, where they can see ``sys.meta_path`` and ``sys.modules``, and the parity tests compare a
worker's answers with the plugin's own. This is that import: the worker's steps (the plugin finder
admits the plugin's directory, the entry point loads, the loaded module's file is checked with
:func:`flux_engine.generators.registry.check_origin`), with the refusals the worker's are
compared against.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType
from typing import Any, Optional

from flux_engine.core.errors import FluxError
from flux_engine.generators import _finder, registry
from flux_engine.generators.errors import FLX_3124
from flux_engine.seam.coverage import printable


def _module_file(loaded: Any) -> Optional[Path]:
    module: Optional[ModuleType]
    if isinstance(loaded, ModuleType):
        module = loaded
    else:
        module = sys.modules.get(str(getattr(loaded, "__module__", "")))
    file = getattr(module, "__file__", None)
    if not isinstance(file, str):
        return None
    try:
        return Path(file).resolve()
    except (OSError, RuntimeError):
        return None


def load(resolved: registry.ResolvedGenerator, *, expose_id: Optional[str] = None) -> Any:
    """Import the entry point of *resolved* here, then check that the checked code is what loaded.

    ``FLX-3124`` for an exception raised while importing, naming *expose_id* when it is given, and
    ``FLX-3118`` for a module file that is not the code :func:`~flux_engine.generators.registry.resolve`
    checked.
    """
    _finder.admit(
        resolved.install_root,
        registry.normalize_distribution(resolved.distribution),
        resolved.import_names,
    )
    try:
        loaded = resolved.entry_point.load()
    except Exception as error:  # noqa: BLE001 (a plugin's own failure is its refusal, by name)
        extra = (
            registry.missing_module_text(resolved, error)
            if isinstance(error, ModuleNotFoundError)
            else ""
        )
        raise FluxError(
            FLX_3124,
            f"{registry.plugin_label(resolved, expose_id)}: importing the module "
            f"{printable(resolved.value)} failed ({registry.failure_text(error)}){extra}",
        ) from error
    registry.check_origin(resolved, _module_file(loaded))
    return loaded
