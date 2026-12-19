# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Which ``fluxsim`` commands a documentation page runs, and which none does.

The documentation is held to one promise: what a page shows is what the engine does
(``harness.py`` runs the ``console`` and ``bash`` blocks of the tested pages). That promise
covers a command only when a page shows it, and a command that no page runs is one that
nothing in the documentation has checked. This module walks the argparse tree, finds the
commands the tested pages run, and holds the two to each other:

* a command that no tested page runs must be in :data:`NO_EXAMPLE_YET`, with its reason;
* a command that is in :data:`NO_EXAMPLE_YET` and that a page now runs must come out of
  it, so the list only gets shorter (the rule of ``pytest.mark.xfail(strict=True)``: what
  is expected to fail and passes is a failure too);
* an entry that names no command, because it was renamed, removed or misspelt, is refused.

``tests/docs/test_cli_coverage.py`` holds this on every pull request and pins the length
of the list, so that adding to it is a choice the diff shows. ``make docs-check`` runs the
same check, and ``python -m tests.docs.cli_coverage --list`` prints each command with the
place that runs it, for someone writing a page.

A command counts as run when a ``console`` or ``bash`` block that no skip directive leaves
out has ``fluxsim`` where a shell starts a command: first in a line, after ``VAR=value`` words,
after ``&&``, ``;``, a pipe or a newline, or inside ``$( ... )``. :func:`_read` reads the text
that far like a shell (quotes, comments, redirections such as ``2>&1``, continuations,
here-documents and substitutions) and no further: a command written any other way, in
``bash -c "..."`` or ``xargs``, is not counted, and the fix is to write it plainly. (The body of a
function counts where it is defined, which no page does.) The
words count as the command ``argparse`` resolves them to, so ``fluxsim clone start ...`` runs
``clone start``. ``--help``, a group named on its own and a usage error run no command, and
a ``text`` block is never run. The words are read with the argument types taken out, so that
no file a page names is read (see :func:`_shape_only`); the price is that a value a type would
have refused (``--scale bad``) still counts the command as run.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import io
import re
import sys
from pathlib import Path
from typing import Dict, Iterator, List, Mapping, Optional, Sequence, Set, Tuple

from flux_engine.cli import build_parser
from flux_engine.cli._parser import _children

from .harness import shell_scripts, tested_pages

__all__ = [
    "NO_EXAMPLE_YET",
    "commands",
    "examples",
    "invocations",
    "listing",
    "main",
    "problems",
    "resolve",
]

REPO_ROOT = Path(__file__).resolve().parents[2]

_NO_PAGE = "no page runs it yet"

#: The commands that no tested page runs, each with why. It may only get shorter: a command
#: that gets a run example comes out of it, and ``test_cli_coverage.py`` pins its length, so
#: that a new entry has to be argued for in the pull request that adds it.
NO_EXAMPLE_YET: Dict[str, str] = {
    "clone entry add": _NO_PAGE,
    "clone export": _NO_PAGE,
    "clone fork": _NO_PAGE,
    "clone gc": _NO_PAGE,
    "clone head": _NO_PAGE,
    "clone pause": _NO_PAGE,
    "clone prove": _NO_PAGE,
    "clone replay": _NO_PAGE,
    "clone resume": _NO_PAGE,
    "clone speed": _NO_PAGE,
    "clone start": _NO_PAGE,
    "clone status": _NO_PAGE,
    "clone step": _NO_PAGE,
    "clone stop": _NO_PAGE,
    "clone try": _NO_PAGE,
    "clone tui": "a terminal view for a person to watch; the harness runs commands without a terminal",
    "clone up": _NO_PAGE,
    "clone verify": _NO_PAGE,
    "describe": _NO_PAGE,
    "explain": _NO_PAGE,
    "expr model": _NO_PAGE,
    "gate conform": _NO_PAGE,
    "gate decide": _NO_PAGE,
    "mcp": "it serves tools on standard input and output for a client to call, which a console block does not show",
    "models bom": _NO_PAGE,
    "models check": _NO_PAGE,
    "models claim": _NO_PAGE,
    "models lock": _NO_PAGE,
    "offline-kit build": _NO_PAGE,
    "offline-kit verify": _NO_PAGE,
    "story": _NO_PAGE,
}

