# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The open of a committed slice, the one every command reads a slice with.

The name must be a regular file that is not a link, no more than ``max_bytes`` is read (the
default bound when the caller names none), a line may not name a key twice, and the URL may hold no
character that parsing would drop. ``boundary commit``, ``verify`` and ``ship`` all read this way. A
refusal names the place and never a value of the file.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import pytest

from flux_engine.concordance.boundary.slice import read_slice
from flux_engine.core.errors import FluxError

pytestmark = pytest.mark.unit

SECRET = "zz-secret-value-91"
GOOD = '{"a": "1"}\n{"a": "2"}\n'
BOUND = 1024


def _slice(tmp_path: Path, text: str = GOOD, name: str = "slice.ndjson") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _refused(uri: str, **kwargs: Any) -> FluxError:
    with pytest.raises(FluxError) as caught:
        read_slice(uri, max_bytes=BOUND, **kwargs)
    assert caught.value.code.code == "FLX-5035", str(caught.value)
    return caught.value


def test_a_regular_file_is_read_the_same_with_a_bound_named_or_the_default(tmp_path: Path) -> None:
    path = _slice(tmp_path)
    bounded = read_slice(f"file://{path}", max_bytes=BOUND)
    default = read_slice(f"file://{path}")
    assert bounded == default
    assert [row["a"] for row in bounded[0]] == ["1", "2"]


def test_with_no_bound_named_a_link_is_refused_too(tmp_path: Path) -> None:
    """No caller reads a slice the old way: a link is refused whether or not a bound is named."""
    path = _slice(tmp_path)
    link = tmp_path / "link.ndjson"
    link.symlink_to(path)
    with pytest.raises(FluxError) as caught:
        read_slice(f"file://{link}")
    assert caught.value.code.code == "FLX-5035"
    assert "link.ndjson" in str(caught.value)


def test_with_no_bound_named_a_pipe_is_refused_and_does_not_hang(tmp_path: Path) -> None:
    pipe = tmp_path / "pipe.ndjson"
    os.mkfifo(pipe)
    with pytest.raises(FluxError) as caught:
        read_slice(f"file://{pipe}")
    assert "not a regular file" in str(caught.value)


def test_with_no_bound_named_the_default_bound_is_applied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import flux_engine.concordance.boundary.slice as module

    assert module.DEFAULT_MAX_SLICE_BYTES == 64 * 1024 * 1024
    path = _slice(tmp_path)
    monkeypatch.setattr(module, "DEFAULT_MAX_SLICE_BYTES", path.stat().st_size - 1)
    with pytest.raises(FluxError) as caught:
        read_slice(f"file://{path}")
    assert f"larger than {path.stat().st_size - 1} bytes" in str(caught.value)


def test_with_the_bound_a_link_is_refused(tmp_path: Path) -> None:
    path = _slice(tmp_path)
    link = tmp_path / "link.ndjson"
    link.symlink_to(path)
    error = _refused(f"file://{link}")
    assert "link.ndjson" in str(error)
    assert "link" in str(error)


def test_a_dangling_link_is_refused(tmp_path: Path) -> None:
    link = tmp_path / "dangling.ndjson"
    link.symlink_to(tmp_path / "nowhere")
    _refused(f"file://{link}")


def test_a_pipe_is_refused_and_does_not_hang(tmp_path: Path) -> None:
    pipe = tmp_path / "pipe.ndjson"
    os.mkfifo(pipe)
    assert stat.S_ISFIFO(pipe.lstat().st_mode)
    error = _refused(f"file://{pipe}")
    assert "not a regular file" in str(error)


@pytest.mark.parametrize("device", ["/dev/zero", "/dev/null"])
def test_a_device_is_refused_and_is_not_streamed(device: str) -> None:
    if not os.path.exists(device):
        pytest.skip("no such device here")
    error = _refused(f"file://{device}")
    assert "not a regular file" in str(error)


def test_a_directory_is_refused(tmp_path: Path) -> None:
    _refused(f"file://{tmp_path}")


def test_a_missing_file_is_refused_naming_it(tmp_path: Path) -> None:
    error = _refused(f"file://{tmp_path}/absent.ndjson")
    assert "absent.ndjson" in str(error)


def test_a_file_at_the_bound_is_read_and_one_byte_over_is_refused(tmp_path: Path) -> None:
    text = '{"a": "' + "x" * 20 + '"}\n'
    path = _slice(tmp_path, text)
    size = path.stat().st_size
    assert read_slice(f"file://{path}", max_bytes=size)[0][0]["a"] == "x" * 20
    with pytest.raises(FluxError) as caught:
        read_slice(f"file://{path}", max_bytes=size - 1)
    assert "larger than" in str(caught.value)


