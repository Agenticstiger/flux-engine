# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim boundary count``: write the directly-follows counts that may leave an event log.

The stage is tested through the command. The pins are the ones a person relies on: the document is
the counts of the declared edges to the byte, a count beneath the owner's minimum refuses and
writes nothing, a name that exists is never replaced, the command makes no state directory and
keeps nothing, nothing of the log reaches the output or a refusal, and the ``--json`` envelope says
what it holds.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.cli import main
from flux_engine.concordance.boundary.counts_document import (
    COUNTS_DOCUMENT_SCHEMA_URL,
    read_counts_document,
)
from flux_engine.concordance.boundary.event_declaration import (
    EVENT_LOG_DECLARATION_SCHEMA_URL,
    read_event_log_declaration,
)

pytestmark = pytest.mark.unit

MARKER = "zz-loan-id-88"


def _log(many: int = 6) -> Dict[str, Any]:
    """A library's loans: every one requested and approved, most returned."""
    loans = [f"{MARKER}-{index}" for index in range(many)]
    relationships = lambda ids: [{"objectId": item} for item in ids]  # noqa: E731
    return {
        "objectTypes": [{"name": "loan"}],
        "eventTypes": [{"name": "request"}, {"name": "approve"}, {"name": "return"}],
        "objects": [{"id": item, "type": "loan"} for item in loans],
        "events": [
            {
                "id": f"{MARKER}-ev-1",
                "type": "request",
                "time": "2026-01-01T10:00:00Z",
                "relationships": relationships(loans),
            },
            {
                "id": f"{MARKER}-ev-2",
                "type": "approve",
                "time": "2026-01-02T10:00:00Z",
                "relationships": relationships(loans),
            },
            {
                "id": f"{MARKER}-ev-3",
                "type": "return",
                "time": "2026-01-09T10:00:00Z",
                "relationships": relationships(loans[:-1]),
            },
        ],
    }


def _declaration(*edges: Tuple[str, str]) -> Dict[str, Any]:
    pairs = edges or (("request", "approve"), ("approve", "return"), ("return", "request"))
    return {
        "_schemaURL": EVENT_LOG_DECLARATION_SCHEMA_URL,
        "objectTypes": [
            {"name": "loan", "edges": [{"from": a, "to": b} for a, b in pairs]},
        ],
    }


def _files(tmp_path: Path, log: Any = None, declaration: Any = None) -> Tuple[Path, Path]:
    log_path = tmp_path / "loans.ocel.json"
    declaration_path = tmp_path / "loans.declaration.json"
    log_path.write_text(json.dumps(log if log is not None else _log()), encoding="utf-8")
    declaration_path.write_text(
        json.dumps(declaration if declaration is not None else _declaration()), encoding="utf-8"
    )
    return log_path, declaration_path


def _count(capsys: pytest.CaptureFixture[str], *arguments: str) -> Tuple[int, str, str]:
    code = main(["boundary", "count", *arguments])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _args(tmp_path: Path, out: str = "counts.json", *more: str) -> List[str]:
    log_path, declaration_path = (
        _files(tmp_path)
        if not (tmp_path / "loans.ocel.json").exists()
        else (
            tmp_path / "loans.ocel.json",
            tmp_path / "loans.declaration.json",
        )
    )
    return [
        "--event-log",
        f"file://{log_path}",
        "--declare",
        str(declaration_path),
        "-o",
        str(tmp_path / out),
        *more,
    ]


