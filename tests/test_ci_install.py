# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Pull request runs install what ``uv.lock`` records.

A dependency release must change nothing until a pull request moves the lock, so
every workflow installs through ``scripts/ci_install.sh``, or with every
requirement pinned or hashed, or under the constraints the script sets. That holds
for what a workflow runs indirectly too: a composite action, a script, a ``make``
target, and the build backend an isolated build fetches. The scheduled runs set
``FLUX_DEPS=newest`` and take the newest releases the ranges allow.
"""

from __future__ import annotations

import os
import re
import shlex
import stat
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
SCRIPT = ROOT / "scripts" / "ci_install.sh"
TOOLCHAIN = ".github/release/build-tools.txt"
STATS_PINS = ".github/ci/stats-alone.txt"
AGENTIC_PINS = ".github/ci/agentic.txt"

#: Requirements taken at their newest on purpose, by workflow. The two tool environments of a
#: benchmark that no required check waits for: forge's latest release, and SDNist, each with its pip.
#: The weekly round trip, which no required check waits for either, takes forge's latest release too.
_ON_PURPOSE = {
    ("fidelity-bench.yml", "data-product-forge[privacy]"),
    ("fidelity-bench.yml", "pip"),
    ("roundtrip.yml", "data-product-forge[profile]"),
    # The two packages of the checkout, named so that the upgrade keeps them. They are built with
    # the newest setuptools, as every job on the newest releases builds them.
    ("roundtrip.yml", "."),
    ("roundtrip.yml", "packages/flux-stats"),
}
#: Jobs that install the newest releases on every trigger, by workflow. The determinism matrix
#: sets a NumPy floor against the newest NumPy; it runs daily, by hand, or when a label asks.
_ALWAYS_NEWEST = {("accuracy-nightly.yml", "determinism")}
#: The one step, in ci.yml's packaging job, that smoke-tests a release with the newest dependencies.
_SMOKE = "make packaging-smoke"
_RELEASE_ONLY = "startsWith(github.ref, 'refs/tags/v')"
#: What a workflow may set FLUX_DEPS to: the newest releases on a schedule, or by hand.
_CHOICES = {
    "${{ (github.event_name == 'schedule' || inputs.newest) && 'newest' || 'locked' }}",
    "${{ (github.event_name == 'schedule' || github.event_name == 'workflow_dispatch')"
    " && 'newest' || 'locked' }}",
}

#: What a job may pass to a reusable workflow of this tree as ``newest``.
_PASSED_ON = (None, False, "${{ inputs.newest }}", "${{ inputs.newest || false }}")
#: ``cache`` of ``setup-python`` in a job that installs the lock or the newest releases, and in the
#: one that installs both on a tag.
_CACHE = "${{ env.FLUX_DEPS != 'newest' && 'pip' || '' }}"
_CACHE_OFF_ON_TAG = (
    "${{ env.FLUX_DEPS != 'newest' && !startsWith(github.ref, 'refs/tags/v') && 'pip' || '' }}"
)

#: Options a tool takes before its subcommand.
_OPTIONS = r"(?:\s+-{1,2}[\w-]+(?:=\S+)?)*"
_PIP = re.compile(
    r"(?:\bpip[0-9.]*|-mpip|\$\{?PIP\}?)\"?" + _OPTIONS + r"\s+(?:install|wheel|download|sync)\b"
)
_BUILD = re.compile(r"\s-m\s+build\b|\buv\s+build\b")
_UV = re.compile(
    r"\buv" + _OPTIONS + r"\s+(?:sync|run|add|tool\s+(?:install|run|upgrade))\b|\buvx\b|\bpipx\b"
)
#: The one project whose lock may be taken as it is. The lock of e2e/roundtrip records the version of
#: the engine, which it installs from this checkout, so --locked would fail at every release.
#: --frozen installs the versions of the lock too, but nothing says when the lock is stale, so the
#: engine's own uv.lock keeps --locked.
_FROZEN = re.compile(r"\ssync\s+--frozen\s+--project\s+e2e/roundtrip(?=\s|$)")
#: The same tools as a Python script passes them to a subprocess.
_PY_INSTALL = re.compile(
    r'\[\s*"uvx"|"pip",\s*"(?:install|wheel|download)"|"uv",\s*"(?:pip|sync|run|add|tool|build)"'
)
#: Runs the wheel it has just built, through uvx, which reads UV_CONSTRAINT.
_RUNS_ITS_WHEEL = "scripts/first_run.py"


def _name(requirement: str) -> str:
    found = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", requirement)
    return re.sub(r"[-_.]+", "-", found.group(0)).lower() if found else ""


def _pins(path: Path) -> set[str]:
    """The names a requirements file pins."""
    text = path.read_text(encoding="utf-8")
    return {_name(line) for line in text.splitlines() if re.match(r"[A-Za-z0-9][^\s;]*==", line)}


def _locked(root: Path) -> set[str]:
    """What ``constraints`` holds: uv.lock and the toolchain.

    The workspace's own distributions are not held: the export leaves them out.
    """
    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    held = {
        _name(p["name"])
        for p in lock["package"]
        if not {"editable", "virtual", "directory"} & set(p.get("source", {}))
    }
    return held | _pins(root / TOOLCHAIN)


_REDIRECT = re.compile(r"(?<=\s)(?:\d|&)?>>?\s*&?[^\s\"']+")
_FILE = re.compile(r"(?<!\S)(?:-r|--requirement)(?:\s+|=)?(\S+)")
_HINT = re.compile(r"[{(!\s]*(?:echo|printf)\b")
#: ``make`` with whatever the shell allows in front of it.
_MAKE = re.compile(r"^(?:(?:if|then|do|else|time|sudo|!|\w+=\S*)\s+)*make\s+(.*)")


def _floating(command: str, held: set[str] | None = None) -> list[str]:
    """What one command line installs at whatever version is newest.

    ``held`` is what the job's constraints pin, or None in a job that has set none.
    """
    if _HINT.match(command):  # a hint for a person, not a command
        return []
    if "--require-hashes" in command or "--exclude-newer" in command:
        return []
    if _BUILD.search(command):
        # An isolated build fetches its backend, at the newest version unless it is held.
        if re.search(r"--no-(?:build-)?isolation\b", command) or {"setuptools", "wheel"} <= (
            held or set()
        ):
            return []
        return ["a build backend"]
    other = _UV.search(command)
    if other:
        if re.search(r"\b(?:sync|run)$", other.group(0)) and " tool" not in other.group(0):
            if "--with" in command:
                return [other.group(0)]
            held_by_lock = re.search(r"--locked\b", command) or _FROZEN.search(command)
            return [] if held_by_lock else [other.group(0)]
        return [] if held and _RUNS_ITS_WHEEL in command else [other.group(0)]
    pip = _PIP.search(command)
    if not pip:
        return []
    rest = _REDIRECT.sub("", command[pip.end() :])
    # What a requirements file asks for is not read here, so without hashes it can float.
    files = [f"-r {name}" for name in _FILE.findall(rest)]
    words = [w for w in shlex.split(_FILE.sub("", rest), comments=True) if not w.startswith("-")]
    remote = [w for w in words if "://" in w]
    words = [w for w in words if w not in remote]
    here = [w for w in words if "/" in w or w.startswith((".", "$")) or w.endswith(".whl")]
    named = [w for w in words if w not in here and ("==" not in w or "*" in w)]
    left = files + remote + [w for w in named if held is None or _name(w) not in held]
    if "--no-index" in command:
        return []
    if "--no-deps" in command:
        # Nothing is resolved for a directory that is here, but its build backend is.
        unbuilt = [w for w in here if not w.endswith(".whl")]
        if unbuilt and "--no-build-isolation" not in command and held is None:
            left += [f"the build backend of {w}" for w in unbuilt]
    elif held is None:
        left += here
    return left


def _lines(script: str) -> list[str]:
    joined = re.sub(r"\\\n\s*", " ", script)
    # Whatever GitHub fills in before the shell sees the line is a value, not a command.
    joined = re.sub(r"\$\{\{.*?\}\}", "1", joined)
    lines = [line.strip() for line in joined.splitlines()]
    # f"..." is a line of a Python heredoc that writes install steps into release notes.
    lines = [line for line in lines if not line.startswith(("#", 'f"'))]
    return [part.strip() for line in lines for part in re.split(r";|&&|\|\|?", line) if part]


def _reached(root: Path, command: str, seen: tuple[str, ...] = ()) -> list[str]:
    """``command`` and every command it runs through ``make`` or a script of the tree."""
    found = [command]
    if _HINT.match(command):
        return found
    command = re.sub(r"\$\{?GITHUB_WORKSPACE\}?/(?:flux-engine/)?", "", command)
    make = _MAKE.match(command)
    if make and (root / "Makefile").is_file():
        words = shlex.split(_REDIRECT.sub("", make.group(1)))
        words = [w for w in words if not w.startswith("-")]
        printed = subprocess.run(
            ["make", "-n", "BIN=", *words], cwd=root, capture_output=True, text=True
        )
        assert printed.returncode == 0, f"make -n {words}: {printed.stderr}"
        for line in _lines(printed.stdout):
            found += _reached(root, line, seen)
    for name in re.findall(r"(?<![\w./-])(?:\./)?(\w[\w./-]*\.(?:sh|py))\b", command):
        path = root / name
        if name in seen or path == root / "scripts" / "ci_install.sh" or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".py":
            # Over the whole text: a formatter puts a long argument list one per line.
            found += [f"uvx {name}" for _ in _PY_INSTALL.findall(text)]
        else:
            for line in _lines(text):
                found += _reached(root, line, (*seen, name))
    return found


def _steps(root: Path, steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``steps``, with those of the repository's own composite actions in place."""
    found: list[dict[str, Any]] = []
    for step in steps:
        uses = step.get("uses", "")
        for name in ("action.yml", "action.yaml") if uses.startswith("./") else ():
            if (root / uses / name).is_file():
                found += _steps(root, _document(root / uses / name)["runs"].get("steps", []))
        found.append(step)
    return found


