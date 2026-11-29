"""Which generator plugins are installed, which one a bundle means, and loading it.

A third-party generator registers under an entry-point group, without touching
the engine::

    [project.entry-points."flux_engine.generators"]
    learned = "my_package.plugin:factory"

A plugin and its dependencies are installed, as wheels only, into a plugin directory the person
names with ``--generator-path DIR`` (``pip install --only-binary :all: --target DIR <plugin>``).
That directory is never added to ``sys.path`` before a plugin is loaded and is never a site
directory, so no ``.pth`` file in it runs. A plugin found in the engine's own environment is
refused: its ``.pth`` files run in every interpreter of that environment, before any check here.

Four things are kept apart, in the order the engine needs them:

* :func:`available` lists every entry point of the plugin directory, without importing any of
  them, and any it finds in the engine's environment, marked refused (``fluxsim plugins`` calls
  it).
* :func:`resolve` turns a declared ``(name, distribution, version)`` into exactly one entry point
  of the plugin directory, and refuses before anything is imported unless every distribution in
  the directory has a ``RECORD`` that lists no ``.pth`` file, no ``sitecustomize`` or
  ``usercustomize`` module, and no path that is absolute, holds ``..`` or leaves the directory,
  and the plugin's top-level module is listed in its own.
* :func:`load` puts the directory last on ``sys.path``, imports the entry point and then checks
  that what loaded is the code :func:`resolve` checked.
* Nothing here reads a bundle, a state directory or a module path: the only source is the
  entry points of the group, and a name is never a module path.

Why the checks: ``importlib.metadata`` finds a ``.dist-info`` directory anywhere it is told to
look, so one beside a bundle advertises an entry point, and ``python -m`` puts the current
directory first on ``sys.path``, so a package there shadows an installed one. The directory is
read with ``importlib.metadata.distributions(path=[DIR])`` and the top-level module is looked up
in it alone; because the directory comes last on ``sys.path``, a module of the same name in the
engine's environment would win the import, and the check after it catches that.

Every name, version and path a refusal quotes comes from an environment, a
bundle or a distribution, so each goes through :func:`printable` first.

Standard library only.
"""

from __future__ import annotations

import csv
import json
import re
import sys
from dataclasses import dataclass, field
from importlib import invalidate_caches, machinery, metadata
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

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

#: Modules python imports by itself when it starts, which a plugin directory may not hold.
_START_UP_MODULES = ("sitecustomize", "usercustomize")