def test_a_file_that_grows_past_the_bound_is_not_read_whole(tmp_path: Path) -> None:
    path = _slice(tmp_path, '{"a": "' + "x" * 5000 + '"}\n')
    error = _refused(f"file://{path}")
    assert "larger than 1024 bytes" in str(error)


@pytest.mark.parametrize("bound", [0, -1, True, 1.5, "10"])
def test_a_bound_that_is_not_a_whole_number_of_at_least_one_is_refused(
    tmp_path: Path, bound: Any
) -> None:
    path = _slice(tmp_path)
    with pytest.raises(FluxError) as caught:
        read_slice(f"file://{path}", max_bytes=bound)
    assert caught.value.code.code == "FLX-5035"


@pytest.mark.parametrize("bound", [2**63 - 1, 2**63, 10**30])
def test_a_bound_past_any_file_reads_a_small_file(tmp_path: Path, bound: int) -> None:
    """The file is read in pieces, so a large bound reserves nothing and overflows nothing."""
    path = _slice(tmp_path)
    rows, _ = read_slice(f"file://{path}", max_bytes=bound)
    assert [row["a"] for row in rows] == ["1", "2"]


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_a_number_that_is_not_finite_is_refused(tmp_path: Path, constant: str) -> None:
    path = _slice(tmp_path, '{"a": "1"}\n{"a": ' + constant + "}\n")
    error = _refused(f"file://{path}")
    assert "not finite" in str(error)


@pytest.mark.parametrize(
    "suffix",
    ["?x=1", "#frag", "%20", ";p=1", "\n", "\t", "\r", " ", "\x00", "\x7f"],
)
def test_a_url_that_parsing_would_change_is_refused(tmp_path: Path, suffix: str) -> None:
    path = _slice(tmp_path, name="s.ndjson")
    uri = f"file://{path}{suffix}"
    if suffix == "%20":
        with pytest.raises(FluxError) as caught:
            read_slice(uri, max_bytes=BOUND)
        assert "FLX-5035" in str(caught.value) or caught.value.code.code == "FLX-5035"
        return
    error = _refused(uri)
    assert "\n" not in str(error) and "\x00" not in str(error)


def test_a_name_with_a_space_is_read_when_it_is_percent_encoded(tmp_path: Path) -> None:
    path = _slice(tmp_path, name="a b.ndjson")
    rows, _ = read_slice(f"file://{tmp_path}/a%20b.ndjson", max_bytes=BOUND)
    assert len(rows) == 2
    assert path.exists()


def test_an_escaped_control_character_in_the_path_is_written_out(tmp_path: Path) -> None:
    error = _refused(f"file://{tmp_path}/bad%0aname%e2%80%aeend.ndjson")
    message = str(error)
    assert "\n" not in message
    assert "‮" not in message
    assert "\\u000a" in message and "\\u202e" in message


def test_a_nul_in_a_percent_encoded_path_is_a_refusal_not_a_crash(tmp_path: Path) -> None:
    error = _refused(f"file://{tmp_path}/a%00b.ndjson")
    assert "\x00" not in str(error)


def test_a_path_that_is_not_absolute_is_refused() -> None:
    _refused("file:relative.ndjson")


def test_a_host_that_is_not_this_one_is_refused_before_anything_is_opened(tmp_path: Path) -> None:
    _refused(f"file://example.org{tmp_path}/s.ndjson")


def test_a_scheme_that_is_not_file_names_itself_escaped() -> None:
    error = _refused("kafka://broker/topic\n")
    assert "\n" not in str(error)


def test_a_refusal_about_a_line_names_the_line_and_never_the_value(tmp_path: Path) -> None:
    path = _slice(tmp_path, '{"a": "1"}\n{"a": "' + SECRET + '"\n')
    error = _refused(f"file://{path}")
    assert "line 2" in str(error)
    assert SECRET not in str(error)
    path = _slice(tmp_path, '["' + SECRET + '"]\n', "list.ndjson")
    assert SECRET not in str(_refused(f"file://{path}"))
    path = _slice(tmp_path, '{"a": 1.5, "b": "' + SECRET + '"}\n', "float.ndjson")
    assert SECRET not in str(_refused(f"file://{path}"))


def test_a_file_that_is_not_utf8_is_refused_naming_the_place(tmp_path: Path) -> None:
    path = tmp_path / "bin.ndjson"
    path.write_bytes(b'{"a": "\xff"}\n')
    error = _refused(f"file://{path}")
    assert "not UTF-8" in str(error)


