# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The research section's sources: ``docs/research/references.bib`` and its checker.

``scripts/research_refs.py`` reads the file, holds it to a strict subset of BibTeX, renders the two
generated pages and, online, compares each identifier with its source. Here the file itself is held
sound, every page that cites an entry is named in it, and each rule of the checker is shown to catch
what it is for. The online comparison runs against fake sources, so nothing here uses the network.
"""

from __future__ import annotations

import functools
import http.client
import importlib.util
import io
import json
import re
import socket
import sys
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from types import ModuleType
from typing import Dict, Optional

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS = REPO_ROOT / "docs"

pytestmark = pytest.mark.unit


def _load() -> ModuleType:
    path = REPO_ROOT / "scripts" / "research_refs.py"
    spec = importlib.util.spec_from_file_location("research_refs_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


refs = _load()


@functools.lru_cache(maxsize=None)
def entries() -> list:  # type: ignore[type-arg]
    """The shipped file's entries, read when a test first needs them, not when the module loads."""
    return list(refs.load())


GOOD = """% a comment
@article{salmon2011,
  author = {Salmon, John K. and Moraes, Mark A. and Dror, Ron O.},
  title = {Parallel random numbers: as easy as 1, 2, 3},
  journal = {Some Journal},
  year = {2011},
  doi = {10.1145/2063384.2063405},
  adr = {0001 adopts},
}
"""


#: What the decision record and the page of the tests say, so that they name the sources.
CITES = "Salmon and others, and Smith, are cited here."


def _docs(tmp_path: Path) -> Path:
    """A docs tree with one decision record and one page, both citing the sources of the tests."""
    (tmp_path / "adr").mkdir()
    (tmp_path / "adr" / "0001-a-decision.md").write_text(
        f'---\ntitle: "ADR 0001: a"\n---\n{CITES}\n'
    )
    (tmp_path / "explanation").mkdir()
    (tmp_path / "explanation" / "page.md").write_text(f'---\ntitle: "A page"\n---\n{CITES}\n')
    return tmp_path


def _problems(text: str, docs: Path) -> list[str]:
    found: list[str] = refs.problems(refs.parse_bib(text), docs)
    return found


# --- the file itself ---------------------------------------------------------------------


def test_the_references_file_is_sound() -> None:
    assert len(entries()) > 100
    assert refs.problems(entries()) == []


def test_every_page_that_cites_an_entry_is_named_by_it() -> None:
    """A link to an entry from outside the research section shows on the entry as "Cited in"."""
    by_key = {entry.key: entry for entry in entries()}
    missing = []
    for page in sorted(DOCS.rglob("*.md")):
        relative = page.relative_to(DOCS).as_posix()
        if relative.startswith("research/"):
            continue
        for key in set(re.findall(r"research/references\.md#([a-z0-9]+)", page.read_text("utf-8"))):
            entry = by_key.get(key)
            if entry is None:
                missing.append(f"{relative} links to {key}, which is not an entry")
            elif relative.startswith("adr/"):
                if relative[4:8] not in {number for number, _ in entry.adrs}:
                    missing.append(f"{key} does not name ADR {relative[4:8]} in adr")
            elif relative not in entry.docs:
                missing.append(f"{key} does not name {relative} in doc")
    assert missing == []


def test_the_cite_page_agrees_with_the_citation_file() -> None:
    page = (DOCS / "research" / "cite.md").read_text(encoding="utf-8")
    block = re.search(r"```bibtex\n(.*?)```", page, re.S)
    assert block, "cite.md has no BibTeX block"
    fields = dict(re.findall(r"^\s*(\w+)\s*=\s*\{+([^}]*)\}+,", block.group(1), re.M))
    citation = yaml.safe_load((REPO_ROOT / "CITATION.cff").read_text(encoding="utf-8"))
    assert fields["title"] == citation["title"]
    assert fields["author"] == citation["authors"][0]["name"]
    assert fields["url"] == citation["repository-code"]
    assert fields["license"] == citation["license"]


