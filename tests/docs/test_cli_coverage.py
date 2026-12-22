# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The documentation is held to the command line: every command is run by a page, or listed.

``cli_coverage.py`` says what the rule is. These tests hold the real repository to it, and
try the rule on pages and a parser of their own, so that each way it can go wrong is seen
to fail.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Callable, Dict, List, Mapping, Optional, Tuple

import pytest

from flux_engine.cli import build_parser
from tests.documents import write_documents

from .cli_coverage import (
    _SUBSTITUTION,
    NO_EXAMPLE_YET,
    REPO_ROOT,
    commands,
    examples,
    invocations,
    listing,
    main,
    problems,
    resolve,
)

pytestmark = pytest.mark.unit

#: How many commands no tested page runs yet. Lower it when an entry leaves ``NO_EXAMPLE_YET``
#: because a page now runs the command. Raising it means a command was added with no page,
#: and the pull request that does that has to say why.
COMMANDS_WITHOUT_AN_EXAMPLE = 8


def test_every_command_is_run_by_a_tested_page_or_listed_with_a_reason() -> None:
    assert problems(REPO_ROOT) == []


def test_the_list_of_commands_without_an_example_only_gets_shorter() -> None:
    assert len(NO_EXAMPLE_YET) == COMMANDS_WITHOUT_AN_EXAMPLE, (
        f"NO_EXAMPLE_YET holds {len(NO_EXAMPLE_YET)} commands. When a page starts to run one, "
        "delete its entry and lower COMMANDS_WITHOUT_AN_EXAMPLE to match. A longer list means a "
        "command has no example: give it one, or say in the pull request why it cannot have one."
    )
    assert list(NO_EXAMPLE_YET) == sorted(NO_EXAMPLE_YET), "keep the list in order"


def test_the_commands_are_the_ones_that_do_something_and_not_their_groups() -> None:
    found = commands()
    assert {"init", "clone start", "clone entry add"} <= set(found)
    assert not {"clone", "clone entry"} & set(found)
    assert len(found) == len(set(found))


# --- finding the commands in a shell script -------------------------------------------------

