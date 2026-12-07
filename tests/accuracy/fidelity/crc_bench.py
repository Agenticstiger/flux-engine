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
   about 710 MB; the bench reads a few megabytes of it) and check each
   member against its sha256 in ``crc_pins.json``;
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
the AIM row's plus ``--uem-margin`` points. The default margin, 75, is read from the first
measured rows, which sit 24 (epsilon 1) to 61 (epsilon 10) points below the AIM rows; it is a
proposal to tighten as that gap closes, not a claim of parity. SDNist's k-marginal runs from 0 to
1000 (higher is better); a unique exact match is a generated record equal to
a target record that is unique in the target (lower is better).

Weakened cell. After the first scored row the bench regenerates from the same
release with every clique removed, so the generator holds each column on its
own and no relation between two columns. That cell passes when the bench
reports FAIL for it; if it does not fail, the bench has no bar.

Sources and credit: SDNist (public domain, NIST), the NIST CRC Data and
Metrics Archive (https://doi.org/10.18434/MDS2-3024, NIST).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from dataclasses import dataclass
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
DEFAULT_MARGIN = 75
DEFAULT_UEM_MARGIN = 0.5
ATTEMPTS = 3
#: Forge's default clique selection (AIM) is tried first only at or below this rho. OpenDP 0.16.0's
#: AIM released a table of this width at rho 0.0118 and refused it at rho 0.27 and 0.98, after
#: minutes of work, so a larger budget goes straight to MST.
AIM_RHO_LIMIT = Decimal("0.1")
#: Run by the SDNist environment's own Python to name the version that scored.
SDNIST_VERSION_PROGRAM = "import importlib.metadata as m; print(m.version('sdnist'))"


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
        }


@dataclass(frozen=True)
class Score:
    k_marginal: int
    uem_percent: float
    records: int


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


class RangeFile(io.RawIOBase):
    """A read-only seekable file over an HTTP resource that honours ``Range``."""

    def __init__(self, url: str, *, opener: Any = None) -> None:
        self._open = opener or urllib.request.urlopen
        self._pos = 0
        request = urllib.request.Request(url, headers={"Range": "bytes=0-0"})
        with self._open(request, timeout=60) as response:
            self.size = int(response.headers["Content-Range"].rsplit("/", 1)[1])
            self._url = response.geturl()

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
        request = urllib.request.Request(self._url, headers={"Range": f"bytes={self._pos}-{last}"})
        for attempt in range(ATTEMPTS):
            try:
                with self._open(request, timeout=120) as response:
                    data = response.read()
                break
            except OSError:
                if attempt == ATTEMPTS - 1:
                    raise
                time.sleep(2 * (attempt + 1))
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
    """Read each member of the pinned archive into *cache*, checking its sha256 and size."""
    missing = [name for name in names if name not in pins["members"]]
    if missing:
        raise RuntimeError(f"no pin for {missing[0]}; refresh crc_pins.json")
    pending = [name for name in names if not _cached(cache / name, pins["members"][name])]
    if not pending:
        return
    root = pins["archive"]["root"]
    archive = zipfile.ZipFile(
        io.BufferedReader(RangeFile(pins["archive"]["url"], opener=opener), buffer_size=1 << 16)
    )
    for name in pending:
        data = archive.read(f"{root}/{name}")
        pin = pins["members"][name]
        digest = hashlib.sha256(data).hexdigest()
        if digest != pin["sha256"]:
            raise RuntimeError(f"{name}: sha256 {digest} is not the pinned {pin['sha256']}")
        target = cache / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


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


def run(
    command: Sequence[str], cwd: Path, log: Path, *, label: str
) -> "subprocess.CompletedProcess[str]":
    started = time.monotonic()
    result = subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False)
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as handle:
        handle.write(f"$ {' '.join(command)}\n{result.stdout}{result.stderr}\n")
    print(f"{label}: {time.monotonic() - started:.1f}s", file=sys.stderr)
    if result.returncode != 0:
        tail = (result.stdout + result.stderr)[-800:]
        raise CommandFailed(
            f"{label} exited {result.returncode}: {tail}", result.stdout + result.stderr
        )
    return result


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
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    return (
        (result.stdout or result.stderr).strip().splitlines()[-1]
        if result.returncode == 0
        else "unknown"
    )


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


def _verdict(measured: Score, aim: Score, margin: int, uem_margin: float) -> bool:
    return (
        measured.k_marginal >= aim.k_marginal - margin
        and measured.uem_percent <= aim.uem_percent + uem_margin
    )


