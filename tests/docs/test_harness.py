# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The documentation harness itself: what a block means and what makes it fail."""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path
from typing import List, Tuple

import pytest

from .harness import (
    ACCOUNTED_LANGUAGES,
    RUN_LANGUAGES,
    PageFailure,
    all_markdown,
    diagrams,
    fence_languages,
    flowchart_problems,
    matches,
    run_page,
    shell_scripts,
    skips,
    split_console,
)

pytestmark = pytest.mark.unit


def _page(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "page.md"
    path.write_text(body, encoding="utf-8")
    return path


def _run(tmp_path: Path, body: str):
    scratch = Path(tempfile.mkdtemp(prefix="scratch-", dir=tmp_path))
    return run_page(_page(tmp_path, body), scratch)


def _lines(text: str) -> List[str]:
    return text.splitlines()


# --- reading a console block -------------------------------------------------------


def test_a_console_block_is_commands_each_followed_by_its_output() -> None:
    steps = split_console("$ echo one\none\n$ echo two\ntwo\nthree\n")
    assert [(s.command, s.expected) for s in steps] == [
        ("echo one", ["one"]),
        ("echo two", ["two", "three"]),
    ]


def test_a_command_can_continue_on_the_next_line_with_a_backslash() -> None:
    (step,) = split_console("$ echo a \\\n    b\na b\n")
    assert step.command == "echo a \\\n    b"
    assert step.expected == ["a b"]


def test_a_command_that_is_meant_to_fail_says_so_in_a_comment() -> None:
    plain, failing = split_console("$ true\n$ false   # exit 1\n")
    assert (plain.expected_exit, failing.expected_exit) == (0, 1)


def test_a_here_document_belongs_to_its_command_and_is_not_output() -> None:
    steps = split_console(
        "$ cat > f <<'EOF'\nline one\nline two\nEOF\n$ cat f\nline one\nline two\n"
    )
    assert [s.expected for s in steps] == [[], ["line one", "line two"]]
    assert steps[0].command == "cat > f <<'EOF'\nline one\nline two\nEOF"


def test_a_here_document_that_is_never_closed_is_an_error() -> None:
    with pytest.raises(ValueError, match="never closed"):
        split_console("$ cat <<EOF\nline\n")


def test_output_before_the_first_command_is_an_error() -> None:
    with pytest.raises(ValueError, match="before any"):
        split_console("stray output\n$ true\n")


# --- comparing output ----------------------------------------------------------------


@pytest.mark.parametrize(
    "expected,actual",
    [
        ("a\nb", "a\nb"),
        ("a\nb\n\n", "\n\na\nb  \n"),
        ("run id ... done", "run id 8dec done"),
        ("a\n...\nz", "a\nb\nc\nz"),
        ("a\n...\nz", "a\nz"),
        ("...", ""),
        ("a\n...", "a\nb\nc"),
        ("...\nz", "x\ny\nz"),
        ("x ... y ... z", "x 1 y 2 z"),
    ],
)
def test_output_that_matches(expected: str, actual: str) -> None:
    assert matches(_lines(expected), _lines(actual))


@pytest.mark.parametrize(
    "expected,actual",
    [
        ("a\nb", "a\nc"),
        ("a\nb", "a"),
        ("a", "a\nb"),
        ("a\n...\nz", "a\nb\ny"),
        ("run id ... done", "run id 8dec"),
        ("a\n\nb", "a\nb"),
    ],
)
def test_output_that_does_not_match(expected: str, actual: str) -> None:
    assert not matches(_lines(expected), _lines(actual))


# --- running a page --------------------------------------------------------------------


def test_a_page_whose_blocks_do_what_it_says_passes(tmp_path: Path) -> None:
    report = _run(
        tmp_path,
        "# T\n\n```console\n$ echo hello\nhello\n$ printf 'a\\nb\\n'\na\n...\n```\n",
    )
    assert report.ran == 1 and report.skipped == []


def test_a_block_whose_output_differs_fails_with_the_line_and_a_diff(tmp_path: Path) -> None:
    with pytest.raises(PageFailure) as failure:
        _run(tmp_path, "# T\n\n```console\n$ echo hello\nHELLO\n```\n")
    text = str(failure.value)
    assert "page.md:3" in text and "-HELLO" in text and "+hello" in text


def test_a_command_that_fails_unannounced_fails_the_page(tmp_path: Path) -> None:
    with pytest.raises(PageFailure, match="exited 3"):
        _run(tmp_path, "```console\n$ sh -c 'exit 3'\n```\n")


def test_a_command_that_fails_as_announced_passes(tmp_path: Path) -> None:
    _run(tmp_path, "```console\n$ sh -c 'echo no; exit 1'   # exit 1\nno\n```\n")


def test_a_command_announced_to_fail_that_succeeds_fails_the_page(tmp_path: Path) -> None:
    with pytest.raises(PageFailure, match="exited 0, the page says 1"):
        _run(tmp_path, "```console\n$ true   # exit 1\n```\n")


def test_stderr_is_part_of_the_output(tmp_path: Path) -> None:
    _run(tmp_path, "```console\n$ echo oops >&2\noops\n```\n")


def test_a_here_document_writes_its_file(tmp_path: Path) -> None:
    _run(
        tmp_path,
        '```console\n$ cat > slice.ndjson <<\'EOF\'\n{"a": 1}\nEOF\n$ cat slice.ndjson\n{"a": 1}\n```\n',
    )


def test_a_cd_in_one_block_holds_in_the_next(tmp_path: Path) -> None:
    _run(
        tmp_path,
        "```console\n$ mkdir demo\n$ cd demo\n```\n\n" '```console\n$ basename "$PWD"\ndemo\n```\n',
    )


def test_a_variable_set_in_one_command_holds_in_the_next(tmp_path: Path) -> None:
    _run(
        tmp_path,
        '```console\n$ RUN=$(echo abc)\n$ echo "[$RUN]"\n[abc]\n```\n\n'
        '```console\n$ echo "[$RUN]"\n[abc]\n```\n',
    )


def test_a_variable_set_in_a_bash_block_holds_in_a_console_block(tmp_path: Path) -> None:
    _run(tmp_path, '```bash\nSEED=43\n```\n\n```console\n$ echo "[$SEED]"\n[43]\n```\n')


def test_a_variable_set_by_a_command_that_fails_as_announced_holds(tmp_path: Path) -> None:
    _run(tmp_path, '```console\n$ X=2; false   # exit 1\n$ echo "[$X]"\n[2]\n```\n')


def test_an_unset_variable_is_gone_in_the_next_command(tmp_path: Path) -> None:
    _run(
        tmp_path,
        '```console\n$ X=2\n$ unset X\n$ echo "[${X:-unset}]"\n[unset]\n```\n',
    )


def test_the_shell_s_own_variables_are_not_carried(tmp_path: Path) -> None:
    # Carried, SHLVL would climb by one a command, and the wrapper's status would leak.
    _run(
        tmp_path,
        "```console\n$ echo $SHLVL > one\n$ echo $SHLVL > two\n$ cmp one two\n"
        '$ echo "[${__status:-unset}]"\n[unset]\n```\n',
    )


def test_a_page_that_narrows_path_keeps_its_variables(tmp_path: Path) -> None:
    # PATH keeps one directory, holding a link to bash and no `env`, so the next command
    # still starts but an `env` looked up on PATH would not be found, on any system.
    _run(
        tmp_path,
        '```console\n$ mkdir only-bash && ln -s "$(command -v bash)" only-bash/bash\n'
        '$ KEPT=yes; PATH="$PWD/only-bash"\n$ echo "[$KEPT]"\n[yes]\n```\n',
    )


def test_a_page_s_own_dot_files_are_left_alone(tmp_path: Path) -> None:
    # The harness keeps the directory and the variables it carries outside the page's
    # directory, so a page may write a `.env` or a `.cwd` of its own.
    _run(
        tmp_path,
        "```console\n$ echo DB_URL=x > .env\n$ echo here > .cwd\n$ cat .env .cwd\nDB_URL=x\nhere\n```\n",
    )


def test_a_variable_a_page_sets_does_not_reach_the_next_page(tmp_path: Path) -> None:
    _run(tmp_path, "```console\n$ DOCS_PAGE_PROBE=1\n```\n")
    _run(tmp_path, '```console\n$ echo "[${DOCS_PAGE_PROBE:-unset}]"\n[unset]\n```\n')


def test_a_yaml_block_that_names_a_file_is_written_there(tmp_path: Path) -> None:
    _run(
        tmp_path,
        "```console\n$ mkdir demo\n$ cd demo\n```\n\n"
        "```yaml\n# persona-x.flux.yml\nkind: Persona\n```\n\n"
        "```console\n$ cat persona-x.flux.yml\n# persona-x.flux.yml\nkind: Persona\n```\n",
    )


def test_a_yaml_block_without_a_file_name_is_only_parsed(tmp_path: Path) -> None:
    _run(tmp_path, "```yaml\nkind: Persona\n```\n\n```console\n$ ls\n```\n")
    (scratch,) = [p for p in tmp_path.iterdir() if p.name.startswith("scratch-")]
    assert list(scratch.iterdir()) == []


def test_a_yaml_block_that_does_not_parse_fails_the_page(tmp_path: Path) -> None:
    with pytest.raises(PageFailure, match="does not parse"):
        _run(tmp_path, "```yaml\na: [unclosed\n```\n")


def test_a_json_block_must_parse(tmp_path: Path) -> None:
    _run(tmp_path, '```json\n{"ok": true}\n```\n')
    with pytest.raises(PageFailure, match="does not parse"):
        _run(tmp_path, "```json\n{nope}\n```\n")


def test_a_python_block_runs_and_keeps_its_variables(tmp_path: Path) -> None:
    _run(tmp_path, "```python\nx = 40\n```\n\n```python\nassert x + 2 == 42\n```\n")
    with pytest.raises(PageFailure):
        _run(tmp_path, "```python\nassert 1 == 2\n```\n")


def test_python_blocks_count_as_blocks_that_ran(tmp_path: Path) -> None:
    report = _run(
        tmp_path,
        "<!-- invisible-code-block: python\ny = 2\n-->\n\n```python\nassert y == 2\n```\n",
    )
    assert report.ran == 2


def test_a_page_that_changes_directory_leaves_the_process_where_it_was(tmp_path: Path) -> None:
    before = os.getcwd()
    _run(tmp_path, "```python\nimport os\nos.chdir(workdir)\n```\n")
    assert os.getcwd() == before


def test_the_directory_is_put_back_when_the_page_fails(tmp_path: Path) -> None:
    before = os.getcwd()
    with pytest.raises(PageFailure):
        _run(tmp_path, "```python\nimport os\nos.chdir(workdir)\nassert False\n```\n")
    assert os.getcwd() == before


def test_a_skipped_block_is_left_out_and_reported_with_its_reason(tmp_path: Path) -> None:
    report = _run(
        tmp_path,
        '<!-- skip: next "needs the network" -->\n```console\n$ false\n```\n\n```console\n$ true\n```\n',
    )
    assert report.ran == 1
    assert report.skipped == [(2, "needs the network")]


def test_a_text_block_is_not_run(tmp_path: Path) -> None:
    report = _run(tmp_path, "```text\n$ false\n```\n")
    assert report.ran == 0


def test_a_page_runs_in_its_own_directory_with_fluxsim_on_the_path(tmp_path: Path) -> None:
    _run(
        tmp_path,
        "```console\n$ fluxsim --version\n0.20.0\n$ fluxsim init demo   # exit 0\n...\n$ ls demo | head -1\n"
        "detector.flux.yml\n```\n",
    )


def test_fluxsim_variables_of_the_developer_do_not_leak_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLUX_DEBUG", "1")
    _run(tmp_path, '```console\n$ echo "[${FLUX_DEBUG:-unset}]"\n[unset]\n```\n')


# --- which fences a page may use ---------------------------------------------------------


def test_fence_languages_lists_each_opening_fence() -> None:
    text = "# T\n\n```console\n$ x\n```\n\ntext\n\n````text\n```inner\n````\n\n```\nbare\n```\n"
    assert fence_languages(text) == ["console", "text", ""]


def test_fence_languages_sees_indented_quoted_and_tilde_fences() -> None:
    """Sybil runs a fenced block wherever it stands, so the language check must see it too."""
    text = "- step\n\n    ```sh\n    $ false\n    ```\n\n> ```shell\n> x\n> ```\n\n~~~zsh\nx\n~~~\n"
    assert fence_languages(text) == ["sh", "shell", "zsh"]


def test_a_fence_closes_on_its_own_character_and_a_longer_fence_holds_shorter_ones() -> None:
    text = "````md\n~~~\n```\n```python\n````\n\n```console\n```\n"
    assert fence_languages(text) == ["md", "console"]


# --- what the hunt for false passes found ------------------------------------------------


@pytest.mark.parametrize(
    "info",
    ['console title="x"', "console ", "bash {.x}", "sh", "Console", "shell", "py"],
)
def test_a_fence_that_sybil_would_not_run_comes_back_whole_so_it_is_flagged(info: str) -> None:
    assert fence_languages(f"```{info}\n$ false\n```\n") == [info]


def test_a_longer_closing_fence_closes_the_block() -> None:
    assert fence_languages("```text\nx\n````\n\n```sh\nfalse\n```\n") == ["text", "sh"]


def test_a_pipeline_fails_when_its_first_stage_does(tmp_path: Path) -> None:
    with pytest.raises(PageFailure, match="exited 1"):
        _run(tmp_path, "```console\n$ false | cat\n```\n")
    with pytest.raises(PageFailure, match="exited 1"):
        _run(tmp_path, "```bash\nfalse | cat\n```\n")


def test_a_here_string_is_not_a_here_document(tmp_path: Path) -> None:
    _run(tmp_path, "```console\n$ cat <<< hi\nhi\n```\n")


def test_a_line_with_many_wildcards_is_matched_in_linear_time() -> None:
    started = time.monotonic()
    assert not matches(["... a ... a ... a ... a ... b"], ["a " * 400 + "c"])
    assert matches(["... a ... a ... a ... a ... b"], ["a " * 400 + "b"])
    assert time.monotonic() - started < 1.0


def test_a_long_expected_block_does_not_hit_the_recursion_limit() -> None:
    lines = [f"line {number}" for number in range(3000)]
    assert matches(["..."] + lines[-5:], lines)
    assert matches(lines, lines)
    assert not matches(lines, lines[:-1])


def test_wildcards_cannot_share_the_same_text(tmp_path: Path) -> None:
    assert matches(["ab...ba"], ["aba"]) is False
    assert matches(["ab...ba"], ["abba"]) is True


def test_a_yaml_block_with_a_key_twice_fails_the_page(tmp_path: Path) -> None:
    with pytest.raises(PageFailure, match="twice"):
        _run(tmp_path, "```yaml\na: 1\na: 2\n```\n")


def test_a_json_block_with_nan_fails_the_page(tmp_path: Path) -> None:
    with pytest.raises(PageFailure, match="not JSON"):
        _run(tmp_path, '```json\n{"a": NaN}\n```\n')


def test_a_python_block_writes_relative_paths_into_the_scratch_directory(tmp_path: Path) -> None:
    before = set(os.listdir(os.getcwd()))
    _run(tmp_path, "```python\nopen('leak-probe.txt', 'w').write('x')\n```\n")
    (scratch,) = [p for p in tmp_path.iterdir() if p.name.startswith("scratch-")]
    assert (scratch / "leak-probe.txt").is_file()
    assert set(os.listdir(os.getcwd())) == before


def test_an_environment_variable_a_page_sets_does_not_reach_the_next_page(tmp_path: Path) -> None:
    _run(tmp_path, "```python\nimport os\nos.environ['DOCS_LEAK_PROBE'] = '1'\n```\n")
    assert "DOCS_LEAK_PROBE" not in os.environ


def test_markdown_in_any_case_or_extension_or_behind_a_link_is_found(tmp_path: Path) -> None:
    (tmp_path / "docs" / "how-to").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    for name in ("a.md", "B.MD", "c.markdown", "d.mdx", "notes.txt"):
        (tmp_path / "docs" / "how-to" / name).write_text("# x\n")
    (tmp_path / "elsewhere" / "e.md").write_text("# x\n")
    (tmp_path / "docs" / "linked").symlink_to(tmp_path / "elsewhere")
    found = sorted(p.relative_to(tmp_path).as_posix() for p in all_markdown(tmp_path))
    assert found == [
        "docs/how-to/B.MD",
        "docs/how-to/a.md",
        "docs/how-to/c.markdown",
        "docs/how-to/d.mdx",
        "docs/linked/e.md",
    ]


# --- skip directives, read the way Sybil reads them ----------------------------------------


def test_a_skip_directive_is_read_in_every_spelling_sybil_accepts() -> None:
    text = (
        '<!-- skip: next "needs the network here" -->\n```console\n$ x\n```\n\n'
        '<!-- skip next "no colon in this one" -->\n```console\n$ y\n```\n\n'
        '<!--- skip: next "a -> b needs net" --->\n```console\n$ z\n```\n'
    )
    found = skips(text)
    assert [(s.action, s.reason, s.before) for s in found] == [
        ("next", "needs the network here", "console"),
        ("next", "no colon in this one", "console"),
        ("next", "a -> b needs net", "console"),
    ]


def test_a_skip_that_is_not_one_next_block_with_a_reason_is_visible() -> None:
    text = (
        '<!-- skip: start "leaves out many blocks" -->\n```console\n$ x\n```\n'
        "<!-- skip: next if(True, reason='a condition') -->\n```console\n$ y\n```\n"
    )
    first, second = skips(text)
    assert (first.action, first.reason) == ("start", None)
    assert second.reason is None


def test_a_skip_before_a_text_block_or_prose_does_not_count_as_adjacent() -> None:
    text = (
        '<!-- skip: next "hops over the text" -->\n```text\n$ x\n```\n\n```console\n$ y\n```\n\n'
        '<!-- skip: next "prose in between" -->\n\nsome words\n\n```console\n$ z\n```\n'
    )
    first, second = skips(text)
    assert first.before == "text"
    assert second.before is None


# --- the shell a page runs -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            "intro\n\n```console\n$ fluxsim init demo\ncreated demo\n$ cd demo\n```\n",
            [(3, "fluxsim init demo\ncd demo")],
            id="a console block gives its commands and not what they print",
        ),
        pytest.param(
            "```bash\nset -x\nfluxsim run .\n```\n\n```text\n$ fluxsim not-run\n```\n\n"
            "```python\nprint(1)\n```\n\n```yaml\nkey: fluxsim\n```\n",
            [(1, "set -x\nfluxsim run .\n")],
            id="a bash block gives its whole text and no other language gives any",
        ),
        pytest.param(
            "```bash\nfluxsim b\n```\n\n```console\n$ fluxsim c\n```\n\n```bash\nfluxsim d\n```\n",
            [(1, "fluxsim b\n"), (5, "fluxsim c"), (9, "fluxsim d\n")],
            id="the blocks come in page order whatever the language",
        ),
        pytest.param(
            '<!-- skip: next "installs the package" -->\n```bash\nuvx fluxsim init\n```\n\n'
            "```console\n$ fluxsim init\n```\n",
            [(6, "fluxsim init")],
            id="a block a skip directive leaves out is not run",
        ),
        pytest.param(
            '<!-- skip: next "hops the text block" -->\n```text\n$ x\n```\n\n'
            "```console\n$ fluxsim a\n```\n\n```console\n$ fluxsim b\n```\n",
            [(10, "fluxsim b")],
            id="a skip leaves out the next block that runs and hops a text block",
        ),
        pytest.param(
            '<!-- skip: start "a stretch" -->\n```console\n$ fluxsim a\n```\n'
            "```bash\nfluxsim b\n```\n<!-- skip: end -->\n```console\n$ fluxsim c\n```\n"
            '<!-- skip: start "to the end" -->\n```console\n$ fluxsim d\n```\n',
            [(9, "fluxsim c")],
            id="a skip start leaves out every block up to its end or the end of the page",
        ),
    ],
)
def test_the_shell_of_a_page_is_the_blocks_that_run(
    text: str, expected: List[Tuple[int, str]]
) -> None:
    assert shell_scripts(text) == expected