_ENVIRONMENT_REFUSAL = (
    "installed in the engine's own environment, where its .pth files would run in every "
    "interpreter of it; it belongs in a plugin directory named with --generator-path"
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


def _directory_of(generator_path: Optional[Path]) -> Optional[Path]:
    if generator_path is None:
        return None
    try:
        return Path(generator_path).resolve()
    except (OSError, RuntimeError):
        return None


def _entry_points_of(dist: Any) -> List[Tuple[Any, Any]]:
    """``(entry point, distribution)`` for each entry of the group *dist* registers."""
    return [(point, dist) for point in dist.entry_points if point.group == ENTRY_POINT_GROUP]


def _directory_entry_points(directory: Optional[Path]) -> List[Tuple[Any, Any]]:
    if directory is None or not directory.is_dir():
        return []
    found: List[Tuple[Any, Any]] = []
    for dist in metadata.distributions(path=[str(directory)]):
        found.extend(_entry_points_of(dist))
    return found


def _environment_entry_points(directory: Optional[Path]) -> List[Tuple[Any, Any]]:
    """The entry points of the group the engine's own environment offers.

    One whose metadata lies under the plugin directory is left out: the directory is put on
    ``sys.path`` once a plugin loads, and it is not the environment.
    """
    found: List[Tuple[Any, Any]] = []
    for point in metadata.entry_points(group=ENTRY_POINT_GROUP):
        dist = getattr(point, "dist", None)
        where = _metadata_directory(dist)
        if directory is not None and where is not None and _under(where, directory):
            continue
        found.append((point, dist))
    return found


def _distribution_name(dist: Any) -> str:
    if dist is None:
        return ""
    return str(dist.metadata["Name"] or "")


def _distribution_version(dist: Any) -> str:
    if dist is None:
        return ""
    return str(dist.version or "")


def _metadata_directory(dist: Any) -> Optional[Path]:
    """Where the distribution's metadata directory is, or ``None`` when it is not a directory.

    ``importlib.metadata`` offers no public name for it; its file-system
    distribution keeps it as ``_path``.
    """
    path = getattr(dist, "_path", None)
    if path is None:
        return None
    try:
        return Path(path).resolve()
    except (OSError, RuntimeError):
        return None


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


def _label(dist: Any) -> str:
    name = printable(_distribution_name(dist)) or "an unnamed distribution"
    version = printable(_distribution_version(dist))
    return f"{name} {version}" if version else name


def _known_names(entries: Sequence[Tuple[Any, Any]]) -> str:
    names = sorted({point.name for point, _ in entries})
    return ", ".join(printable(name) for name in names) if names else "none"


def _record_paths(dist: Any) -> List[str]:
    """The path column of the distribution's ``RECORD``, as written.

    Read here and not through ``Distribution.files``, which leaves out a file that is not on
    disk: a path the ``RECORD`` lists is checked whether or not the file exists.
    """
    try:
        text = dist.read_text("RECORD")
    except OSError:
        text = None
    if not text:
        return []
    return [_script_path(row[0]) for row in csv.reader(text.splitlines()) if row and row[0]]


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
    *directory*. An editable install is refused too: the directory holds wheels only.
    """
    if _is_editable(dist):
        return "is an editable install, and a plugin directory holds wheels only"
    try:
        text = dist.read_text("RECORD")
    except OSError:
        text = None
    if text is None:
        return "has no RECORD, so nothing says which files it installed"
    for raw in _record_paths(dist):
        parts = [part for part in re.split(r"[\\/]", raw) if part not in ("", ".")]
        shown = printable(raw)
        if raw.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", raw):
            return f"lists the absolute path {shown} in its RECORD"
        if ".." in parts:
            return f"lists {shown} in its RECORD, a path with a '..' component"
        try:
            target = (directory / raw).resolve()
        except (OSError, RuntimeError):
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
    """The names *dist* can be imported as: ``top_level.txt``, else the head of each RECORD path."""
    try:
        text = dist.read_text("top_level.txt")
    except OSError:
        text = None
    if text:
        return sorted({line.strip() for line in text.splitlines() if line.strip()})
    names = set()
    for raw in _record_paths(dist):
        parts = [part for part in re.split(r"[\\/]", raw) if part not in ("", ".", "..")]
        if not parts:
            continue
        head = parts[0]
        if head.endswith((".dist-info", ".data", ".egg-info")) or head == "__pycache__":
            continue
        names.add(head.split(".", 1)[0] if len(parts) == 1 else head)
    return sorted(names)


def _engine_requirement_names() -> FrozenSet[str]:
    """The normalized names of every requirement of the engine, optional extras included."""
    owners = metadata.packages_distributions().get("flux_engine") or ["flux-sim-engine"]
    names = set()
    for owner in owners:
        try:
            requirements = metadata.requires(owner) or []
        except metadata.PackageNotFoundError:
            continue
        for requirement in requirements:
            found = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", requirement)
            if found:
                names.add(normalize_distribution(found.group(1)))
    return frozenset(names)


def _shadow_problem(dist: Any, directory: Path) -> Optional[str]:
    """Why a top-level name of *dist* could take the place of a module the engine imports, or ``None``.

    The interim rule while a plugin loads in the engine's process: the plugin directory is on
    ``sys.path`` then, so a name the engine's environment can import, or one of the engine's own
    (optional) dependencies that is not installed yet, must not be one the directory provides.
    """
    names = _top_level_names(dist)
    outside = [
        entry for entry in sys.path if entry == "" or _directory_of(Path(entry)) != directory
    ]
    required = _engine_requirement_names()
    for name in names:
        importable = name in sys.stdlib_module_names
        if not importable:
            try:
                importable = machinery.PathFinder.find_spec(name, outside) is not None
            except (ImportError, ValueError):
                importable = False
        if importable:
            return (
                f"provides the top-level name {printable(name)!r}, which the engine's own "
                "environment can import, so it could replace a module the engine uses"
            )
        if normalize_distribution(name) in required:
            return (
                f"provides the top-level name {printable(name)!r}, which is a dependency of "
                "the engine, so it could replace a module the engine uses"
            )
    if normalize_distribution(_distribution_name(dist)) in required:
        return "is a dependency of the engine, so it could replace a module the engine uses"
    return None


def available(generator_path: Optional[Path] = None) -> Tuple[GeneratorInfo, ...]:
    """Every generator entry point of the plugin directory, and of the environment, none imported.

    Sorted by name. One found in the engine's own environment, or in a distribution the plugin
    directory may not hold, carries the reason it is refused.
    """
    directory = _directory_of(generator_path)
    found: List[GeneratorInfo] = []
    problems: Dict[int, Optional[str]] = {}
    for point, dist in _directory_entry_points(directory):
        assert directory is not None
        if id(dist) not in problems:
            problems[id(dist)] = _record_problem(dist, directory) or _shadow_problem(
                dist, directory
            )
        problem = problems[id(dist)]
        found.append(
            GeneratorInfo(
                name=point.name,
                value=point.value,
                distribution=_distribution_name(dist),
                version=_distribution_version(dist),
                refusal=f"{_distribution_name(dist)} {problem}" if problem else "",
            )
        )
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
        try:
            listed.add((directory / raw).resolve())
        except (OSError, RuntimeError):
            continue
    return frozenset(listed)


def _origin_of(top_level: str, directory: Path) -> Optional[Path]:
    """The file the top-level module name would import from the plugin directory, without importing."""
    try:
        spec = machinery.PathFinder.find_spec(top_level, [str(directory)])
    except (ImportError, ValueError):
        return None
    if spec is None or not spec.has_location or not spec.origin:
        return None
    try:
        return Path(spec.origin).resolve()
    except (OSError, RuntimeError):
        return None


def _package_root(origin: Path) -> Path:
    return origin.parent if origin.name.startswith("__init__.") else origin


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
    declared one, when any distribution in the directory has a ``RECORD`` that is missing, lists
    a ``.pth`` file, a ``sitecustomize`` or ``usercustomize`` module or an unsafe path, or is an
    editable install, or when the plugin's top-level module is not in the directory, not in its
    ``RECORD``, or lies under one of *forbidden_roots*. Those are the bundle directory, the state
    directory and the current directory; a root that holds the whole plugin directory cannot
    shadow it, and is skipped.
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
    for dist in metadata.distributions(path=[str(directory)]):
        problem = _record_problem(dist, directory) or _shadow_problem(dist, directory)
        if problem is not None:
            raise FluxError(
                FLX_3117,
                f"{_label(dist)} in the plugin directory {printable(str(directory))} {problem}",
            )
    entries = _directory_entry_points(directory)
    matches = [(point, dist) for point, dist in entries if point.name == name]
    if not matches:
        raise FluxError(
            FLX_3114,
            f"there is no generator entry point called {name!r} in the plugin directory "
            f"{printable(str(directory))}; it has {_known_names(entries)}; plugins are found "
            "only in the directory --generator-path names",
        )
    if len(matches) > 1:
        labels = ", ".join(sorted(_label(dist) for _, dist in matches))
        raise FluxError(
            FLX_3115,
            f"{len(matches)} generator entry points are called {name!r}, from {labels}; "
            "remove all but the one the bundle pins from the plugin directory",
        )
    entry_point, dist = matches[0]
    found = _label(dist)
    if (
        normalize_distribution(_distribution_name(dist)) != normalize_distribution(distribution)
        or _distribution_version(dist) != version
    ):
        raise FluxError(
            FLX_3116,
            f"the entry point {name!r} comes from {found}; the bundle pins "
            f"{printable(distribution)} {printable(version)}",
        )

    top_level = entry_point.module.split(".")[0]
    origin = _origin_of(top_level, directory) if top_level else None
    if origin is None:
        raise FluxError(
            FLX_3117,
            f"{found}: the top-level module {top_level!r} of {entry_point.value!r} "
            f"has no single file to check in the plugin directory {printable(str(directory))}",
        )
    if not _under(origin, directory):
        raise FluxError(
            FLX_3117,
            f"{found}: the top-level module {top_level!r} would import from "
            f"{printable(str(origin))}, which is not under {printable(str(directory))}",
        )
    record = _record_of(dist, directory)
    if origin not in record:
        raise FluxError(
            FLX_3117,
            f"{found}: {printable(str(origin))} is not listed in its RECORD",
        )
    for forbidden in forbidden_roots:
        barred = Path(forbidden).resolve()
        if _under(directory, barred):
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
        distribution=_distribution_name(dist),
        version=_distribution_version(dist),
        install_root=directory,
        package_root=_package_root(origin),
        record=record,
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


def _put_on_path(directory: Path) -> None:
    """Append *directory* to ``sys.path``, once: the engine's own packages come first."""
    entry = str(directory)
    if entry not in sys.path:
        sys.path.append(entry)
    invalidate_caches()


def load(resolved: ResolvedGenerator, *, expose_id: Optional[str] = None) -> Any:
    """Import the entry point of *resolved*, then check that the checked code is what loaded.

    The plugin directory goes last on ``sys.path`` right before the import, so a module of the
    same name in the engine's environment wins it, and the check after catches that: the loaded
    object's module file must lie inside the top-level package that :func:`resolve` checked and
    be listed in its ``RECORD``. Anything else is ``FLX-3118``. An exception raised while
    importing is ``FLX-3124``, naming *expose_id* when it is given.
    """
    found = f"{printable(resolved.distribution)} {printable(resolved.version)}"
    _put_on_path(resolved.install_root)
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
