# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``--sink-opt`` and ``--to-opt`` take each key once: a second value is a usage error, not a quiet replace.

The message names the option and the key. It never prints a value, which may be a secret a person
pasted where the name of an environment variable belongs.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import List

import pytest

from flux_engine.cli import main
from flux_engine.cli._args import _add_sink, _kv_pairs

from .conftest import FIXTURE_BUNDLE

COMMANDS = {
    "run": ["run", str(FIXTURE_BUNDLE), "--sink", "parquet:out"],
    "apply": ["apply", str(FIXTURE_BUNDLE), "--sink", "parquet:out"],
    "clone up": ["clone", "up", str(FIXTURE_BUNDLE), "--ticks", "1"],
    "clone resume": ["clone", "resume", "clone"],
}


@pytest.mark.parametrize("command", sorted(COMMANDS))
@pytest.mark.parametrize("second", ["value-two", "value-one"])
def test_a_key_given_twice_is_a_usage_error_that_prints_no_value(
    command: str,
    second: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    option = "--to-opt" if command.startswith("clone") else "--sink-opt"
    given = [option, "topic-prefix=value-one", option, "audience=internal"]
    with pytest.raises(SystemExit) as caught:
        main([*COMMANDS[command], *given, option, f"topic-prefix={second}"])
    assert caught.value.code == 2
    printed = capsys.readouterr()
    assert (
        f"{option} takes each key once" in printed.err
        and "topic-prefix is given again (number 3 repeats number 1)" in printed.err
    )
    assert "value-one" not in printed.err + printed.out
    assert "value-two" not in printed.err + printed.out
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("option", ["--sink-opt", "--to-opt"])
def test_what_is_no_key_is_not_printed(option: str, capsys: pytest.CaptureFixture[str]) -> None:
    """A value pasted without its key, up to its first ``=``, stands where the key goes."""
    pasted = "Shelf-Secret-0123456789="
    command = COMMANDS["clone resume" if option == "--to-opt" else "run"]
    with pytest.raises(SystemExit) as caught:
        main([*command, option, pasted, option, pasted])
    assert caught.value.code == 2
    printed = capsys.readouterr()
    assert f"{option} takes each key once" in printed.err
    assert "number 2 repeats number 1" in printed.err
    assert "Shelf-Secret" not in printed.err + printed.out


@pytest.mark.parametrize(
    "given",
    [
        [],
        ["a=1"],
        ["a=1", "b=1", "A=1"],
        ["key.loans=member", "key.returns=member"],
        ["uri=x?mode=ro&a=1", "a=1"],
    ],
)
def test_different_keys_are_kept_in_the_order_given(given: List[str]) -> None:
    parser = argparse.ArgumentParser()
    _add_sink(parser, when="")
    args = parser.parse_args([word for item in given for word in ("--sink-opt", item)])
    assert (args.sink_opt or []) == given
    assert list(_kv_pairs(args.sink_opt)) == [item.partition("=")[0] for item in given]


def test_a_parser_keeps_nothing_of_an_earlier_command_line() -> None:
    parser = argparse.ArgumentParser()
    _add_sink(parser, when="")
    for _ in range(2):
        assert parser.parse_args(["--sink-opt", "a=1"]).sink_opt == ["a=1"]