def test_the_command_writes_the_document_and_says_what_it_wrote(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = _count(capsys, *_args(tmp_path))
    assert (code, err) == (0, "")
    document = read_counts_document(tmp_path / "counts.json")
    declaration = read_event_log_declaration(tmp_path / "loans.declaration.json")
    assert document.declaration_digest == declaration.digest and document.min_count == 5
    assert [dict(row) for row in document.rows] == [
        {"objectType": "loan", "from": "approve", "to": "return", "count": 5},
        {"objectType": "loan", "from": "request", "to": "approve", "count": 6},
        {"objectType": "loan", "from": "return", "to": "request", "count": 0},
    ]
    assert "3 directly-follows counts over 1 object types, minimum count 5" in out
    assert declaration.digest in out


def test_the_json_envelope_names_what_the_document_holds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = _count(capsys, "--json", *_args(tmp_path))
    assert code == 0
    envelope = json.loads(out)
    assert envelope["stage"] == "boundary-count" and envelope["ok"] is True
    assert envelope["exitCode"] == 0 and envelope["error"] is None
    digest = read_counts_document(tmp_path / "counts.json").declaration_digest
    assert envelope["artifacts"] == {
        "path": str(tmp_path / "counts.json"),
        "format": COUNTS_DOCUMENT_SCHEMA_URL,
        "rows": 3,
        "declarationDigest": digest,
        "minCount": 5,
    }


def test_the_same_log_and_declaration_are_the_same_document_to_the_byte(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _count(capsys, *_args(tmp_path, "a.json"))[0] == 0
    assert _count(capsys, *_args(tmp_path, "b.json"))[0] == 0
    assert (tmp_path / "a.json").read_bytes() == (tmp_path / "b.json").read_bytes()


def test_the_command_makes_no_state_directory_and_keeps_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    code, _, _ = _count(capsys, *_args(tmp_path))
    assert code == 0
    assert list(work.iterdir()) == []
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "counts.json",
        "loans.declaration.json",
        "loans.ocel.json",
        "work",
    ]


def test_there_is_no_state_directory_option_to_give_it() -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["boundary", "count", "--state-dir", "x"])
    assert stopped.value.code == 2


def test_a_declared_edge_nothing_followed_is_in_the_document_at_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _files(tmp_path, declaration=_declaration(("approve", "request"), ("request", "approve")))
    assert _count(capsys, *_args(tmp_path))[0] == 0
    rows = {
        (r["from"], r["to"]): r["count"]
        for r in read_counts_document(tmp_path / "counts.json").rows
    }
    assert rows == {("approve", "request"): 0, ("request", "approve"): 6}


# ----------------------------------------------------------------------- the floor


def test_a_count_beneath_the_minimum_refuses_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _files(tmp_path, log=_log(many=3))
    code, out, err = _count(capsys, "--json", *_args(tmp_path))
    assert code == 1
    envelope = json.loads(out)
    assert envelope["ok"] is False and envelope["error"]["code"] == "FLX-5044"
    assert "request" in err and "approve" in err
    assert not (tmp_path / "counts.json").exists()


def test_the_refusal_names_the_edges_and_never_a_count(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _files(tmp_path, log=_log(many=4))  # request to approve is 4, approve to return is 3
    code, out, _ = _count(capsys, "--json", *_args(tmp_path))
    assert code == 1
    message = json.loads(out)["error"]["message"].split(" -- ", 1)[1]
    assert "'request'" in message and "'approve'" in message and "'return'" in message
    assert "2 edges" in message and "fewer than 5 objects" in message
    assert "3" not in message and "4" not in message
    assert MARKER not in message


def test_a_lower_minimum_lets_the_small_counts_through_and_is_recorded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _files(tmp_path, log=_log(many=3))
    code, out, _ = _count(capsys, *_args(tmp_path, "counts.json", "--min-count", "1"))
    assert code == 0 and "minimum count 1" in out
    assert read_counts_document(tmp_path / "counts.json").min_count == 1


@pytest.mark.parametrize("floor", ["0", "-1", "1001", "five", "5.5", ""])
def test_a_minimum_that_is_not_from_one_to_a_thousand_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], floor: str
) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["boundary", "count", *_args(tmp_path, "counts.json", "--min-count", floor)])
    assert stopped.value.code == 2
    assert not (tmp_path / "counts.json").exists()


