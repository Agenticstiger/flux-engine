# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What crosses the worker's pipe reads back as the value that was written, and nothing else reads."""

from __future__ import annotations

import io
import json
import struct
from datetime import date, datetime, timedelta, timezone, tzinfo
from decimal import Decimal
from typing import Any, List, Optional, Tuple

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from flux_engine.consumers import _frames
from flux_engine.generators.request import ColumnRequest, Request
from flux_engine.generators.sandbox import _limits, _linux, _wire

_ZONES = st.builds(
    lambda minutes: timezone(timedelta(minutes=minutes)), st.integers(-23 * 60, 23 * 60)
)
_SCALARS = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(),
    st.text(),
    st.decimals(allow_nan=False),
    st.floats(allow_nan=False),
    st.dates(),
    st.datetimes(timezones=st.one_of(st.none(), _ZONES)),
    st.binary(),
)
_VALUES = st.recursive(
    _SCALARS,
    lambda inner: st.one_of(
        st.lists(inner, max_size=4),
        st.lists(inner, max_size=4).map(tuple),
        st.dictionaries(st.one_of(st.text(), st.integers()), inner, max_size=4),
    ),
    max_leaves=20,
)


def _through(value: Any) -> Any:
    """*value* written, framed, read and decoded, as the two ends of the pipe do."""
    stream = io.BytesIO()
    _frames.write_frame(stream, _frames.encode_header({"v": _wire.encode_value(value)}), 1 << 20)
    stream.seek(0)
    return _wire.decode_value(_frames.read_header(stream, 1 << 20)["v"])


@settings(max_examples=300, deadline=None)
@given(_VALUES)
def test_every_value_reads_back_as_it_was_written(value: Any) -> None:
    back = _through(value)
    assert back == value
    assert type(back) is type(value)


def test_a_float_crosses_as_a_float_and_never_as_json() -> None:
    assert _wire.encode_value(0.1) == ["f", (0.1).hex()]
    for value in (float("nan"), float("inf"), -0.0):
        back = _through(value)
        assert type(back) is float and back.hex() == value.hex()


def test_a_subclass_crosses_as_its_base_and_an_unknown_class_as_its_name() -> None:
    class Text(str):
        def __str__(self) -> str:
            return "not this"

    class Opaque:
        pass

    assert _through(Text("kept")) == "kept" and type(_through(Text("kept"))) is str
    back = _through(Opaque())
    assert type(back).__name__ == "Opaque" and not isinstance(back, (str, int))
    assert type(_through(bytearray(b"ab"))) is bytes


def test_a_datetime_whose_zone_names_no_offset_does_not_cross_as_one() -> None:
    class Broken(tzinfo):
        def utcoffset(self, when: Any) -> Any:
            raise RuntimeError("no")

    class Silent(tzinfo):
        def utcoffset(self, when: Any) -> Any:
            return None

    moment = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert _through(moment) == moment
    assert _through(datetime(2026, 1, 1)).tzinfo is None
    for zone in (Broken(), Silent()):
        assert _wire.encode_value(datetime(2026, 1, 1, tzinfo=zone)) == ["o", "datetime"]
    assert _wire.encode_value(date(2026, 1, 1)) == ["D", [2026, 1, 1]]


@pytest.mark.parametrize(
    "document",
    [
        ["x", 1],
        ["d", 7],
        ["d", "not a number"],
        ["D", [2026, 13, 1]],
        ["T", [2026, 1, 1, 0, 0, 0, 0, 86_400_000_000, 0]],
        ["B", "not base64!"],
        ["m", [[["l", []], 1]]],
        ["m", [[1]]],
        [1, 2],
        ["l"],
        {"a": 1},
    ],
)
def test_what_is_not_a_value_is_refused(document: Any) -> None:
    with pytest.raises(_wire.WireError):
        _wire.decode_value(document)