def _per_matrix(script: str, job: dict[str, Any]) -> str:
    """``script`` once per value of a matrix key that names a ``make`` target."""
    named = re.search(r"make\s+\$\{\{\s*matrix\.([\w-]+)\s*\}\}", script)
    if not named:
        return script
    key, matrix = named.group(1), job["strategy"]["matrix"]
    values = list(matrix.get(key, [])) + [c[key] for c in matrix.get("include", []) if key in c]
    assert values, f"the guard cannot tell what make runs: {script!r}"
    pattern = r"\$\{\{\s*matrix\." + key + r"\s*\}\}"
    return "\n".join(re.sub(pattern, str(value), script) for value in sorted(set(values)))


def _in_steps(root: Path, job: dict[str, Any], release_smoke: bool = False) -> list[str]:
    """What the steps of one job, or of one composite action, leave floating."""
    found: list[str] = []
    held: set[str] | None = None
    if "FLUX_DEPS" in (job.get("env") or {}):
        found.append("a FLUX_DEPS of its own")
    for step in _steps(root, job.get("steps", [])):
        if "FLUX_DEPS" in (step.get("env") or {}):
            found.append("a FLUX_DEPS of its own")
        after = held
        extra = (step.get("with") or {}).get("pip-install")  # an input of actions/setup-python
        for line in _lines(_per_matrix(step.get("run", ""), job)) + (
            [f"pip install {extra}"] if extra else []
        ):
            if "FLUX_DEPS=" in line:
                found.append("a FLUX_DEPS of its own")
            holds = re.search(r"ci_install\.sh\s+constraints\b(?:\s+--(with|only)\s+(\S+))?", line)
            # The variables reach later steps only, and none if the step is skipped.
            if holds and "if" not in step:
                own = _pins(root / holds.group(2)) if holds.group(2) else set()
                after = own if holds.group(1) == "only" else own | _locked(root)
            if release_smoke and step.get("if") == _RELEASE_ONLY and line == _SMOKE:
                continue
            for command in _reached(root, line):
                found += [f"{word} ({command!r})" for word in _floating(command, held)]
        held = after
    return found


