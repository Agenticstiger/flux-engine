# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""How a reader finds their way through the documentation.

Four things are held here, because a page that is correct but cannot be found, or cannot be
read by someone who does not write code, has not done its job.

* The landing page opens with what a reader may want to do, and sends each goal to one page.
* The glossary gives each term a short definition and a link to the page that explains it.
* A tutorial, how-to or explanation page ends with a ``## Read next`` section of links.
* A hand-written page of more than 600 lines opens with a short summary, so a reader can
  decide whether to read on.

``test_pages.py`` already holds that every link and anchor leads somewhere, so what is held
here is the shape of each part, and each check is tried on text that breaks it.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS = REPO_ROOT / "docs"

pytestmark = pytest.mark.unit

#: A page longer than this opens with a summary.
LONG_PAGE_LINES = 600
#: The summary is a blockquote of at most this many lines, within this many lines of the top.
SUMMARY_MAX_LINES = 5
SUMMARY_WITHIN_LINES = 40
#: A glossary definition is at most this many words, and the glossary has at least this many terms.
DEFINITION_MAX_WORDS = 40
GLOSSARY_MIN_TERMS = 30

_FRONT = re.compile(r"\A---\n.*?\n---\n", re.S)
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_HEADING = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")
_LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_EXTERNAL = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


# --- reading a page -----------------------------------------------------------------


def _body(text: str) -> str:
    return _FRONT.sub("", text, count=1)


def _lines_outside_fences(text: str) -> List[Tuple[int, str]]:
    """``(line number, line)`` for each line of *text* that is not inside a fenced block."""
    kept: List[Tuple[int, str]] = []
    fence = ""
    for number, line in enumerate(text.splitlines(), start=1):
        match = _FENCE.match(line)
        if fence:
            if match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence):
                fence = ""
            continue
        if match:
            fence = match.group(1)
            continue
        kept.append((number, line))
    return kept


def _fence_languages(text: str) -> List[str]:
    """The info string of each fenced block *text* opens, in order."""
    languages: List[str] = []
    fence = ""
    for line in text.splitlines():
        match = _FENCE.match(line)
        if not match:
            continue
        if fence:
            if match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence):
                fence = ""
            continue
        fence = match.group(1)
        languages.append(line.strip()[len(fence) :].strip())
    return languages


def _headings(text: str) -> List[Tuple[int, int, str]]:
    """``(line number, level, title)`` for each heading outside a fenced block."""
    found = []
    for number, line in _lines_outside_fences(text):
        match = _HEADING.match(line)
        if match:
            found.append((number, len(match.group(1)), match.group(2)))
    return found


def _words(markdown: str) -> int:
    plain = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", markdown)
    return len(re.findall(r"\S+", plain.replace("`", "")))


def _targets(markdown: str) -> List[str]:
    return [m.group(1) for m in _LINK.finditer(markdown)]


def _resolves_to(page: Path, target: str, wanted: Path) -> bool:
    if _EXTERNAL.match(target):
        return False
    path_part = target.partition("#")[0]
    return bool(path_part) and (page.parent / path_part).resolve() == wanted.resolve()


# --- the checks ---------------------------------------------------------------------


def _is_list_line(line: str) -> bool:
    """A list item, the continuation of one, or a lead-in to the next list."""
    return (
        bool(re.match(r"\s*(-|\*|\d+\.)\s", line))
        or line.startswith(" ")
        or line.rstrip().endswith(":")
    )


def read_next_problems(text: str) -> List[str]:
    """Why *text* does not end with a ``## Read next`` section of links; empty if it does."""
    heads = _headings(text)
    if not heads:
        return ["it has no heading"]
    number, level, title = heads[-1]
    if title != "Read next" or level != 2:
        return [
            "its last section must be `## Read next`, with a list of links to the pages a reader "
            f"may want after this one; it is `{'#' * level} {title}`"
        ]
    lines = text.splitlines()[number:]
    items = [line for line in lines if line.strip()]
    problems = []
    if not items:
        problems.append("`## Read next` is empty")
    if any(not _is_list_line(line) for line in items):
        problems.append(
            "`## Read next` holds a list, one link to a page on each item, and lead-ins that end in a colon"
        )
    if not _targets("\n".join(items)):
        problems.append("`## Read next` has no link")
    return problems


