# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What the two engines made of the same inputs, compared, and which differences are wanted.

An input is right with an engine when ``init``, ``run`` and ``verify`` all exit 0. A :class:`Finding` is a difference
that a user would meet after an upgrade:

* ``release-run``: this checkout's ``verify`` fails a line of the run the last release made, and the release's own
  ``verify`` did not, whether it passed the run or failed it for another line;
* ``digest``: the two wrote the same bundle, and the plan or the run has another digest;
* ``init``, ``run``, ``verify``: the input was right with the last release, and this step fails now.

A command that does not end in time is no finding: it can be the machine. :func:`unfinished` names it, and what the two
engines had made until then is compared.

The first two compare the same bytes, so chance has no part in them. It has where this checkout wrote another bundle or
drew other rows: such a finding is ``drawn``, and is chance when the input is right again with another seed.
"""

from __future__ import annotations

import collections
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

STEPS = ("init", "run", "verify")
#: How a command ends that did not answer within its limit.
TIMEOUT = "timeout"
#: ``12 of 40 (30.00%)``: how often a line holds differs from run to run, and the line is the same.
_COUNTS = re.compile(r"\d[\d,]* of \d[\d,]* \([\d.]+%\)")
_SHOWN = 400


def shown(said: str) -> str:
    """*said* on one line and without its counts, as the result prints it and a wanted change names it.

    A measured figure stays: both engines read the same bytes, so one that moved was worked out in another way.
    """
    return _COUNTS.sub("N of N", " ".join(said.split()))


@dataclass(frozen=True)
class Finding:
    case: str
    kind: str
    said: str
    #: Whether the rows were drawn anew, so that chance can have made the difference.
    drawn: bool = False

    @property
    def text(self) -> str:
        return f"{self.kind}: {shown(self.said)}"


@dataclass(frozen=True)
class Change:
    """A difference that is wanted: a part of the text it shows as, the change note that says so, and why."""

    says: str
    note: str
    why: str

    def covers(self, finding: Finding) -> bool:
        return self.says in finding.text


def state(result: Mapping[str, Any]) -> str:
    """``right``, or the first step that did not exit 0 with how it ended."""
    for step in STEPS:
        ended = result.get(step, {}).get("exit")
        if ended != 0:
            return f"{step} {ended}"
    return "right"


def unfinished(result: Mapping[str, Any]) -> List[str]:
    """The commands of one engine that did not end in time, ``verify_release`` among them."""
    return [name for name, one in result.items() if ended_late(one)]


def ended_late(one: Any) -> bool:
    """Whether *one*, what a command left, says that it did not answer within its limit."""
    return isinstance(one, Mapping) and one.get("exit") == TIMEOUT


def failures(verified: Optional[Mapping[str, Any]]) -> List[str]:
    """What a ``verify`` that failed says, one entry for each line, and nothing for one that passed.

    An indented line belongs to the one above it, which says of which table it speaks.
    """
    if verified is None or verified["exit"] == 0:
        return []
    found: List[str] = []
    above = ""
    lines = [line for line in str(verified["error"]).splitlines() if line.strip()]
    for index, line in enumerate(lines):
        if line[0] != " ":
            above = line
            if index + 1 < len(lines) and lines[index + 1][0] == " ":
                continue  # it is said with each line under it
        found.append(shown(line if line[0] != " " else f"{above} {line}"))
    return found or [f"verify ended with {verified['exit']}"]


def added(before: Sequence[str], now: Sequence[str]) -> List[str]:
    """The lines of *now* that *before* does not hold, or not as often."""
    return list((collections.Counter(now) - collections.Counter(before)).elements())


def _right_until(old: Mapping[str, Any], step: str) -> bool:
    """Whether the release was right, or had done *step* right before a later command did not end in time."""
    before = state(old)
    if before == "right":
        return True
    stopped = before.split()[0]
    return ended_late(old.get(stopped)) and STEPS.index(step) < STEPS.index(stopped)


def findings(case: str, old: Mapping[str, Any], new: Mapping[str, Any]) -> List[Finding]:
    """What *case* shows of the last release (*old*) against this checkout (*new*)."""
    late = [ended_late(one) for one in (old.get("verify"), new.get("verify_release"))]
    of_release = failures(new.get("verify_release"))
    found = [
        Finding(case, "release-run", line)
        for line in added(failures(old.get("verify")), of_release)
        if not any(late)
    ]
    same_bundle = old.get("bundle") is not None and old.get("bundle") == new.get("bundle")
    if same_bundle:
        for name in ("plan_digest", "run_digest"):
            if old.get(name) and new.get(name) and old[name] != new[name]:
                found.append(Finding(case, "digest", f"another {name.replace('_', ' ')}"))
    if state(new) == "right":
        return found
    step = state(new).split()[0]
    if ended_late(new[step]) or not _right_until(old, step):
        return found
    ran_both = bool(old.get("run_digest") and new.get("run_digest"))
    same_rows = same_bundle and not (ran_both and old["run_digest"] != new["run_digest"])
    if step == "verify":
        lines = failures(new["verify"])
        # Of the same rows, what verify says of the release's run is said already.
        lines = added(of_release, lines) if same_rows and not any(late) else lines
        found += [Finding(case, "verify", line, not same_rows) for line in lines]
    else:
        said = " ".join(filter(None, (new[step].get("code"), new[step]["error"])))
        found.append(Finding(case, step, said, step == "run" and not same_rows))
    return found


def changes(path: Path, repository: Path) -> List[Change]:
    """The wanted differences of *path*; a :class:`ValueError` when one names no change note there is."""
    listed = []
    for entry in tomllib.loads(path.read_text("utf-8")).get("change", []):
        if set(entry) != {"says", "note", "why"} or not all(
            str(entry[key]).strip() for key in entry
        ):
            raise ValueError(f"{path.name}: an entry has says, note and why, not {sorted(entry)}")
        name, _, heading = str(entry["note"]).partition("#")
        note = repository / name
        if not note.is_file():
            raise ValueError(
                f"{path.name}: there is no change note {name}; once a release has folded it, "
                "name CHANGELOG.md#<version>"
            )
        if heading and not re.search(
            rf"^## {re.escape(heading)}(?=\s|$)", note.read_text("utf-8"), re.M
        ):
            raise ValueError(f"{path.name}: {name} has no section {heading}")
        listed.append(Change(str(entry["says"]), str(entry["note"]), str(entry["why"])))
    return listed


@dataclass(frozen=True)
class Verdict:
    """The differences sorted: the ones that fail, the wanted ones by change, those of chance, and the unjudged."""

    failing: Tuple[Finding, ...]
    wanted: Tuple[Tuple[Change, Tuple[Finding, ...]], ...]
    by_chance: Tuple[Finding, ...]
    #: The entries of the list that no difference matches any more.
    stale: Tuple[Change, ...]
    #: The drawn findings of which no other seed says whether they are chance, one of them for want of time.
    unjudged: Tuple[Finding, ...] = ()
    #: The entries that no difference matches, where an input that did not end in time could still show one.
    unsure: Tuple[Change, ...] = ()

    @property
    def red(self) -> bool:
        return bool(self.failing or self.stale)


def judged(
    found: Sequence[Finding],
    listed: Sequence[Change],
    again: Mapping[str, Sequence[Tuple[str, str]]],
    *,
    every_input: bool = True,
    all_ended: bool = True,
) -> Verdict:
    """*found* sorted. *again* holds, by case, the two states of the input with each other seed.

    A drawn finding is chance when the input is right with both engines for one other seed. A seed with which the
    release is not right either says nothing, and so does one with which a command did not end in time: with nothing
    but such seeds, one of them late, the finding is not judged. An entry is stale only where *every_input* was
    compared, and unsure where not *all_ended*.
    """
    failing: List[Finding] = []
    by_chance: List[Finding] = []
    unjudged: List[Finding] = []
    wanted: Dict[int, List[Finding]] = {}
    for finding in found:
        covering = next((i for i, change in enumerate(listed) if change.covers(finding)), None)
        if covering is not None:
            wanted.setdefault(covering, []).append(finding)
        elif finding.drawn and ("right", "right") in again.get(finding.case, ()):
            by_chance.append(finding)
        elif finding.drawn and _too_late(again.get(finding.case, ())):
            unjudged.append(finding)
        else:
            failing.append(finding)
    stale = [change for change in listed if not any(change.covers(finding) for finding in found)]
    return Verdict(
        tuple(failing),
        tuple((listed[i], tuple(wanted[i])) for i in sorted(wanted)),
        tuple(by_chance),
        tuple(stale) if every_input and all_ended else (),
        tuple(unjudged),
        tuple(stale) if every_input and not all_ended else (),
    )


def _too_late(seeds: Sequence[Tuple[str, str]]) -> bool:
    """Whether no other seed says anything, and one of them only because a command did not end in time."""
    late = [any(ended.endswith(f" {TIMEOUT}") for ended in pair) for pair in seeds]
    says = [
        before == "right" and not ran_out for (before, _), ran_out in zip(seeds, late, strict=True)
    ]
    return any(late) and not any(says)


def grouped(found: Iterable[Finding]) -> List[Tuple[str, List[Finding]]]:
    """The findings that say the same, the largest group first."""
    groups: Dict[str, List[Finding]] = {}
    for finding in found:
        groups.setdefault(finding.text, []).append(finding)
    return sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))


def summary(
    verdict: Verdict,
    states: Mapping[Tuple[str, str], int],
    tests: Mapping[str, str],
    *,
    release: str,
    newest: Optional[str],
    lost: Sequence[str],
    skipped: Mapping[str, int],
    unended: Mapping[str, str],
) -> str:
    """The result as Markdown: what fails comes first, with the tests whose inputs show it.

    *unended* says of each input that did not end in time which command of which engine it was.

    *newest* is the version PyPI has, ``""`` when it could not be read, and ``None`` when nobody asked.
    """

    def named(cases: Iterable[str]) -> List[str]:
        return [f"  - `{case}` {tests.get(case, '')}" for case in cases]

    lines: List[str] = []
    if newest == "":
        lines += [
            f"PyPI could not be read, so nobody knows here whether {release} is the last release.",
            "",
        ]
    elif newest is not None and newest != release:
        lines += [
            f"**The last release is {newest}, and this compares {release}.** Move the pin (e2e/last-release/README.md).",
            "",
        ]
    if lost:
        lines += ["**Not every input was compared:**", "", *(f"- {why}" for why in lost), ""]
    if verdict.failing:
        inputs = len({finding.case for finding in verdict.failing})
        many = "input differs" if inputs == 1 else "inputs differ"
        lines += [f"**{inputs} {many} from {release}, and no change note says so:**", ""]
        for text, held in grouped(verdict.failing):
            lines.append(f"- {len(held)} x {text[:_SHOWN]}")
            lines += named(finding.case for finding in held)
    lines += [
        f"- No input shows `{change.says}` ({change.note}) any more: take it off the list."
        for change in verdict.stale
    ]
    if not verdict.red and not lost:
        lines.append(
            f"Every compared input that is right with {release} is right with this checkout, or a change note says why not."
        )
    lines += ["", f"| {release} | this checkout | inputs |", "|---|---|---:|"]
    for (before, now), count in sorted(states.items(), key=lambda item: (-item[1], item[0])):
        lines.append(f"| {before} | {now} | {count} |")
    if verdict.wanted:
        lines += ["", "Changed on purpose:", ""]
        for change, covered in verdict.wanted:
            lines.append(f"- {len(covered)} x `{change.says}`, see {change.note}: {change.why}")
    if verdict.by_chance:
        lines += [
            "",
            "Another verdict with the bundle's own seed, and right with another, so by chance:",
            "",
        ]
        for text, held in grouped(verdict.by_chance):
            lines.append(f"- {len(held)} x {text[:_SHOWN]}")
            lines += named(finding.case for finding in held)
    if verdict.unjudged:
        lines += [
            "",
            "Differs, and nobody knows whether by chance: a run with another seed did not end in time, and no other seed says it:",
            "",
        ]
        for text, held in grouped(verdict.unjudged):
            lines.append(f"- {len(held)} x {text[:_SHOWN]}")
            lines += named(finding.case for finding in held)
    if verdict.unsure:
        lines += [
            "",
            "No input that ended in time shows these entries of the list. They may be old:",
            "",
        ]
        lines += [f"- `{change.says}` ({change.note})" for change in verdict.unsure]
    if unended:
        lines += ["", "Not ended in time, which fails nothing here and is worth a look:", ""]
        lines += [f"- {which}: `{case}` {tests.get(case, '')}" for case, which in unended.items()]
    if skipped:
        lines += ["", "Not compared:", ""]
        lines += [f"- {count} calls of init with {why}" for why, count in sorted(skipped.items())]
    return "\n".join(lines) + "\n"
