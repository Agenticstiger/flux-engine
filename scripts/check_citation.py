#!/usr/bin/env python3

# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Hold ``CITATION.cff`` to the release it names.

A citation is only useful when it names the version a reader can install, so the file must
agree with the project as it is released:

* ``version`` is ``[project] version`` in ``pyproject.toml``, and the newest dated section of
  ``CHANGELOG.md`` (``## X.Y.Z - YYYY-MM-DD``) is that version;
* ``date-released`` is that section's date;
* ``license`` is ``[project] license``;
* when the tag being built is named (``--tag vX.Y.Z``, or ``GITHUB_REF`` is
  ``refs/tags/vX.Y.Z``, as in a run started from a tag), the tag is ``v`` and the version;
* and no release tag this checkout holds is newer than the version, so the file cannot be left
  behind a release. A release cut, which moves the version before its tag exists, passes. A
  checkout that holds no release tag (a clone made without tags) cannot say, so the check is
  skipped and the output says so.

A version is ``X.Y.Z`` with an optional ``aN``, ``bN`` or ``rcN`` suffix, which is what
docs/RELEASING.md allows for a tag, and a pre-release sorts before its release (PEP 440, as
scripts/release_guard.py orders them).

The file's shape against the Citation File Format schema is checked by ``cffconvert --validate``
(``make citation-check`` runs both). Exit 0 when the file agrees, 1 with one line per problem.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any, List, Mapping, Optional, Sequence, Tuple

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent

# ASCII digits only: ``\d`` alone would take any Unicode decimal digit, which pip does not.
_VERSION = r"[0-9]+\.[0-9]+\.[0-9]+(?:(?:a|b|rc)[0-9]+)?"
_RELEASE = re.compile(rf"^## ({_VERSION}) - ([0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}})$", re.M)
_TAG = re.compile(rf"^v({_VERSION})$")
_PARTS = re.compile(r"([0-9]+)\.([0-9]+)\.([0-9]+)(?:(a|b|rc)([0-9]+))?")

#: The pre-release phases in the order PEP 440 sorts them, and the place a release takes
#: after every pre-release of it.
_PHASES = {"a": 0, "b": 1, "rc": 2}
_FINAL = 3


def _key(version: str) -> Tuple[int, int, int, int, int]:
    """The sort key of a version: ``0.18.0rc1`` sorts before ``0.18.0`` and after ``0.17.9``."""
    match = _PARTS.fullmatch(version)
    if match is None:
        raise ValueError(f"not a version: {version!r}")
    major, minor, patch, phase, number = match.groups()
    return (
        int(major),
        int(minor),
        int(patch),
        _PHASES[phase] if phase else _FINAL,
        int(number) if number else 0,
    )


def release_tags(root: Path) -> Optional[List[str]]:
    """Every release tag the checkout at *root* holds, or ``None`` when git cannot say."""
    try:
        done = subprocess.run(
            ["git", "tag", "--list", "v[0-9]*"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if done.returncode != 0:
        return None
    return [tag for tag in done.stdout.split() if _TAG.match(tag)]


def _highest(tags: Optional[List[str]]) -> Optional[str]:
    return max(tags, key=lambda tag: _key(tag[1:])) if tags else None


def newest_tag(root: Path) -> Optional[str]:
    """The highest release tag the checkout holds, or ``None`` when it holds none."""
    return _highest(release_tags(root))


def tag_named(ref: Optional[str], explicit: bool) -> Tuple[Optional[str], List[str]]:
    """The release tag *ref* names, and a problem when it asks to be one and is not.

    *ref* is a ``--tag`` value (*explicit*) or ``GITHUB_REF``. A tag is ``refs/tags/NAME``;
    another ``refs/`` path is a branch or a pull request and names no tag. A name that is not
    ``vX.Y.Z`` is a problem when it was asked for, or when it starts like a release tag.
    """
    if not ref:
        return None, []
    if ref.startswith("refs/tags/"):
        name = ref[len("refs/tags/") :]
    elif ref.startswith("refs/") and not explicit:
        return None, []
    else:
        name = ref
    if _TAG.match(name):
        return name, []
    if explicit or re.match(r"v[0-9]", name):
        return None, [
            f"{name!r} is not a release tag: vX.Y.Z, with an optional aN, bN or rcN suffix"
        ]
    return None, []


def problems(
    citation: Mapping[str, Any],
    project: Mapping[str, Any],
    changelog: str,
    tag: Optional[str],
    newest: Optional[str],
) -> List[str]:
    """What is wrong with *citation* against the project; an empty list means it agrees."""
    found: List[str] = []
    version = str(citation.get("version", ""))
    is_version = re.fullmatch(_VERSION, version) is not None
    if not is_version:
        found.append(
            f"CITATION.cff names version {version!r}, which is not X.Y.Z "
            "with an optional aN, bN or rcN suffix"
        )
    if version != project.get("version"):
        found.append(
            f"CITATION.cff names version {version!r}, pyproject.toml {project.get('version')!r}"
        )
    releases = _RELEASE.findall(changelog)
    if not releases:
        found.append("CHANGELOG.md has no dated release section (## X.Y.Z - YYYY-MM-DD)")
    else:
        latest, date = max(releases, key=lambda release: _key(release[0]))
        if latest != version:
            found.append(
                f"the newest release in CHANGELOG.md is {latest}, CITATION.cff names {version}"
            )
        elif str(citation.get("date-released", "")) != date:
            found.append(
                f"CITATION.cff has date-released {citation.get('date-released')}, "
                f"CHANGELOG.md dates {version} {date}"
            )
    if citation.get("license") != project.get("license"):
        found.append(
            f"CITATION.cff names licence {citation.get('license')!r}, "
            f"pyproject.toml {project.get('license')!r}"
        )
    if tag is not None and tag != f"v{version}":
        found.append(f"this is tag {tag}, and CITATION.cff names version {version}")
    if newest is not None and is_version and _key(newest[1:]) > _key(version):
        found.append(f"tag {newest} is newer than the version CITATION.cff names, {version}")
    return found


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n", 1)[0])
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="the repository to check")
    parser.add_argument(
        "--tag",
        help=(
            "the release tag being built, vX.Y.Z; an empty value means none "
            "(default: the tag GITHUB_REF names, if it names one)"
        ),
    )
    args = parser.parse_args(argv)
    root: Path = args.root
    try:
        citation = yaml.safe_load((root / "CITATION.cff").read_text(encoding="utf-8"))
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    except (
        OSError,
        UnicodeDecodeError,
        KeyError,
        yaml.YAMLError,
        tomllib.TOMLDecodeError,
    ) as error:
        print(f"cannot read the files to check under {root}: {error!r}", file=sys.stderr)
        return 1
    if not isinstance(citation, dict):
        print("CITATION.cff is not a mapping of keys to values", file=sys.stderr)
        return 1
    ref = args.tag if args.tag is not None else os.environ.get("GITHUB_REF")
    tag, tag_problems = tag_named(ref, explicit=bool(args.tag))
    known = release_tags(root)
    found = tag_problems + problems(citation, project, changelog, tag, _highest(known))
    for problem in found:
        print(f"  {problem}", file=sys.stderr)
    if found:
        print("CITATION.cff does not match the release it names", file=sys.stderr)
        return 1
    print(f"CITATION.cff names {citation['version']}, released {citation['date-released']}")
    if known is None:
        print(
            "note: git could not list the tags here, "
            "so whether CITATION.cff is behind a release was not checked"
        )
    elif not known:
        print(
            "note: this checkout holds no release tag, "
            "so whether CITATION.cff is behind a release was not checked"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
