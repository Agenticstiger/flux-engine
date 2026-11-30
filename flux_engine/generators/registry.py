# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Which generator plugins are installed, which one a bundle means, and loading it.

A third-party generator registers under an entry-point group, without touching
the engine::

    [project.entry-points."flux_engine.generators"]
    learned = "my_package.plugin:factory"

A plugin and its dependencies are installed, as wheels only, into a plugin directory the person
names with ``--generator-path DIR`` (``pip install --only-binary :all: --target DIR <plugin>``).
That directory is never put on ``sys.path`` and is never a site directory, so no ``.pth`` file in
it runs and no import the engine makes finds a module in it. A plugin found in the engine's own
environment is refused: its ``.pth`` files run in every interpreter of that environment, before
any check here.

Four things are kept apart, in the order the engine needs them:

* :func:`available` lists every entry point of the plugin directory, without importing any of
  them, and any it finds in the engine's environment, marked refused (``fluxsim plugins`` calls
  it). It gives each the reason :func:`resolve` would refuse it for.
* :func:`resolve` turns a declared ``(name, distribution, version)`` into exactly one entry point
  of the plugin directory, and refuses before anything is imported unless no ``sys.path`` entry
  is the directory or lies inside it, the directory is not a site directory and does not hold or
  lie under one, every distribution in it has a ``RECORD`` that lists no ``.pth`` file, no
  ``sitecustomize`` or ``usercustomize`` module, and no path that is absolute, holds ``..`` or
  leaves the directory, the plugin's top-level module is listed in its own, and no top-level name
  of the plugin is one the engine can already import.
* :func:`load` lets the plugin, and only the plugin and the distributions it requires that the
  directory holds, import from the directory, imports the entry point and then checks that what
  loaded is the code :func:`resolve` checked.
* Nothing here reads a bundle, a state directory or a module path: the only source is the
  entry points of the group, and a name is never a module path.

Why the checks: ``importlib.metadata`` finds a ``.dist-info`` directory anywhere it is told to
look, so one beside a bundle advertises an entry point, and ``python -m`` puts the current
directory first on ``sys.path``, so a package there shadows an installed one. The directory is
read with ``importlib.metadata.distributions(path=[DIR])`` and is reached by imports only through
a ``sys.meta_path`` finder (:class:`_PluginFinder`) placed after the engine's own finders. It
answers a top-level import of a name the plugin or its declared dependency closure provides, and
nothing else, and it has no ``find_distributions``, so the directory's metadata never reaches
``importlib.metadata.entry_points()`` or ``distributions()``. A module of the same name that the
engine's environment provides wins the import, and the check after it catches that for the plugin.

The trust model while a plugin still loads in the engine's process: the person trusts the plugin
they allow and the distributions it declares, as they trust a plugin installed beside the engine.
An import the engine itself makes, of a name from that closure that its environment lacks, can
still reach the closure; the checks in :func:`resolve` keep the names of the engine's own
dependencies out of it.

Every name, version and path a refusal quotes comes from an environment, a
bundle or a distribution, so each goes through :func:`printable` first.

