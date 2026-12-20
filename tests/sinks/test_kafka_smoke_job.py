# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Every pull request starts real Kafka brokers: the ``Kafka smoke`` job of ci.yml.

The tests that start brokers in Docker are slow, so all of them run daily in the Kafka integration
workflow, and a few of them, named in the Makefile's ``KAFKA_SMOKE_TESTS``, run on every event.
These checks keep that job in the gate and the names it runs pointing at tests that exist, without
starting Docker.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import List

import yaml

ROOT = Path(__file__).resolve().parents[2]


def _smoke_tests() -> List[str]:
    lines = (ROOT / "Makefile").read_text("utf-8").splitlines()
    start = lines.index("KAFKA_SMOKE_TESTS = \\")
    names: List[str] = []
    for line in lines[start + 1 :]:
        names.append(line.strip().rstrip("\\").strip().strip("'"))
        if not line.endswith("\\"):
            break
    return names


def test_the_kafka_smoke_job_runs_on_every_event_and_the_gate_waits_for_it() -> None:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text("utf-8"))
    job = workflow["jobs"]["kafka-smoke"]
    assert "if" not in job, "every job the gate waits for runs on every event"
    assert [step["run"] for step in job["steps"] if "run" in step][-1] == "make kafka-smoke"
    assert "kafka-smoke" in workflow["jobs"]["ci-gate"]["needs"]


def test_every_smoke_test_the_makefile_names_exists() -> None:
    names = _smoke_tests()
    assert len(names) >= 2, names
    for name in names:
        path, _, function = name.partition("::")
        function = re.sub(r"\[.*\]$", "", function)
        source = (ROOT / path).read_text("utf-8")
        assert re.search(rf"^def {re.escape(function)}\(", source, re.MULTILINE), name
