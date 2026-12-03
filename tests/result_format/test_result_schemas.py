# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The ``--json`` result's version and schemas (docs/spec/RESULT-SPEC.md), unit level.

Real runs of every facade stage against the schemas are in ``test_real_results.py``.
"""

from __future__ import annotations

import copy
import json
from importlib.resources import files
from typing import Any, Dict

import pytest
from jsonschema import Draft202012Validator

from flux_engine.api.stages import StageResult
from flux_engine.cli import main
from flux_engine.describe import self_describe
from flux_engine.engine import envelope
from flux_engine.result_format import (
    FORMAT_VERSION,
    SCHEMA_STAGES,
    result_schema,
    schema_file_name,
    schema_id,
    schema_ids,
)

pytestmark = pytest.mark.unit

#: The definitions every stage's schema holds alike: the envelope, its error and the shared formats.
_SHARED_DEFINITIONS = ("formatVersion", "digest", "runId", "error")


def _printed(capsys: pytest.CaptureFixture[str]) -> Dict[str, Any]:
    out = capsys.readouterr().out
    document: Dict[str, Any] = json.loads(out)
    return document


def test_the_format_version_is_major_dot_minor() -> None:
    major, minor = FORMAT_VERSION.split(".")
    assert (major, minor) == ("1", "2")


@pytest.mark.parametrize(
    ("argv", "status"),
    [
        (["explain", "FLX-2109", "--json"], 0),
        (["explain", "FLX-9999", "--json"], 1),
        (["--json", "--version"], 0),
    ],
    ids=["success", "failure", "version"],
)
def test_every_document_carries_the_format_version(
    argv: list[str], status: int, capsys: pytest.CaptureFixture[str]
) -> None:
    """A command without a schema of its own and a failure carry it too."""
    assert main(argv) == status
    document = _printed(capsys)
    assert document["formatVersion"] == FORMAT_VERSION
    assert set(document) == {"formatVersion", "stage", "exitCode", "ok", "artifacts", "error"}


def test_a_usage_error_carries_the_format_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exited:
        main(["--json", "plan", "--no-such-option"])
    assert exited.value.code == 2
    document = _printed(capsys)
    assert document["exitCode"] == 2
    assert document["formatVersion"] == FORMAT_VERSION
    assert document["formatVersion"] == FORMAT_VERSION
    assert set(document) == {"formatVersion", "stage", "exitCode", "ok", "artifacts", "error"}


def test_the_facade_envelope_is_what_the_command_prints(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Same keys, same values, same bytes once dumped as the command dumps them."""
    from flux_engine.cli._output import _result_text

    result = StageResult(
        stage="plan",
        exit_code=1,
        _artifacts={"code": "FLX-2107", "pipeline": object(), "where": files("flux_engine")},
        stderr="FLX-2107: no plan\n",
        error_code="FLX-2107",
    )
    document = envelope(result)
    assert "pipeline" not in document["artifacts"]
    assert isinstance(document["artifacts"]["where"], str)
    assert json.dumps(document, indent=2, sort_keys=True) == _result_text(result, as_json=True)
    assert document["error"] == {"code": "FLX-2107", "message": "FLX-2107: no plan"}


def test_a_key_that_is_not_a_string_prints_as_the_facade_holds_it() -> None:
    """A dict keyed by numbers is printed by its string keys, sorted as strings, on both sides."""
    from flux_engine.cli._output import _result_text

    result = StageResult(stage="plan", exit_code=0, _artifacts={"byYear": {10: 1, 9: 2, 2: 3}})
    document = envelope(result)
    assert list(document["artifacts"]["byYear"]) == ["10", "9", "2"]
    printed = _result_text(result, as_json=True)
    assert printed == json.dumps(document, indent=2, sort_keys=True)
    assert list(json.loads(printed)["artifacts"]["byYear"]) == ["10", "2", "9"]


@pytest.mark.parametrize("stage", SCHEMA_STAGES)
def test_each_schema_is_a_draft_2020_12_schema_named_by_its_stage(stage: str) -> None:
    schema = result_schema(stage)
    Draft202012Validator.check_schema(schema)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["$id"] == schema_id(stage)
    definitions = schema["$defs"]
    for shape in ("succeeded", "failed"):
        assert definitions[shape]["properties"]["stage"] == {"const": stage}
    assert definitions["succeeded"]["properties"]["artifacts"] == {
        "$ref": f"#/$defs/{stage}Artifacts"
    }