def test_the_shell_found_is_the_shell_a_page_runs(tmp_path: Path) -> None:
    text = (
        '<!-- skip: next "left out on purpose" -->\n```bash\ntouch skipped\n```\n\n'
        "```bash\ntouch ran\n```\n"
    )
    run_page(_page(tmp_path, text), tmp_path)
    assert (tmp_path / "ran").exists()
    assert not (tmp_path / "skipped").exists()
    assert [script.strip() for _line, script in shell_scripts(text)] == ["touch ran"]


def test_a_dollar_prompt_with_nothing_after_it_is_a_command_with_no_words() -> None:
    steps = split_console("$ \n$ fluxsim init x\ncreated\n")
    assert [step.command for step in steps] == ["", "fluxsim init x"]


# --- diagrams ------------------------------------------------------------------------------

_A_FLOWCHART_IN_THE_SUBSET = """\
flowchart LR
  %% a comment
  subgraph side ["One side"]
    direction TB
    records[("Records")]
    profiler["fluid profile"]
  end
  rounded("Rounded")
  stadium(["Stadium"])
  routine[["Subroutine"]]
  choice{"Choice"}
  circle(("Circle"))
  records --> profiler -- "a label, with: punctuation" --> rounded
  rounded -.-> stadium
  stadium ==> routine
  routine <--> choice
  choice -. "dotted" .-> circle
  circle == "thick" ==> side
  profiler -->|"piped"| records
  rounded --- choice
"""


