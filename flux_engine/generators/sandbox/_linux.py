# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A generator plugin's worker confines itself on Linux: no new privileges, Landlock and seccomp.

The worker calls :func:`confine` after it has read its first message and before it imports any code
that is not the engine's, in this order:

1. ``prctl(PR_SET_NO_NEW_PRIVS)``, which Landlock and an unprivileged seccomp filter both need, and
   ``PR_SET_PDEATHSIG``, so the worker ends when the engine does.
2. A Landlock ruleset (when the kernel has Landlock): every file-system right the kernel's ABI knows is
   handled, and only reading is granted, beneath each directory the engine names and ``/proc/self``;
   ``/dev/null`` may also be written. From ABI 4 TCP is handled with no port allowed, from ABI 6 abstract
   Unix sockets and signals are scoped to the worker, and from ABI 10 UDP is handled too.
3. A seccomp filter: a call of another architecture's table kills the process, and so does an x32
   number on x86_64; every socket call, ``io_uring``, ``ptrace``, ``process_vm_*``, ``execve``, a
   ``fork`` or a ``clone`` that does not make a thread or that names a namespace, ``clone3``
   (``ENOSYS``, so the C library falls back to ``clone``), namespaces, the mount calls, ``bpf``, ``perf_event_open``, ``userfaultfd``, the
   key calls, kernel modules, ``kexec``, swap, reboot, quotas, accounting, file handles and
   ``pidfd_*`` are refused with ``EPERM``; a signal may be sent only to the worker itself.

The list of refused calls follows OpenAI Codex's Linux sandbox (``codex-rs/linux-sandbox/src/seccomp.rs``
at commit 7194b2177643, Apache-2.0: a blocklist that answers ``EPERM``, every socket call, ``io_uring``,
``ptrace``, ``process_vm_*``, and the x32 numbers on x86_64) and adds the rest above. The numbers are
the kernel's own tables (``arch/x86/entry/syscalls/syscall_64.tbl`` and ``scripts/syscall.tbl`` at
torvalds/linux 4f069ab1ec24); the structures are ``include/uapi/linux/{landlock,seccomp,filter}.h``.