def test_a_slice_with_too_many_records_is_refused_as_before(tmp_path: Path) -> None:
    path = _slice(tmp_path)
    error = _refused(f"file://{path}", maximum=1)
    assert "records.max" in str(error)


def test_the_slice_reference_keeps_the_uri_as_given(tmp_path: Path) -> None:
    path = _slice(tmp_path)
    _, reference = read_slice(f"file://{path}", max_bytes=BOUND)
    assert reference.uri == f"file://{path}"
    assert (reference.first_line, reference.last_line) == (1, 2)


@pytest.mark.parametrize("character", ["\u0085", "\u2028", "\u2029", "\u200b", "\u202e", "\ufeff"])
def test_a_url_with_a_unicode_control_or_format_character_is_refused(
    tmp_path: Path, character: str
) -> None:
    path = _slice(tmp_path)
    error = _refused(f"file://{path}{character}")
    assert "control character" in str(error)
    assert character not in str(error)


def test_a_line_with_a_repeated_key_is_refused_naming_the_line_and_never_the_value(
    tmp_path: Path,
) -> None:
    path = _slice(tmp_path, '{"a": "1"}\n{"a": "' + SECRET + '", "a": "2"}\n')
    error = _refused(f"file://{path}")
    assert "line 2" in str(error) and "repeats a key" in str(error)
    assert SECRET not in str(error)
    with pytest.raises(FluxError) as caught:
        read_slice(f"file://{path}")
    assert "repeats a key" in str(caught.value) and SECRET not in str(caught.value)


@pytest.mark.parametrize(
    "line",
    ['{"a": ' + "9" * 5000 + "}", '{"a": ' + "[" * 100_000 + "]" * 100_000 + "}"],
    ids=["digits", "deep"],
)
def test_a_line_the_parser_cannot_hold_is_a_refusal_naming_the_line(
    tmp_path: Path, line: str
) -> None:
    path = _slice(tmp_path, GOOD + line + "\n")
    with pytest.raises(FluxError) as caught:
        read_slice(f"file://{path}", max_bytes=10_000_000)
    assert caught.value.code.code == "FLX-5035"
    assert "line 3" in str(caught.value)


def test_a_path_that_is_not_absolute_is_refused_even_when_the_file_is_in_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _slice(tmp_path, name="here.ndjson")
    monkeypatch.chdir(tmp_path)
    error = _refused("file:here.ndjson")
    assert "absolute" in str(error)


def test_a_line_nested_past_the_bound_is_refused_whatever_the_interpreter_can_hold(
    tmp_path: Path,
) -> None:
    path = _slice(tmp_path, GOOD + '{"a": ' + "[" * 2000 + "]" * 2000 + "}\n")
    with pytest.raises(FluxError) as caught:
        read_slice(f"file://{path}", max_bytes=10_000_000)
    assert caught.value.code.code == "FLX-5035"
    assert "line 3" in str(caught.value) and "nests deeper" in str(caught.value)


def test_keys_that_are_one_key_after_normalisation_are_refused_in_a_line(tmp_path: Path) -> None:
    path = _slice(tmp_path, '{"caf\u00e9": "1", "cafe\u0301": "2"}\n')
    with pytest.raises(FluxError) as caught:
        read_slice(f"file://{path}", max_bytes=10_000_000)
    assert caught.value.code.code == "FLX-5035"
    assert "line 1" in str(caught.value) and "repeats a key" in str(caught.value)


def test_a_line_the_parser_cannot_nest_is_refused_as_nested_on_every_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The depth an interpreter can parse differs; the refusal and its wording do not."""
    import json

    def too_deep(*args: object, **kwargs: object) -> None:
        raise RecursionError("maximum recursion depth exceeded")

    path = _slice(tmp_path, GOOD + '{"a": 1}\n')
    monkeypatch.setattr(json, "loads", too_deep)
    with pytest.raises(FluxError) as caught:
        read_slice(f"file://{path}", max_bytes=10_000_000)
    assert caught.value.code.code == "FLX-5035"
    assert "line 1" in str(caught.value) and "nests deeper" in str(caught.value)


def test_an_integer_too_long_to_read_is_refused_as_an_integer(tmp_path: Path) -> None:
    path = _slice(tmp_path, GOOD + '{"a": ' + "9" * 5000 + "}\n")
    with pytest.raises(FluxError) as caught:
        read_slice(f"file://{path}", max_bytes=10_000_000)
    assert caught.value.code.code == "FLX-5035"
    assert "line 3" in str(caught.value) and "integer too long" in str(caught.value)
