# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The plan records how a plugin's worker ran: the mechanism, its policy's digest and its limits.

The policy digest is the engine's ``jcs-document`` digest of a document that holds no path of this
machine, so two machines that apply the same policy record the same digest.
"""

from __future__ import annotations

import json
import sys
import sysconfig
from pathlib import Path
from typing import Any, Dict

import pytest

from flux_engine.core.canonical import canonical_bytes
from flux_engine.core.digest import digest_of_document
from flux_engine.generators.sandbox import AllowedGenerators, _host, _policy
from flux_engine.stages.plan import plan

from ..conftest import plugin_bundle
from .conftest import mechanism

pytestmark = pytest.mark.integration

PLATFORM_DOCUMENTS = ("seatbelt", "landlock", "bubblewrap", "none")


def _plan_document(bundle: Path, state: Path, mode: str = "auto") -> Dict[str, Any]:
    done = plan(
        bundle,
        state_dir=state,
        allow_generators=AllowedGenerators(("learned",), sandbox=mode),
        generator_path=bundle.parent / "site",
    )
    assert done.exit_code == 0, done.stderr
    return json.loads(next(state.glob("**/plan.json")).read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def test_the_plan_records_mechanism_policy_digest_and_limits_for_each_plugin(
    installed: Path, tmp_path: Path
) -> None:
    bundle = plugin_bundle(tmp_path, options={"temperature": "1"})
    recorded = _plan_document(bundle, tmp_path / "state")["generators"]["payment_recovery_moment"]
    limits = _host.default_limits()
    assert recorded["sandbox"] == {
        "mechanism": mechanism(),
        "policyDigest": digest_of_document(
            _policy.document(mechanism()), subject="generatorSandboxPolicy"
        ).value,
        "limits": {
            "wallSeconds": 3600,
            "cpuSeconds": limits.cpu_seconds,
            "memoryBytes": limits.memory_bytes,
        },
    }


def test_none_records_its_own_digest_and_the_same_limits(installed: Path, tmp_path: Path) -> None:
    bundle = plugin_bundle(tmp_path, options={"temperature": "1"})
    recorded = _plan_document(bundle, tmp_path / "state", "none")["generators"][
        "payment_recovery_moment"
    ]["sandbox"]
    assert recorded["mechanism"] == "none"
    assert (
        recorded["policyDigest"]
        == digest_of_document({"mechanism": "none"}, subject="generatorSandboxPolicy").value
    )
    assert set(recorded["limits"]) == {"wallSeconds", "cpuSeconds", "memoryBytes"}


@pytest.mark.parametrize("name", PLATFORM_DOCUMENTS)
def test_the_policy_digest_holds_no_path_and_is_the_same_on_two_machines(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = canonical_bytes(_policy.document(name))
    for place in (sys.prefix, sys.exec_prefix, sys.base_prefix, str(Path.home()), str(Path.cwd())):
        if len(place) > 1:
            assert place.encode() not in before, place
    elsewhere = tmp_path / "another" / "machine"
    monkeypatch.setattr(sys, "executable", str(elsewhere / "bin" / "python"))
    monkeypatch.setattr(sys, "prefix", str(elsewhere))
    monkeypatch.setattr(
        sysconfig,
        "get_paths",
        lambda *a, **k: {"purelib": str(elsewhere), "platlib": str(elsewhere)},
    )
    monkeypatch.chdir(tmp_path)
    assert canonical_bytes(_policy.document(name)) == before


def test_the_policy_documents_differ_by_mechanism() -> None:
    digests = {
        digest_of_document(_policy.document(name), subject="x").value for name in PLATFORM_DOCUMENTS
    }
    assert len(digests) == len(PLATFORM_DOCUMENTS)


def test_a_changed_limit_moves_the_plan_digest(
    installed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    digests = []
    for cpu in (3600, 3000):
        monkeypatch.setattr(
            _host,
            "default_limits",
            lambda cpu=cpu: _host.Limits(cpu_seconds=cpu, memory_bytes=1 << 31),
        )
        bundle = plugin_bundle(tmp_path, name=f"b{cpu}", options={"temperature": "1"})
        document = _plan_document(bundle, tmp_path / f"state{cpu}")
        assert document["generators"]["payment_recovery_moment"]["sandbox"]["limits"] == {
            "wallSeconds": 3600,
            "cpuSeconds": cpu,
            "memoryBytes": 1 << 31,
        }
        digests.append(document["planDigest"])
    assert digests[0] != digests[1]
