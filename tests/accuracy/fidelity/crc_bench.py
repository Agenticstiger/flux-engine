# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Bar 1 of the fidelity bench: SDNist on NIST CRC excerpts against the CRC's AIM rows.

The NIST Collaborative Research Cycle (CRC) archive holds three American
Community Survey excerpts (ma2019, tx2019, national2019) and, for each, the
deidentified data that AIM (SmartNoise) produced at epsilon 1, 5 and 10,
with SDNist's report of each. This bench runs the same excerpt through this
project's route, scores the result with the same SDNist, and compares it with
the AIM row scored by that same SDNist in the same job:

1. read the pinned archive members by HTTP range requests (the archive is
   about 710 MB; the bench reads a few megabytes of it). Every read must be
   answered 206 with a Content-Range that is the range asked for (a server that
   ignores ``Range`` is refused before its body is read) and no longer than the
   request; the archive's size must be the pinned ``archive.bytes``; each member's
   size in the zip must be its pinned ``bytes`` (checked before it is decompressed)
   and its sha256 its pin in ``crc_pins.json``; a member path may not leave the
   cache directory. A failed read is tried again up to ``ATTEMPTS`` times;
2. write a FLUID contract for the excerpt's columns (the archive's own
   "simple" feature set), the excerpt coarsened as stated under
   ``COARSE``, and the profile request ``fluxsim init --contract`` writes;
3. ``fluid profile --privacy-unit ... --rho ...`` releases a profile under
   differential privacy at each epsilon's rho (forge, ``data-product-forge[privacy]``);
4. ``fluxsim init --contract --profile`` then ``fluxsim run`` generate rows,
   which are written as a CSV in the excerpt's column order;
5. SDNist (its own virtual environment, a subprocess: no SDNist is imported
   here) scores that CSV and the archive's AIM CSV, and the bench reads the
   k-marginal score and the unique exact matches from each ``report.json``.

Every program the bench starts has a time limit (``default_timeout``: 25 minutes for a
release, 10 for SDNist and for the rest); one past it is killed, its output so far is
appended to ``bench.log`` and the run stops with an error. Each command's output is written
to the log as the command ends, whether it passed, failed or timed out, and a run that stops
partway still writes the rows it scored, and the error, to its table and JSON.

This module imports the standard library and nothing else, so it runs in any
Python. The engine, forge and SDNist are programs it starts by path.

From epsilon to rho. The release is stated in zero-concentrated DP (rho). A
rho-zCDP mechanism is (eps, delta)-DP for ``eps = rho + 2 sqrt(rho ln(1/delta))``
(Bun and Steinke 2016), and this solves it for rho::

    rho = (sqrt(eps + ln(1/delta)) - sqrt(ln(1/delta))) ** 2

at ``DELTA = 1e-9``, rounded down to ten decimals so the stated loss never
exceeds the target. The archive does not state a delta for its AIM rows, so
1e-9 is this bench's own convention. Forge refuses a rho above 1: a row whose
epsilon needs more is listed as outside the release range and not scored.

Clique selection. Forge chooses the cliques of a release with AIM by default. OpenDP's AIM
refused a table of this width at rho 0.27 and 0.98 (forge reports
``profile_release_selection_failed``), so above ``AIM_RHO_LIMIT`` the bench passes forge's
``--clique-method mst``, and it does the same when AIM is refused below it. The row says which
ran.

Pass criterion for a scored row: the k-marginal score is at least the AIM
row's less ``--margin`` points, and the unique exact matches share is at most
the AIM row's plus the tolerance of the route the release used (0.86 points for MST, a fallback
included, and 0.56 for AIM: the 0.5 point margin plus three measured spreads of that route's
noise, see docs/accuracy/FIDELITY-BENCH.md); ``--uem-margin`` sets one value for every cell
instead. The default margin, 75, is read from the first
measured rows, which sit 24 (epsilon 1), 58 (epsilon 5) and 62 (epsilon 10) points below the AIM
rows; it is a proposal to tighten as that gap closes, not a claim of parity. SDNist's k-marginal runs from 0 to
1000 (higher is better); a unique exact match is a generated record equal to
a target record that is unique in the target (lower is better).

