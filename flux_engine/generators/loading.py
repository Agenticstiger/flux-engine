# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Which declared generator plugins load, and whether each states what its bundle declares.

ADR 0032 section 3, steps 3 to 7, in the order the engine takes them. Each refusal comes before the
code it guards runs:

1. :func:`require_allowed`: a plugin the bundle names and the person did not name with
   ``--allow-generator`` is refused (``FLX-3119``). Nothing was looked up.
2. :func:`load_declared` resolves every declared plugin to one entry point of the plugin directory
   (``--generator-path``) whose code lies in it and outside the bundle directory, the state directory and the
   current directory (``FLX-3114`` to ``FLX-3117``), before it imports any of them.
3. Unless the command said ``--generator-sandbox none``, it picks the sandbox this machine can apply
   (``FLX-3126`` where there is none), then starts each plugin's worker under it, where the entry
   point is loaded and ``factory(options)`` called (:mod:`flux_engine.generators.sandbox`). With
   ``none`` it starts the same worker without a sandbox: a process of its own, never this one.
   Either way ``FLX-3118`` is the code that loaded not being the code that was checked.
4. :func:`check_statement` reads the plugin's ``statement(request)`` and refuses (``FLX-3120``)
   any part that differs from the declaration: the grade, the privacy account (its unit, its loss
   and its accounting), the model digest and the reproducibility.
5. A declaration that names its model by a full descriptor has its model read, in step 2 and before
   any plugin code runs, from the store the command names with ``--generator-store`` (``FLX-3128``
   when it names none), by its size and then its digest (``FLX-3801`` for a model that is missing,
   truncated, longer or changed by one byte; ADR 0040 section 4). :func:`hand_model` sends the bytes
   to the plugin's worker once its statement is checked, and the plugin's ``load_model(data)`` takes
   them there (``FLX-3129`` when it has none or it raises; ADR 0042 section 4 step 3).

A plugin directory holds wheels only, so a loaded plugin is never an editable install; the flag
is still carried, because a plan records it.
"""

from __future__ import annotations

import contextvars
import copy
import functools
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, TypeVar, Union, cast

from flux_engine.core.errors import FluxError
from flux_engine.generators import registry, sandbox
from flux_engine.generators.errors import FLX_3119, FLX_3120, FLX_3128, FLX_3129
from flux_engine.generators.registry import ResolvedGenerator
from flux_engine.generators.request import Request
from flux_engine.seam.coverage import printable
from flux_engine.seam.generators import GeneratorDeclaration
from flux_engine.store.descriptor import Descriptor

#: The workers :func:`load_declared` started inside the innermost :func:`closes_workers` call.
#: What a replay's scratch directory in the state directory is named with: ``mkdtemp(prefix=...)``.
REPLAY_SCRATCH_PREFIX = ".replay-"

_STARTED: contextvars.ContextVar[Optional[List[Any]]] = contextvars.ContextVar(
    "flux_generator_workers", default=None
)

_F = TypeVar("_F", bound=Callable[..., Any])


def closes_workers(function: _F) -> _F:
    """Run *function* so that every plugin worker loaded inside it ends when it returns or raises.

    A run asks its plugins for rows only while it runs; what it returns names them, it does not call
    them. So the workers, their pipes and their threads end with the call, whatever ends it.
    """

    @functools.wraps(function)
    def closing(*args: Any, **kwargs: Any) -> Any:
        started: List[Any] = []
        token = _STARTED.set(started)
        try:
            return function(*args, **kwargs)
        finally:
            _STARTED.reset(token)
            for worker in started:
                worker.close()

    return cast(_F, closing)


__all__ = [
    "REPLAY_SCRATCH_PREFIX",
    "closes_workers",
    "LoadedGenerator",
    "check_statement",
    "declared_statement",
    "hand_model",
    "load_declared",
    "require_allowed",
]

#: The longest a stated value is quoted in a refusal.
_SHOWN = 60


class ModelBytes:
    """A plugin's model as the engine read it from the store, held until it is handed over once."""

    __slots__ = ("descriptor", "_data")

    def __init__(self, descriptor: Descriptor, data: Union[bytes, bytearray]) -> None:
        self.descriptor = descriptor
        self._data: Optional[Union[bytes, bytearray]] = data

    def take(self) -> Optional[Union[bytes, bytearray]]:
        """The bytes, once: the engine keeps no copy after it hands them over."""
        data, self._data = self._data, None
        return data