_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_DIGITS = re.compile(r"[0-9]+")
#: Words that may stand before a command without changing which program runs.
_PREFIXES = frozenset(
    {"!", "{", "do", "elif", "else", "exec", "if", "then", "time", "until", "while"}
)
#: Stands in a word for a command substitution, which is read as commands of its own.
_SUBSTITUTION = "\ue000"
#: What ends a simple command, and what redirects one; the longest of each first.
_BOUNDARIES = ("&&", "||", "|&", ";;", ";", "|", "&", "(", ")")
_REDIRECTIONS = ("<<<", "<<-", "<<", "&>>", "&>", ">>", ">&", "<&", ">|", ">", "<")


def commands(parser: Optional[argparse.ArgumentParser] = None) -> List[str]:
    """Every command that does something, as ``clone start``: each parser with nothing below it."""
    parser = build_parser() if parser is None else parser
    found: List[str] = []

    def walk(node: argparse.ArgumentParser, path: Tuple[str, ...]) -> None:
        below = _children(node)
        if path and not below:
            found.append(" ".join(path))
        for name, child in below.items():
            walk(child, path + (name,))

    walk(parser, ())
    return found


def _past_single_quote(text: str, index: int) -> int:
    """The index after the single-quoted string that starts at *index*, or ``-1`` when it never closes."""
    closing = text.find("'", index + 1)
    return -1 if closing == -1 else closing + 1


def _past_double_quote(text: str, index: int) -> int:
    """The index after the double-quoted string that starts at *index* (the end if it never closes)."""
    index += 1
    while index < len(text) and text[index] != '"':
        index += 2 if text[index] == "\\" else 1
    return index + 1


def _matching(text: str, opened: int) -> int:
    """The index of the ``)`` that closes the ``(`` at *opened* in *text*, or ``-1``."""
    depth = 0
    index = opened
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
        elif char == "'":
            index = _past_single_quote(text, index)
            if index == -1:
                return -1
        elif char == '"':
            index = _past_double_quote(text, index)
        elif char == ")" and depth == 1:
            return index
        else:
            depth += {"(": 1, ")": -1}.get(char, 0)
            index += 1
    return -1


def _after_here_document(text: str, index: int, terminator: str, strip_tabs: bool) -> int:
    """Where the here-document ends: its body is not commands.

    It ends at a line that is the *terminator* and nothing else; with ``<<-`` the line may
    start with tabs. A here-document that is never closed takes the rest of the text.
    """
    while index < len(text):
        newline = text.find("\n", index)
        line, index = (
            (text[index:], len(text)) if newline == -1 else (text[index:newline], newline + 1)
        )
        line = line.rstrip("\r")
        if (line.lstrip("\t") if strip_tabs else line) == terminator:
            break
    return index


def _longest(operators: Sequence[str], text: str, index: int) -> Optional[str]:
    """The first of *operators* that *text* has at *index*; they are listed longest first."""
    return next((operator for operator in operators if text.startswith(operator, index)), None)