def test_a_value_nested_past_the_bound_is_refused_both_ways() -> None:
    deep: Any = 1
    for _ in range(_wire.MAX_DEPTH + 5):
        deep = [deep]
    kind, items = _wire.encode_chunk([deep])
    assert kind == "v" and items == [["o", "value nested too deep"]]
    document: Any = 1
    for _ in range(_wire.MAX_DEPTH + 5):
        document = ["l", [document]]
    with pytest.raises(_wire.WireError):
        _wire.decode_value(document)


@pytest.mark.parametrize(
    ("values", "kind"),
    [(["a", None, "b"], "s"), ([1, None, -2], "i"), ([1, "a"], "v"), ([True, 1], "v")],
)
def test_a_chunk_takes_the_plain_form_only_when_every_value_has_it(values: Any, kind: str) -> None:
    found, items = _wire.encode_chunk(values)
    assert found == kind
    assert _wire.decode_columns_value(found, json.loads(json.dumps(items))) == values


@pytest.mark.parametrize(("kind", "items"), [("s", [1]), ("i", ["1"]), ("i", [True]), ("z", [])])
def test_a_chunk_that_lies_about_its_kind_is_refused(kind: str, items: Any) -> None:
    with pytest.raises(_wire.WireError):
        _wire.decode_columns_value(kind, items)


def test_a_counted_list_has_the_length_it_was_told_and_holds_nothing() -> None:
    counted = _wire.counted(10**9)
    assert len(counted) == 10**9 and list.__len__(counted) == 0
    with pytest.raises(_wire.WireError):
        _wire.counted(-1)


def test_a_request_reads_back_whole() -> None:
    request = Request(
        expose_id="e",
        columns=(
            ColumnRequest(
                name="a",
                type="DECIMAL(10,2)",
                nullable=False,
                constraints={"range": {"min": "0", "max": "9"}, "levels": ["x"], "length": 3},
            ),
        ),
        n=10,
        start=2,
        stop=7,
        seed=bytes(range(32)),
        options={"t": Decimal("1.5"), "nested": {"k": [True, "v"]}},
    )
    document = json.loads(_frames.encode_header(_wire.encode_request(request)))
    assert _wire.decode_request(document, Request, ColumnRequest) == request


def test_a_frame_past_its_bound_is_refused_before_it_is_read() -> None:
    stream = io.BytesIO((_limits.REPLY_LIMIT + 1).to_bytes(4, "big"))
    with pytest.raises(_frames.FrameError):
        _frames.read_frame(stream, _limits.REPLY_LIMIT)


@pytest.mark.parametrize("arch", sorted(_linux.ARCHITECTURES))
def test_the_seccomp_program_is_well_formed(arch: str) -> None:
    program = _linux.seccomp_program(arch, 4242)
    assert len(program) % 8 == 0 and 0 < len(program) // 8 <= 4096
    codes = [program[index : index + 2] for index in range(0, len(program), 8)]
    # It starts by loading the architecture and ends by allowing what no rule refused.
    assert program[:8] == bytes.fromhex("2000000004000000")
    assert program[-8:] == bytes.fromhex("060000000000ff7f")
    assert all(
        code in (b"\x20\x00", b"\x15\x00", b"\x35\x00", b"\x45\x00", b"\x06\x00") for code in codes
    )


# ----------------------------------------------------------------------------- the filter's verdicts

_KILL, _ALLOW = 0x80000000, 0x7FFF0000
_THREAD, _VM, _NEWUSER, _NEWNS = 0x10000, 0x100, 0x10000000, 0x20000
_X32 = 0x40000000