@dataclass(frozen=True)
class LoadedGenerator:
    """A declared plugin that was allowed, resolved and loaded: the object ``factory`` returned.

    ``editable`` is always false: a plugin directory holds wheels only.
    """

    declaration: GeneratorDeclaration
    resolved: ResolvedGenerator
    plugin: Any
    #: How its worker runs: ``seatbelt``, ``bubblewrap`` or ``landlock`` for a sandboxed worker,
    #: ``none`` for a worker without a sandbox (``--generator-sandbox none``).
    sandbox: str = "none"
    #: What the plan records of how the worker ran: ``mechanism``, ``policyDigest`` and ``limits``.
    sandbox_record: Mapping[str, Any] = field(default_factory=dict)
    #: The model the engine read for it from the store, until :func:`hand_model` hands it over;
    #: ``None`` when its declaration names no model by a full descriptor.
    model: Optional[ModelBytes] = None

    @property
    def editable(self) -> bool:
        return self.resolved.editable

    @property
    def name(self) -> str:
        """What the plugin is called in a message: its entry-point name and its distribution."""
        distribution = f"{self.resolved.distribution} {self.resolved.version}"
        return f"{self.declaration.plugin} ({printable(distribution)})"


def require_allowed(declarations: Sequence[GeneratorDeclaration], allowed: Sequence[str]) -> None:
    """Refuse (``FLX-3119``) a declared plugin the command line did not name.

    There is no environment variable and no bundle key for the permission: a bundle is untrusted
    input, and the person who runs the command names each plugin they mean to run.
    """
    named = set(allowed)
    missing = sorted({item.plugin for item in declarations if item.plugin not in named})
    if not missing:
        return
    declared = ", ".join(sorted({item.plugin for item in declarations}))
    flags = " ".join(f"--allow-generator {name}" for name in missing)
    raise FluxError(
        FLX_3119,
        f"the bundle declares the generator plugin(s) {declared}, and this command allows "
        f"{', '.join(sorted(named)) or 'none'}; only the person running fluxsim decides whether "
        f"a plugin runs, after reviewing it, by adding {flags} to their own command; an agent "
        f"never adds it on its own judgement: it stops and asks that person, naming the plugin",
    )


def load_declared(
    declarations: Sequence[GeneratorDeclaration],
    allowed: Sequence[str],
    *,
    generator_path: Optional[Path] = None,
    forbidden_roots: Sequence[Path],
    state_directory: Optional[Path] = None,
) -> Dict[str, LoadedGenerator]:
    """Every declared plugin, loaded, by the ``exposeId`` it generates; ``{}`` when none is declared.

    The permission is checked for every plugin first, then every plugin is resolved (nothing is
    imported), then the sandbox is chosen, and only then is the first one imported, so a refusal of
    the third plugin never follows the code of the first. *allowed* says how they run
    (:class:`~flux_engine.generators.sandbox.AllowedGenerators`); a plain sequence of names means
    ``auto``.
    """
    if not declarations:
        return {}
    require_allowed(declarations, allowed)
    store = sandbox.store_of(allowed)
    _require_store(declarations, store, state_directory)
    resolved: List[ResolvedGenerator] = [
        registry.resolve(
            item.plugin,
            item.distribution,
            item.version,
            generator_path=generator_path,
            forbidden_roots=forbidden_roots,
        )
        for item in declarations
    ]
    from flux_engine.generators.sandbox import _host

    limits = _host.default_limits()
    mode = sandbox.mode_of(allowed)
    mechanism = (
        sandbox.NONE
        if mode == sandbox.NONE
        else _host.choose([item.plugin for item in declarations], mode)
    )
    models = _read_models(declarations, resolved, store)
    loaded: Dict[str, LoadedGenerator] = {}
    try:
        for item, found in zip(declarations, resolved, strict=True):
            distribution = f"{found.distribution} {found.version}"
            worker = _host.start(
                found,
                expose_id=item.expose_id,
                options=copy.deepcopy(dict(item.options)),
                name=f"{item.plugin} ({printable(distribution)})",
                mechanism=mechanism,
                limits=limits,
            )
            started = _STARTED.get()
            if started is not None:
                started.append(worker)
            loaded[item.expose_id] = LoadedGenerator(
                declaration=item,
                resolved=found,
                plugin=worker,
                sandbox=mechanism,
                sandbox_record={
                    "mechanism": mechanism,
                    "policyDigest": _host.policy_digest(mechanism),
                    "limits": _host.limits_document(limits),
                },
                model=models.get(item.expose_id),
            )
    except BaseException:
        for done in loaded.values():
            done.plugin.close()
        raise
    return loaded