def _describe(measured: Score, aim: Score, archived: Optional[Score]) -> str:
    text = (
        f"k-marginal={measured.k_marginal} (AIM {aim.k_marginal}), "
        f"UEM={measured.uem_percent:.2f}% (AIM {aim.uem_percent:.2f}%)"
    )
    if archived is not None and archived.k_marginal != aim.k_marginal:
        text += f", archive's own report {archived.k_marginal}"
    return text


def clique_summary(cases: Sequence[Case]) -> str:
    """One line: how many releases used AIM, how many MST, and how many MST ran after AIM refused."""
    aim = sum(case.cliques == "AIM" for case in cases)
    fallback = sum(case.cliques == FALLBACK_LABEL for case in cases)
    mst = sum(case.cliques == "MST" for case in cases) + fallback
    return f"cliques: {aim} AIM, {mst} MST (fallback after refusal: {fallback})"


def render_markdown(title: str, cases: Sequence[Case], notes: Sequence[str] = ()) -> str:
    scored = [case for case in cases if case.result != "outside the release range"]
    verdict = "FAILED" if any(case.failed for case in scored) else "passed"
    lines = [f"## {title}", "", f"Verdict: **{verdict}**.", "", clique_summary(cases), ""]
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
    pins = load_pins()
    work = options.workdir.resolve()
    cache = work / "cache"
    log = work / "bench.log"
    work.mkdir(parents=True, exist_ok=True)
    fetch_members(member_names(excerpt), cache, pins)
    data_root = cache / "diverse_communities_data_excerpts"
    features = features_of(cache, excerpt)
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

    cases: List[Case] = []
    timings: Dict[str, float] = {}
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
        criterion = (
            f"k-marginal >= AIM - {options.margin}, UEM <= AIM + {options.uem_margin} points"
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
        aim = sdnist_score(
            options.sdnist_python,
            archive_csv,
            excerpt.target,
            data_root,
            work / f"sdnist-aim-{epsilon}",
            log,
        )
        timings[f"aim-eps{epsilon}-sdnist"] = time.monotonic() - started
        release = f"eps{epsilon}"
        (work / release).mkdir(exist_ok=True)
        started = time.monotonic()
        released = release_profile(
            options, excerpt, work, log, contract, source, request, release, rho
        )
        timings[f"release-eps{epsilon}"] = time.monotonic() - started
        generated = _generate(
            options, excerpt, features, work, log, release, f"{release}/profile.json", "generated"
        )
        timings[f"generate-eps{epsilon}"] = generated[2]
        measured = sdnist_score(
            options.sdnist_python,
            generated[0],
            excerpt.target,
            data_root,
            work / f"sdnist-{release}",
            log,
        )
        ok = _verdict(measured, aim, options.margin, options.uem_margin)
        cases.append(
            Case(
                name,
                generated[1],
                "pass" if ok else "FAIL",
                _describe(measured, aim, archived),
                criterion,
                released.label,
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
            weak_score = sdnist_score(
                options.sdnist_python,
                weak[0],
                excerpt.target,
                data_root,
                work / f"sdnist-{release}-weakened",
                log,
            )
            caught = not _verdict(weak_score, aim, options.margin, options.uem_margin)
            cases.append(
                Case(
                    f"{name} weakened (cliques removed)",
                    weak[1],
                    "pass" if caught else "FAIL",
                    _describe(weak_score, aim, None),
                    "the bench must report FAIL for this cell: " + criterion,
                    "none",
                )
            )
    out = options.out
    out.mkdir(parents=True, exist_ok=True)
    notes = [
        f"Excerpt {excerpt.name}, the archive's {FEATURE_SET} feature set ({len(features)} columns), coarsened at {dict(COARSE)}.",
        f"Epsilon to rho at delta {DELTA:g}; forge {tool_version([options.forge, '--version'])}; "
        f"SDNist {tool_version([options.sdnist_python, '-c', SDNIST_VERSION_PROGRAM])}.",
        "Data and reference rows: NIST CRC Data and Metrics Archive 1.3 (https://doi.org/10.18434/MDS2-3024). Scores: SDNist (NIST).",
    ]
    title = f"CRC bench: {excerpt.name}"
    (out / f"crc-{excerpt.name}.md").write_text(
        render_markdown(title, cases, notes), encoding="utf-8"
    )
    document = {
        "schema": SCHEMA,
        "excerpt": excerpt.name,
        "delta": DELTA,
        "margin": options.margin,
        "uemMargin": options.uem_margin,
        "cliqueSummary": clique_summary(cases),
        "timingsSeconds": {key: round(value, 1) for key, value in timings.items()},
        "cases": [case.to_json() for case in cases],
    }
    (out / f"crc-{excerpt.name}.json").write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(render_markdown(title, cases, notes))
    return 1 if any(case.failed for case in cases) else 0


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
    parser.add_argument("--uem-margin", type=float, default=DEFAULT_UEM_MARGIN)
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