@pytest.mark.parametrize("stage", SCHEMA_STAGES)
def test_the_shared_definitions_are_the_same_in_every_schema(stage: str) -> None:
    reference = result_schema("validate")["$defs"]
    definitions = result_schema(stage)["$defs"]
    for name in _SHARED_DEFINITIONS:
        assert definitions[name] == reference[name], name
    for shape in ("succeeded", "failed"):
        mine = copy.deepcopy(definitions[shape])
        theirs = copy.deepcopy(reference[shape])
        for document in (mine, theirs):
            document.pop("description")
            document["properties"].pop("stage")
            if shape == "succeeded":
                document["properties"].pop("artifacts")
        assert mine == theirs, shape


def test_run_holds_each_stage_artifacts_as_that_stage_states_them() -> None:
    """``run``'s plan, apply, verify and ship are the stages' own artifacts, not a copy that drifts."""
    run = result_schema("run")["$defs"]
    for stage in ("plan", "apply", "verify", "ship"):
        mine = dict(run[f"{stage}Artifacts"])
        theirs = dict(result_schema(stage)["$defs"][f"{stage}Artifacts"])
        mine.pop("description")
        theirs.pop("description")
        assert mine == theirs, stage


def test_the_package_ships_exactly_one_schema_per_stage_and_the_progress_event() -> None:
    shipped = sorted(
        entry.name
        for entry in files("flux_engine.result_format").joinpath("schemas").iterdir()
        if entry.name.endswith(".json")
    )
    expected = [schema_file_name(stage) for stage in SCHEMA_STAGES]
    assert shipped == sorted([*expected, "progress-event-1.schema.json"])


def test_a_stage_without_a_schema_is_a_key_error() -> None:
    with pytest.raises(KeyError):
        result_schema("explain")
    with pytest.raises(KeyError):
        schema_id("explain")


def test_self_describe_names_the_version_and_every_schema() -> None:
    described = self_describe()["result_format"]
    assert described == {"version": FORMAT_VERSION, "schemas": schema_ids()}
    for stage, identifier in described["schemas"].items():
        assert result_schema(stage)["$id"] == identifier


def _plan_success() -> Dict[str, Any]:
    digest = "sha256:" + "0" * 64
    return envelope(
        StageResult(
            stage="plan",
            exit_code=0,
            _artifacts={
                "run_id": "0123456789abcdef",
                "run_dir": "/state/runs/0123456789abcdef",
                "staged": False,
                "plan_digest": digest,
                "input_digest": digest,
            },
        )
    )


def test_a_document_the_schema_describes_passes() -> None:
    Draft202012Validator(result_schema("plan")).validate(_plan_success())


@pytest.mark.parametrize(
    "break_it",
    [
        pytest.param(lambda d: d["artifacts"].pop("run_id"), id="required-artifact-missing"),
        pytest.param(lambda d: d.update(formatVersion="2.0"), id="another-major"),
        pytest.param(lambda d: d.pop("formatVersion"), id="no-format-version"),
        pytest.param(lambda d: d["artifacts"].update(run_id="RUN"), id="malformed-run-id"),
        pytest.param(lambda d: d.update(error={"code": None, "message": "x"}), id="ok-with-error"),
        pytest.param(lambda d: d.update(stage="apply"), id="another-stage"),
        pytest.param(lambda d: d.update(ok=False), id="failed-without-error"),
    ],
)
def test_the_schema_refuses_a_document_that_breaks_the_contract(break_it: Any) -> None:
    """Each guard fails on purpose once, so a schema that accepts anything cannot pass this file."""
    document = _plan_success()
    break_it(document)
    assert list(Draft202012Validator(result_schema("plan")).iter_errors(document))


def test_a_later_minor_version_and_an_unknown_key_still_pass() -> None:
    """RESULT-SPEC section 2: a 1.x schema accepts every 1.x document."""
    document = _plan_success()
    document["formatVersion"] = "1.7"
    document["somethingNew"] = {"added": True}
    document["artifacts"]["also_new"] = 1
    Draft202012Validator(result_schema("plan")).validate(document)


def test_a_failure_with_a_catalogued_code_and_one_without_both_pass() -> None:
    schema = result_schema("verify")
    for code in ("FLX-2109", None):
        document = envelope(
            StageResult(stage="verify", exit_code=1, stderr="no run", error_code=code)
        )
        Draft202012Validator(schema).validate(document)
    malformed = envelope(StageResult(stage="verify", exit_code=1, error_code="E42"))
    assert list(Draft202012Validator(schema).iter_errors(malformed))