SUB = _SUBSTITUTION


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        pytest.param("fluxsim init demo", [["init", "demo"]], id="plain"),
        pytest.param(
            "cd demo && fluxsim run . --verify | head -n 3",
            [["run", ".", "--verify"]],
            id="after && and before a pipe",
        ),
        pytest.param(
            "RUN=$(fluxsim run . -o out) && fluxsim verify out/$RUN",
            [["run", ".", "-o", "out"], ["verify", "out/$RUN"]],
            id="inside $( )",
        ),
        pytest.param("FOO=1 BAR=2 fluxsim plan .", [["plan", "."]], id="assignments before it"),
        pytest.param("rundir=out fluxsim run .", [["run", "."]], id="a lower case assignment"),
        pytest.param("env -i FOO=1 fluxsim run .", [["run", "."]], id="env with an option"),
        pytest.param("fluxsim run . \\\n  --verify", [["run", ".", "--verify"]], id="continuation"),
        pytest.param("fluxsim run . > out.txt 2>&1", [["run", "."]], id="redirections"),
        pytest.param(
            "fluxsim run . > out.txt --verify",
            [["run", ".", "--verify"]],
            id="a redirection in the middle",
        ),
        pytest.param("fluxsim describe 2>&1 | head", [["describe"]], id="a descriptor, 2>&1"),
        pytest.param(
            "fluxsim verify out 2>/dev/null | grep x",
            [["verify", "out"]],
            id="a descriptor, 2>/dev/null",
        ),
        pytest.param("fluxsim run . 5 > out", [["run", ".", "5"]], id="a number is an argument"),
        pytest.param(
            "fluxsim ship . --run-id $(ls -t | head -1) -o ../out",
            [["ship", ".", "--run-id", SUB, "-o", "../out"]],
            id="arguments after a substitution",
        ),
        pytest.param(
            "fluxsim run . --id=$(cat id) -o out",
            [["run", ".", f"--id={SUB}", "-o", "out"]],
            id="a substitution inside a word",
        ),
        pytest.param(
            "fluxsim run . --id=$(cat $(ls)) -o out",
            [["run", ".", f"--id={SUB}", "-o", "out"]],
            id="a substitution inside a substitution",
        ),
        pytest.param(
            'fluxsim explain "a \\"b\\" c"',
            [["explain", 'a "b" c']],
            id="an escaped quote inside a quote",
        ),
        pytest.param(
            'fluxsim run . --id=$(echo "a \\") b") -o out',
            [["run", ".", f"--id={SUB}", "-o", "out"]],
            id="an escaped quote and a parenthesis in a quote inside a substitution",
        ),
        pytest.param(
            "fluxsim run . --id=$(echo ')') -o out",
            [["run", ".", f"--id={SUB}", "-o", "out"]],
            id="a parenthesis in single quotes inside a substitution",
        ),
        pytest.param(
            "echo >\nfluxsim run .", [["run", "."]], id="a redirection with no target at its end"
        ),
        pytest.param("fluxsim explain a#b", [["explain", "a#b"]], id="a # inside a word"),
        pytest.param(
            "fluxsim sample c.yml 'a b'  # exit 1",
            [["sample", "c.yml", "a b"]],
            id="a quoted word and a comment",
        ),
        pytest.param(
            "fluxsim run . --note '|' --out x",
            [["run", ".", "--note", "|", "--out", "x"]],
            id="a quoted operator",
        ),
        pytest.param("fluxsim init a; fluxsim init b", [["init", "a"], ["init", "b"]], id="two"),
        pytest.param("if fluxsim verify out; then echo ok; fi", [["verify", "out"]], id="if"),
        pytest.param(
            "while read x; do fluxsim validate $x; done", [["validate", "$x"]], id="a loop"
        ),
        pytest.param("( cd x && fluxsim plan . )", [["plan", "."]], id="a subshell"),
        pytest.param('x="$(fluxsim init y)"', [["init", "y"]], id="a quoted substitution"),
        pytest.param("x=`fluxsim run .`", [["run", "."]], id="backticks"),
        pytest.param(
            "cat > x.yml <<EOF\nfluxsim init fake\nEOF\nfluxsim validate .",
            [["validate", "."]],
            id="a here-document",
        ),
        pytest.param(
            "cat <<'EOF' > x\nfluxsim init fake\nEOF\nfluxsim validate .",
            [["validate", "."]],
            id="a here-document with a quoted terminator",
        ),
        pytest.param(
            "cat <<-EOF\n\tfluxsim init fake\n\tEOF\nfluxsim validate .",
            [["validate", "."]],
            id="a here-document whose terminator is indented with tabs, <<-",
        ),
        pytest.param(
            "cat <<EOF\n\tEOF\nfluxsim validate .",
            [],
            id="a plain here-document does not end at an indented terminator",
        ),
        pytest.param("fluxsim run . <<< 'fluxsim init x'", [["run", "."]], id="a here-string"),
        pytest.param("fluxsim run . \\", [["run", "."]], id="a backslash at the end"),
        pytest.param(
            "fluxsim run . \\\r\n  --verify",
            [["run", ".", "--verify"]],
            id="a continuation with a windows line end",
        ),
        pytest.param(
            "fluxsim run .\r\nfluxsim verify out\r\n",
            [["run", "."], ["verify", "out"]],
            id="windows line ends",
        ),
        pytest.param(
            "# a note \\\nfluxsim run .", [["run", "."]], id="a comment does not continue"
        ),
        pytest.param("echo fluxsim init x", [], id="an argument of echo"),
        pytest.param("which fluxsim", [], id="an argument of which"),
        pytest.param("uvx --from flux-sim-engine fluxsim init demo", [], id="run by uvx"),
        pytest.param("fluxsim-other init", [], id="another program"),
        pytest.param("# fluxsim init demo", [], id="a comment"),
        pytest.param("echo hi > fluxsim", [], id="the target of a redirection"),
        pytest.param('echo "\nfluxsim explain x\n"', [], id="inside a quote that spans lines"),
        pytest.param("echo ';' fluxsim init x", [], id="after a quoted semicolon"),
        pytest.param("fluxsim 'a quote never closed\nfluxsim init x", [], id="an open quote"),
        pytest.param(
            'fluxsim "a quote never closed\nfluxsim init x', [], id="an open double quote"
        ),
        pytest.param("", [], id="nothing"),
    ],
)
def test_a_command_is_found_where_a_shell_would_run_it(
    script: str, expected: List[List[str]]
) -> None:
    assert invocations(script) == expected


# --- reading the words into a command ---------------------------------------------------------