@pytest.mark.parametrize("floor", ["1", "1000"])
def test_the_ends_of_the_range_are_allowed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], floor: str
) -> None:
    _files(tmp_path, log=_log(many=1500) if floor == "1000" else _log())
    code, _, _ = _count(capsys, *_args(tmp_path, "counts.json", "--min-count", floor))
    assert code == 0


# --------------------------------------------------------------------- the refusals


def test_a_name_that_exists_is_refused_and_left_as_it_was(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "counts.json").write_text("the owner's own text", encoding="utf-8")
    code, out, err = _count(capsys, "--json", *_args(tmp_path))
    assert code == 1
    assert json.loads(out)["error"]["code"] == "FLX-5044" and "FLX-5044" in err
    assert (tmp_path / "counts.json").read_text(encoding="utf-8") == "the owner's own text"


def test_a_missing_directory_is_not_made(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = _count(capsys, *_args(tmp_path, "nope/counts.json"))
    assert code == 1 and "FLX-5044" in err
    assert not (tmp_path / "nope").exists()


def test_a_declaration_that_is_refused_is_flx_5045_and_nothing_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _files(tmp_path, declaration={"_schemaURL": EVENT_LOG_DECLARATION_SCHEMA_URL})
    code, out, err = _count(capsys, "--json", *_args(tmp_path))
    assert code == 1
    assert json.loads(out)["error"]["code"] == "FLX-5045" and "FLX-5045" in err
    assert not (tmp_path / "counts.json").exists()


def test_a_declaration_that_is_a_link_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _files(tmp_path)
    (tmp_path / "link.json").symlink_to(tmp_path / "loans.declaration.json")
    args = _args(tmp_path)
    args[3] = str(tmp_path / "link.json")
    code, _, err = _count(capsys, *args)
    assert code == 1 and "FLX-5045" in err and not (tmp_path / "counts.json").exists()


def test_the_declaration_is_read_before_the_log(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Both are wrong: the question is checked before the owner's records are opened."""
    _files(tmp_path, log={"objectTypes": []}, declaration={"_schemaURL": "x"})
    code, out, _ = _count(capsys, "--json", *_args(tmp_path))
    assert code == 1 and json.loads(out)["error"]["code"] == "FLX-5045"


def test_a_log_that_is_refused_keeps_its_code_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _files(tmp_path, log={"objectTypes": []})
    code, out, err = _count(capsys, "--json", *_args(tmp_path))
    assert code == 1
    assert json.loads(out)["error"]["code"] == "FLX-5043" and "FLX-5043" in err
    assert not (tmp_path / "counts.json").exists()


def test_a_log_that_is_not_a_file_url_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _args(tmp_path)
    args[1] = str(tmp_path / "loans.ocel.json")
    code, _, err = _count(capsys, *args)
    assert code == 1 and "FLX-5043" in err and "file://" in err


def test_a_declared_name_the_log_does_not_hold_gives_zeros_not_a_refusal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _files(tmp_path, declaration=_declaration(("lend", "collect")))
    assert _count(capsys, *_args(tmp_path))[0] == 0
    (row,) = read_counts_document(tmp_path / "counts.json").rows
    assert row["count"] == 0


@pytest.mark.parametrize("missing", ["--event-log", "--declare", "-o"])
def test_every_option_the_command_needs_is_required(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], missing: str
) -> None:
    args = _args(tmp_path)
    at = args.index(missing)
    del args[at : at + 2]
    with pytest.raises(SystemExit) as stopped:
        main(["boundary", "count", *args])
    assert stopped.value.code == 2


def test_the_group_without_a_subcommand_names_both(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["boundary"])
    assert stopped.value.code == 2
    assert "commit, count" in capsys.readouterr().err


# -------------------------------------------------------- nothing of the log leaves


def test_nothing_of_the_log_is_in_the_document_the_output_or_a_refusal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log_path, _ = _files(tmp_path)
    seen: List[str] = []
    for arguments in (
        _args(tmp_path),
        ["--json", *_args(tmp_path, "other.json")],
        _args(tmp_path, "counts.json"),  # a taken name, refused
    ):
        _, out, err = _count(capsys, *arguments)
        seen += [out, err]
    seen.append((tmp_path / "counts.json").read_text(encoding="utf-8"))
    for text in seen:
        assert MARKER not in text
        assert "2026-01-0" not in text
        assert log_path.name not in text.replace(str(tmp_path), "")


# --------------------------------------------------------------------- the docs


def _page() -> Path:
    return Path(__file__).resolve().parents[2] / "docs" / "reference" / "boundary-counts.md"


def _documented_artifact_keys() -> List[str]:
    section = _page().read_text(encoding="utf-8").split("### `artifacts`", 1)[1].split("### ", 1)[0]
    return sorted(
        line.split("|")[1].strip().strip("`")
        for line in section.splitlines()
        if line.startswith("| `")
    )


def test_the_artifacts_the_reference_page_lists_are_the_ones_the_command_prints(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = _count(capsys, "--json", *_args(tmp_path))
    assert code == 0
    assert sorted(json.loads(out)["artifacts"]) == _documented_artifact_keys()


def test_the_error_codes_the_reference_page_lists_exist() -> None:
    import flux_engine.concordance.errors  # noqa: F401  (registers the 5000 band)
    from flux_stats.errors import catalog

    section = _page().read_text(encoding="utf-8").split("### Error codes", 1)[1]
    listed = {part.split("]")[0] for part in section.split("| [FLX-")[1:]}
    assert listed >= {"5043", "5044", "5045"}
    known = {entry.code for entry in catalog()}
    assert {f"FLX-{code}" for code in listed} <= known


# ------------------------------------------- the floor is held to objects, not to steps


def _one_object_going_round(times: int) -> Dict[str, Any]:
    """One loan that is requested and approved again and again."""
    events = []
    for index in range(times):
        events.append(
            {
                "id": f"{MARKER}-round-{index}-a",
                "type": "request",
                "time": f"2026-03-{index + 1:02d}T10:00:00Z",
                "relationships": [{"objectId": f"{MARKER}-only"}],
            }
        )
        events.append(
            {
                "id": f"{MARKER}-round-{index}-b",
                "type": "approve",
                "time": f"2026-03-{index + 1:02d}T11:00:00Z",
                "relationships": [{"objectId": f"{MARKER}-only"}],
            }
        )
    return {
        "objectTypes": [{"name": "loan"}],
        "eventTypes": [{"name": "request"}, {"name": "approve"}],
        "objects": [{"id": f"{MARKER}-only", "type": "loan"}],
        "events": events,
    }


def test_one_object_that_repeats_a_step_does_not_make_a_count_that_may_leave(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _files(
        tmp_path,
        log=_one_object_going_round(9),
        declaration=_declaration(("request", "approve"), ("approve", "request")),
    )
    code, out, err = _count(capsys, "--json", *_args(tmp_path))
    assert code == 1
    envelope = json.loads(out)
    assert envelope["error"]["code"] == "FLX-5044"
    assert "2 edges" in envelope["error"]["message"]
    assert not (tmp_path / "counts.json").exists()
    assert MARKER not in out + err


def test_the_same_steps_by_enough_objects_may_leave(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _files(tmp_path, log=_log(many=5), declaration=_declaration(("request", "approve")))
    assert _count(capsys, *_args(tmp_path))[0] == 0
    rows = {
        (r["from"], r["to"]): r["count"]
        for r in read_counts_document(tmp_path / "counts.json").rows
    }
    assert rows[("request", "approve")] == 5


def test_a_lower_floor_lets_one_object_through_and_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _files(
        tmp_path,
        log=_one_object_going_round(9),
        declaration=_declaration(("request", "approve")),
    )
    assert _count(capsys, *_args(tmp_path, "counts.json", "--min-count", "1"))[0] == 0
    assert read_counts_document(tmp_path / "counts.json").min_count == 1


# --------------------------------------------- what can be known without the log is known first


def test_a_taken_name_is_found_before_the_log_is_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.stages import boundary_count as stage

    def not_read(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the log was read")

    monkeypatch.setattr(stage, "read_ocel_log", not_read)
    (tmp_path / "counts.json").write_text("mine", encoding="utf-8")
    code, _, err = _count(capsys, *_args(tmp_path))
    assert code == 1 and "FLX-5044" in err and "taken" in err


def test_a_missing_directory_is_found_before_the_log_is_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.stages import boundary_count as stage

    monkeypatch.setattr(
        stage, "read_ocel_log", lambda *a, **k: (_ for _ in ()).throw(AssertionError())
    )
    code, _, err = _count(capsys, *_args(tmp_path, "nope/counts.json"))
    assert code == 1 and "no directory beside it" in err


def test_a_declaration_whose_document_the_reader_would_not_read_is_refused_before_the_log(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.stages import boundary_count as stage

    monkeypatch.setattr(
        stage, "read_ocel_log", lambda *a, **k: (_ for _ in ()).throw(AssertionError())
    )
    astral = "\U0001f600" * 254
    declaration = {
        "_schemaURL": EVENT_LOG_DECLARATION_SCHEMA_URL,
        "objectTypes": [
            {
                "name": f"{astral}{index:02d}",
                "edges": [{"from": f"a{edge}", "to": "b"} for edge in range(256)],
            }
            for index in range(64)
        ],
    }
    _files(tmp_path, declaration=declaration)
    code, out, _ = _count(capsys, "--json", *_args(tmp_path))
    assert code == 1
    error = json.loads(out)["error"]
    assert (
        error["code"] == "FLX-5044"
        and "would give a document this reader does not read" in error["message"]
    )
    assert not (tmp_path / "counts.json").exists()


def test_a_floor_a_direct_caller_got_wrong_is_refused_before_anything_is_read(
    tmp_path: Path,
) -> None:
    from flux_engine.core.errors import FluxError
    from flux_engine.stages.boundary_count import boundary_count

    for bad in (0, 1001, True, 5.0, "5", None):
        with pytest.raises(FluxError) as caught:
            boundary_count(
                event_log_uri="file:///does/not/exist",
                declaration=tmp_path / "missing.json",
                out=tmp_path / "x.json",
                min_count=bad,  # type: ignore[arg-type]
            )
        assert caught.value.code.code == "FLX-5044", bad


def test_a_output_of_the_wrong_kind_is_a_refusal_not_a_type_error(tmp_path: Path) -> None:
    from flux_engine.core.errors import FluxError
    from flux_engine.stages.boundary_count import boundary_count

    log_path, declaration_path = _files(tmp_path)
    for bad in (None, 3, b"x"):
        with pytest.raises(FluxError) as caught:
            boundary_count(
                event_log_uri=f"file://{log_path}",
                declaration=declaration_path,
                out=bad,  # type: ignore[arg-type]
            )
        assert caught.value.code.code == "FLX-5044"


# ------------------------------------------------------------------------ the options


@pytest.mark.parametrize(
    "option", ["--event-log", "--declare", "-o", "--min-count", "--max-log-bytes"]
)
def test_an_option_given_twice_is_a_usage_error_not_a_dropped_value(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], option: str
) -> None:
    args = _args(tmp_path, "counts.json", "--min-count", "5", "--max-log-bytes", "5000")
    at = args.index(option)
    with pytest.raises(SystemExit) as stopped:
        main(["boundary", "count", *args, option, args[at + 1]])
    assert stopped.value.code == 2
    assert "given once" in capsys.readouterr().err
    assert not (tmp_path / "counts.json").exists()


@pytest.mark.parametrize("floor", [" 5", "+5", "\u0665", "5_0", "5\n", "0x5", "05555"])
def test_a_floor_is_ascii_digits_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], floor: str
) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["boundary", "count", *_args(tmp_path, "counts.json", "--min-count", floor)])
    assert stopped.value.code == 2
    assert not (tmp_path / "counts.json").exists()


def test_the_name_in_the_success_line_is_written_out(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    name = "a\nforged line.json"
    code, out, _ = _count(capsys, *_args(tmp_path, name))
    assert code == 0
    assert out.splitlines()[0].startswith("wrote ") and "\\u000a" in out.splitlines()[0]
    assert len(out.splitlines()) == 3


# ------------------------------------------------------------------------ the size of the log


def test_a_log_past_the_bound_is_refused_and_the_message_names_the_option(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _args(tmp_path)
    size = (tmp_path / "loans.ocel.json").stat().st_size
    code, out, err = _count(capsys, *args, "--max-log-bytes", str(size - 1))
    assert (code, out) == (1, "")
    assert "FLX-5043" in err and f"({size - 1} bytes)" in err and "--max-log-bytes" in err
    assert MARKER not in err and not (tmp_path / "counts.json").exists()
    assert _count(capsys, *args, "--max-log-bytes", str(size))[0] == 0


def test_a_log_over_the_default_bound_is_read_when_the_option_allows_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """White space makes the file large and the log small, so the test needs no large document."""
    from flux_engine.cli.commands.boundary import DEFAULT_MAX_LOG_BYTES

    args = _args(tmp_path)
    log_path = tmp_path / "loans.ocel.json"
    text = log_path.read_bytes()
    log_path.write_bytes(text + b" " * (DEFAULT_MAX_LOG_BYTES + 1 - len(text)))
    code, _, err = _count(capsys, *args)
    assert code == 1 and "(16777216 bytes)" in err and "--max-log-bytes" in err
    code, out, err = _count(capsys, *args, "--max-log-bytes", str(DEFAULT_MAX_LOG_BYTES + 1))
    assert (code, err) == (0, "") and "3 directly-follows counts" in out


def test_the_default_bound_is_the_readers_and_the_pages_name_it() -> None:
    from flux_engine.cli.commands.boundary import DEFAULT_MAX_LOG_BYTES as parsed
    from flux_engine.concordance.boundary.ocel import OcelLimits
    from flux_engine.stages.boundary_count import DEFAULT_MAX_LOG_BYTES as staged

    limits = OcelLimits()
    assert parsed == staged == limits.max_bytes
    page = _page().read_text(encoding="utf-8")
    section = page[page.index("## The size of the log") : page.index("## The document")]
    assert "--max-log-bytes" in section
    # `max_relationships` is not on the page: each one is an object, so the brackets run out first.
    assert limits.max_relationships > limits.max_containers
    for bound in (
        f"{limits.max_bytes:,} bytes",
        f"{limits.max_containers:,} opening brackets",
        f"{limits.max_events:,} events",
        f"{limits.max_objects:,} objects",
        f"at most {limits.max_depth} levels",
        f"{limits.max_string_chars:,} characters",
    ):
        assert bound in section, bound


@pytest.mark.parametrize("bound", ["0", "-1", "five", "5.5", "", " 5", "1_000", "16MiB"])
def test_a_bound_that_is_no_whole_number_of_bytes_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], bound: str
) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["boundary", "count", *_args(tmp_path), f"--max-log-bytes={bound}"])
    assert stopped.value.code == 2
    assert "argument --max-log-bytes: " in capsys.readouterr().err
    assert not (tmp_path / "counts.json").exists()


def test_a_bound_a_direct_caller_got_wrong_is_refused_before_anything_is_read(
    tmp_path: Path,
) -> None:
    from flux_engine.core.errors import FluxError
    from flux_engine.stages.boundary_count import boundary_count

    for bad in (0, -1, True, 5.0, "5", None):
        with pytest.raises(FluxError) as caught:
            boundary_count(
                event_log_uri="file:///does/not/exist",
                declaration=tmp_path / "missing.json",
                out=tmp_path / "x.json",
                max_log_bytes=bad,  # type: ignore[arg-type]
            )
        assert caught.value.code.code == "FLX-5043", bad