Standard library and :mod:`ctypes` only. Nothing here is imported on any other platform.
"""

from __future__ import annotations

import ctypes
import os
import platform
import stat
import struct
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

__all__ = [
    "ARCHITECTURES",
    "LANDLOCK_ABIS",
    "SYSTEM_READS",
    "ConfineError",
    "architecture",
    "confine",
    "landlock_abi",
    "landlock_handled",
    "seccomp_program",
]


class ConfineError(OSError):
    """The worker could not confine itself; it imports no plugin code and says why."""


# ----------------------------------------------------------------------------- the calls

#: ``AUDIT_ARCH_*`` of each architecture the filter knows, and the machine names that mean it.
ARCHITECTURES: Dict[str, int] = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}
_MACHINES = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}

_X32_BIT = 0x40000000

#: Every call refused with EPERM, by name, then its number on x86_64 and on aarch64 (``None``: the
#: architecture has no such call).
_REFUSED: Tuple[Tuple[str, Optional[int], Optional[int]], ...] = (
    ("socket", 41, 198),
    ("socketpair", 53, 199),
    ("connect", 42, 203),
    ("accept", 43, 202),
    ("accept4", 288, 242),
    ("bind", 49, 200),
    ("listen", 50, 201),
    ("sendto", 44, 206),
    ("recvfrom", 45, 207),
    ("sendmsg", 46, 211),
    ("recvmsg", 47, 212),
    ("sendmmsg", 307, 269),
    ("recvmmsg", 299, 243),
    ("getsockopt", 55, 209),
    ("setsockopt", 54, 208),
    ("getpeername", 52, 205),
    ("getsockname", 51, 204),
    ("shutdown", 48, 210),
    ("fork", 57, None),
    ("vfork", 58, None),
    ("execve", 59, 221),
    ("execveat", 322, 281),
    ("ptrace", 101, 117),
    ("process_vm_readv", 310, 270),
    ("process_vm_writev", 311, 271),
    ("io_uring_setup", 425, 425),
    ("io_uring_enter", 426, 426),
    ("io_uring_register", 427, 427),
    ("kexec_load", 246, 104),
    ("kexec_file_load", 320, 294),
    ("init_module", 175, 105),
    ("finit_module", 313, 273),
    ("delete_module", 176, 106),
    ("bpf", 321, 280),
    ("perf_event_open", 298, 241),
    ("userfaultfd", 323, 282),
    ("keyctl", 250, 219),
    ("add_key", 248, 217),
    ("request_key", 249, 218),
    ("unshare", 272, 97),
    ("setns", 308, 268),
    ("mount", 165, 40),
    ("umount2", 166, 39),
    ("pivot_root", 155, 41),
    ("chroot", 161, 51),
    ("open_tree", 428, 428),
    ("move_mount", 429, 429),
    ("fsopen", 430, 430),
    ("fsconfig", 431, 431),
    ("fsmount", 432, 432),
    ("fspick", 433, 433),
    ("mount_setattr", 442, 442),
    ("open_tree_attr", 467, 467),
    ("personality", 135, 92),
    ("swapon", 167, 224),
    ("swapoff", 168, 225),
    ("reboot", 169, 142),
    ("quotactl", 179, 60),
    ("name_to_handle_at", 303, 264),
    ("open_by_handle_at", 304, 265),
    ("acct", 163, 89),
    ("process_madvise", 440, 440),
    ("pidfd_open", 434, 434),
    ("pidfd_getfd", 438, 438),
    ("pidfd_send_signal", 424, 424),
    ("tkill", 200, 130),
    ("iopl", 172, None),
    ("ioperm", 173, None),
    ("modify_ldt", 154, None),
    # A file's mode, owner, times and extended attributes, and truncation by path: Landlock does not
    # mediate the first four at any ABI, nor truncate(2) before ABI 3.
    ("truncate", 76, 45),
    ("chmod", 90, None),
    ("fchmod", 91, 52),
    ("fchmodat", 268, 53),
    ("fchmodat2", 452, 452),
    ("chown", 92, None),
    ("fchown", 93, 55),
    ("lchown", 94, None),
    ("fchownat", 260, 54),
    ("utime", 132, None),
    ("utimes", 235, None),
    ("futimesat", 261, None),
    ("utimensat", 280, 88),
    ("setxattr", 188, 5),
    ("lsetxattr", 189, 6),
    ("fsetxattr", 190, 7),
    ("removexattr", 197, 14),
    ("lremovexattr", 198, 15),
    ("fremovexattr", 199, 16),
    ("setxattrat", 463, 463),
    ("removexattrat", 466, 466),
    # Other processes of the same user, which the landlock mechanism shares a PID and an IPC
    # namespace with: their priority, their memory and System V IPC.
    ("setpriority", 141, 140),
    ("ioprio_set", 251, 30),
    ("migrate_pages", 256, 238),
    ("move_pages", 279, 239),
    ("kcmp", 312, 272),
    ("shmget", 29, 194),
    ("shmat", 30, 196),
    ("shmctl", 31, 195),
    ("shmdt", 67, 197),
    ("semget", 64, 190),
    ("semop", 65, 193),
    ("semctl", 66, 191),
    ("semtimedop", 220, 192),
    ("msgget", 68, 186),
    ("msgsnd", 69, 189),
    ("msgrcv", 70, 188),
    ("msgctl", 71, 187),
    ("mq_open", 240, 180),
)

#: ``clone`` and ``clone3``.
_CLONE = {"x86_64": 56, "aarch64": 220}
_CLONE3 = 435
#: The signal calls whose first argument is a process (or thread group) id: allowed for the worker's own.
_SIGNALS = {
    "x86_64": (62, 234, 129, 297),  # kill, tgkill, rt_sigqueueinfo, rt_tgsigqueueinfo
    "aarch64": (129, 131, 138, 240),
}
#: The calls whose first argument is a process id and where 0 means the caller: prlimit64 and the
#: scheduling calls, allowed for 0 and the worker's own pid (the C library's setrlimit is
#: prlimit64 with 0), refused for any other process.
_OWN_OR_ZERO = {
    "x86_64": (
        302,
        203,
        142,
        144,
        314,
    ),  # prlimit64, sched_setaffinity, _setparam, _setscheduler, _setattr
    "aarch64": (261, 122, 118, 119, 274),
}
_LANDLOCK = (444, 445, 446)  # create_ruleset, add_rule, restrict_self: one number on both

#: What the worker may read of the system beside what the engine names: the shared libraries a
#: module of the standard library or of an installed package loads, and the random devices.
SYSTEM_READS = (
    "/usr/lib",
    "/usr/lib64",
    "/lib",
    "/lib64",
    "/etc/ld.so.cache",
    "/dev/urandom",
    "/dev/random",
    "/dev/zero",
)

_CLONE_THREAD = 0x00010000
#: CLONE_NEWNS, _NEWCGROUP, _NEWUTS, _NEWIPC, _NEWUSER, _NEWPID and _NEWNET together.
_CLONE_NAMESPACES = 0x7E020000
_EPERM = 1
_ENOSYS = 38

# BPF (include/uapi/linux/bpf_common.h) and seccomp (include/uapi/linux/seccomp.h)
_LD_W_ABS = 0x20
_JEQ_K = 0x15
_JGE_K = 0x35
_JSET_K = 0x45
_RET_K = 0x06
_RET_KILL_PROCESS = 0x80000000
_RET_ERRNO = 0x00050000
_RET_ALLOW = 0x7FFF0000
_NR, _ARCH, _ARG0 = 0, 4, 16  # offsets in struct seccomp_data; args[0]'s low word, little-endian

_PR_SET_PDEATHSIG = 1
_PR_SET_SECCOMP = 22
_PR_SET_NO_NEW_PRIVS = 38
_SECCOMP_MODE_FILTER = 2
_SIGKILL = 9


def architecture() -> Optional[str]:
    """``x86_64`` or ``aarch64`` for this machine, ``None`` for any other the filter does not know."""
    return _MACHINES.get(platform.machine().lower())


def _numbers(arch: str) -> List[int]:
    column = 1 if arch == "x86_64" else 2
    return [int(row[column]) for row in _REFUSED if row[column] is not None]  # type: ignore[arg-type]


def seccomp_program(arch: str, own_pid: int) -> bytes:
    """The filter for *arch*, as the ``struct sock_filter`` array the kernel reads.

    Instructions are 8 bytes: a 16-bit code, two 8-bit jump offsets and a 32-bit operand. The program
    loads the architecture, then the call number, and answers from the first rule that matches.
    """
    program: List[Tuple[int, int, int, int]] = []

    def emit(code: int, jt: int, jf: int, k: int) -> None:
        program.append((code, jt, jf, k))

    errno_eperm = _RET_ERRNO | _EPERM
    emit(_LD_W_ABS, 0, 0, _ARCH)
    emit(_JEQ_K, 1, 0, ARCHITECTURES[arch])
    emit(_RET_K, 0, 0, _RET_KILL_PROCESS)
    emit(_LD_W_ABS, 0, 0, _NR)
    if arch == "x86_64":
        emit(_JGE_K, 0, 1, _X32_BIT)
        emit(_RET_K, 0, 0, _RET_KILL_PROCESS)
    for number in _numbers(arch):
        emit(_JEQ_K, 0, 1, number)
        emit(_RET_K, 0, 0, errno_eperm)
    emit(_JEQ_K, 0, 1, _CLONE3)
    emit(_RET_K, 0, 0, _RET_ERRNO | _ENOSYS)
    # clone: a thread is allowed, a new process or a new namespace is not. Any namespace flag refuses
    # first (the mask of Docker's default profile, moby/profiles a0fa70805f74, Apache-2.0, which
    # allows clone only when flags & 0x7E020000 is zero), then CLONE_THREAD must be set, as in
    # Chromium's RestrictCloneToThreadsAndEPERMFork. clone3 stays ENOSYS above, so libc falls back
    # to clone, whose flags the filter can read.
    emit(_JEQ_K, 0, 5, _CLONE[arch])
    emit(_LD_W_ABS, 0, 0, _ARG0)
    emit(_JSET_K, 2, 0, _CLONE_NAMESPACES)
    emit(_JSET_K, 0, 1, _CLONE_THREAD)
    emit(_RET_K, 0, 0, _RET_ALLOW)
    emit(_RET_K, 0, 0, errno_eperm)
    # kill, tgkill, rt_sigqueueinfo, rt_tgsigqueueinfo: only to the worker's own process.
    for number in _SIGNALS[arch]:
        emit(_JEQ_K, 0, 4, number)
        emit(_LD_W_ABS, 0, 0, _ARG0)
        emit(_JEQ_K, 0, 1, own_pid & 0xFFFFFFFF)
        emit(_RET_K, 0, 0, _RET_ALLOW)
        emit(_RET_K, 0, 0, errno_eperm)
    for number in _OWN_OR_ZERO[arch]:
        emit(_JEQ_K, 0, 5, number)
        emit(_LD_W_ABS, 0, 0, _ARG0)
        emit(_JEQ_K, 2, 0, 0)
        emit(_JEQ_K, 1, 0, own_pid & 0xFFFFFFFF)
        emit(_RET_K, 0, 0, errno_eperm)
        emit(_RET_K, 0, 0, _RET_ALLOW)
    emit(_RET_K, 0, 0, _RET_ALLOW)
    if len(program) > 4096:  # BPF_MAXINSNS
        raise ConfineError("the seccomp program is longer than the kernel accepts")
    return b"".join(struct.pack("<HBBI", *item) for item in program)


# ----------------------------------------------------------------------------- Landlock

_FS_ABI1 = (1 << 13) - 1  # EXECUTE ... MAKE_SYM
_FS_REFER = 1 << 13  # ABI 2
_FS_TRUNCATE = 1 << 14  # ABI 3
_FS_IOCTL_DEV = 1 << 15  # ABI 5
_FS_RESOLVE_UNIX = 1 << 16  # ABI 9
_FS_WRITE_FILE = 1 << 1
_FS_READ_FILE = 1 << 2
_FS_READ_DIR = 1 << 3
_NET_TCP = (1 << 0) | (1 << 1)  # BIND_TCP, CONNECT_TCP: ABI 4
_NET_UDP = (1 << 2) | (1 << 3)  # BIND_UDP, CONNECT_SEND_UDP: ABI 10
_SCOPES = (1 << 0) | (1 << 1)  # ABSTRACT_UNIX_SOCKET, SIGNAL: ABI 6
_CREATE_RULESET_VERSION = 1
_RULE_PATH_BENEATH = 1
_O_PATH = 0o10000000
_O_CLOEXEC = 0o2000000


class _RulesetAttr(ctypes.Structure):
    _fields_ = [
        ("handled_access_fs", ctypes.c_uint64),
        ("handled_access_net", ctypes.c_uint64),
        ("scoped", ctypes.c_uint64),
    ]


class _PathBeneathAttr(ctypes.Structure):
    _pack_ = 1  # the kernel's struct is packed: 12 bytes, not 16
    _layout_ = "ms"  # Python 3.14 refuses _pack_ with gcc-sysv; both give 12 bytes here
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


class _SockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]


def _libc() -> ctypes.CDLL:
    # The process's own symbols: libc is loaded already, and find_library would fork ldconfig.
    return ctypes.CDLL(None, use_errno=True)


def landlock_abi() -> int:
    """The Landlock ABI version the running kernel offers, 0 when it offers none."""
    libc = _libc()
    libc.syscall.restype = ctypes.c_long
    found = libc.syscall(ctypes.c_long(_LANDLOCK[0]), None, ctypes.c_size_t(0), ctypes.c_uint32(1))
    return int(found) if found > 0 else 0


def _fs_rights(abi: int) -> int:
    rights = _FS_ABI1
    if abi >= 2:
        rights |= _FS_REFER
    if abi >= 3:
        rights |= _FS_TRUNCATE
    if abi >= 5:
        rights |= _FS_IOCTL_DEV
    if abi >= 9:
        rights |= _FS_RESOLVE_UNIX
    return rights


#: The newest Landlock ABI the worker knows how to use; a kernel that offers more is used as this one.
LANDLOCK_ABIS = 10


def landlock_handled(abi: int) -> Tuple[int, int, int]:
    """The file-system rights, network rights and scopes the ruleset handles under *abi*."""
    return (
        _fs_rights(abi),
        (_NET_TCP if abi >= 4 else 0) | (_NET_UDP if abi >= 10 else 0),
        _SCOPES if abi >= 6 else 0,
    )


def _fail(what: str) -> ConfineError:
    number = ctypes.get_errno()
    return ConfineError(number, f"{what} failed: {os.strerror(number)}")


def _landlock(
    libc: ctypes.CDLL, abi: int, readable: Iterable[str], writable: Iterable[str]
) -> None:
    handled_fs, handled_net, scoped = landlock_handled(abi)
    attr = _RulesetAttr(handled_access_fs=handled_fs, handled_access_net=handled_net, scoped=scoped)
    ruleset = libc.syscall(
        ctypes.c_long(_LANDLOCK[0]), ctypes.byref(attr), ctypes.c_size_t(ctypes.sizeof(attr)), 0
    )
    if ruleset < 0:
        raise _fail("landlock_create_ruleset")
    try:
        read = _FS_READ_FILE | _FS_READ_DIR
        write = _FS_READ_FILE | _FS_WRITE_FILE | (_FS_TRUNCATE if abi >= 3 else 0)
        rules = [(path, read) for path in readable] + [(path, write) for path in writable]
        for path, rights in rules:
            try:
                descriptor = os.open(path, _O_PATH | _O_CLOEXEC)
            except OSError:
                continue  # a path that is not there has nothing to read
            try:
                if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
                    rights &= ~_FS_READ_DIR  # a rule beneath a file may grant file rights only
                beneath = _PathBeneathAttr(allowed_access=rights, parent_fd=descriptor)
                if (
                    libc.syscall(
                        ctypes.c_long(_LANDLOCK[1]),
                        ctypes.c_int(ruleset),
                        ctypes.c_int(_RULE_PATH_BENEATH),
                        ctypes.byref(beneath),
                        ctypes.c_uint32(0),
                    )
                    < 0
                ):
                    raise _fail(f"landlock_add_rule ({path})")
            finally:
                os.close(descriptor)
        if libc.syscall(ctypes.c_long(_LANDLOCK[2]), ctypes.c_int(ruleset), ctypes.c_uint32(0)) < 0:
            raise _fail("landlock_restrict_self")
    finally:
        os.close(ruleset)


def _seccomp(libc: ctypes.CDLL, arch: str) -> None:
    code = seccomp_program(arch, os.getpid())
    buffer = ctypes.create_string_buffer(code, len(code))
    program = _SockFprog(len=len(code) // 8, filter=ctypes.cast(buffer, ctypes.c_void_p))
    if (
        libc.prctl(
            ctypes.c_int(_PR_SET_SECCOMP),
            ctypes.c_ulong(_SECCOMP_MODE_FILTER),
            ctypes.byref(program),
            ctypes.c_ulong(0),
            ctypes.c_ulong(0),
        )
        != 0
    ):
        raise _fail("prctl(PR_SET_SECCOMP)")


def confine(readable: Sequence[str], *, require_landlock: bool) -> Dict[str, Optional[int]]:
    """Confine this process as the module docstring says; what was applied, for the worker's hello.

    *readable* is every directory or file the worker may read. Without Landlock in the kernel the
    worker goes on only when *require_landlock* is false (bubblewrap already confines its files).
    """
    arch = architecture()
    if arch is None:
        raise ConfineError(0, f"the seccomp filter has no table for {platform.machine()!r}")
    libc = _libc()
    libc.syscall.restype = ctypes.c_long
    libc.prctl.restype = ctypes.c_int
    if libc.prctl(ctypes.c_int(_PR_SET_NO_NEW_PRIVS), ctypes.c_ulong(1), 0, 0, 0) != 0:
        raise _fail("prctl(PR_SET_NO_NEW_PRIVS)")
    if libc.prctl(ctypes.c_int(_PR_SET_PDEATHSIG), ctypes.c_ulong(_SIGKILL), 0, 0, 0) != 0:
        raise _fail("prctl(PR_SET_PDEATHSIG)")
    abi = landlock_abi()
    if abi >= 1:
        _landlock(libc, abi, [*readable, *SYSTEM_READS, "/proc/self"], ["/dev/null"])
    elif require_landlock:
        raise ConfineError(0, "the kernel offers no Landlock ABI")
    _seccomp(libc, arch)
    return {"landlock": abi or None, "seccomp": 1}