def _parser(key_type: Optional[Callable[[str], object]] = None) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fluxsim")
    parser.add_argument("--json", action="store_true")
    top = parser.add_subparsers(dest="command")
    top.add_parser("init").add_argument("target")
    run = top.add_parser("run")
    run.add_argument("--verify", action="store_true")
    run.add_argument("--out")
    if key_type is not None:
        run.add_argument("--key", type=key_type)
    group = top.add_parser("clone").add_subparsers(dest="clone_command")
    group.add_parser("start")
    group.add_parser("stop").add_argument("--wait")
    return parser


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        pytest.param(["init", "demo"], ("init",), id="a command"),
        pytest.param(["--json", "init", "demo"], ("init",), id="a global option before it"),
        pytest.param(["run", "--out=x"], ("run",), id="--option=value"),
        pytest.param(["run", "--ver"], ("run",), id="an abbreviated option"),
        pytest.param(["clone", "start"], ("clone", "start"), id="a command in a group"),
        pytest.param(["clone", "stop", "--wait", "5"], ("clone", "stop"), id="and its option"),
        pytest.param(["run", "--help"], None, id="help of a command"),
        pytest.param(["--help"], None, id="top help"),
        pytest.param(["clone"], None, id="a group alone"),
        pytest.param([], None, id="nothing"),
        pytest.param(["nonsense"], None, id="no such command"),
        pytest.param(["init"], None, id="a missing argument"),
        pytest.param(["init", "demo", "--no-such-option"], None, id="an option it lacks"),
    ],
)
def test_the_words_after_fluxsim_are_read_as_argparse_reads_them(
    words: List[str], expected: Optional[Tuple[str, ...]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert resolve(_parser(), words) == expected
    assert capsys.readouterr() == ("", ""), "reading the words prints nothing"


def test_the_real_command_line_is_read_the_same_way() -> None:
    parser = build_parser()
    assert resolve(parser, ["init", "demo"]) == ("init",)
    assert resolve(parser, ["--json", "init", "demo"]) == ("init",)
    assert resolve(parser, ["clone", "--help"]) is None


# --- the rule, tried on pages and a parser of its own ---------------------------------------

A = "docs/how-to/a.md"
B = "docs/how-to/b.md"
REASON = "no page runs it yet"


def _site(tmp_path: Path, files: Mapping[str, str]) -> Path:
    return write_documents(tmp_path / "repo", files)


def _console(*commands: str) -> str:
    return "```console\n" + "".join(f"$ {command}\n" for command in commands) + "```\n"


EVERY_COMMAND = _console("fluxsim init demo", "fluxsim run --verify", "fluxsim clone start")
SHOWN: Dict[str, List[str]] = {
    "init": [f"{A}:1"],
    "run": [f"{A}:1"],
    "clone start": [f"{A}:1"],
}
UNREADABLE = "```console\noutput before any command\n```\n"
WITH_STOP = EVERY_COMMAND + "\n" + _console("fluxsim clone stop")


@pytest.mark.parametrize(
    ("page", "listed", "fragments"),
    [
        pytest.param(EVERY_COMMAND, {"clone stop": REASON}, [], id="every command run or listed"),
        pytest.param(
            EVERY_COMMAND,
            {},
            [["`fluxsim clone stop` has no run example", "COMMANDS_WITHOUT_AN_EXAMPLE"]],
            id="a command with no example and no entry, told the whole fix",
        ),
        pytest.param(
            WITH_STOP,
            {"clone stop": REASON},
            [
                [
                    f"`fluxsim clone stop` is run at {A}:",
                    "delete it from NO_EXAMPLE_YET",
                    "COMMANDS_WITHOUT_AN_EXAMPLE",
                ]
            ],
            id="an entry that a page now runs has to come out",
        ),
        pytest.param(
            EVERY_COMMAND,
            {"clone stop": REASON, "clone halt": REASON},
            [["`clone halt` is in NO_EXAMPLE_YET and is not a command"]],
            id="an entry that is no command",
        ),
        pytest.param(
            EVERY_COMMAND,
            {"clone stop": "later"},
            [["`clone stop` is in NO_EXAMPLE_YET without a reason"]],
            id="an entry with no reason",
        ),
    ],
)
def test_the_rule_names_what_is_wrong_and_how_to_mend_it(
    tmp_path: Path, page: str, listed: Dict[str, str], fragments: List[List[str]]
) -> None:
    found = problems(_site(tmp_path, {A: page}), listed, _parser())
    assert len(found) == len(fragments)
    for message, pieces in zip(found, fragments, strict=True):
        assert all(piece in message for piece in pieces), message


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        pytest.param(
            {A: EVERY_COMMAND, B: "```bash\nfluxsim clone stop\n```\n"},
            {**SHOWN, "clone stop": [f"{B}:1"]},
            id="a bash block runs a command",
        ),
        pytest.param(
            {A: "intro\n\n" + _console("fluxsim init x", "fluxsim init y")},
            {"init": [f"{A}:3"]},
            id="the place is the page and the line of the block",
        ),
        pytest.param(
            {A: EVERY_COMMAND, "docs/adr/0001-a.md": _console("fluxsim clone stop")},
            SHOWN,
            id="a page that is not tested does not count",
        ),
        pytest.param(
            {
                A: EVERY_COMMAND,
                B: '<!-- skip: next "needs the network" -->\n' + _console("fluxsim clone stop"),
            },
            SHOWN,
            id="a block that a skip leaves out",
        ),
        pytest.param(
            {A: EVERY_COMMAND, B: "```text\n$ fluxsim clone stop\n```\n"}, SHOWN, id="a text block"
        ),
        pytest.param(
            {A: EVERY_COMMAND, B: "```bash\n# fluxsim clone stop\necho fluxsim clone stop\n```\n"},
            SHOWN,
            id="a comment and an echo",
        ),
        pytest.param(
            {A: EVERY_COMMAND, B: _console("fluxsim clone stop --help")}, SHOWN, id="help"
        ),
        pytest.param({A: EVERY_COMMAND, B: _console("fluxsim clone")}, SHOWN, id="a group alone"),
        pytest.param(
            {A: EVERY_COMMAND, B: _console("fluxsim clone halt")}, SHOWN, id="no such command"
        ),
        pytest.param(
            {A: EVERY_COMMAND, B: _console("fluxsim clone stop --nonsense")},
            SHOWN,
            id="a usage error",
        ),
        pytest.param(
            {A: EVERY_COMMAND, B: "```python\nprint('fluxsim clone stop')\n```\n"},
            SHOWN,
            id="a python block",
        ),
    ],
)
def test_what_the_tested_pages_run_and_where(
    tmp_path: Path, files: Dict[str, str], expected: Dict[str, List[str]]
) -> None:
    assert examples(_site(tmp_path, files), _parser()) == expected