def test_a_flowchart_in_the_subset_passes() -> None:
    assert flowchart_problems(_A_FLOWCHART_IN_THE_SUBSET) == []


@pytest.mark.parametrize(
    "source,expected",
    [
        ('graph LR\n  a["A"]\n', "it must open with `flowchart`"),
        ("sequenceDiagram\n  A->>B: hi\n", "it must open with `flowchart`"),
        ('flowchart\n  a["A"]\n', "it must open with `flowchart`"),
        ("flowchart LR\n  a[A]\n", "line 2: not a node"),
        ('flowchart LR\n  a@{ shape: rect, label: "A" }\n', "line 2: not a node"),
        ('flowchart LR\n  a["A"] --x b["B"]\n', "line 2: not a node"),
        ('flowchart LR\n  a["A"]-->b["B"]\n', "line 2: not a node"),
        ("flowchart LR\n  classDef hot fill:#f00\n", "line 2: not a node"),
        ('flowchart LR\n  a["A"]\n  style a fill:#f00\n', "line 3: not a node"),
        ('flowchart LR\n  a["A"] --> recrods\n  records["R"]\n', "`recrods` never gets a label"),
        ('flowchart LR\n  subgraph s ["S"]\n    a["A"]\n', "never closed with `end`"),
        ('flowchart LR\n  a["A"]\n  end\n', "line 3: `end` closes no subgraph"),
        ('flowchart LR\n  end["Stop"]\n', "line 2: `end` cannot be a name"),
        ('flowchart LR\n  subgraph end\n    a["A"]\n  end\n', "line 2: `end` cannot be a name"),
        (
            '%%{init: {"theme": "dark"}}%%\nflowchart LR\n  a["A"]\n',
            "it must open with `flowchart`",
        ),
        ('flowchart LR\n  %%{init: {"theme": "dark"}}%%\n  a["A"]\n', "line 2: not a node"),
        ('flowchart LR\n  a["`fluxsim` run"]\n', "line 2: not a node"),
        ('flowchart LR\n  a["A"] --> default["D"]\n', "line 2: `default` cannot be a name"),
        ('flowchart LR\n  class["C"]\n', "line 2: `class` cannot be a name"),
        ('flowchart LR\n  subgraph style ["S"]\n    a["A"]\n  end\n', "`style` cannot be a name"),
    ],
)
def test_a_flowchart_outside_the_subset_is_refused(source: str, expected: str) -> None:
    problems = flowchart_problems(source)
    assert any(expected in problem for problem in problems), problems


def test_the_diagrams_of_a_page_are_found_with_the_line_their_fence_opens_on() -> None:
    text = '# T\n\n```mermaid\nflowchart LR\n  a["A"]\n```\n\n```text\nx\n```\n\n```mermaid\nflowchart TB\n```\n'
    assert diagrams(text) == [(3, 'flowchart LR\n  a["A"]\n'), (12, "flowchart TB\n")]


def test_a_diagram_is_accounted_for_and_never_run(tmp_path: Path) -> None:
    assert "mermaid" in ACCOUNTED_LANGUAGES - RUN_LANGUAGES
    report = _run(tmp_path, '# T\n\n```mermaid\nflowchart LR\n  a["A"] --> b["B"]\n```\n')
    assert report.ran == 0