def floating_installs(root: Path) -> list[str]:
    """Every install that a workflow or a composite action of ``root`` leaves floating."""
    found = []
    for path in sorted((root / ".github" / "workflows").glob("*.y*ml")):
        document = _document(path)
        if (document.get("env") or {}).get("FLUX_DEPS", "") not in {"", *_CHOICES}:
            found.append(f"{path.name}: a FLUX_DEPS that is none of the known choices")
        for name, job in (document.get("jobs") or {}).items():
            if (job.get("with") or {}).get("newest") not in _PASSED_ON:
                found.append(f"{path.name}: {name}: asks a reusable workflow for the newest")
            for word in _in_steps(root, job, (path.name, name) == ("ci.yml", "packaging")):
                allowed = (path.name, word.split(" (", 1)[0]) in _ON_PURPOSE or (
                    word == "a FLUX_DEPS of its own" and (path.name, name) in _ALWAYS_NEWEST
                )
                if not allowed:
                    found.append(f"{path.name}: {name}: {word}")
    for path in sorted(root.glob(".github/actions/**/action.y*ml")):
        found += [f"{path}: {word}" for word in _in_steps(root, _document(path)["runs"])]
    return found


def _document(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


posix = pytest.mark.skipif(sys.platform == "win32", reason="needs make, bash and a shell stub")


@posix
@pytest.mark.unit
def test_nothing_ci_runs_installs_from_a_floating_range() -> None:
    assert WORKFLOWS, "no workflows found"
    assert floating_installs(ROOT) == []


def _workflow(trigger: str, *steps: str) -> str:
    listed = "".join(f"      - {step}\n" for step in steps)
    return f"on:\n  {trigger}:\njobs:\n  j:\n    steps:\n{listed}"


_HOLD = "run: bash scripts/ci_install.sh constraints"
_HELD = {
    "uv.lock": '[[package]]\nname = "pytest"\n[[package]]\nname = "pip"\n',
    TOOLCHAIN: "setuptools==1\nwheel==1\n",
}
_ACTION = "runs:\n  using: composite\n  steps:\n    - run: {}\n"
_PLANTED = {
    "a pull request workflow": {
        "w.yml": _workflow("pull_request", "run: pip install -e '.[dev]'"),
    },
    "a reusable workflow": {
        "w.yml": _workflow("workflow_call", "run: uv pip install requests"),
    },
    "a scheduled workflow": {
        "w.yml": _workflow("schedule", "run: python -m pip install --upgrade pytest"),
    },
    "a tag workflow": {"w.yml": _workflow("push", "run: uv sync --extra dev")},
    "a merge queue workflow": {"w.yml": _workflow("merge_group", "run: pip install --upgrade pip")},
    "a composite action a job uses": {
        "w.yml": _workflow("pull_request", "uses: ./.github/actions/setup"),
        ".github/actions/setup/action.yml": _ACTION.format("pip install ruff"),
    },
    "a composite action nothing uses yet": {
        ".github/actions/setup/action.yml": _ACTION.format("pipx run black"),
    },
    "a shell script": {
        "w.yml": _workflow("pull_request", "run: bash scripts/setup.sh"),
        "scripts/setup.sh": "#!/bin/sh\npip install mypy\n",
    },
    "a Python script": {
        "w.yml": _workflow("pull_request", "run: python tools/run.py"),
        "tools/run.py": 'subprocess.run(["uvx", "ruff", "check"])\n',
    },
    "a make target": {
        "w.yml": _workflow("merge_group", "run: make smoke"),
        "Makefile": "TOOLS = pip install --upgrade build\nsmoke:\n\tvenv/bin/$(TOOLS)\n",
    },
    "a make target a matrix names": {
        "w.yml": (
            "on:\n  pull_request:\njobs:\n  j:\n    strategy:\n      matrix:\n"
            "        target: [smoke]\n    steps:\n      - run: make ${{ matrix.target }}\n"
        ),
        "Makefile": "smoke:\n\tpip install requests\n",
    },
    "a script a make target runs": {
        "w.yml": _workflow("pull_request", "run: make smoke"),
        "Makefile": "smoke:\n\tbash scripts/setup.sh\n",
        "scripts/setup.sh": "uv tool install ruff\n",
    },
    "an input of setup-python": {
        "w.yml": _workflow(
            "pull_request", "{uses: actions/setup-python@1, with: {pip-install: ruff}}"
        ),
    },
    "an isolated build of a checkout": {
        "w.yml": _workflow("pull_request", "run: pip install --no-deps ../FLUX"),
    },
    "an isolated build of a wheel": {
        "w.yml": _workflow("pull_request", "run: python -m build --wheel ."),
    },
    "a name beside --no-deps": {
        "w.yml": _workflow("pull_request", "run: pip install --no-deps ruff"),
    },
    "a package the constraints do not hold": {
        "w.yml": _workflow("pull_request", _HOLD, "run: pip install pytest left-pad"),
        **_HELD,
    },
    "an install in the step that sets the constraints": {
        "w.yml": _workflow(
            "pull_request",
            "run: |\n          bash scripts/ci_install.sh constraints\n"
            "          pip install pytest",
        ),
        **_HELD,
    },
    "constraints that a condition can skip": {
        "w.yml": _workflow(
            "pull_request",
            "{if: runner.os == 'Linux', run: bash scripts/ci_install.sh constraints}",
            "run: pip install pytest",
        ),
        **_HELD,
    },
    "options before the subcommand": {
        "w.yml": _workflow("pull_request", "run: python -m pip --no-cache-dir install -U pytest"),
    },
    "pip as one word": {"w.yml": _workflow("pull_request", "run: python3 -mpip install ruff")},
    "a quiet uv tool": {"w.yml": _workflow("pull_request", "run: uv -q tool install ruff")},
    "a uv pip sync": {"w.yml": _workflow("pull_request", "run: uv pip sync requirements.txt")},
    "make behind a variable": {
        "w.yml": _workflow("pull_request", "run: BIN= make smoke"),
        "Makefile": "smoke:\n\tpip install requests\n",
    },
    "a script by its workspace path": {
        "w.yml": _workflow("pull_request", 'run: bash "${GITHUB_WORKSPACE}/scripts/setup.sh"'),
        "scripts/setup.sh": "pip install mypy\n",
    },
    "an upgrade of the project's own distribution": {
        "w.yml": _workflow("pull_request", _HOLD, "run: pip install flux-stats"),
        "uv.lock": '[[package]]\nname = "flux-stats"\nsource = {editable = "."}\n',
        TOOLCHAIN: "setuptools==1\n",
    },
    "an attached requirements file": {
        "w.yml": _workflow("pull_request", "run: pip install --requirement=docs/requirements.txt"),
    },
    "a repository address under constraints": {
        "w.yml": _workflow("pull_request", _HOLD, "run: pip install git+https://example.org/x"),
        **_HELD,
    },
    "a wildcard pin": {"w.yml": _workflow("pull_request", "run: pip install ruff==0.*")},
    "a release step outside the packaging job": {
        "w.yml": _workflow("push", '{if: "' + _RELEASE_ONLY + '", run: pip install twine}'),
    },
    "a script whose argument list is one per line": {
        "w.yml": _workflow("pull_request", "run: python tools/run.py"),
        "tools/run.py": 'subprocess.run(\n    [\n        "pip",\n        "install",\n    ]\n)\n',
    },
    "a reusable workflow asked for the newest": {
        "w.yml": "on:\n  pull_request:\njobs:\n  j:\n    uses: ./x.yml\n    with: {newest: true}\n",
    },
    "a job that asks for the newest": {
        "w.yml": (
            "on:\n  pull_request:\njobs:\n  j:\n    env:\n      FLUX_DEPS: newest\n"
            "    steps:\n      - run: bash scripts/ci_install.sh project\n"
        ),
    },
    "a command that asks for the newest": {
        "w.yml": _workflow(
            "pull_request", "run: FLUX_DEPS=newest bash scripts/ci_install.sh project"
        ),
    },
    "a workflow that asks for the newest": {
        "w.yml": "env:\n  FLUX_DEPS: newest\n"
        + _workflow("pull_request", "run: bash scripts/ci_install.sh project"),
    },
}


def _plant(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / (f".github/workflows/{name}" if name == "w.yml" else name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


@posix
@pytest.mark.unit
@pytest.mark.parametrize("files", _PLANTED.values(), ids=_PLANTED.keys())
def test_the_guard_sees_a_floating_install(tmp_path: Path, files: dict[str, str]) -> None:
    assert floating_installs(_plant(tmp_path, files)), "a floating install went unseen"


@posix
@pytest.mark.unit
def test_the_guard_accepts_what_the_constraints_hold(tmp_path: Path) -> None:
    steps = (_HOLD, "run: pip install --upgrade pip pytest dist/one.whl", "run: python -m build .")
    planted = _plant(tmp_path, {"w.yml": _workflow("pull_request", *steps), **_HELD})
    assert floating_installs(planted) == []


@pytest.mark.unit
@pytest.mark.parametrize(
    "command",
    [
        "pip install --require-hashes --no-deps -r requirements.txt",
        "pip install --no-deps --no-build-isolation -e packages/flux-stats -e .",
        'python -m pip install --quiet "pyyaml==6.0.4" "uv==0.11.23"  # both pinned',
        "pip install --no-index dist/flux_stats-1.whl",
        "python -m build --no-isolation --outdir dist .",
        "uv sync --locked --extra dev",
        "python -m uv sync --frozen --project e2e/roundtrip",
        "uvx --exclude-newer 2026-12-18 --from cffconvert==2.0.0 cffconvert --validate",
        '{ echo "the extra is missing: uv sync --extra dev" >&2',
        'pip install "uv==0.11.23" > /dev/null 2>&1',
    ],
)
def test_the_guard_accepts_an_install_that_cannot_float(command: str) -> None:
    assert _floating(command) == []


@pytest.mark.unit
@pytest.mark.parametrize(
    "command",
    [
        "uv sync --frozen",
        "uv sync --frozen --extra dev",
        "uv sync --frozen --project .",
        "uv sync --frozen --project e2e/aws",
        "uv sync --frozen --project e2e/roundtrip-two",
        "uv run --frozen --project e2e/roundtrip pytest",
    ],
)
def test_the_guard_takes_a_frozen_lock_from_the_round_trip_alone(command: str) -> None:
    assert _floating(command), "a stale lock would go unseen"


@pytest.mark.unit
@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_every_scheduled_workflow_installs_the_newest_releases(path: Path) -> None:
    if "ci_install.sh" not in path.read_text(encoding="utf-8"):
        pytest.skip("installs nothing of the project")
    document = _document(path)
    # PyYAML reads the key `on` as the boolean True.
    if "schedule" in document.get("on", document.get(True)):
        assert (document.get("env") or {}).get("FLUX_DEPS") in _CHOICES, path.name


@pytest.mark.unit
@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_a_run_on_the_newest_releases_keeps_them_out_of_the_pip_cache(path: Path) -> None:
    if "FLUX_DEPS" not in path.read_text(encoding="utf-8"):
        pytest.skip("installs the same way on every run")
    for name, job in _document(path)["jobs"].items():
        for step in job.get("steps", []):
            cache = (step.get("with") or {}).get("cache", "")
            assert cache in ("", _CACHE, _CACHE_OFF_ON_TAG), name


@pytest.mark.unit
def test_a_release_smoke_tests_the_wheel_with_the_newest_dependencies_first() -> None:
    steps = _document(ROOT / ".github" / "workflows" / "ci.yml")["jobs"]["packaging"]["steps"]
    runs = [(step.get("if"), step.get("run", "")) for step in steps]
    release = runs.index((_RELEASE_ONLY, _SMOKE))
    held = next(i for i, (_, run) in enumerate(runs) if "ci_install.sh constraints" in run)
    assert release < held, "the constraints are set before the release smoke test runs"
    caches = [step["with"]["cache"] for step in steps if "cache" in step.get("with", {})]
    assert caches == [_CACHE_OFF_ON_TAG], "a tag run saves the newest releases in the pip cache"


def _table(package: str, *keys: str) -> list[str]:
    path = ROOT / "packages" / package / "pyproject.toml"
    table: Any = tomllib.loads(path.read_text(encoding="utf-8"))
    for key in keys:
        table = table[key]
    return table


@pytest.mark.unit
def test_the_lock_records_a_pip_that_reads_dependency_groups() -> None:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    version = next(p["version"] for p in lock["package"] if p["name"] == "pip")
    assert tuple(int(n) for n in version.split(".")[:2]) >= (25, 1), version


@pytest.mark.unit
def test_the_pins_of_the_flux_stats_job_cover_what_it_installs() -> None:
    asked = {_name(r) for r in _table("flux-stats", "dependency-groups", "test")}
    missing = asked | {"pip", "build", "setuptools", "wheel"}
    missing -= _pins(ROOT / STATS_PINS)
    assert not missing, f"regenerate {STATS_PINS}: {sorted(missing)}"


@pytest.mark.unit
def test_the_lock_and_the_pins_of_the_agentic_job_cover_what_it_installs() -> None:
    package = "flux-engine-agentic"
    asked = _table(package, "project", "optional-dependencies", "model-signing")
    asked = asked + _table(package, "dependency-groups", "test")
    asked = asked + _table(package, "project", "dependencies")
    built_here = {"flux-sim-engine", "flux-stats"}
    missing = {_name(r) for r in asked} - built_here - _locked(ROOT) - _pins(ROOT / AGENTIC_PINS)
    assert not missing, f"add to {AGENTIC_PINS[:-4]}.in and regenerate: {sorted(missing)}"


# ---- what the script itself runs ----

_STUB = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$STUB_LOG"
if [[ "$*" == *"uv export"* ]]; then
  out=""
  while [[ $# -gt 0 ]]; do [[ "$1" == "-o" ]] && out="$2"; shift; done
  echo "pytest==1.0.0" > "$out"
fi
"""


def _run(tmp_path: Path, deps: str | None, *args: str) -> tuple[int, list[str], dict[str, str]]:
    stub = tmp_path / "bin" / "python"
    stub.parent.mkdir()
    stub.write_text(_STUB, encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    log, github_env = tmp_path / "calls", tmp_path / "github-env"
    env = {
        "PATH": f"{stub.parent}{os.pathsep}{os.environ['PATH']}",
        "STUB_LOG": str(log),
        "GITHUB_ENV": str(github_env),
        "RUNNER_TEMP": str(tmp_path),
    }
    if deps is not None:
        env["FLUX_DEPS"] = deps
    done = subprocess.run(
        ["bash", str(SCRIPT), *args], cwd=ROOT, env=env, capture_output=True, text=True
    )
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    lines = github_env.read_text(encoding="utf-8").splitlines() if github_env.exists() else []
    return done.returncode, calls, dict(line.split("=", 1) for line in lines)


@posix
@pytest.mark.unit
@pytest.mark.parametrize("deps", [None, "locked"])
def test_the_locked_install_takes_every_version_and_hash_from_the_lock(
    tmp_path: Path, deps: str | None
) -> None:
    code, calls, _ = _run(
        tmp_path, deps, "project", "--extra", "dev", "--extra", "sql", "--group", "accuracy"
    )
    assert code == 0, calls
    export = next(c for c in calls if "uv export" in c)
    assert "--locked" in export and "--no-emit-workspace" in export
    assert "--extra dev --extra sql --group accuracy" in export
    installs = [c for c in calls if c.startswith("-m pip install")]
    assert len(installs) == 3, calls
    for call in installs:
        assert _floating(call) == [], call
    assert "-m pip check" in calls


@posix
@pytest.mark.unit
def test_the_newest_install_resolves_the_ranges(tmp_path: Path) -> None:
    code, calls, _ = _run(
        tmp_path, "newest", "project", "--extra", "dev", "--group", "accuracy", "--extra", "sql"
    )
    assert code == 0, calls
    assert calls == [
        "-m pip install --upgrade pip",
        "-m pip install -e packages/flux-stats -e .[dev,sql] --group accuracy",
    ]


@posix
@pytest.mark.unit
@pytest.mark.parametrize(
    "deps, call",
    [
        ("locked", "-m pip install --no-deps --no-build-isolation ../FLUX"),
        ("newest", "-m pip install --no-deps ../FLUX"),
    ],
)
def test_a_checkout_leaves_every_dependency_as_it_is(tmp_path: Path, deps: str, call: str) -> None:
    code, calls, _ = _run(tmp_path, deps, "checkout", "../FLUX")
    assert (code, calls) == (0, [call])


_VARIABLES = {"PIP_CONSTRAINT", "PIP_BUILD_CONSTRAINT", "UV_CONSTRAINT", "UV_BUILD_CONSTRAINT"}


@posix
@pytest.mark.unit
def test_constraints_hold_the_lock_and_the_toolchain(tmp_path: Path) -> None:
    code, calls, exported = _run(tmp_path, "locked", "constraints")
    assert code == 0, calls
    assert "--locked" in next(c for c in calls if "uv export" in c)
    assert set(exported) == _VARIABLES and len(set(exported.values())) == 1
    held = _pins(Path(exported["PIP_CONSTRAINT"]))
    assert held == {"pytest"} | _pins(ROOT / TOOLCHAIN)


@posix
@pytest.mark.unit
def test_a_file_of_pins_adds_only_what_the_lock_does_not_record(tmp_path: Path) -> None:
    pins = tmp_path / "pins.txt"
    pins.write_text(
        "# made by hand\npytest==9\nsigner==1 ; python_full_version < '3.12'\n"
        "signer==2 ; python_full_version >= '3.12'\n",
        encoding="utf-8",
    )
    code, calls, exported = _run(tmp_path, "locked", "constraints", "--with", str(pins))
    assert code == 0, calls
    written = Path(exported["PIP_CONSTRAINT"]).read_text(encoding="utf-8").splitlines()
    assert [line for line in written if line.startswith(("pytest", "signer"))] == [
        "pytest==1.0.0",
        "signer==1 ; python_full_version < '3.12'",
        "signer==2 ; python_full_version >= '3.12'",
    ]


@posix
@pytest.mark.unit
def test_a_file_can_stand_in_for_the_lock(tmp_path: Path) -> None:
    code, calls, exported = _run(tmp_path, "locked", "constraints", "--only", STATS_PINS)
    assert (code, calls, set(exported)) == (0, [], _VARIABLES)
    written = Path(exported["PIP_CONSTRAINT"]).read_text(encoding="utf-8")
    assert written == (ROOT / STATS_PINS).read_text(encoding="utf-8")


@posix
@pytest.mark.unit
@pytest.mark.parametrize("args", [(), ("--only", STATS_PINS), ("--with", AGENTIC_PINS)])
def test_the_newest_run_sets_no_constraint(tmp_path: Path, args: tuple[str, ...]) -> None:
    assert _run(tmp_path, "newest", "constraints", *args) == (0, [], {})


@posix
@pytest.mark.unit
@pytest.mark.parametrize(
    "deps, args",
    [
        ("sideways", ["project"]),
        ("locked", []),
        ("locked", ["elsewhere"]),
        ("locked", ["project", "dev"]),
        ("locked", ["project", "--extra"]),
        ("locked", ["checkout"]),
        ("locked", ["constraints", STATS_PINS]),
        ("newest", ["constraints", "--only", ".github/ci/gone.txt"]),
    ],
)
def test_an_argument_the_script_does_not_know_installs_nothing(
    tmp_path: Path, deps: str, args: list[str]
) -> None:
    code, calls, exported = _run(tmp_path, deps, *args)
    assert code == 2 and calls == [] and exported == {}