def _verdict(
    program: bytes,
    arch: str,
    number: int,
    arg0: int = 0,
    pid: int = 0,
    audit_arch: Optional[int] = None,
) -> int:
    """What the kernel's classic BPF would answer for one call: a small interpreter of the program.

    Runs the instructions the filter uses (load a word, jump if equal, at least or any bit set, and
    return) over a ``struct seccomp_data`` of *arch*, *number* and *arg0*. *audit_arch* puts another
    architecture word in the structure, as a process that enters the kernel by another ABI does.
    """
    words = {
        0: number,
        4: _linux.ARCHITECTURES[arch] if audit_arch is None else audit_arch,
        16: arg0 & 0xFFFFFFFF,
        20: arg0 >> 32,
    }
    instructions = [
        struct.unpack("<HBBI", program[at : at + 8]) for at in range(0, len(program), 8)
    ]
    accumulator, index = 0, 0
    for _ in range(len(instructions)):
        code, jt, jf, k = instructions[index]
        index += 1
        if code == 0x20:  # BPF_LD | BPF_W | BPF_ABS
            accumulator = words[k]
        elif code == 0x06:  # BPF_RET | BPF_K
            return k
        elif code in (0x15, 0x35, 0x45):  # BPF_JEQ, BPF_JGE, BPF_JSET with a constant
            hit = {
                0x15: accumulator == k,
                0x35: accumulator >= k,
                0x45: bool(accumulator & k),
            }[code]
            index += jt if hit else jf
        else:  # pragma: no cover - the program holds no other instruction
            raise AssertionError(f"an instruction the test does not know: {code:#x}")
        assert index < len(instructions), "a jump left the program"
    raise AssertionError("the program ended without an answer")


def _errno(value: int) -> int:
    assert value & 0xFFFF0000 == 0x00050000, hex(value)
    return value & 0xFFFF


_CLONE = {"x86_64": 56, "aarch64": 220}


@pytest.mark.parametrize("arch", sorted(_linux.ARCHITECTURES))
def test_a_thread_is_allowed_and_a_process_or_a_namespace_is_not(arch: str) -> None:
    program = _linux.seccomp_program(arch, 4242)
    clone = _CLONE[arch]
    assert _verdict(program, arch, clone, _THREAD | _VM) == _ALLOW
    assert _errno(_verdict(program, arch, clone, _THREAD | _NEWUSER)) == 1
    assert _errno(_verdict(program, arch, clone, _THREAD | _NEWNS)) == 1
    assert _errno(_verdict(program, arch, clone, 0)) == 1
    assert _errno(_verdict(program, arch, clone, _VM)) == 1


@pytest.mark.parametrize("arch", sorted(_linux.ARCHITECTURES))
@pytest.mark.parametrize(
    "flag", [0x20000, 0x2000000, 0x4000000, 0x8000000, 0x10000000, 0x20000000, 0x40000000]
)
def test_any_namespace_flag_refuses_a_clone_even_with_the_thread_flag(arch: str, flag: int) -> None:
    program = _linux.seccomp_program(arch, 4242)
    assert _errno(_verdict(program, arch, _CLONE[arch], _THREAD | _VM | flag)) == 1


@pytest.mark.parametrize("arch", sorted(_linux.ARCHITECTURES))
def test_clone3_answers_enosys_and_other_calls_pass_or_are_refused_as_before(arch: str) -> None:
    program = _linux.seccomp_program(arch, 4242)
    assert _errno(_verdict(program, arch, 435)) == 38
    assert _verdict(program, arch, 0) == _ALLOW  # read
    assert _errno(_verdict(program, arch, 41 if arch == "x86_64" else 198)) == 1  # socket


def test_an_x32_number_ends_the_process() -> None:
    program = _linux.seccomp_program("x86_64", 4242)
    assert _verdict(program, "x86_64", _X32 | 1) == _KILL
    assert _verdict(program, "x86_64", _X32 | 56, _THREAD) == _KILL
    assert _verdict(program, "x86_64", 1) == _ALLOW  # write