def in_short_problems(text: str) -> List[str]:
    """Why *text* has no summary at the top; empty if it has one."""
    lines = text.splitlines()
    start = next(
        (
            i
            for i, line in enumerate(lines[:SUMMARY_WITHIN_LINES])
            if line.startswith("> **In short.**")
        ),
        None,
    )
    if start is None:
        return [
            f"a page of more than {LONG_PAGE_LINES} lines opens with a blockquote that starts "
            f"`> **In short.**`, within its first {SUMMARY_WITHIN_LINES} lines"
        ]
    end = start
    while end < len(lines) and lines[end].startswith(">"):
        end += 1
    if end - start > SUMMARY_MAX_LINES:
        return [f"the summary is {end - start} lines; at most {SUMMARY_MAX_LINES}"]
    return []


def glossary_entries(text: str) -> List[Tuple[str, List[str]]]:
    """``(term, paragraphs)`` for each ``##`` entry of a glossary page."""
    entries: List[Tuple[str, List[str]]] = []
    lines = _body(text).splitlines()
    heads = [
        (i, m.group(1))
        for i, line in enumerate(lines)
        if (m := re.match(r"##[ \t]+(.*?)\s*$", line))
    ]
    for position, (index, term) in enumerate(heads):
        stop = heads[position + 1][0] if position + 1 < len(heads) else len(lines)
        block = "\n".join(lines[index + 1 : stop])
        entries.append((term, [p.strip() for p in re.split(r"\n\s*\n", block) if p.strip()]))
    return entries


def glossary_problems(text: str) -> List[str]:
    """What is wrong with a glossary page; empty if nothing is."""
    entries = glossary_entries(text)
    problems = []
    if len(entries) < GLOSSARY_MIN_TERMS:
        problems.append(f"it has {len(entries)} terms; at least {GLOSSARY_MIN_TERMS}")
    names = [term for term, _ in entries]
    if len({n.lower() for n in names}) != len(names):
        problems.append("a term is defined twice")
    if names != sorted(names, key=str.lower):
        problems.append("the terms are not in alphabetical order")
    for term, paragraphs in entries:
        if len(paragraphs) != 2:
            problems.append(
                f"{term}: a definition, then a `See` line; it has {len(paragraphs)} paragraphs"
            )
            continue
        definition, see = paragraphs
        if _words(definition) > DEFINITION_MAX_WORDS:
            problems.append(
                f"{term}: the definition is {_words(definition)} words; at most {DEFINITION_MAX_WORDS}"
            )
        if not see.startswith("See ") or not _targets(see):
            problems.append(
                f"{term}: the last paragraph starts `See` and links to the page that explains it"
            )
    return problems


def goal_block_problems(text: str) -> List[str]:
    """What is wrong with the landing page's ``What do you want to do?`` block."""
    body = _body(text)
    heads = [(n, t) for n, level, t in _headings(body) if level == 2]
    if not heads or heads[0][1] != "What do you want to do?":
        return ["the first `##` section of the landing page is `What do you want to do?`"]
    lines = body.splitlines()
    end = heads[1][0] - 1 if len(heads) > 1 else len(lines)
    items = [line for line in lines[heads[0][0] : end] if line.startswith("- ")]
    problems = []
    if not 5 <= len(items) <= 8:
        problems.append(f"it has {len(items)} goals; between 5 and 8")
    for item in items:
        if not item.startswith("- **") or not _targets(item):
            problems.append(f"a goal starts with its name in bold and links to a page: {item[:60]}")
    return problems


# --- the pages ----------------------------------------------------------------------


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _guides() -> List[Path]:
    """The tutorial, how-to and explanation pages, other than each section's index."""
    pages: List[Path] = []
    for section in ("tutorial", "how-to", "explanation"):
        pages += [p for p in sorted((DOCS / section).glob("*.md")) if p.name != "README.md"]
    return pages


def _long_pages() -> List[Path]:
    """Hand-written pages over the line limit: not a decision record, not a generated page."""
    long = []
    for page in sorted(DOCS.rglob("*.md")):
        relative = page.relative_to(DOCS).parts
        if relative[0] == "adr" or relative[:2] in (("reference", "cli"), ("reference", "errors")):
            continue
        text = _read(page)
        if "Generated by scripts/gen_docs.py" in text[:400]:
            continue
        if len(text.splitlines()) > LONG_PAGE_LINES:
            long.append(page)
    return long