def test_checking_and_generating_make_no_network_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """``make docs-check`` and ``--check`` stay offline and deterministic: only ``--online`` and
    ``--suggest`` reach a source, and each does so through ``fetch``."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("a network call from the offline path")

    monkeypatch.setattr(refs, "fetch", refuse)
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    monkeypatch.setattr(socket, "socket", refuse)
    pages = refs.research_pages(DOCS)
    assert set(pages) == {"research/references.md", "research/by-decision.md"}
    assert refs.main(["--check"]) == 0


# --- reading -----------------------------------------------------------------------------


def test_a_well_formed_entry_is_read_field_by_field() -> None:
    (entry,) = refs.parse_bib(GOOD)
    assert (entry.key, entry.kind, entry.line) == ("salmon2011", "article", 2)
    assert entry.get("title") == "Parallel random numbers: as easy as 1, 2, 3"
    assert entry.adrs == [("0001", "adopts")]


@pytest.mark.parametrize(
    "text, message",
    [
        ("stray text\n" + GOOD, "text outside an entry"),
        ("@article{a2000,\n  title = {open {inner},\n", "never closed"),
        ("@article{a2000,\n  title = {a},\n  title = {b},\n}\n", "appears twice"),
        ('@article{a2000,\n  title = "quoted",\n}\n', "not in braces"),
        ("@article{a2000,\n  title = {a},\n", "closing brace"),
    ],
)
def test_text_outside_the_subset_is_refused(text: str, message: str) -> None:
    with pytest.raises(refs.BibError, match=message):
        refs.parse_bib(text)


# --- the offline rules ---------------------------------------------------------------------


def _one(fields: str, key: str = "smith2000", kind: str = "article") -> str:
    return f"@{kind}{{{key},\n{fields}}}\n"


ARTICLE = "  author = {Smith, A.},\n  title = {T},\n  journal = {J},\n  year = {2000},\n"


@pytest.mark.parametrize(
    "text, expected",
    [
        (
            _one(ARTICLE + "  doi = {10.1/x},\n  adr = {0001 adopts},\n", key="Smith2000"),
            "lower case",
        ),
        (_one(ARTICLE + "  doi = {10.1/x},\n  adr = {0001 adopts},\n", kind="thing"), "not one of"),
        (
            _one(ARTICLE + "  doi = {10.1/x},\n  colour = {red},\n  adr = {0001 adopts},\n"),
            "colour",
        ),
        (
            _one("  author = {Smith, A.},\n  doi = {10.1/x},\n  adr = {0001 adopts},\n"),
            "needs title",
        ),
        (
            _one(ARTICLE.replace("2000", "20") + "  doi = {10.1/x},\n  adr = {0001 adopts},\n"),
            "four digits",
        ),
        (
            _one(ARTICLE + "  doi = {https://doi.org/10.1/x},\n  adr = {0001 adopts},\n"),
            "without a URL",
        ),
        (_one(ARTICLE + "  eprint = {2004.00010},\n  adr = {0001 adopts},\n"), "archiveprefix"),
        (_one(ARTICLE + "  url = {http://example.org},\n  adr = {0001 adopts},\n"), "https"),
        (_one(ARTICLE + "  adr = {0001 adopts},\n"), "no way to find"),
        (_one(ARTICLE + "  doi = {10.1/x},\n"), "cited by nothing"),
        (_one(ARTICLE + "  doi = {10.1/x},\n  adr = {0002 adopts},\n"), "not a decision record"),
        (_one(ARTICLE + "  doi = {10.1/x},\n  adr = {0001 likes},\n"), "the relation is one of"),
        (_one(ARTICLE + "  doi = {10.1/x},\n  doc = {explanation/none.md},\n"), "is not a page"),
        (
            "@software{tool,\n  organization = {O},\n  title = {T},\n  url = {https://x.org},\n"
            "  doc = {explanation/page.md},\n}\n",
            "urldate",
        ),
    ],
)
def test_each_rule_catches_what_it_is_for(tmp_path: Path, text: str, expected: str) -> None:
    found = _problems(text, _docs(tmp_path))
    assert any(expected in problem for problem in found), found


def test_entries_out_of_key_order_are_found(tmp_path: Path) -> None:
    body = ARTICLE + "  doi = {10.1/x},\n  adr = {0001 adopts},\n"
    text = _one(body, key="zed2000") + _one(body, key="abe2000")
    assert any("key order" in problem for problem in _problems(text, _docs(tmp_path)))


def test_a_sound_file_has_no_problems(tmp_path: Path) -> None:
    assert _problems(GOOD, _docs(tmp_path)) == []


# --- what the pages show ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "fields, expected",
    [
        ("author = {Bun, Mark}, year = {2016}", "Bun 2016"),
        ("author = {Bun, Mark and Steinke, Thomas}, year = {2016}", "Bun and Steinke 2016"),
        ("author = {A, B and C, D and E, F}, year = {2020}", "A and others 2020"),
        ("author = {Rundgren, A.}, type = {RFC}, number = {8785}, year = {2020}", "RFC 8785"),
        (
            "organization = {Delta Lake}, title = {Delta Transaction Log Protocol: v1}",
            "Delta Transaction Log Protocol",
        ),
    ],
)
def test_a_label_is_short_and_says_who(fields: str, expected: str) -> None:
    entry = refs.Entry("x2000", "misc", {}, 1)
    for name, value in re.findall(r"(\w+) = \{([^}]*)\}", fields):
        entry.fields[name] = value
    assert refs.label(entry) == expected


def test_a_citation_neutralises_markup() -> None:
    entry = refs.Entry(
        "x2000",
        "article",
        {"author": "Smith, A.", "title": "A <b> and {{ x }}", "journal": "J", "year": "2000"},
        1,
    )
    line = refs._citation(entry)
    assert "<b>" not in line and "{{" not in line and "&lt;b&gt;" in line


def test_an_organization_is_not_read_as_a_person() -> None:
    entry = refs.Entry(
        "iso8601",
        "standard",
        {
            "organization": "International Organization for Standardization",
            "title": "ISO 8601-1:2019",
            "year": "2019",
        },
        1,
    )
    assert refs._citation(entry).startswith(
        "International Organization for Standardization (2019)."
    )


# --- the online comparison, against fake sources ---------------------------------------------


def _crossref(title: str, family: str, year: int) -> bytes:
    message = {
        "title": [title],
        "author": [{"family": family, "given": "X"}],
        "published": {"date-parts": [[year]]},
    }
    return json.dumps({"message": message}).encode()


def _arxiv(title: str, name: str, published: str) -> bytes:
    return (
        '<feed xmlns="http://www.w3.org/2005/Atom"><entry>'
        f"<title>{title}</title><author><name>{name}</name></author>"
        f"<published>{published}T00:00:00Z</published><updated>{published}T00:00:00Z</updated>"
        "</entry></feed>"
    ).encode()


def _fake(pages: Dict[str, Optional[bytes]]):  # type: ignore[no-untyped-def]
    def get(url: str) -> Optional[bytes]:
        for prefix, body in pages.items():
            if url.startswith(prefix):
                if body == b"unreachable":
                    raise urllib.error.URLError("no route")
                return body
        return None

    return get


def test_an_entry_that_agrees_with_its_source_passes() -> None:
    (entry,) = refs.parse_bib(GOOD)
    get = _fake(
        {
            "https://api.crossref.org/works/": _crossref(
                "Parallel random numbers: as easy as 1, 2, 3", "Salmon", 2011
            )
        }
    )
    assert refs.verify_online([entry], get, pause=0) == ([], [], 1)


def test_an_identifier_that_names_another_paper_is_found() -> None:
    (entry,) = refs.parse_bib(GOOD)
    get = _fake(
        {"https://api.crossref.org/works/": _crossref("Something else entirely", "Jones", 1999)}
    )
    mismatches, unreachable, checked = refs.verify_online([entry], get, pause=0)
    assert checked == 1 and unreachable == []
    assert [line.split(":")[1].strip() for line in mismatches] == ["title", "first author", "year"]


def test_a_source_that_has_no_record_and_one_that_cannot_be_reached_are_told_apart() -> None:
    (entry,) = refs.parse_bib(GOOD)
    missing = refs.verify_online([entry], _fake({}), pause=0)
    assert missing[0] and "has no record" in missing[0][0]
    down = refs.verify_online(
        [entry], _fake({"https://api.crossref.org/": b"unreachable"}), pause=0
    )
    assert down[0] == [] and down[1] and down[2] == 0


def test_an_arxiv_entry_is_compared_with_arxiv() -> None:
    text = (
        "@article{bun2016,\n  author = {Mark Bun and Thomas Steinke},\n  title = {Concentrated Differential Privacy},\n"
        "  journal = {arXiv preprint},\n  year = {2016},\n  eprint = {1605.02065},\n  archiveprefix = {arXiv},\n"
        "  adr = {0001 adopts},\n}\n"
    )
    (entry,) = refs.parse_bib(text)
    get = _fake(
        {
            "https://export.arxiv.org/": _arxiv(
                "Concentrated Differential Privacy", "Mark Bun", "2016-05-06"
            )
        }
    )
    assert refs.verify_online([entry], get, pause=0) == ([], [], 1)


def test_an_entry_is_started_from_the_sources_record() -> None:
    get = _fake(
        {"https://api.crossref.org/works/": _crossref("Parallel random numbers", "Salmon", 2011)}
    )
    text = refs.suggest("doi:10.1145/2063384.2063405", get)
    (entry,) = refs.parse_bib(text)
    assert entry.key == "salmon2011" and entry.get("doi") == "10.1145/2063384.2063405"


def test_a_short_title_wins_and_two_labels_that_read_alike_are_told_apart() -> None:
    def entry(key: str, **fields: str) -> object:
        return refs.Entry(key, "article", dict(fields), 1)

    one = entry("li2014", author="Li, H. and Xiong, L. and Jiang, X.", year="2014")
    two = entry("li2014demo", author="Li, H. and Xiong, L. and Zhang, L.", year="2014")
    iso = entry(
        "iso8601", organization="ISO", title="ISO 8601-1:2019, Date and time", shorttitle="ISO 8601"
    )
    assert refs.labels([one, two, iso]) == {
        "li2014": "Li and others 2014a",
        "li2014demo": "Li and others 2014b",
        "iso8601": "ISO 8601",
    }


def test_a_record_with_no_title_or_author_does_not_pass() -> None:
    (entry,) = refs.parse_bib(GOOD)
    found = refs.compare(entry, refs.Record("", [""], (2011, 2011)), "Crossref")
    # A record with no author says nothing about the first author; one with no title is no match.
    assert [line.split(":")[0] for line in found] == ["title"]


def test_a_body_without_the_records_envelope_is_unreachable_not_a_crash() -> None:
    (entry,) = refs.parse_bib(GOOD)
    get = _fake({"https://api.crossref.org/works/": b'{"status": "ok"}'})
    mismatches, unreachable, checked = refs.verify_online([entry], get, pause=0)
    assert (mismatches, checked) == ([], 0) and "could not read Crossref" in unreachable[0]


def test_a_print_year_after_an_online_year_is_within_the_window() -> None:
    (entry,) = refs.parse_bib(GOOD.replace("{2011}", "{2013}"))
    message = {
        "title": ["Parallel random numbers: as easy as 1, 2, 3"],
        "author": [{"family": "Salmon"}],
        "published-online": {"date-parts": [[2011]]},
        "published-print": {"date-parts": [[2013]]},
    }
    get = _fake({"https://api.crossref.org/works/": json.dumps({"message": message}).encode()})
    assert refs.verify_online([entry], get, pause=0) == ([], [], 1)


# --- what a defect scan of the checker found: each case failed before it was fixed -----------------

BASE = "  author = {Smith, A.},\n  title = {A title},\n  journal = {J},\n  year = {2000},\n"
DOI = "  doi = {10.1234/x},\n"


def _entry(
    extra: str, head: str = BASE + DOI, kind: str = "article", key: str = "smith2000"
) -> str:
    return f"@{kind}{{{key},\n{head}{extra}}}\n"


@pytest.mark.parametrize(
    "text, expected",
    [
        (_entry("  urldate = {2026-13-45},\n  adr = {0001 adopts},\n"), "not a day"),
        (_entry("  urldate = {yesterday},\n  adr = {0001 adopts},\n"), "not a day"),
        (_entry("  doc = {../README.md},\n"), "not a page under docs/"),
        (_entry("  doc = {/etc/hostname},\n"), "not a page under docs/"),
        (_entry("  doc = {explanation/page.txt},\n"), "not a page under docs/"),
        (_entry("  doc = {explanation/page.md; explanation/page.md},\n"), "a page twice"),
        (_entry("  adr = {0001 Adopts},\n"), "not of the form"),
        (_entry("  adr = {0001 adopts; 0001 compares},\n"), "a decision record twice"),
        (
            _entry("  adr = {0001 adopts},\n", head=BASE.replace("2000", "0000") + DOI),
            "from 1000 to 2999",
        ),
        (
            _entry(
                "  eprint = {9999.99999},\n  archiveprefix = {arXiv},\n  adr = {0001 adopts},\n",
                head=BASE,
            ),
            "YYMM.NNNNN",
        ),
        (
            _entry("  adr = {0001 adopts},\n", head=BASE.replace("A title", "A {\\'e}t\\'e") + DOI),
            "backslash command",
        ),
        (_entry("  match = {(},\n  adr = {0001 adopts},\n"), "not a regular expression"),
    ],
)
def test_a_rule_the_defect_scan_found_missing_now_holds(
    tmp_path: Path, text: str, expected: str
) -> None:
    found = _problems(text, _docs(tmp_path))
    assert any(expected in problem for problem in found), found


def test_a_comma_between_fields_is_required() -> None:
    with pytest.raises(refs.BibError, match="a comma is missing after the field title"):
        refs.parse_bib("@misc{a,\n  title = {x}\n  url = {y}\n}\n")
    # the last field may leave its comma off
    (entry,) = refs.parse_bib("@misc{a,\n  title = {x},\n  url = {y}\n}\n")
    assert entry.get("url") == "y"


def test_an_escaped_backslash_before_a_closing_brace_closes_the_value() -> None:
    (entry,) = refs.parse_bib("@misc{a,\n  title = {x\\\\},\n  url = {y},\n}\n")
    assert refs.plain(entry.get("title")) == "x\\"
    assert refs.plain("a \\{ b \\} c {d}") == "a { b } c d"


def test_a_file_with_no_entry_is_refused(tmp_path: Path) -> None:
    assert any(
        "no entry" in problem for problem in _problems("% only a comment\n", _docs(tmp_path))
    )


@pytest.mark.parametrize(
    "name, surname, initials",
    [
        ("Jan {van der Berg}", "van der Berg", "J."),
        ("Smith, Jr., John", "Smith", "J."),
        ("van der Walt, Stefan J.", "van der Walt", "S. J."),
        ("{The FLUX Project authors}", "The FLUX Project authors", ""),
        ("Grace Murray Hopper", "Hopper", "G. M."),
    ],
)
def test_a_name_is_read_whole(name: str, surname: str, initials: str) -> None:
    assert refs._surname(name) == surname
    assert refs._initials(name) == initials


def test_a_label_with_no_year_is_told_apart_in_brackets() -> None:
    one = refs.Entry("a", "misc", {"title": "Foo: x", "organization": "O"}, 1)
    two = refs.Entry("b", "misc", {"title": "Foo: y", "organization": "O"}, 2)
    assert refs.labels([one, two]) == {"a": "Foo (a)", "b": "Foo (b)"}


@pytest.mark.parametrize(
    "wanted, have, same",
    [
        ("parallel random numbers", "parallel random numbers as easy as 1 2 3", True),  # a subtitle
        ("time", "a long story about time and space", False),  # a short title in a long one
        (
            "the discrete gaussian for differential privacy",
            "the discrete gaussian for differential privacy",
            True,
        ),
        ("deep learning for tabular data", "tabular data and deep learning", False),
        ("", "anything", False),
    ],
)
def test_two_titles_name_one_work_only_when_they_are_alike(
    wanted: str, have: str, same: bool
) -> None:
    assert refs._same_title(wanted, have) is same


@pytest.mark.parametrize(
    "wanted, found, same",
    [
        ("Li", ["Lipton"], False),  # a fragment is not a surname
        ("Li", ["Li"], True),
        ("van der Walt", ["Walt"], True),  # a whole word of it is
        ("de Wolf", ["de Vries"], False),  # a particle alone is not
        ("Müller", ["Muller"], True),  # accents are folded
        ("Smith", ["", "Smith"], True),  # empty names are ignored
    ],
)
def test_a_surname_matches_whole_words_only(wanted: str, found: list[str], same: bool) -> None:
    assert refs._same_surname(wanted, found) is same


def test_an_entry_with_no_year_is_not_compared_on_the_year() -> None:
    entry = refs.Entry(
        "iso", "standard", {"organization": "O", "title": "A standard", "urldate": "2026-12-18"}, 1
    )
    assert refs.compare(entry, refs.Record("A standard", [], (2019, 2019)), "Crossref") == []


def test_an_online_year_and_a_print_year_both_count() -> None:
    (entry,) = refs.parse_bib(GOOD)
    record = refs.Record("Parallel random numbers: as easy as 1, 2, 3", ["Salmon"], (2011, 2012))
    assert refs.compare(entry, record, "Crossref") == []


# --- the sources' side: the fetch and the online check ---------------------------------------------


def _http_error(code: int, retry_after: str = "") -> urllib.error.HTTPError:
    headers = Message()
    if retry_after:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://example.org", code, "x", headers, io.BytesIO(b""))


class _Reply:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def __enter__(self) -> "_Reply":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


def _urlopen(monkeypatch: pytest.MonkeyPatch, *outcomes: object) -> list[float]:
    """Make urlopen give *outcomes* in turn (an exception is raised); return the sleeps made."""
    sleeps: list[float] = []
    remaining = list(outcomes)

    def urlopen(request: object, timeout: float = 0) -> object:
        outcome = remaining.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(refs.time, "sleep", sleeps.append)
    return sleeps


@pytest.mark.parametrize(
    "failure",
    [
        ConnectionResetError("reset"),
        http.client.IncompleteRead(b"x"),
        urllib.error.URLError("no route"),
        TimeoutError(),
    ],
)
def test_a_broken_connection_is_tried_again(
    monkeypatch: pytest.MonkeyPatch, failure: BaseException
) -> None:
    sleeps = _urlopen(monkeypatch, failure, _Reply(b"ok"))
    assert refs.fetch("https://example.org") == b"ok"
    assert sleeps == [2.0]


def test_a_busy_source_is_waited_for_as_long_as_it_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps = _urlopen(monkeypatch, _http_error(429, "7"), _http_error(503, "600"), _Reply(b"ok"))
    assert refs.fetch("https://example.org") == b"ok"
    assert sleeps == [7.0, 30.0]  # what it asked, and no more than half a minute


def test_a_source_with_no_record_is_none_and_other_refusals_raise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _urlopen(monkeypatch, _http_error(404))
    assert refs.fetch("https://example.org") is None
    _urlopen(monkeypatch, _http_error(403))
    with pytest.raises(urllib.error.HTTPError):
        refs.fetch("https://example.org")
    _urlopen(monkeypatch, _http_error(500), _http_error(500), _http_error(500))
    with pytest.raises(urllib.error.HTTPError):
        refs.fetch("https://example.org")


@pytest.mark.parametrize(
    "body",
    [b"[]", b"null", b'{"message": null}', b'{"message": []}', b'{"message": {"author": "x"}}'],
)
def test_a_record_of_another_shape_is_unreachable_not_a_crash(body: bytes) -> None:
    first, second = refs.parse_bib(GOOD + GOOD.replace("salmon2011", "salmon2012"))
    get = _fake({"https://api.crossref.org/works/": body})
    mismatches, unreachable, checked = refs.verify_online([first, second], get, pause=0)
    # both entries were tried: the run was not abandoned at the first
    assert len(unreachable) + len(mismatches) == 2 and checked <= 2


def test_calls_to_one_source_are_kept_apart_on_every_path_and_not_after_the_last(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    arxiv = (
        "@article{{{key},\n  author = {{A, B}},\n  title = {{A title}},\n  journal = {{J}},\n  year = {{2020}},\n"
        "  eprint = {{2004.0001{n}}},\n  archiveprefix = {{arXiv}},\n  adr = {{0001 adopts}},\n}}\n"
    )
    entries = refs.parse_bib("".join(arxiv.format(key=f"k{n}", n=n) for n in range(3)))
    clock = [100.0]
    sleeps: list[float] = []
    monkeypatch.setattr(refs.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        refs.time,
        "sleep",
        lambda seconds: (sleeps.append(seconds), clock.__setitem__(0, clock[0] + seconds)),
    )

    def get(url: str) -> bytes:
        if "k0" in url or "20040001" in url:
            raise OSError("down")
        raise OSError("down")

    refs.verify_online(entries, get)
    assert sleeps == [3.0, 3.0]  # between the three calls, though each failed; none after the last


# --- the command line and its helpers -------------------------------------------------------------


def test_only_names_an_entry_that_exists_and_goes_with_online(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as raised:
        refs.main(["--check", "--online", "--only", "nonesuchkey"])
    assert raised.value.code == 2
    assert "--only names no entry: nonesuchkey" in capsys.readouterr().err
    with pytest.raises(SystemExit) as raised:
        refs.main(["--check", "--only", "salmon2011"])
    assert raised.value.code == 2
    assert "--only goes with --online" in capsys.readouterr().err


def test_a_file_that_cannot_be_read_is_a_message_not_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert refs.main(["--check", "--bib", str(tmp_path / "missing.bib")]) == 1
    assert "cannot be read" in capsys.readouterr().err
    (tmp_path / "bad.bib").write_bytes(b"@misc{a,\n  title = {\xff},\n}\n")
    assert refs.main(["--check", "--bib", str(tmp_path / "bad.bib")]) == 1
    assert "cannot be read" in capsys.readouterr().err


def test_the_pages_of_a_missing_or_unreadable_file_are_a_value_error_with_its_name(
    tmp_path: Path,
) -> None:
    (tmp_path / "research").mkdir()
    with pytest.raises(ValueError, match="references.bib"):
        refs.research_pages(tmp_path)
    (tmp_path / "research" / "references.bib").write_bytes(b"\xff\xfe")
    with pytest.raises(ValueError, match="references.bib"):
        refs.research_pages(tmp_path)


def _record(**fields: object) -> bytes:
    message = {
        "title": ["A title"],
        "author": [{"family": "Okafor", "given": "N"}],
        "type": "journal-article",
    }
    message.update(fields)
    return json.dumps({"message": message}).encode()


@pytest.mark.parametrize(
    "dates", [{}, {"issued": {"date-parts": [[None]]}}, {"issued": {"date-parts": [[]]}}]
)
def test_a_record_with_no_date_is_refused_by_suggest(dates: dict) -> None:  # type: ignore[type-arg]
    get = _fake({"https://api.crossref.org/works/": _record(**dates)})
    with pytest.raises(SystemExit, match="carries no date"):
        refs.suggest("doi:10.1234/x", get)


def test_suggest_takes_any_case_and_leaves_no_brace_of_the_sources_in_the_entry() -> None:
    get = _fake(
        {
            "https://api.crossref.org/works/": _record(
                title=["a} {b"], issued={"date-parts": [[2020]]}
            )
        }
    )
    (entry,) = refs.parse_bib(refs.suggest("DOI:10.1234/x", get))
    assert entry.get("title") == "a b" and entry.key == "okafor2020"


def test_an_arxiv_record_with_no_author_is_refused_by_suggest() -> None:
    feed = (
        '<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>T</title>'
        "<published>2020-01-01T00:00:00Z</published><updated>2020-01-01T00:00:00Z</updated></entry></feed>"
    ).encode()
    with pytest.raises(SystemExit, match="names no author"):
        refs.suggest("arXiv:2004.00010", _fake({"https://export.arxiv.org/": feed}))


def test_a_source_that_cannot_be_read_ends_suggest_with_a_message(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def down(url: str, **kwargs: object) -> None:
        raise OSError("no route")

    monkeypatch.setattr(refs, "fetch", down)
    monkeypatch.setattr(refs, "suggest", lambda identifier, get=down: down(""))
    assert refs.main(["--suggest", "doi:10.1234/x"]) == 3
    assert "could not read the source" in capsys.readouterr().err


# --- the pages ---------------------------------------------------------------------------------


def test_a_citation_ends_cleanly_and_keeps_the_number_and_the_links_whole() -> None:
    entry = refs.Entry(
        "a",
        "article",
        {
            "author": "Smith, A.",
            "title": "Wow!",
            "journal": "J",
            "year": "2000",
            "number": "4",
            "doi": "10.1002/(SICI)1097<x>",
        },
        1,
    )
    line = refs._citation(entry)
    assert "Wow!." not in line and "Wow!" in line
    assert "*J*, no. 4." in line
    assert "<x>" not in line and "%28SICI%29" in line and "%3Cx%3E" in line


def test_a_title_is_read_from_the_front_matter_only(tmp_path: Path) -> None:
    page = tmp_path / "p.md"
    for text, title in [
        ('---\ntitle: "Say \\"hi\\""\n---\n\n```\ntitle: "in code"\n```\n', 'Say "hi"'),
        ("---\ntitle: 'Single'\n---\n", "Single"),
        ("---\ntitle: Plain title\n---\n", "Plain title"),
        ('---\ndescription: "x"\n---\n\ntitle: "body"\n', "p"),
    ]:
        page.write_text(text, encoding="utf-8")
        assert refs._title_of(page) == title


# --- the pages' claims are held to the pages ----------------------------------------------------


def test_an_adr_that_does_not_name_the_source_is_found(tmp_path: Path) -> None:
    docs = _docs(tmp_path)
    (docs / "adr" / "0001-a-decision.md").write_text("A decision that cites nothing.\n")
    found = _problems(GOOD, docs)
    assert any("ADR 0001 does not mention it" in problem for problem in found), found


def test_a_match_names_a_source_by_another_name_and_a_short_word_names_nothing(
    tmp_path: Path,
) -> None:
    docs = _docs(tmp_path)
    (docs / "adr" / "0001-a-decision.md").write_text(
        "The Philox generator, in a sentence with a lot of ordinary words.\n"
    )
    with_match = GOOD.replace("  adr =", "  match = {Philox},\n  adr =")
    assert _problems(with_match, docs) == []
    # no `match`, and the title's first word is too short to count ("A") or is not on the page
    short = GOOD.replace("Parallel random numbers: as easy as 1, 2, 3", "A study of numbers")
    assert any("does not mention it" in problem for problem in _problems(short, docs))


def test_every_adr_and_page_an_entry_names_mentions_it() -> None:
    """The shipped file's `adr` and `doc` claims, held to the pages (also part of `--check`)."""
    assert [p for p in refs.problems(entries(), DOCS) if "does not mention" in p] == []