def _require_store(
    declarations: Sequence[GeneratorDeclaration],
    store: Optional[Path],
    state_directory: Optional[Path] = None,
) -> None:
    """Refuse (``FLX-3128``) a declared model to hand over when the command named no usable store.

    No usable store is none at all, or one that is, or lies inside, the state directory: that is
    where the engine writes its runs, so it is not a place a person keeps models.
    """
    needing = sorted(item.expose_id for item in declarations if item.model is not None)
    if not needing:
        return
    if store is not None:
        state = Path(state_directory) if state_directory is not None else Path(".flux")
        if state.name.startswith(REPLAY_SCRATCH_PREFIX):
            # A replay works in a scratch directory inside the state directory; the rule is about
            # the state directory itself.
            state = state.parent
        resolved = store.resolve()
        inside = state.resolve()
        if resolved != inside and inside not in resolved.parents:
            return
        raise FluxError(
            FLX_3128,
            f"the generator plugin model store {printable(str(store))}, named for "
            f"{', '.join(repr(printable(name)) for name in needing)}, is, or lies inside, the "
            "state directory, where the engine writes its runs; keep models in a directory of "
            "their own and name it with --generator-store",
        )
    names = ", ".join(repr(printable(name)) for name in needing)
    raise FluxError(
        FLX_3128,
        f"the generator plugin of {names} is declared with a model the engine reads from an "
        "artefact store and hands to the plugin, and this command names no store; add "
        "--generator-store DIR, the directory that holds the model",
    )


def _read_models(
    declarations: Sequence[GeneratorDeclaration],
    resolved: Sequence[ResolvedGenerator],
    store: Optional[Path],
) -> Dict[str, ModelBytes]:
    """Each declared model, read from *store* by its size and then its digest (ADR 0040 section 4).

    Read before any plugin code runs, so a model that is missing, truncated, longer or changed by a
    byte refuses the command (``FLX-3801``) with nothing of the plugin imported. The refusal names
    the expose, the store, the digest and the check, and never a byte of the model.
    """
    from flux_engine.store.blobs import read_blob_buffer

    models: Dict[str, ModelBytes] = {}
    read: Dict[Descriptor, bytearray] = {}
    for item, found in zip(declarations, resolved, strict=True):
        if item.model is None:
            continue
        assert store is not None  # _require_store refused a declared model without one
        data = read.get(item.model)
        if data is not None:
            models[item.expose_id] = ModelBytes(item.model, data)
            continue
        try:
            data = read_blob_buffer(store, item.model)
        except FluxError as error:
            distribution = f"{found.distribution} {found.version}"
            raise FluxError(
                error.code,
                f"the model of {item.plugin} ({printable(distribution)}) for "
                f"{printable(item.expose_id)!r}: {error.detail}",
            ) from None
        read[item.model] = data
        models[item.expose_id] = ModelBytes(item.model, data)
    return models