Standard library only.
"""

from __future__ import annotations

import csv
import importlib.abc
import importlib.machinery
import json
import os
import re
import site
import sys
import sysconfig
from dataclasses import dataclass, field
from importlib import invalidate_caches, machinery, metadata
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

from flux_engine.core.credentials import MASK, dsn_secret_values
from flux_engine.core.errors import FluxError
from flux_engine.generators.errors import FLX_3114, FLX_3115, FLX_3116, FLX_3117, FLX_3118, FLX_3124
from flux_engine.seam.coverage import printable
from flux_engine.sinks._secrets import scrub

__all__ = [
    "ENTRY_POINT_GROUP",
    "GeneratorInfo",
    "ResolvedGenerator",
    "available",
    "load",
    "normalize_distribution",
    "resolve",
]

#: The entry-point group third-party generator plugins register under.
ENTRY_POINT_GROUP = "flux_engine.generators"

#: What an entry-point name may be: never a module path, a file or a reference.
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")

_SEPARATORS = re.compile(r"[-_.]+")

#: What an entry-point value may be: a dotted module path, then optionally ``:`` and a dotted
#: attribute path, then optionally ``[extras]``, as ``importlib.metadata`` reads it. Read here and not through ``EntryPoint.module``, which asserts on a value that
#: does not match its own, looser pattern.
_IDENTIFIER = r"[^\W\d]\w*"
_ENTRY_VALUE = re.compile(
    rf"(?P<module>{_IDENTIFIER}(?:\.{_IDENTIFIER})*)"
    rf"(?:\s*:\s*(?P<attr>{_IDENTIFIER}(?:\.{_IDENTIFIER})*))?(?:\s*\[[^\]\x00]*\])?"
)

#: The name a requirement line starts with, as the code reads it: markers, extras and version
#: specifiers after it are ignored, so a set of names built from it is a superset.
_REQUIREMENT_NAME = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)")

#: What reading a file of a distribution can raise when the file is not what it should be.
_UNREADABLE = (OSError, ValueError, UnicodeError, csv.Error)

#: What reading ``entry_points.txt`` can raise on top of that: a line without ``=`` makes
#: ``importlib.metadata`` raise ``TypeError``, and an entry point whose value is not a module
#: path makes it assert.
_ENTRY_POINTS_UNREADABLE = (*_UNREADABLE, TypeError, AssertionError, AttributeError)

#: Modules python imports by itself when it starts, which a plugin directory may not hold.
_START_UP_MODULES = ("sitecustomize", "usercustomize")

#: Import names of the engine's dependencies that differ from the name of the distribution that
#: provides them (``pyyaml`` provides ``yaml``, ``openlineage-python`` provides ``openlineage``,
#: ``flux-sim-engine`` provides ``flux_engine``). A dependency whose import name is its
#: distribution name is found through :func:`_engine_requirement_names`.
_ENGINE_IMPORT_NAMES = frozenset({"flux_engine", "openlineage", "yaml"})

_ENVIRONMENT_REFUSAL = (
    "installed in the engine's own environment, where its .pth files would run in every "
    "interpreter of it; it belongs in a plugin directory named with --generator-path"
)

_DEPENDENCY_ADVICE = (
    "install the plugin with 'pip install --only-binary :all: --no-deps --target DIR' and its "
    "own dependencies only"
)


@dataclass(frozen=True)
class GeneratorInfo:
    """One generator entry point ``fluxsim plugins`` lists, found without importing it.

    *refusal* is empty for a plugin :func:`resolve` can accept, and otherwise says why it cannot.
    """

    name: str
    value: str
    distribution: str
    version: str
    refusal: str = ""

    @property
    def source(self) -> str:
        return f"{self.distribution} {self.version}".strip() or "entry point"

    def as_document(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "value": self.value,
            "distribution": self.distribution,
            "version": self.version,
            "refusal": self.refusal,
        }


@dataclass(frozen=True)
class ResolvedGenerator:
    """An entry point that passed :func:`resolve`; :func:`load` imports it."""

    name: str
    value: str
    distribution: str
    version: str
    #: The plugin directory that holds the distribution.
    install_root: Path
    #: The top-level package directory, or the module file of a single-file
    #: module, that was checked.
    package_root: Optional[Path]
    #: Every file the distribution's ``RECORD`` lists, resolved.
    record: FrozenSet[Path] = frozenset()
    #: The top-level names the plugin directory may serve to an import: those of the plugin and
    #: of each distribution in the directory that it requires, directly or not.
    import_names: FrozenSet[str] = frozenset()
    entry_point: Any = field(default=None, compare=False, repr=False)

    @property
    def editable(self) -> bool:
        """Always false: a plugin directory holds wheels, and an editable install is refused.

        Kept because a plan records the flag of each plugin it ran.
        """
        return False


def normalize_distribution(name: str) -> str:
    """A distribution name as PEP 503 normalizes it: lower case, runs of ``-_.`` as ``-``."""
    return _SEPARATORS.sub("-", name).lower()


class _Unreadable(Exception):
    """A file of a distribution cannot be read; *what* names it, *label* the distribution."""

    def __init__(self, what: str, label: str = "") -> None:
        super().__init__(what)
        self.what = what
        self.label = label


def _resolved(path: Any) -> Optional[Path]:
    try:
        return Path(path).resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _directory_of(generator_path: Optional[Path]) -> Optional[Path]:
    if generator_path is None:
        return None
    return _resolved(generator_path)


def _text(dist: Any, filename: str) -> Optional[str]:
    """The text of *filename* in the distribution's metadata, ``None`` when it has none."""
    try:
        return dist.read_text(filename)
    except _UNREADABLE:
        raise _Unreadable(filename) from None


def _entry_module(point: Any) -> str:
    """The module an entry point names, or empty when its value is not ``module:attribute``."""
    found = _ENTRY_VALUE.fullmatch(str(getattr(point, "value", "")).strip())
    if not found:
        return ""
    # ``\w`` also matches characters no name may hold, such as a superscript digit.
    path = found.group("module") + "." + (found.group("attr") or "_")
    return found.group("module") if all(part.isidentifier() for part in path.split(".")) else ""


def _group_entry_points(dist: Any) -> Tuple[Any, ...]:
    """The entry points of the group *dist* registers; raises :class:`_Unreadable`.

    An ``entry_points.txt`` that cannot be parsed, or that gives one of the group a value which is
    not ``module:attribute``, is unreadable: nothing of it is trusted.
    """
    try:
        points = tuple(point for point in dist.entry_points if point.group == ENTRY_POINT_GROUP)
        if not all(_entry_module(point) for point in points):
            raise _Unreadable("entry_points.txt")
    except _ENTRY_POINTS_UNREADABLE:
        raise _Unreadable("entry_points.txt") from None
    return points


def _distribution_name(dist: Any) -> str:
    if dist is None:
        return ""
    try:
        return str(dist.metadata["Name"] or "")
    except _UNREADABLE:
        return ""


def _distribution_version(dist: Any) -> str:
    if dist is None:
        return ""
    try:
        return str(dist.version or "")
    except _UNREADABLE:
        return ""


def _metadata_directory(dist: Any) -> Optional[Path]:
    """Where the distribution's metadata directory is, or ``None`` when it is not a directory.

    ``importlib.metadata`` offers no public name for it; its file-system
    distribution keeps it as ``_path``.
    """
    path = getattr(dist, "_path", None)
    if path is None:
        return None
    return _resolved(path)


