# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What perfbench reads from the machine: its cores, how idle it is, what each process uses.

Standard library only. On macOS the readers are the libSystem calls psutil makes, through
ctypes: ``host_processor_info`` (``PROCESSOR_CPU_LOAD_INFO``) for the CPU ticks of every core,
``proc_pid_rusage`` (``RUSAGE_INFO_V4``) for a process's CPU time and physical footprint, and
``proc_listpgrppids`` for the processes of a group. On Linux they are ``/proc/stat``,
``/proc/<pid>/stat`` and ``/proc/<pid>/smaps_rollup`` (PSS, which shares a page among the
processes that map it). Elsewhere the idle share falls back to the load average and the
processes are found with ``ps``.

Nothing here knows a core count, a core kind or a cache size: the topology is read from the
operating system, and a target is stated against what the ceiling probe measures.
"""

from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

#: The thread-count variables of the numeric libraries. Recorded beside every number, since a
#: multi-process benchmark whose libraries also start threads measures more threads than cores.
THREAD_VARS = (
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "NUMEXPR_NUM_THREADS",
)

MACOS = sys.platform == "darwin"
LINUX = sys.platform.startswith("linux")


def thread_settings(env: Optional[Dict[str, str]] = None) -> Dict[str, Optional[str]]:
    """The value of each of :data:`THREAD_VARS` in *env* (default: this process), ``None`` when unset."""
    source = os.environ if env is None else env
    return {name: source.get(name) for name in THREAD_VARS}


def _sysctl(name: str) -> Optional[str]:
    try:
        out = subprocess.run(["sysctl", "-n", name], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    value = out.stdout.strip()
    return value if out.returncode == 0 and value else None


def parse_cpu_list(text: str) -> List[int]:
    """The CPUs of a Linux CPU list such as ``0-3,8,10-11``."""
    cpus: List[int] = []
    for part in text.strip().split(","):
        if not part:
            continue
        first, _, last = part.partition("-")
        cpus.extend(range(int(first), int(last or first) + 1))
    return cpus


def _read(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError):
        return None


def _linux_fastest(sysfs: Path, allowed: Iterable[int]) -> Tuple[Optional[int], str]:
    """The CPUs of the fastest kind on a Linux machine with more than one kind, from sysfs."""
    allowed = set(allowed)
    for device in (sysfs / "devices" / "cpu_core", sysfs / "bus/event_source/devices/cpu_core"):
        text = _read(device / "cpus")
        if text is not None:  # a hybrid Intel processor: cpu_core lists the performance cores
            return len(allowed & set(parse_cpu_list(text))) or None, "sysfs cpu_core"
    capacities: Dict[int, int] = {}
    for cpu in allowed:
        text = _read(sysfs / "devices/system/cpu" / f"cpu{cpu}" / "cpu_capacity")
        if text is not None and text.strip().isdigit():
            capacities[cpu] = int(text)
    if capacities and len(set(capacities.values())) > 1:
        top = max(capacities.values())  # capacity is normalised against the fastest CPU
        return sum(1 for c in capacities.values() if c == top), "sysfs cpu_capacity"
    return None, ""


def topology(usable: Optional[int] = None, sysfs: Path = Path("/sys")) -> Dict[str, Any]:
    """The machine's CPUs: how many a run may use, and how many are of the fastest kind.

    *usable* is the count the engine itself would use, which perfbench asks the tree under test
    for; without it, the machine's own count. ``equal_cores`` is the number of CPUs of the fastest
    kind: the performance level 0 CPUs of an Apple processor, the ``cpu_core`` CPUs of a hybrid
    Intel one, the CPUs at the highest ``cpu_capacity`` of an Arm one, and every usable CPU on a
    machine with one kind. Speed-ups are compared at that job count, where every worker has a
    core of the same kind.
    """
    usable = max(1, usable or os.cpu_count() or 1)
    result: Dict[str, Any] = {"usable_cpus": usable, "equal_cores": usable, "source": "one kind"}
    if MACOS:
        levels = int(_sysctl("hw.nperflevels") or "1")
        names = []
        for level in range(levels):
            names.append(
                {
                    "name": _sysctl(f"hw.perflevel{level}.name"),
                    "logical": int(_sysctl(f"hw.perflevel{level}.logicalcpu") or "0"),
                    "physical": int(_sysctl(f"hw.perflevel{level}.physicalcpu") or "0"),
                }
            )
        result["levels"] = names
        if levels > 1 and names[0]["logical"]:
            result.update(equal_cores=min(usable, names[0]["logical"]), source="hw.perflevel0")
    elif LINUX:
        allowed = os.sched_getaffinity(0) if hasattr(os, "sched_getaffinity") else range(usable)
        fastest, source = _linux_fastest(sysfs, allowed)
        if fastest:
            result.update(equal_cores=min(usable, fastest), source=source)
    return result


def job_ladder(equal_cores: int, usable: int) -> List[int]:
    """1, 2, 4, ... up to *usable*, with *equal_cores* and *usable* themselves, in order."""
    jobs = {equal_cores, usable}
    step = 1
    while step <= usable:
        jobs.add(step)
        step *= 2
    return sorted(j for j in jobs if j >= 1)


def resolve_jobs(text: str, topo: Dict[str, Any]) -> List[int]:
    """A ``--jobs`` value: numbers, ``equal-cores``, ``all-cpus`` and ``ladder``, comma separated."""
    named = {"equal-cores": topo["equal_cores"], "all-cpus": topo["usable_cpus"]}
    jobs: List[int] = []
    for token in (t.strip() for t in text.split(",")):
        if not token:
            continue
        if token == "ladder":
            values = job_ladder(topo["equal_cores"], topo["usable_cpus"])
        elif token in named:
            values = [named[token]]
        elif token.isdigit() and int(token) >= 1:
            values = [int(token)]
        else:
            raise ValueError(f"--jobs: {token!r} is not a number, equal-cores, all-cpus or ladder")
        jobs.extend(v for v in values if v not in jobs)
    if not jobs:
        raise ValueError("--jobs names no job count")
    return jobs


# -- CPU ticks and the idle share -------------------------------------------------------------


class _MachTimebase(ctypes.Structure):
    _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]


_RUSAGE_FIELDS = (
    "ri_user_time ri_system_time ri_pkg_idle_wkups ri_interrupt_wkups ri_pageins ri_wired_size "
    "ri_resident_size ri_phys_footprint ri_proc_start_abstime ri_proc_exit_abstime "
    "ri_child_user_time ri_child_system_time ri_child_pkg_idle_wkups ri_child_interrupt_wkups "
    "ri_child_pageins ri_child_elapsed_abstime ri_diskio_bytesread ri_diskio_byteswritten "
    "ri_cpu_time_qos_default ri_cpu_time_qos_maintenance ri_cpu_time_qos_background "
    "ri_cpu_time_qos_utility ri_cpu_time_qos_legacy ri_cpu_time_qos_user_initiated "
    "ri_cpu_time_qos_user_interactive ri_billed_system_time ri_serviced_system_time "
    "ri_logical_writes ri_lifetime_max_phys_footprint ri_instructions ri_cycles "
    "ri_billed_energy ri_serviced_energy ri_interval_max_phys_footprint ri_runnable_time"
).split()


class _RusageInfoV4(ctypes.Structure):
    """``struct rusage_info_v4`` of ``<sys/resource.h>``."""

    _fields_ = [("ri_uuid", ctypes.c_uint8 * 16)] + [(n, ctypes.c_uint64) for n in _RUSAGE_FIELDS]


class _Mac:
    """The libSystem calls, set up once."""

    def __init__(self) -> None:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        lib.mach_host_self.restype = ctypes.c_uint32
        lib.host_processor_info.argtypes = [
            ctypes.c_uint32,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.POINTER(ctypes.c_int32)),
            ctypes.POINTER(ctypes.c_uint32),
        ]
        lib.vm_deallocate.argtypes = [ctypes.c_uint32, ctypes.c_size_t, ctypes.c_size_t]
        lib.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        lib.proc_listpgrppids.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
        self.lib = lib
        self.host = lib.mach_host_self()
        self.task = ctypes.c_uint32.in_dll(lib, "mach_task_self_").value
        timebase = _MachTimebase()
        lib.mach_timebase_info(ctypes.byref(timebase))
        # rusage_info times are in mach absolute time units (125/3 ns on Apple silicon, 1 on x86_64).
        self.tick_seconds = timebase.numer / timebase.denom / 1e9
        self.pids = (ctypes.c_int * 4096)()

    def cpu_ticks(self) -> Tuple[int, int, int]:
        """Busy ticks, total ticks and the CPU count, summed over every CPU."""
        count = ctypes.c_uint32()
        info = ctypes.POINTER(ctypes.c_int32)()
        size = ctypes.c_uint32()
        status = self.lib.host_processor_info(
            self.host, 2, ctypes.byref(count), ctypes.byref(info), ctypes.byref(size)
        )  # 2 is PROCESSOR_CPU_LOAD_INFO: user, system, idle, nice ticks per CPU
        if status != 0:
            raise OSError(f"host_processor_info returned {status}")
        try:
            ticks = [info[i] & 0xFFFFFFFF for i in range(size.value)]
        finally:
            self.lib.vm_deallocate(
                self.task, ctypes.cast(info, ctypes.c_void_p).value, size.value * 4
            )
        busy = sum(ticks[i] + ticks[i + 1] + ticks[i + 3] for i in range(0, len(ticks), 4))
        return busy, sum(ticks), count.value

    def usage(self, pid: int) -> Optional[Tuple[float, int, int, int]]:
        """CPU seconds, footprint, lifetime peak footprint and resident size of *pid*."""
        info = _RusageInfoV4()
        if self.lib.proc_pid_rusage(pid, 4, ctypes.byref(info)) != 0:
            return None
        cpu = (info.ri_user_time + info.ri_system_time) * self.tick_seconds
        return (
            cpu,
            info.ri_phys_footprint,
            info.ri_lifetime_max_phys_footprint,
            info.ri_resident_size,
        )

    def group(self, pgid: int) -> List[int]:
        found = self.lib.proc_listpgrppids(pgid, self.pids, ctypes.sizeof(self.pids))
        return [self.pids[i] for i in range(max(0, found)) if self.pids[i] > 0]


_MAC: Optional[_Mac] = None


def _mac() -> Optional[_Mac]:
    global _MAC
    if MACOS and _MAC is None:
        try:
            _MAC = _Mac()
        except (OSError, AttributeError, ValueError):
            return None
    return _MAC


def parse_proc_stat(text: str) -> Tuple[int, int]:
    """Busy and total jiffies of the ``cpu`` line of ``/proc/stat`` (iowait counts as idle).

    The columns are user, nice, system, idle, iowait, irq, softirq, steal, then guest and
    guest_nice, which user and nice already include (proc_stat(5)).
    """
    for line in text.splitlines():
        if line.startswith("cpu "):
            values = [int(v) for v in line.split()[1:]][:8]
            values += [0] * (8 - len(values))
            idle = values[3] + values[4]
            return sum(values) - idle, sum(values)
    raise ValueError("/proc/stat has no cpu line")


def cpu_ticks() -> Optional[Tuple[float, float, int]]:
    """Busy and total CPU ticks of the whole machine, and its CPU count; ``None`` if unknown."""
    mac = _mac()
    if mac is not None:
        busy, total, cpus = mac.cpu_ticks()
        return float(busy), float(total), cpus
    if LINUX:
        text = _read(Path("/proc/stat"))
        if text is not None:
            busy, total = parse_proc_stat(text)
            return float(busy), float(total), os.cpu_count() or 1
    return None


def idle_between(before: Tuple[float, float, int], after: Tuple[float, float, int]) -> Optional[float]:  # fmt: skip
    """The idle share, in percent, between two :func:`cpu_ticks` readings; ``None`` if no tick passed."""
    mask = float(1 << 32) if MACOS else 0.0  # Mach ticks are 32-bit counters
    busy, total = after[0] - before[0], after[1] - before[1]
    if mask and (busy < 0 or total < 0):
        busy, total = busy % mask, total % mask
    return None if total <= 0 else round(100.0 * (1.0 - busy / total), 2)


def idle_share(interval: float) -> Optional[float]:
    """The machine's idle share, in percent, over the next *interval* seconds."""
    before = cpu_ticks()
    if before is None:
        try:
            load = os.getloadavg()[0]
        except OSError:
            return None
        time.sleep(interval)
        return round(max(0.0, 100.0 * (1.0 - load / (os.cpu_count() or 1))), 2)
    time.sleep(interval)
    after = cpu_ticks()
    return None if after is None else idle_between(before, after)