def hand_model(loaded: LoadedGenerator) -> None:
    """Hand *loaded* the bytes of its model, once, after its statement was checked.

    Nothing happens for a plugin whose declaration names no model by a full descriptor, or whose
    model was handed over already. The plugin's ``load_model(data)`` takes the bytes in its worker;
    a plugin with no such method, or one whose method raises, is refused (``FLX-3129``) by the
    class of what it raised, never its text.
    """
    if loaded.model is None:
        return
    data = loaded.model.take()
    if data is None:
        return
    from flux_engine.generators.sandbox import _host

    where = f"{loaded.name} for {loaded.declaration.expose_id!r}"
    try:
        loaded.plugin.load_model(loaded.model.descriptor, data)
    except _host.NoModelHook:
        raise FluxError(
            FLX_3129,
            f"{where} was handed its model and has no load_model(data) method to take it",
        ) from None
    except _host.PluginRaised as error:
        raise FluxError(
            FLX_3129,
            f"{where} could not take its model ({type(error).__name__})",
        ) from None


def declared_statement(declaration: GeneratorDeclaration) -> Dict[str, Any]:
    """What the bundle says the plugin states: the declaration without its pin and its options."""
    document: Dict[str, Any] = {
        "grade": declaration.grade.value,
        "reproducibility": declaration.reproducibility,
    }
    if declaration.privacy is not None:
        document["privacy"] = declaration.privacy.to_document()
    if declaration.model_digest is not None:
        document["model"] = {"digest": declaration.model_digest}
    return document


def _flatten(document: Mapping[str, Any]) -> Dict[str, Any]:
    """*document* with its nested mappings as dotted names: ``privacy.epsilon``."""
    flat: Dict[str, Any] = {}
    for key, value in document.items():
        if isinstance(value, Mapping):
            for inner, item in value.items():
                flat[f"{key}.{inner}"] = item
        else:
            flat[str(key)] = value
    return flat


def _shown(value: Any) -> str:
    """What a plugin stated, as a refusal quotes it: scrubbed whole, then cut."""
    text = registry.plugin_text(repr(value))
    return text if len(text) <= _SHOWN else text[:_SHOWN] + "..."


def check_statement(loaded: LoadedGenerator, request: Request) -> None:
    """Refuse (``FLX-3120``) a plugin whose statement differs from its declaration, naming the parts.

    The plugin's ``statement(request)`` must return a mapping that holds the declaration's grade,
    its privacy account, its model digest and its reproducibility, and no more: a part the bundle
    does not declare is a part the plugin may not state.
    """
    declared = _flatten(declared_statement(loaded.declaration))
    try:
        stated = loaded.plugin.statement(request)
    except FluxError:
        raise
    except Exception as error:  # noqa: BLE001 (a plugin's own failure is its refusal, by name)
        raise FluxError(
            FLX_3120,
            f"{loaded.name} could not state what it rests on ({type(error).__name__})",
        ) from error
    if not isinstance(stated, Mapping):
        raise FluxError(
            FLX_3120,
            f"{loaded.name} stated a {type(stated).__name__}, not a mapping of its grade, "
            "its privacy account, its model digest and its reproducibility",
        )
    found = _flatten(stated)
    differing: List[str] = []
    for name in sorted(set(declared) | set(found)):
        if name not in found:
            differing.append(f"{name} (declared {_shown(declared[name])}, not stated)")
        elif name not in declared:
            differing.append(f"{name} (stated {_shown(found[name])}, not declared)")
        elif declared[name] != found[name] or type(declared[name]) is not type(found[name]):
            differing.append(
                f"{name} (declared {_shown(declared[name])}, stated {_shown(found[name])})"
            )
    if differing:
        raise FluxError(
            FLX_3120,
            f"{loaded.name} for {loaded.declaration.expose_id!r} states something other than "
            f"the bundle declares: {'; '.join(differing)}",
        )


def forbidden_roots(
    bundle_directory: Path, state_directory: Optional[Path], current: Optional[Path] = None
) -> List[Path]:
    """The directories a plugin's code may not lie under: the bundle, the state directory, the cwd."""
    roots = [Path(bundle_directory)]
    roots.append(Path(state_directory) if state_directory is not None else Path(".flux"))
    roots.append(Path.cwd() if current is None else current)
    return [root.resolve() for root in roots]
