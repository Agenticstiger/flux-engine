# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Supply-chain hygiene for the workflows: pinned actions, explicit token scope.

Every third-party action is pinned to a commit SHA, with a `# vX.Y.Z` comment so
Dependabot can bump the pin and a reader can see which release it is. A tag
(`@v4`) can be moved after the fact; a SHA cannot. Every workflow also states
its token permissions at the top, so a job added later without its own block
inherits the narrow default instead of the repository's wide one.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parent.parent
_WORKFLOW_DIR = _ROOT / ".github" / "workflows"
# GitHub loads both spellings; a new file must not slip past the checks by using .yaml.
WORKFLOWS = sorted([*_WORKFLOW_DIR.glob("*.yml"), *_WORKFLOW_DIR.glob("*.yaml")])
# A composite action kept in this repository carries `uses:` steps too.
ACTIONS = sorted((_ROOT / ".github" / "actions").glob("**/action.y*ml"))
FILES = [*WORKFLOWS, *ACTIONS]

_USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+)(.*)$", re.MULTILINE)
_SHA = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def _uses_in(node: object) -> list[str]:
    """Every `uses` value in a parsed YAML document, whatever shape it is written in."""
    if isinstance(node, dict):
        found = [v for k, v in node.items() if k == "uses" and isinstance(v, str)]
        for key, value in node.items():
            if key != "uses":
                found.extend(_uses_in(value))
        return found
    if isinstance(node, list):
        return [use for item in node for use in _uses_in(item)]
    return []


def test_the_workflow_directory_is_not_empty() -> None:
    assert WORKFLOWS, "no workflows found; the glob would let every check below pass vacuously"


@pytest.mark.unit
@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_every_action_is_pinned_to_a_commit_and_names_its_release(path: Path) -> None:
    for ref, rest in _USES.findall(path.read_text(encoding="utf-8")):
        if ref.startswith("./"):  # a reusable workflow in this repository
            continue
        _, _, pin = ref.partition("@")
        if ref.startswith("docker://"):  # an image has a digest, not a commit
            assert _DIGEST.fullmatch(pin), f"{path.name}: {ref} is not pinned to a digest"
        else:
            assert _SHA.fullmatch(pin), f"{path.name}: {ref} is not pinned to a commit SHA"
        assert re.search(r"#\s*v\d", rest), f"{path.name}: {ref} has no `# vX.Y.Z` comment"


@pytest.mark.unit
@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_every_workflow_sets_its_token_permissions_at_the_top(path: Path) -> None:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert "permissions" in document, f"{path.name} has no top-level `permissions:` block"


@pytest.mark.unit
@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_the_line_scan_sees_every_uses_entry_the_yaml_has(path: Path) -> None:
    # The pin check above reads lines. This cross-check fails when a file holds a
    # `uses` the line scan cannot see (flow style, a quoted key), so a new shape
    # cannot pass the pin check by being invisible to it.
    text = path.read_text(encoding="utf-8")
    scanned = len(_USES.findall(text))
    parsed = len(_uses_in(yaml.safe_load(text)))
    assert scanned == parsed, f"{path.name}: {parsed} `uses` entries in the YAML, {scanned} seen"


_FLUX_ACTION = "./flux-engine/.github/actions/checkout-flux"
#: The jobs that read another FLUX revision than the pinned one, and so check FLUX out
#: themselves: each with the ref it names.
_OWN_FLUX_CHECKOUTS = {
    ("ci.yml", "published-spec"): "${{ steps.pin.outputs.tag }}",
    ("flux-main.yml", "flux-main"): "main",
}


def _steps(path: Path) -> list[tuple[str, dict]]:
    jobs = yaml.safe_load(path.read_text(encoding="utf-8")).get("jobs", {})
    return [(name, step) for name, job in jobs.items() for step in job.get("steps", [])]


@pytest.mark.unit
def test_only_the_named_jobs_check_flux_out_by_themselves() -> None:
    own = []
    for path in WORKFLOWS:
        for job, step in _steps(path):
            inputs = step.get("with", {})
            if str(inputs.get("repository", "")).casefold() != "agenticstiger/flux":
                continue
            assert inputs["persist-credentials"] is False, f"{path.name}: {job}"
            own.append(((path.name, job), inputs.get("ref")))
    assert sorted(own) == sorted(
        _OWN_FLUX_CHECKOUTS.items()
    ), f"a job that reads FLUX at the pinned commit checks it out through {_FLUX_ACTION}"


@pytest.mark.unit
def test_the_action_checks_flux_out_at_a_full_commit_it_names_itself() -> None:
    action = _ROOT / ".github" / "actions" / "checkout-flux" / "action.yml"
    document = yaml.safe_load(action.read_text(encoding="utf-8"))
    assert list(document["inputs"]) == ["token"]
    (checkout,) = document["runs"]["steps"]
    assert checkout["with"]["repository"] == "Agenticstiger/FLUX"
    assert _SHA.fullmatch(checkout["with"]["ref"])
    assert checkout["with"]["persist-credentials"] is False