def test_the_landlock_rule_struct_has_the_kernel_layout_without_a_warning() -> None:
    import ctypes
    import subprocess
    import sys

    # struct landlock_path_beneath_attr is packed: a u64 then an s32 at offset 8, 12 bytes in all.
    assert ctypes.sizeof(_linux._PathBeneathAttr) == 12
    assert _linux._PathBeneathAttr.parent_fd.offset == 8
    # Python 3.14 warns when _pack_ comes without _layout_, and 3.19 makes it an error.
    code = "import runpy, sys; runpy.run_path(sys.argv[1])"
    done = subprocess.run(
        [sys.executable, "-I", "-W", "error", "-c", code, _linux.__file__],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr


# ----------------------------------------------------------------------------- the refused calls

_I386 = 0x40000003  # AUDIT_ARCH_I386

_CALLS_REFUSED = (
    "chmod",
    "fchmodat",
    "fchmodat2",
    "truncate",
    "utimensat",
    "setxattr",
    "shmget",
    "semget",
    "msgget",
    "mq_open",
    "setpriority",
    "kcmp",
)


def _refused_numbers() -> List[Tuple[str, str, int]]:
    """``(architecture, name, number)`` for each call above that the architecture has, from the list."""
    found = []
    for name, x86, arm in _linux._REFUSED:
        if name in _CALLS_REFUSED:
            for arch, number in (("x86_64", x86), ("aarch64", arm)):
                if number is not None:
                    found.append((arch, name, number))
    return found


@pytest.mark.parametrize(
    ("arch", "name", "number"),
    _refused_numbers(),
    ids=[f"{arch}-{name}" for arch, name, _ in _refused_numbers()],
)
def test_a_metadata_change_or_a_call_that_reaches_another_process_is_refused(
    arch: str, name: str, number: int
) -> None:
    program = _linux.seccomp_program(arch, 4242)
    assert _errno(_verdict(program, arch, number)) == 1, name
    assert _errno(_verdict(program, arch, number, 4242)) == 1, name


def test_every_call_the_filter_names_in_these_tests_is_in_the_list_for_each_architecture() -> None:
    found = {(arch, name) for arch, name, _ in _refused_numbers()}
    for name in _CALLS_REFUSED:
        assert ("x86_64", name) in found or ("aarch64", name) in found, name
    assert ("aarch64", "chmod") not in found  # the generic table has no such call


@pytest.mark.parametrize("arch", sorted(_linux.ARCHITECTURES))
@pytest.mark.parametrize(("position", "name"), [(0, "prlimit64"), (1, "sched_setaffinity")])
def test_a_call_naming_a_process_is_allowed_for_zero_and_the_worker_s_own_and_refused_otherwise(
    arch: str, position: int, name: str
) -> None:
    program = _linux.seccomp_program(arch, 4242)
    number = _linux._OWN_OR_ZERO[arch][position]
    assert _verdict(program, arch, number, 0) == _ALLOW, name
    assert _verdict(program, arch, number, 4242) == _ALLOW, name
    assert _errno(_verdict(program, arch, number, 4243)) == 1, name
    assert _errno(_verdict(program, arch, number, 1)) == 1, name


@pytest.mark.parametrize("arch", sorted(_linux.ARCHITECTURES))
@pytest.mark.parametrize("foreign", [_I386, 0x40000028, 0xC000003E ^ 1, 0])
def test_a_call_in_another_architecture_ends_the_process(arch: str, foreign: int) -> None:
    program = _linux.seccomp_program(arch, 4242)
    for number in (0, 1, 56, 220, 435):
        assert _verdict(program, arch, number, audit_arch=foreign) == _KILL


def test_the_other_known_architecture_s_word_ends_a_process_filtered_for_this_one() -> None:
    for arch, other in (("x86_64", "aarch64"), ("aarch64", "x86_64")):
        program = _linux.seccomp_program(arch, 4242)
        assert _verdict(program, arch, 0, audit_arch=_linux.ARCHITECTURES[other]) == _KILL
        assert _verdict(program, arch, 0) == _ALLOW