def _name(page: Path) -> str:
    return page.relative_to(REPO_ROOT).as_posix()


def test_the_landing_page_opens_with_what_you_want_to_do() -> None:
    landing = DOCS / "README.md"
    text = _read(landing)
    assert goal_block_problems(text) == []
    block = text.split("## What do you want to do?", 1)[1].split("\n## ", 1)[0]
    targets = {
        (landing.parent / t.partition("#")[0]).resolve()
        for t in _targets(block)
        if not _EXTERNAL.match(t)
    }
    for wanted in (
        "explanation/in-plain-words.md",
        "tutorial/first-evidence-pack.md",
        "how-to/README.md",
        "reference/README.md",
        "reference/glossary.md",
        "research/README.md",
    ):
        assert (DOCS / wanted).resolve() in targets, f"the goal block does not link {wanted}"


def test_the_plain_words_page_explains_without_code() -> None:
    page = DOCS / "explanation" / "in-plain-words.md"
    text = _read(page)
    assert _fence_languages(text) == ["mermaid"], "one diagram, and no code to run"
    prose = "\n".join(line for _, line in _lines_outside_fences(_body(text)))
    assert 400 <= _words(prose) <= 1000, "the plain-words page is a short read"
    assert any(_resolves_to(page, t, DOCS / "reference" / "glossary.md") for t in _targets(text))


def test_the_glossary_is_well_formed() -> None:
    assert glossary_problems(_read(DOCS / "reference" / "glossary.md")) == []


def test_the_glossary_defines_the_words_these_pages_lean_on() -> None:
    terms = {
        term.lower() for term, _ in glossary_entries(_read(DOCS / "reference" / "glossary.md"))
    }
    needed = {
        "bundle", "contract", "data owner", "determinism", "digest", "evidence pack",
        "fidelity check", "fluid", "flux", "kernel", "manifest", "persona", "plan",
        "privacy grade", "profile", "profiler", "seam", "seed", "ship", "simulation",
        "synthetic data", "verify",
    }  # fmt: skip
    assert sorted(needed - terms) == []


@pytest.mark.parametrize(
    "page",
    [
        DOCS / "README.md",
        DOCS / "tutorial" / "README.md",
        DOCS / "tutorial" / "first-evidence-pack.md",
        DOCS / "how-to" / "README.md",
        DOCS / "explanation" / "README.md",
        DOCS / "explanation" / "in-plain-words.md",
        DOCS / "reference" / "README.md",
    ],
    ids=_name,
)
def test_each_front_door_links_to_the_glossary(page: Path) -> None:
    glossary = DOCS / "reference" / "glossary.md"
    assert any(
        _resolves_to(page, t, glossary) for t in _targets(_read(page))
    ), f"{_name(page)} does not link docs/reference/glossary.md"


@pytest.mark.parametrize("page", _guides(), ids=_name)
def test_a_guide_ends_with_a_next_step(page: Path) -> None:
    text = _read(page)
    assert read_next_problems(text) == []
    items = text[text.rindex("## Read next") :]
    for target in _targets(items):
        if not _EXTERNAL.match(target):
            assert (
                page.parent / target.partition("#")[0]
            ).exists(), f"{_name(page)}: {target} is missing"


@pytest.mark.parametrize("page", _long_pages(), ids=_name)
def test_a_long_page_opens_with_a_short_summary(page: Path) -> None:
    assert in_short_problems(_read(page)) == []


# --- the checks themselves ----------------------------------------------------------

_ENTRY = "## {term}\n\n{definition}\n\nSee [the page](./page.md).\n\n"


def _glossary(terms: Dict[str, str]) -> str:
    return "---\ntitle: G\n---\n\n# Glossary\n\nIntro.\n\n" + "".join(
        _ENTRY.format(term=t, definition=d) for t, d in terms.items()
    )


def _thirty() -> Dict[str, str]:
    return {f"Term {i:02d}": "A short definition." for i in range(GLOSSARY_MIN_TERMS)}