@dataclass
class IdleGate:
    """Waits for an idle machine before a measurement: *samples* readings in a row at *threshold*.

    By default at least 85 % idle on three 2-second samples, read from the CPU ticks. A
    *threshold* of 0 turns the gate off.
    """

    threshold: float = 85.0
    samples: int = 3
    interval: float = 2.0
    max_wait: float = 3600.0
    log: List[Dict[str, Any]] = field(default_factory=list)

    def wait(self, label: str) -> Dict[str, Any]:
        started = time.time()
        seen: List[Optional[float]] = []
        run = 0
        while True:
            if self.threshold <= 0:  # the gate is off: nothing to wait for or to read
                ok = True
                seen.append(None)
                break
            share = idle_share(self.interval)
            seen.append(share)
            run = run + 1 if share is not None and share >= self.threshold else 0
            if run >= self.samples:
                ok = True
                break
            if time.time() - started > self.max_wait:
                ok = False
                break
        entry = {
            "label": label,
            "ok": ok,
            "threshold": self.threshold,
            "waited_s": round(time.time() - started, 1),
            "last_idle": seen[-1],
            "readings": len(seen),
        }
        self.log.append(entry)
        return entry


# -- the processes of a run --------------------------------------------------------------------


@dataclass
class ProcessUse:
    """What one process of a run was seen to use."""

    cpu: float = 0.0
    footprint_peak: int = 0  # macOS: lifetime peak footprint; Linux: the largest PSS seen
    rss_peak: int = 0