def test_an_example_is_read_without_reading_the_file_it_names(tmp_path: Path) -> None:
    opened: List[str] = []

    def reads_a_file(path: str) -> bytes:
        opened.append(path)
        raise argparse.ArgumentTypeError(f"{path}: no such file")

    parser = _parser(reads_a_file)
    root = _site(tmp_path, {A: _console("fluxsim run --key missing.key")})
    assert "run" in examples(root, parser)
    assert opened == []
    assert resolve(parser, ["run", "--key", "missing.key"]) is None
    assert opened == ["missing.key"]


# --- the report and the command line ----------------------------------------------------------


def _run(capsys: pytest.CaptureFixture[str], *arguments: str) -> Tuple[int, str, str]:
    """The command line of the check: its exit status, standard output and standard error."""
    return (main(list(arguments)), *capsys.readouterr())


def test_the_listing_says_where_each_command_runs_or_why_it_does_not(tmp_path: Path) -> None:
    many = "\n".join(_console("fluxsim init x") for _ in range(5))
    root = _site(tmp_path, {A: many + "\n" + _console("fluxsim run", "fluxsim clone start")})
    rows = listing(root, {"clone stop": REASON}, _parser()).splitlines()
    assert [" ".join(row.split()) for row in rows[1:]] == [
        f"run run {A}:21",
        f"clone start run {A}:21",
        f"clone stop none {REASON}",
    ]
    assert rows[0].count(A) == 3, "three places are shown"
    assert rows[0].endswith("and 2 more"), "and the rest are counted"


def test_the_command_line_passes_on_the_repository_and_lists_on_request(
    capsys: pytest.CaptureFixture[str],
) -> None:
    total = len(commands())
    summary = f"{total} commands: {total - len(NO_EXAMPLE_YET)} run by a tested page, "
    code, out, err = _run(capsys)
    assert (code, err) == (0, "")
    assert summary in out
    code, out, err = _run(capsys, "--list")
    assert (code, err) == (0, "")
    # A command that is still on the list shows with its reason, and one that a page runs with where.
    listed = next(iter(NO_EXAMPLE_YET))
    assert all(
        text in out for text in (summary, listed, NO_EXAMPLE_YET[listed], "run     README.md:")
    )


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        pytest.param(_console("fluxsim init demo"), "has no run example", id="no example"),
        pytest.param(UNREADABLE, A, id="a page the harness cannot read, named"),
    ],
)
def test_the_command_line_fails_and_says_what_is_wrong(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], page: str, expected: str
) -> None:
    code, out, err = _run(capsys, "--root", str(_site(tmp_path, {A: page})))
    assert (code, out) == (1, "")
    assert expected in err


def test_a_page_the_harness_cannot_read_is_named_by_the_error(tmp_path: Path) -> None:
    caught = pytest.raises(ValueError, examples, _site(tmp_path, {A: UNREADABLE}), _parser())
    assert f"{A}: output before any" in str(caught.value)