class _Reader:
    """Reads shell text a character at a time into simple commands; see :func:`_read`."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.index = 0
        self.commands: List[List[str]] = []
        self.words: List[str] = []  # the command being read
        self.word: List[str] = []  # the word being read
        self.in_word = False
        self.skip_next = False  # the next word is the target of a redirection
        self.names_terminator = False  # ... and it names the end of a here-document
        self.strips_tabs = False  # ... which is a `<<-`
        self.terminators: List[Tuple[str, bool]] = []  # here-documents opened on this line

    def read(self) -> List[List[str]]:
        while self.index < len(self.text):
            if not self._step():
                return self.commands
        self._finish_command()
        return self.commands

    def _step(self) -> bool:
        """Read one thing; ``False`` when a quote or substitution is never closed."""
        char = self.text[self.index]
        if char == "\\":
            self._backslash()
        elif char == "'":
            return self._single_quote()
        elif char == '"':
            return self._double_quote()
        elif self._starts_substitution():
            return self._substitution()
        elif char == "#" and not self.in_word:
            self._comment()
        elif char in " \t\r":
            self._finish_word()
            self.index += 1
        elif char == "\n":
            self._newline()
        else:
            self._operator_or_character()
        return True

    def _backslash(self) -> None:
        following = self.text[self.index + 1 : self.index + 2]
        if following == "\n" or self.text.startswith("\r\n", self.index + 1):
            self.index += 2 if following == "\n" else 3
            return
        if following:
            self.word.append(following)
            self.in_word = True
        self.index += 2

    def _single_quote(self) -> bool:
        closing = self.text.find("'", self.index + 1)
        if closing == -1:
            return False
        self.word.append(self.text[self.index + 1 : closing])
        self.in_word = True
        self.index = closing + 1
        return True

    def _double_quote(self) -> bool:
        self.in_word = True
        self.index += 1
        while self.text[self.index : self.index + 1] != '"':
            if self.index >= len(self.text) or not self._inside_double_quotes():
                return False
        self.index += 1
        return True

    def _inside_double_quotes(self) -> bool:
        """Read one thing inside double quotes; ``False`` when a substitution is never closed."""
        char = self.text[self.index]
        if char == "\\" and self.text[self.index + 1 : self.index + 2] in ('"', "\\", "$", "`"):
            self.word.append(self.text[self.index + 1])
            self.index += 2
            return True
        if self._starts_substitution():
            return self._substitution()
        self.word.append(char)
        self.index += 1
        return True

    def _starts_substitution(self) -> bool:
        return self.text.startswith("$(", self.index) or self.text[self.index] == "`"

    def _substitution(self) -> bool:
        """Read ``$( ... )`` or backticks as commands of their own, leaving a placeholder."""
        backtick = self.text[self.index] == "`"
        opened = self.index if backtick else self.index + 1
        if backtick:
            closing = self.text.find("`", self.index + 1)
        else:
            closing = _matching(self.text, opened)
        if closing == -1:
            return False
        self.commands.extend(_read(self.text[opened + 1 : closing]))
        self.word.append(_SUBSTITUTION)
        self.in_word = True
        self.index = closing + 1
        return True

    def _comment(self) -> None:
        newline = self.text.find("\n", self.index)
        self.index = len(self.text) if newline == -1 else newline

    def _newline(self) -> None:
        self._finish_command()
        self.index += 1
        for terminator, strip_tabs in self.terminators:
            self.index = _after_here_document(self.text, self.index, terminator, strip_tabs)
        self.terminators.clear()

    def _operator_or_character(self) -> None:
        redirection = _longest(_REDIRECTIONS, self.text, self.index)
        boundary = _longest(_BOUNDARIES, self.text, self.index)
        if redirection is not None:
            self._redirect(redirection)
        elif boundary is not None:
            self._finish_command()
            self.index += len(boundary)
        else:
            self.word.append(self.text[self.index])
            self.in_word = True
            self.index += 1

    def _redirect(self, redirection: str) -> None:
        if self.in_word and _DIGITS.fullmatch("".join(self.word)):
            self.word.clear()  # a number before a redirection names a file descriptor
            self.in_word = False
        else:
            self._finish_word()
        self.skip_next = True
        self.names_terminator = redirection in ("<<", "<<-")
        self.strips_tabs = redirection == "<<-"
        self.index += len(redirection)

    def _finish_word(self) -> None:
        if not self.in_word:
            return
        value = "".join(self.word)
        self.word.clear()
        self.in_word = False
        if self.names_terminator:
            self.terminators.append((value, self.strips_tabs))
            self.names_terminator = False
        if self.skip_next:
            self.skip_next = False
        else:
            self.words.append(value)

    def _finish_command(self) -> None:
        self._finish_word()
        self.skip_next = self.names_terminator = False
        if self.words:
            self.commands.append(list(self.words))
            self.words.clear()


def _read(text: str) -> List[List[str]]:
    """The simple commands in the shell *text*, each as its words with the quotes taken off.

    This reads what a page shows the way a shell does where it matters here: a backslash
    joins two lines; a quote may run over several lines and hides what is inside it; a ``#``
    that starts a word begins a comment; ``;``, ``&&``, ``||``, a pipe, a newline and a
    parenthesis end a command; a redirection (``> file``, ``2>&1``, ``< in``, ``<<EOF``) is
    not an argument and neither is the word it names; the body of a here-document is not
    commands; and a ``$( ... )`` or backtick substitution is read as commands of its own and
    leaves a placeholder in its word. A quote that is never closed, and a substitution whose
    closing parenthesis cannot be found (a quote or a comment inside a here-document inside
    ``$( ... )`` hides it), end the reading: what follows is not taken for commands.
    """
    return _Reader(text).read()


def _past_env(words: Sequence[str], position: int) -> int:
    """The position after the options and assignments of an ``env`` that starts at *position*."""
    while position < len(words) and (
        words[position].startswith("-") or _ASSIGNMENT.match(words[position])
    ):
        position += 1
    return position


def _past_prefixes(words: Sequence[str]) -> int:
    """How many leading words only set up the program: assignments, ``if``, ``env -i`` and so on."""
    position = 0
    while position < len(words):
        if _ASSIGNMENT.match(words[position]) or words[position] in _PREFIXES:
            position += 1
        elif words[position] == "env":
            position = _past_env(words, position + 1)
        else:
            break
    return position


def invocations(script: str) -> List[List[str]]:
    """The words after ``fluxsim``, for each command in *script* that runs it."""
    found: List[List[str]] = []
    for words in _read(script):
        position = _past_prefixes(words)
        if position < len(words) and words[position] == "fluxsim":
            found.append(words[position + 1 :])
    return found


def resolve(parser: argparse.ArgumentParser, words: Sequence[str]) -> Optional[Tuple[str, ...]]:
    """The command that ``fluxsim`` *words* run, or ``None`` when they run none.

    ``argparse`` does the reading, as ``fluxsim`` itself does, so a global option before
    the command, ``--opt=value`` and an abbreviated option are understood as they are when
    the command runs. Help, a usage error (an option the command does not have, a missing
    argument) and a group with no command under it stop before any command runs.
    """
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            namespace = parser.parse_args(list(words))
    except SystemExit:
        return None
    path: List[str] = []
    node = parser
    while True:
        action = next(
            (a for a in node._actions if isinstance(a, argparse._SubParsersAction)),  # noqa: SLF001
            None,
        )
        if action is None:
            return tuple(path)
        name = getattr(namespace, action.dest, None)
        if name is None:
            return None
        path.append(name)
        node = action.choices[name]


def _shape_only(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """A copy of *parser* that reads the shape of a command line and nothing else.

    An argument's ``type`` converts the text it is given, and some convert by reading the
    file it names (``--signing-key`` and ``--trust-key`` do). Parsing a page's example with
    them would depend on the files of the checkout the test runs in, and would read whatever
    path the page shows. The copy has no converters, so the words of an example resolve
    to a command whatever files exist. The page's own run says whether the command works.
    """
    shape = copy.deepcopy(parser)
    seen: Set[int] = set()

    def strip(node: argparse.ArgumentParser) -> None:
        if id(node) in seen:
            return
        seen.add(id(node))
        for action in node._actions:  # noqa: SLF001 - argparse introspection idiom
            action.type = None
            if isinstance(action, argparse._SubParsersAction):  # noqa: SLF001
                for child in action.choices.values():
                    strip(child)

    strip(shape)
    return shape


def _scripts(page: Path, name: str) -> List[Tuple[int, str]]:
    """The shell of one tested page; an error of the harness names the page."""
    try:
        return shell_scripts(page.read_text(encoding="utf-8"))
    except ValueError as error:
        raise ValueError(f"{name}: {error}") from None


def _runs_on(
    name: str, scripts: Sequence[Tuple[int, str]], parser: argparse.ArgumentParser
) -> Iterator[Tuple[str, str]]:
    """Each ``(command, "page:line")`` that the *scripts* of the page *name* run."""
    for line, script in scripts:
        for words in invocations(script):
            path = resolve(parser, words)
            if path is not None:
                yield " ".join(path), f"{name}:{line}"


def examples(root: Path, parser: Optional[argparse.ArgumentParser] = None) -> Dict[str, List[str]]:
    """Each command a tested page runs, with the ``page:line`` of every block that runs it."""
    parser = _shape_only(build_parser() if parser is None else parser)
    found: Dict[str, List[str]] = {}
    for page in tested_pages(root):
        name = page.relative_to(root).as_posix()
        for command, place in _runs_on(name, _scripts(page, name), parser):
            places = found.setdefault(command, [])
            if place not in places:
                places.append(place)
    return found


def problems(
    root: Path,
    listed: Optional[Mapping[str, str]] = None,
    parser: Optional[argparse.ArgumentParser] = None,
) -> List[str]:
    """What is wrong between the commands, the pages that run them and the list; empty when all is well."""
    listed = NO_EXAMPLE_YET if listed is None else listed
    parser = build_parser() if parser is None else parser
    every = commands(parser)
    run = examples(root, parser)
    found: List[str] = []
    for command in every:
        if command not in run and command not in listed:
            found.append(
                f"`fluxsim {command}` has no run example. Show it in a console block of a tested "
                "page. If no page can run it, add it to NO_EXAMPLE_YET in "
                "tests/docs/cli_coverage.py with the reason, raise COMMANDS_WITHOUT_AN_EXAMPLE in "
                "tests/docs/test_cli_coverage.py to match, and say in the pull request why"
            )
    for command, reason in listed.items():
        if command not in every:
            found.append(
                f"`{command}` is in NO_EXAMPLE_YET and is not a command (renamed, removed or "
                "misspelt): delete the entry"
            )
        elif command in run:
            found.append(
                f"`fluxsim {command}` is run at {run[command][0]}: delete it from NO_EXAMPLE_YET "
                "and lower COMMANDS_WITHOUT_AN_EXAMPLE in tests/docs/test_cli_coverage.py to match"
            )
        if len(reason.split()) < 3:
            found.append(f"`{command}` is in NO_EXAMPLE_YET without a reason: say why in words")
    return found


def listing(
    root: Path,
    listed: Optional[Mapping[str, str]] = None,
    parser: Optional[argparse.ArgumentParser] = None,
) -> str:
    """Each command with where a page runs it, or why none does, one per line."""
    listed = NO_EXAMPLE_YET if listed is None else listed
    parser = build_parser() if parser is None else parser
    run = examples(root, parser)
    every = commands(parser)
    width = max((len(command) for command in every), default=0)
    lines = []
    for command in every:
        if command in run:
            places = run[command]
            more = f" and {len(places) - 3} more" if len(places) > 3 else ""
            lines.append(f"{command.ljust(width)}  run     {', '.join(places[:3])}{more}")
        else:
            lines.append(f"{command.ljust(width)}  none    {listed.get(command, 'not listed')}")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    reader = argparse.ArgumentParser(
        prog="python -m tests.docs.cli_coverage",
        description="Check that every fluxsim command is run by a tested page or listed as not yet.",
    )
    reader.add_argument(
        "--list", action="store_true", help="print each command and where it is run"
    )
    reader.add_argument("--root", type=Path, default=REPO_ROOT, help="the repository root")
    arguments = reader.parse_args(argv)
    try:
        if arguments.list:
            print(listing(arguments.root))
        found = problems(arguments.root)
    except ValueError as error:
        print(f"a tested page cannot be read: {error}", file=sys.stderr)
        return 1
    for line in found:
        print(line, file=sys.stderr)
    if found:
        return 1
    every = commands()
    without = [command for command in every if command in NO_EXAMPLE_YET]
    print(
        f"{len(every)} commands: {len(every) - len(without)} run by a tested page, "
        f"{len(without)} listed as having no example yet."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