def _linux_stat(pid: int) -> Optional[Tuple[int, float, int]]:
    """Process group, CPU seconds and resident bytes of *pid* from ``/proc/<pid>/stat``."""
    text = _read(Path(f"/proc/{pid}/stat"))
    if text is None:
        return None
    rest = text[text.rfind(")") + 2 :].split()
    ticks = os.sysconf("SC_CLK_TCK")
    page = os.sysconf("SC_PAGE_SIZE")
    return int(rest[2]), (int(rest[11]) + int(rest[12])) / ticks, int(rest[21]) * page


_PSS = re.compile(r"^Pss:\s+(\d+) kB", re.MULTILINE)


def parse_pss(text: str) -> Optional[int]:
    """PSS bytes from the text of ``/proc/<pid>/smaps_rollup``."""
    match = _PSS.search(text)
    return int(match.group(1)) * 1024 if match else None


def _linux_children(pid: int) -> List[int]:
    found: List[int] = []
    for task in Path(f"/proc/{pid}/task").glob("*/children"):
        text = _read(task)
        if text:
            found.extend(int(p) for p in text.split())
    return found


def _linux_all_pids() -> List[int]:
    return [int(p.name) for p in Path("/proc").iterdir() if p.name.isdigit()]


def ps_seconds(text: str) -> float:
    """``ps`` CPU time, ``[[dd-]hh:]mm:ss[.cc]``, as seconds."""
    days, _, clock = text.rpartition("-")
    total = 0.0
    for part in clock.split(":"):
        total = total * 60 + float(part)
    return total + (float(days) * 86400 if days else 0.0)


