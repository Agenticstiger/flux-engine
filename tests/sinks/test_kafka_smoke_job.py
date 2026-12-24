# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Every pull request starts real Kafka brokers: the ``Kafka smoke`` job of ci.yml.

The tests that start brokers in Docker are slow, so all of them run daily in the Kafka integration
workflow, and a few of them, named in the Makefile's ``KAFKA_SMOKE_TESTS``, run on every event.
These checks keep that job in the gate and the names it runs pointing at tests that exist, and every
file of live Kafka tests in a job of the Kafka integration workflow, without starting Docker.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import List, Set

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


def _live_kafka_files() -> Set[str]:
    """The test files that start a broker, told by what they say when there is no Docker."""
    return {
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "tests").rglob("test_*.py")
        if path != Path(__file__).resolve()
        and re.search(r"_docker_works\(\)|needs Docker", source := path.read_text("utf-8"))
        and "confluent_kafka" in source
        and "pytest.mark.slow" in source
    }


def test_every_file_of_live_kafka_tests_runs_in_the_kafka_integration_workflow() -> None:
    """The slow suite's jobs install no Kafka client, so a file of live tests skips there unseen."""
    path = ROOT / ".github" / "workflows" / "kafka-integration.yml"
    jobs = yaml.safe_load(path.read_text("utf-8"))["jobs"].values()
    ran = [step["run"] for job in jobs for step in job["steps"] if "run" in step]
    targets = [run.removeprefix("make ") for run in ran if run.startswith("make ")]
    makefile = (ROOT / "Makefile").read_text("utf-8")
    named: Set[str] = set()
    for target in targets:
        recipe = re.search(rf"^{re.escape(target)}:.*\n((?:\t.*\n)+)", makefile, re.MULTILINE)
        assert recipe is not None, target
        for line in recipe.group(1).splitlines():
            if "pytest" in line:  # a path of its own, not the value of an option such as --ignore
                named.update(re.findall(r"(?<=\s)tests/[\w/]+\.py", line))
    live = _live_kafka_files()
    assert len(live) >= 5, live
    assert live - named == set()