def _environment_entry_points(directory: Optional[Path]) -> List[Tuple[Any, Any]]:
    """The entry points of the group the engine's own environment offers.

    One whose metadata lies under the plugin directory is left out: it is that directory's, found
    only because the directory is on ``sys.path`` (which :func:`resolve` refuses on its own).
    A distribution whose metadata cannot be read is skipped.
    """
    found: List[Tuple[Any, Any]] = []
    seen: Set[str] = set()
    try:
        for dist in metadata.distributions():
            try:
                name = normalize_distribution(_distribution_name(dist))
                if name and name in seen:
                    continue
                seen.add(name)
                points = _group_entry_points(dist)
            except _Unreadable:
                continue
            where = _metadata_directory(dist)
            if directory is not None and where is not None and _under(where, directory):
                continue
            found.extend((point, dist) for point in points)
    except _UNREADABLE:
        pass
    return found


def _is_editable(dist: Any) -> bool:
    """``dir_info.editable`` of the distribution's ``direct_url.json``, true or not."""
    if dist is None:
        return False
    try:
        text = dist.read_text("direct_url.json")
        document = json.loads(text) if text else None
    except (OSError, ValueError):
        return False
    if not isinstance(document, dict):
        return False
    dir_info = document.get("dir_info")
    return isinstance(dir_info, dict) and dir_info.get("editable") is True