def sampler_method() -> str:
    """How :class:`GroupSampler` finds and reads processes on this platform."""
    return "libproc" if _mac() is not None else ("proc" if LINUX else "ps")


class GroupSampler(threading.Thread):
    """Samples every process of the child's process group while the child runs.

    The engine's workers come from a forkserver, so they are not children of the process the
    harness waits for and ``wait4`` never reports them. They share its process group, which
    this sampler reads every *interval* seconds, keeping per process the largest CPU time and
    memory it saw, and the largest sum of the footprints (PSS on Linux) alive at one time.
    A process's last *interval* before it exits can be missed; a probe run reads each worker's
    own figures exactly.
    """

    def __init__(self, pgid: int, interval: Optional[float] = None) -> None:
        super().__init__(daemon=True)
        self.pgid = pgid
        self.interval = interval if interval is not None else (0.05 if MACOS else 0.1)
        self.halt = threading.Event()
        self.seen: Dict[int, ProcessUse] = {}
        self.peak_of_sum = 0
        self.samples = 0
        self.errors = 0
        self.method = sampler_method()
        self._known: List[int] = [pgid]
        self._pss: Dict[int, Tuple[int, int]] = {}  # Linux: pid -> (PSS, resident bytes when read)

    def run(self) -> None:
        while True:
            try:
                self.sample()
            except Exception:  # noqa: BLE001  a sampler must never stop the run it watches
                self.errors += 1
            if self.halt.wait(self.interval):
                return

    def _note(self, pid: int, cpu: float, now_mem: int, peak_mem: int, rss: int) -> int:
        use = self.seen.setdefault(pid, ProcessUse())
        use.cpu = max(use.cpu, cpu)
        use.footprint_peak = max(use.footprint_peak, peak_mem)
        use.rss_peak = max(use.rss_peak, rss)
        return now_mem

    def sample(self) -> None:
        self.samples += 1
        mac = _mac()
        if mac is not None:
            total = self._sample_mac(mac)
        elif LINUX:
            total = self._sample_linux()
        else:
            total = self._sample_ps()
        self.peak_of_sum = max(self.peak_of_sum, total)

    def _sample_mac(self, mac: _Mac) -> int:
        total = 0
        for pid in mac.group(self.pgid):
            got = mac.usage(pid)
            if got is not None:
                total += self._note(pid, got[0], got[1], got[2], got[3])
        return total

    def _sample_linux(self) -> int:
        total = 0
        # The children files need CONFIG_PROC_CHILDREN; without them, every process is read.
        walk = Path(f"/proc/{self.pgid}/task/{self.pgid}/children").exists()
        queue = list(self._known) if walk else _linux_all_pids()
        alive: List[int] = []
        while queue:
            pid = queue.pop()
            stat = _linux_stat(pid)
            if stat is None or stat[0] != self.pgid or pid in alive:
                continue
            alive.append(pid)
            if walk:
                queue.extend(_linux_children(pid))
            pss = self._linux_pss(pid, stat[2])
            total += self._note(pid, stat[1], pss, pss, stat[2])
        self._known = alive or self._known
        return total

    def _linux_pss(self, pid: int, rss: int) -> int:
        """PSS of *pid*: read when first seen and when its resident size moved 5 %, else the last.

        ``smaps_rollup`` walks the page tables, so it is not read on every sample; the resident
        size from ``stat`` is cheap and tells when the footprint may have moved.
        """
        last = self._pss.get(pid)
        if last is None or abs(rss - last[1]) > last[1] * 0.05:
            pss = parse_pss(_read(Path(f"/proc/{pid}/smaps_rollup")) or "")
            if pss is None:
                return last[0] if last else 0
            last = self._pss[pid] = (pss, rss)
        return last[0]

    def _sample_ps(self) -> int:
        total = 0
        out = subprocess.run(
            ["ps", "-axo", "pid=,pgid=,rss=,time="], capture_output=True, text=True
        ).stdout
        for line in out.splitlines():
            f = line.split()
            if len(f) == 4 and int(f[1]) == self.pgid:
                rss = int(f[2]) * 1024
                total += self._note(int(f[0]), ps_seconds(f[3]), rss, rss, rss)
        return total

    def stop(self) -> None:
        self.halt.set()
        self.join(timeout=5)