def test_a_page_with_no_next_step_is_found() -> None:
    assert read_next_problems("# T\n\nBody.\n\n## Limits\n\nText.\n")
    assert read_next_problems("# T\n\n## Read next\n\nOne paragraph, no list.\n")
    assert read_next_problems("# T\n\n## Read next\n\n- no link here.\n")
    assert read_next_problems("# T\n\n### Read next\n\n- [a](./a.md): b.\n")
    assert read_next_problems(
        "# T\n\n## Read next\n\n- [a](./a.md): b.\n\n## Limits\n\nAfter it.\n"
    )
    assert read_next_problems("# T\n\n## Read next\n\n- [a](./a.md): b.\n") == []
    assert (
        read_next_problems(
            "# T\n\n## Read next\n\n- [a](./a.md): b.\n\nMore:\n\n- [c](./c.md): d.\n"
        )
        == []
    )


def test_a_heading_inside_a_code_block_is_not_a_heading() -> None:
    text = "```text\n## Inside\n```\n# Real\n~~~\n## Tilde\n~~~\n````text\n```\n## Longer\n```\n````\n## Last\n"
    assert [title for _, _, title in _headings(text)] == ["Real", "Last"]
    assert _fence_languages(text) == ["text", "", "text"]


def test_a_next_step_inside_a_code_block_is_not_one() -> None:
    text = "# T\n\n## Limits\n\nText.\n\n```text\n## Read next\n\n- [a](./a.md): b.\n```\n"
    problems = read_next_problems(text)
    assert problems and "last section" in problems[0]
    text = "# T\n\n## Read next\n\n- [a](./a.md): b.\n\n```text\ncode\n```\n"
    assert read_next_problems(text), "code after the list is not a next step"


def test_a_long_page_without_a_summary_is_found() -> None:
    body = "# T\n\n> **In short.** One line.\n\nText.\n"
    assert in_short_problems(body) == []
    assert in_short_problems("# T\n\nText with no summary.\n")
    assert in_short_problems("# T\n\n" + "filler\n" * 45 + "> **In short.** Too low.\n")
    six = "# T\n\n> **In short.** a\n> b\n> c\n> d\n> e\n> f\n\nText.\n"
    assert in_short_problems(six)
    five = "# T\n\n> **In short.** a\n> b\n> c\n> d\n> e\n\nText.\n"
    assert in_short_problems(five) == []


def test_a_glossary_that_breaks_its_rules_is_found() -> None:
    good = _thirty()
    assert glossary_problems(_glossary(good)) == []
    assert glossary_problems(_glossary({"A": "short", "B": "short"}))
    assert glossary_problems(
        _glossary({**good, "Term 00": "Same term again."}).replace("Term 01", "Term 00")
    )
    unsorted = dict(reversed(list(good.items())))
    assert any("alphabetical" in p for p in glossary_problems(_glossary(unsorted)))
    long = {**good, "Zed": " ".join(["word"] * (DEFINITION_MAX_WORDS + 1))}
    assert any("Zed" in p for p in glossary_problems(_glossary(long)))
    see = "See [the page](./page.md)."
    assert glossary_problems(
        _glossary(good).replace(see, "Look at [the page](./page.md).", 1)
    ), "needs `See`"
    assert glossary_problems(_glossary(good).replace(see, "See the page.", 1)), "needs a link"
    one = _glossary(good).replace("A short definition.\n\n" + see, "A short definition.", 1)
    assert glossary_problems(one), "a definition and a See line"
    three = _glossary(good).replace(see, see + "\n\nAnd more.", 1)
    assert glossary_problems(three), "a definition and a See line, no more"


def test_a_definition_may_run_to_forty_words_and_no_further() -> None:
    forty = {**_thirty(), "Zed": " ".join(["word"] * 40)}
    assert glossary_problems(_glossary(forty)) == []
    forty_one = {**_thirty(), "Zed": " ".join(["word"] * 41)}
    assert glossary_problems(_glossary(forty_one))


def test_a_landing_page_without_a_goal_block_is_found() -> None:
    item = "- **Goal.** Read [a page](./a.md): why.\n"
    good = (
        "# T\n\nIntro.\n\n## What do you want to do?\n\n"
        + item * 6
        + "\n## All the sections\n\nTable.\n"
    )
    assert goal_block_problems(good) == []
    assert goal_block_problems(good.replace("What do you want to do?", "Sections"))
    assert goal_block_problems(good.replace(item * 6, item * 3))
    assert goal_block_problems(good.replace(item * 6, item * 8)) == []
    assert goal_block_problems(good.replace(item * 6, item * 9))
    assert goal_block_problems(good.replace("- **Goal.**", "- Goal.", 1))
    assert goal_block_problems(good.replace("[a page](./a.md)", "a page", 1))