def _under(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _label_of(name: str, version: str) -> str:
    shown = printable(name) or "an unnamed distribution"
    shown_version = printable(version)
    return f"{shown} {shown_version}" if shown_version else shown


def _label(dist: Any) -> str:
    return _label_of(_distribution_name(dist), _distribution_version(dist))


def _known_names(entries: Sequence[Tuple[Any, Any]]) -> str:
    names = sorted({point.name for point, _ in entries})
    return ", ".join(printable(name) for name in names) if names else "none"


def _record_rows(text: str) -> List[str]:
    try:
        return [_script_path(row[0]) for row in csv.reader(text.splitlines()) if row and row[0]]
    except _UNREADABLE:
        raise _Unreadable("RECORD") from None


def _record_paths(dist: Any) -> List[str]:
    """The path column of the distribution's ``RECORD``, as written.

    Read here and not through ``Distribution.files``, which leaves out a file that is not on
    disk: a path the ``RECORD`` lists is checked whether or not the file exists.
    """
    text = _text(dist, "RECORD")
    return _record_rows(text) if text else []


#: How ``pip install --target`` lists a console script: relative to the home scheme it installs
#: into before it moves the files, so the script it lists as ``../../bin/NAME`` lies at
#: ``bin/NAME`` in the plugin directory.
_PIP_TARGET_SCRIPT = re.compile(r"^\.\./\.\./bin/([^/\\]+)$")


def _script_path(raw: str) -> str:
    """*raw*, with pip's ``../../bin/NAME`` for a console script read as ``bin/NAME``."""
    found = _PIP_TARGET_SCRIPT.match(raw)
    return f"bin/{found.group(1)}" if found and found.group(1) not in ("", ".", "..") else raw


def _record_problem(dist: Any, directory: Path) -> Optional[str]:
    """Why the distribution may not sit in the plugin directory, or ``None`` when it may.

    Its ``RECORD`` must exist and list no ``.pth`` file, no ``sitecustomize`` or ``usercustomize``
    module or package, and no path that is absolute, holds a ``..`` component or resolves outside
    *directory*. An editable install is refused too: the directory holds wheels only. Raises
    :class:`_Unreadable` when the ``RECORD`` cannot be read.
    """
    if _is_editable(dist):
        return "is an editable install, and a plugin directory holds wheels only"
    text = _text(dist, "RECORD")
    if text is None:
        return "has no RECORD, so nothing says which files it installed"
    for raw in _record_rows(text):
        parts = [part for part in re.split(r"[\\/]", raw) if part not in ("", ".")]
        shown = printable(raw)
        if raw.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", raw):
            return f"lists the absolute path {shown} in its RECORD"
        if ".." in parts:
            return f"lists {shown} in its RECORD, a path with a '..' component"
        target = _resolved(directory / raw)
        if target is None:
            return f"lists {shown} in its RECORD, a path that cannot be resolved"
        if not _under(target, directory):
            return f"lists {shown} in its RECORD, a path that leaves the plugin directory"
        if parts and parts[-1].lower().endswith(".pth"):
            return f"lists the .pth file {shown} in its RECORD, which python would run at start-up"
        for index, part in enumerate(parts):
            stem = part.lower() if index < len(parts) - 1 else part.lower().split(".", 1)[0]
            if stem in _START_UP_MODULES:
                return f"lists {shown} in its RECORD, a {stem} module python would run at start-up"
    return None


def _top_level_names(dist: Any) -> List[str]:
    """The names *dist* can be imported as: ``top_level.txt`` and the head of each RECORD path.

    Both are read and joined, because neither is complete alone: ``top_level.txt`` is written by
    the builder and a wheel need not have one, the ``RECORD`` is what is installed. A head
    ``bin`` is a console script's directory, not a package, unless ``bin/__init__.py`` is listed.
    Only a name ``import`` can spell counts (``str.isidentifier``): a directory such as
    ``numpy.libs``, which wheels with bundled shared libraries ship, is no top-level name.
    Raises :class:`_Unreadable`.
    """
    names: Set[str] = set()
    text = _text(dist, "top_level.txt")
    if text:
        names.update(line.strip() for line in text.splitlines() if line.strip())
    listed = set()
    for raw in _record_paths(dist):
        parts = [part for part in re.split(r"[\\/]", raw) if part not in ("", ".", "..")]
        if not parts:
            continue
        listed.add(tuple(parts))
        head = parts[0]
        if head.endswith((".dist-info", ".data", ".egg-info")) or head == "__pycache__":
            continue
        names.add(head.split(".", 1)[0] if len(parts) == 1 else head)
    if ("bin", "__init__.py") not in listed:
        names.discard("bin")
    return sorted(name for name in names if name.isidentifier())


def _requirement_names(dist: Any) -> List[str]:
    """The normalized names a distribution requires (``Requires-Dist``), markers and extras ignored."""
    try:
        requirements = dist.requires or []
    except _UNREADABLE:
        raise _Unreadable("METADATA") from None
    names = []
    for requirement in requirements:
        found = _REQUIREMENT_NAME.match(requirement)
        if found:
            names.append(normalize_distribution(found.group(1)))
    return names


def _engine_requirement_names() -> FrozenSet[str]:
    """The normalized names of every requirement of the engine, optional extras included."""
    try:
        owners = metadata.packages_distributions().get("flux_engine")
    except _UNREADABLE:
        owners = None
    names = set()
    for owner in owners or ["flux-sim-engine"]:
        try:
            requirements = metadata.requires(owner) or []
        except (metadata.PackageNotFoundError, *_UNREADABLE):
            continue
        for requirement in requirements:
            found = _REQUIREMENT_NAME.match(requirement)
            if found:
                names.add(normalize_distribution(found.group(1)))
    return frozenset(names)


def _engine_optional_names() -> FrozenSet[str]:
    """The names the engine imports when they are present and does without when they are not.

    Read from the engine's own tables, so no list here goes stale: the import names and
    distribution names of the optional sink libraries, the backends ``describe`` probes for, the
    agentic extension, and ``fastavro``, which the Kafka sink's serializer imports. Imported here
    and not at module level, so listing plugins does not load them.
    """
    from flux_engine.describe import _CAPABILITY_MODULES
    from flux_engine.governance.skills import AGENTIC_EXTENSION_MODULE
    from flux_engine.sinks._optional import DISTRIBUTION

    return frozenset(
        {
            *DISTRIBUTION,
            *DISTRIBUTION.values(),
            *_CAPABILITY_MODULES.values(),
            AGENTIC_EXTENSION_MODULE,
            "fastavro",
        }
    )


@dataclass(frozen=True)
class _Installed:
    """One distribution of the plugin directory, read once."""

    dist: Any
    name: str
    version: str
    label: str
    #: Why the directory may not hold it, or empty.
    problem: str = ""
    #: The entry points of the group it registers.
    entries: Tuple[Any, ...] = ()
    #: True when its ``entry_points.txt`` could not be read, so ``entries`` says nothing.
    entries_unreadable: bool = False


def _inspect(dist: Any, directory: Path) -> _Installed:
    problem = ""
    try:
        name = str(dist.metadata["Name"] or "")
        version = str(dist.version or "")
        label = _label_of(name, version)
    except _UNREADABLE:
        where = _metadata_directory(dist)
        name = version = ""
        label = (
            f"the distribution {printable(where.name)}" if where is not None else "a distribution"
        )
        problem = "has a METADATA that cannot be read"
    try:
        problem = problem or _record_problem(dist, directory) or ""
    except _Unreadable as error:
        problem = problem or f"has a {error.what} that cannot be read"
    entries: Tuple[Any, ...] = ()
    unreadable = False
    try:
        entries = _group_entry_points(dist)
    except _Unreadable as error:
        unreadable = True
        problem = problem or f"has an {error.what} that cannot be read"
    return _Installed(dist, name, version, label, problem, entries, unreadable)


def _scan(directory: Path) -> Tuple[List[_Installed], str]:
    """Every distribution of the plugin directory, read, and a problem with listing it, or empty."""
    installed: List[_Installed] = []
    try:
        for dist in metadata.distributions(path=[str(directory)]):
            installed.append(_inspect(dist, directory))
    except _UNREADABLE:
        return installed, "holds distribution metadata that cannot be read"
    return installed, ""


def _refusal(label: str, directory: Path, problem: str) -> str:
    return f"{label} in the plugin directory {printable(str(directory))} {problem}"


def _site_directories() -> List[Path]:
    """The directories python reads ``.pth`` files from: the site directories of this interpreter."""
    candidates: List[Any] = []
    getter = getattr(site, "getsitepackages", None)
    if getter is not None:
        try:
            candidates.extend(getter())
        except (OSError, ValueError, AttributeError):
            pass
    try:
        candidates.append(site.getusersitepackages())
    except (OSError, ValueError, AttributeError):
        pass
    try:
        paths = sysconfig.get_paths()
        candidates.extend([paths.get("purelib"), paths.get("platlib")])
    except (OSError, ValueError, KeyError):
        pass
    found = []
    for candidate in candidates:
        resolved = _resolved(candidate) if isinstance(candidate, str) and candidate else None
        if resolved is not None and resolved not in found:
            found.append(resolved)
    return found


def _place_problem(directory: Path) -> Optional[str]:
    """Why the directory cannot be a plugin directory wherever its distributions are, or ``None``.

    A ``sys.path`` entry (the current directory for an empty one) at it or inside it would let
    python import from it as an ordinary path entry; a site directory runs the ``.pth`` files in
    it, and one that holds or lies under the plugin directory could be reached from it.
    """
    for entry in sys.path:
        if not isinstance(entry, str):
            continue
        if entry == "":
            try:
                where: Optional[Path] = Path(os.getcwd()).resolve()
            except (OSError, ValueError):
                continue
        else:
            where = _resolved(entry)
        if where is not None and _under(where, directory):
            shown = printable(entry) if entry else "the current directory"
            return (
                f"is, or holds, the sys.path entry {shown}, so python would import from it as an "
                "ordinary path entry, with none of these checks; it must be a directory of its "
                "own that is on no sys.path"
            )
    for root in _site_directories():
        if _under(directory, root) or _under(root, directory):
            return (
                f"is, holds or lies under the site directory {printable(str(root))}, where python "
                "runs .pth files; it must be a directory of its own"
            )
    return None


def _directory_problem(
    directory: Path, installed: Sequence[_Installed], listing: str
) -> Optional[str]:
    """Why no plugin of the directory can be used, whichever it is, or ``None``.

    The directory's place, then any distribution that may not sit in it. :func:`resolve` refuses
    with it and :func:`available` marks every plugin with it, so the two agree.
    """
    place = _place_problem(directory)
    if place is not None:
        return f"the plugin directory {printable(str(directory))} {place}"
    if listing:
        return f"the plugin directory {printable(str(directory))} {listing}"
    for item in installed:
        if item.problem:
            return _refusal(item.label, directory, item.problem)
    return None


def _importable_by_engine(name: str) -> bool:
    """Whether the engine's own import finders find *name*, which wins over the plugin directory.

    A name built into the interpreter, a standard-library name, or one ``PathFinder`` finds on the engine's
    ``sys.path`` (the current directory for an empty entry, as ``python -m`` puts it first).
    Nothing is imported.
    """
    if name in sys.stdlib_module_names or name in sys.builtin_module_names:
        return True
    try:
        if machinery.FrozenImporter.find_spec(name) is not None:
            return True
    except (ImportError, ValueError):
        pass
    search: List[str] = []
    for entry in sys.path:
        if not isinstance(entry, str):
            continue
        if entry == "":
            try:
                entry = os.getcwd()
            except OSError:
                continue
        search.append(entry)
    try:
        return machinery.PathFinder.find_spec(name, search) is not None
    except (ImportError, ValueError):
        return False


def _closure(root: _Installed, installed: Sequence[_Installed]) -> List[_Installed]:
    """*root* and every distribution of the directory it requires, directly or not, root first."""
    by_name: Dict[str, List[_Installed]] = {}
    for item in installed:
        by_name.setdefault(normalize_distribution(item.name), []).append(item)
    members = [root]
    pending = [root]
    while pending:
        current = pending.pop(0)
        try:
            required = _requirement_names(current.dist)
        except _Unreadable as error:
            raise _Unreadable(error.what, current.label) from None
        for name in required:
            for found in by_name.get(name, []):
                if all(found is not member for member in members):
                    members.append(found)
                    pending.append(found)
    return members


def _member_problem(member: _Installed, names: Set[str], is_plugin: bool) -> Optional[str]:
    """Why a distribution of the closure may not provide *names*, or ``None``.

    A standard-library name is refused for every member. The plugin itself must not provide a
    name the engine can already import: the engine's copy would win and the code that runs would
    not be the file that was checked. A dependency of it may, and the engine's copy serves it. A
    name the environment lacks must not be one of the engine's own dependencies, nor the name of
    a distribution that is, nor one the engine imports when it is present (:func:`_engine_optional_names`):
    the engine imports those when a feature needs them. A name that starts with ``flux_engine`` is
    refused for every member.
    """
    shown = {name: printable(name) for name in names}
    for name in sorted(names):
        if name in sys.stdlib_module_names:
            return f"provides the top-level name {shown[name]!r}, a module of the standard library"
        if name.startswith("flux_engine"):
            return (
                f"provides the top-level name {shown[name]!r}, a module of the engine itself or "
                "of an extension it loads by that name"
            )
    if is_plugin:
        for name in sorted(names):
            if _importable_by_engine(name):
                return (
                    f"provides the top-level name {shown[name]!r}, which the engine's own "
                    "environment can import, so that copy would run and not the checked file"
                )
    lacking = [name for name in sorted(names) if not _importable_by_engine(name)]
    if not lacking and names:
        return None
    required = _engine_requirement_names()
    optional = _engine_optional_names() if lacking else frozenset()
    for name in lacking:
        if (
            normalize_distribution(name) in required
            or name in _ENGINE_IMPORT_NAMES
            or name in optional
        ):
            return (
                f"provides the top-level name {shown[name]!r}, which is a dependency of the "
                f"engine that this environment lacks, so it could stand in for a module the "
                f"engine imports; {_DEPENDENCY_ADVICE}"
            )
    if normalize_distribution(member.name) in required:
        return (
            f"is a dependency of the engine that this environment lacks, so it could stand in "
            f"for a module the engine imports; {_DEPENDENCY_ADVICE}"
        )
    return None


def _shadow_problem(
    entry_module: str, root: _Installed, installed: Sequence[_Installed]
) -> Tuple[Optional[str], FrozenSet[str]]:
    """Why the code that runs for *root* could differ from what was checked, and the names it may serve.

    The plugin directory serves an import only for the top-level names of the plugin and of each
    distribution of the directory it requires, directly or not (:class:`_PluginFinder`). This
    refuses, before anything is imported, a plugin or a dependency whose names the engine can
    already import or that stand in for the engine's own dependencies (:func:`_member_problem`).
    A name of the plugin always includes the top-level of its entry point.
    """
    allowed: Set[str] = set()
    try:
        for member in _closure(root, installed):
            is_plugin = member is root
            try:
                names = set(_top_level_names(member.dist))
            except _Unreadable as error:
                raise _Unreadable(error.what, member.label) from None
            if is_plugin and entry_module:
                names.add(entry_module)
            allowed |= names
            problem = _member_problem(member, names, is_plugin)
            if problem is not None:
                return (
                    problem if is_plugin else f"needs {member.label}, which {problem}"
                ), frozenset()
    except _Unreadable as error:
        who = error.label or root.label
        text = f"has a {error.what} that cannot be read"
        return (text if who == root.label else f"needs {who}, which {text}"), frozenset()
    return None, frozenset(allowed)


def _plugin_refusal(
    point: Any, item: _Installed, installed: Sequence[_Installed], directory: Path
) -> str:
    """The reason :func:`resolve` refuses this entry point of a usable directory, or empty.

    The same checks, in the same order: a name another entry point of the directory has too, the
    names the plugin and its dependencies may provide, and the file its top-level module is.
    """
    same = [
        (other, owner) for owner in installed for other in owner.entries if other.name == point.name
    ]
    duplicate = _duplicate_problem(point.name, same)
    if duplicate is not None:
        return duplicate
    problem, _ = _shadow_problem(_entry_module(point).split(".")[0], item, installed)
    if problem:
        return _refusal(item.label, directory, problem)
    try:
        _checked_origin(point, item, directory)
    except _Refused as refused:
        return str(refused)
    return ""


def _directory_listing(directory: Path) -> List[GeneratorInfo]:
    """The generator entry points of the plugin directory, each with the reason :func:`resolve` refuses it."""
    found: List[GeneratorInfo] = []
    installed, listing = _scan(directory)
    shared = _directory_problem(directory, installed, listing) or ""
    for item in installed:
        if item.entries_unreadable:
            found.append(
                GeneratorInfo(
                    name=item.name or item.label,
                    value="",
                    distribution=item.name,
                    version=item.version,
                    refusal=shared or _refusal(item.label, directory, item.problem),
                )
            )
        for point in item.entries:
            refusal = shared
            if not refusal:
                refusal = _plugin_refusal(point, item, installed, directory)
            found.append(
                GeneratorInfo(
                    name=point.name,
                    value=point.value,
                    distribution=item.name,
                    version=item.version,
                    refusal=refusal,
                )
            )
    return found


def available(generator_path: Optional[Path] = None) -> Tuple[GeneratorInfo, ...]:
    """Every generator entry point of the plugin directory, and of the environment, none imported.

    Sorted by name. One found in the engine's own environment, or one :func:`resolve` would
    refuse (a problem with the directory or with any distribution in it, or with the plugin's own
    names), carries the reason it is refused.
    """
    directory = _directory_of(generator_path)
    found: List[GeneratorInfo] = []
    if directory is not None and directory.is_dir():
        found.extend(_directory_listing(directory))
    for point, dist in _environment_entry_points(directory):
        found.append(
            GeneratorInfo(
                name=point.name,
                value=point.value,
                distribution=_distribution_name(dist),
                version=_distribution_version(dist),
                refusal=_ENVIRONMENT_REFUSAL,
            )
        )
    return tuple(sorted(found, key=lambda info: (info.name, info.distribution, info.version)))


def _record_of(dist: Any, directory: Path) -> FrozenSet[Path]:
    listed = set()
    for raw in _record_paths(dist):
        resolved = _resolved(directory / raw)
        if resolved is not None:
            listed.add(resolved)
    return frozenset(listed)


def _origin_of(top_level: str, directory: Path) -> Optional[Path]:
    """The file the top-level module name would import from the plugin directory, without importing."""
    try:
        spec = machinery.PathFinder.find_spec(top_level, [str(directory)])
    except (ImportError, ValueError):
        return None
    if spec is None or not spec.has_location or not spec.origin:
        return None
    return _resolved(spec.origin)


def _package_root(origin: Path) -> Path:
    return origin.parent if origin.name.startswith("__init__.") else origin


def _duplicate_problem(name: str, matches: Sequence[Tuple[Any, _Installed]]) -> Optional[str]:
    """Why the name is no reference to one plugin, or ``None`` when exactly one entry point has it."""
    if len(matches) < 2:
        return None
    labels = ", ".join(sorted(item.label for _, item in matches))
    return (
        f"{len(matches)} generator entry points are called {printable(name)!r}, from {labels}; "
        "remove all but the one the bundle pins from the plugin directory"
    )


class _Refused(Exception):
    """A plugin is refused; the message is the reason, as :func:`resolve` and :func:`available` give it."""


def _checked_origin(
    entry_point: Any, plugin: _Installed, directory: Path
) -> Tuple[Path, FrozenSet[Path]]:
    """The file the plugin's top-level module imports from, and the ``RECORD`` as paths.

    Found without importing. Raises :class:`_Refused` unless it is a single file under *directory*
    that the ``RECORD`` lists.
    """
    found = plugin.label
    top_level = _entry_module(entry_point).split(".")[0]
    origin = _origin_of(top_level, directory) if top_level else None
    if origin is None:
        raise _Refused(
            f"{found}: the top-level module {top_level!r} of {printable(entry_point.value)!r} "
            f"has no single file to check in the plugin directory {printable(str(directory))}"
        )
    if not _under(origin, directory):
        raise _Refused(
            f"{found}: the top-level module {top_level!r} would import from "
            f"{printable(str(origin))}, which is not under {printable(str(directory))}"
        )
    record = _record_of(plugin.dist, directory)
    if origin not in record:
        raise _Refused(f"{found}: {printable(str(origin))} is not listed in its RECORD")
    return origin, record


def resolve(
    name: str,
    distribution: str,
    version: str,
    *,
    generator_path: Optional[Path] = None,
    forbidden_roots: Sequence[Path] = (),
) -> ResolvedGenerator:
    """The one entry point called *name* in the plugin directory, from *distribution* at *version*.

    Refuses (``FLX-3114`` to ``FLX-3117``) before anything is imported when the name is found in
    the engine's own environment, when the plugin directory has no entry point of that name (or
    none was named), when two or more have it, when its distribution or version is not the
    declared one, when the directory is on ``sys.path`` or is, holds or lies under a site
    directory, when any distribution in it has a ``RECORD`` that is missing, cannot be read, lists
    a ``.pth`` file, a ``sitecustomize`` or ``usercustomize`` module or an unsafe path, or is an
    editable install, when the plugin or a distribution it requires provides a name the engine
    cannot let it provide (:func:`_shadow_problem`), or when the plugin's top-level module is not
    in the directory, not in its ``RECORD``, or lies under one of *forbidden_roots*. Those are the
    bundle directory, the state directory and the current directory; a root that strictly holds
    the plugin directory cannot shadow it, and is skipped.
    """
    directory = _directory_of(generator_path)
    if not _NAME.fullmatch(name):
        raise FluxError(
            FLX_3114,
            f"{name!r} is not an entry-point name (a letter, then letters, digits, "
            "underscores, dots or hyphens)",
        )
    in_environment = [
        (point, dist) for point, dist in _environment_entry_points(directory) if point.name == name
    ]
    if in_environment:
        labels = ", ".join(sorted(_label(dist) for _, dist in in_environment))
        raise FluxError(
            FLX_3117,
            f"the entry point {printable(name)!r} comes from {labels}, which is {_ENVIRONMENT_REFUSAL}",
        )
    if directory is None:
        raise FluxError(
            FLX_3114,
            f"there is no generator entry point called {name!r}; plugins are found only in the "
            "directory --generator-path names, and none was named",
        )
    if not directory.is_dir():
        raise FluxError(
            FLX_3114,
            f"there is no generator entry point called {name!r}; "
            f"{printable(str(directory))} is not a directory",
        )
    installed, listing = _scan(directory)
    shared = _directory_problem(directory, installed, listing)
    if shared is not None:
        raise FluxError(FLX_3117, shared)
    entries = [(point, item) for item in installed for point in item.entries]
    matches = [(point, item) for point, item in entries if point.name == name]
    if not matches:
        raise FluxError(
            FLX_3114,
            f"there is no generator entry point called {name!r} in the plugin directory "
            f"{printable(str(directory))}; it has {_known_names(entries)}; plugins are found "
            "only in the directory --generator-path names",
        )
    duplicate = _duplicate_problem(name, matches)
    if duplicate is not None:
        raise FluxError(FLX_3115, duplicate)
    entry_point, plugin = matches[0]
    found = plugin.label
    if (
        normalize_distribution(plugin.name) != normalize_distribution(distribution)
        or plugin.version != version
    ):
        raise FluxError(
            FLX_3116,
            f"the entry point {name!r} comes from {found}; the bundle pins "
            f"{printable(distribution)} {printable(version)}",
        )

    top_level = _entry_module(entry_point).split(".")[0]
    problem, import_names = _shadow_problem(top_level, plugin, installed)
    if problem is not None:
        raise FluxError(FLX_3117, _refusal(found, directory, problem))
    try:
        origin, record = _checked_origin(entry_point, plugin, directory)
    except _Refused as refused:
        raise FluxError(FLX_3117, str(refused)) from None
    for forbidden in forbidden_roots:
        barred = Path(forbidden).resolve()
        if barred in directory.parents:
            continue
        if _under(origin, barred):
            raise FluxError(
                FLX_3117,
                f"{found}: {printable(str(origin))} lies under {printable(str(barred))}, "
                "a directory of this run, "
                "so it may be a module that python found there first",
            )
    return ResolvedGenerator(
        name=name,
        value=entry_point.value,
        distribution=plugin.name,
        version=plugin.version,
        install_root=directory,
        package_root=_package_root(origin),
        record=record,
        import_names=import_names,
        entry_point=entry_point,
    )


def plugin_label(resolved: ResolvedGenerator, expose_id: Optional[str]) -> str:
    """The plugin as a refusal names it: the expose it generates, its reference and its pin."""
    where = f"expose {printable(expose_id)}, " if expose_id is not None else ""
    return (
        f"{where}plugin {printable(resolved.name)} "
        f"({printable(resolved.distribution)} {printable(resolved.version)})"
    )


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


_FIRST_LINE = 200


def plugin_text(text: str) -> str:
    """*text*, which a plugin wrote, with every credential this process can name removed.

    A plugin's message is free text: it may hold the URL of the service it called, a connection
    string, or the value of a credential it read from the environment. The URL is written as its
    label, each secret a connection string in it holds (the password of ``user:PW@host``, the value
    of ``password=``, ``token=`` or ``sig=``) and each value of a credential-named environment
    variable is replaced by ``***``. Call it on the whole text, before any line is picked or any
    length is cut: a cut can leave four characters of a secret that no longer match it.
    """
    known = [(secret, MASK) for secret in dict.fromkeys(dsn_secret_values(text))]
    return scrub(text, known)


def failure_text(error: BaseException) -> str:
    """The type and first line of *error*, as it is written into a diagnostic.

    The message is scrubbed (:func:`plugin_text`) whole, then its first line is taken and cut.
    """
    lines = plugin_text(str(error)).strip().splitlines()
    first = lines[0] if lines else ""
    if len(first) > _FIRST_LINE:
        first = first[:_FIRST_LINE] + "..."
    name = plugin_text(type(error).__name__)
    return printable(f"{name}: {first}" if first else name)


def _missing_module(resolved: ResolvedGenerator, error: ModuleNotFoundError) -> str:
    """Name the module a ``ModuleNotFoundError`` lacks, and whether it is the plugin's own."""
    missing = error.name
    if not missing:
        return ""
    module = resolved.value.split(":", 1)[0].strip()
    own = module == missing or module.startswith(missing + ".")
    return (
        f"; the module {printable(plugin_text(missing))} is missing, and it is "
        f"{'the plugin' + chr(39) + 's own module' if own else 'a module it imports'}"
    )


class _PluginFinder(importlib.abc.MetaPathFinder):
    """Serves a top-level import of one plugin's names from its plugin directory, and nothing else.

    It sits after the engine's own finders on ``sys.meta_path``, so a module built into the interpreter or
    ``sys.path`` module of the same name is imported instead. It answers only a top-level import
    (*path* is ``None``) of a name in *names*; a submodule is found through its package's
    ``__path__``, which lies in the directory. It has no ``find_distributions``, so the directory's
    metadata never reaches ``importlib.metadata.entry_points()`` or ``distributions()``.
    """

    def __init__(self, directory: Path, plugin: str, names: FrozenSet[str]) -> None:
        self.directory = directory
        self.plugin = plugin
        self.names = names

    def find_spec(
        self, fullname: str, path: Any = None, target: Any = None
    ) -> Optional[importlib.machinery.ModuleSpec]:
        if path is not None or fullname not in self.names:
            return None
        return machinery.PathFinder.find_spec(fullname, [str(self.directory)])

    def __repr__(self) -> str:
        return f"<flux plugin finder for {self.plugin} in {self.directory}>"


def _admit(resolved: ResolvedGenerator) -> None:
    """Let *resolved*, and the distributions it requires, import from its plugin directory.

    One finder per plugin directory and plugin, appended after the finders already on
    ``sys.meta_path`` and not added twice.
    """
    plugin = normalize_distribution(resolved.distribution)
    kept = []
    for finder in sys.meta_path:
        if isinstance(finder, _PluginFinder) and (finder.directory, finder.plugin) == (
            resolved.install_root,
            plugin,
        ):
            if finder.names == resolved.import_names:
                return
            continue
        kept.append(finder)
    sys.meta_path[:] = kept
    sys.meta_path.append(_PluginFinder(resolved.install_root, plugin, resolved.import_names))
    invalidate_caches()


def load(resolved: ResolvedGenerator, *, expose_id: Optional[str] = None) -> Any:
    """Import the entry point of *resolved*, then check that the checked code is what loaded.

    The plugin directory is not put on ``sys.path``. A finder after the engine's own serves the
    names of the plugin and of its declared dependencies from it (:class:`_PluginFinder`), so a
    module of the same name that the engine's environment provides wins the import, and the check
    after it catches that: the loaded object's module file must lie inside the top-level package
    that :func:`resolve` checked and be listed in its ``RECORD``. Anything else is ``FLX-3118``.
    An exception raised while importing is ``FLX-3124``, naming *expose_id* when it is given.
    """
    found = f"{printable(resolved.distribution)} {printable(resolved.version)}"
    _admit(resolved)
    try:
        loaded = resolved.entry_point.load()
    except Exception as error:  # noqa: BLE001 (a plugin's own failure is its refusal, by name)
        extra = _missing_module(resolved, error) if isinstance(error, ModuleNotFoundError) else ""
        raise FluxError(
            FLX_3124,
            f"{plugin_label(resolved, expose_id)}: importing the module "
            f"{printable(resolved.value)} failed ({failure_text(error)}){extra}",
        ) from error
    file = _module_file(loaded)
    expected = resolved.package_root
    if file is None:
        raise FluxError(
            FLX_3118,
            f"{found}: the object the entry point {resolved.name!r} loaded has no module file",
        )
    if expected is not None and not _under(file, expected):
        raise FluxError(
            FLX_3118,
            f"{found}: the entry point {resolved.name!r} loaded code from "
            f"{printable(str(file))}, not from {printable(str(expected))}, which was checked",
        )
    if file not in resolved.record:
        raise FluxError(
            FLX_3118,
            f"{found}: {printable(str(file))} is not listed in its RECORD",
        )
    return loaded