The unique exact matches compare raw values: SDNist 2.4 passes its cleaned, unbinned frames to
``unique_exact_matches`` (``report/score/privacy.py`` line 23; ``metrics/unique_exact_matches.py``
line 10), and bins only for the k-marginal. The archive's AIM rows are not on this bench's coarse
grid (their ``AGEP`` takes 89 distinct values, their ``PINCP`` 100), so a generated record on
the grid can equal fewer raw target records than an AIM record can, which flatters the
generated side. The bench therefore also scores the unique exact matches itself on the grid:
the target, the AIM rows and the generated rows are all read at ``COARSE``, and that share (the
same definition as SDNist's) is the one the pass criterion uses; SDNist's own share is
reported beside it.

Known gaps. ``KNOWN_GAPS`` lists, by (excerpt, feature set, epsilon), the cells that miss the bar
today and why. A listed cell that fails is reported as ``KNOWN GAP`` with its size (k-marginal points below AIM, UEM points above it, or both) and
does not fail the run; a listed cell that passes fails the run ("known gap closed: remove the
entry"), so the list cannot go stale. The bar itself is never widened for a cell.

Weakened cell. After the first scored row the bench regenerates from the same
release with every clique removed, so the generator holds each column on its
own and no relation between two columns. That cell is marked
``caught`` when the bench reports FAIL for it, and FAIL when it does not, because then the
bench has no bar.

Sources and credit: SDNist (public domain, NIST), the NIST CRC Data and
Metrics Archive (https://doi.org/10.18434/MDS2-3024, NIST).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import http.client
import io
import json
import math
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass, replace
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

__all__ = [
    "COARSE",
    "DELTA",
    "EXCERPTS",
    "RHO_CEILING",
    "Case",
    "Excerpt",
    "RangeFile",
    "Release",
    "clique_summary",
    "eps_to_rho",
    "main",
    "render_markdown",
]

SCHEMA = "flux-fidelity-bench-crc/1"
PINS_PATH = Path(__file__).with_name("crc_pins.json")
DELTA = 1e-9
#: Forge refuses a release above this rho.
RHO_CEILING = Decimal(1)
#: The archive's feature set this bench scores, and the epsilons its AIM rows exist for.
FEATURE_SET = "simple"
ALL_EPSILONS = (1, 5, 10)
#: Numeric columns read at a coarser grid, as the lower edge of a bin: a column with
#: thousands of distinct values is a poor fit for a release over declared levels.
#: SDNist cuts the same columns into bins of its own before it scores them.
COARSE: Mapping[str, int] = {"AGEP": 5, "PINCP": 20000, "POVPIP": 25}
#: A value of a coarsened column that stays as it is.
NULL_TEXT = "N"
POVPIP_TOP = 501
#: The table's result for a listed cell that misses the bar: reported, and the run stays green.
KNOWN_GAP = "KNOWN GAP"
_GAP_REASON = "AIM clique selection fails in OpenDP 0.16.0 at this rho; the route falls back to MST"
#: Cells that miss the bar today, by (excerpt, feature set, epsilon), and why. Strict: a listed
#: cell that passes turns the run red until its entry is removed. The bar is never widened.
KNOWN_GAPS: Mapping[Tuple[str, str, int], str] = {
    ("national2019", FEATURE_SET, 5): _GAP_REASON,
    ("national2019", FEATURE_SET, 10): _GAP_REASON,
}
DEFAULT_MARGIN = 75
DEFAULT_UEM_MARGIN = 0.5
#: The spread of the unique exact matches share on the grid from one release to the next, in
#: points: the standard deviation of that share over repeated releases of one cell, by the route
#: that made the release (docs/accuracy/FIDELITY-BENCH.md, "Spread of the unique exact matches
#: share"). An MST release draws fresh noise each time, so the share moves by about this much with
#: nothing changed; AIM releases (epsilon 1) were measured at far less.
UEM_NOISE_SD_MST = 0.12
UEM_NOISE_SD_AIM = 0.02
#: How many of those spreads the gate allows above its margin.
UEM_NOISE_Z = 3.0
#: Highest share on the grid seen in the repeated draws of the MST cells (tx2019 and ma2019 at
#: epsilon 5 and 10), in percent. The MST tolerance must let every one of these pass.
WORST_MEASURED_UEM: Tuple[float, ...] = (0.62, 0.53, 0.54, 0.62)
#: The same for the AIM cells (ma2019, tx2019 and national2019 at epsilon 1).
WORST_MEASURED_UEM_AIM: Tuple[float, ...] = (0.01, 0.02, 0.31)
#: The share of the real rows the memorising self-test copies into the generated rows.
MEMORISED_SHARE = 0.02
ATTEMPTS = 3
#: Forge's default clique selection (AIM) is tried first only at or below this rho. OpenDP 0.16.0's
#: AIM released a table of this width at rho 0.0118 and refused it at rho 0.27 and 0.98, after
#: minutes of work, so a larger budget goes straight to MST.
AIM_RHO_LIMIT = Decimal("0.1")
#: Run by the SDNist environment's own Python to name the version that scored.
SDNIST_VERSION_PROGRAM = "import importlib.metadata as m; print(m.version('sdnist'))"


def uem_tolerance(
    margin: float = DEFAULT_UEM_MARGIN, sd: float = UEM_NOISE_SD_MST, z: float = UEM_NOISE_Z
) -> float:
    """The points above the AIM row that the unique exact matches share may sit: *margin* plus *z*
    spreads of *sd* points, to two decimals. The margin is what the route may truly exceed AIM by;
    the spread terms keep a single draw of the release's noise from turning the run red."""
    return round(margin + z * sd, 2)


UEM_TOLERANCE_MST = uem_tolerance(DEFAULT_UEM_MARGIN, UEM_NOISE_SD_MST)
UEM_TOLERANCE_AIM = uem_tolerance(DEFAULT_UEM_MARGIN, UEM_NOISE_SD_AIM)


def route_tolerance(cliques: str) -> float:
    """The tolerance for a release made by the route named by *cliques* (a ``Release.label``):
    AIM has its own measured spread; MST, a fallback to it included, has the larger one. A label
    the bench does not make is refused, so no cell is ever given the wider bar by accident."""
    if cliques == "AIM":
        return UEM_TOLERANCE_AIM
    if cliques in ("MST", FALLBACK_LABEL):
        return UEM_TOLERANCE_MST
    raise ValueError(f"no measured noise for the route {cliques!r}: AIM, MST or {FALLBACK_LABEL!r}")


def cell_uem_margin(override: Optional[float], cliques: str) -> float:
    """The points above the AIM row a cell may sit: an explicit ``--uem-margin`` for every cell,
    else the tolerance of the cell's route."""
    return route_tolerance(cliques) if override is None else override


@dataclass(frozen=True)
class Excerpt:
    """One CRC excerpt: its name, the archive directory names and SDNist's target name."""

    name: str
    directory: str
    short: str
    target: str


EXCERPTS: Mapping[str, Excerpt] = {
    "ma2019": Excerpt("ma2019", "massachusetts", "ma", "MA"),
    "tx2019": Excerpt("tx2019", "texas", "tx", "TX"),
    "national2019": Excerpt("national2019", "national", "national", "NATIONAL"),
}


@dataclass(frozen=True)
class Case:
    """One row of the scored table."""

    case: str
    n: int
    result: str  # pass, FAIL or outside the release range
    measured: str
    criterion: str
    #: The clique method that ran: AIM, MST, the fallback label, "none" or "-" (not released).
    cliques: str = "-"
    #: For a known gap, its size as text: the k-marginal points below the AIM row, the UEM points
    #: above it, or both.
    gap: Optional[str] = None

    @property
    def failed(self) -> bool:
        return self.result == "FAIL"

    def to_json(self) -> Dict[str, Any]:
        return {
            "case": self.case,
            "n": self.n,
            "result": self.result,
            "measured": self.measured,
            "criterion": self.criterion,
            "cliques": self.cliques,
            "gap": self.gap,
        }


@dataclass(frozen=True)
class Score:
    k_marginal: int
    uem_percent: float
    records: int
    #: The unique exact matches share on the bench's grid (``COARSE``), when it has been computed.
    grid_uem_percent: Optional[float] = None

    @property
    def uem(self) -> float:
        """The share the pass criterion uses: the grid share when known, else SDNist's own."""
        return self.uem_percent if self.grid_uem_percent is None else self.grid_uem_percent


# ---------------------------------------------------------------------------
# epsilon to rho
# ---------------------------------------------------------------------------


def eps_to_rho(epsilon: float, delta: float = DELTA) -> Decimal:
    """The largest ten-decimal rho whose zCDP guarantee implies (epsilon, delta)-DP."""
    if epsilon <= 0 or not 0 < delta < 1:
        raise ValueError("epsilon must be positive and delta in (0, 1)")
    log = math.log(1.0 / delta)
    rho = (math.sqrt(epsilon + log) - math.sqrt(log)) ** 2
    return Decimal(repr(rho)).quantize(Decimal("1e-10"), rounding=ROUND_FLOOR)


# ---------------------------------------------------------------------------
# the archive, by range reads
# ---------------------------------------------------------------------------


_CONTENT_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)")


class RangeFile(io.RawIOBase):
    """A read-only seekable file over an HTTP resource that honours ``Range``.

    Every read, and the first probe, is a ``Range`` request. What is checked on each answer:
    the status is 206 (a 200 means the server ignores ``Range`` and is refused before the body
    is read), the Content-Range names the first and last byte asked for, and the body is read
    up to one byte past the length asked for and refused if it is longer. A read that fails
    with ``OSError`` (an ``HTTPError`` included) or ``http.client.IncompleteRead``, or that
    comes back shorter than asked, is tried again up to ``ATTEMPTS`` times; after an
    ``HTTPError`` the next try starts from the original URL again, since a redirect to a signed
    address may have expired. The archive's total size is read from the probe's Content-Range
    and is ``size``.
    """

    def __init__(self, url: str, *, opener: Any = None) -> None:
        self._open = opener or urllib.request.urlopen
        self._origin = self._url = url
        self._pos = 0
        _, self.size = self._request(0, 0)

    def _request(self, first: int, last: int) -> Tuple[bytes, int]:
        """The bytes ``first`` to ``last`` and the resource's total size, checked."""
        wanted = last - first + 1
        for attempt in range(ATTEMPTS):
            try:
                request = urllib.request.Request(
                    self._url, headers={"Range": f"bytes={first}-{last}"}
                )
                with self._open(request, timeout=120) as response:
                    status = getattr(response, "status", None)
                    if status != 206:
                        raise RuntimeError(
                            f"{self._url} answered {status} to a range request, not 206: "
                            "the server does not honour Range"
                        )
                    match = _CONTENT_RANGE.fullmatch(response.headers.get("Content-Range") or "")
                    if match is None or (int(match[1]), int(match[2])) != (first, last):
                        raise RuntimeError(
                            f"Content-Range {response.headers.get('Content-Range')!r} is not "
                            f"bytes {first}-{last}"
                        )
                    data = response.read(wanted + 1)
                    resolved = response.geturl()
                if len(data) > wanted:
                    raise RuntimeError(f"{self._url} sent more than the {wanted} bytes asked for")
                if len(data) < wanted:
                    raise http.client.IncompleteRead(data, wanted - len(data))
                self._url = resolved
                return data, int(match[3])
            except (OSError, http.client.IncompleteRead) as error:
                if isinstance(error, urllib.error.HTTPError):
                    self._url = self._origin
                if attempt == ATTEMPTS - 1:
                    raise
                time.sleep(2 * (attempt + 1))
        raise AssertionError("unreachable")

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = 0) -> int:
        if whence == 0:
            self._pos = offset
        elif whence == 1:
            self._pos += offset
        else:
            self._pos = self.size + offset
        return self._pos

    def readinto(self, buffer: Any) -> int:
        wanted = len(buffer)
        if wanted == 0 or self._pos >= self.size:
            return 0
        last = min(self._pos + wanted, self.size) - 1
        data, total = self._request(self._pos, last)
        if total != self.size:
            raise RuntimeError(f"the resource is now {total} bytes, not the {self.size} first read")
        buffer[: len(data)] = data
        self._pos += len(data)
        return len(data)


def load_pins(path: Path = PINS_PATH) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def member_names(excerpt: Excerpt) -> List[str]:
    """The archive members (below its root directory) one excerpt's bench reads."""
    names = [
        "diverse_communities_data_excerpts/config.json",
        "diverse_communities_data_excerpts/data_dictionary.json",
        "diverse_communities_data_excerpts/mappings.json",
        "diverse_communities_data_excerpts/version.json",
        f"diverse_communities_data_excerpts/{excerpt.directory}/{excerpt.name}.csv",
        f"diverse_communities_data_excerpts/{excerpt.directory}/{excerpt.name}.json",
    ]
    for epsilon in ALL_EPSILONS:
        stem = f"deid_data/smartnoise_aim/{excerpt.short}/aim_e_{epsilon}_{FEATURE_SET}"
        names += [
            f"{stem}.csv",
            f"{stem}.json",
            f"deid_data/smartnoise_aim/{excerpt.short}/r_aim_e_{epsilon}_{FEATURE_SET}/report.json",
        ]
    return names


def fetch_members(
    names: Sequence[str],
    cache: Path,
    pins: Mapping[str, Any],
    *,
    opener: Any = None,
) -> None:
    """Read each member of the pinned archive into *cache*, checking its sizes and sha256.

    The archive's size must be the pinned ``archive.bytes``, each member's size in the zip its
    pinned ``bytes`` (checked before the member is decompressed) and its sha256 the pinned one,
    and no member may be written outside *cache*.
    """
    missing = [name for name in names if name not in pins["members"]]
    if missing:
        raise RuntimeError(f"no pin for {missing[0]}; refresh crc_pins.json")
    targets = {name: _member_path(cache, name) for name in names}
    pending = [name for name in names if not _cached(targets[name], pins["members"][name])]
    if not pending:
        return
    root = pins["archive"]["root"]
    remote = RangeFile(pins["archive"]["url"], opener=opener)
    if remote.size != pins["archive"]["bytes"]:
        raise RuntimeError(
            f"the archive is {remote.size} bytes, not the pinned {pins['archive']['bytes']}"
        )
    archive = zipfile.ZipFile(io.BufferedReader(remote, buffer_size=1 << 16))
    for name in pending:
        pin = pins["members"][name]
        try:
            info = archive.getinfo(f"{root}/{name}")
        except KeyError:
            raise RuntimeError(f"{name} is not in the archive") from None
        if info.file_size != pin["bytes"]:
            raise RuntimeError(f"{name}: {info.file_size} bytes, not the pinned {pin['bytes']}")
        data = archive.read(info)
        digest = hashlib.sha256(data).hexdigest()
        if digest != pin["sha256"]:
            raise RuntimeError(f"{name}: sha256 {digest} is not the pinned {pin['sha256']}")
        targets[name].parent.mkdir(parents=True, exist_ok=True)
        targets[name].write_bytes(data)


def _member_path(cache: Path, name: str) -> Path:
    """``cache / name``, refused when it resolves to somewhere outside *cache*."""
    target = (cache / name).resolve()
    if not target.is_relative_to(cache.resolve()):
        raise RuntimeError(f"{name} resolves outside the cache directory")
    return target


def _cached(path: Path, pin: Mapping[str, Any]) -> bool:
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == pin["sha256"]


def refresh_pins(excerpts: Sequence[Excerpt], url: str, root: str) -> Dict[str, Any]:
    """Pins for the members of *excerpts*, read from the archive at *url*: print and review."""
    archive = zipfile.ZipFile(io.BufferedReader(RangeFile(url), buffer_size=1 << 16))
    members: Dict[str, Any] = {}
    for excerpt in excerpts:
        for name in member_names(excerpt):
            data = archive.read(f"{root}/{name}")
            members[name] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
    size = RangeFile(url).size
    return {"archive": {"url": url, "bytes": size, "root": root}, "members": members}


# ---------------------------------------------------------------------------
# the data and the contract
# ---------------------------------------------------------------------------


def features_of(cache: Path, excerpt: Excerpt) -> List[str]:
    """The archive's own feature list for the "simple" set, in its column order."""
    label = json.loads(
        (cache / f"deid_data/smartnoise_aim/{excerpt.short}/aim_e_1_{FEATURE_SET}.json").read_text(
            encoding="utf-8"
        )
    )["labels"]["features list"]
    return [name.strip() for name in label.split(",")]


def coarsen(column: str, value: str) -> str:
    """One value of one column at the bench's grid (``COARSE``); other columns are unchanged."""
    step = COARSE.get(column)
    if step is None or value == NULL_TEXT:
        return value
    if column == "POVPIP" and int(value) >= POVPIP_TOP:
        return str(POVPIP_TOP)
    return str(int(float(value)) // step * step)


def _level_key(text: str) -> Tuple[int, float, str]:
    try:
        return (1, float(text), text)
    except ValueError:
        return (0, 0.0, text)


def read_excerpt(path: Path, features: Sequence[str]) -> List[Dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return [
            {column: coarsen(column, row[column]) for column in features}
            for row in csv.DictReader(handle)
        ]


def levels_of(rows: Sequence[Mapping[str, str]], features: Sequence[str]) -> Dict[str, List[str]]:
    return {column: sorted({row[column] for row in rows}, key=_level_key) for column in features}


def _quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def contract_text(excerpt: Excerpt, levels: Mapping[str, Sequence[str]], source: str) -> str:
    """A FLUID contract whose columns are the excerpt's, each over the levels the rows hold."""
    lines = [
        'fluidVersion: "0.7.7"',
        "kind: DataProduct",
        f"id: bench.{excerpt.name}",
        f"name: {excerpt.name}",
        "metadata:",
        "  owner:",
        "    team: bench-team",
        "exposes:",
        f"  - exposeId: {excerpt.name}",
        "    kind: table",
        f"    binding: {{ platform: local, format: csv, location: {{ path: ./{source} }} }}",
        "    contract:",
        "      schema:",
    ]
    for column, values in levels.items():
        enum = ",".join(_quote(value) for value in values)
        lines.append(f'        - {{ name: {column}, type: "enum({enum})", required: true }}')
    return "\n".join(lines) + "\n"


def write_csv(path: Path, header: Sequence[str], rows: Sequence[Sequence[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)


# ---------------------------------------------------------------------------
# the programs the bench starts
# ---------------------------------------------------------------------------


class CommandFailed(RuntimeError):
    """A program the bench started exited non-zero; ``output`` is everything it printed."""

    def __init__(self, message: str, output: str) -> None:
        super().__init__(message)
        self.output = output


RELEASE_TIMEOUT_SECONDS = 25 * 60
OTHER_TIMEOUT_SECONDS = 10 * 60


def default_timeout(label: str) -> float:
    """The time limit of a command by its label: a release 25 minutes, SDNist and the rest 10."""
    return RELEASE_TIMEOUT_SECONDS if label.startswith("release") else OTHER_TIMEOUT_SECONDS


def _append_log(log: Path, command: Sequence[str], output: str, note: str = "") -> None:
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as handle:
        handle.write(f"$ {' '.join(command)}\n{output}{note}\n")


def run(
    command: Sequence[str],
    cwd: Path,
    log: Path,
    *,
    label: str,
    timeout: Optional[float] = None,
) -> "subprocess.CompletedProcess[str]":
    """Run a program, append its output to *log* as it ends (pass, fail or timeout), and raise
    ``CommandFailed`` for a non-zero exit or for a run past *timeout* (default by ``label``),
    which is killed, process group included."""
    limit = default_timeout(label) if timeout is None else timeout
    started = time.monotonic()
    process = subprocess.Popen(
        command,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            process.kill()
        stdout, stderr = process.communicate()
        output = (stdout or "") + (stderr or "")
        _append_log(log, command, output, f"[killed after {limit:g}s]\n")
        print(f"{label}: timed out after {limit:g}s", file=sys.stderr)
        raise CommandFailed(
            f"{label} timed out after {limit:g}s: {output[-800:]}", output
        ) from None
    except BaseException:
        process.kill()
        process.communicate()
        raise
    output = stdout + stderr
    _append_log(log, command, output)
    print(f"{label}: {time.monotonic() - started:.1f}s", file=sys.stderr)
    if process.returncode != 0:
        raise CommandFailed(f"{label} exited {process.returncode}: {output[-800:]}", output)
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def sdnist_score(
    python: str, csv_path: Path, target: str, data_root: Path, workdir: Path, log: Path
) -> Score:
    """Score a CSV with SDNist's report CLI and read its ``report.json``."""
    shutil.rmtree(workdir, ignore_errors=True)
    workdir.mkdir(parents=True)
    run(
        [python, "-m", "sdnist.report", str(csv_path), target, "--data-root", str(data_root)],
        workdir,
        log,
        label=f"sdnist {csv_path.name}",
    )
    reports = sorted(workdir.glob("reports/*/report.json"))
    if len(reports) != 1:
        raise RuntimeError(f"sdnist wrote {len(reports)} reports under {workdir}")
    return read_report(reports[0])


def read_report(path: Path) -> Score:
    report = json.loads(path.read_text(encoding="utf-8"))
    matches = report["unique_exact_matches"]
    return Score(
        int(report["k_marginal"]["k_marginal_synopsys"]["k_marginal_score"]),
        float(matches["percent records matched in target data"]),
        (
            int(report["data_description"]["deid"]["records"])
            if "records" in report.get("data_description", {}).get("deid", {})
            else 0
        ),
    )


def tool_version(command: Sequence[str]) -> str:
    """The last line a version command prints; an empty output is an error, never an IndexError."""
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return "unknown"
    lines = (result.stdout or result.stderr).strip().splitlines()
    if not lines:
        raise RuntimeError(f"`{' '.join(command)}` printed no version")
    return lines[-1]


def export_rows(run_dir: Path, excerpt: Excerpt, features: Sequence[str], target: Path) -> int:
    """Write the run's rows as a CSV with the excerpt's columns, in the contract's order."""
    rows = [
        json.loads(line)
        for line in (run_dir / "emits" / f"{excerpt.name}.ndjson")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    write_csv(target, features, rows)
    return len(rows)


def strip_cliques(profile: Path, target: Path, expose: str) -> None:
    """The profile with every clique removed: the weakened setting of the bench's self-test."""
    document = json.loads(profile.read_text(encoding="utf-8"))
    table = document["tables"][expose]
    table.pop("cliques", None)
    table.pop("cliqueSelection", None)
    target.write_text(json.dumps(document, sort_keys=True), encoding="utf-8")


# ---------------------------------------------------------------------------
# the bench
# ---------------------------------------------------------------------------


def unique_exact_match_percent(
    target: Sequence[Mapping[str, str]],
    synthetic: Sequence[Mapping[str, str]],
    features: Sequence[str],
) -> float:
    """SDNist's unique exact matches share, over rows already read at the bench's grid.

    The share of the target's records that are unique in the target (the whole record) and equal
    a record of *synthetic* (``metrics/unique_exact_matches.py`` in SDNist 2.4), in percent, to two
    decimals.
    """
    counts: Dict[Tuple[str, ...], int] = {}
    for row in target:
        key = tuple(row[column] for column in features)
        counts[key] = counts.get(key, 0) + 1
    unique = {key for key, count in counts.items() if count == 1}
    if not unique:
        return 0.0
    seen = {tuple(row[column] for column in features) for row in synthetic}
    return round(len(unique & seen) / len(unique) * 100, 2)


def grid_score(
    score: Score,
    csv_path: Path,
    features: Sequence[str],
    target: Sequence[Mapping[str, str]],
) -> Score:
    """*score* with the unique exact matches share on the bench's grid, of the CSV at *csv_path*."""
    rows = read_excerpt(csv_path, features)
    return replace(score, grid_uem_percent=unique_exact_match_percent(target, rows, features))


def memorised_rows(
    real: Sequence[Mapping[str, str]],
    generated: Sequence[Mapping[str, str]],
    share: float,
    seed: int = 0,
) -> List[Mapping[str, str]]:
    """*generated* with *share* of its rows replaced by rows drawn from *real*: a route that
    memorises. The draw is seeded, so the same inputs give the same rows."""
    count = min(len(generated), len(real), round(share * len(generated)))
    chosen = random.Random(seed).sample(range(len(real)), count)
    mixed = list(generated)
    for offset, index in enumerate(chosen):
        mixed[len(mixed) - count + offset] = real[index]
    return mixed


def memorising_case(
    name: str,
    rows: Sequence[Mapping[str, str]],
    generated: Sequence[Mapping[str, str]],
    features: Sequence[str],
    aim: Score,
    criterion: str,
    *,
    margin: int,
    uem_margin: float,
    share: float = MEMORISED_SHARE,
) -> Case:
    """The self-test row for a route that copies *share* of the real rows: the gate must fail it.

    Only the unique exact matches share can catch it, so the k-marginal is held at the AIM row's.
    """
    leaked = unique_exact_match_percent(rows, memorised_rows(rows, generated, share), features)
    score = Score(aim.k_marginal, leaked, len(generated), leaked)
    caught = not _verdict(score, aim, margin, uem_margin)
    return Case(
        f"{name} memorising ({share:.0%} of the real rows copied)",
        len(generated),
        CAUGHT if caught else "FAIL",
        f"UEM on the grid={leaked:.2f}% (AIM {aim.uem:.2f}%)",
        "the bench must report FAIL for this cell: " + criterion,
        "none",
    )


def _verdict(measured: Score, aim: Score, margin: int, uem_margin: float) -> bool:
    return measured.k_marginal >= aim.k_marginal - margin and measured.uem <= aim.uem + uem_margin


def _describe(measured: Score, aim: Score, archived: Optional[Score]) -> str:
    text = (
        f"k-marginal={measured.k_marginal} (AIM {aim.k_marginal}), "
        f"UEM={measured.uem_percent:.2f}% (AIM {aim.uem_percent:.2f}%)"
    )
    if measured.grid_uem_percent is not None and aim.grid_uem_percent is not None:
        text += (
            f", UEM on the grid={measured.grid_uem_percent:.2f}% "
            f"(AIM {aim.grid_uem_percent:.2f}%)"
        )
    if archived is not None and archived.k_marginal != aim.k_marginal:
        text += f", archive's own report {archived.k_marginal}"
    return text


def judge_cell(
    excerpt: str,
    epsilon: int,
    name: str,
    n: int,
    measured: Score,
    aim: Score,
    archived: Optional[Score],
    criterion: str,
    cliques: str,
    *,
    margin: int,
    uem_margin: float,
) -> Case:
    """The case for one scored cell, with ``KNOWN_GAPS`` applied.

    An unlisted cell is ``pass`` or ``FAIL``. A listed cell that fails the bar is a ``KNOWN GAP``
    with its size in k-marginal points below AIM, UEM points above AIM, or both, by what it
    misses; a listed cell that passes is a ``FAIL`` that says the entry
    is to be removed.
    """
    ok = _verdict(measured, aim, margin, uem_margin)
    text = _describe(measured, aim, archived)
    reason = KNOWN_GAPS.get((excerpt, FEATURE_SET, epsilon))
    if reason is None:
        return Case(name, n, "pass" if ok else "FAIL", text, criterion, cliques)
    if ok:
        return Case(
            name, n, "FAIL", f"known gap closed: remove the entry ({text})", criterion, cliques
        )
    parts = []
    if measured.k_marginal < aim.k_marginal - margin:
        parts.append(f"{aim.k_marginal - measured.k_marginal} points below AIM")
    if measured.uem > aim.uem + uem_margin:
        parts.append(f"{measured.uem - aim.uem:.1f} points above AIM on UEM")
    gap = "; ".join(parts)
    return Case(name, n, KNOWN_GAP, f"{reason}; {gap} ({text})", criterion, cliques, gap)


def known_gap_summary(cases: Sequence[Case]) -> str:
    """One line naming each known gap and its size in points; empty when there is none."""
    gaps = [case for case in cases if case.result == KNOWN_GAP]
    if not gaps:
        return ""
    listed = ", ".join(f"{case.case}: {case.gap}" for case in gaps)
    return f"known gaps: {len(gaps)} ({listed})"


def clique_summary(cases: Sequence[Case]) -> str:
    """One line: how many releases used AIM, how many MST, and how many MST ran after AIM refused."""
    aim = sum(case.cliques == "AIM" for case in cases)
    fallback = sum(case.cliques == FALLBACK_LABEL for case in cases)
    mst = sum(case.cliques == "MST" for case in cases) + fallback
    return f"cliques: {aim} AIM, {mst} MST (fallback after refusal: {fallback})"


def render_markdown(
    title: str, cases: Sequence[Case], notes: Sequence[str] = (), error: Optional[str] = None
) -> str:
    scored = [case for case in cases if case.result != "outside the release range"]
    failed = error is not None or any(case.failed for case in scored)
    lines = [f"## {title}", "", f"Verdict: **{'FAILED' if failed else 'passed'}**.", ""]
    if error is not None:
        lines += [f"The run stopped before it finished: {error}", ""]
    lines += [clique_summary(cases), ""]
    if known_gap_summary(cases):
        lines += [known_gap_summary(cases), ""]
    for note in notes:
        lines += [note, ""]
    lines += ["| Case | n | Cliques | Result | Measured | Criterion |", "|---|---|---|---|---|---|"]
    for case in cases:
        lines.append(
            f"| {case.case} | {case.n:,} | {case.cliques} | {case.result} | "
            f"{case.measured} | {case.criterion} |"
        )
    return "\n".join(lines) + "\n"


SELECTION_REFUSED = "profile_release_selection_failed"


#: The table's result for a weakened cell the bench failed, as it must.
CAUGHT = "caught"

#: The table's label for a release made by MST because AIM refused it: never silent.
FALLBACK_LABEL = "MST (after AIM refusal)"


@dataclass(frozen=True)
class Release:
    """The clique method a release used, and whether MST ran only because AIM refused."""

    method: str  # "aim" or "mst"
    fallback: bool = False

    @property
    def label(self) -> str:
        if self.fallback:
            return FALLBACK_LABEL
        return self.method.upper()


def release_profile(
    options: argparse.Namespace,
    excerpt: Excerpt,
    work: Path,
    log: Path,
    contract: str,
    source: str,
    request: str,
    release: str,
    rho: Decimal,
) -> Release:
    """Release a profile at *rho*; the clique method used is returned.

    Forge chooses the cliques with AIM unless told otherwise. Up to ``AIM_RHO_LIMIT`` the bench
    lets it; above, and when AIM is refused (forge reports ``profile_release_selection_failed``),
    it passes ``--clique-method mst``, which the same release step offers. The table says which ran,
    and an MST release that followed an AIM refusal is marked as such.
    """
    base = [
        options.forge,
        "profile",
        contract,
        "--source",
        source,
        "--request",
        request,
        "--privacy-unit",
        excerpt.name,
        "--rho",
        format(rho, "f"),
        "--release-record",
        f"{release}/record.json",
        "--out",
        f"{release}/profile.json",
    ]
    for method in ("aim", "mst") if rho <= AIM_RHO_LIMIT else ("mst",):
        for stale in ("record.json", "profile.json"):
            (work / release / stale).unlink(missing_ok=True)
        command = base + (["--clique-method", method] if method != "aim" else [])
        try:
            run(command, work, log, label=f"release {release} ({method})")
            return Release(method, fallback=method == "mst" and rho <= AIM_RHO_LIMIT)
        except RuntimeError as error:
            printed = getattr(error, "output", str(error))
            if method == "mst" or SELECTION_REFUSED not in printed:
                raise
    raise AssertionError("unreachable")


def bench(options: argparse.Namespace) -> int:
    excerpt = EXCERPTS[options.excerpt]
    cases: List[Case] = []
    timings: Dict[str, float] = {}
    versions: List[str] = []
    features: List[str] = []
    failure: Optional[str] = None
    try:
        _prepare_and_score(options, excerpt, cases, timings, versions, features)
    except BaseException as error:
        failure = " ".join(str(error).split())[:800] or type(error).__name__
        raise
    finally:
        # The rows scored before a failure, and the failure, are still a result.
        _write_artifacts(options, excerpt, features, cases, timings, versions, failure)
    return 1 if any(case.failed for case in cases) else 0


def _prepare_and_score(
    options: argparse.Namespace,
    excerpt: Excerpt,
    cases: List[Case],
    timings: Dict[str, float],
    versions: List[str],
    features: List[str],
) -> None:
    pins = load_pins()
    work = options.workdir.resolve()
    cache = work / "cache"
    log = work / "bench.log"
    work.mkdir(parents=True, exist_ok=True)
    versions.append(
        f"Epsilon to rho at delta {DELTA:g}; forge {tool_version([options.forge, '--version'])}; "
        f"SDNist {tool_version([options.sdnist_python, '-c', SDNIST_VERSION_PROGRAM])}."
    )
    fetch_members(member_names(excerpt), cache, pins)
    data_root = cache / "diverse_communities_data_excerpts"
    features.extend(features_of(cache, excerpt))
    rows = read_excerpt(data_root / excerpt.directory / f"{excerpt.name}.csv", features)
    levels = levels_of(rows, features)
    source = f"{excerpt.name}.csv"
    write_csv(work / source, features, [[row[column] for column in features] for row in rows])
    (work / f"{excerpt.name}.fluid.yaml").write_text(
        contract_text(excerpt, levels, source), encoding="utf-8"
    )
    contract = f"{excerpt.name}.fluid.yaml"
    request = f"{excerpt.name}-bundle.profile-request.yml"
    shutil.rmtree(work / f"{excerpt.name}-bundle", ignore_errors=True)
    (work / request).unlink(missing_ok=True)
    run(
        [options.fluxsim, "init", f"{excerpt.name}-bundle", "--contract", contract],
        work,
        log,
        label="request",
    )
    _score_cases(
        options,
        excerpt,
        features,
        rows,
        work,
        log,
        data_root,
        contract,
        source,
        request,
        cases,
        timings,
    )


def _score_cases(
    options: argparse.Namespace,
    excerpt: Excerpt,
    features: Sequence[str],
    rows: Sequence[Mapping[str, str]],
    work: Path,
    log: Path,
    data_root: Path,
    contract: str,
    source: str,
    request: str,
    cases: List[Case],
    timings: Dict[str, float],
) -> None:
    """Score each epsilon in turn, appending a case to *cases* as soon as it is scored."""
    weakened_done = False
    for epsilon in options.eps:
        rho = eps_to_rho(epsilon)
        name = f"{excerpt.name} {FEATURE_SET} eps={epsilon}"
        archive_stem = f"deid_data/smartnoise_aim/{excerpt.short}/aim_e_{epsilon}_{FEATURE_SET}"
        archive_csv = data_root.parent / f"{archive_stem}.csv"
        archived = read_report(
            data_root.parent
            / f"deid_data/smartnoise_aim/{excerpt.short}/r_aim_e_{epsilon}_{FEATURE_SET}/report.json"
        )
        override = options.uem_margin

        def criterion_for(uem: str) -> str:
            return f"k-marginal >= AIM - {options.margin}, UEM on the grid <= AIM + {uem} points"

        criterion = criterion_for(
            str(override)
            if override is not None
            else f"{UEM_TOLERANCE_AIM} (AIM) or {UEM_TOLERANCE_MST} (MST)"
        )
        if rho > RHO_CEILING:
            cases.append(
                Case(
                    name,
                    0,
                    "outside the release range",
                    f"needs rho={rho} above {RHO_CEILING}",
                    criterion,
                )
            )
            continue
        started = time.monotonic()
        aim = grid_score(
            sdnist_score(
                options.sdnist_python,
                archive_csv,
                excerpt.target,
                data_root,
                work / f"sdnist-aim-{epsilon}",
                log,
            ),
            archive_csv,
            features,
            rows,
        )
        timings[f"aim-eps{epsilon}-sdnist"] = time.monotonic() - started
        release = f"eps{epsilon}"
        (work / release).mkdir(exist_ok=True)
        started = time.monotonic()
        released = release_profile(
            options, excerpt, work, log, contract, source, request, release, rho
        )
        timings[f"release-eps{epsilon}"] = time.monotonic() - started
        uem_margin = cell_uem_margin(override, released.label)
        criterion = criterion_for(str(uem_margin))
        generated = _generate(
            options, excerpt, features, work, log, release, f"{release}/profile.json", "generated"
        )
        timings[f"generate-eps{epsilon}"] = generated[2]
        measured = grid_score(
            sdnist_score(
                options.sdnist_python,
                generated[0],
                excerpt.target,
                data_root,
                work / f"sdnist-{release}",
                log,
            ),
            generated[0],
            features,
            rows,
        )
        cases.append(
            judge_cell(
                excerpt.name,
                epsilon,
                name,
                generated[1],
                measured,
                aim,
                archived,
                criterion,
                released.label,
                margin=options.margin,
                uem_margin=uem_margin,
            )
        )
        if not weakened_done:
            weakened_done = True
            strip_cliques(
                work / f"{release}/profile.json",
                work / f"{release}/profile-weakened.json",
                excerpt.name,
            )
            weak = _generate(
                options,
                excerpt,
                features,
                work,
                log,
                release,
                f"{release}/profile-weakened.json",
                "weakened",
            )
            weak_score = grid_score(
                sdnist_score(
                    options.sdnist_python,
                    weak[0],
                    excerpt.target,
                    data_root,
                    work / f"sdnist-{release}-weakened",
                    log,
                ),
                weak[0],
                features,
                rows,
            )
            caught = not _verdict(weak_score, aim, options.margin, uem_margin)
            cases.append(
                Case(
                    f"{name} weakened (cliques removed)",
                    weak[1],
                    CAUGHT if caught else "FAIL",
                    _describe(weak_score, aim, None),
                    "the bench must report FAIL for this cell: " + criterion,
                    "none",
                )
            )
            cases.append(
                memorising_case(
                    name,
                    rows,
                    read_excerpt(generated[0], features),
                    features,
                    aim,
                    criterion,
                    margin=options.margin,
                    uem_margin=uem_margin,
                )
            )


def _write_artifacts(
    options: argparse.Namespace,
    excerpt: Excerpt,
    features: Sequence[str],
    cases: Sequence[Case],
    timings: Mapping[str, float],
    versions: Sequence[str],
    failure: Optional[str],
) -> None:
    """Write the table and the JSON of the rows scored so far, with the error when the run stopped."""
    out = options.out
    out.mkdir(parents=True, exist_ok=True)
    notes = [
        f"Excerpt {excerpt.name}, the archive's {FEATURE_SET} feature set ({len(features)} columns), coarsened at {dict(COARSE)}.",
        *versions,
        "Data and reference rows: NIST CRC Data and Metrics Archive 1.3 (https://doi.org/10.18434/MDS2-3024). Scores: SDNist (NIST).",
    ]
    title = f"CRC bench: {excerpt.name}"
    table = render_markdown(title, cases, notes, failure)
    (out / f"crc-{excerpt.name}.md").write_text(table, encoding="utf-8")
    document = {
        "schema": SCHEMA,
        "excerpt": excerpt.name,
        "delta": DELTA,
        "margin": options.margin,
        "uemMargin": (
            options.uem_margin
            if options.uem_margin is not None
            else {"AIM": UEM_TOLERANCE_AIM, "MST": UEM_TOLERANCE_MST}
        ),
        "cliqueSummary": clique_summary(cases),
        "knownGapSummary": known_gap_summary(cases),
        "timingsSeconds": {key: round(value, 1) for key, value in timings.items()},
        "cases": [case.to_json() for case in cases],
        "error": failure,
    }
    (out / f"crc-{excerpt.name}.json").write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(table)


def _generate(
    options: argparse.Namespace,
    excerpt: Excerpt,
    features: Sequence[str],
    work: Path,
    log: Path,
    release: str,
    profile: str,
    tag: str,
) -> Tuple[Path, int, float]:
    started = time.monotonic()
    contract = f"{excerpt.name}.fluid.yaml"
    bundle, state = f"{release}/{tag}-bundle", f"{release}/{tag}-state"
    for stale in (work / bundle, work / state):
        shutil.rmtree(stale, ignore_errors=True)
    run(
        [options.fluxsim, "init", bundle, "--contract", contract, "--profile", profile],
        work,
        log,
        label=f"init {tag}",
    )
    run(
        [options.fluxsim, "run", bundle, "--profile", profile, "--state-dir", state],
        work,
        log,
        label=f"run {tag}",
    )
    runs = sorted((work / state / "runs").iterdir())
    if len(runs) != 1:
        raise RuntimeError(f"expected one run under {state}, found {len(runs)}")
    target = work / release / f"{tag}.csv"
    count = export_rows(runs[0], excerpt, features, target)
    return target, count, time.monotonic() - started


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--excerpt", choices=sorted(EXCERPTS), default="ma2019")
    parser.add_argument(
        "--eps", type=int, nargs="+", default=list(ALL_EPSILONS), choices=ALL_EPSILONS
    )
    parser.add_argument("--workdir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--fluxsim", default="fluxsim", help="the engine's CLI")
    parser.add_argument("--forge", default="fluid", help="forge's CLI, with the privacy extra")
    parser.add_argument(
        "--sdnist-python", default="python", help="the Python of the SDNist environment"
    )
    parser.add_argument("--margin", type=int, default=DEFAULT_MARGIN)
    parser.add_argument(
        "--uem-margin",
        type=float,
        default=None,
        help="points above the AIM row the unique exact matches share on the grid may sit, for "
        f"every cell (default: by route, {UEM_TOLERANCE_AIM} for AIM and {UEM_TOLERANCE_MST} for MST)",
    )
    parser.add_argument(
        "--refresh-pins", action="store_true", help="print pins read from the archive"
    )
    options = parser.parse_args(argv)
    if options.refresh_pins:
        pins = load_pins()
        fresh = refresh_pins(
            list(EXCERPTS.values()), pins["archive"]["url"], pins["archive"]["root"]
        )
        print(json.dumps(fresh, indent=2, sort_keys=True))
        return 0
    return bench(options)


if __name__ == "__main__":
    raise SystemExit(main())
